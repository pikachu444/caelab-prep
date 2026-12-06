"""Conformal planar charts between corresponding offset CAD wires."""

from dataclasses import dataclass
from math import ceil

import numpy as np

from ...cae_core.errors import PrepError


@dataclass(frozen=True)
class TrimArc:
    tag: int
    vertices: tuple
    lo: float
    hi: float
    length: float
    reverse: bool


class Wire:
    """An ordered line/circle wire parametrized by oriented physical length."""

    def __init__(self, model, loop):
        self.model = model
        data = []
        for edge in map(int, loop):
            ends = tuple(map(int, model.getAdjacencies(1, edge)[1]))
            if len(ends) != 2 or model.getType(1, edge) not in ("Line", "Circle"):
                raise ValueError("Unsupported wire segment")
            low, high = model.getParametrizationBounds(1, edge)
            lo, hi = float(low[0]), float(high[0])
            length = model.occ.getMass(1, edge)
            if length <= 0 or hi <= lo:
                raise ValueError("Degenerate wire segment")
            xyz = model.getValue(1, edge, [lo, hi]).reshape(2, 3)
            point = model.getValue(0, ends[0], [])
            if np.linalg.norm(xyz[0] - point) > np.linalg.norm(xyz[1] - point):
                ends = ends[::-1]
            data.append((edge, ends, lo, hi, length))
        if not data:
            raise ValueError("Empty wire")
        first = set(data[0][1]) & set(data[-1][1])
        if len(first) != 1:
            raise ValueError("Ambiguous wire junction")
        start = current = first.pop()
        self.arcs = []
        for edge, ends, lo, hi, length in data:
            if current not in ends:
                raise ValueError("Open wire")
            reverse = current == ends[1] and ends[0] != ends[1]
            self.arcs.append(TrimArc(edge, ends, lo, hi, length, reverse))
            current = ends[0] if reverse else ends[1]
        if current != start:
            raise ValueError("Open wire")
        self.stations = np.r_[0.0, np.cumsum([a.length for a in self.arcs])]
        self.length = self.stations[-1]

    def sample(self, stations):
        stations = np.mod(stations, self.length)
        owner = np.searchsorted(self.stations, stations, side="right") - 1
        xyz = np.empty((len(stations), 3))
        edge_ids = np.empty(len(stations), dtype=int)
        uv = np.empty(len(stations))
        for i, arc in enumerate(self.arcs):
            loc = owner == i
            if not loc.any():
                continue
            fraction = (stations[loc] - self.stations[i]) / arc.length
            uv[loc] = arc.lo + (1.0 - fraction if arc.reverse else fraction) * (
                arc.hi - arc.lo
            )
            edge_ids[loc] = arc.tag
            xyz[loc] = self.model.getValue(1, arc.tag, uv[loc]).reshape(-1, 3)
        return xyz, edge_ids, uv

    def nearest(self, xyz):
        distance = np.full(len(xyz), np.inf)
        stations = np.zeros(len(xyz))
        for i, arc in enumerate(self.arcs):
            projected, _ = self.model.getClosestPoint(1, arc.tag, xyz.ravel())
            uv = self.model.getParametrization(1, arc.tag, projected).ravel()
            if self.model.getType(1, arc.tag) == "Circle":
                uv += 2 * np.pi * np.round(((arc.lo + arc.hi) / 2.0 - uv) / (2 * np.pi))
            uv = np.clip(uv, arc.lo, arc.hi)
            foot = self.model.getValue(1, arc.tag, uv).reshape(-1, 3)
            d = np.linalg.norm(foot - xyz, axis=1)
            closer = d < distance
            distance[closer] = d[closer]
            fraction = (uv[closer] - arc.lo) / (arc.hi - arc.lo)
            stations[closer] = (
                self.stations[i]
                + (1.0 - fraction if arc.reverse else fraction) * arc.length
            )
        return stations % self.length, distance


