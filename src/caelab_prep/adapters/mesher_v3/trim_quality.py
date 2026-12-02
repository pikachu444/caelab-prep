"""Fit full-quad CAD charts without moving their prescribed trim nodes."""

import numpy as np

from .kernel_bridge import quad_smooth
from .quality_audit import quality_error


def _normalized_merit(sine, lengths, min_sine=0.42, max_ratio=3.85):
    previous = np.roll(lengths, 1, axis=-1)
    ratio = np.minimum(lengths, previous) / np.maximum(
        np.maximum(lengths, previous), np.finfo(float).tiny
    )
    # Leave a small margin for mapping a curved chart back to physical coordinates.
    return np.minimum(sine / min_sine, max_ratio * ratio).min(axis=-1)


def _chart_merit(points, cells):
    edges = np.roll(points[cells], -1, axis=1) - points[cells]
    previous = np.roll(edges, 1, axis=1)
    determinant = previous[:, :, 0] * edges[:, :, 1] - previous[:, :, 1] * edges[:, :, 0]
    lengths = np.linalg.norm(edges, axis=2)
    denominator = lengths * np.roll(lengths, 1, axis=1)
    return _normalized_merit(determinant / np.maximum(denominator, np.finfo(float).tiny), lengths)


def _signed_areas(corners):
    right = np.roll(corners, -1, axis=1) - corners
    left = np.roll(corners, 1, axis=1) - corners
    return right[:, :, 0] * left[:, :, 1] - right[:, :, 1] * left[:, :, 0]


def _unfold(points, cells, fixed, edges, bad):
    """Reduce negative corner areas with a local, signed, differentiable penalty."""
    active = np.zeros(len(points), dtype=bool)
    active[cells[bad].ravel()] = True
    a, b = edges.T
    for _ in range(3):
        active[edges[active[a] | active[b]].ravel()] = True
    rows = cells[active[cells].any(axis=1)]
    free = active & ~fixed
    if not free.any():
        return points
    trial = points.copy()
    span = np.roll(trial[rows], -1, axis=1) - trial[rows]
    scale = np.mean((span * span).sum(2), axis=1)[:, None]
    if np.any(scale <= np.finfo(float).tiny):
        return points

    def deficit(corners):
        return np.maximum(0., .04 - _signed_areas(corners) / scale)

    for _ in range(240):
        p = trial[rows]
        if _signed_areas(p).min() > np.finfo(float).eps * scale.max():
            return trial
        penalty = deficit(p)
        loss = (penalty * penalty).sum()
        right, left = np.roll(p, -1, axis=1)-p, np.roll(p, 1, axis=1)-p
        weight = (penalty / scale)[:, :, None]
        gr = weight * np.stack((left[:, :, 1], -left[:, :, 0]), axis=2)
        gl = weight * np.stack((-right[:, :, 1], right[:, :, 0]), axis=2)
        direction = np.zeros_like(trial)
        np.add.at(direction, np.roll(rows, -1, axis=1).ravel(), gr.reshape(-1, 2))
        np.add.at(direction, np.roll(rows, 1, axis=1).ravel(), gl.reshape(-1, 2))
        np.add.at(direction, rows.ravel(), -(gr+gl).reshape(-1, 2))
        direction[~free] = 0
        norm = np.linalg.norm(direction[free], axis=1).max()
        if norm <= np.finfo(float).tiny:
            break
        step = .5 * np.sqrt(scale.mean()) / norm
        for _ in range(12):
            candidate = trial + step * direction
            other = deficit(candidate[rows])
            if (other * other).sum() < loss - 1e-12:
                trial = candidate
                break
            step *= .5
        else:
            break
    return points


