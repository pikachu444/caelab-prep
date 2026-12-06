"""Resolve a planar trimmed cusp with a pair of bounded physical CAD chords."""

from collections import defaultdict
from math import ceil

import numpy as np


def _sample_curves(model, h):
    curves = {}
    for _, edge in model.getEntities(1):
        ends = list(map(int, model.getAdjacencies(1, edge)[1]))
        if len(ends) != 2 or ends[0] == ends[1]:
            continue
        low, high = model.getParametrizationBounds(1, edge)
        t = np.linspace(low[0], high[0], 129)
        xyz = model.getValue(1, edge, t).reshape(-1, 3)
        s = np.r_[0., np.cumsum(np.linalg.norm(np.diff(xyz, axis=0), axis=1))]
        if s[-1] < 1e-8 * h or min(s[1], s[-1]-s[-2]) == 0:
            continue
        p = model.getValue(0, ends[0], [])
        if np.linalg.norm(p-xyz[-1]) < np.linalg.norm(p-xyz[0]):
            ends.reverse()
        curves[edge] = t, s, xyz, ends
    return curves


def _chord_length(model, face, adjacent, curves, h):
    sides = []
    for edge, end in adjacent:
        _, s, points, _ = curves[edge]
        sides.append((s[-1]-s[::-1], points[::-1]) if end else (s, points))
    rays = np.array([p[1]-p[0] for _, p in sides])
    rays /= np.linalg.norm(rays, axis=1)[:, None]
    if rays[0] @ rays[1] >= np.cos(np.deg2rad(23.0)):
        # A tangent meeting can bound either a sliver of material or a notch
        # cut out of a full face. Only the former needs a finite first chord.
        distance = np.linspace(0., min(h, *(s[-1] for s, _ in sides)), 81)[1:]
        ends = np.array([np.column_stack([np.interp(distance, s, axis) for axis in p.T])
                         for s, p in sides])
        origin = sides[0][1][0]
        legs = ends - origin
        product = np.linalg.norm(legs[0], axis=1) * np.linalg.norm(legs[1], axis=1)
        angles = (legs[0]*legs[1]).sum(1) / product
        passing = np.flatnonzero(angles <= np.cos(np.deg2rad(29.0)))
        if not len(passing):
            return None
        i = passing[0]
        uv = model.getParametrization(2, face, ends[:, i].mean(0))
        if not model.isInside(2, face, uv, parametric=True):
            return None
        return distance[i]
    return None


def fit_cusp_seeds(model, h, profiles):
    """Preserve both CAD endpoints and the physical rim shared by adjacent faces."""
    curves = _sample_curves(model, h)
    proposals = []
    for _, face in model.getEntities(2):
        if model.getType(2, face) != 'Plane':
            continue
        for loop in model.occ.getCurveLoops(face)[1]:
            corners = defaultdict(list)
            for tag in loop:
                if tag in curves:
                    for end, vertex in enumerate(curves[tag][3]):
                        corners[vertex].append((tag, end))
            for adjacent in corners.values():
                if len(adjacent) != 2:
                    continue
                length = _chord_length(model, face, adjacent, curves, h)
                if length is not None:
                    proposals.append((adjacent, length))

    # These are first-order mesh chords on retained CAD. Their nodes stay on
    # the exact wire, including the cusp vertex. Charge the swept strip between
    # arc and chord to every adjacent trimmed face before changing its seed.
    losses = defaultdict(float)
    required = {}
    for adjacent, length in proposals:
        for key in adjacent:
            required[key] = max(required.get(key, 0.), length)
    incident = {}
    for (tag, end), length in required.items():
        _, s, points, _ = curves[tag]
        if end:
            s, points = s[-1]-s[::-1], points[::-1]
        finish = np.array([np.interp(length, s, component) for component in points.T])
        polyline = np.vstack((points[s < length], finish)) - points[0]
        strip = np.linalg.norm(np.cross(polyline[:-1], polyline[1:]), axis=1).sum() / 2
        incident[tag] = model.getAdjacencies(1, tag)[0]
        for face in incident[tag]:
            losses[face] += strip
    excess = {f for f, loss in losses.items() if loss > 0.005 * model.occ.getMass(2, f)}
    reserve = defaultdict(lambda: np.zeros(2))
    for adjacent, length in proposals:
        if all(excess.isdisjoint(incident[tag]) for tag, _ in adjacent):
            for tag, end in adjacent:
                reserve[tag][end] = max(reserve[tag][end], length)

    changed = set()
    for tag, (start, last) in reserve.items():
        t, s, _, _ = curves[tag]
        stop = s[-1] - last
        if start >= stop:
            continue
        base_t, density = profiles.get(tag, (t, s / h))
        bounds = np.interp([start, stop], s, t)
        low, high = np.interp(bounds, base_t, density)
        fixed = int(start > 0) + int(last > 0)
        total = fixed + max(1, ceil(high - low))
        interior = total + total % 2 - fixed
        fractions = np.linspace(low, high, interior + 1)[1:-1]
        params = np.r_[bounds[0], np.interp(fractions, density, base_t), bounds[1]]
        if start > 0:
            params = np.r_[t[0], params]
        if last > 0:
            params = np.r_[params, t[-1]]
        profiles[tag] = params, np.arange(len(params), dtype=float)
        changed.add(tag)
    return changed
