"""Build inward, collision-limited wall columns on residual volume skins."""

import numpy as np

from caelab_prep.cae_core.errors import PrepError
from .quality_audit import _corner_frames, check_surface, point_indices, point_table, quality_error
from .tet_fill import fill_plc
from .tie_interface import TieSkin, planarize


def _triangulate(xyz, faces):
    if faces.shape[1] == 3:
        return faces
    p = xyz[faces]
    normal = np.cross(p[:,2]-p[:,0],p[:,3]-p[:,1])
    options, scores = [], []
    for slots in ((0,1,2,0,2,3),(0,1,3,1,2,3)):
        split = faces[:,slots].reshape(-1,2,3)
        edges = np.roll(xyz[split],-1,axis=2)-xyz[split]
        length = np.linalg.norm(edges,axis=3)
        if np.any(length <= 0):
            raise quality_error("Collapsed quadrilateral cannot be triangulated")
        unit = edges/length[:,:,:,None]
        sharpness = (-unit*np.roll(unit,1,axis=2)).sum(3).max((1,2))
        area = np.cross(edges[:,:,0],edges[:,:,1])
        positive = ((area * normal[:,None]).sum(2) > 0).all(1)
        options.append(split)
        scores.append(np.where(positive,sharpness,np.inf))
    if np.any(~np.isfinite(np.minimum(scores[0],scores[1]))):
        raise quality_error("Neither diagonal preserves the quadrilateral winding")
    # Maximizing the minimum corner angle minimizes its cosine.
    choose_second = scores[1] < scores[0]
    return np.where(choose_second[:,None,None],options[1],options[0]).reshape(-1,3)


def triangulate_cad_caps(gmsh, surfaces):
    tags, xyz = point_table(gmsh)
    mesh = gmsh.model.mesh
    for surface in sorted(surfaces):
        ids, nodes = mesh.getElementsByType(3,surface)
        if len(ids):
            faces = point_indices(tags,nodes.reshape(-1,4))
            triangles = _triangulate(xyz,faces)
            trims = set()
            for _,curve in gmsh.model.getBoundary([(2,surface)],oriented=False):
                ends = mesh.getElementsByType(1,curve)[1].reshape(-1,2)
                trims.update(map(tuple,np.sort(point_indices(tags,ends),axis=1)))
            triangles = _improve_triangles(xyz,triangles,trims)
            _relax_cap(gmsh,surface,xyz,tags,triangles)
            triangles = _improve_triangles(xyz,triangles,trims)
            mesh.removeElements(2,surface,ids)
            mesh.addElementsByType(surface,2,[],tags[triangles].ravel())


def _triangle_measure(points):
    edges = np.roll(points,-1,axis=-2)-points
    length = np.linalg.norm(edges,axis=-1)[...,None]
    unit = np.divide(edges,length,out=np.zeros_like(edges),where=length>0)
    cosine = (-unit*np.roll(unit,1,axis=-2)).sum(-1)
    normal = np.cross(edges[...,0,:],edges[...,1,:])
    valid = (length[...,0] > 0).all(-1) & np.isfinite(normal).all(-1)
    return np.where(valid,cosine.max(-1),np.inf),normal


def _improve_triangles(xyz,triangles,trims):
    """Flip only unconstrained edges, with a strict physical minimum-angle increase."""
    faces = triangles.copy()
    for _ in range(12):
        edges = np.concatenate([faces[:,[i,(i+1)%3,(i+2)%3]] for i in range(3)])
        keys = np.sort(edges[:,:2],axis=1)
        order = np.lexsort(keys.T)
        adjacent = (keys[order[1:]] == keys[order[:-1]]).all(1)
        left,right = order[:-1][adjacent],order[1:][adjacent]
        if not len(left):
            break
        a,b,c = edges[left].T
        d = edges[right,2]
        new = np.stack((np.column_stack((c,d,b)),np.column_stack((d,c,a))),axis=1)
        old_score,normal = _triangle_measure(xyz[faces])
        new_score,new_normals = _triangle_measure(xyz[new])
        i,j = left % len(faces),right % len(faces)
        improved = np.maximum(old_score[i],old_score[j])-new_score.max(1)
        orientation = ((new_normals*(normal[i]+normal[j])[:,None]).sum(2)>0).all(1)
        candidates = np.flatnonzero(orientation & (improved > 1e-9) &
                                    (old_score[[i,j]].max(0) > np.cos(np.deg2rad(32.))))
        selected = set()
        existing = set(map(tuple,keys))
        any_flip = False
        for k in candidates[np.argsort(-improved[candidates],kind="stable")]:
            pair = tuple(keys[left[k]])
            diagonal = tuple(sorted((c[k],d[k])))
            if pair in trims or diagonal in existing or i[k] in selected or j[k] in selected:
                continue
            faces[i[k]], faces[j[k]] = new[k]
            selected.update((i[k],j[k]))
            existing.add(diagonal)
            any_flip = True
        if not any_flip:
            break
    return faces


