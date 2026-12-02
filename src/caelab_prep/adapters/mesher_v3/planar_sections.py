"""Mesh an imprinted planar section in an isolated Gmsh model."""

from math import ceil, lcm
from numbers import Integral

import numpy as np

from ...cae_core.errors import PrepError
from .interfaces import SeedConstraints
from .kernel_bridge import quad_smooth
from .offset_sections import emit_offsets, plan_offsets
from .quality_audit import check_surface, point_indices, point_table


class MeshedSections(dict):
    """Per-face Quad4 connectivity and section faces incident to paired walls."""

    def __init__(self, wall_faces):
        super().__init__()
        self.wall_faces = frozenset(wall_faces)


def _round_loop(model, loop):
    if len(loop) != 1:
        curves = tuple(sorted(abs(int(i)) for i in loop))
        if len(curves) < 3 or any(model.getType(1, c) != "Line" for c in curves):
            return None
        vertices = sorted({v for c in curves for _, v in model.getBoundary([(1, c)], oriented=False)})
        if len(vertices) != len(curves):
            return None
        xyz = np.array([model.getValue(0, v, []) for v in vertices])
        center = xyz.mean(axis=0)
        radii = np.linalg.norm(xyz - center, axis=1)
        lengths = np.array([model.occ.getMass(1, c) for c in curves])
        if np.ptp(radii) > 1e-7 * radii[0] or np.ptp(lengths) > 1e-7 * lengths[0]:
            return None
        return curves, center, float(radii.mean())
    curve = abs(int(loop[0]))
    if model.getType(1, curve) not in ("Circle", "Ellipse"):
        return None
    start, end = model.getParametrizationBounds(1, curve)
    params = np.linspace(start[0], end[0], 9)
    coords = model.getValue(1, curve, params).reshape(-1, 3)
    center = (coords[0] + coords[4]) / 2
    r = np.linalg.norm(coords - center, axis=1)
    if np.linalg.norm(coords[0] - coords[-1]) > r[0] * 1e-8 or np.ptp(r) > r[0] * 1e-8:
        return None
    return (curve,), center, r[0]


def _ring_nodes(mesh, curves):
    tags, points = [], []
    for c in curves:
        ids, xyz, _ = mesh.getNodes(1, c, includeBoundary=True, returnParametricCoord=False)
        tags.append(ids)
        points.append(xyz.reshape(-1, 3))
    ids, keep = np.unique(np.concatenate(tags), return_index=True)
    return ids, np.concatenate(points)[keep]


def _coarsen_disk_ring(center, radius, outside, outer_ids, h, allocate, quads):
    """Absorb dense rim seeds in conformal four-quad transition sectors."""
    count = len(outer_ids)
    edge = float(np.linalg.norm(np.roll(outside,-1,axis=0)-outside,axis=1).mean())
    if count < 24 or count % 12 or edge >= .72*h:
        return radius, outside, outer_ids
    depth = min(1.9*edge,.32*radius)
    radial = (outside-center)/radius
    inner = center+(radius-depth)*radial[::3]
    coarse = allocate(inner)
    mids = center+(radius-.46*depth)*radial
    left,right = allocate(mids[1::3]),allocate(mids[2::3])
    o0,o1,o2 = outer_ids[::3],outer_ids[1::3],outer_ids[2::3]
    o3 = np.roll(o0,-1)
    i0,i1 = coarse,np.roll(coarse,-1)
    quads.extend((
        np.column_stack((o0,o1,left,i0)),
        np.column_stack((o1,o2,right,left)),
        np.column_stack((o2,o3,i1,right)),
        np.column_stack((i0,left,right,i1)),
    ))
    return radius-depth,inner,coarse


