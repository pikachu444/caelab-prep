"""Classify a completed pipe grid on its original STEP faces and trim curves."""

import numpy as np

from ...cae_core.errors import PrepError
from .quality_audit import check_surface


def _children(model, dim, entity):
    return {tag for _, tag in model.getBoundary([(dim, entity)], oriented=False)}


def _trim_distances(model, curve, queries):
    """Distances to actual bounded CAD points, including both original vertices."""
    lo, hi = (v[0] for v in model.getParametrizationBounds(1, curve))
    ends = model.getValue(1, curve, [lo, hi]).reshape(2, 3)
    if model.getType(1, curve) == "Line":
        delta = ends[1] - ends[0]
        norm = delta @ delta
        t = np.clip((queries - ends[0]) @ delta / norm, 0.0, 1.0) if norm else np.zeros(len(queries))
        projected = ends[0] + t[:, None] * delta
    else:
        # Some Gmsh versions return unusable one-dimensional parameters
        # from getClosestPoint. Reparametrize its physical projection.
        closest, _ = model.getClosestPoint(1, curve, queries.ravel())
        param = model.getParametrization(1, curve, closest)
        projected = model.getValue(1, curve, np.clip(param, lo, hi)).reshape(-1, 3)
    distances = np.linalg.norm(projected - queries, axis=1)
    for point in ends:
        distances = np.fmin(distances, np.linalg.norm(queries - point, axis=1))
    return distances, ends


def _line_chain(model, curves, ends, p, tolerance):
    """Return endpoint carriers only for a connected, gap-free straight trim."""
    vector = p[1] - p[0]
    length = np.linalg.norm(vector)
    unit = vector / length
    segments = []
    for curve, endpoints in zip(curves, ends):
        if model.getType(1, curve) != "Line":
            continue
        s = (endpoints - p[0]) @ unit
        if np.max(np.linalg.norm(endpoints - p[0] - s[:, None] * unit, axis=1)) > tolerance:
            continue
        order = np.argsort(s)
        a, b = s[order]
        if b < -tolerance or a > length + tolerance:
            continue
        vertices = _children(model, 1, curve)
        segments.append((a, b, curve, vertices))
    segments.sort(key=lambda interval: (interval[0], interval[1]))
    chain = []
    reached = 0.0
    for a, b, curve, vertices in segments:
        if b <= reached + tolerance:
            continue
        if a > reached + tolerance:
            break
        if chain and (abs(a - reached) > tolerance or not (chain[-1][3] & vertices)):
            break
        chain.append((a, b, curve, vertices))
        reached = b
        if reached >= length - tolerance:
            return chain[0][2], chain[-1][2]
    raise PrepError("invalid_candidate", "A pipe facet edge leaves the shared bounded STEP trims.")


def _match_seams(model, curves, corners, tolerance):
    """Return the full-edge carrier (zero for a chain) and each endpoint carrier."""
    n = len(corners)
    pts = np.vstack((corners.reshape(-1, 3), corners.mean(axis=1)))
    measurements = [_trim_distances(model, curve, pts) for curve in curves]
    distances = np.asarray([v[0] for v in measurements])
    common = np.all(distances[:, : 2 * n].reshape(len(curves), n, 2) <= tolerance, axis=2)
    pick = np.argmin(np.where(common, distances[:, 2 * n :], np.inf), axis=0)
    full = np.asarray(curves, dtype=np.intp)[pick]
    endpoint = np.broadcast_to(full[:, None], (n, 2)).copy()
    ends = [v[1] for v in measurements]
    for i in np.flatnonzero(~common.any(axis=0)):
        endpoint[i] = _line_chain(model, curves, ends, corners[i], tolerance)
        full[i] = 0
    return full, endpoint


