"""Surface and native quadrature checks in the physical mesh frame."""

from itertools import product

import numpy as np

from caelab_prep.cae_core.errors import PrepError


def quality_error(reason, **details):
    return PrepError("mesh_quality_rejected", reason, details)


def point_table(gmsh):
    tags, xyz, _ = gmsh.model.mesh.getNodes(returnParametricCoord=False)
    order = np.argsort(tags)
    tags = np.asarray(tags)[order]
    xyz = np.asarray(xyz).reshape(-1, 3)[order]
    if not len(tags) or len(np.unique(tags)) != len(tags) or not np.isfinite(xyz).all():
        raise quality_error("Mesh contains missing, repeated or nonfinite nodes")
    return tags, xyz


def point_indices(tags, nodes):
    indices = np.searchsorted(tags, nodes)
    if np.any(indices == len(tags)) or not np.array_equal(tags[indices], nodes):
        raise quality_error("Element refers to a missing node")
    return indices


def check_surface(xyz, faces):
    """Test face orientation, adjacent edge lengths and corner angles."""
    if not len(faces):
        raise quality_error("Empty surface footprint")
    for offset in range(0, len(faces), 8192):
        corners = xyz[faces[offset:offset + 8192]]
        edges = np.roll(corners, -1, axis=1) - corners
        lengths = np.linalg.norm(edges, axis=2)
        if not np.isfinite(lengths).all() or np.any(lengths <= 0):
            raise quality_error("Zero or nonfinite surface edge")
        ratios = lengths / np.roll(lengths, 1, axis=1)
        worst_ratio = np.maximum(ratios, 1 / ratios).max()
        if worst_ratio > 4.0:
            raise quality_error("Surface edge gradation exceeds 4", ratio=float(worst_ratio))
        unit = edges / lengths[:, :, None]
        previous = np.roll(unit, 1, axis=1)
        if faces.shape[1] == 3:
            angle = np.rad2deg(np.arccos(np.clip((-previous * unit).sum(2), -1, 1))).min()
            if angle < 25:
                raise quality_error("Cavity triangle angle is below 25 degrees", angle=float(angle))
        elif faces.shape[1] == 4:
            turns = np.cross(previous, unit)
            area_normal = np.cross(corners[:, 2] - corners[:, 0], corners[:, 3] - corners[:, 1])
            norm = np.linalg.norm(area_normal, axis=1)
            if np.any(norm == 0):
                raise quality_error("Folded quadrilateral footprint")
            sj = (turns * (area_normal / norm[:, None])[:, None]).sum(2).min()
            if sj < .40:
                raise quality_error("Quadrilateral corner scaled Jacobian is below 0.40", minimum=float(sj))
        else:
            raise quality_error("Unsupported cavity footprint", corners=faces.shape[1])


def _solid_rule(corners):
    line = np.polynomial.legendre.leggauss(3)[0]
    if corners == 8:
        return np.array(list(product(line, repeat=3)))
    if corners == 6:
        return np.array([(r, s, t) for r, s in ((1/6, 1/6), (2/3, 1/6), (1/6, 2/3)) for t in line])
    b = (5 - np.sqrt(5)) / 20
    a = 1 - 3*b
    return np.array([[b,b,b], [a,b,b], [b,a,b], [b,b,a]])


def _shell_scores(pts):
    corners = pts.shape[1]
    tangent = np.roll(pts,-1,axis=1) - pts
    length = np.linalg.norm(tangent,axis=2)
    if np.any(length <= 0) or np.any(length.max(1) > 5*length.min(1)):
        raise quality_error("Invalid shell edge aspect ratio")
    tangent /= length[:,:,None]
    prior = np.roll(tangent,1,axis=1)
    turns = np.cross(prior,tangent)
    angle = np.rad2deg(np.arccos(np.clip((-prior*tangent).sum(2),-1,1)))
    ideal = 60. if corners == 3 else 90.
    if np.maximum((angle-ideal)/(180-ideal), (ideal-angle)/ideal).max() > .65:
        raise quality_error("Excessive shell equiangular skew")
    normal = np.cross(pts[:,1]-pts[:,0], pts[:,2]-pts[:,0])
    if corners == 4:
        normal += np.cross(pts[:,2]-pts[:,0],pts[:,3]-pts[:,0])
        for diag in (0,1):
            q = np.roll(pts,diag,axis=1)
            first = np.cross(q[:,1]-q[:,0],q[:,2]-q[:,0])
            second = np.cross(q[:,2]-q[:,0],q[:,3]-q[:,0])
            norms = np.linalg.norm(first,axis=1)*np.linalg.norm(second,axis=1)
            if np.any(norms <= 0) or np.any((first*second).sum(1) < np.cos(np.deg2rad(15.))*norms):
                raise quality_error("Shell quadrilateral exceeds 15 degree warp")
    norms = np.linalg.norm(normal,axis=1)
    if np.any(norms <= 0):
        raise quality_error("Collapsed shell")
    return (turns*(normal/norms[:,None])[:,None]).sum(2).min(1)


