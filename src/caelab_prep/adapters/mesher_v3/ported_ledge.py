"""Imprint original coplanar STEP face partitions on an exposed annular ledge."""

from collections import Counter
from uuid import uuid4

import numpy as np

from .ported_sections import chart_coordinates
from .quality_audit import quality_error
from .trim_quality import fit_on_cad, fit_trim_band


def _rim(tags, lo, hi):
    return np.r_[tags[0, lo:hi], tags[:-1, hi], tags[-1, hi:lo:-1], tags[:0:-1, lo]]


def _inside(p, ring):
    a, b = ring, np.roll(ring, -1, axis=0)
    cross = (a[:, 1] > p[1]) != (b[:, 1] > p[1])
    a, b = a[cross], b[cross]
    hits = a[:, 0] + (p[1] - a[:, 1]) * (b[:, 0] - a[:, 0]) / (b[:, 1] - a[:, 1])
    return np.count_nonzero(hits > p[0]) % 2 == 1


def _seams(model, volume, body, level, grid, tags, tol):
    coplanar = Counter()
    for _, face in model.getBoundary([(3, volume)], oriented=False):
        if model.getType(2, face) != "Plane":
            continue
        lo, hi = model.getParametrizationBounds(2, face)
        uv = (lo + hi) / 2
        normal = model.getNormal(face, uv)
        point = model.getValue(2, face, uv)
        if (
            abs(normal @ body.frame[2]) < 1 - 1e-9
            or abs((point - body.origin) @ body.frame[2] - level) > tol
        ):
            continue
        coplanar.update({e for _, e in model.getBoundary([(2, face)], oriented=False)})

    boundary = _rim(tags, 0, tags.shape[1] - 1)
    rim_xy = grid.reshape(-1, 2)[boundary]
    seams = []
    for edge, incidence in coplanar.items():
        if incidence < 2:
            continue
        lo, hi = model.getParametrizationBounds(1, edge)

        def sample(n, edge=edge, lo=lo[0], hi=hi[0]):
            points = model.getValue(1, edge, np.linspace(lo, hi, n + 1)).reshape(-1, 3)
            return (points - body.origin) @ body.frame[:2].T

        points = sample(8)
        if not any(_inside(p, rim_xy) for p in points[1:-1]):
            continue
        indices = []
        for point in points[[0, -1]]:
            matches = np.flatnonzero(np.linalg.norm(rim_xy - point, axis=1) < tol)
            if len(matches) != 1:
                raise quality_error(
                    "A STEP ledge partition endpoint lacks a unique sweep rim node", curve=int(edge)
                )
            indices.append(int(boundary[matches[0]]))
        if indices[0] == indices[1] or incidence != 2:
            raise quality_error("Unsupported closed or nonmanifold STEP ledge partition")
        seams.append((*indices, model.occ.getMass(1, edge), sample))
    return seams


def _area(p):
    return np.sum(p[:, 0] * np.roll(p[:, 1], -1) - p[:, 1] * np.roll(p[:, 0], -1))


def _polygon(gmsh, vertices, xy, phase):
    """Mesh a polygon with an even number of fully prescribed boundary nodes."""
    model = gmsh.model
    vertices = np.asarray(vertices)
    if _area(xy[vertices]) < 0:
        vertices = vertices[::-1]
    p = xy[vertices]
    outgoing = np.roll(p, -1, axis=0) - p
    unit = outgoing / np.linalg.norm(outgoing, axis=1)[:, None]
    turn = 1 - np.sum(unit * np.roll(unit, 1, axis=0), axis=1)
    # A pair of intervals is the elementary boundary of the full-quad chart.
    # Keep sharp corners at chart vertices when selecting its alternating phase.
    offset = (np.argmax([sum(turn[::2]), sum(turn[1::2])]) + phase) % 2
    p, vertices = np.roll(p, -offset, axis=0), np.roll(vertices, -offset)
    original = model.getCurrent()
    model.add("ledge-" + uuid4().hex)
    try:
        geo, mesh = model.geo, model.mesh
        points = [geo.addPoint(*v, 0) for v in p[::2]]
        edges = []
        for i, (a, b) in enumerate(zip(points, points[1:] + points[:1])):
            u, v, w = p[(2 * i + np.arange(3)) % len(p)]
            control = 2 * v - (u + w) / 2
            if np.linalg.norm(control - (u + w) / 2) < 1e-9 * np.linalg.norm(w - u):
                edges.append(geo.addLine(a, b))
            else:
                edges.append(geo.addBezier([a, geo.addPoint(*control, 0), b]))
        face = geo.addPlaneSurface([geo.addCurveLoop(edges)])
        geo.synchronize()
        for e in edges:
            mesh.setTransfiniteCurve(e, 3)
        mesh.setRecombine(2, face)
        mesh.generate(2)
        kinds, _, table = mesh.getElements(2, face)
        if list(kinds) != [3]:
            raise quality_error("Incomplete quadrilateral fill of a trimmed port ledge")
        raw, xyz, _ = mesh.getNodes(returnParametricCoord=False)
        order = np.argsort(raw)
        raw, chart = raw[order], xyz.reshape(-1, 3)[order, :2].copy()
        fixed = np.zeros(len(raw), dtype=np.intp)
        for dim, entities in ((0, points), (1, edges)):
            for i, e in enumerate(entities):
                node = mesh.getNodes(dim, e, returnParametricCoord=False)[0]
                if len(node) != 1:
                    raise quality_error("The port ledge chart changed a constrained subdivision")
                j = np.searchsorted(raw, node[0])
                chart[j], fixed[j] = p[2 * i + dim], vertices[2 * i + dim] + 1
        used, inv = np.unique(np.searchsorted(raw, table[0]), return_inverse=True)
        chart, fixed, quads = chart[used], fixed[used], inv.reshape(-1, 4)
        if _area(chart[quads[0]]) < 0:
            quads = quads[:, ::-1]
        chart, quads, fixed = fit_trim_band(chart, quads, fixed)

        def plane(uv):
            return np.column_stack((uv, np.zeros(len(uv)))), uv

        fit_on_cad(chart, quads, fixed, plane, min_sine=0.53, max_ratio=3.8)
        return chart, quads, fixed.astype(np.intp) - 1
    finally:
        model.remove()
        model.setCurrent(original)