def publish(gmsh, volume, points, hexes, h):
    model = gmsh.model
    mesh = model.mesh
    sides = ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7))
    faces = hexes[:, sides].reshape(-1, 4)
    _, first, counts = np.unique(np.sort(faces, axis=1), axis=0, return_index=True, return_counts=True)
    if np.any(counts > 2):
        raise PrepError("invalid_candidate", "Multiple pipe cells own one facet.")
    boundary = faces[first[counts == 1]]
    check_surface(points, boundary)
    nodes, inverse = np.unique(boundary, return_inverse=True)
    inverse = inverse.reshape(boundary.shape)
    tolerance = max(h * 1e-7, np.finfo(float).eps * max(1.0, np.abs(points).max()) * 256)
    face_tags = np.full(len(boundary), -1)
    surfaces = sorted(_children(model, 3, volume))
    dim = np.full(len(points), 3)
    entity = np.full(len(points), volume)
    xyz = points[nodes]
    for surface in surfaces:
        foot, _ = model.getClosestPoint(2, surface, xyz.ravel())
        close = np.linalg.norm(foot.reshape(-1, 3) - xyz, axis=1) <= tolerance
        candidates = np.flatnonzero(close[inverse].all(axis=1))
        if len(candidates):
            centers = points[boundary[candidates]].mean(axis=1)
            _, uv = model.getClosestPoint(2, surface, centers.ravel())
            trimmed = np.fromiter(
                (bool(model.isInside(2, surface, p, parametric=True)) for p in uv.reshape(-1, 2)), dtype=bool
            )
            candidates = candidates[trimmed]
        if not len(candidates) or (face_tags[candidates] != -1).any():
            raise PrepError("invalid_candidate", f"Missing or ambiguous pipe surface {surface}.")
        face_tags[candidates] = surface
        indices = boundary[candidates].ravel()
        dim[indices], entity[indices] = 2, surface
    if (face_tags == -1).any():
        raise PrepError("invalid_candidate", "A pipe skin facet misses its trimmed STEP surface.")

    segments = np.sort(np.stack((boundary, np.roll(boundary, -1, axis=1)), axis=2).reshape(-1, 2), axis=1)
    unique, owner = np.unique(segments, axis=0, return_inverse=True)
    by_edge = np.argsort(owner, kind="stable")
    if not np.all(np.bincount(owner) == 2):
        raise PrepError("invalid_candidate", "The generated pipe skin is open.")
    adjacent = np.sort(face_tags[by_edge.reshape(-1, 2) // 4], axis=1)
    seams = []
    for a, b in np.unique(adjacent, axis=0):
        if a == b:
            continue
        edges = unique[(adjacent[:, 0] == a) & (adjacent[:, 1] == b)]
        curves = sorted(_children(model, 2, a) & _children(model, 2, b))
        if not curves:
            raise PrepError("invalid_candidate", "Pipe patches lack a common STEP trim.")
        full, endpoint = _match_seams(model, curves, points[edges], tolerance)
        for curve in curves:
            subset = edges[full == curve]
            if len(subset):
                seams.append((curve, subset))
            indices = edges[endpoint == curve]
            dim[indices], entity[indices] = 1, curve

    tags = np.arange(len(points), dtype=np.uint64) + (int(mesh.getMaxNodeTag()) + 1)
    vertices = []
    for _, tag in model.getEntities(0):
        hits = np.flatnonzero(
            (dim == 1) & (np.linalg.norm(points - model.getValue(0, tag, []), axis=1) <= tolerance)
        )
        if len(hits) == 1:
            dim[hits], entity[hits] = 0, tag
            vertices.append((tag, tags[hits]))
    for d, e in np.unique(np.column_stack((dim, entity)), axis=0):
        selected = (dim == d) & (entity == e)
        coord = points[selected].ravel()
        uv = model.getParametrization(d, e, coord) if d in (1, 2) else []
        mesh.addNodes(d, e, tags[selected], coord, uv)
    for tag, ids in vertices:
        mesh.addElementsByType(tag, 15, [], ids)
    for curve, rows in seams:
        mesh.addElementsByType(curve, 1, [], tags[rows].ravel())
    for surface in surfaces:
        mesh.addElementsByType(surface, 3, [], tags[boundary[face_tags == surface]].ravel())
    mesh.addElementsByType(volume, 5, [], tags[hexes].ravel())


def elevate(gmsh):
    """Create one interpolation node per global edge, on its lowest CAD carrier."""
    model = gmsh.model
    mesh = model.mesh
    blocks, edge_lists, carriers = [], [], []
    for dim, linear, quadratic in ((1, 1, 8), (2, 3, 16), (3, 5, 17)):
        _, _, _, width, ref, corners = mesh.getElementProperties(quadratic)
        ref = ref.reshape(width, dim)
        pairs = []
        for target in ref[corners:]:
            hits = [
                (a, b)
                for a in range(corners)
                for b in range(a)
                if np.array_equal((ref[a] + ref[b]) * 0.5, target)
            ]
            if len(hits) != 1:
                raise PrepError("invalid_candidate", "Ambiguous reference edge in the quadratic basis.")
            pairs.append(hits[0])
        for _, entity in model.getEntities(dim):
            ids, nodes = mesh.getElementsByType(linear, entity)
            if not len(ids):
                continue
            conn = nodes.reshape(-1, corners)
            local_edges = np.sort(conn[:, pairs].reshape(-1, 2), axis=1)
            edge_lists.append(local_edges)
            carriers.append(np.tile([dim, entity], (len(local_edges), 1)))
            blocks.append((dim, entity, quadratic, ids, conn, len(pairs)))
    edges, first, inverse = np.unique(
        np.concatenate(edge_lists), axis=0, return_index=True, return_inverse=True
    )
    all_carriers = np.concatenate(carriers)
    carriers = all_carriers[first]
    # A straight seam crossing a split CAD vertex has no single owning
    # 1-D element. Recover its true midpoint carrier from the two faces.
    low_face, high_face = np.full(len(edges), np.iinfo(np.intp).max), np.zeros(len(edges), dtype=np.intp)
    on_surface = all_carriers[:, 0] == 2
    surface_edges = inverse.ravel()[on_surface]
    np.minimum.at(low_face, surface_edges, all_carriers[on_surface, 1])
    np.maximum.at(high_face, surface_edges, all_carriers[on_surface, 1])
    crossing = np.flatnonzero((carriers[:, 0] == 2) & (low_face != high_face))

    tags, xyz, _ = mesh.getNodes(returnParametricCoord=False)
    order = np.argsort(tags)
    ends = order[np.searchsorted(tags[order], edges)]
    mid = xyz.reshape(-1, 3)[ends].mean(axis=1)
    groups = np.column_stack((low_face[crossing], high_face[crossing]))
    for a, b in np.unique(groups, axis=0):
        selected = crossing[(groups[:, 0] == a) & (groups[:, 1] == b)]
        curves = sorted(_children(model, 2, int(a)) & _children(model, 2, int(b)))
        if not curves:
            raise PrepError("invalid_candidate", "A quadratic pipe edge has no common STEP trim.")
        # publish verified that the complete chord follows a connected straight
        # chain. Its midpoint can belong to a different segment than either end.
        distances = [_trim_distances(model, curve, mid[selected])[0] for curve in curves]
        carriers[selected, 0] = 1
        carriers[selected, 1] = np.asarray(curves)[np.argmin(distances, axis=0)]
    mid_tags = np.arange(len(edges), dtype=np.uint64) + (int(mesh.getMaxNodeTag()) + 1)
    for dim, entity in np.unique(carriers, axis=0):
        selected = (carriers[:, 0] == dim) & (carriers[:, 1] == entity)
        coord = mid[selected].ravel()
        if dim < 3:
            coord, param = model.getClosestPoint(dim, entity, coord)
            if dim == 1:
                param = model.getParametrization(1, entity, coord)
        else:
            param = []
        mesh.addNodes(dim, entity, mid_tags[selected], coord, param)
    offset = 0
    for dim, entity, kind, ids, corners, n_edges in blocks:
        n = len(ids) * n_edges
        midsides = mid_tags[inverse[offset : offset + n]].reshape(len(ids), n_edges)
        mesh.removeElements(dim, entity, ids)
        mesh.addElementsByType(entity, kind, ids, np.column_stack((corners, midsides)).ravel())
        offset += n