def _relax_cap(gmsh,surface,xyz,tags,triangles):
    """Relocate free skin nodes in their CAD surface, with the trim entirely fixed."""
    model = gmsh.model
    mesh = model.mesh
    free = set(point_indices(tags,mesh.getNodes(2,surface,returnParametricCoord=False)[0]))
    if not free:
        return
    star = {}
    for cell,face in enumerate(triangles):
        for node in face:
            if node in free:
                star.setdefault(node,[]).append(cell)
    cutoff = np.cos(np.deg2rad(29.))
    for _ in range(12):
        bad = np.flatnonzero(_triangle_measure(xyz[triangles])[0] > cutoff)
        changed = False
        for node in np.intersect1d(np.unique(triangles[bad]),list(star)):
            cells = triangles[star[node]]
            old,normal = _triangle_measure(xyz[cells])
            worst = old.max()
            if worst <= cutoff:
                continue
            position = np.argmax(cells==node,axis=1)
            left = xyz[cells[np.arange(len(cells)),(position+1)%3]]
            right = xyz[cells[np.arange(len(cells)),(position+2)%3]]
            center = xyz[node].copy()
            edge = right-left
            across = np.cross(normal/np.linalg.norm(normal,axis=1)[:,None],edge)
            ideal = .5*(right+left)+.5*np.sqrt(3.)*across
            targets = [np.mean((left+right)*.5,axis=0),np.mean(ideal,axis=0)]
            # On the worst triangle, move the free corner toward the
            # corresponding equilateral point across its opposite edge.
            targets.append(ideal[np.argmax(old)])
            trial = center + ((np.array(targets)-center)[:,None,:] *
                              np.array([1., .5, .25, .125, .0625])[None,:,None]).reshape(-1,3)
            foot,uv = model.getClosestPoint(2,surface,trial.ravel())
            foot = foot.reshape(-1,3)
            current = xyz[cells]
            pp = np.broadcast_to(current,(len(foot),*current.shape)).copy()
            pp[:,np.arange(len(cells)),position] = foot[:,None,:]
            score, normals = _triangle_measure(pp)
            invalid = ((normals*normal).sum(2)<=0).any(1)
            merit = np.where(invalid,np.inf,score.max(1))
            for k in np.argsort(merit):
                if merit[k] >= worst-1e-7:
                    break
                param = model.getParametrization(2,surface,foot[k])
                if model.isInside(2,surface,param,parametric=True):
                    mesh.setNode(int(tags[node]),foot[k],param)
                    xyz[node] = foot[k]
                    changed = True
                    break
        if not changed:
            break


def _surface_rows(gmsh, volume, width, size):
    tags, xyz = point_table(gmsh)
    model = gmsh.model
    faces = []
    for _, surface in model.getBoundary([(3, volume)], combined=False, oriented=False):
        kinds, _, nodes = model.mesh.getElements(2, surface)
        expected = 2 if width == 3 else 3
        if list(kinds) != [expected]:
            raise quality_error("Residual wall footprint is incompatible with interface policy",
                                volume=volume, surface=surface, kinds=list(map(int, kinds)))
        rows = np.asarray(nodes[0]).reshape(-1, width)
        sample = xyz[point_indices(tags, rows[0])]
        foot, uv = model.getClosestPoint(2, surface, sample.mean(0))
        normal = np.asarray(model.getNormal(surface, uv))
        delta = max(1e-7, 1e-5 * min(size, np.linalg.norm(sample[1]-sample[0])))
        positive = model.isInside(3, volume, foot + delta * normal)
        negative = model.isInside(3, volume, foot - delta * normal)
        if positive == negative:
            raise quality_error("Cannot orient residual surface against its CAD material",
                                volume=volume, surface=surface)
        area = np.cross(sample[1]-sample[0], sample[-1]-sample[0])
        if np.dot(area, normal) * (negative-positive) < 0:
            rows = rows[:, ::-1]
        faces.append(rows)
    if not faces:
        raise quality_error("Residual volume has no exterior facets")
    node_tags, indices = np.unique(np.concatenate(faces), return_inverse=True)
    local = indices.reshape(-1, width)
    edges = np.stack((local, np.roll(local, -1, axis=1)), axis=2).reshape(-1, 2)
    unordered = np.sort(edges, axis=1)
    _, inverse, count = np.unique(unordered, axis=0, return_inverse=True, return_counts=True)
    signed = np.bincount(inverse.ravel(), np.sign(edges[:,1] - edges[:,0]))
    if np.any(count != 2) or np.any(signed != 0):
        raise quality_error("Residual shell is open or inconsistently oriented", volume=volume)
    return node_tags, xyz[point_indices(tags, node_tags)], local


