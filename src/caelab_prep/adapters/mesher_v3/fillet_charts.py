"""Grade a straight microfillet's end chart before refining its axial edges."""

from collections import defaultdict

import numpy as np

from caelab_prep.cae_core.errors import PrepError


def reject(message):
    return PrepError("unsupported_fillet_transition", message)


def _damped_fit(residual, dofs, h):
    """Damped least squares with an actual decrease at every accepted move."""
    displacement = np.zeros(dofs)
    values = residual(displacement)
    cost = values @ values
    damping = 0.005
    step_size = 1e-6 * h
    for _ in range(120):
        jacobian = np.empty((len(values), dofs))
        for j in range(dofs):
            trial = displacement.copy()
            trial[j] += step_size
            jacobian[:, j] = (residual(trial) - values) / step_size
        normal = jacobian.T @ jacobian
        rhs = jacobian.T @ values
        diagonal = np.diag_indices_from(normal)
        for _ in range(15):
            system = normal.copy()
            system[diagonal] += damping
            step = np.linalg.solve(system, -rhs)
            next_values = residual(displacement + step)
            energy = next_values @ next_values
            if energy < cost:
                break
            damping *= 4
        else:
            break
        if cost - energy < 1e-11:
            break
        displacement += step
        values, cost = next_values, energy
        damping = max(0.5 * damping, 1e-7)
    return displacement


def _free_directions(uv, quads, protected, radius, h, curve_directions):
    edges = np.stack((quads, np.roll(quads, -1, axis=1)), axis=-1)
    distinct, counts = np.unique(
        np.sort(edges, axis=2).reshape(-1, 2), axis=0, return_counts=True
    )
    boundary = defaultdict(list)
    for a, b in distinct[counts == 1]:
        boundary[a].append(b)
        boundary[b].append(a)
    nodes, axes = [], []
    for i, point in enumerate(uv):
        if protected[i] or not radius * 1.01 <= np.linalg.norm(point) <= 5 * h:
            continue
        constraints = list(curve_directions.get(i, ()))
        if i in boundary:
            if len(boundary[i]) != 2:
                continue
            directions = uv[boundary[i]] - point
            directions /= np.linalg.norm(directions, axis=1)[:, None]
            if directions[0] @ directions[1] >= -0.999999:
                continue
            constraints.insert(0, directions[0])
        if not constraints:
            nodes.extend((i, i))
            axes.extend(((1.0, 0.0), (0.0, 1.0)))
        elif all(
            abs(constraints[0] @ direction) > 1 - 1e-8 for direction in constraints[1:]
        ):
            nodes.append(i)
            axes.append(constraints[0])
    return np.asarray(nodes, dtype=np.intp), np.asarray(axes)


def _curve_constraints(gmsh, mesh, frame, axis, back, vertices, protected):
    lookup = {tag: i for i, tag in enumerate(vertices)}
    directions = defaultdict(list)
    if mesh.points:
        protected |= np.isin(vertices, back[np.asarray(list(mesh.points.values())) - 1])
    for (dim, curve), nodes in mesh.classified.items():
        if dim != 1 or not nodes:
            continue
        columns = [
            lookup[tag]
            for tag in np.unique(back[np.asarray(nodes) - 1])
            if tag in lookup
        ]
        if not columns:
            continue
        if gmsh.model.getType(1, curve) != "Line":
            protected[columns] = True
            continue
        lo, hi = gmsh.model.getParametrizationBounds(1, curve)
        tangent = gmsh.model.getDerivative(1, curve, (lo + hi) * 0.5)
        tangent = tangent / np.linalg.norm(tangent)
        if abs(tangent @ axis) > 1e-7:
            protected[columns] = True
            continue
        local = frame @ tangent
        local = local / np.linalg.norm(local)
        # A line and its reversal define the same allowed motion. Use a
        # canonical sign so the parameterization does not change the fit.
        sign = 1 if local[np.argmax(abs(local))] >= 0 else -1
        local = sign * local
        for c in columns:
            directions[c].append(local)
    return directions


