"""Refine a swept orthogonal fillet chord across its original tangent supports."""

from collections import defaultdict
from itertools import pairwise

import numpy as np

from caelab_prep.cae_core.errors import PrepError

from .axial_transition import _meridian
from .fillet_charts import fit_end_sections, reject
from .quality_audit import _FACE_CYCLES, check_surface
from .stack_skin import _volume_skin


def _in_source_neighborhood(points, fillets, h):
    selected = np.zeros(len(points), dtype=bool)
    for origin, axis, height, _, _ in fillets:
        offset = points - origin
        z = offset @ axis
        selected |= (abs(z) <= height / 2 + 1e-6 * h) & (
            np.linalg.norm(offset - z[:, None] * axis, axis=1) <= 7 * h
        )
    return selected


def _wall_seeds(mesh, xyz, columns, axis, near):
    fine = {}
    for faces in mesh.quads.values():
        rows = np.asarray(faces)
        corners = xyz[rows - 1]
        delta = np.roll(corners, -1, axis=1) - corners
        length = np.linalg.norm(delta, axis=2)
        axial = abs(delta @ axis) > (1 - 1e-8) * length
        across = np.minimum(np.roll(length, 1, axis=1), np.roll(length, -1, axis=1))
        for i, j in np.argwhere(axial & (length > 4 * across) & near[rows - 1]):
            if axial[i].sum() != 2 or not axial[i, (j + 2) % 4]:
                raise reject("A narrow wall row has no opposite axial generator.")
            for k in (j, (j + 2) % 4):
                column = columns[rows[i, k] - 1]
                # Leave one percent of the maximum allowed edge for roundoff.
                fraction = max(1 / 6, (1 - 0.99 * 4 * across[i, k] / length[i, k]) / 2)
                if fraction > 1 / 3:
                    raise reject("The fillet needs more than three axial subdivisions.")
                fine[column] = max(fine.get(column, 0), fraction)
    return fine


def _aligned(xyz, cells, axis, origin, columns, tolerance):
    """Return bottom/top cycles for true straight axial columns."""
    levels = ((xyz - origin) @ axis)[cells - 1]
    base = abs(levels - levels.min(axis=1)[:, None]) < tolerance
    cap = abs(levels - levels.max(axis=1)[:, None]) < tolerance
    straight = np.zeros(len(cells), dtype=bool)
    slots = np.empty_like(cells)
    for face in _FACE_CYCLES[8]:
        ids = np.flatnonzero(
            base[:, face].all(axis=1) & (base.sum(1) == 4) & (cap.sum(1) == 4)
        )
        if not len(ids):
            continue
        bottom = cells[ids][:, face]
        same = (columns[bottom - 1, None] == columns[cells[ids] - 1][:, None, :]) & cap[
            ids, None, :
        ]
        match = (same.sum(axis=2) == 1).all(axis=1)
        group = ids[match]
        if len(group):
            top = np.take_along_axis(
                cells[group], np.argmax(same[match], axis=2), axis=1
            )
            slots[group] = np.column_stack((bottom[match], top))
            straight[group] = True
    return slots, straight


def _close_columns(slots, straight, cells, columns, fine, local):
    """A third marked corner refines the fourth column throughout the stack."""
    lower = columns[slots[straight, :4] - 1]
    while True:
        mask = np.isin(lower, list(fine))
        partial = np.flatnonzero(mask.sum(axis=1) == 3)
        if not len(partial):
            break
        for i in partial:
            missing = int(lower[i, ~mask[i]][0])
            fine[missing] = max(
                fine.get(missing, 0), *(fine[j] for j in lower[i, mask[i]])
            )
    if np.any(np.isin(columns[cells[local & ~straight] - 1], list(fine))):
        raise reject("A longitudinal refinement meets a nonprismatic cell.")


