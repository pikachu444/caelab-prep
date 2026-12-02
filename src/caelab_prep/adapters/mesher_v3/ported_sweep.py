"""Join the circumferential sweep to the port-normal sweep on their planar cuts."""

from dataclasses import dataclass, replace

import numpy as np

from .annular_slabs import AnnularSlabs
from .pipe_skin import publish
from .port_patch import port_patch
from .ported_sections import read_sections
from .quality_audit import _FACE_CYCLES, quality_error


def _join(slabs, north, port_cells, side_z, ledge_chart):
    nodes, cells = slabs.background(side_z)
    body = slabs.body
    start = np.r_[0, np.cumsum([len(p) for p in nodes])]
    xyz = np.vstack((*nodes, north))
    ids = np.arange(len(xyz))
    tol = 1e-8 * body.span
    grids = [
        np.arange(start[i], start[i + 1]).reshape(len(z), slabs.counts[i] + 1, -1)
        for i, z in enumerate(side_z)
    ]

    def pair(a, b):
        if a.shape != b.shape or np.any(np.linalg.norm(xyz[a] - xyz[b], axis=-1) > tol):
            raise quality_error("The two cut traces of the ported solid disagree")
        ids[b] = ids[a]

    for i in range(len(grids) - 1):
        a, b = grids[i][-1], grids[i + 1][0]
        n = min(len(a), len(b))
        if len(a) != len(b):
            wider = i if len(a) > len(b) else i + 1
            _, same_inner = slabs._neighbor(wider, int(wider == i))
            a, b = (a[:n], b[:n]) if same_inner else (a[-n:], b[-n:])
        pair(a, b)
    for end, sign in ((0, 1), (-1, -1)):
        trace = np.unique(np.concatenate([ids[grid[:, :, end]].ravel() for grid in grids]))
        target = start[-1] + np.flatnonzero(abs(north[:, 0] - sign * body.width) < tol)
        for z in np.unique(np.concatenate(side_z)):
            a = trace[abs(xyz[trace, 2] - z) < tol]
            b = target[abs(xyz[target, 2] - z) < tol]
            pair(a[np.argsort(xyz[a, 1])], b[np.argsort(xyz[b, 1])])
    for c in cells:
        p = xyz[c[0]]
        if np.cross(p[1] - p[0], p[3] - p[0]) @ (p[4] - p[0]) < 0:
            c[:] = c[:, [0, 3, 2, 1, 4, 7, 6, 5]]
    from .ledge_sweep import relax_sections, replace_column_cells

    protected = []
    replaced = set()
    for i in range(len(grids)):
        for end in (0, 1):
            neighbor = slabs._neighbor(i, end)
            if neighbor is None or neighbor[1]:
                continue
            j, _ = neighbor
            layers = slabs.counts[i] - slabs.counts[j]
            grid = grids[i][-1 if end else 0, : layers + 1]
            chart = ledge_chart(body.levels[i + end], xyz[grid, :2])
            if chart is not None:
                xy, quads, _ = chart
                path = set(range(i, -1, -1) if end else range(i, len(grids)))
                if path & replaced:
                    raise quality_error("Overlapping swept ledges need a shared transition chart")
                xyz, ids = replace_column_cells(
                    xyz, cells, ids, slabs, grids, i, layers, xy, quads, direction=1 - 2 * end
                )
                replaced.update(path)
                protected.append(body.levels[i + end])
    if protected:
        relax_sections(xyz, ids[np.vstack(cells)], np.unique(np.concatenate(side_z)), protected, slabs.h)
    conn = ids[np.vstack((*cells, port_cells + start[-1]))]
    used, local = np.unique(conn, return_inverse=True)
    return xyz[used], local.reshape(conn.shape)


