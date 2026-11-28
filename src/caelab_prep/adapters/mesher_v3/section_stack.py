"""Lift an imprinted planar arrangement through CAD-derived material intervals."""

from collections import defaultdict
from dataclasses import dataclass
from math import ceil
from uuid import uuid4

import numpy as np

from caelab_prep.cae_core.errors import PrepError

from .defeature import face_normal, face_point
from .surface_quad import straight_curve


@dataclass(frozen=True)
class Trim:
    kind: str
    points: np.ndarray


@dataclass(frozen=True)
class Cap:
    face: int
    owners: tuple[int, ...]
    loops: tuple
    height_gradient: np.ndarray
    height_origin: float


@dataclass(frozen=True)
class Stack:
    origin: np.ndarray
    basis: np.ndarray
    caps: tuple[Cap, ...]
    h: float


def classify_stack(gmsh, owners, axis, h):
    model = gmsh.model
    surfaces = sorted(
        {s for v in owners for _, s in model.getBoundary([(3, v)], oriented=False)}
    )
    origin = np.array(model.occ.getCenterOfMass(3, next(iter(owners))))
    planar = []
    for s in surfaces:
        if model.getType(2, s) == "Cylinder":
            continue
        if model.getType(2, s) != "Plane":
            return None
        p = face_point(gmsh, s)
        normal = face_normal(gmsh, s, p)
        cosine = normal @ axis
        if abs(cosine) > 1e-7:
            planar.append((s, p, normal, cosine))
    if not planar:
        return None
    first = planar[0][0]
    u = model.getDerivative(2, first, [0.0, 0.0])[:3]
    if np.linalg.norm(np.cross(u, axis)) < 1e-8 * np.linalg.norm(u):
        u = model.getDerivative(2, first, [0.0, 0.0])[3:]
    v = np.cross(axis, u)
    v /= np.linalg.norm(v)
    frame = np.vstack((np.cross(v, axis), v, axis))
    # Use the SDK's geometry precision in the section frame. Independent
    # STEP serialization of a rigid copy perturbs nominally coincident
    # pcurves by a few ulps, enough to choose other Delaunay diagonals.
    tolerance = min(gmsh.option.getNumber("Geometry.Tolerance"), 1e-8*h)
    decimals = int(-np.floor(np.log10(tolerance)))
    caps = []
    for s, p, normal, cosine in planar:
        loops = []
        for loop in model.occ.getCurveLoops(s)[1]:
            trims = []
            for raw in loop:
                edge = int(raw)
                lo, hi = model.getParametrizationBounds(1, edge)
                t = np.linspace(lo[0], hi[0], 5)
                points = (model.getValue(1, edge, t).reshape(-1, 3) - origin) @ frame[
                    :2
                ].T
                points = np.round(points, decimals)
                if straight_curve(model, edge):
                    trims.append(Trim("line", points[[0, -1]]))
                elif model.getType(1, edge) == "Circle" and abs(cosine) > 1 - 1e-8:
                    trims.append(
                        Trim(
                            "circle"
                            if len(loop) == 1
                            and np.linalg.norm(points[0] - points[-1]) < 1e-7 * h
                            else "arc",
                            points,
                        )
                    )
                else:
                    return None
            loops.append(tuple(trims))
        volumes = tuple(int(t) for t in model.getAdjacencies(2, s)[0] if t in owners)
        caps.append(
            Cap(
                s,
                volumes,
                tuple(loops),
                -(frame[:2] @ normal) / cosine,
                (p - origin) @ normal / cosine,
            )
        )
    return Stack(origin, frame, tuple(caps), h)


def _project_curve(occ, trim, edges, vertices, h):
    # Preserve source-trim endpoints exactly up to OCC's model tolerance.
    def vertex(xy):
        key = tuple(np.rint(xy / (1e-9 * h)).astype(np.int64))
        if key not in vertices:
            vertices[key] = occ.addPoint(*xy, 0.0)
        return vertices[key]

    points = trim.points
    if trim.kind == "line":
        a, b = vertex(points[0]), vertex(points[-1])
        key = ("line", min(a, b), max(a, b))
        if key not in edges:
            edges[key] = occ.addLine(a, b)
        return edges[key]
    if trim.kind == "circle":
        center = (points[0] + points[2]) * 0.5
        radius = np.linalg.norm(points[0] - center)
        key = ("circle", *np.rint(np.r_[center, radius] / (1e-9 * h)).astype(np.int64))
        if key not in edges:
            edges[key] = occ.addCircle(*center, 0.0, radius)
        return edges[key]
    a, b, m = vertex(points[0]), vertex(points[-1]), vertex(points[2])
    key = ("arc", min(a, b), max(a, b), m)
    if key not in edges:
        edges[key] = occ.addCircleArc(a, m, b, center=False)
    return edges[key]


