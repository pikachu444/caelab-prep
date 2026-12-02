"""Measure horizontal sections of a stepped annular solid with a radial port."""

from dataclasses import dataclass
from uuid import uuid4

import numpy as np

from .defeature import face_normal, face_point
from .quality_audit import quality_error


def chart_coordinates(xy, h):
    """Suppress CAD roundoff in the local metric used for discrete chart decisions."""
    return np.round(xy, int(8 - np.floor(np.log10(h))))


@dataclass(frozen=True)
class Cylinder:
    face: int
    radius: float
    center: np.ndarray
    axis: np.ndarray
    area: float


def _cylinder(model, face):
    lo, hi = model.getParametrizationBounds(2, face)
    v = (lo[1] + hi[1]) / 2
    angles = lo[0] + np.arange(3) * (2 * np.pi / 3)
    uv = np.column_stack((angles, np.full(3, v)))
    points = model.getValue(2, face, uv.ravel()).reshape(3, 3)
    center = points.mean(axis=0)
    along = model.getDerivative(2, face, uv[0])[3:]
    return Cylinder(
        face,
        float(np.linalg.norm(points[0] - center)),
        center,
        along / np.linalg.norm(along),
        model.occ.getMass(2, face),
    )


@dataclass(frozen=True)
class PortedBody:
    origin: np.ndarray
    frame: np.ndarray
    levels: np.ndarray
    width: float
    hole: float
    collar: float
    tip: float
    span: float


def find_port(gmsh, volume, h):
    model = gmsh.model
    faces = [tag for _, tag in model.getBoundary([(3, volume)], oriented=False)]
    if any(model.getType(2, f) not in ("Plane", "Cylinder", "Cone") for f in faces):
        return None
    cylinders = [_cylinder(model, f) for f in faces if model.getType(2, f) == "Cylinder"]
    if not cylinders:
        return None
    shell = max(cylinders, key=lambda c: c.area)
    axial = shell.axis
    transverse = [c for c in cylinders if abs(c.axis @ axial) < 1e-8]
    if len(transverse) != 2:
        return None
    hole, boss = sorted(transverse, key=lambda c: c.radius)
    if boss.radius <= hole.radius or abs(boss.axis @ hole.axis) < 1 - 1e-8:
        return None
    span = np.linalg.norm(np.diff(np.reshape(model.getBoundingBox(3, volume), (2, 3)), axis=0))
    tol = span * 1e-8
    if np.linalg.norm(np.cross(boss.center - hole.center, hole.axis)) > tol:
        return None
    along = hole.axis * np.sign(hole.axis @ (boss.center - shell.center))
    across = np.cross(along, axial)
    bore = [
        c
        for c in cylinders
        if abs(c.axis @ axial) > 1 - 1e-8 and abs(across @ (c.center - hole.center)) < tol
    ]
    if not bore or np.linalg.norm(across) < 1e-8:
        return None
    center = max(bore, key=lambda c: c.radius).center
    origin = center + axial * ((hole.center - center) @ axial)

    def neighbors(c):
        return {
            int(other): e
            for _, e in model.getBoundary([(2, c.face)], oriented=False)
            for other in model.getAdjacencies(1, e)[0]
            if other != c.face
        }

    inner, outer = neighbors(hole), neighbors(boss)
    # A radial port opens into the lumen, with both cylinders ending on a
    # common annular outlet. A blind stepped cut has a planar bottom.
    if not any(model.getType(2, f) in ("Cylinder", "Cone") for f in inner):
        return None
    outer_rims = [e for f, e in outer.items() if model.getType(2, f) in ("Cylinder", "Cone")]
    if not outer_rims:
        return None
    wall_height = -np.inf
    for e in outer_rims:
        lo, hi = model.getParametrizationBounds(1, e)
        rim = model.getValue(1, e, np.linspace(lo[0], hi[0], 17)).reshape(-1, 3)
        wall_height = max(wall_height, ((rim - origin) @ along).max())
    caps, outlets = [], []
    for f in faces:
        if model.getType(2, f) != "Plane":
            continue
        point = face_point(gmsh, f)
        normal = face_normal(gmsh, f, point)
        if abs(normal @ axial) > 1 - 1e-8:
            caps.append((point - origin) @ axial)
        if (
            f in inner
            and f in outer
            and abs(normal @ along) > 1 - 1e-8
            and (point - origin) @ along > wall_height + tol
        ):
            outlets.append((point - origin) @ along)
    if not outlets or not caps or min(caps) >= -boss.radius or max(caps) <= boss.radius:
        return None
    # The two axial cut planes must pass through the inner carrier on both
    # sides of the boss, including when the bore is eccentric.
    carriers = [
        c
        for c in cylinders
        if abs(c.axis @ axial) > 1 - 1e-8
        and np.linalg.norm(np.cross(c.center - origin, axial)) < c.radius - tol
    ]
    if not carriers:
        return None
    clearance = min(c.radius - abs((c.center - origin) @ across) for c in carriers)
    gap = clearance - boss.radius
    if gap <= 2 * tol:
        return None
    width = min(boss.radius + h, clearance - min(0.25 * h, 0.5 * gap))
    levels = np.sort(caps)
    levels = levels[np.r_[True, np.diff(levels) > tol]]
    # OCC's equivalent STEP axes differ by roundoff after a rigid motion.
    # Give the planar recombiner identical intrinsic dimensions to well
    # inside the CAD projection tolerance; its tie breaking is discrete.
    digits = int(10 - np.floor(np.log10(h)))
    return PortedBody(
        origin,
        np.stack((across, along, axial)),
        np.round(levels, digits),
        round(float(width), digits),
        round(float(hole.radius), digits),
        round(float(boss.radius), digits),
        round(float(max(outlets)), digits),
        span,
    )


