"""Conformal radial and axial grids for a ported annulus."""

import numpy as np

from .kernel_bridge import quad_smooth
from .ported_sections import chart_coordinates
from .quality_audit import quality_error
from .trim_quality import fit_on_cad


def _arc(points):
    return np.r_[0, np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]


def _angle(points, pole):
    a = np.unwrap(np.arctan2(points[:, 0] - pole[0], points[:, 1] - pole[1]))
    if a[-1] <= a[0] or np.min(np.diff(a)) < -1e-8:
        raise quality_error("A port section cannot be mapped with a single angular chart")
    return (a - a[0]) / (a[-1] - a[0])


def _sample_sections(wires, h):
    flat = [w for slab in wires for pair in slab for w in pair]
    key_directions = [w.points[w.features].mean(axis=0) - w.carrier[:2] for w in flat if len(w.features)]
    pole = np.zeros(2)
    if key_directions:
        direction = np.mean(key_directions, axis=0)
        if np.linalg.norm(direction) > 1e-6 * h:
            pole = 0.46 * min(w.carrier[2] for w in flat) * direction / np.linalg.norm(direction)
    angles = [_angle(w.points, pole) for w in flat]
    arc = [_arc(w.points) for w in flat]
    # Two close trim knots on different contours may occupy the same angular
    # station. Each contour still interpolates its own exact CAD vertex there.
    merge = 0.65 * h / max(d[-1] for d in arc)
    groups = []
    for k, (w, t) in enumerate(zip(flat, angles)):
        for u in t[w.corners]:
            hits = [
                (abs(u - c), j) for j, (c, m) in enumerate(groups) if abs(u - c) < merge and k not in m
            ]
            if hits:
                j = min(hits)[1]
                m = groups[j][1]
                m[k] = u
                groups[j] = (np.mean(list(m.values())), m)
            else:
                groups.append((u, {k: u}))
    groups.sort(key=lambda pair: pair[0])
    coordinate = np.array([q for q, _ in groups])
    knots = []
    for k in range(len(flat)):
        slots = [j for j, (_, m) in enumerate(groups) if k in m]
        parameters = [groups[j][1][k] for j in slots]
        if min(np.diff(parameters)) <= 0:
            raise quality_error("Incompatible ordering of axial trim corners")
        knots.append(np.interp(np.interp(coordinate, coordinate[slots], parameters), angles[k], arc[k]))
    count = np.maximum(1, np.rint(np.max(np.diff(knots), axis=0) / (0.93 * h))).astype(int)
    samples = []
    for w, dist, kn in zip(flat, arc, knots):
        stations = np.r_[
            np.concatenate([np.linspace(a, b, n + 1)[:-1] for a, b, n in zip(kn, kn[1:], count)]),
            dist[-1],
        ]
        samples.append(w.sample(stations / dist[-1]))
    return np.asarray(samples).reshape(len(wires), 2, 2, -1, 2)


