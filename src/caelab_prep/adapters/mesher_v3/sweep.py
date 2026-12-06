"""Explicit tensor-product columns between verified translated CAD caps."""

from collections import defaultdict
from itertools import product

import numpy as np

from caelab_prep.cae_core.errors import PrepError

from .surface_quad import (
    _chart_stations,
    _mesh_panel,
    _ShellNodes,
    full_quad_skin,
    mesh_rectangular_panels,
    rectangular_panel,
    straight_curve,
)


class _NodeLookup:
    """Index the bounded face traces of one CAD prism in its local frame."""

    def __init__(self, mesh, ids, anchor, tolerance):
        self.mesh = mesh
        self.anchor = anchor
        self.tolerance = tolerance
        self.index = {self.key(mesh.xyz[n]): n for n in ids}

    def key(self, point):
        return tuple(np.rint((point - self.anchor) / self.tolerance).astype(np.int64))

    def find(self, point):
        key = self.key(point)
        if key in self.index:
            return self.index[key]
        for delta in product((-1, 0, 1), repeat=3):
            near = tuple(x + y for x, y in zip(key, delta))
            nid = self.index.get(near)
            if (
                nid is not None
                and np.linalg.norm(self.mesh.xyz[nid] - point) <= 2 * self.tolerance
            ):
                return nid
        return None


def _through_curves(gmsh, zone):
    curves = []
    for _, side in gmsh.model.getBoundary([(3, zone.volume)], oriented=False):
        if side in (zone.source, zone.target):
            continue
        for _, curve in gmsh.model.getBoundary([(2, side)], oriented=False):
            if not straight_curve(gmsh.model, curve):
                continue
            ends = gmsh.model.getAdjacencies(1, curve)[1]
            if len(ends) != 2:
                continue
            p, q = (gmsh.model.getValue(0, int(v), []) for v in ends)
            d = q - p
            if np.linalg.norm(np.cross(d, zone.vector)) <= 1e-8 * np.linalg.norm(
                d
            ) * np.linalg.norm(zone.vector):
                curves.append(curve)
    return sorted(set(curves))