def _retained_constraints(
    xyz, wires, frame, axis, back, vertices, protected, tolerance
):
    directions = defaultdict(list)
    lookup = {tag: i for i, tag in enumerate(vertices)}
    possible = np.isin(back, vertices)
    local_indices = np.flatnonzero(possible)
    points = xyz[local_indices]
    labels = back[local_indices]
    for corners, segments in wires:
        for corner in corners:
            hit = np.linalg.norm(points - corner, axis=1) <= tolerance
            for tag in np.unique(labels[hit]):
                protected[lookup[tag]] = True
        for a, b in segments:
            span = b - a
            length = np.linalg.norm(span)
            if length <= tolerance:
                continue
            direction = span / length
            offset = points - a
            distance = offset @ direction
            along = (distance >= -tolerance) & (distance <= length + tolerance)
            near = along & (
                np.linalg.norm(offset - distance[:, None] * direction, axis=1)
                <= tolerance
            )
            columns = [lookup[tag] for tag in np.unique(labels[near])]
            if abs(direction @ axis) > 1e-7:
                protected[columns] = True
            else:
                vector = frame @ direction
                vector = vector / np.linalg.norm(vector)
                vector *= np.sign(vector[np.argmax(abs(vector))])
                vector[np.abs(vector) < 1e-9] = 0
                for tag in columns:
                    directions[tag].append(vector)
    return directions


def _lateral_bounds(trace_columns, trace_z, vertices, h):
    """Shortest physical axial interval at each projected side edge."""
    lookup = {v: i for i, v in enumerate(vertices)}
    spans = {}
    for nodes, axis in zip(trace_columns, trace_z, strict=True):
        height = np.ptp(axis)
        if height < 1e-6 * h:
            continue
        key = tuple(sorted(set(nodes)))
        if len(key) == 2 and all(i in lookup for i in key):
            edge = tuple(lookup[i] for i in key)
            spans[edge] = min(spans.get(edge, np.inf), height)
    return np.asarray(list(spans), dtype=np.intp).reshape(-1, 2), np.asarray(
        list(spans.values())
    )