_EDGES = {
    4: ((0,1),(1,2),(2,0),(0,3),(1,3),(2,3)),
    6: ((0,1),(1,2),(2,0),(3,4),(4,5),(5,3),(0,3),(1,4),(2,5)),
    8: ((0,1),(1,2),(2,3),(3,0),(4,5),(5,6),(6,7),(7,4),(0,4),(1,5),(2,6),(3,7)),
}


def _corner_frames(ref):
    for i in range(len(ref)):
        neighbors = [b if a == i else a for a, b in _EDGES[len(ref)] if i in (a, b)]
        if np.linalg.det(ref[neighbors] - ref[i]) < 0:
            neighbors[0], neighbors[1] = neighbors[1], neighbors[0]
        yield i, neighbors


_FACE_CYCLES = {
    4: ((0,2,1),(0,1,3),(1,2,3),(2,0,3)),
    6: ((0,2,1),(3,4,5),(0,1,4,3),(1,2,5,4),(2,0,3,5)),
    8: ((0,3,2,1),(4,5,6,7),(0,1,5,4),(1,2,6,5),(2,3,7,6),(3,0,4,7)),
}


def _single_faces(rows):
    """Return exposed cycles. Interior cycles must occur twice in opposite order."""
    width = rows.shape[1]
    if np.any(np.diff(np.sort(rows, axis=1), axis=1) == 0):
        raise quality_error("Repeated vertex in solid boundary cycle")
    start = np.argmin(rows, axis=1)
    positions = (start[:,None] + np.arange(width)) % width
    rotated = np.take_along_axis(rows, positions, axis=1)
    reverse = rotated[:, [0, *range(width-1, 0, -1)]]
    sign = rotated[:,1] < reverse[:,1]
    canonical = np.where(sign[:,None], rotated, reverse)
    order = np.lexsort(canonical.T)
    paired = (canonical[order[1:]] == canonical[order[:-1]]).all(axis=1)
    if np.any(paired[1:] & paired[:-1]) or np.any(paired & (sign[order[1:]] == sign[order[:-1]])):
        raise quality_error("Nonmanifold face or inconsistent solid winding")
    single = ~(np.r_[False, paired] | np.r_[paired, False])
    return rows[order[single]]


def audit_incidence(gmsh, ties=(), *, check_cad=True):
    """Account for exposed cycles using the CAD shell and declared interface traces."""
    from collections import defaultdict

    model = gmsh.model
    if model.getDimension() != 3:
        return
    mesh = model.mesh
    kinds, ids, nodes = mesh.getElements(3)
    rows = defaultdict(list)
    master_ids = defaultdict(set)
    for tie in ties:
        for e, side in tie.master_element_sides:
            master_ids[int(e)].add(side)
    masters = set()
    for kind, eids, flat in zip(kinds, ids, nodes, strict=True):
        _, _, _, width, _, n = mesh.getElementProperties(kind)
        if n not in _FACE_CYCLES:
            raise quality_error("Unsupported solid in topology audit", gmsh_type=int(kind))
        cells = flat.reshape(-1, width)
        for cycle in _FACE_CYCLES[n]:
            rows[len(cycle)].append(cells[:, cycle])
        if master_ids:
            for i in np.flatnonzero(np.isin(eids, list(master_ids))):
                for side in master_ids[int(eids[i])]:
                    face = cells[i, list(_FACE_CYCLES[n][side-1])]
                    masters.add(tuple(sorted(face)))
    exposed = {n: _single_faces(np.concatenate(blocks)) for n, blocks in rows.items()}
    if not check_cad:
        return
    tags, xyz = point_table(gmsh)
    # Copies at a declared interface can also lie on the external CAD boundary.
    alias = np.unique(xyz, axis=0, return_inverse=True)[1].ravel() if ties else None

    def keys(faces):
        array = faces if alias is None else alias[point_indices(tags, faces)]
        return np.sort(array, axis=1)

    expected = defaultdict(set)
    for _, face in model.getEntities(2):
        if len(model.getAdjacencies(2, face)[0]) != 1:
            continue
        kinds, _, nodes = mesh.getElements(2, face)
        if not len(kinds):
            raise quality_error("Missing CAD boundary footprint", surface=face)
        for kind, flat in zip(kinds, nodes, strict=True):
            _, _, _, width, _, n = mesh.getElementProperties(kind)
            expected[n].update(map(tuple, keys(flat.reshape(-1,width)[:,:n])))
    slaves = [set(tie.slave_node_tags) for tie in ties]
    for width in expected.keys() | exposed.keys():
        faces = exposed.get(width, np.empty((0,width), dtype=np.uint64))
        seen = set()
        extra = 0
        for face, key in zip(faces, map(tuple, keys(faces)), strict=True):
            if key in expected[width]:
                extra += key in seen
                seen.add(key)
            elif tuple(sorted(face)) not in masters and not any(all(n in group for n in face) for group in slaves):
                extra += 1
        if extra or seen != expected[width]:
            raise quality_error("Unpaired solid faces do not tile the CAD boundary",
                                corners=width, missing=len(expected[width]-seen), extra=extra)