@dataclass
class Offset:
    outer: Wire
    inner: Wire
    knots: np.ndarray
    spans: np.ndarray
    thickness: float

    @classmethod
    def identify(cls, model, face, tol):
        loops = model.occ.getCurveLoops(face)[1]
        if len(loops) != 2:
            return None
        try:
            outer, inner = sorted(
                (Wire(model, loop) for loop in loops), key=lambda w: -w.length
            )
        except ValueError:
            return None
        rows, gaps = [], []
        for wire, other, swap in ((outer, inner, False), (inner, outer, True)):
            knots = wire.stations[:-1]
            sites = np.concatenate(
                [knots]
                + [
                    s + a.length * np.array([0.15, 0.35, 0.55, 0.75, 0.9])
                    for s, a in zip(knots, wire.arcs, strict=True)
                ]
            )
            projected, distance = other.nearest(wire.sample(sites)[0])
            gaps.extend(distance)
            pairs = np.column_stack((knots, projected[: len(knots)]))
            rows.extend(pairs[:, ::-1] if swap else pairs)
        gap = float(np.median(gaps))
        if gap <= tol or np.ptp(gaps) > tol:
            return None
        rows = np.asarray(rows)
        for i, wire in enumerate((outer, inner)):
            value = rows[:, i]
            value[(value < tol) | (value > wire.length - tol)] = 0.0
        rows = rows[np.argsort(rows[:, 0], kind="stable")]
        rows = rows[np.r_[True, np.diff(rows[:, 0]) > tol]]
        spans = np.roll(rows, -1, axis=0) - rows
        if len(rows) == 1:
            spans[0] = outer.length, inner.length
        else:
            spans[:, 0] %= outer.length
            advance = spans[:, 1] % inner.length
            if abs(advance.sum() - inner.length) <= tol:
                spans[:, 1] = advance
            else:
                spans[:, 1] = -((-spans[:, 1]) % inner.length)
                if abs(spans[:, 1].sum() + inner.length) > tol:
                    return None
        return cls(outer, inner, rows, spans, gap)

    def mesh_plan(self, h, minimum):
        nrows = max(2, ceil(self.thickness / h - 1e-8))
        spacing = min(h, 3.5 * self.thickness / nrows)
        counts = np.maximum(
            2,
            2
            * np.ceil(np.abs(self.spans).max(axis=1) / (2 * spacing) - 1e-8).astype(
                int
            ),
        )
        wires = (self.outer, self.inner)
        for i, wire in enumerate(wires):
            _, edges, _ = wire.sample(self.knots[:, i] + 0.5 * self.spans[:, i])
            for edge in np.unique(edges):
                slots = np.flatnonzero(edges == edge)
                while counts[slots].sum() < minimum.get(edge, 0):
                    slot = np.argmax(np.abs(self.spans[slots, i]) / counts[slots])
                    counts[slots[slot]] += 2
        stations = np.concatenate(
            [
                knot + (np.arange(n) / n)[:, None] * span
                for n, knot, span in zip(counts, self.knots, self.spans, strict=True)
            ]
        )
        samples, positions = [], {}
        for i, wire in enumerate(wires):
            xyz, edges, uv = wire.sample(stations[:, i])
            chord = np.linalg.norm(np.roll(xyz, -1, axis=0) - xyz, axis=1).min()
            if chord <= 0:
                raise PrepError(
                    "invalid_section_model",
                    "Coincident rim stations in an offset chart.",
                )
            nrows = max(nrows, ceil(self.thickness / (3.65 * chord) - 1e-8))
            samples.append((xyz, edges, uv))
            for arc in wire.arcs:
                close = 1e-8 * (arc.hi - arc.lo)
                interior = (
                    (edges == arc.tag) & (uv > arc.lo + close) & (uv < arc.hi - close)
                )
                positions[arc.tag] = (arc.lo, arc.hi, np.sort(uv[interior]))
        return nrows, samples, positions


def _rib(model, face):
    loops = model.occ.getCurveLoops(face)[1]
    if len(loops) != 1:
        return None
    try:
        arcs = Wire(model, loops[0]).arcs
    except ValueError:
        return None
    tangents = []
    for arc in arcs:
        end = [arc.hi, arc.lo] if arc.reverse else [arc.lo, arc.hi]
        directions = model.getDerivative(1, arc.tag, end).reshape(2, 3)
        directions /= np.linalg.norm(directions, axis=1)[:, None]
        tangents.append(-directions if arc.reverse else directions)
    corners = [
        i
        for i in range(len(arcs))
        if tangents[i - 1][1] @ tangents[i][0] < np.cos(np.deg2rad(30))
    ]
    if len(corners) != 4:
        return None
    sides = [
        arcs[i:j] if i < j else arcs[i:] + arcs[:j]
        for i, j in zip(corners, np.roll(corners, -1))
    ]
    lengths = np.array([sum(a.length for a in side) for side in sides])
    across = np.argmin(lengths) % 2
    if max(lengths[across::2]) > 0.5 * min(lengths[1 - across :: 2]):
        return None
    return sides, [arcs[i].vertices[int(arcs[i].reverse)] for i in corners], across


