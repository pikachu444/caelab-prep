"""Rotation-minimizing circular pipe sweeps, with drilled coaxial end flanges.

A pair of trimmed toroidal skins supplies the spine and wall radii. End
features are recovered from their planar circular trims. A volume identity
checks the complete solid before constructing the connected cross sections.
"""

import itertools
from dataclasses import dataclass
from math import ceil, pi, tau

import numpy as np

from ...cae_core.errors import PrepError
from .pipe_skin import publish
from .quality_audit import check_surface


def _divisions(ratio):
    # STEP roundoff from a rigid transform can straddle an exact integer.
    return ceil(ratio - 1e-9)


def _unit(v):
    return v / np.linalg.norm(v)


def _boundary(model, dim, tag):
    return [child for _, child in model.getBoundary([(dim, tag)], oriented=False)]


def _center_on_spine(model, face, u):
    poles = model.getValue(2, face, [u, 0.0, u, pi]).reshape(2, 3)
    return poles.mean(axis=0), np.linalg.norm(poles[1] - poles[0]) / 2


@dataclass(frozen=True)
class Bend:
    origin: np.ndarray
    radial: np.ndarray
    tangent: np.ndarray
    normal: np.ndarray
    radius: float
    arc: float
    tube_radius: float

    def frame(self, angle):
        r = np.cos(angle) * self.radial + np.sin(angle) * self.tangent
        t = -np.sin(angle) * self.radial + np.cos(angle) * self.tangent
        return self.origin + self.radius * r, r, t


def _bend(model, face):
    low, high = model.getParametrizationBounds(2, face)
    length = high[0] - low[0]
    if abs(high[1] - low[1] - tau) > 1e-6 or not 1e-5 < length < tau - 1e-5:
        return None
    a, radius = _center_on_spine(model, face, low[0])
    b, _ = _center_on_spine(model, face, low[0] + length / 2)
    c, _ = _center_on_spine(model, face, high[0])
    v, w = b - a, c - a
    normal = _unit(np.cross(v, w))
    delta = np.linalg.solve(np.array((v, w, normal)), (0.5 * v @ v, 0.5 * w @ w, 0.0))
    radial = -_unit(delta)
    return Bend(a + delta, radial, np.cross(normal, radial), normal, np.linalg.norm(delta), length, radius)


def _circle(model, edge):
    if model.getType(1, edge) != "Circle":
        return None
    low, high = model.getParametrizationBounds(1, edge)
    if abs(high[0] - low[0] - tau) > 1e-6:
        return None
    center = np.array(model.occ.getCenterOfMass(1, edge))
    return center, model.occ.getMass(1, edge) / tau


@dataclass(frozen=True)
class Port:
    length: float
    shoulder: float
    fillet: float
    radius: float
    holes: tuple  # (polar radius of center, angle in transported frame, bore radius)


def _port(model, faces, bend, inner, end):
    center, radial, t = bend.frame(bend.arc if end else 0.0)
    t = t if end else -t
    tol = 1e-7 * bend.radius
    planes = []
    for s in faces:
        loops = [_circle(model, e) for e in _boundary(model, 2, s)]
        if not loops or any(loop is None for loop in loops):
            return None
        distance = (loops[0][0] - center) @ t
        if distance < -tol:
            continue
        offset = center + distance * t
        central, holes = [], []
        for p, r in loops:
            vec = p - offset
            if abs(vec @ t) > tol:
                break
            if np.linalg.norm(vec) < tol:
                central.append(r)
            else:
                holes.append((np.linalg.norm(vec), np.arctan2(vec @ bend.normal, vec @ radial), r))
        else:
            if len(central) == 2:
                planes.append((distance, *sorted(central), holes))
    planes.sort(key=lambda row: row[0])
    outer = bend.tube_radius
    if len(planes) == 1:
        length, r0, r1, holes = planes[0]
        if abs(r0 - inner) < tol and abs(r1 - outer) < tol and not holes:
            return Port(max(length, 0.0), max(length, 0.0), 0.0, outer, ())
    if len(planes) != 2:
        return None
    shoulder, neck, rf, holes = planes[0]
    length, inlet, cap, openings = planes[1]
    if (
        abs(inlet - inner) > tol
        or abs(rf - cap) > tol
        or rf <= neck
        or neck < outer - tol
        or shoulder < neck - outer - tol
        or length <= shoulder
        or len(holes) != len(openings)
    ):
        return None
    for rho, phi, r in holes:
        if rho - r <= neck or rho + r >= rf:
            return None
        if not any(
            abs(rho - a) < tol and rho * abs(np.sin((phi - b) / 2)) < tol and abs(r - c) < tol
            for a, b, c in openings
        ):
            return None
    return Port(length, shoulder, max(neck - outer, 0.0), rf, tuple(holes))