def _volume_quadrature(mesh, kind, order, width):
    local, weights = mesh.getIntegrationPoints(kind, "Gauss2" if order == 1 else "Gauss5")
    _, gradients, _ = mesh.getBasisFunctions(kind, local, "GradLagrange")
    return np.asarray(gradients).reshape(-1, width, 3), weights


def _integrate_volumes(relative, rule):
    gradients, weights = rule
    jac = np.einsum("gnr,cnd->cgrd", gradients, relative, optimize=True)
    volumes = np.linalg.det(jac) @ weights
    if not np.isfinite(volumes).all() or np.any(volumes <= 0):
        raise quality_error("Invalid solid volume")
    return volumes


def audit_reopened_model(gmsh):
    """Check quadratic Jacobian signs across each cell and recover solid volume."""
    dimension = gmsh.model.getDimension()
    mesh = gmsh.model.mesh
    if dimension == 3:
        tags, xyz = point_table(gmsh)
    kinds, element_blocks, node_blocks = mesh.getElements(dimension)
    total_volume = 0.0
    for kind, ids, flat in zip(kinds, element_blocks, node_blocks, strict=True):
        _, _, order, width, _, _ = mesh.getElementProperties(kind)
        if order == 2:
            # Gmsh bounds the signed polynomial Jacobian over the full cell,
            # covering both interpolation nodes and integration points.
            low = mesh.getElementQualities(ids, "minDetJac")
            high = mesh.getElementQualities(ids, "maxDetJac")
            valid = np.isfinite(low) & np.isfinite(high) & (low > 0) & (low <= high)
            if not valid.all():
                first = np.flatnonzero(~valid)[0]
                minimum = float(low[first]) if np.isfinite(low[first]) else None
                raise quality_error("Invalid quadratic element Jacobian",
                                    element_id=int(ids[first]), minimum=minimum)
        if dimension != 3:
            continue
        rule = _volume_quadrature(mesh, kind, order, width)
        conn = point_indices(tags, np.asarray(flat).reshape(-1, width))
        for first in range(0, len(conn), 8192):
            points = xyz[conn[first:first + 8192]]
            total_volume += float(_integrate_volumes(points - points[:, :1], rule).sum())
    return total_volume