def plan_offsets(gmsh, faces, circular, h, seeds):
    model = gmsh.model
    tolerance = max(2e-7 * h, gmsh.option.getNumber("Geometry.Tolerance"))
    offsets = {
        f: strip
        for f in faces
        if f not in circular
        and (strip := Offset.identify(model, f, tolerance)) is not None
    }
    if not offsets:
        return {}, {}, {}
    edges = {
        a.tag
        for strip in offsets.values()
        for w in (strip.outer, strip.inner)
        for a in w.arcs
    }
    ribs = {f: rib for f in faces if (rib := _rib(model, f)) is not None}
    # Extend the common seed schedule only along connected cap interfaces.
    attached = {}
    for _ in range(len(ribs)):
        before = len(attached)
        for f, rib in ribs.items():
            incident = {a.tag for side in rib[0] for a in side}
            if incident & edges:
                attached[f] = rib
                edges.update(incident)
        if len(attached) == before:
            break
    # The holes in an adjacent flange share its size field with the narrow
    # strips. Retain at least one station per fifteen degrees of circular arc.
    for face in faces:
        incident = {e for _, e in model.getBoundary([(2, face)], oriented=False)}
        if not incident & edges:
            continue
        for edge in incident:
            if model.getType(1, edge) == "Circle":
                low, high = model.getParametrizationBounds(1, edge)
                seeds.add(
                    edge,
                    max(1, ceil((high[0] - low[0]) / np.deg2rad(15) - 1e-8)),
                    even=True,
                )
    virtual = -1
    for sides, _, across in attached.values():
        groups = []
        for side in sides:
            if len(side) == 1:
                groups.append(side[0].tag)
            else:
                seeds.add(virtual)
                seeds.split(virtual, *(arc.tag for arc in side))
                groups.append(virtual)
                virtual -= 1
        seeds.equal(groups[0], groups[2])
        seeds.equal(groups[1], groups[3])
        seeds.add(groups[across], 2, even=True)
    for _ in range(len(edges) + 1):
        counts = seeds.solve()
        plans = {f: strip.mesh_plan(h, counts) for f, strip in offsets.items()}
        positions = {}
        for _, _, profile in plans.values():
            for edge, pos in profile.items():
                if edge in positions:
                    prior = positions[edge][2]
                    if prior.shape != pos[2].shape or not np.allclose(
                        prior, pos[2], rtol=0.0, atol=1e-8
                    ):
                        raise PrepError(
                            "incompatible_edge_seeds",
                            "Adjacent offset charts require different rim stations.",
                        )
                positions[edge] = pos
                seeds.add(edge, len(pos[2]) + 1)
        counts = seeds.solve()
        changed = False
        for sides, _, across in attached.values():
            width = min(
                a.length / counts[a.tag] for side in sides[across::2] for a in side
            )
            for side in sides[1 - across :: 2]:
                for arc in side:
                    n = max(2, 2 * ceil(arc.length / (2 * min(h, 3.6 * width)) - 1e-8))
                    if n > counts[arc.tag]:
                        seeds.add(arc.tag, n)
                        changed = True
        if not changed and all(
            counts[e] == len(p[2]) + 1 for e, p in positions.items()
        ):
            return plans, positions, {f: r[1] for f, r in attached.items()}
    raise PrepError(
        "incompatible_edge_seeds", "Offset walls and rib seeds do not agree."
    )


def emit_offsets(model, plans, positions):
    mesh, tables = model.mesh, {}
    for edge, (lo, hi, stations) in positions.items():
        ids, _, uv = mesh.getNodes(1, edge)
        ids = ids[np.argsort(uv)]
        if len(ids) != len(stations):
            raise PrepError(
                "incompatible_edge_seeds", "The CAD rim mesh changed its shared seed."
            )
        if len(ids):
            xyz = model.getValue(1, edge, stations).reshape(-1, 3)
            for tag, u, p in zip(ids, stations, xyz, strict=True):
                mesh.setNode(int(tag), p, [u])
        a, b = map(int, model.getAdjacencies(1, edge)[1])
        ends = model.getValue(1, edge, [lo, hi]).reshape(2, 3)
        v = model.getValue(0, a, [])
        if np.linalg.norm(ends[0] - v) > np.linalg.norm(ends[1] - v):
            a, b = b, a
        tables[edge] = (
            np.r_[lo, stations, hi],
            np.r_[mesh.getNodes(0, a)[0], ids, mesh.getNodes(0, b)[0]],
        )
    for face, (rows, samples, _) in plans.items():
        rims = []
        for _, edges, uv in samples:
            tags = np.empty(len(edges), dtype=np.uint64)
            for edge in np.unique(edges):
                params, nodes = tables[edge]
                loc = edges == edge
                current = uv[loc]
                after = np.minimum(np.searchsorted(params, current), len(params) - 1)
                before = np.maximum(after - 1, 0)
                match = np.where(
                    abs(params[before] - current) < abs(params[after] - current),
                    before,
                    after,
                )
                if np.max(abs(params[match] - current)) > 2e-8 * (
                    params[-1] - params[0]
                ):
                    raise PrepError(
                        "incompatible_edge_seeds",
                        "Opposing trim stations do not correspond.",
                    )
                tags[loc] = nodes[match]
            rims.append(tags)
        outer, inner = (row[0] for row in samples)
        prev = rims[0]
        quads = []
        next_id = mesh.getMaxNodeTag() + 1
        for i in range(1, rows + 1):
            if i == rows:
                curr = rims[1]
            else:
                xyz = outer + (i / rows) * (inner - outer)
                curr = np.arange(next_id, next_id + len(xyz), dtype=np.uint64)
                next_id += len(xyz)
                mesh.addNodes(
                    2,
                    face,
                    curr,
                    xyz.ravel(),
                    model.getParametrization(2, face, xyz.ravel()),
                )
            quads.append(
                np.column_stack((prev, np.roll(prev, -1), np.roll(curr, -1), curr))
            )
            prev = curr
        quads = np.concatenate(quads)
        uv = model.getParametrization(2, face, outer.ravel()).reshape(-1, 2)
        if uv[:, 0] @ np.roll(uv[:, 1], -1) < uv[:, 1] @ np.roll(uv[:, 0], -1):
            quads = quads[:, ::-1]
        mesh.addElementsByType(face, 3, [], quads.ravel())
