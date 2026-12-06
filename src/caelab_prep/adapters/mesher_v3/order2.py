"""Elevate on CAD-classified edges and check global midside incidence."""

import numpy as np

from .quality_audit import (_FACE_CYCLES, _single_faces, _solid_rule, point_indices,
                            point_table, quality_error)


def check_edge_roles(gmsh):
    mesh = gmsh.model.mesh
    dimension = gmsh.model.getDimension()
    groups = []
    for kind in mesh.getElementTypes(dimension):
        edges = np.asarray(mesh.getElementEdgeNodes(kind)).reshape(-1, 3)
        groups.append(np.column_stack((np.sort(edges[:, :2], axis=1), edges[:,2])))
    if not groups:
        raise quality_error("No quadratic edges to audit")
    edges = np.unique(np.concatenate(groups), axis=0)
    if np.any(np.all(edges[1:, :2] == edges[:-1, :2], axis=1)):
        raise quality_error("Conflicting midsides on the same topological edge")
    if len(np.unique(edges[:,2])) != len(edges) or np.intersect1d(edges[:,2], edges[:,:2]).size:
        raise quality_error("A midside occupies multiple edge or vertex roles")


def elevate(gmsh):
    """Use the OCC entity classification at the time interpolation nodes are created."""
    from .trim_sag import project_trim_midsides

    gmsh.option.setNumber("Mesh.SecondOrderIncomplete", 1)
    gmsh.option.setNumber("Mesh.SecondOrderLinear", 0)
    gmsh.option.setNumber("Mesh.Renumber", 0)
    gmsh.model.mesh.setOrder(2)
    project_trim_midsides(gmsh)
    check_edge_roles(gmsh)


def _repair_midside_stars(mesh, tags, xyz, movable, star, grade):
    """Move a free midside only when the worst determinant of its full star improves."""
    from .kernel_bridge import gauss_audit

    incidence = {}
    for node in movable:
        incident = []
        vertices = []
        for ids, conn, corners, grad in star:
            hit = (conn == node).any(1)
            if hit.any():
                rows = conn[hit]
                local, inverse = np.unique(rows, return_inverse=True)
                incident.append((ids[hit], local, inverse.reshape(rows.shape), grad))
                vertices.append(rows[:, :corners].ravel())
        incidence[node] = incident, np.unique(np.concatenate(vertices))

    def margin(incident):
        worst = np.inf
        for ids, local, conn, grad in incident:
            lo, hi = gauss_audit(xyz[local], conn, grad)
            scale = np.maximum(np.abs(hi), np.finfo(float).tiny)
            bound = mesh.getElementQualities(ids, "minDetJac")
            worst = min(worst, (lo / scale - .15).min(), (bound / scale).min())
        return worst

    def put(node, point):
        xyz[node] = point
        mesh.setNode(int(tags[node]), point, [])

    for _ in range(5):
        moved = False
        for node, (incident, vertices) in incidence.items():
            initial = margin(incident)
            if initial > 0:
                continue
            anchor = xyz[node].copy()
            delta = xyz[vertices] - anchor
            lengths = np.linalg.norm(delta, axis=1)
            valid = lengths > np.finfo(float).tiny
            if not valid.any():
                continue
            directions = delta[valid] / lengths[valid, None]
            steps = np.median(lengths[valid]) * np.array([.03, .09, .18, .30])
            offsets = np.vstack((directions, -directions))[:, None, :] * steps[None, :, None]
            best, chosen = initial, anchor
            for trial in anchor + offsets.reshape(-1, 3):
                put(node, trial)
                value = margin(incident)
                if value > best:
                    best, chosen = value, trial
                if value > 1e-6:
                    break
            put(node, chosen)
            moved |= best > initial + 1e-9
        if grade()[0]:
            return True
        if not moved:
            break
    return False


