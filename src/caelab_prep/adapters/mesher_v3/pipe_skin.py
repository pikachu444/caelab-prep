"""Classify a completed pipe grid on its original STEP faces and trim curves."""

import numpy as np

from ...cae_core.errors import PrepError
from .quality_audit import check_surface


def _children(model, dim, entity):
    return {tag for _, tag in model.getBoundary([(dim, entity)], oriented=False)}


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
        mid = points[edges].mean(axis=1)
        distances = []
        for curve in curves:
            foot, _ = model.getClosestPoint(1, curve, mid.ravel())
            distances.append(np.linalg.norm(foot.reshape(-1, 3) - mid, axis=1))
        nearest = np.argmin(distances, axis=0)
        for index, curve in enumerate(curves):
            subset = edges[nearest == index]
            if len(subset):
                seams.append((curve, subset))
                indices = subset.ravel()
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
    carriers = np.concatenate(carriers)[first]
    tags, xyz, _ = mesh.getNodes(returnParametricCoord=False)
    order = np.argsort(tags)
    ends = order[np.searchsorted(tags[order], edges)]
    mid = xyz.reshape(-1, 3)[ends].mean(axis=1)
    mid_tags = np.arange(len(edges), dtype=np.uint64) + (int(mesh.getMaxNodeTag()) + 1)
    for dim, entity in np.unique(carriers, axis=0):
        selected = (carriers[:, 0] == dim) & (carriers[:, 1] == entity)
        coord = mid[selected].ravel()
        if dim < 3:
            coord, param = model.getClosestPoint(dim, entity, coord)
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
