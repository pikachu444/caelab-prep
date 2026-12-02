"""Structured quadrilateral charts on trimmed rectangular CAD sheets."""

from collections import defaultdict, deque
from dataclasses import dataclass
from math import ceil, pi

import numpy as np

from caelab_prep.cae_core.errors import PrepError


@dataclass(frozen=True)
class Hole:
    curve: int
    uv: np.ndarray
    radius: float
    half_width: float
    seam_vertex: int
    seam_square: np.ndarray


@dataclass(frozen=True)
class Panel:
    face: int
    corners: tuple
    sides: tuple
    origin: np.ndarray
    axes: np.ndarray
    length: np.ndarray
    holes: tuple[Hole, ...]


def straight_curve(model, curve):
    if model.getType(1, curve) == "Line":
        return True
    ends = model.getAdjacencies(1, curve)[1]
    if len(ends) != 2 or ends[0] == ends[1]:
        return False
    a, b = (model.getValue(0, int(v), []) for v in ends)
    length = model.occ.getMass(1, curve)
    return length > 0 and abs(np.linalg.norm(b - a) - length) <= 1e-12 * length


def rectangular_panel(gmsh, face, h):
    model = gmsh.model
    if model.getType(2, face) != "Plane":
        return None
    _, loops = model.occ.getCurveLoops(face)
    border = [
        list(map(int, loop))
        for loop in loops
        if len(loop) >= 4 and all(straight_curve(model, q) for q in loop)
    ]
    if len(border) != 1:
        return None
    edges = border[0]
    endpoints = {q: tuple(int(v) for v in model.getAdjacencies(1, q)[1]) for q in edges}
    neighbors = defaultdict(list)
    for curve, (a, b) in endpoints.items():
        neighbors[a].append((b, curve))
        neighbors[b].append((a, curve))
    if any(len(pairs) != 2 for pairs in neighbors.values()):
        return None
    turning = set()
    for key, ((a, _), (b, _)) in neighbors.items():
        point = model.getValue(0, key, [])
        u, v = (model.getValue(0, c, []) - point for c in (a, b))
        if np.linalg.norm(np.cross(u, v)) > 1e-7 * np.linalg.norm(u) * np.linalg.norm(
            v
        ):
            turning.add(key)
    if len(turning) != 4:
        return None
    start = min(turning)
    corners, sides, chain = [start], [], []
    at, last = start, None
    for _ in edges:
        nxt, curve = min((n, e) for n, e in neighbors[at] if n != last)
        last, at = at, nxt
        chain.append(curve)
        if at in turning:
            corners.append(at)
            # Tangential STEP trims sometimes split one straight geometric
            # edge. Collapse only a degree-two point with the same two faces.
            if any(
                set(model.getAdjacencies(1, c)[0])
                != set(model.getAdjacencies(1, chain[0])[0])
                for c in chain[1:]
            ):
                return None
            sides.append(max(chain, key=lambda c: model.occ.getMass(1, c)))
            chain = []
    coords = np.array([model.getValue(0, v, []) for v in corners[:4]])
    basis = coords[[1, 3]] - coords[0]
    lengths = np.linalg.norm(basis, axis=1)
    axes = basis / lengths[:, None]
    if abs(axes[0] @ axes[1]) > 1e-9 or np.linalg.norm(
        coords[2] - coords[0] - basis.sum(axis=0)
    ) > 1e-8 * max(lengths):
        return None
    circles = []
    for ring in loops:
        if set(ring) == set(edges):
            continue
        if len(ring) != 1 or model.getType(1, ring[0]) != "Circle":
            return None
        curve = int(ring[0])
        lo, hi = model.getParametrizationBounds(1, curve)
        if abs(float(hi[0] - lo[0]) - 2 * pi) > 1e-8:
            return None
        center = np.asarray(model.occ.getCenterOfMass(1, curve))
        uv = axes @ (center - coords[0])
        r = model.occ.getMass(1, curve) / (2 * pi)
        circles.append((curve, uv, r))
    holes = []
    for curve, uv, r in circles:
        room = min(*uv, *(lengths - uv))
        for other, center, radius in circles:
            if curve != other:
                distance = max(abs(center - uv))
                room = min(room, (distance + r - radius) * 0.5)
        if room <= r * (1 + 1e-8):
            return None
        half = r + min(0.65 * r, 1.25 * h, 0.65 * (room - r))
        ends = model.getAdjacencies(1, curve)[1]
        if not len(ends):
            return None
        vertex = int(ends[0])
        radial = axes @ (model.getValue(0, vertex, []) - coords[0]) - uv
        seam_square = uv + radial * (half / max(abs(radial)))
        holes.append(Hole(curve, uv, r, half, vertex, seam_square))
    return Panel(
        face, tuple(corners[:4]), tuple(sides), coords[0], axes, lengths, tuple(holes)
    )