def _fit_band(a, b, count, h):
    grid = np.linspace(chart_coordinates(a, h), chart_coordinates(b, h), count + 1)
    tags = np.arange(grid.size // 2).reshape(grid.shape[:2])
    cells = np.stack((tags[:-1, :-1], tags[:-1, 1:], tags[1:, 1:], tags[1:, :-1]), axis=-1).reshape(
        -1, 4
    )
    points = grid.reshape(-1, 2)
    p, q, r = points[cells[0, :3]]
    if np.linalg.det(np.stack((q - p, r - p))) < 0:
        cells = cells[:, ::-1]
    fixed = np.zeros(tags.shape, dtype=bool)
    fixed[[0, -1]] = True
    fixed[:, [0, -1]] = True
    points = quad_smooth(points, cells, fixed.ravel(), iterations=45)

    def plane(uv):
        return np.column_stack((uv, np.zeros(len(uv)))), uv

    fit_on_cad(points, cells, fixed.ravel(), plane, min_sine=0.55, max_ratio=3.55)
    fitted = points.reshape(grid.shape)
    fitted[0], fitted[-1] = a, b
    return fitted


class AnnularSlabs:
    def __init__(self, body, wires, h):
        self.body = body
        self.h = h
        self.wires = wires
        self.samples = _sample_sections(wires, h)
        self.radii = np.asarray([[[w.carrier for w in pair] for pair in slab] for slab in wires])
        self.counts = []
        for pair in self.samples:
            d = np.linalg.norm(pair[0, 1] - pair[0, 0], axis=1)
            self.counts.append(max(2, int(np.ceil(np.mean(d) / (0.95 * h) - 1e-9))))
        # A material ledge must admit a proportionate radial spacing on its end face.
        limits = np.array(self.counts)
        for i in range(len(limits) - 1):
            a, b = self.profiles(i, 1)
            c, d = self.profiles(i + 1, 0)
            for lower, upper in ((a, c), (b, d)):
                gap = np.linalg.norm(lower - upper, axis=1)
                if gap.max() < 1e-7 * body.span:
                    continue
                left = np.linalg.norm(np.diff(lower, axis=0), axis=1)
                right = np.linalg.norm(np.diff(upper, axis=0), axis=1)
                chord = np.minimum(left, right)
                # Use local face widths, including the short edges at a keyway.
                delta = max(
                    1, int(np.ceil(np.max(np.minimum(gap[:-1], gap[1:]) / (3.4 * chord)) - 1e-8))
                )
                wider = i if limits[i] > limits[i + 1] else i + 1
                self.counts[wider] = max(self.counts[wider], limits[2 * i + 1 - wider] + delta)
        self.cap_grids = []
        for i in range(len(wires)):
            self.cap_grids.append(tuple(self._end_grid(i, end) for end in (0, 1)))

    def _carriers(self, i, t):
        return self.radii[i, 0] + ((np.asarray(t)[..., None, None] - 0.1) / 0.8) * (
            self.radii[i, 1] - self.radii[i, 0]
        )

    def profiles(self, i, t):
        curves = self.samples[i, 0].copy()
        for k in range(2):
            if not self.wires[i][0][k].circular:
                if np.max(abs(curves[k] - self.samples[i, 1, k])) > 1e-7 * self.body.span:
                    raise quality_error("The keyway varies along the axial slab")
                continue
            center = self._carriers(i, t)[k]
            # Evaluate the circular/conical carrier at the station itself. The
            # endpoints lie exactly on the two port cut planes at every radius.
            fractions = []
            for j in (0, 1):
                origin = self.radii[i, j, k, :2]
                fractions.append(_angle(self.samples[i, j, k], origin))
            u = fractions[0] + (t - 0.1) / 0.8 * (fractions[1] - fractions[0])
            w = self.body.width
            first, last = np.arcsin((np.array([w, -w]) - center[0]) / center[2])
            theta = first + u * (last + 2 * np.pi - first)
            curves[k] = center[:2] + center[2] * np.column_stack((np.sin(theta), np.cos(theta)))
        return curves

    def _neighbor(self, i, end):
        j = i + 2 * end - 1
        if j < 0 or j >= len(self.wires):
            return None
        inner, outer = self.profiles(i, end)
        a, b = self.profiles(j, 1 - end)
        same_inner = np.max(abs(inner - a)) < 1e-7 * self.body.span
        same_outer = np.max(abs(outer - b)) < 1e-7 * self.body.span
        if not (same_inner or same_outer):
            raise quality_error("Overlapping changes of inner and outer port shoulders")
        if self.counts[i] == self.counts[j] and same_inner != same_outer:
            raise quality_error("A port shoulder requires additional radial stations")
        if self.counts[j] >= self.counts[i]:
            return None
        return (j, same_inner)

    def _end_grid(self, i, end):
        n = self.counts[i]
        a, b = self.profiles(i, end)
        neighbor = self._neighbor(i, end)
        if neighbor is None:
            return _fit_band(a, b, n, self.h)
        j, same_inner = neighbor
        lower, upper = self.profiles(j, 1 - end)
        if same_inner:
            return np.concatenate(
                (
                    _fit_band(a, upper, self.counts[j], self.h)[:-1],
                    _fit_band(upper, b, n - self.counts[j], self.h),
                )
            )
        return np.concatenate(
            (
                _fit_band(a, lower, n - self.counts[j], self.h)[:-1],
                _fit_band(lower, b, self.counts[j], self.h),
            )
        )

    def _y_range(self, i, t, x):
        center = self._carriers(i, t)
        radicand = center[..., 2] ** 2 - (x[..., None] - center[..., 0]) ** 2
        if np.any(radicand <= 0):
            raise quality_error("Port footprint extends beyond an annular carrier")
        return center[..., 1] + np.sqrt(radicand)

    def _y_cap(self, i, end, x):
        a, b = self._y_range(i, end, x).T
        n = self.counts[i]
        neighbor = self._neighbor(i, end)
        if neighbor is None:
            return np.linspace(a, b, n + 1).T
        j, same_inner = neighbor
        lower, upper = self._y_range(j, 1 - end, x).T
        if same_inner:
            return np.vstack(
                (
                    np.linspace(a, upper, self.counts[j] + 1)[:-1],
                    np.linspace(upper, b, n - self.counts[j] + 1),
                )
            ).T
        return np.vstack(
            (
                np.linspace(a, lower, n - self.counts[j] + 1)[:-1],
                np.linspace(lower, b, self.counts[j] + 1),
            )
        ).T

    def station_y(self, i, x, z):
        lo, hi = self.body.levels[i : i + 2]
        t = (z - lo) / (hi - lo)
        grid = self._y_cap(i, 0, x) * (1 - t[:, None]) + self._y_cap(i, 1, x) * t[:, None]
        exact = self._y_range(i, t, x)
        return (
            grid + np.linspace(exact[:, 0] - grid[:, 0], exact[:, 1] - grid[:, -1], self.counts[i] + 1).T
        )

    def background(self, side_z):
        nodes = []
        cells = []
        for i, stations in enumerate(side_z):
            lo, hi = self.body.levels[i : i + 2]
            t = (stations - lo) / (hi - lo)
            a, b = self.cap_grids[i]
            xy = a[None] * (1 - t[:, None, None, None]) + b[None] * t[:, None, None, None]
            for j, tj in enumerate(t):
                exact = self.profiles(i, tj)
                xy[j] += np.linspace(exact[0] - xy[j, 0], exact[1] - xy[j, -1], self.counts[i] + 1)
            xyz = np.concatenate(
                (xy, np.broadcast_to(stations[:, None, None, None], xy.shape[:-1] + (1,))), axis=-1
            )
            tags = np.arange(xyz.size // 3).reshape(xyz.shape[:3]) + sum(map(len, nodes))
            corners = np.stack(
                (tags[:-1, :-1, :-1], tags[:-1, :-1, 1:], tags[:-1, 1:, 1:], tags[:-1, 1:, :-1]), axis=-1
            )
            table = np.concatenate((corners, corners + tags.shape[1] * tags.shape[2]), axis=-1)
            nodes.append(xyz.reshape(-1, 3))
            cells.append(table.reshape(-1, 8))
        return nodes, cells