def project_stack(gmsh, stack):
    occ = gmsh.model.occ
    roots = []
    for cap in stack.caps:
        edges, vertices, wires = {}, {}, []
        for loop in cap.loops:
            curves = [
                _project_curve(occ, trim, edges, vertices, stack.h) for trim in loop
            ]
            wires.append(occ.addWire(curves, checkClosed=True))
        patches = [(2, occ.addPlaneSurface([wire])) for wire in wires]
        patches.sort(key=lambda dt: -occ.getMass(*dt))
        if len(patches) > 1:
            result, _ = occ.cut(patches[:1], patches[1:])
            if len(result) != 1:
                raise PrepError(
                    "unmatched_stack_section",
                    "The planar projection changed its trim topology.",
                )
            roots.append(result[0])
        else:
            roots.append(patches[0])
    _, rows = occ.fragment(roots[:1], roots[1:])
    occ.synchronize()
    belongs = defaultdict(list)
    for cap, children in zip(stack.caps, rows, strict=True):
        for dim, s in children:
            if dim == 2:
                belongs[s].append(cap)
    for dim in (1, 0):
        loose = [
            (dim, t)
            for _, t in gmsh.model.getEntities(dim)
            if not len(gmsh.model.getAdjacencies(dim, t)[0])
        ]
        if loose:
            occ.remove(loose, recursive=True)
            occ.synchronize()
    return belongs


def _height(cap, xy):
    return cap.height_origin + xy @ cap.height_gradient


def _intervals(cap_list, center):
    by_volume = defaultdict(list)
    for cap in cap_list:
        for volume in cap.owners:
            by_volume[volume].append(cap)
    out = []
    for volume, bounds in by_volume.items():
        if len(bounds) % 2:
            raise PrepError(
                "unmatched_stack_section",
                "Projected CAD boundaries do not enclose a material interval.",
            )
        bounds.sort(key=lambda c: _height(c, center))
        out.extend((volume, a, b) for a, b in zip(bounds[::2], bounds[1::2]))
    return out


def _stations(stack, volume):
    # Only horizontal trimmed boundaries can change ownership across an entire
    # height station. A sloped roof terminates its own footprint locally.
    levels = []
    for cap in stack.caps:
        if volume in cap.owners:
            for loop in cap.loops:
                for trim in loop:
                    levels.extend(_height(cap, trim.points[[0, -1]]))
    values = sorted(levels)
    return np.array(
        [values[0]] + [b for a, b in zip(values, values[1:]) if b - a > 1e-7 * stack.h]
    )


def _heights(
    bottom, top, stations, h, max_height, upper_taper=False, lower_taper=False
):
    cuts = [
        bottom,
        *stations[(stations > bottom + 1e-8 * h) & (stations < top - 1e-8 * h)],
        top,
    ]
    heights = [bottom]
    for i, (a, b) in enumerate(zip(cuts, cuts[1:])):
        if b - a > 1e-8 * h:
            minimum = (
                1
                if (upper_taper and i == len(cuts) - 2) or (lower_taper and i == 0)
                else 2
            )
            # Half-integer target counts from an OCC plane can differ by a few
            # ulps across a rigidly transformed rectangular column footprint.
            # Use the same lower count throughout that tie neighborhood.
            n = max(minimum, ceil((b-a)/h-.5-1e-8), ceil((b-a)/max_height-1e-8))
            heights.extend(np.linspace(a, b, n + 1)[1:])
    return np.asarray(heights)


class _LiftedMesh:
    def __init__(self):
        self.xy_ids = []
        self.heights = []
        self.count = 0
        self.cells = defaultdict(list)

    def nodes(self, ids, heights):
        ids, heights = np.broadcast_arrays(ids, heights)
        self.xy_ids.append(ids.ravel())
        self.heights.append(heights.ravel())
        local = np.arange(self.count, self.count + ids.size, dtype=np.int64)
        self.count += ids.size
        return local.reshape(ids.shape)

    def finish(self, xy, stack):
        footprint, z = np.concatenate(self.xy_ids), np.concatenate(self.heights)
        # Adjacent lifted patches share the exact planar node. Resolve their
        # axial station within OCC's geometric precision, globally and once.
        order = np.lexsort((z,footprint))
        starts = np.r_[True, (np.diff(footprint[order])!=0) | (np.diff(z[order])>1e-9*stack.h)]
        first = order[starts]
        back = np.empty_like(order)
        back[order] = np.cumsum(starts)-1
        xyz = (
            stack.origin
            + np.column_stack((xy[footprint[first]], z[first])) @ stack.basis
        )
        return xyz, {
            k: back.ravel()[np.concatenate(rows)] + 1 for k, rows in self.cells.items()
        }


