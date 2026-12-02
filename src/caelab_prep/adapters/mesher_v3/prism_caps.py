"""Re-chart a planar triangular rib as three swept quadrilateral patches."""

from itertools import combinations, pairwise

import numpy as np

from .quality_audit import check_surface
from .stack_skin import _volume_skin


def _triangles(model, volume):
    for _, face in model.getBoundary([(3, volume)], oriented=False):
        if model.getType(2, face) != "Plane" or len(model.getAdjacencies(2, face)[0]) != 1:
            continue
        edges = model.getBoundary([(2, face)], oriented=False)
        if len(edges) != 3 or any(model.getType(1, e) != "Line" for _, e in edges):
            continue
        vertices = model.getBoundary([(2, face)], oriented=False, recursive=True)
        if len(vertices) == 3:
            yield np.stack([model.getValue(0, v, []) for _, v in vertices])


def _cap_rows(rims, points):
    # Across each of the three blocks opposite sides have equal counts.
    counts = np.array([len(rim) - 1 for rim in rims])
    twice = counts + np.roll(counts, -1) - np.roll(counts, 1)
    if np.any(twice <= 0) or np.any(twice % 2):
        return None
    cuts = twice // 2

    def add(point):
        points.append(point)
        return len(points)

    def position(node):
        return points[node - 1]

    split = [rim[n] for rim, n in zip(rims, cuts, strict=True)]
    center = np.mean([position(node) for node in split], axis=0)
    center_id = add(center)
    seams = []
    for node, count in zip(split, np.roll(cuts, -1), strict=True):
        interior = np.linspace(position(node), center, count + 1)[1:-1]
        seams.append([node, *map(add, interior), center_id])
    faces = []
    for i in range(3):
        bottom = rims[i][: cuts[i] + 1]
        left = rims[i - 1][cuts[i - 1] :][::-1]
        grid = np.empty((len(left), len(bottom)), dtype=np.int64)
        grid[0], grid[-1] = bottom, seams[i - 1]
        grid[:, 0], grid[:, -1] = left, seams[i]
        # The four boundary polylines determine the transfinite interior.
        for k in range(1, len(left) - 1):
            v = k / (len(left) - 1)
            side = (1 - v) * position(bottom[-1]) + v * center
            start = (1 - v) * position(bottom[0]) + v * position(left[-1])
            for j in range(1, len(bottom) - 1):
                u = j / (len(bottom) - 1)
                p = (1 - v) * position(bottom[j]) + v * position(seams[i - 1][j])
                p += (1 - u) * (position(left[k]) - start) + u * (position(seams[i][k]) - side)
                grid[k, j] = add(p)
        faces.append(
            np.stack((grid[:-1, :-1], grid[:-1, 1:], grid[1:, 1:], grid[1:, :-1]), axis=-1).reshape(
                -1, 4
            )
        )
    return np.concatenate(faces)


def _chart(xyz, cells, volume, start, end, tolerance):
    travel = end.mean(axis=0) - start.mean(axis=0)
    projected = start + travel
    if np.linalg.norm(projected[:, None] - end, axis=2).min(axis=1).max() > tolerance:
        return None
    u, v = start[1:] - start[0]
    normal = np.cross(u, v)
    length = np.linalg.norm(travel)
    if length <= tolerance or np.linalg.norm(np.cross(travel / length, normal)) > 1e-7 * np.linalg.norm(
        normal
    ):
        return None
    if normal @ travel < 0:
        start = start[[0, 2, 1]]
        u, v = v, u
    basis = np.stack((u, v, travel))
    local = (xyz - start[0]) @ np.linalg.inv(basis)
    a, b, z = local.T
    barycentric = np.column_stack((1 - a - b, a, b))
    eps = tolerance * np.linalg.norm(np.linalg.inv(basis))
    inside = (barycentric.min(axis=1) >= -eps) & (z >= -eps) & (z <= 1 + eps)
    selected = {k: inside[table - 1].all(axis=1) for k, table in cells.items() if k[0] == volume}
    if not selected[volume, 6].any():
        return None
    old = {k: cells[k][mask] for k, mask in selected.items() if mask.any()}
    skin = _volume_skin(old, volume)
    # A replacement may change the planar end mesh. Every lateral face,
    # including an internal interface with the rest of the solid, must survive.
    side = set()
    for faces in skin.values():
        levels = z[faces - 1]
        cap = (abs(levels) < eps).all(1) | (abs(levels - 1) < eps).all(1)
        lateral = faces[~cap]
        if len(lateral) and (
            lateral.shape[1] != 4 or not (np.abs(barycentric[lateral - 1]) <= eps).all(1).any(1).all()
        ):
            return None
        side.update(tuple(sorted(row)) for row in lateral)
    if not side:
        return None
    tags = np.unique(list(side))
    levels = np.sort(z[tags - 1])
    levels = levels[np.r_[True, np.diff(levels) > eps]]
    points = list(xyz)
    caps = []
    for level in levels:
        ids = tags[abs(z[tags - 1] - level) <= eps]
        rims = []
        for i in range(3):
            edge = ids[abs(barycentric[ids - 1, (i + 2) % 3]) <= eps]
            rims.append(edge[np.argsort(barycentric[edge - 1, (i + 1) % 3])])
        if any(len(rim) < 2 or rim[-1] != rims[(i + 1) % 3][0] for i, rim in enumerate(rims)):
            return None
        cap = _cap_rows(rims, points)
        if cap is None or (caps and cap.shape != caps[-1].shape):
            return None
        caps.append(cap)
    if len(caps) < 2:
        return None
    new = np.concatenate([np.column_stack((p, q)) for p, q in pairwise(caps)])
    new_skin = _volume_skin({(volume, 5): new}, volume)[4]
    ends = {tuple(sorted(row)) for cap in (caps[0], caps[-1]) for row in cap}
    if {tuple(sorted(row)) for row in new_skin} != side | ends:
        return None
    coords = np.asarray(points)
    for cap in (caps[0], caps[-1]):
        check_surface(coords, cap - 1)
    result = dict(cells)
    for key, mask in selected.items():
        result[key] = cells[key][~mask]
    result[volume, 5] = np.vstack((result.get((volume, 5), new[:0]), new))
    return coords, {k: rows for k, rows in result.items() if len(rows)}


def quadrangulate_ribs(model, xyz, cells, footprint, tolerance):
    """Replace only complete prism regions whose lateral boundary matches exactly."""
    for volume in sorted(v for v, k in cells if k == 6):
        for start, end in combinations(_triangles(model, volume), 2):
            changed = _chart(xyz, cells, volume, start, end, tolerance)
            if changed is None:
                continue
            xyz, cells = changed
            # New chart-interior columns meet only the two external end caps.
            # Existing contact columns keep their original footprint identities.
            footprint = np.r_[footprint, footprint.max() + 1 + np.arange(len(xyz) - len(footprint))]
            if (volume, 6) not in cells:
                break
    used = np.unique(np.concatenate([row.ravel() for row in cells.values()]))
    return (
        xyz[used - 1],
        {k: np.searchsorted(used, row) + 1 for k, row in cells.items()},
        footprint[used - 1],
    )