def audit_current_model(gmsh, solver_target, order, size):
    """Validate every published family, including actual native determinants."""
    from . import kernel_bridge

    mesh = gmsh.model.mesh
    dim = gmsh.model.getDimension()
    kinds, element_blocks, node_blocks = mesh.getElements(dim)
    supported = {1: {2, 3, 4, 5, 6}, 2: {9, 16, 11, 17, 18}}[order].copy()
    if solver_target == "opencourant":
        supported.difference_update((6, 18))
    if not len(kinds) or not set(kinds).issubset(supported):
        raise PrepError("solver_element_unsupported", "Unsupported or empty element family",
                        {"gmsh_types": list(map(int, kinds))})
    tags, xyz = point_table(gmsh)
    total_volume = 0.0
    min_sj = 1.0
    raw_scores = []
    raw_integral = norm_integral = 0.
    for kind, ids, flat in zip(kinds, element_blocks, node_blocks, strict=True):
        _, _, _, width, ref, corners = mesh.getElementProperties(kind)
        conn = point_indices(tags, np.asarray(flat).reshape(-1, width))
        if dim == 2:
            scores = _shell_scores(xyz[conn[:,:corners]])
            raw_scores.append(scores)
            values = np.asarray(mesh.getElementQualities(ids, "minDetJac"))
            if not np.isfinite(values).all() or values.min() <= 0:
                raise quality_error("Singular shell mapping")
            min_sj = min(min_sj, float(scores.min()))
            continue
        rule = _solid_rule(corners)
        components, deriv, orientations = mesh.getBasisFunctions(kind, rule.ravel(), "GradLagrange")
        if components != 3 or orientations != 1:
            raise quality_error("Unsupported element basis", gmsh_type=int(kind))
        gradients = np.asarray(deriv).reshape(-1, width, 3)
        volume_rule = _volume_quadrature(mesh, kind, order, width)
        frames = tuple(_corner_frames(np.asarray(ref).reshape(-1, 3)[:corners]))
        low, high = kernel_bridge.gauss_audit(xyz, conn, gradients)
        if np.any(low <= 0) or (order == 2 and np.any(low < .15 * high)):
            raise quality_error("Invalid solid Gauss Jacobian", gmsh_type=int(kind),
                                min_determinant=float(low.min()))
        for first in range(0, len(conn), 8192):
            subset = conn[first:first + 8192]
            points = xyz[subset[:, :corners]]
            raw = np.ones(len(points))
            for vertex, neighbors in frames:
                axes = points[:, neighbors] - points[:, vertex:vertex+1]
                lengths = np.linalg.norm(axes, axis=2)
                if np.any(lengths <= 0):
                    raise quality_error("Coincident solid corners")
                if solver_target == "opencourant" and lengths.min() < .15 * size:
                    raise quality_error("Explicit mesh edge below timestep floor", length=float(lengths.min()))
                axes /= lengths[:, :, None]
                raw = np.minimum(raw, (np.cross(axes[:, 0], axes[:, 1]) * axes[:, 2]).sum(1))
            min_sj = min(min_sj, float(raw.min()))
            # A corner triangulation changes the enclosed volume of warped
            # brick faces. Integrate the actual isoparametric mapping.
            relative = xyz[subset] - points[:, :1]
            volumes = _integrate_volumes(relative, volume_rule)
            if corners == 8:
                center = np.stack((relative[:,[1,2,5,6]].sum(1)-relative[:,[0,3,4,7]].sum(1),
                                   relative[:,[2,3,6,7]].sum(1)-relative[:,[0,1,4,5]].sum(1),
                                   relative[:,4:8].sum(1)-relative[:,:4].sum(1)),axis=1)
                center /= np.linalg.norm(center,axis=2,keepdims=True)
                normalized = np.minimum(raw,np.linalg.det(center))
            else:
                normalized = raw * (np.sqrt(2.) if corners == 4 else 2/np.sqrt(3.))
            total_volume += float(volumes.sum())
            raw_integral += float(raw @ volumes)
            norm_integral += float(normalized @ volumes)
            raw_scores.append(raw)
        det = np.asarray(mesh.getElementQualities(ids, "minDetJac"))
        if not np.isfinite(det).all() or np.any(det <= 0):
            raise quality_error("Nonpositive Bernstein Jacobian bound", minimum=float(det.min()))
    if dim == 3 and min_sj < .20:
        raise quality_error("Solid corner scaled Jacobian is below 0.20", minimum=min_sj)
    if dim == 3:
        tail = float(np.quantile(np.concatenate(raw_scores), .01))
        average = raw_integral / total_volume
        normalized = norm_integral / total_volume
        if tail < .40 or average < .70 or not (normalized >= .75):
            raise quality_error("Solid quality distribution falls below release bounds",
                                p01=tail, raw_mean=average, verdict_mean=normalized)
    else:
        scores = np.concatenate(raw_scores)
        if min_sj < .35 or np.quantile(scores,.01) < .55 or scores.mean() < .80:
            raise quality_error("Shell corner quality falls below release bounds", minimum=min_sj)
    return total_volume, min_sj


def _audit_file():
    import sys
    import gmsh
    from .order2 import check_edge_roles

    path, target, order, size = sys.argv[1:]
    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("General.NumThreads", 1)
        gmsh.option.setNumber("Mesh.CrossFieldClosestPoint", 1)
        gmsh.open(path)
        if int(order) == 2:
            check_edge_roles(gmsh)
        audit_incidence(gmsh, check_cad=False)
        audit_current_model(gmsh, target, int(order), float(size))
    finally:
        gmsh.finalize()


if __name__ == "__main__":
    _audit_file()