def _radial_chart(gmsh, face, circles, h):
    model = gmsh.model
    mesh = model.mesh
    outer, center, radius = circles[-1]
    ids, coords = _ring_nodes(mesh, outer)
    n = len(ids)
    if n < 4 or n % 4:
        raise PrepError("incompatible_edge_seeds", "Circular chart seed must be divisible by four.")
    x = coords[0] - center
    x /= np.linalg.norm(x)
    normal = model.getNormal(face, model.getParametrization(2, face, center))
    y = np.cross(normal, x)
    y /= np.linalg.norm(y)

    def ordered(tags, xyz):
        offsets = xyz - center
        angles = np.arctan2(offsets @ y, offsets @ x)
        # Sort starting half a sector before the seam.
        perm = np.argsort((angles + np.pi / n) % (2 * np.pi))
        return tags[perm], xyz[perm]

    outer_ids, outside = ordered(ids, coords)
    next_id = int(mesh.getMaxNodeTag()) + 1
    new_xyz, quads = [], []

    def allocate(xyz):
        indices = np.arange(len(xyz), dtype=np.uint64) + (next_id + len(new_xyz))
        new_xyz.extend(xyz)
        return indices

    if len(circles) == 1:
        radius, outside, outer_ids = _coarsen_disk_ring(
            center,radius,outside,outer_ids,h,allocate,quads)
        side = len(outer_ids) // 4
        corners = center + 0.65 * radius * np.stack((x, y, -x, -y))
        u, v = np.meshgrid(np.linspace(0.0, 1.0, side + 1), np.linspace(0.0, 1.0, side + 1), indexing="ij")
        square = (
            corners[0] + u[..., None] * (corners[1] - corners[0]) + v[..., None] * (corners[3] - corners[0])
        )
        grid = allocate(square.reshape(-1, 3)).reshape(square.shape[:2])
        quads.append(
            np.stack((grid[:-1, :-1], grid[1:, :-1], grid[1:, 1:], grid[:-1, 1:]), axis=2).reshape(-1, 4)
        )
        rim = np.r_[grid[:-1, 0], grid[-1, :-1], grid[:0:-1, -1], grid[0, :0:-1]]
        inside = np.asarray(new_xyz)[(rim - next_id).astype(np.intp)]
    else:
        curve = circles[0][0]
        inner_ids, xyz = _ring_nodes(mesh, curve)
        if len(inner_ids) != n:
            raise PrepError("incompatible_edge_seeds", "Concentric loops have different subdivisions.")
        rim, inside = ordered(inner_ids, xyz)
    chord = np.linalg.norm(inside - np.roll(inside, 1, axis=0), axis=1).mean()
    layers = max(1, ceil(np.linalg.norm(inside - outside, axis=1).mean() / min(h, 1.8 * chord) - 1e-9))
    for k in range(1, layers + 1):
        frac = k / layers
        layer = outer_ids if k == layers else allocate((1 - frac) * inside + frac * outside)
        quads.append(np.column_stack((rim, layer, np.roll(layer, -1), np.roll(rim, -1))))
        rim = layer
    if new_xyz:
        flat = np.asarray(new_xyz).ravel()
        mesh.addNodes(
            2, face, np.arange(next_id, next_id + len(new_xyz)), flat, model.getParametrization(2, face, flat)
        )
    mesh.addElementsByType(face, 3, [], np.concatenate(quads).ravel())


def _smooth(gmsh, face, nodes):
    model = gmsh.model
    mesh = model.mesh
    ids, index = np.unique(nodes, return_inverse=True)
    quads = index.reshape(-1, 4)
    interior = mesh.getNodes(2, face, returnParametricCoord=False)[0]
    surface_ids, xyz, _ = mesh.getNodes(2, face, includeBoundary=True, returnParametricCoord=False)
    order = np.argsort(surface_ids)
    xyz = xyz.reshape(-1, 3)[order[np.searchsorted(surface_ids[order], ids)]]
    uv = model.getParametrization(2, face, xyz.ravel()).reshape(-1, 2)
    a, b, c = uv[quads[0, :3]]
    ab, ac = b - a, c - a
    if ab[0] * ac[1] < ab[1] * ac[0]:
        quads = quads[:, ::-1]
    fixed = ~np.isin(ids, interior)
    if (~fixed).any():
        relaxed = quad_smooth(uv, quads, fixed, iterations=8)
        coord = model.getValue(2, face, relaxed[~fixed].ravel()).reshape(-1, 3)
        xyz[~fixed] = coord
        for tag, p, param in zip(ids[~fixed], coord, relaxed[~fixed], strict=True):
            mesh.setNode(tag, p, param)
    check_surface(xyz, quads)