@dataclass(frozen=True)
class Wire:
    points: np.ndarray
    corners: np.ndarray
    features: np.ndarray
    origins: np.ndarray  # Exact 2D circle center on every curved segment.
    curved: np.ndarray
    carrier: np.ndarray  # center and radius of the continuation across the port
    circular: bool

    def sample(self, fractions):
        chords = np.linalg.norm(np.diff(self.points, axis=0), axis=1)
        distance = np.r_[0, np.cumsum(chords)]
        s = np.clip(fractions, 0, 1) * distance[-1]
        i = np.searchsorted(distance, s, side="right").clip(1, len(distance) - 1) - 1
        t = (s - distance[i]) / chords[i]
        p = (1 - t[:, None]) * self.points[i] + t[:, None] * self.points[i + 1]
        curved = self.curved[i]
        center = self.origins[i[curved]]
        radial = p[curved] - center
        p[curved] = (
            center
            + radial
            * (np.linalg.norm(self.points[i[curved]] - center, axis=1) / np.linalg.norm(radial, axis=1))[
                :, None
            ]
        )
        return p


def _make_wire(parts, tol):
    points, origins, curved, marks, circles = [], [], [], [0], []
    features = []
    for i, (p, c) in enumerate(parts):
        if i:
            previous, prev_center = parts[i - 1]
            if np.linalg.norm(previous[-1] - p[0]) > tol:
                raise quality_error("Open transverse section wire")
            v = previous[-1] - previous[-2]
            w = p[1] - p[0]
            if (
                (c is None) != (prev_center is None)
                or (c is not None and np.linalg.norm(c - prev_center) > tol)
                or v @ w < 0.999 * np.linalg.norm(v) * np.linalg.norm(w)
            ):
                features.append(len(points))
            marks.append(len(points))
        points.extend(p[:-1])
        origins.extend([np.zeros(2) if c is None else c] * (len(p) - 1))
        curved.extend([c is not None] * (len(p) - 1))
        if c is not None:
            circles.append(
                (np.linalg.norm(np.diff(p, axis=0), axis=1).sum(), np.r_[c, np.linalg.norm(p[0] - c)])
            )
    if not circles:
        raise quality_error("A cut through a port does not meet circular walls")
    marks.append(len(points))
    points.append(parts[-1][0][-1])
    return Wire(
        np.stack(points),
        np.array(marks),
        np.array(features, dtype=int),
        np.stack(origins),
        np.array(curved),
        max(circles, key=lambda row: row[0])[1],
        not features and all(curved),
    )