def repair_interior(gmsh):
    """Extend prescribed CAD edge curvature into an affected interior node star.

    Accept updates against both native quadrature and the Bernstein lower
    bound. The boundary of each disconnected trace is fixed in space.
    """
    from collections import defaultdict
    from .kernel_bridge import gauss_audit

    model = gmsh.model
    if model.getDimension() != 3:
        return
    mesh = model.mesh
    tags, xyz = point_table(gmsh)
    kinds, elements, connectivity = mesh.getElements(3)
    blocks, suspects = [], []

    def barrier(ids, conn, gradients):
        lo, hi = gauss_audit(xyz,conn,gradients)
        bound = np.asarray(mesh.getElementQualities(ids,"minDetJac"))
        scale = np.maximum(np.abs(hi),np.finfo(float).tiny)
        valid = (bound > 0) & (lo > 0) & (lo >= .15 * hi)
        margin = np.minimum(bound/scale, lo/scale-.15)
        return valid, margin

    for kind, ids, flat in zip(kinds,elements,connectivity,strict=True):
        _, _, _, width, _, corners = mesh.getElementProperties(kind)
        conn = point_indices(tags, flat.reshape(-1,width))
        _, deriv, _ = mesh.getBasisFunctions(kind,_solid_rule(corners).ravel(),"GradLagrange")
        grad = deriv.reshape(-1,width,3)
        ok, _ = barrier(ids, conn, grad)
        if not np.all(ok):
            suspects.append(conn[~ok,corners:].ravel())
        blocks.append((ids,conn,corners,grad))
    if not suspects:
        return

    edges = np.unique(np.concatenate([mesh.getElementEdgeNodes(k).reshape(-1,3)
                                      for k in kinds]),axis=0)
    midpoint = point_indices(tags,edges[:,2])
    chord = xyz.copy()
    ends = point_indices(tags,edges[:,:2])
    chord[midpoint] = (xyz[ends[:,0]] + xyz[ends[:,1]])*.5
    frozen = np.ones(len(tags),dtype=bool)
    interior = mesh.getNodes(3,returnParametricCoord=False)[0]
    frozen[point_indices(tags,interior)] = False
    rows = defaultdict(list)
    for _,conn,corners,_ in blocks:
        for face in _FACE_CYCLES[corners]:
            rows[len(face)].append(conn[:,face])
    exterior_edges = set()
    for group in rows.values():
        faces = _single_faces(np.concatenate(group))
        for side in range(faces.shape[1]):
            pairs = np.sort(faces[:,[side, (side+1)%faces.shape[1]]],axis=1)
            exterior_edges.update(map(tuple,pairs))
    for pair, mid in zip(np.sort(ends,axis=1),midpoint,strict=True):
        if tuple(pair) in exterior_edges:
            frozen[mid] = True
    movable = np.unique(np.concatenate(suspects))
    movable = movable[~frozen[movable]]
    if not len(movable):
        raise quality_error("Quadratic determinant failure is bounded by prescribed CAD or interface nodes")

    star = []
    for ids,conn,corners,grad in blocks:
        hit = np.isin(conn[:,corners:],movable).any(axis=1)
        if hit.any():
            star.append((ids[hit],conn[hit],corners,grad))
    initial = xyz[movable].copy()
    curve = xyz - chord
    # Harmonic extension of the known midside deviations on adjoining cells.
    for _ in range(16):
        total, degree = np.zeros_like(curve), np.zeros(len(tags))
        for _,conn,corners,_ in star:
            mids = conn[:,corners:]
            mean = curve[mids].mean(axis=1)
            for node in mids.T:
                np.add.at(total,node,mean)
                np.add.at(degree,node,1)
        curve[movable] = total[movable] / degree[movable,None]

    def set_positions(values):
        xyz[movable] = values
        for tag,point in zip(tags[movable],values,strict=True):
            mesh.setNode(int(tag), point, [])

    def grade():
        best = np.inf
        accepted = True
        for ids,conn,_,grad in star:
            ok, margin = barrier(ids,conn,grad)
            accepted &= bool(ok.all())
            best = min(best,float(margin.min()))
        return accepted,best

    _, best = grade()
    chosen = initial
    for target in (chord[movable] + curve[movable], chord[movable]):
        for fraction in (1., .5, .25, .125):
            values = initial + fraction*(target-initial)
            set_positions(values)
            accepted, margin = grade()
            if accepted:
                return
            if margin > best:
                best, chosen = margin, values
    set_positions(chosen)
    if _repair_midside_stars(mesh, tags, xyz, movable, star, grade):
        return
    _, best = grade()
    raise quality_error("Quadratic interior curvature could not satisfy determinant bounds", margin=best)