def _wall_direction(xyz, faces):
    """Fit a common inward offset to the incident tangent planes at each vertex."""
    pts = xyz[faces]
    du, dv = pts[:,1]-pts[:,0], pts[:,-1]-pts[:,0]
    if faces.shape[1] == 4:
        du, dv = pts[:,2]-pts[:,0], pts[:,3]-pts[:,1]
    normals = np.cross(du, dv)
    normals /= np.linalg.norm(normals, axis=1)[:,None]
    gram = np.zeros((len(xyz),3,3))
    rhs = np.zeros_like(xyz)
    local_h = np.full(len(xyz), np.inf)
    for i in range(faces.shape[1]):
        node = faces[:,i]
        a = pts[:,i-1] - pts[:,i]
        b = pts[:,(i+1) % faces.shape[1]] - pts[:,i]
        angle = np.arctan2(np.linalg.norm(np.cross(a,b), axis=1), (a*b).sum(1))
        np.add.at(gram, node, angle[:,None,None] * normals[:,:,None] * normals[:,None,:])
        np.add.at(rhs, node, -angle[:,None] * normals)
        np.minimum.at(local_h, node, np.minimum(np.linalg.norm(a, axis=1), np.linalg.norm(b, axis=1)))
    # Near-coplanar facet normals define a tangent plane, not a thin wedge.
    inverse = np.linalg.pinv(gram, rcond=.025, hermitian=True)
    ray = (inverse @ rhs[:,:,None])[:,:,0]
    length = np.linalg.norm(ray, axis=1)
    if np.any(length <= .1) or not np.isfinite(length).all():
        raise quality_error("No consistent inward wall normal")
    return ray / length[:,None], length, local_h, np.eye(3) - inverse @ gram


def _transport_tangent(outer, inner, faces, projector):
    """Extend feature-edge miter displacements into the incident face charts."""
    src = faces.ravel()
    dst = np.roll(faces, -1, axis=1).ravel()
    count = np.bincount(src, minlength=len(outer))
    offset = inner - outer
    prescribed = offset - (projector @ offset[:,:,None])[:,:,0]
    for _ in range(24):
        average = np.column_stack([np.bincount(src, offset[dst, i]) for i in range(3)]) / count[:,None]
        offset = prescribed + (projector @ average[:,:,None])[:,:,0]
    return outer + offset


def _opposed_chords(xyz, triangles):
    from . import kernel_bridge

    points = xyz[triangles]
    inward = np.cross(points[:,2]-points[:,0], points[:,1]-points[:,0])
    length = np.linalg.norm(inward, axis=1)
    if np.any(length == 0):
        raise quality_error("Collapsed facet on inward wall front")
    inward /= length[:,None]
    distance = kernel_bridge.bvh_chords(xyz, triangles, points.mean(1), inward,
                                        2 * np.linalg.norm(xyz.max(0)-xyz.min(0)),
                                        min_distance=np.finfo(float).eps * max(1., np.abs(xyz).max()) * 32)
    return points, inward, distance


def _clearance(xyz, faces, local_h):
    triangles = _triangulate(xyz, faces)
    _, _, distance = _opposed_chords(xyz, triangles)
    if not np.isfinite(distance).all() or np.any(distance < .65 * local_h[triangles].min(1)):
        raise quality_error("Insufficient clearance across residual cavity",
                            minimum=float(distance.min()))
    return triangles


_WEDGE_CORNERS = tuple(_corner_frames(np.array([
    [0.,0.,-1.], [1.,0.,-1.], [0.,1.,-1.], [0.,0.,1.], [1.,0.,1.], [0.,1.,1.],
])))