def _side_nodes(panel):
    a, b, c, d = panel.corners
    return ((a, b), (b, c), (d, c), (a, d))


def _near_spine(panel, fillet, padding):
    origin, direction, height, _, _ = fillet
    normal = np.cross(*panel.axes)
    frame = np.vstack((panel.axes, normal))
    midpoint = frame @ (origin - panel.origin)
    tangent = frame @ direction
    low, high = -height / 2, height / 2
    for x, dx, end in zip(midpoint, tangent, (*panel.length, 0.0), strict=True):
        if abs(dx) < 1e-10:
            if x < -padding or x > end + padding:
                return False
        else:
            a, b = (-padding - x) / dx, (end + padding - x) / dx
            low = max(low, min(a, b))
            high = min(high, max(a, b))
    return low <= high


def _chart_stations(panels, h, layered_curves=(), fillets=(), *, owners=None):
    # (panel,axis) and (curve,) each have a local increasing parameter. Track
    # the sign of each correspondence when transmitting cuts to adjacent faces.
    local_blends = defaultdict(list)
    for fillet in fillets:
        near = [panel for panel in panels if _near_spine(panel, fillet, h)]
        if owners is not None:
            # Locate the owning solid on the actual chord supports. Adjacency
            # propagation below may still transmit compulsory interface seeds.
            origin, _, _, a, b = fillet
            touching = {
                owner
                for panel in near
                if _near_spine(
                    panel, fillet, max(np.linalg.norm(a), np.linalg.norm(b)) + 1e-7 * h
                )
                for owner in owners[panel.face]
            }
            if len(touching) != 1:
                raise PrepError(
                    "unsupported_fillet_transition",
                    "Could not isolate the fillet's source part.",
                )
            near = [
                panel for panel in near if touching.intersection(owners[panel.face])
            ]
        for panel in near:
            local_blends[panel.face].append(fillet)
    graph = defaultdict(list)
    knots = {}
    lengths = {}
    for panel in panels:
        for side, (edge, (a, b)) in enumerate(zip(panel.sides, _side_nodes(panel))):
            axis = side % 2
            key, boundary = (panel.face, axis), (edge,)
            reverse = a > b
            graph[key].append((boundary, reverse))
            graph[boundary].append((key, reverse))
            lengths[key] = panel.length[axis]
        for axis in range(2):
            knots[panel.face, axis] = [
                fraction / panel.length[axis]
                for hole in panel.holes
                for fraction in (
                    hole.uv[axis] - hole.half_width,
                    hole.uv[axis] + hole.half_width,
                    hole.seam_square[axis],
                )
            ]
    stations = {}
    for root in graph:
        if root in stations:
            continue
        flips = {root: False}
        work = deque([root])
        symmetric = False
        while work:
            key = work.popleft()
            for peer, reverse in graph[key]:
                expected = flips[key] ^ reverse
                if peer not in flips:
                    flips[peer] = expected
                    work.append(peer)
                else:
                    symmetric |= flips[peer] != expected
        cuts = [0.0, 1.0]
        if any((c,) in flips for c in layered_curves):
            cuts.append(0.5)
        for key, reverse in flips.items():
            cuts.extend((1 - v if reverse else v) for v in knots.get(key, ()))
        if symmetric:
            cuts += [1 - v for v in cuts]
        cuts.sort()
        unique = [cuts[0]] + [b for a, b in zip(cuts, cuts[1:]) if b - a > 1e-9]
        span = max(lengths.get(key, 0) for key in flips)
        spacing = h
        for panel in panels:
            for axis in range(2):
                key = (panel.face, axis)
                if key not in flips:
                    continue
                for origin, spine, height, a, b in local_blends[panel.face]:
                    if abs(panel.axes[axis] @ spine) > 1 - 1e-8:
                        # A 3:1 axial strip permits twelve chord lengths.
                        # Keep two in reserve for the nonuniform end intervals.
                        spacing = min(spacing, 10 * np.linalg.norm(a - b))
                    # Place a conformal transition row just inside either
                    # tangent plane when its normal follows a chart direction.
                    for ray in (a, b):
                        normal = ray / np.linalg.norm(ray)
                        if abs(normal @ panel.axes[axis]) < 1 - 1e-8:
                            continue
                        foot = origin - 7 * np.linalg.norm(a - b) * normal
                        fraction = (
                            (foot - panel.origin) @ panel.axes[axis]
                        ) / panel.length[axis]
                        if 1e-8 < fraction < 1 - 1e-8:
                            unique.append(1 - fraction if flips[key] else fraction)
        unique.sort()
        unique = [unique[0]] + [b for a, b in zip(unique, unique[1:]) if b - a > 1e-9]
        points = [0.0]
        for a, b in zip(unique, unique[1:]):
            n = max(1, ceil(span * (b - a) / spacing - 1e-9))
            points.extend(np.linspace(a, b, n + 1)[1:])
        for key, reverse in flips.items():
            stations[key] = (
                1 - np.asarray(points[::-1]) if reverse else np.asarray(points)
            )
    return stations