def mesh_sections(gmsh, faces, h, *, edge_intervals=None):
    """Return Quad4 tags and node connectivity for each conformal planar face."""
    model, mesh = gmsh.model, gmsh.model.mesh
    faces = tuple(sorted(map(int, faces)))
    if (
        not faces
        or set(faces) != {int(f) for _, f in model.getEntities(2)}
        or any(model.getType(2, f) != "Plane" for f in faces)
    ):
        raise PrepError("invalid_section_model", "Expected an isolated planar section model.")
    if not np.isfinite(h) or h <= 0:
        raise PrepError("invalid_value", "Section spacing must be finite and positive.")
    explicit = {} if edge_intervals is None else edge_intervals
    seeds = SeedConstraints()
    edges = {abs(int(e)) for f in faces for _, e in model.getBoundary([(2, f)], oriented=False)}
    if set(explicit) - edges:
        raise PrepError("invalid_edge_seed", "A requested curve is outside the section.")
    charts = []
    for e in sorted(edges):
        count = explicit.get(e, max(1, ceil(model.occ.getMass(1, e) / h - 1e-9)))
        if not isinstance(count, Integral) or count < 1:
            raise PrepError("invalid_edge_seed", "A curve requires a positive integer division count.")
        seeds.add(e, int(count), even=e not in explicit)
    circular = {}
    for f in faces:
        _, loops = model.occ.getCurveLoops(f)
        rings = [_round_loop(model, row) for row in loops]
        if 1 <= len(rings) <= 2 and all(r is not None for r in rings) and any(len(r[0]) == 1 for r in rings):
            rings.sort(key=lambda row: row[2])
            _curve, center, radius = rings[-1]
            if np.linalg.norm(rings[0][1] - center) <= 1e-8 * radius:
                circular[f] = rings
        if len(loops) == 1 and len(loops[0]) == 4:
            a, b, c, d = (abs(int(e)) for e in loops[0])
            vertices = set().union(
                *({t for _, t in model.getBoundary([(1, edge)], oriented=False)} for edge in (a, b, c, d))
            )
            if len(vertices) == 4:
                seeds.equal(a, c)
                seeds.equal(b, d)
                charts.append(f)
    # Rings sharing a polygon or circle must agree on both the total count and
    # equal subdivisions per polygon side. A disk chart also needs four sectors.
    families = []
    for rings in circular.values():
        curves = {c for ids, _, _ in rings for c in ids}
        overlapping = [group for group in families if not curves.isdisjoint(group)]
        for group in overlapping:
            curves.update(group)
            families.remove(group)
        families.append(curves)
    for group in families:
        counts_needed = []
        loops = set()
        for rings in circular.values():
            outer, _, radius = rings[-1]
            if outer[0] not in group:
                continue
            loops.update(curves for curves, _, _ in rings)
            spacing = h
            if len(rings) == 2:
                inscribed = radius * (np.cos(np.pi / len(outer)) if len(outer) > 1 else 1.0)
                # Select the coarsest common seed that leaves five percent
                # clearance to the 4:1 adjacent-edge limit in a thin bearing.
                spacing = min(h, 0.95 * 4.0 * (inscribed - rings[0][2]))
            if spacing <= 0:
                raise PrepError("invalid_section_model", "Intersecting section loops.")
            counts_needed.append(2 * np.pi * radius / spacing)
        multiple = lcm(4, *(2 * len(loop) for loop in loops))
        n = multiple * max(1, ceil(max(counts_needed) / multiple - 1e-9))
        for ids in loops:
            for edge in ids:
                seeds.add(edge, n // len(ids))
    offsets, positions, ribs = plan_offsets(gmsh, faces, circular, h, seeds)
    counts = seeds.solve()
    if any(counts[e] != count for e, count in explicit.items()):
        raise PrepError("incompatible_edge_seeds", "Section constraints conflict with an explicit seed.")
    for f in faces:
        loops = model.occ.getCurveLoops(f)[1]
        if sum(counts[abs(int(e))] for ring in loops for e in ring) % 2:
            raise PrepError("incomplete_quad_surface", "A section has an odd total boundary seed count.",
                            {"surface": f})
    for e, count in counts.items():
        if e in edges:
            mesh.setTransfiniteCurve(e, count + 1)
    for f in charts:
        mesh.setTransfiniteSurface(f)
    for f, corners in ribs.items():
        mesh.setTransfiniteSurface(f, cornerTags=corners)
    for name, value in (
        ("Mesh.CrossFieldClosestPoint", 1),
        ("Mesh.Algorithm", 8),
        ("Mesh.RecombinationAlgorithm", 3),
        ("Mesh.RecombineAll", 1),
        ("Mesh.MeshSizeMin", h),
        ("Mesh.MeshSizeMax", h),
    ):
        gmsh.option.setNumber(name, value)
    previous = gmsh.option.getNumber("Mesh.MeshOnlyEmpty")
    extend = gmsh.option.getNumber("Mesh.MeshSizeExtendFromBoundary")
    try:
        # Carry small, shared hole/edge seeds into the adjacent planar patch.
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 1)
        trimmed = set()
        if circular or offsets:
            mesh.generate(1)
            emit_offsets(model, offsets, positions)
            for f, rings in circular.items():
                _radial_chart(gmsh, f, rings, h)
            if offsets:
                from .residual_surface import _mesh_trim_chart

                shared = set(positions) | {e for f in ribs for _, e in model.getBoundary([(2, f)], oriented=False)}
                for f in set(faces) - set(circular) - set(offsets) - set(ribs) - set(charts):
                    if any(e in shared for _, e in model.getBoundary([(2, f)], oriented=False)):
                        _mesh_trim_chart(gmsh, f, h)
                        trimmed.add(f)
            gmsh.option.setNumber("Mesh.MeshOnlyEmpty", 1)
        mesh.generate(2)
    finally:
        gmsh.option.setNumber("Mesh.MeshOnlyEmpty", previous)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", extend)
    for e, count in explicit.items():
        if len(mesh.getElementsByType(1, e)[0]) != count:
            raise PrepError("incompatible_edge_seeds", f"The SDK changed the seed of curve {e}.")
    result = MeshedSections(set(offsets) | set(ribs) | trimmed)
    if trimmed:
        ids, xyz = point_table(gmsh)
    for f in faces:
        if list(mesh.getElementTypes(2, f)) != [3]:
            # Remesh only the face interior. The adjacent sections keep their
            # shared rim and any prescribed seeds.
            curves = model.getBoundary([(2, f)], oriented=False)
            if all(counts[e] % 2 == 0 for _, e in curves):
                from .residual_surface import _mesh_trim_chart

                mesh.clear([(2, f)])
                _mesh_trim_chart(gmsh, f, h)
            if list(mesh.getElementTypes(2, f)) != [3]:
                raise PrepError("incomplete_quad_surface", "The planar section still contains triangles.",
                                {"surface": f})
        tags, nodes = mesh.getElementsByType(3, f)
        quads = nodes.reshape(-1, 4)
        if f in trimmed:
            check_surface(xyz, point_indices(ids, quads))
        else:
            _smooth(gmsh, f, quads)
        result[f] = tags, quads
    return result