def _failed_wall_columns(outer, inner):
    """Check inner angles and both actual three-dimensional wedge stations."""
    edges = np.roll(inner, -1, axis=1) - inner
    lengths = np.linalg.norm(edges, axis=2)
    unit = edges / lengths[:,:,None]
    angles = (-unit * np.roll(unit,1,axis=1)).sum(2)
    bad = ((angles.max(1) > np.cos(np.deg2rad(25.))) |
           (lengths.max(1) > 4*lengths.min(1)))
    middle = .5*(outer + inner)
    for low, high in ((inner,middle),(middle,outer)):
        wedge = np.concatenate((low,high), axis=1)
        for corner, neighbors in _WEDGE_CORNERS:
            directions = wedge[:,neighbors] - wedge[:,corner,None,:]
            directions /= np.linalg.norm(directions, axis=2)[:,:,None]
            det = np.linalg.det(directions)
            bad |= ~np.isfinite(det) | (det < .20)
    return bad


def _opposing_vertices(points, faces, inward, distance, failed, tolerance):
    """Locate the facet hit by each failed *finite* native BVH clearance ray."""
    vertices = set()
    lower = points.min(1) - tolerance
    upper = points.max(1) + tolerance
    for hit in points[failed].mean(1) + inward[failed]*distance[failed,None]:
        candidates = np.flatnonzero(((lower <= hit) & (hit <= upper)).all(1))
        for facet in candidates:
            relative = hit - points[facet]
            if abs(relative[0] @ inward[facet]) > tolerance:
                continue
            edges = np.roll(points[facet], -1, axis=0) - points[facet]
            side = np.cross(edges, relative) @ -inward[facet]
            if np.all(side >= -tolerance*np.linalg.norm(edges,axis=1)):
                vertices.update(faces[facet])
    return vertices


def _limit_triangular_front(outer, proposed, faces, local_h, tangent=None):
    """Backtrack connected wall columns using their real opposed-surface chords."""
    from . import kernel_bridge

    displacement = proposed - outer
    length = np.linalg.norm(displacement, axis=1)
    if np.any(length == 0):
        raise quality_error("Vanishing requested wall column")
    diameter = np.linalg.norm(np.ptp(outer, axis=0))
    epsilon = 32*np.finfo(float).eps*max(1., np.abs(outer).max())
    chords = kernel_bridge.bvh_chords(outer, faces, outer, displacement, 2*diameter, min_distance=epsilon)
    if not np.isfinite(chords).all():
        raise quality_error("Transported wall direction has no opposed material intersection")
    ray_limit = .32 * chords / length
    scale = np.ones(len(outer))
    outer_faces = outer[faces]
    normals = np.cross(outer_faces[:,1]-outer_faces[:,0],outer_faces[:,2]-outer_faces[:,0])
    normals /= np.linalg.norm(normals,axis=1)[:,None]
    # Each incident wall imposes its own lower bound on this column's length.
    # Backtracking the opposite wall must not move an already short column
    # through that bound. A feasible tangential displacement can still exist.
    total_depth = -np.einsum("fvi,fi->fv", displacement[faces], normals)
    if np.any(total_depth <= 0):
        raise quality_error("A proposed wall column leaves its incident material")
    minimum = np.zeros(len(outer))
    for column in range(faces.shape[1]):
        node = faces[:,column]
        np.maximum.at(minimum, node, (local_h[node] / 8) / total_depth[:,column])
    maximum = np.minimum(1., ray_limit)
    if np.any(minimum > maximum):
        raise quality_error("Backtracking exhausted local wall thickness",
                            minimum_layer_ratio=float(np.min(maximum / minimum) / 16))
    # Leave room for cancellation in the absolute coordinates used below.
    minimum = np.minimum(maximum, minimum * (1 + 1e-8))
    src, dst = faces.ravel(), np.roll(faces,-1,axis=1).ravel()
    for _ in range(32):
        pinned = np.any(scale < minimum)
        scale = np.maximum(scale, minimum)
        inner = outer + np.minimum(scale,ray_limit)[:,None]*displacement
        if pinned:
            from .wall_front import relax_columns

            if tangent is None:
                tangent = _wall_direction(outer, faces)[3]
            inner = relax_columns(outer, inner, faces, normals, local_h, tangent, _WEDGE_CORNERS)
        points, inward, distance = _opposed_chords(inner,faces)
        # Finite backtracking must leave resolvable positive normal thickness
        # for both layers. They equally share the combined normal displacement.
        normal_depth = ((outer_faces-points)*normals[:,None,:]).sum(2)
        if np.any(normal_depth < local_h[faces]/8):
            raise quality_error("Backtracking exhausted local wall thickness",
                                minimum_layer_ratio=float((normal_depth/local_h[faces]).min()/2))
        short = distance < .65*local_h[faces].min(1)
        bad = _failed_wall_columns(outer_faces,points) | short | ~np.isfinite(distance)
        if not np.any(bad):
            check_surface(.5*(outer+inner),faces)
            return inner
        nodes = set(faces[bad].ravel())
        nodes.update(_opposing_vertices(points,faces,inward,distance,short,1e-10*diameter))
        scale[list(nodes)] *= .85
        # Propagate a local step cut to its one-ring until adjacent columns'
        # fractions of their original requested heights differ by at most 1/5.
        for _ in range(6):
            bounded = scale.copy()
            np.minimum.at(bounded,src,scale[dst]+.2)
            np.minimum.at(bounded,dst,scale[src]+.2)
            if np.array_equal(bounded,scale):
                break
            scale = bounded
    raise quality_error("No collision-free two-layer front satisfied the surface and wedge gates")


