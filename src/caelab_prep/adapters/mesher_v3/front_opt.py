"""Improve the shared, CAD-free trace between conformal wall prisms and tetrahedra."""

from itertools import combinations

import numpy as np

from . import kernel_bridge
from .wall_front import column_grades


def _tet_quality(p):
    edges = p[..., 1:, :] - p[..., :1, :]
    volume6 = (edges[..., 0, :] * np.cross(edges[..., 1, :], edges[..., 2, :])).sum(-1)
    products = np.ones(p.shape[:-1])
    for a, b in combinations(range(4), 2):
        edge = p[..., a, :] - p[..., b, :]
        squared = (edge * edge).sum(-1)
        products[..., a] *= squared
        products[..., b] *= squared
    with np.errstate(invalid="ignore", divide="ignore"):
        result = volume6 / np.sqrt(products.max(-1))
    return np.where(np.isfinite(result), result, -np.inf)


def _stars(cells, count):
    vertices = cells.ravel()
    order = np.argsort(vertices, kind="stable")
    return np.split(order // cells.shape[1], np.cumsum(np.bincount(vertices, minlength=count))[:-1])


def _disjoint_stars(suspects, tetra, tet_stars, faces, face_stars):
    groups, colors = [], {}
    for node in suspects:
        adjacent = np.union1d(tetra[tet_stars[node]], faces[face_stars[node]])
        used = {colors[n] for n in adjacent if n in colors}
        color = next(k for k in range(len(used) + 1) if k not in used)
        if color == len(groups):
            groups.append([])
        groups[color].append(node)
        colors[node] = color
    return groups


def _candidates(node, points, tetra, front_faces, outer, normal, spacing, target, corners, joint):
    xyz = points[tetra]
    before = _tet_quality(xyz).min()
    if joint:
        _, prism = column_grades(outer[front_faces], points[front_faces], corners)
        before = min(before, prism.min())
    if before >= target:
        return []
    at = (tetra == node).argmax(1)
    opposite = xyz[np.arange(len(at))[:, None], (at[:, None] + np.arange(1, 4)) % 4]
    across = np.cross(opposite[:, 1] - opposite[:, 0], opposite[:, 2] - opposite[:, 0])
    edges = points[np.setdiff1d(tetra, node)] - points[node]
    directions = np.vstack((edges, across, normal))
    directions /= np.linalg.norm(directions, axis=1)[:, None]
    directions = np.vstack((directions, -directions))
    steps = spacing * np.array([.25, .12, .06, .025, .01])
    trial = points[node] + (directions[:, None, :] * steps[None, :, None]).reshape(-1, 3)
    depth = (outer[node] - trial) @ normal.T
    trial = trial[depth.min(1) >= spacing / 8]
    if not len(trial):
        return []
    front = np.broadcast_to(points[front_faces], (len(trial), *front_faces.shape, 3)).copy()
    front[:, np.arange(len(front_faces)), (front_faces == node).argmax(1)] = trial[:, None, :]
    merit, prism = column_grades(np.broadcast_to(outer[front_faces], front.shape), front, corners)
    admissible = merit.min(1) >= 1
    trial = trial[admissible]
    if not len(trial):
        return []
    choices = np.broadcast_to(xyz, (len(trial), *xyz.shape)).copy()
    choices[:, np.arange(len(at)), at] = trial[:, None, :]
    score = _tet_quality(choices).min(1)
    if joint:
        score = np.minimum(score, prism[admissible].min(1))
    improved = np.flatnonzero(score > before + 1e-5)
    return trial[improved[np.argsort(score[improved], kind="stable")[-5:]]]


def _clear_group(points, faces, local_h, nodes, original, diameter):
    from .boundary_layer import _opposed_chords, _opposing_vertices

    # Restoring any subset of a color leaves the other colors' accepted cell
    # stars untouched. Rays also account for nonlocal opposing triangles.
    retained = set(map(int, nodes))
    for _ in range(len(nodes) + 1):
        wall, inward, chord = _opposed_chords(points[:len(local_h)], faces)
        failed = ~np.isfinite(chord) | (chord < .65 * local_h[faces].min(1))
        if not failed.any():
            return len(retained)
        affected = set(faces[failed].ravel())
        affected.update(_opposing_vertices(wall, faces, inward, chord, failed & np.isfinite(chord),
                                           diameter * 1e-10))
        undo = retained & affected
        if not undo:
            break
        restore = np.isin(nodes, list(undo))
        points[nodes[restore]] = original[restore]
        retained -= undo
    points[nodes] = original
    return 0


def improve_front(outer, faces, local_h, points, tetra):
    """Move only the inner front and recompute each fixed-PLC native optimization."""
    from .boundary_layer import _WEDGE_CORNERS
    from .quality_audit import quality_error
    from .tet_fill import _validate_skin

    q = _tet_quality(points[tetra])
    _, prism = column_grades(outer[faces], points[faces], _WEDGE_CORNERS)
    if min(q.min(), prism.min()) >= .20 and min(np.quantile(q, .01), np.quantile(prism, .01)) >= .40:
        return points, tetra
    points = points.copy()
    face_stars = _stars(faces, len(outer))
    outside = outer[faces]
    normal = np.cross(outside[:, 1] - outside[:, 0], outside[:, 2] - outside[:, 0])
    normal /= np.linalg.norm(normal, axis=1)[:, None]
    diameter = np.linalg.norm(np.ptp(outer, axis=0))
    eps = 64 * np.finfo(float).eps * max(1., np.abs(outer).max())
    fixed = np.arange(len(points)) < len(outer)
    for target, passes, joint in ((.225, 6, False), (.26, 6, False), (.40, 3, True)):
        tet_stars = _stars(tetra, len(points))
        stage_moves = 0
        for _ in range(passes):
            q = _tet_quality(points[tetra])
            deficient = np.flatnonzero(q < target)
            ordered = tetra[deficient[np.argsort(q[deficient], kind="stable")]].ravel()
            suspects = dict.fromkeys(ordered[ordered < len(outer)])
            if joint:
                _, prism = column_grades(outside, points[faces], _WEDGE_CORNERS)
                low = np.flatnonzero(prism < target)
                worst = low[np.argsort(prism[low], kind="stable")]
                suspects.update(dict.fromkeys(faces[worst].ravel()))
            moves = 0
            for group in _disjoint_stars(suspects, tetra, tet_stars, faces, face_stars):
                owners, proposals = [], []
                for node in group:
                    inc = face_stars[node]
                    choices = _candidates(node, points, tetra[tet_stars[node]], faces[inc], outer,
                                          normal[inc], local_h[node], target, _WEDGE_CORNERS, joint)
                    if len(choices):
                        owners.extend([node] * len(choices))
                        proposals.extend(choices)
                if not owners:
                    continue
                owners, trial = np.asarray(owners), np.asarray(proposals)
                offset = trial - outer[owners]
                chords = kernel_bridge.bvh_chords(outer, faces, outer[owners], offset, 2 * diameter,
                                                   min_distance=eps)
                feasible = np.isfinite(chords) & (np.linalg.norm(offset, axis=1) <= .32 * chords)
                # The last feasible proposal maximizes the worst incident cell.
                selected = dict(zip(owners[feasible], trial[feasible], strict=True))
                if selected:
                    nodes = np.fromiter(selected, dtype=np.intp)
                    original = points[nodes].copy()
                    points[nodes] = np.array(list(selected.values()))
                    moves += _clear_group(points, faces, local_h, nodes, original, diameter)
            stage_moves += moves
            if not moves:
                break
        if not stage_moves:
            continue
        prescribed = points[:len(outer)].copy()
        points, tetra = kernel_bridge.tet_opt(points, tetra, fixed, iterations=4)
        if not np.array_equal(points[:len(outer)], prescribed):
            raise quality_error("Tetrahedron optimization displaced the adjusted wall front")
        _validate_skin(tetra, faces)
    return points, tetra