def ledge_chart(gmsh, volume, body, level, grid, h):
    """Return CCW band quads, their local xy, and the original-node correspondence.

    The return order is (xy, quads, original IDs). A replaced interior node has
    ID -1. All four boundary polylines keep their prescribed nodes and edges.
    A band without an internal physical trim returns None.
    """
    rows, cols = grid.shape[:2]
    tags = np.arange(rows * cols).reshape(rows, cols)
    seams = _seams(gmsh.model, volume, body, level, grid, tags, 1e-8 * body.span)
    if not seams:
        return None
    columns = np.array([tag % cols for a, b, _, _ in seams for tag in (a, b)])
    arc = np.r_[0.0, np.cumsum(np.linalg.norm(np.diff(grid.mean(axis=0), axis=0), axis=1))]
    margin = np.max(np.linalg.norm(grid[-1, columns] - grid[0, columns], axis=1)) + h / 2
    lo = max(0, np.searchsorted(arc, arc[columns.min()] - margin) - 1)
    hi = min(cols - 1, np.searchsorted(arc, arc[columns.max()] + margin))
    xy = list(grid.reshape(-1, 2))
    boundary = list(_rim(tags, lo, hi))
    scale = min(h, np.mean(np.linalg.norm(np.diff(grid[:, lo : hi + 1], axis=1), axis=2)))
    regions = [boundary]
    for a, b, length, sample in seams:
        candidates = [i for i, region in enumerate(regions) if a in region and b in region]
        if len(candidates) != 1:
            raise quality_error("Crossing or ambiguous original ledge trims")
        region = regions.pop(candidates[0])
        region = np.roll(region, -region.index(a)).tolist()
        j = region.index(b)
        parity = j % 2
        n = max(2 - parity, 2 * round((length / scale - parity) / 2) + parity)
        mid = sample(n)[1:-1]
        new = list(range(len(xy), len(xy) + len(mid)))
        xy.extend(mid)
        regions.extend((region[: j + 1] + new[::-1], region[j:] + [a] + new))
    blocks = []
    regular = np.stack((tags[:-1, :-1], tags[:-1, 1:], tags[1:, 1:], tags[1:, :-1]), axis=-1)
    for old in (regular[:, :lo], regular[:, hi:]):
        if old.size:
            cells = old.reshape(-1, 4)
            if _area(grid.reshape(-1, 2)[cells[0]]) < 0:
                cells = cells[:, ::-1]
            blocks.append(cells)
    for region in regions:
        for phase in (0, 1):
            try:
                chart, quads, ids = _polygon(gmsh, region, chart_coordinates(xy, h), phase)
                break
            except Exception as exc:
                if phase:
                    raise quality_error("Could not mesh a constrained port ledge region") from exc
        free = ids < 0
        ids[free] = np.arange(len(xy), len(xy) + free.sum())
        xy.extend(chart[free])
        blocks.append(ids[quads])
    all_cells = np.concatenate(blocks)
    used, inverse = np.unique(all_cells, return_inverse=True)
    to_local = np.full(len(xy), -1, dtype=np.intp)
    to_local[used] = np.arange(len(used))
    return np.asarray(xy)[used], inverse.reshape(-1, 4), to_local[tags]
