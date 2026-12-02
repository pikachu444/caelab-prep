"""Transport a quadrangulated shoulder through neighboring annular stations."""

import numpy as np

from .kernel_bridge import quad_smooth
from .ported_sections import chart_coordinates
from .quality_audit import quality_error
from .trim_quality import fit_on_cad


def _interpolation(source, points, tol):
    tags = np.arange(source.size // 2).reshape(source.shape[:2])
    quads = np.stack((tags[:-1, :-1], tags[:-1, 1:], tags[1:, 1:], tags[1:, :-1]), axis=-1).reshape(
        -1, 4
    )
    triangles = quads[:, [[0, 1, 2], [0, 2, 3]]].reshape(-1, 3)
    tri = source.reshape(-1, 2)[triangles]
    delta = tri[:, 1:] - tri[:, :1]
    inv = np.linalg.inv(delta)
    lower, upper = tri.min(1) - tol, tri.max(1) + tol
    owner = []
    weights = []
    for p in points:
        idx = np.flatnonzero(np.all((lower <= p) & (p <= upper), axis=1))
        if not len(idx):
            raise quality_error("Mapped ledge vertex lies outside its sweep")
        uv = np.einsum("ji,jik->jk", p - tri[idx, 0], inv[idx])
        w = np.column_stack((1 - uv.sum(1), uv))
        j = np.argmax(w.min(1))
        if w[j].min() < -tol:
            raise quality_error("Mapped ledge vertex crosses a swept boundary", reference=p.tolist())
        owner.append(triangles[idx[j]])
        weights.append(w[j])
    return np.stack(owner), np.stack(weights)


class ShoulderMap:
    def __init__(self, source, xy, quads, tolerance, h):
        self.cells = np.asarray(quads, dtype=np.intp)
        self.owner, self.weights = _interpolation(source, xy, tolerance)
        # Only the outer perimeter remains fixed during extrusion. Internal CAD
        # trim edges belong to the original end face and may relax in the bulk.
        tags = np.arange(source.size // 2).reshape(source.shape[:2])
        perimeter = np.r_[tags[0], tags[1:, -1], tags[-1, -2::-1], tags[-2:0:-1, 0]]
        self.boundary = []
        for i, p in zip(perimeter, source.reshape(-1, 2)[perimeter]):
            hit = np.flatnonzero(np.linalg.norm(xy - p, axis=1) < tolerance)
            if len(hit) != 1:
                raise quality_error("The CAD shoulder changed a shared boundary node")
            self.boundary.append((int(hit[0]), int(i)))
        self.boundary = np.array(self.boundary)
        self.source = xy.copy()
        self.tolerance = tolerance
        self.h = h

    def travel(self, grid):
        grid = chart_coordinates(grid, self.h)
        xy = np.einsum("ij,ijk->ik", self.weights, grid.reshape(-1, 2)[self.owner])
        xy[self.boundary[:, 0]] = grid.reshape(-1, 2)[self.boundary[:, 1]]
        if np.max(abs(xy - self.source)) <= self.tolerance:
            return self.source
        locked = np.zeros(len(xy), dtype=bool)
        locked[self.boundary[:, 0]] = True
        xy = quad_smooth(xy, self.cells, locked, iterations=28)

        def plane(uv):
            return np.column_stack((uv, np.zeros(len(uv)))), uv

        fit_on_cad(xy, self.cells, locked, plane, min_sine=0.55, max_ratio=3.55, min_edge=0.158 * self.h)
        return xy


def replace_column_cells(xyz, cells, ids, slabs, grids, i, layers, xy, quads, *, direction=1):
    """Continue the same keyway trace to the free cap, across matching shoulder levels."""
    if direction not in (-1, 1):
        raise ValueError("Unsupported sweep orientation")
    head = 0 if direction == 1 else -1
    source = xyz[grids[i][head][: layers + 1], :2]
    mapping = ShoulderMap(source, xy, quads, 1e-7 * slabs.body.span, slabs.h)
    parts = [xyz]
    next_id = len(xyz)
    following = None
    previous_rim = None
    for index in range(i, len(grids) if direction == 1 else -1, direction):
        grid = grids[index]
        if grid.shape[1] <= layers:
            raise quality_error("The ported ledge terminates at an incompatible shoulder")
        # Remove the entire tensor band before inserting its new cap topology.
        # Every shared lateral node is referenced by its existing parent ID.
        nrad, nu = grid.shape[1] - 1, grid.shape[2] - 1
        layer_id = np.tile(np.repeat(np.arange(nrad), nu), grid.shape[0] - 1)
        cells[index] = cells[index][layer_id >= layers]
        new = []
        for k in range(grid.shape[0])[::direction]:
            section = grid[k, : layers + 1]
            p = xyz[section]
            if k == head % len(grid) and following is not None:
                if not np.array_equal(previous_rim, ids[section]):
                    raise quality_error("A transported ledge meets an incompatible planar rim")
                local = following
            else:
                chart = mapping.travel(p[:, :, :2])
                local = np.full(len(chart), -1, dtype=np.intp)
                n, j = mapping.boundary.T
                local[n] = ids[section.ravel()[j]]
                free = np.flatnonzero(local < 0)
                local[free] = np.arange(next_id, next_id + len(free))
                next_id += len(free)
                parts.append(np.column_stack((chart[free], np.full(len(free), p[0, 0, 2]))))
            if new:
                first, second = (new[-1], local) if direction == 1 else (local, new[-1])
                cells[index] = np.vstack(
                    (cells[index], np.column_stack((first[mapping.cells], second[mapping.cells])))
                )
            new.append(local)
        following = new[-1]
        previous_rim = ids[section]
    return np.vstack(parts), np.r_[ids, np.arange(len(ids), next_id)]


def relax_sections(xyz, cells, levels, protected, h):
    """Relax across transported interior rims after the adjoining bands are connected."""
    from .trim_quality import _physical_merit

    tol = 1e-8 * h
    horizontal = np.concatenate((cells[:, :4], cells[:, 4:]))
    elevations = xyz[horizontal, 2]
    if np.ptp(elevations, axis=1).max() > tol:
        raise quality_error("An annular sweep cap is not planar")

    def plane(uv):
        return np.column_stack((uv, np.zeros(len(uv)))), uv

    for z in levels:
        if any(abs(z - cut) <= tol for cut in protected):
            continue
        at_plane = horizontal[abs(elevations[:, 0] - z) <= tol]
        _, first, multiplicity = np.unique(
            np.sort(at_plane, axis=1), axis=0, return_index=True, return_counts=True
        )
        if len(first) == 0:
            continue
        faces = at_plane[first]
        nodes, inverse = np.unique(faces, return_inverse=True)
        quads = inverse.reshape(faces.shape)
        coords = xyz[nodes, :2].copy()
        p = coords[quads]
        area = (
            p[:, :, 0] * np.roll(p[:, :, 1], -1, axis=1) - p[:, :, 1] * np.roll(p[:, :, 0], -1, axis=1)
        ).sum(1)
        quads[area < 0] = quads[area < 0, ::-1]
        on_plane = np.dstack((p, np.zeros(p.shape[:2])))
        merit, _ = _physical_merit(on_plane, False, min_sine=0.57, max_ratio=3.55, min_edge=0.158 * h)
        if np.all(merit >= 1):
            continue
        active = np.zeros(len(nodes), dtype=bool)
        active[quads[merit < 1]] = True
        for _ in range(2):
            active[quads[active[quads].any(1)]] = True
        fixed = ~active
        for n in np.unique(multiplicity):
            q = quads[multiplicity == n]
            edges = np.stack((q, np.roll(q, -1, axis=1)), axis=-1).reshape(-1, 2)
            pairs, count = np.unique(np.sort(edges, axis=1), axis=0, return_counts=True)
            fixed[pairs[count == 1].ravel()] = True
        coords = quad_smooth(coords, quads, fixed, iterations=45)
        fit_on_cad(coords, quads, fixed, plane, min_sine=0.57, max_ratio=3.55, min_edge=0.158 * h)
        xyz[nodes, :2] = coords