def _fit_section(uv, quads, roots, radius, active, axes, sides, spans, h):
    # Each sector with a single fine edge closes with two triangular caps.
    # Its far triangular cap has an inner ring centered on the angle bisectors.
    # The three resulting quads split the three original angles in half.
    triangles = []
    for row in quads[roots[quads].sum(axis=1) == 1]:
        a, b, c, d = np.roll(row, -np.flatnonzero(roots[row])[0])
        triangles.extend(((a, b, d), (b, c, d)))
    triangles = np.asarray(triangles, dtype=np.intp).reshape(-1, 3)
    angle_bound = np.cos(np.deg2rad(np.tile([34, 53], len(triangles) // 2)))[:, None]
    incident = roots[quads] ^ np.roll(roots[quads], -1, axis=1)
    chord = radius * np.sqrt(2)

    def move(displacement):
        result = uv.copy()
        np.add.at(result, active, displacement[:, None] * axes)
        return result

    def residual(displacement):
        positions = move(displacement)
        corners = positions[quads]
        edges = np.roll(corners, -1, axis=1) - corners
        lengths = np.maximum(np.linalg.norm(edges, axis=2), 1e-12 * h)
        ratio = np.log(lengths / np.roll(lengths, 1, axis=1))
        unit = edges / lengths[:, :, None]
        previous = np.roll(unit, 1, axis=1)
        sj = previous[:, :, 0] * unit[:, :, 1] - previous[:, :, 1] * unit[:, :, 0]
        sector = positions[triangles]
        edges = np.roll(sector, -1, axis=1) - sector
        edges /= np.maximum(np.linalg.norm(edges, axis=2), 1e-12 * h)[:, :, None]
        cosine = -(edges * np.roll(edges, 1, axis=1)).sum(axis=2)
        relative = lengths[incident] / chord
        lateral = np.linalg.norm(
            positions[sides[:, 0]] - positions[sides[:, 1]], axis=1
        )
        # Leave slack to the physical 4:1, 25 degree and 0.40 checks. The
        # independent checks below this construction operate on the final skin.
        return np.r_[
            np.maximum(np.log(relative / 3.65), 0),
            np.maximum(np.log(3.15 / relative), 0),
            np.maximum(np.log(np.maximum(lateral, 1e-12 * h) / (3.8 * spans)), 0),
            3 * np.maximum(cosine - angle_bound, 0).ravel(),
            np.maximum(np.cos(np.deg2rad(145)) - cosine, 0).ravel(),
            np.maximum(abs(ratio).ravel() - np.log(3.7), 0),
            2 * np.minimum(sj.ravel() - 0.5, 0),
            0.007 * displacement / h,
        ]

    return move(_damped_fit(residual, len(active), h)) - uv


def _chart_precision(values, decimals):
    # Stabilize nominal half intervals after rigid STEP serialization, before
    # integer rounding of the intrinsic optimization variables. The returned
    # displacements are applied to the original world-space coordinates.
    return np.round(np.round(values, decimals + 2), decimals)


def fit_end_sections(gmsh, mesh, plan):
    """Relax local columns on an intrinsic 2D cross section, preserving trim corners."""
    h = plan.h
    tolerance = min(gmsh.option.getNumber("Geometry.Tolerance"), 1e-8 * h)
    # Tangent vectors are computed from two nearby OCC points. One extra
    # tolerance decade controls this subtraction on distant patch vertices.
    decimals = int(-np.floor(np.log10(tolerance))) - 1
    ids = np.arange(1, len(mesh.xyz) + 1)
    traces = (
        np.concatenate(
            [np.asarray(rows, dtype=np.intp) for rows in mesh.quads.values()]
        )
        - 1
    )
    curved = [
        np.asarray(rows, dtype=np.intp).ravel() - 1
        for f, rows in mesh.quads.items()
        if gmsh.model.getType(2, f) != "Plane"
    ]
    curved_nodes = np.concatenate(curved) if curved else np.empty(0, dtype=np.intp)
    spine = plan.fillets[0][1]
    for origin, axis, height, a, b in plan.fillets:
        radius = float(_chart_precision(np.linalg.norm(a), decimals))
        if (
            abs(axis @ spine) < 1 - 1e-8
            or abs(a @ b) > 1e-8 * radius * np.linalg.norm(b)
            or not np.isclose(radius, np.linalg.norm(b), rtol=1e-6, atol=tolerance)
        ):
            raise reject(
                "Expected a parallel family of orthogonal, constant-radius fillet chords."
            )
        radial = np.stack((a / np.linalg.norm(a), b / np.linalg.norm(b)))
        xyz = np.asarray([mesh.xyz[i] for i in ids])
        offsets = xyz - origin
        uv, back = np.unique(
            _chart_precision(offsets @ radial.T, decimals), axis=0, return_inverse=True
        )
        back = back.reshape(-1)
        z = offsets @ axis
        polygons = back[traces[(abs(z[traces] - height / 2) < 1e-6 * h).all(axis=1)]]
        # Two extra chart rows anchor the end of a five-target-length relaxation.
        polygons = polygons[np.linalg.norm(uv[polygons].mean(axis=1), axis=1) < 7 * h]
        if not len(polygons):
            raise reject("No complete end cap at the fillet spine.")
        vertices = np.unique(polygons)
        chart = uv[vertices]
        quads = np.searchsorted(vertices, polygons)
        u, v = (
            chart[quads[:, 1]] - chart[quads[:, 0]],
            chart[quads[:, 3]] - chart[quads[:, 0]],
        )
        reverse = u[:, 0] * v[:, 1] < u[:, 1] * v[:, 0]
        quads[reverse] = quads[reverse, ::-1]
        protected = np.isin(vertices, back[curved_nodes])
        if getattr(plan, "source_wires", ()):
            limits = _retained_constraints(
                xyz,
                plan.source_wires,
                radial,
                axis,
                back,
                vertices,
                protected,
                10 * tolerance,
            )
        else:
            limits = _curve_constraints(
                gmsh, mesh, radial, axis, back, vertices, protected
            )
        active, axes = _free_directions(chart, quads, protected, radius, h, limits)
        if not len(active):
            continue
        roots = np.linalg.norm(chart, axis=1) <= radius * (1 + 1e-6)
        sides, spans = _lateral_bounds(back[traces], z[traces], vertices, h)
        spans = _chart_precision(spans, decimals)
        displacement = np.zeros_like(uv)
        displacement[vertices] = _fit_section(
            chart, quads, roots, radius, active, axes, sides, spans, h
        )
        shifted = displacement[back] @ radial
        for i in np.flatnonzero(shifted.any(axis=1) & (abs(z) < height / 2 + 1e-6 * h)):
            mesh.xyz[ids[i]] = xyz[i] + shifted[i]