def _zone_cells(gmsh, zone, h, mesh, division):
    volume, src, dst, vec = zone.volume, zone.source, zone.target, zone.vector
    source = np.asarray(mesh.quads[src])
    src_ids = np.unique(source)
    p0 = mesh.xyz[int(src_ids[0])]
    faces = {f for _, f in gmsh.model.getBoundary([(3, volume)], oriented=False)}
    planar = faces & mesh.quads.keys()
    trace = {n for f in planar for quad in mesh.quads[f] for n in quad}
    lookup = _NodeLookup(mesh, trace, p0, 1e-8 * h)
    line = next((c for c in _through_curves(gmsh, zone) if c in mesh.lines), None)
    if line is None:
        raise PrepError(
            "unmatched_sweep", "The two end caps have no verified connecting edge."
        )
    a, b = (
        gmsh.model.getValue(0, int(t), [])
        for t in sorted(gmsh.model.getAdjacencies(1, line)[1])
    )
    fractions = division[(line,)]
    if (b - a) @ vec < 0:
        fractions = 1 - fractions[::-1]
    lateral = {}
    seams = {}
    for s in faces - planar:
        for _, curve in gmsh.model.getBoundary(
            [(2, s)], oriented=False, combined=False
        ):
            if curve in mesh.lines:
                for pair in mesh.lines[curve]:
                    for n in pair:
                        lateral[n] = s
            elif straight_curve(gmsh.model, curve):
                ends = gmsh.model.getAdjacencies(1, curve)[1]
                for t in ends:
                    if int(t) in mesh.points:
                        seams[mesh.points[int(t)]] = curve
    # Each column is a single node per source footprint vertex and height.
    # Winding follows the signed cap extrusion.
    p, q, r = (mesh.xyz[n] for n in source[0, :3])
    if np.cross(q - p, r - p) @ vec < 0:
        source = source[:, ::-1]
    next_to_source = dict(zip(src_ids, range(len(src_ids))))
    face_local = np.vectorize(next_to_source.__getitem__, otypes=[np.intp])(source)
    boundary = boundary_nodes(mesh, src)
    mappings = [src_ids]
    for j, fraction in enumerate(fractions[1:], 1):
        mapped = []
        for n in src_ids:
            point = mesh.xyz[n] + fraction * vec
            nid = (
                lookup.find(point) if n in boundary or j == len(fractions) - 1 else None
            )
            if nid is None:
                if j == len(fractions) - 1:
                    raise PrepError("unmatched_sweep", "The opposing cap grids differ.")
                if n in seams:
                    nid = mesh.node(point, 1, seams[n])
                elif n in lateral:
                    nid = mesh.node(point, 2, lateral[n])
                else:
                    nid = mesh.node(point, 3, volume)
            mapped.append(nid)
        mappings.append(np.array(mapped))
    for n, curve in seams.items():
        k = next_to_source.get(n)
        if k is not None:
            mesh.lines[curve] = [
                (lower[k], upper[k]) for lower, upper in zip(mappings, mappings[1:])
            ]
    for _, c in gmsh.model.getBoundary([(2, src)], oriented=False):
        if gmsh.model.getType(1, c) != "Circle":
            continue
        for start, end in mesh.lines[c]:
            ia, ib = next_to_source[start], next_to_source[end]
            side = lateral[start]
            mesh.quads.setdefault(side, []).extend(
                (lo[ia], lo[ib], hi[ib], hi[ia])
                for lo, hi in zip(mappings, mappings[1:])
            )
    return np.concatenate(
        [
            np.column_stack((lo[face_local], hi[face_local]))
            for lo, hi in zip(mappings, mappings[1:])
        ]
    )


def boundary_nodes(mesh, face):
    quads = np.asarray(mesh.quads[face])
    edges = np.stack((quads, np.roll(quads, -1, axis=1)), axis=-1).reshape(-1, 2)
    unique, counts = np.unique(np.sort(edges, axis=1), axis=0, return_counts=True)
    return set(unique[counts == 1].ravel())


def _cap_spacing(zones, curves, stations):
    neighbors = defaultdict(set)
    spacing = defaultdict(float)
    for zone in zones:
        intervals = [
            np.diff(stations[(c,)]).max()
            for c in curves[zone.volume]
            if (c,) in stations
        ]
        if not intervals:
            raise PrepError(
                "unmatched_sweep", "A prismatic region has no axial station interval."
            )
        length = np.linalg.norm(zone.vector) * max(intervals)
        for start, end in ((zone.source, zone.target), (zone.target, zone.source)):
            neighbors[start].add(end)
            spacing[start] = max(spacing[start], length)
    # A shared cap cannot select a different azimuth map in its two sweeps.
    remaining = set(neighbors)
    while remaining:
        work = [min(remaining)]
        group = set()
        while work:
            node = work.pop()
            if node not in group:
                group.add(node)
                work.extend(neighbors[node] - group)
        spacing.update(dict.fromkeys(group, max(spacing[node] for node in group)))
        remaining -= group
    return spacing