def _append_nodes(mesh, volume, xyz):
    first = mesh.getMaxNodeTag() + 1
    ids = np.arange(first, first + len(xyz), dtype=np.uint64)
    if len(ids):
        mesh.addNodes(3, volume, ids, xyz.ravel())
    return ids


def fill_residual(gmsh, volume, size, mode, solver_target):
    from . import kernel_bridge

    tied = mode == "tied"
    if not tied and solver_target == "opencourant":
        raise PrepError("solver_element_unsupported", "A residual OpenCourant volume requires tied mode")
    outer_tags, outer, faces = _surface_rows(gmsh, volume, 4 if tied else 3, size)
    check_surface(outer, faces)
    if not tied:
        from .wall_refine import refine_opposed_skin

        outer_tags, outer, faces = refine_opposed_skin(gmsh, volume, outer_tags, outer, faces)
    inward, miter, local_h, tangent = _wall_direction(outer, faces)
    triangles = _triangulate(outer, faces)
    eps = 32*np.finfo(float).eps*max(1., np.abs(outer).max())
    diameter = np.linalg.norm(outer.max(0)-outer.min(0))
    clear = kernel_bridge.bvh_chords(outer, triangles, outer, inward, 2*diameter, min_distance=eps)
    if not np.isfinite(clear).all():
        raise quality_error("Inward vertex ray left the material without a wall intersection")
    # Keep room for two structural layers and the residual PLC even when
    # opposite sides grow towards each other.
    requested = np.minimum(local_h, size) * np.minimum(miter, 2.)
    inner = kernel_bridge.bl_advance(outer, inward, requested, clear, fraction=.32)
    inner = _transport_tangent(outer, inner, faces, tangent)
    thickness = np.linalg.norm(inner - outer, axis=1)
    if tied:
        inner = planarize(inner, faces, .3 * thickness)
    else:
        inner = _limit_triangular_front(outer, inner, faces, local_h, tangent)
    check_surface(inner, faces)
    facets = _clearance(inner, faces, local_h)
    check_surface(inner, facets)
    core, tetra = fill_plc(gmsh, inner, facets)
    if not tied:
        from .front_opt import improve_front

        core, tetra = improve_front(outer, facets, local_h, core, tetra)
        inner = core[:len(outer)]
        check_surface((outer + inner) * .5, faces)
        check_surface(inner, faces)
        _clearance(inner, faces, local_h)
    mesh = gmsh.model.mesh
    middle = _append_nodes(mesh, volume, (inner+outer)/2)
    inner_ids = _append_nodes(mesh, volume, inner)
    family = 5 if tied else 6
    for bottom, top in ((middle, outer_tags), (inner_ids, middle)):
        cells = np.hstack((bottom[faces], top[faces]))
        mesh.addElementsByType(volume, family, [], cells.ravel())
    core_skin_ids = _append_nodes(mesh, volume, inner) if tied else inner_ids
    core_ids = np.concatenate((core_skin_ids, _append_nodes(mesh, volume, core[len(inner):])))
    mesh.addElementsByType(volume, 4, [], core_ids[tetra].ravel())
    if tied:
        return TieSkin(volume, inner_ids[faces], core_skin_ids[facets])
    return None