def _section(gmsh, body, volume, z):
    from .decompose import _plane_tool

    m, occ = gmsh.model, gmsh.model.occ
    frame, o = body.frame, body.origin
    cut = _plane_tool(gmsh, o + frame[2] * z, frame[2], frame[0], body.span)
    slices, _ = occ.intersect([(2, cut)], [volume], removeTool=False)
    occ.synchronize()
    if len(slices) != 1:
        raise quality_error("Ported tube lacks a single C-shaped section")
    _, face = slices[0]
    loops = m.occ.getCurveLoops(face)[1]
    if len(loops) != 1:
        raise quality_error("Additional openings in a ported axial section")
    pieces = []
    for _, signed in m.getBoundary([(2, face)], oriented=True, combined=False):
        edge = abs(signed)
        lo, hi = m.getParametrizationBounds(1, edge)
        kind = m.getType(1, edge)
        if kind not in ("Circle", "Line"):
            raise quality_error("Unsupported curve on an axial section")
        t = np.linspace(lo[0], hi[0], 257)
        p = (m.getValue(1, edge, t).reshape(-1, 3) - o) @ frame[:2].T
        center = None
        if kind == "Circle":
            eval_t = lo[0] + np.arange(3) * 2 * np.pi / 3
            center = (m.getValue(1, edge, eval_t).reshape(-1, 3).mean(0) - o) @ frame[:2].T
        pieces.append((p if signed > 0 else p[::-1], center))
    tol = 1e-8 * body.span
    ends = [
        i
        for i, (p, _) in enumerate(pieces)
        if np.ptp(p[:, 0]) < tol and abs(abs(p[0, 0]) - body.width) < tol and p[:, 1].min() > 0
    ]
    if len(ends) != 2:
        raise quality_error("The port cuts do not meet both walls once")
    a, b = ends
    wires = []
    for rows in (pieces[a + 1 : b], pieces[b + 1 :] + pieces[:a]):
        if rows[0][0][0, 0] < 0:
            rows = [(p[::-1], c) for p, c in rows[::-1]]
        wires.append(_make_wire(rows, tol))
    occ.remove(slices, recursive=True)
    occ.synchronize()
    return sorted(wires, key=lambda w: w.carrier[2])


def read_sections(gmsh, body, step):
    m = gmsh.model
    old = m.getCurrent()
    m.add("port-section-" + uuid4().hex)
    try:
        occ = m.occ
        (root,) = occ.importShapes(str(step))
        o, B, w, span = body.origin, body.frame, body.width, body.span
        ids = [
            occ.addPoint(*(o + i * w * B[0] + j * span * B[2]))
            for i, j in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        ]
        edges = [occ.addLine(a, b) for a, b in zip(ids, ids[1:] + ids[:1])]
        cap = occ.addPlaneSurface([occ.addCurveLoop(edges)])
        cutter = next(dt for dt in occ.extrude([(2, cap)], *(span * B[1])) if dt[0] == 3)
        out, history = occ.fragment([root], [cutter])
        occ.synchronize()
        material = [dt for dt in history[0] if dt[0] == 3]
        if len(material) != 2:
            raise quality_error("The port strip did not isolate two material regions")
        # Distinguish by the axial C-section's extension to negative transverse y.
        background = min(material, key=lambda dt: (np.array(occ.getCenterOfMass(*dt)) - o) @ B[1])
        occ.remove([dt for dt in out if dt[0] == 3 and dt not in material], recursive=True)
        occ.synchronize()
        return [
            [_section(gmsh, body, background, z + s * (top - z)) for s in (0.1, 0.9)]
            for z, top in zip(body.levels[:-1], body.levels[1:])
        ]
    finally:
        m.remove()
        m.setCurrent(old)
