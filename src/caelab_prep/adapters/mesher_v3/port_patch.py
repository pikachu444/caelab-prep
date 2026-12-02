"""All-hex patch around a circular side port, in its local (x, y, z) frame."""

import itertools
from dataclasses import dataclass
from uuid import uuid4

import numpy as np

from .quality_audit import _FACE_CYCLES, _corner_frames, _single_faces, quality_error
from .residual_surface import _mesh_trim_chart, _trim_size_profiles


def _footprint(gmsh, width, levels, bore, boss, h, tol, max_axial_step=None):
    model = gmsh.model
    occ = model.occ
    disks = [(2, occ.addDisk(0, 0, 0, r, r)) for r in (bore, boss)]
    # The diameter through the closest approach of each circular trim to
    # a shoulder makes the smallest material gap an explicit mesh edge.
    strips = [
        (2, occ.addRectangle(left, lo, 0, width, hi - lo))
        for lo, hi in itertools.pairwise(levels)
        for left in (-width, 0)
    ]
    azimuth = occ.addLine(occ.addPoint(-boss, 0, 0), occ.addPoint(boss, 0, 0))
    _, pieces = occ.fragment(strips, [*disks, (1, azimuth)])
    bore_faces, boss_faces = set(pieces[len(strips)]), set(pieces[len(strips) + 1])
    occ.remove(sorted(bore_faces), recursive=True)
    occ.synchronize()

    sides = {}
    profiles = _trim_size_profiles(model, h)
    for _, edge in model.getEntities(1):
        points = model.getBoundary([(1, edge)], oriented=False)
        length = occ.getMass(1, edge)
        target = max(length / h, profiles[edge][1][-1] if edge in profiles else 0)
        if len(points) == 2:
            a, b = (model.getValue(0, tag, []) for _, tag in points)
            if abs(abs(a[0]) - width) < tol and abs(b[0] - a[0]) < tol:
                slab = np.searchsorted(levels, (a[1] + b[1]) / 2) - 1
                sides[slab, int(np.sign(a[0]))] = edge
                axial_step = h if max_axial_step is None else min(h, max_axial_step[slab])
                target = length / axial_step
                target -= 32 * np.finfo(float).eps * max(1, target)
        count = 2 * max(1, int(np.ceil(target / 2)))
        model.mesh.setTransfiniteCurve(edge, count + 1)
    model.mesh.generate(1)
    footprints = []
    for index in range(0, len(strips), 2):
        entities = pieces[index] + pieces[index + 1]
        blocks = []
        for dim, tag in sorted(set(entities) - bore_faces):
            if dim != 2:
                continue
            _mesh_trim_chart(gmsh, tag, h)
            _, nodes = model.mesh.getElementsByType(3, tag)
            blocks.append((nodes.reshape(-1, 4), (2, tag) in boss_faces))
        footprints.append(blocks)
    nodes, xy, _ = model.mesh.getNodes(returnParametricCoord=False)
    order = np.argsort(nodes)
    nodes = nodes[order]
    xy = xy.reshape(-1, 3)[order, :2].copy()
    side_z = []
    for slab, (lo, hi) in enumerate(itertools.pairwise(levels)):
        traces = []
        for sign in (-1, 1):
            edge = sides.get((slab, sign))
            if edge is None:
                raise quality_error("Port footprint does not have two continuous axial side traces")
            ids, _, _ = model.mesh.getNodes(1, edge, includeBoundary=True, returnParametricCoord=False)
            idx = np.searchsorted(nodes, ids)
            idx = idx[np.argsort(xy[idx, 1])]
            traces.append(idx)
        left, right = traces
        if len(left) != len(right) or np.any(np.abs(xy[left, 1] - xy[right, 1]) > tol):
            raise quality_error("Port footprint changed opposing side trace subdivisions")
        z = xy[left, 1].copy()
        if abs(z[0] - lo) > tol or abs(z[-1] - hi) > tol or np.any(np.diff(z) <= 0):
            raise quality_error("Port side trace missed an axial shoulder")
        z[0], z[-1] = lo, hi
        for sign, idx in zip((-1, 1), traces):
            xy[idx, 0], xy[idx, 1] = sign * width, z
        side_z.append(z)
    return nodes, xy, footprints, side_z


def _shared_column(previous, current, tol):
    """Match every knot in the common material span of adjacent CAD slabs."""
    lo, hi = max(previous[0], current[0]), min(previous[-1], current[-1])
    if hi < lo - tol:
        return np.array([], dtype=int), np.array([], dtype=int)
    a = np.flatnonzero((previous >= lo - tol) & (previous <= hi + tol))
    b = np.flatnonzero((current >= lo - tol) & (current <= hi + tol))
    if (
        not len(a)
        or len(a) != len(b)
        or np.any(np.abs(previous[a] - current[b]) > tol)
        or abs(previous[a[0]] - lo) > tol
        or abs(previous[a[-1]] - hi) > tol
    ):
        raise quality_error("Transverse port radial schedules disagree on their common shoulder")
    return a, b