class _ShellNodes:
    def __init__(self):
        self.xyz = {}
        self.lines = {}
        self.quads = {}
        self.triangles = {}
        self.points = {}
        self.classified = defaultdict(list)
        self.shared = {}

    def node(self, xyz, dim, tag, key=None):
        if key is not None and key in self.shared:
            return self.shared[key]
        index = len(self.xyz) + 1
        self.xyz[index] = xyz
        self.classified[dim, tag].append(index)
        if key is not None:
            self.shared[key] = index
        return index

    def publish(self, gmsh):
        sdk = gmsh.model.mesh
        if gmsh.model.getDimension() == 3:
            from .quality_audit import check_surface

            # Grade the final physical traces after the virtual fillet has
            # been restored and before entering any cells in the SDK model.
            xyz = np.asarray([self.xyz[tag] for tag in range(1, len(self.xyz) + 1)])
            for faces in (*self.quads.values(), *self.triangles.values()):
                check_surface(xyz, np.asarray(faces, dtype=np.intp) - 1)
        # Preserve CAD point carriers, including the trim vertices omitted
        # from a virtual straight edge's seed chain. Gmsh uses these model
        # vertices when it parameterizes quadratic curve interpolation.
        for _, vertex in gmsh.model.getEntities(0):
            if vertex not in self.points:
                self.points[vertex] = self.node(
                    gmsh.model.getValue(0, vertex, []), 0, vertex, (0, vertex)
                )
        for (dim, tag), ids in sorted(self.classified.items()):
            xyz = np.asarray([self.xyz[i] for i in ids]).ravel()
            params = (
                gmsh.model.getParametrization(dim, tag, xyz) if dim in (1, 2) else []
            )
            sdk.addNodes(dim, tag, ids, xyz, params)
        for tag, id_ in self.points.items():
            sdk.addElementsByType(tag, 15, [], [id_])
        for tag, cells in self.lines.items():
            vertices = sorted({int(v) for pair in cells for v in pair})
            params = gmsh.model.getParametrization(
                1, tag, np.asarray([self.xyz[v] for v in vertices]).ravel()
            )
            ordered = [vertices[k] for k in np.argsort(params)]
            if len(vertices) == len(cells):
                ordered.append(ordered[0])
            sdk.addElementsByType(
                tag, 1, [], np.asarray(list(zip(ordered, ordered[1:]))).ravel()
            )
        for tag, cells in self.triangles.items():
            sdk.addElementsByType(tag, 2, [], np.asarray(cells).ravel())
        for tag, cells in self.quads.items():
            sdk.addElementsByType(tag, 3, [], np.asarray(cells).ravel())