def _untangle_band(points, cells, fixed, edges):
    """Solve the local uniform spring equilibrium around inverted chart rows."""
    bad = _chart_merit(points, cells) <= 0.0
    if not bad.any():
        return points
    unfolded = _unfold(points, cells, fixed, edges, bad)
    if unfolded is not points:
        return unfolded
    active = np.zeros(len(points), dtype=bool)
    active[cells[bad].ravel()] = True
    a, b = edges.T
    for _ in range(4):
        active[edges[active[a] | active[b]].ravel()] = True
        free = np.flatnonzero(active & ~fixed)
        if not len(free):
            continue
        left, right = edges[active[a] | active[b]].T
        degree = np.bincount(np.r_[left, right], minlength=len(points))
        trial = points.copy()
        for sweep in range(96):
            accumulator = np.zeros_like(points)
            np.add.at(accumulator, left, trial[right])
            np.add.at(accumulator, right, trial[left])
            trial[free] = accumulator[free] / degree[free, None]
            if (sweep + 1) % 12 == 0 and _chart_merit(trial, cells).min() > 0:
                return trial
    return points


def fit_trim_band(chart, cells, rim_ids):
    """Add one conformal row when a coarsened quad ends at a smooth trim node.

    A single quadrilateral occupying both sides of a nearly straight rim node
    has an angle close to 180 degrees. Unlocking the inner row gives that node
    two incident faces while preserving the source curve and its exact nodes.
    """
    edges = np.stack((cells, np.roll(cells, -1, axis=1)), axis=2).reshape(-1, 2)
    unique_edges, first, incidence = np.unique(
        np.sort(edges, axis=1), axis=0, return_index=True, return_counts=True
    )
    chart = _untangle_band(chart, cells, rim_ids != 0, unique_edges)
    score = _chart_merit(chart, cells).min()
    if score > 0.0:
        chart = quad_smooth(chart, cells, rim_ids != 0, iterations=16)
        score = _chart_merit(chart, cells).min()
    if score >= 1.0:
        return chart, cells, rim_ids

    border = edges[first[incidence == 1]]
    nodes = np.unique(border)
    if np.any(rim_ids[nodes] == 0) or np.any(incidence > 2):
        raise quality_error("A full-quad chart has an unclassified or nonmanifold boundary")

    direction = chart[border[:, 1]] - chart[border[:, 0]]
    length = np.linalg.norm(direction, axis=1)
    if np.any(length <= np.finfo(float).tiny):
        raise quality_error("A trimmed CAD chart contains a collapsed boundary edge")
    inward = np.column_stack((-direction[:, 1], direction[:, 0])) / length[:, None]
    bisector = np.zeros_like(chart)
    spacing = np.full(len(chart), np.inf)
    for adjacent in border.T:
        np.add.at(bisector, adjacent, inward)
        np.minimum.at(spacing, adjacent, length)
    norm = np.linalg.norm(bisector[nodes], axis=1)
    if np.any(norm <= 32 * np.finfo(float).eps):
        raise quality_error("Cannot fit a quadrilateral band at a reversing trim tangent")
    bisector[nodes] /= norm[:, None]
    for step in (1, 2, 3):
        opposite = np.roll(cells, step, axis=1)
        inner = (rim_ids[cells] != 0) & (rim_ids[opposite] == 0)
        a, b = cells[inner], opposite[inner]
        np.minimum.at(spacing, a, np.linalg.norm(chart[a] - chart[b], axis=1))

    duplicate = np.arange(len(chart))
    duplicate[nodes] = len(chart) + np.arange(len(nodes))
    a, b = border.T
    band_cells = np.vstack((duplicate[cells], np.column_stack((a, b, duplicate[b], duplicate[a]))))
    band_edges = np.vstack((duplicate[unique_edges], border, np.column_stack((nodes, duplicate[nodes]))))
    band_rim = np.r_[rim_ids, np.zeros(len(nodes), dtype=rim_ids.dtype)]
    displacement = spacing[nodes, None] * bisector[nodes]
    best = chart, cells, rim_ids
    for fraction in (0.38, 0.22, 0.11, 0.055, 0.027):
        trial = np.vstack((chart, chart[nodes] + fraction * displacement))
        trial = _untangle_band(trial, band_cells, band_rim != 0, band_edges)
        if _chart_merit(trial, band_cells).min() <= 0.0:
            continue
        trial = quad_smooth(trial, band_cells, band_rim != 0, iterations=28)
        merit = _chart_merit(trial, band_cells).min()
        if merit > score:
            score = merit
            best = trial, band_cells, band_rim
        if score >= 1.0:
            break
    if score <= 0.0:
        raise quality_error("Trim-band fitting left a nonpositive chart quadrilateral")
    return best