@dataclass
class _Slab:
    tags: np.ndarray
    coords: np.ndarray
    quads: np.ndarray
    base: np.ndarray
    under_boss: np.ndarray
    boss_nodes: np.ndarray


def _boss_stations(slabs, levels, tip, h, station_y, tol):
    """Continue lower carrier columns through outer shoulders inside the boss."""
    minimum = np.zeros(len(slabs), dtype=int)
    offset = np.zeros_like(minimum)
    groups = [[0]]
    for i, slab in enumerate(slabs):
        if len(slab.boss_nodes):
            span = tip - slab.base[slab.boss_nodes, -1]
            if np.any(span <= tol):
                raise quality_error("Transverse boss tip intersects the outside carrier")
            minimum[i] = max(2, int(np.ceil(span.max() / h)))
        if not i:
            continue
        last = slabs[i - 1]
        common = np.intersect1d(last.tags[last.boss_nodes], slab.tags[slab.boss_nodes])
        if not len(common):
            groups.append([i])
            continue
        # Levels between the two exterior carrier heights belong to the
        # parent wall on one side and to the projecting boss on the other.
        delta = set()
        for tag in common:
            a = last.base[np.searchsorted(last.tags, tag)]
            b = slab.base[np.searchsorted(slab.tags, tag)]
            left, right = _shared_column(a, b, tol)
            if not len(left):
                raise quality_error("A port shoulder has no shared wall stations")
            delta.add((len(a) - left[-1]) - (len(b) - right[-1]))
        if len(delta) != 1:
            raise quality_error("A transverse port shoulder changes layer ordering across its width")
        offset[i] = offset[i - 1] + delta.pop()
        groups[-1].append(i)

    counts = minimum.copy()
    for group in groups:
        counts[group] = offset[group] + np.max(minimum[group] - offset[group])
    result = []
    for group in groups:
        for i in group:
            slab, n = slabs[i], counts[i]
            nodes = slab.boss_nodes
            x, z = slab.coords[nodes].T
            linear = np.broadcast_to(np.linspace(0, 1, n + 1)[1:], (len(x), n))
            knots = [linear, linear]
            for end, other in enumerate((i - 1, i + 1)):
                if other not in group or counts[other] >= n:
                    continue
                at_shoulder = np.full_like(x, levels[i + end])
                lower = np.asarray(station_y(i, x, at_shoulder))[:, -1:]
                higher = np.asarray(station_y(other, x, at_shoulder))
                extra = n - counts[other]
                # The top `extra` rows of the higher wall must continue
                # across the cut before both sides run from its rim to the tip.
                wall = higher[:, -extra:]
                outer = wall[:, -1:]
                beyond = outer + (tip - outer) * np.linspace(0, 1, counts[other] + 1)[1:]
                knots[end] = (np.column_stack((wall, beyond)) - lower) / (tip - lower)
            t = ((z - levels[i]) / (levels[i + 1] - levels[i]))[:, None]
            fractions = (1 - t) * knots[0] + t * knots[1]
            exterior = slab.base[nodes, -1:]
            schedule = exterior + (tip - exterior) * fractions
            if not np.isfinite(schedule).all() or np.any(
                np.diff(np.column_stack((exterior, schedule)), axis=1) <= tol
            ):
                raise quality_error("Port boss layer continuation crosses an outer shoulder")
            values = np.empty((len(slab.tags), n))
            values[nodes] = schedule
            result.append(values)
    return result


