"""Feasible thickness and tangential adjustments for a constrained prism front."""

import numpy as np

from . import kernel_bridge


def _surface_merit(points):
    edges = np.roll(points, -1, axis=-2) - points
    lengths = np.linalg.norm(edges, axis=-1)
    directions = edges / lengths[..., None]
    cosines = (-directions * np.roll(directions, 1, axis=-2)).sum(-1)
    angle = np.arccos(np.clip(cosines.max(-1), -1, 1))
    return np.minimum(angle / np.deg2rad(25), 4 * lengths.min(-1) / lengths.max(-1))


def column_grades(outer, inner, corners):
    """Return feasibility over both physical stations and the worst prism Jacobian."""
    with np.errstate(invalid="ignore", divide="ignore"):
        middle = (outer + inner) * .5
        score = np.minimum(_surface_merit(middle), _surface_merit(inner))
        prism = np.ones(score.shape)
        for low, high in ((inner, middle), (middle, outer)):
            cell = np.concatenate((low, high), axis=-2)
            for vertex, adjacent in corners:
                frame = cell[..., adjacent, :] - cell[..., vertex, None, :]
                frame /= np.linalg.norm(frame, axis=-1)[..., None]
                sj = (np.cross(frame[..., 0, :], frame[..., 1, :]) * frame[..., 2, :]).sum(-1)
                prism = np.minimum(prism, sj)
    merit = np.minimum(score, prism / .20)
    return np.where(np.isfinite(merit), merit, -np.inf), np.where(np.isfinite(prism), prism, -np.inf)


def column_merit(outer, inner, corners):
    return column_grades(outer, inner, corners)[0]


def relax_columns(outer, inner, faces, normals, local_h, tangent, corners):
    """Move a failed front vertex only if its entire incident wedge star improves."""
    skin = outer[faces]
    order = np.argsort(faces.ravel(), kind="stable")
    star = np.split(order // 3, np.cumsum(np.bincount(faces.ravel()))[:-1])
    result = inner.copy()
    diameter = np.linalg.norm(np.ptp(outer, axis=0))
    eps = 32 * np.finfo(float).eps * max(1., np.abs(outer).max())
    for _ in range(8):
        failed = column_merit(skin, result[faces], corners) < 1
        if not failed.any():
            break
        changed = False
        for node in np.unique(faces[failed]):
            incident = star[node]
            cells = faces[incident]
            position = np.argmax(cells == node, axis=1)
            base = skin[incident]
            front = result[cells]
            quality = column_merit(base, front, corners).min()
            if quality >= 1:
                continue
            directions = result[np.setdiff1d(cells, node)] - result[node]
            directions /= np.linalg.norm(directions, axis=1)[:, None]
            tangents = directions @ tangent[node].T
            lengths = np.linalg.norm(tangents, axis=1)
            tangents = tangents[lengths > .02] / lengths[lengths > .02, None]
            axes = np.vstack((directions, tangents, -directions, -tangents))
            steps = local_h[node] * np.array([.12, .06, .03, .015, .0075])
            trial = result[node] + (axes[:, None, :] * steps[None, :, None]).reshape(-1, 3)
            depth = (outer[node] - trial) @ normals[incident].T
            trial = trial[depth.min(axis=1) >= local_h[node] / 8]
            if not len(trial):
                continue
            proposed = np.broadcast_to(front, (len(trial), *front.shape)).copy()
            proposed[:, np.arange(len(incident)), position] = trial[:, None, :]
            merits = column_merit(np.broadcast_to(base, proposed.shape), proposed, corners).min(1)
            better = merits > quality + 1e-7
            trial, merits = trial[better], merits[better]
            if not len(trial):
                continue
            offset = trial - outer[node]
            hits = kernel_bridge.bvh_chords(outer, faces, np.broadcast_to(outer[node], offset.shape),
                                            offset, 2 * diameter, min_distance=eps)
            safe = np.isfinite(hits) & (np.linalg.norm(offset, axis=1) <= .32 * hits)
            if safe.any():
                result[node] = trial[safe][np.argmax(merits[safe])]
                changed = True
        if not changed:
            break
    return result