def _mesh_panel(gmsh, panel, stations, mesh, h, *, axial_spacing=0.):
    x, y = (stations[panel.face, d] * panel.length[d] for d in range(2))
    nx, ny = len(x) - 1, len(y) - 1
    xyz = lambda uv: panel.origin + np.asarray(uv) @ panel.axes
    grid = {}
    extents = []
    for hole in panel.holes:
        x0, x1 = (
            int(abs(x - value).argmin())
            for value in (hole.uv[0] - hole.half_width, hole.uv[0] + hole.half_width)
        )
        y0, y1 = (
            int(abs(y - value).argmin())
            for value in (hole.uv[1] - hole.half_width, hole.uv[1] + hole.half_width)
        )
        extents.append((x0, x1, y0, y1))
    for i, u in enumerate(x):
        for j, v in enumerate(y):
            if any(x0 < i < x1 and y0 < j < y1 for x0, x1, y0, y1 in extents):
                continue
            coord = xyz((u, v))
            if i in (0, nx) and j in (0, ny):
                corner = {(0, 0): 0, (nx, 0): 1, (nx, ny): 2, (0, ny): 3}[i, j]
                tag = panel.corners[corner]
                nid = mesh.node(coord, 0, tag, (0, tag))
                mesh.points[tag] = nid
            elif i in (0, nx) or j in (0, ny):
                side = (0 if j == 0 else 2) if j in (0, ny) else (1 if i == nx else 3)
                k, count = (i, nx) if side % 2 == 0 else (j, ny)
                tag = panel.sides[side]
                a, b = _side_nodes(panel)[side]
                nid = mesh.node(coord, 1, tag, (1, tag, k if a < b else count - k))
            else:
                nid = mesh.node(coord, 2, panel.face)
            grid[i, j] = nid
    boundary = (
        [grid[i, 0] for i in range(nx + 1)],
        [grid[nx, j] for j in range(ny + 1)],
        [grid[i, ny] for i in range(nx + 1)],
        [grid[0, j] for j in range(ny + 1)],
    )
    for edge, nodes in zip(panel.sides, boundary):
        if edge not in mesh.lines:
            mesh.lines[edge] = list(zip(nodes, nodes[1:]))
    quads = [
        (grid[i, j], grid[i + 1, j], grid[i + 1, j + 1], grid[i, j + 1])
        for i in range(nx)
        for j in range(ny)
        if not any(x0 <= i < x1 and y0 <= j < y1 for x0, x1, y0, y1 in extents)
    ]
    for hole, (x0, x1, y0, y1) in zip(panel.holes, extents):
        trace = (
            [(i, y0) for i in range(x0, x1)]
            + [(x1, j) for j in range(y0, y1)]
            + [(i, y1) for i in range(x1, x0, -1)]
            + [(x0, j) for j in range(y1, y0, -1)]
        )
        outer = np.array([(x[i], y[j]) for i, j in trace])
        radial = outer - hole.uv
        inner = (
            hole.uv + radial * (hole.radius / np.linalg.norm(radial, axis=1))[:, None]
        )
        if (
            axial_spacing
            > 4 * np.linalg.norm(inner - np.roll(inner, 1, axis=0), axis=1).min()
        ):
            # A projection of a rectangular trace clusters angles by slope.
            # Keep the CAD seam while equalizing circumferential chord lengths
            # on both ends of the same cylindrical wall.
            seam = int(np.linalg.norm(outer - hole.seam_square, axis=1).argmin())
            ray = outer[seam] - hole.uv
            angle = np.arctan2(ray[1], ray[0]) + 2 * np.pi * (
                np.arange(len(outer)) - seam
            ) / len(outer)
            inner = hole.uv + hole.radius * np.column_stack(
                (np.cos(angle), np.sin(angle))
            )
        previous = [grid[ij] for ij in trace]
        layers = max(1, ceil((np.sqrt(2) * hole.half_width - hole.radius) / h))
        for level in range(1, layers + 1):
            coords = outer + (inner - outer) * (level / layers)
            dim, tag = (1, hole.curve) if level == layers else (2, panel.face)
            ring = []
            for k, p in enumerate(coords):
                if (
                    level == layers
                    and np.linalg.norm(outer[k] - hole.seam_square) < 1e-8 * hole.radius
                ):
                    vertex = hole.seam_vertex
                    vid = mesh.node(
                        gmsh.model.getValue(0, vertex, []), 0, vertex, (0, vertex)
                    )
                    mesh.points[vertex] = vid
                    ring.append(vid)
                else:
                    ring.append(mesh.node(xyz(p), dim, tag))
            quads.extend(zip(previous, np.roll(previous, -1), np.roll(ring, -1), ring))
            previous = ring
        mesh.lines[hole.curve] = list(zip(previous, np.roll(previous, -1)))
    normal = gmsh.model.getNormal(panel.face, [0.0, 0.0])
    if np.cross(*panel.axes) @ normal < 0:
        quads = [q[::-1] for q in quads]
    mesh.quads[panel.face] = quads


def mesh_rectangular_panels(gmsh, faces, h):
    panels = [rectangular_panel(gmsh, face, h) for face in faces]
    if not panels or any(p is None for p in panels):
        return False
    stations = _chart_stations(panels, h)
    mesh = _ShellNodes()
    for panel in panels:
        _mesh_panel(gmsh, panel, stations, mesh, h)
    mesh.publish(gmsh)
    return True


def full_quad_skin(gmsh, h, *, triangular_caps=False):
    from .residual_surface import seed_charts

    protected = seed_charts(gmsh, h, triangular_caps=triangular_caps)
    gmsh.option.setNumber("Mesh.CrossFieldClosestPoint", 1)
    gmsh.option.setNumber("Mesh.Algorithm", 8)
    gmsh.option.setNumber("Mesh.RecombinationAlgorithm", 3)
    gmsh.option.setNumber("Mesh.RecombineAll", 1)
    gmsh.option.setNumber("Mesh.MeshSizeMin", h)
    gmsh.option.setNumber("Mesh.MeshSizeMax", h)
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
    gmsh.model.mesh.generate(2)
    for _, surface in gmsh.model.getEntities(2):
        kinds = set(map(int, gmsh.model.mesh.getElementTypes(2, surface)))
        allowed = {2, 3} if triangular_caps else {3}
        if not kinds or not kinds <= allowed:
            raise PrepError(
                "incomplete_quad_surface", "The CAD patch has an incomplete sweep footprint.",
                {"surface": surface, "element_types": sorted(kinds)},
            )
    return protected