def _lift(nodes, xy, footprints, levels, tip, h, station_y, tol):
    slabs = []
    for slab, blocks in enumerate(footprints):
        quads = np.concatenate([rows for rows, _ in blocks])
        under_boss = np.concatenate([np.full(len(rows), boss) for rows, boss in blocks])
        tags, local = np.unique(quads, return_inverse=True)
        quads = local.reshape(-1, 4)
        coords = xy[np.searchsorted(nodes, tags)]
        base = np.asarray(station_y(slab, coords[:, 0], coords[:, 1]), dtype=float)
        if (
            base.ndim != 2
            or base.shape[0] != len(tags)
            or base.shape[1] < 2
            or not np.isfinite(base).all()
            or np.any(np.diff(base, axis=1) <= tol)
        ):
            raise quality_error("Transverse port carrier stations are missing or unordered")
        boss_nodes = np.unique(quads[under_boss])
        slabs.append(_Slab(tags, coords, quads, base, under_boss, boss_nodes))

    xyz, volume = [], []
    previous = {}
    extensions = _boss_stations(slabs, levels, tip, h, station_y, tol)
    for slab, (footprint, extra) in enumerate(zip(slabs, extensions)):
        tags, coords, quads, base = footprint.tags, footprint.coords, footprint.quads, footprint.base
        nbase = base.shape[1]
        boss_mask = np.zeros(len(tags), dtype=bool)
        boss_mask[footprint.boss_nodes] = True
        ids = np.full((len(tags), nbase + extra.shape[1]), -1, dtype=np.intp)
        following = {}
        for row, (tag, (x, z)) in enumerate(zip(tags, coords)):
            y = base[row]
            if boss_mask[row]:
                y = np.r_[y, extra[row]]
            column = ids[row, : len(y)]
            if tag in previous:
                old_y, old_ids = previous[tag]
                a, b = _shared_column(old_y, y, tol)
                column[b] = old_ids[a]
            new = np.flatnonzero(column < 0)
            column[new] = np.arange(len(xyz), len(xyz) + len(new))
            xyz.extend((x, y[j], z) for j in new)
            if abs(z - levels[slab + 1]) <= tol:
                following[tag] = (y, column)
        previous = following
        # CCW winding in x-z has a negative physical y normal.
        p = coords[quads]
        signed = np.sum(
            p[:, :, 0] * np.roll(p[:, :, 1], -1, axis=1) - p[:, :, 1] * np.roll(p[:, :, 0], -1, axis=1),
            axis=1,
        )
        quads[signed > 0] = quads[signed > 0][:, [0, 3, 2, 1]]
        for j in range(nbase - 1 + extra.shape[1]):
            q = quads if j < nbase - 1 else quads[footprint.under_boss]
            if len(q):
                volume.append(np.column_stack((ids[q, j], ids[q, j + 1])))
    xyz, volume = np.asarray(xyz), np.concatenate(volume)
    reference = np.array(
        [
            [-1, -1, -1],
            [1, -1, -1],
            [1, 1, -1],
            [-1, 1, -1],
            [-1, -1, 1],
            [1, -1, 1],
            [1, 1, 1],
            [-1, 1, 1],
        ]
    )
    for corner, neighbors in _corner_frames(reference):
        frame = xyz[volume[:, neighbors]] - xyz[volume[:, corner], None]
        sj = np.linalg.det(frame) / np.prod(np.linalg.norm(frame, axis=2), axis=1)
        if not np.isfinite(sj).all() or sj.min() < 0.20:
            raise quality_error(
                "Transverse port hex corner scaled Jacobian is below 0.20", minimum=float(sj.min())
            )
    _single_faces(np.concatenate([volume[:, f] for f in _FACE_CYCLES[8]]))
    return xyz, volume


def port_patch(gmsh, width, levels, bore_radius, boss_radius, tip_y, h, station_y, max_axial_step=None):
    """Lift a port-normal footprint in local x-z to physical +y layers.

    The callback returns increasing inner-to-outer y knots at each x-z point.
    Knots on adjacent slabs must coincide throughout their shared material.
    Side traces return the ordered local z stations at x = ±width per slab.
    Optional positive per-slab step limits couple those traces to the adjoining tube.
    """
    levels = np.asarray(levels, dtype=float)
    if (
        levels.ndim != 1
        or len(levels) < 2
        or not np.isfinite(levels).all()
        or not np.isfinite([width, bore_radius, boss_radius, tip_y, h]).all()
        or not (width > boss_radius > bore_radius > 0 and h > 0)
        or np.any(np.diff(levels) <= 0)
        or levels[0] >= -boss_radius
        or levels[-1] <= boss_radius
    ):
        raise quality_error("Invalid transverse port footprint dimensions or levels")
    if max_axial_step is not None:
        max_axial_step = np.asarray(max_axial_step, dtype=float)
        if (
            max_axial_step.shape != (len(levels) - 1,)
            or not np.isfinite(max_axial_step).all()
            or np.any(max_axial_step <= 0)
        ):
            raise quality_error("Invalid transverse port side trace step limits")
    if gmsh.option.getNumber("Mesh.CrossFieldClosestPoint") != 1:
        raise quality_error("Port footprint requires closest-point cross-field extension")
    tol = max(1e-10 * h, 128 * np.finfo(float).eps * max(width, abs(tip_y), np.abs(levels).max(), h))
    model = gmsh.model
    original = model.getCurrent()
    options = {
        "Mesh.Algorithm": 8,
        "Mesh.AlgorithmSwitchOnFailure": 0,
        "Mesh.RecombinationAlgorithm": 3,
        "Mesh.MeshSizeMin": h,
        "Mesh.MeshSizeMax": h,
        "Mesh.MeshSizeFromPoints": 0,
        "Mesh.MeshSizeFromCurvature": 0,
        "Mesh.MeshSizeExtendFromBoundary": 0,
        "Mesh.Renumber": 0,
    }
    saved = {key: gmsh.option.getNumber(key) for key in options}
    model.add("port-" + uuid4().hex)
    try:
        for key, val in options.items():
            gmsh.option.setNumber(key, val)
        nodes, xy, footprints, side_z = _footprint(
            gmsh, width, levels, bore_radius, boss_radius, h, tol, max_axial_step
        )
    finally:
        model.remove()
        model.setCurrent(original)
        for key, val in saved.items():
            gmsh.option.setNumber(key, val)
    xyz, volume = _lift(nodes, xy, footprints, levels, tip_y, h, station_y, tol)
    return xyz, volume, side_z