def _separate(gmsh, volume, body, h):
    from .native_export import TieSurface
    from .quality_audit import point_indices, point_table

    # A complete axial trace may include an exposed shoulder around it.
    # Only doubly owned faces carry constraints.
    candidates = [z for z in body.levels[1:-1] if abs(z) > body.collar]
    if not candidates:
        raise quality_error("The ported solid has no planar shoulder for an explicit tie")
    level = max(candidates, key=abs)
    tags, xyz = point_table(gmsh)
    height = (xyz - body.origin) @ body.frame[2] - level
    mesh = gmsh.model.mesh
    types = mesh.getElementTypes(3, volume)
    if len(types) != 1 or types[0] not in (5, 17):
        raise quality_error("The ported shoulder requires hexahedral columns")
    kind = int(types[0])
    _, _, _, width, local, _ = mesh.getElementProperties(kind)
    eids, table = mesh.getElementsByType(kind, volume)
    cells = table.reshape(-1, width)
    idx = point_indices(tags, cells)
    top = height[idx[:, :8]].mean(1) > 0
    traces = {}
    for k, side in enumerate(_FACE_CYCLES[8], 1):
        sub = np.flatnonzero(np.max(abs(height[idx[:, side]]), axis=1) < 1e-8 * h)
        for j in sub:
            face = tuple(sorted(cells[j, list(side)]))
            traces.setdefault(face, []).append((j, k))
    master = []
    pairs = []
    for face, owners in traces.items():
        if len(owners) == 1:
            continue
        if len(owners) != 2 or top[owners[0][0]] == top[owners[1][0]]:
            raise quality_error("Invalid volume incidence on port shoulder")
        j, k = next((j, k) for j, k in owners if not top[j])
        master.append((int(eids[j]), k))
        local_face = list(_FACE_CYCLES[8][k - 1])
        if width > 8:
            ref = np.reshape(local, (-1, 3))
            for a, b in zip(local_face[:4], np.roll(local_face[:4], -1)):
                local_face.append(int(np.argmin(np.linalg.norm(ref - (ref[a] + ref[b]) / 2, axis=1))))
        pairs.extend(cells[j, local_face])
    old = np.unique(pairs)
    if not len(old):
        raise quality_error("Missing internal material trace at port shoulder")
    new = np.arange(mesh.getMaxNodeTag() + 1, mesh.getMaxNodeTag() + 1 + len(old), dtype=np.uint64)
    mesh.addNodes(3, volume, new, xyz[point_indices(tags, old)].ravel())
    affected = top & np.isin(cells, old).any(1)
    moved = cells[affected].copy()
    mask = np.isin(moved, old)
    moved[mask] = new[np.searchsorted(old, moved[mask])]
    mesh.removeElements(3, volume, eids[affected])
    mesh.addElementsByType(volume, kind, eids[affected], moved.ravel())
    return TieSurface(tuple(map(int, new)), tuple(sorted(master)))


@dataclass(frozen=True)
class _ShoulderTie:
    volume: int
    body: object
    h: float

    def resolve(self, gmsh):
        return _separate(gmsh, self.volume, self.body, self.h)


def emit(gmsh, volume, body, step, h, tied):
    if tied and not any(abs(z) > body.collar for z in body.levels[1:-1]):
        # Uniform tubes have no CAD shoulder. Split straight material between
        # a free cap and the collar and use its common planar cross-section.
        cap = max((body.levels[0], body.levels[-1]), key=abs)
        cut = (cap + np.copysign(body.collar, cap)) / 2
        body = replace(body, levels=np.sort(np.append(body.levels, cut)))
    sections = read_sections(gmsh, body, step)
    slabs = AnnularSlabs(body, sections, h)
    axial_limit = [
        3.7 * min(np.linalg.norm(np.diff(cap[[0, -1]], axis=1), axis=-1).min() for cap in caps)
        for caps in slabs.cap_grids
    ]
    north, cells, side_z = port_patch(
        gmsh,
        body.width,
        body.levels,
        body.hole,
        body.collar,
        body.tip,
        h,
        slabs.station_y,
        max_axial_step=axial_limit,
    )
    from .ported_ledge import ledge_chart

    def shoulder(level, grid):
        return ledge_chart(gmsh, volume, body, level, grid, h)

    xyz, hexes = _join(slabs, north, cells, side_z, shoulder)
    publish(gmsh, volume, body.origin + xyz @ body.frame, hexes, h)
    return (_ShoulderTie(volume, body, h),) if tied else ()