def _split_angle(points, normals):
    """Best worst-angle score across the two admissible quad diagonals."""
    scores = []
    for split in (((0, 1, 2), (0, 2, 3)), ((0, 1, 3), (1, 2, 3))):
        tris = points[..., split, :]
        edges = np.roll(tris, -1, axis=-2) - tris
        unit = edges / np.maximum(np.linalg.norm(edges, axis=-1, keepdims=True), np.finfo(float).tiny)
        cosine = (-unit * np.roll(unit, 1, axis=-2)).sum(-1).max(axis=(-2, -1))
        area = np.cross(edges[..., 0, :], edges[..., 1, :])
        valid = ((area * normals[..., None, :]).sum(-1) > 0).all(-1)
        scores.append(np.where(valid, np.arccos(np.clip(cosine, -1, 1)), 0.))
    return np.maximum(*scores) / np.deg2rad(26.0)


def _physical_merit(points, triangles, min_sine, max_ratio, min_edge):
    edges = np.roll(points, -1, axis=-2) - points
    lengths = np.linalg.norm(edges, axis=-1)
    turns = np.cross(np.roll(edges, 1, axis=-2), edges)
    normals = turns.sum(axis=-2)
    normals /= np.maximum(np.linalg.norm(normals, axis=-1, keepdims=True), np.finfo(float).tiny)
    products = lengths * np.roll(lengths, 1, axis=-1)
    sine = (turns * normals[..., None, :]).sum(-1) / np.maximum(products, np.finfo(float).tiny)
    merit = _normalized_merit(sine, lengths, min_sine, max_ratio)
    if min_edge > 0.:
        merit = np.minimum(merit, lengths.min(axis=-1) / min_edge)
    if triangles:
        merit = np.minimum(merit, _split_angle(points, normals))
    return merit, normals


def fit_on_cad(chart, cells, rim_ids, inverse, triangles=False, *, min_sine=0.42,
               max_ratio=3.85, min_edge=0.):
    """Improve poor corner angles/edge ratios in the original physical metric."""
    points, _ = inverse(chart)
    quality, normals = _physical_merit(points[cells], triangles, min_sine, max_ratio, min_edge)
    if np.all(quality >= 1.0):
        return
    stars = [[] for _ in chart]
    for face, row in enumerate(cells):
        for corner, node in enumerate(row):
            if rim_ids[node] == 0:
                stars[node].append((face, corner))

    angles = np.arange(12) * np.pi / 6
    directions = np.column_stack((np.cos(angles), np.sin(angles)))
    steps = np.array([0.36, 0.20, 0.095, 0.038, 0.015])
    offsets = np.vstack(((directions[None] * steps[:, None, None]).reshape(-1, 2), [0, 0]))
    for _ in range(25):
        poor = np.flatnonzero(quality < 1 - 1e-5)
        seen = set()
        moved = False
        for face in poor[np.argsort(quality[poor])]:
            for node in cells[face]:
                if node in seen or not stars[node]:
                    continue
                seen.add(node)
                faces, slots = np.asarray(stars[node]).T
                neighbors = cells[faces]
                uv = chart[neighbors]
                step = np.linalg.norm(np.roll(uv, -1, axis=1) - uv, axis=2).min()
                trials = chart[node] + step * offsets
                xyz, _ = inverse(trials)
                corners = np.broadcast_to(points[neighbors], (len(xyz), len(faces), 4, 3)).copy()
                corners[:, np.arange(len(faces)), slots] = xyz[:, None]
                merit, direction = _physical_merit(corners, triangles, min_sine, max_ratio, min_edge)
                # Give priority to the least acceptable incident corner. Use the
                # other deficient corners to break ties between pinned minima.
                minimum = merit.min(1)
                score = minimum + 0.06 * np.log(np.clip(merit, 0.1, 1.0)).mean(1)
                reverse = ((direction * normals[faces]).sum(-1) < 0.25).any(1)
                score[reverse | (minimum < minimum[-1] - 1e-8)] = -np.inf
                best = score.argmax()
                if score[best] > score[-1] + 2e-5:
                    chart[node], points[node], quality[faces] = trials[best], xyz[best], merit[best]
                    moved = True
        if not moved:
            break