def _cells_from_columns(columns, table, volume):
    counts = np.array([len(c) for c in columns])
    if np.all(counts == counts[0]):
        for k in range(min(counts) - 1):
            table[volume, 5].append(
                [c[k] for c in columns] + [c[k + 1] for c in columns]
            )
        return
    # The sloping band must be a ruled strip, with equal station counts at
    # the two ends of each transverse edge. Single collapsed points are never
    # accepted as hexahedra or pyramids.
    for n in range(4):
        a, b, c, d = columns[n:] + columns[:n]
        if len(a) == len(d) and len(b) == len(c) and len(a) > len(b):
            for k in range(len(b) - 1):
                table[volume, 5].append(
                    [a[k], b[k], c[k], d[k], a[k + 1], b[k + 1], c[k + 1], d[k + 1]]
                )
            for k in range(len(b) - 1, len(a) - 1):
                table[volume, 6].append([a[k], a[k + 1], b[-1], d[k], d[k + 1], c[-1]])
            return
    raise PrepError(
        "unmatched_stack_section",
        "A sloped footprint has an unpaired column height transition.",
    )


def _lift(gmsh, stack, belongs, sections):
    tags, xyz, _ = gmsh.model.mesh.getNodes(returnParametricCoord=False)
    permutation = np.argsort(tags)
    tags = tags[permutation]
    xy = xyz.reshape(-1, 3)[permutation, :2]
    grid = _LiftedMesh()
    stations = {}
    axial_spacing = defaultdict(lambda: np.inf)
    patches = []
    for face, (_, quad_tags) in sections.items():
        quads = np.searchsorted(tags, quad_tags)
        corners = xy[quads]
        edges = np.roll(corners, -1, axis=1) - corners
        local_h = np.linalg.norm(edges, axis=2).min()
        signed = edges[:, 0, 0] * (-edges[:, 3, 1]) - edges[:, 0, 1] * (-edges[:, 3, 0])
        quads = np.where((signed < 0)[:, None], quads[:, ::-1], quads)
        center = np.asarray(gmsh.model.occ.getCenterOfMass(2, face)[:2])
        for volume, lower, upper in _intervals(belongs[face], center):
            patches.append((volume, lower, upper, quads))
            axial_spacing[volume] = min(axial_spacing[volume], 9.5 * local_h)
    for volume, lower, upper, quads in patches:
        if volume not in stations:
            stations[volume] = _stations(stack, volume)
        h = axial_spacing[volume]
        low_taper = np.linalg.norm(lower.height_gradient) > 1e-8
        high_taper = np.linalg.norm(upper.height_gradient) > 1e-8
        nodes, local = np.unique(quads, return_inverse=True)
        local = local.reshape(-1, 4)
        if not low_taper and not high_taper:
            levels = _heights(
                lower.height_origin, upper.height_origin, stations[volume], stack.h, h
            )
            ids = grid.nodes(nodes[None, :], levels[:, None])
            cells = np.concatenate((ids[:-1, local], ids[1:, local]), axis=-1)
            grid.cells[volume, 5].append(cells.reshape(-1, 8))
            continue
        columns = []
        for n in nodes:
            a, b = _height(lower, xy[n]), _height(upper, xy[n])
            if b - a < -1e-7 * stack.h:
                raise PrepError(
                    "unmatched_stack_section",
                    "Material intervals cross inside a footprint.",
                )
            levels = _heights(a, b, stations[volume], stack.h, h, high_taper, low_taper)
            columns.append(grid.nodes(n, levels))
        region = defaultdict(list)
        for row in local:
            _cells_from_columns([columns[i] for i in row], region, volume)
        for key, values in region.items():
            grid.cells[key].append(np.asarray(values))
    return grid.finish(xy, stack)


def emit_stack(gmsh, stack, *, tied=False):
    from .planar_sections import mesh_sections
    from .stack_skin import publish_stack

    model = gmsh.model
    source = model.getCurrent()
    model.add("section-" + uuid4().hex)
    try:
        belongs = project_stack(gmsh, stack)
        sections = mesh_sections(gmsh, belongs, stack.h)
        xyz, cell_table = _lift(gmsh, stack, belongs, sections)
    finally:
        model.remove()
        model.setCurrent(source)
    publish_stack(gmsh, xyz, cell_table, stack.h, stack.basis[2], tied=tied)