class _MeridionalCells:
    def __init__(self, xyz, columns, fine):
        self.xyz = xyz
        self.columns = columns
        self.fine = fine
        self.points = list(xyz)
        self.ancestry = {}
        self.cache = {}
        self.cells = defaultdict(list)

    def node(self, key, position, parents):
        if key not in self.cache:
            self.points.append(position)
            index = len(self.points)
            self.cache[key] = index
            self.ancestry[index] = frozenset(map(int, parents))
        return self.cache[key]

    def third_points(self, a, b):
        fraction = self.fine[self.columns[a - 1]]
        return [
            self.node(
                ("axial", a, b, k),
                (1 - z) * self.xyz[a - 1] + z * self.xyz[b - 1],
                (a, b),
            )
            for k, z in enumerate((fraction, 1 - fraction))
        ]

    def section(self, c, fine, coarse):
        a, b, p, q = c[fine], c[fine + 4], c[coarse], c[coarse + 4]
        lower, upper = self.third_points(a, b)
        x = self.xyz
        width = np.linalg.norm(x[a - 1] - x[p - 1])
        height = np.linalg.norm(x[b - 1] - x[a - 1])
        fraction, _ = _meridian(width, height, self.fine[self.columns[a - 1]])
        controls = []
        for k, z in enumerate((fraction, 1 - fraction)):
            point = 0.6 * ((1 - z) * x[a - 1] + z * x[b - 1]) + 0.4 * (
                (1 - z) * x[p - 1] + z * x[q - 1]
            )
            controls.append(self.node(("side", a, b, p, q, k), point, (a, b, p, q)))
        u, v = controls
        return np.array(
            ((a, lower, u, p), (lower, upper, v, u), (upper, b, q, v), (p, u, v, q))
        )

    def far_triangle(self, volume, c, i):
        # Join the diagonal face to BOTH unmodified neighbors. Three quad
        # strips around an incenter core share complete vertical faces with
        # the surrounding hexahedral block.
        tri = np.array([(i + 1) % 4, (i + 2) % 4, (i + 3) % 4])
        rims = []
        for boundary in (c[tri], c[tri + 4]):
            pts = self.xyz[boundary - 1]
            lengths = np.linalg.norm(
                np.roll(pts, 1, axis=0) - np.roll(pts, -1, axis=0), axis=1
            )
            center = lengths @ pts / lengths.sum()
            core = [
                self.node(
                    ("inset", *sorted(boundary), a),
                    center + 0.36 * (p - center),
                    boundary,
                )
                for a, p in zip(boundary, pts, strict=True)
            ]
            rims.append((boundary, core))
        (base, low), (top, high) = rims
        for k in range(3):
            j = (k + 1) % 3
            self.cells[volume, 5].append(
                (base[k], base[j], low[j], low[k], top[k], top[j], high[j], high[k])
            )
        self.cells[volume, 6].append((*low, *high))

    def add(self, volume, c, mask):
        count = int(mask.sum())
        if count == 4:
            low, high = np.asarray(
                [self.third_points(c[i], c[i + 4]) for i in range(4)]
            ).T
            self.cells[volume, 5].extend(
                (np.r_[c[:4], low], np.r_[low, high], np.r_[high, c[4:]])
            )
            return
        adjacent = np.flatnonzero(mask & np.roll(mask, -1))
        if count == 2 and len(adjacent) == 1:
            i = adjacent[0]
            a, b = (
                self.section(c, i, (i + 3) % 4),
                self.section(c, (i + 1) % 4, (i + 2) % 4),
            )
            self.cells[volume, 5].extend(np.column_stack((a, b)))
            return
        if count not in (1, 2):
            raise reject("Unsupported axial corner mask.")
        # Sweep a triangular sector from one adjacent coarse ray to the other.
        # The three quads on its fine side share the same axial edge and each
        # sweeps a six-node prism. Its outer quad sweeps a regular hex.
        for i in np.flatnonzero(mask):
            a, b = self.section(c, i, (i + 1) % 4), self.section(c, i, (i + 3) % 4)
            for left, right in zip(a[:3], b[:3], strict=True):
                self.cells[volume, 6].append(
                    (left[0], left[3], right[3], left[1], left[2], right[2])
                )
            self.cells[volume, 5].append(np.r_[a[3], b[3]])
            if count == 1:
                self.far_triangle(volume, c, i)

    def result(self):
        xyz = np.asarray(self.points)
        cells = {}
        for key, rows in self.cells.items():
            array = np.asarray(rows)
            points = xyz[array - 1]
            width = array.shape[1]
            normal = np.cross(
                points[:, 1] - points[:, 0], points[:, width // 2 - 1] - points[:, 0]
            )
            reverse = (
                np.einsum("ij,ij->i", normal, points[:, width // 2] - points[:, 0]) < 0
            )
            order = [0, 3, 2, 1, 4, 7, 6, 5] if width == 8 else [0, 2, 1, 3, 5, 4]
            array[reverse] = array[reverse][:, order]
            cells[key] = array
        return xyz, cells, self.ancestry


def _refine(mesh, cells, plan, tolerance):
    xyz = np.asarray([mesh.xyz[i] for i in range(1, len(mesh.xyz) + 1)])
    origin, axis, _, a, b = plan.fillets[0]
    frame = np.stack((a / np.linalg.norm(a), b / np.linalg.norm(b)))
    decimals = int(-np.floor(np.log10(tolerance)))
    _, columns = np.unique(
        np.round((xyz - origin) @ frame.T, decimals), axis=0, return_inverse=True
    )
    columns = columns.reshape(-1)
    fine = _wall_seeds(
        mesh, xyz, columns, axis, _in_source_neighborhood(xyz, plan.fillets, plan.h)
    )
    if not fine:
        return xyz, {(v, 5): c for v, c in cells}, {}
    original = np.concatenate([rows for _, rows in cells])
    volume = np.concatenate([np.full(len(rows), v) for v, rows in cells])
    slots, straight = _aligned(xyz, original, axis, origin, columns, tolerance)
    local = _in_source_neighborhood(
        xyz[original - 1].mean(axis=1), plan.fillets, plan.h
    )
    straight &= local
    _close_columns(slots, straight, original, columns, fine, local)
    refined = _MeridionalCells(xyz, columns, fine)
    marked = np.zeros((len(original), 4), dtype=bool)
    marked[straight] = np.isin(columns[slots[straight, :4] - 1], list(fine))
    for i, c in enumerate(original):
        if not marked[i].any():
            refined.cells[volume[i], 5].append(c)
        else:
            refined.add(volume[i], slots[i], marked[i])
    if plan.solver_target == "opencourant" and any(
        kind == 6 and rows for (_, kind), rows in refined.cells.items()
    ):
        raise reject("The required fine axial corner uses a triangular prism.")
    return refined.result()


def _recover_traces(mesh, xyz, cell_table, parents):
    # Every child trace belongs to exactly one existing trim quad. Recover
    # ownership by this incidence even on the chord spanning the removed fillet.
    original = len(mesh.xyz)
    incident = defaultdict(set)
    for face, rows in mesh.quads.items():
        for row in rows:
            key = (int(face), tuple(map(int, row)))
            for node in row:
                incident[node].add(key)
    traces = defaultdict(list)
    seen = set()
    owner = {}
    for (volume, _), rows in cell_table.items():
        owner.update(dict.fromkeys(np.unique(rows[rows > original]), (3, volume)))
    for volume in sorted({v for v, _ in cell_table}):
        for width, rows in _volume_skin(cell_table, volume).items():
            for row in rows:
                key = tuple(sorted(map(int, row)))
                if key in seen:
                    continue
                seen.add(key)
                ancestors = set().union(*(parents.get(i, {i}) for i in row))
                candidates = set.intersection(*(incident[i] for i in ancestors))
                if len(candidates) != 1:
                    raise reject("A new trace has no unique original trim quad.")
                face, base = candidates.pop()
                old = xyz[np.asarray(base) - 1]
                points = xyz[row - 1]
                direction = np.cross(old[2] - old[0], old[3] - old[1])
                normal = np.cross(points[1] - points[0], points[2] - points[0])
                traces[face, width].append(row[::-1] if direction @ normal < 0 else row)
                owner.update(dict.fromkeys(row[row > original], (2, face)))
    edge_nodes = defaultdict(list)
    for i, vertices in parents.items():
        if len(vertices) == 2:
            edge_nodes[tuple(sorted(vertices))].append(i)
    for curve, edges in mesh.lines.items():
        chain = []
        for a, b in edges:
            direction = xyz[b - 1] - xyz[a - 1]
            middle = sorted(
                edge_nodes[tuple(sorted((a, b)))], key=lambda i: xyz[i - 1] @ direction
            )
            owner.update(dict.fromkeys(middle, (1, curve)))
            nodes = [a, *middle, b]
            chain.extend(pairwise(nodes))
        mesh.lines[curve] = chain
    for i in range(original + 1, len(xyz) + 1):
        if i not in owner:
            raise reject("An added node has no owning CAD entity.")
        mesh.node(xyz[i - 1], *owner[i])
    mesh.quads = {f: rows for (f, w), rows in traces.items() if w == 4}
    mesh.triangles = {f: rows for (f, w), rows in traces.items() if w == 3}


def publish_fillets(gmsh, mesh, cells, plan):
    original = np.asarray([mesh.xyz[i] for i in range(1, len(mesh.xyz) + 1)])
    try:
        for faces in mesh.quads.values():
            check_surface(original, np.asarray(faces, dtype=np.intp) - 1)
    except PrepError:
        # The next attempt is measured on the physical skin before publication.
        owners = {plan.owner_by_volume[v] for v, _ in cells}
        if len(owners) > 1:
            for origin, axis, height, _, _ in plan.fillets:
                nearby = set()
                for vol, rows in cells:
                    offset = original[np.unique(rows) - 1] - origin
                    z = offset @ axis
                    radius = np.linalg.norm(offset - z[:, None] * axis, axis=1)
                    if np.any(
                        (abs(z) <= height / 2 + 1e-6 * plan.h) & (radius <= 7 * plan.h)
                    ):
                        nearby.add(plan.owner_by_volume[vol])
                if len(nearby) != 1:
                    raise reject("A local fillet chart intersects another part.")
        fit_end_sections(gmsh, mesh, plan)
    else:
        mesh.publish(gmsh)
        for volume, rows in cells:
            gmsh.model.mesh.addElementsByType(volume, 5, [], rows.ravel())
        return
    tolerance = min(gmsh.option.getNumber("Geometry.Tolerance"), 1e-7 * plan.h)
    xyz, table, parents = _refine(mesh, cells, plan, tolerance)
    if parents:
        _recover_traces(mesh, xyz, table, parents)
    mesh.publish(gmsh)
    for (volume, kind), rows in sorted(table.items()):
        gmsh.model.mesh.addElementsByType(int(volume), kind, [], rows.ravel())