def _mesh_prisms(gmsh, plan):
    panels = [
        p
        for _, s in gmsh.model.getEntities(2)
        if (p := rectangular_panel(gmsh, s, plan.h)) is not None
    ]
    curves = {zone.volume: _through_curves(gmsh, zone) for zone in plan.prisms}
    layered = {c for through in curves.values() for c in through}
    owners = (
        {
            p.face: {
                plan.owner_by_volume[int(v)]
                for v in gmsh.model.getAdjacencies(2, p.face)[0]
            }
            for p in panels
        }
        if plan.fillets
        else None
    )
    stations = _chart_stations(panels, plan.h, layered, plan.fillets, owners=owners)
    spacing = _cap_spacing(plan.prisms, curves, stations)
    mesh = _ShellNodes()
    for panel in panels:
        _mesh_panel(
            gmsh, panel, stations, mesh, plan.h, axial_spacing=spacing[panel.face]
        )
    cells = [
        (zone.volume, _zone_cells(gmsh, zone, plan.h, mesh, stations))
        for zone in plan.prisms
    ]
    if plan.fillets:
        # Restore a cylindrical fillet by joining the two tangent curves
        # with a chord. On a structured cap, the neighboring row absorbs the
        # new short edge while the other two incident patches keep their trims.
        ids = np.array(list(mesh.xyz))
        xyz = np.asarray([mesh.xyz[n] for n in ids])
        travel = plan.prisms[0].vector
        for origin, spine, height, a, b in plan.fillets:
            # Pick the grid direction in the cap, perpendicular to the sweep.
            if abs(a @ travel) > abs(b @ travel):
                a, b = b, a
            if abs(a @ b) > 1e-7 * np.linalg.norm(a) * np.linalg.norm(b):
                continue
            u, v = a / np.linalg.norm(a), b / np.linalg.norm(b)
            delta = xyz - origin
            x, y, z = delta @ u, delta @ v, delta @ spine
            tol = 1e-7 * plan.h
            active = np.abs(z) <= 0.5 * height + tol
            at_corner = active & (abs(x) <= tol) & (abs(y) <= tol)
            side = active & (x > tol) & (abs(y) <= tol)
            if not np.any(side) or not np.any(at_corner):
                continue
            width = min(x[side])
            for k in np.flatnonzero(at_corner):
                mesh.xyz[ids[k]] = xyz[k] + b
            near = active & (abs(x - width) <= tol) & (y <= tol) & (y >= -2 * plan.h)
            for k in np.flatnonzero(near):
                distance = max(0.0, -y[k])
                # A normal transition row constrains the corner angle at the
                # collapsed chord. Recover the undisturbed column farther in.
                new_x = min(
                    width,
                    np.linalg.norm(a) + 0.25 * distance + 0.12 * distance**2 / plan.h,
                )
                mesh.xyz[ids[k]] = xyz[k] + (new_x - width) * u
        from .fillet_transition import publish_fillets

        publish_fillets(gmsh, mesh, cells, plan)
        return
    mesh.publish(gmsh)
    for vol, connectivity in cells:
        gmsh.model.mesh.addElementsByType(vol, 5, [], connectivity.ravel())


def _triangulate_caps(gmsh, faces, protected):
    from .boundary_layer import triangulate_cad_caps
    from .trace_smooth import smooth_triangle_traces

    triangulate_cad_caps(gmsh, faces)
    smooth_triangle_traces(gmsh, faces, protected)


def mesh_zones(gmsh, plan):
    if plan.ported:
        from .ported_sweep import emit

        return emit(gmsh, *plan.ported, plan.h, plan.mode == "tied")
    if plan.stack is not None:
        from .section_stack import emit_stack

        emit_stack(gmsh, plan.stack, tied=plan.mode == "tied", pure_hex=plan.solver_target == "opencourant")
        return
    if plan.curved:
        from .curved_sweep import emit

        for volume, data in plan.curved:
            emit(gmsh, volume, data, plan.h)
        return
    if plan.prisms:
        _mesh_prisms(gmsh, plan)
        return
    faces = [s for _, s in gmsh.model.getEntities(2)]
    if plan.shell and mesh_rectangular_panels(gmsh, faces, plan.h):
        return
    triangular_caps = not plan.shell and plan.mode == "conformal" and plan.solver_target == "calculix"
    protected = full_quad_skin(gmsh, plan.h, triangular_caps=triangular_caps)
    if triangular_caps:
        _triangulate_caps(gmsh, faces, protected)