def classify(gmsh, volume, h):
    model = gmsh.model
    faces = _boundary(model, 3, volume)
    kinds = {s: model.getType(2, s) for s in faces}
    if set(kinds.values()) - {"Torus", "Plane", "Cylinder"}:
        return None
    bends = [b for s, k in kinds.items() if k == "Torus" and (b := _bend(model, s)) is not None]
    if len(bends) != 2:
        return None
    small, bend = sorted(bends, key=lambda b: b.tube_radius)
    ri, ro = small.tube_radius, bend.tube_radius
    tol = 1e-7 * bend.radius
    if (
        np.linalg.norm(small.origin - bend.origin) > tol
        or abs(small.radius - bend.radius) > tol
        or abs(small.arc - bend.arc) * bend.radius > tol
        or not 0 < ri < ro < bend.radius
    ):
        return None
    planes = [s for s, k in kinds.items() if k == "Plane"]
    ends = tuple(_port(model, planes, bend, ri, i) for i in range(2))
    if any(p is None for p in ends):
        return None
    area = pi * (ro**2 - ri**2)
    expected = area * bend.radius * bend.arc
    for p in ends:
        f = p.fillet
        # Revolve the quarter-circle neck profile around its straight tangent axis.
        expected += area * (p.shoulder - f)
        expected += pi * ((ro + f) ** 2 * f - (ro + f) * pi * f * f / 2 + 2 * f**3 / 3 - ri**2 * f)
        expected += pi * (p.radius**2 - ri**2 - sum(r * r for _, _, r in p.holes)) * (p.length - p.shoulder)
    if abs(model.occ.getMass(3, volume) - expected) > 1e-7 * expected:
        return None
    return bend, ri, ends


def _sectors(ports, h, wall):
    """Shared circumferential stations; split only at measured bore-chart sides."""
    windows = []
    cuts = [0.0, tau]
    radius = max(p.radius for p in ports)
    # Bound the chordal deviation of each circle relative to the material wall.
    angle_step = min(h / radius, tau / 12, 2 * np.arccos(1 - min(0.1 * wall / radius, 1.0)))
    for p in ports:
        local = []
        for rho, phi, r in p.holes:
            half = np.arcsin(min(0.95, 1.6 * r / rho))
            start, end = (phi - half) % tau, (phi + half) % tau
            cuts.extend((start, end))
            local.append((start, end, rho, phi, r))
        windows.append(local)
    cuts.sort()
    unique = [cuts[0]]
    for angle in cuts[1:]:
        if angle - unique[-1] > 1e-9:
            unique.append(angle)
    angles = np.concatenate(
        [
            np.linspace(a, b, max(1, _divisions((b - a) / angle_step)), endpoint=False)
            for a, b in itertools.pairwise(unique)
        ]
    )
    return angles, windows


def _flange(angles, port, windows, inner, neck, thickness_layers, h):
    """Build the end chart around each hole, sharing the pipe's radial O-grid."""
    n = len(angles)
    circle = np.column_stack((np.cos(angles), np.sin(angles)))
    divisions = max(2, _divisions((port.radius - neck) / h))
    radii = np.r_[
        np.linspace(inner, neck, thickness_layers + 1), np.linspace(neck, port.radius, divisions + 1)[1:]
    ]
    grid = np.arange(len(radii) * n).reshape(-1, n)
    points = list((radii[:, None, None] * circle[None, :, :]).reshape(-1, 2))
    holes = np.zeros(n, dtype=bool)
    patches = []
    for start, end, rho, phi, bore in windows:
        j0, j1 = [int(np.argmin(abs(np.angle(np.exp(1j * (angles - x)))))) for x in (start, end)]
        span = (j1 - j0) % n
        ids = (j0 + np.arange(span + 1)) % n
        if span < 1 or holes[ids[:-1]].any():
            raise PrepError("unsupported_flange_layout", "Overlapping flange bore charts.")
        holes[ids[:-1]] = True
        patches.append((ids, rho, phi, bore))
    quads = []
    for k in range(len(radii) - 1):
        for j in range(n):
            if k >= thickness_layers and holes[j]:
                continue
            jp = (j + 1) % n
            quads.append((grid[k, j], grid[k + 1, j], grid[k + 1, jp], grid[k, jp]))
    for idx, rho, phi, bore in patches:
        j0, j1 = idx[0], idx[-1]
        rim = np.r_[
            grid[thickness_layers:-1, j0],
            grid[-1, idx[:-1]],
            grid[:thickness_layers:-1, j1],
            grid[thickness_layers, idx[:0:-1]],
        ]
        edge = np.array(points)[rim]
        center = rho * np.array((np.cos(phi), np.sin(phi)))
        offsets = edge - center
        lengths = np.linalg.norm(offsets, axis=1)
        if np.min(lengths) <= bore:
            raise PrepError("unsupported_flange_layout", "Flange hole exceeds its polar sector.")
        # A uniform arc distribution avoids crowding the bore nodes where the
        # outer sector has long straight sides. Fit the angular phase to the
        # rim to avoid a preferred start edge in the annular chart.
        rim_angles = np.unwrap(np.arctan2(offsets[:, 1], offsets[:, 0]))
        bore_angles = tau * np.arange(len(rim)) / len(rim)
        bore_angles += np.mean(rim_angles - bore_angles)
        inside = center + bore * np.column_stack((np.cos(bore_angles), np.sin(bore_angles)))
        steps = max(1, min(_divisions((lengths.max() - bore) / h), int((lengths.min() - bore) / (0.18 * h))))
        prev = rim
        for t in np.linspace(0, 1, steps + 1)[1:]:
            loop = np.arange(len(prev)) + len(points)
            points.extend((1 - t) * edge + t * inside)
            quads.extend(zip(prev, np.roll(prev, -1), np.roll(loop, -1), loop, strict=True))
            prev = loop
    # Interior polar stations replaced by a bore ring have no material nodes.
    quads = np.asarray(quads)
    used, conn = np.unique(quads, return_inverse=True)
    return (
        np.array(points)[used],
        conn.reshape(quads.shape),
        np.searchsorted(used, grid[: thickness_layers + 1].ravel()),
    )


def emit(gmsh, volume, plan, h):
    bend, ri, ports = plan
    ro = bend.tube_radius
    angles, windows = _sectors(ports, h, ro - ri)
    n = len(angles)
    nr = max(2, _divisions((ro - ri) / h))
    unit = np.column_stack((np.cos(angles), np.sin(angles)))
    grid = np.arange(n * (nr + 1)).reshape(nr + 1, n)
    surface = np.stack(
        (grid[:-1], grid[1:], np.roll(grid[1:], -1, axis=1), np.roll(grid[:-1], -1, axis=1)), axis=-1
    ).reshape(-1, 4)
    section = (np.linspace(ri, ro, nr + 1)[:, None, None] * unit[None, :, :]).reshape(-1, 2)
    check_surface(np.column_stack((section, np.zeros(len(section)))), surface)
    points, cells = [], []

    def append(xyz):
        ids = np.arange(len(xyz)) + len(points)
        points.extend(xyz)
        return ids

    def join(a, b, faces):
        bottom, top = a[faces], b[faces]
        rows = np.column_stack((bottom, top))
        coords = np.asarray([points[i] for i in rows[0]])
        if np.cross(coords[1] - coords[0], coords[3] - coords[0]) @ (coords[4] - coords[0]) < 0:
            rows = rows[:, [0, 3, 2, 1, 4, 7, 6, 5]]
        cells.append(rows)

    def tube(center, radial, outer, advance=0.0):
        xy = (np.linspace(ri, outer, nr + 1)[:, None, None] * unit[None, :, :]).reshape(-1, 2)
        return append(center + xy[:, 0, None] * radial + xy[:, 1, None] * bend.normal + advance)

    endpoints = []
    previous = None
    stages = max(2, _divisions((bend.radius + ro) * bend.arc / h))
    for angle in np.linspace(0.0, bend.arc, stages + 1):
        center, radial, _ = bend.frame(angle)
        ring = tube(center, radial, ro)
        if previous is None:
            endpoints.append(ring)
        else:
            join(previous, ring, surface)
        previous = ring
    endpoints.append(previous)
    for end, (port, ring) in enumerate(zip(ports, endpoints, strict=True)):
        center, radial, t = bend.frame(bend.arc if end else 0.0)
        t = t if end else -t
        straight = port.shoulder - port.fillet
        for s in np.linspace(0, straight, max(0, _divisions(straight / h)) + 1)[1:]:
            other = tube(center + s * t, radial, ro)
            join(ring, other, surface)
            ring = other
        length = port.length - port.shoulder
        advance = np.zeros((len(ring), 1))
        if port.fillet:
            f = port.fillet
            steps = max(2, _divisions(0.5 * pi * f / h))
            if steps == 2:
                stations = (pi / 6, pi / 2)
            else:
                stations = np.linspace(0, pi / 2, steps + 1)[1:]
                # A planar last row tends to fold against a refined tangent fillet.
                # Bend the last cross section towards the straight bore so the
                # outer row meets the tangent fillet transversely at fine sizes.
                width = ro + f - ri
                depth = min(0.4 * length, width)
                offset = -depth * np.expm1(-np.linspace(width, 0, nr + 1) / depth)
                advance = np.repeat(offset, n)[:, None]
            for theta in stations:
                s = straight + f * np.sin(theta)
                outer = ro + f * (1 - np.cos(theta))
                other = tube(center + s * t, radial, outer, np.sin(theta) ** 2 * advance * t)
                join(ring, other, surface)
                ring = other
        if length <= 0:
            continue
        xy, quad, common = _flange(angles, port, windows[end], ri, ro + port.fillet, nr, h)
        check_surface(np.column_stack((xy, np.zeros(len(xy)))), quad)
        frame = xy[:, 0, None] * radial + xy[:, 1, None] * bend.normal
        current = np.zeros(len(xy), dtype=int)
        current[common] = ring
        extra = np.ones(len(xy), dtype=bool)
        extra[common] = False
        current[extra] = append(center + port.shoulder * t + frame[extra])
        bowed = np.zeros_like(frame)
        bowed[common] = advance * t
        for s in np.linspace(port.shoulder, port.length, max(2, _divisions(length / h)) + 1)[1:]:
            following = append(center + s * t + frame + ((port.length - s) / length) * bowed)
            join(current, following, quad)
            current = following
    publish(gmsh, volume, np.asarray(points), np.concatenate(cells), h)
