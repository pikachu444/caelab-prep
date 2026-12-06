"""Conformal 3:1 axial transitions at tightly seeded cylindrical walls."""

from math import sqrt

import numpy as np

from caelab_prep.cae_core.errors import PrepError


def _reject(reason):
    return PrepError("unmatched_stack_section", reason)


def _meridian(width, height, end_fraction):
    # With a 2:3 division of the radial width, set the two sharp meridional
    # turns equal. If beta is the angle to the coarse end of the interval
    # and alpha is the backwards slope on the fine side, this solves
    # 2*beta - alpha = pi/2. All dimensions here are normalized by height.
    near = 0.4 * width / height
    far = 0.6 * width / height
    control = (
        far
        * (end_fraction + sqrt(end_fraction**2 + near * (near + 2 * far)))
        / (near + 2 * far)
    )
    control = min(control, end_fraction)
    return control, far / np.hypot(control, far)


def refine_axial_rings(xyz, cells, traces, axis):
    """Return revised nodes/cells, or None when all wall rows meet the edge limit."""
    marks = {}
    for rows in traces:
        coordinates = xyz[rows - 1]
        delta = np.roll(coordinates, -1, axis=1) - coordinates
        length = np.linalg.norm(delta, axis=2)
        axial = abs(delta @ axis) > (1 - 1e-9) * length
        across = np.minimum(np.roll(length, 1, axis=1), np.roll(length, -1, axis=1))
        needs = axial & (length > 4 * across)
        for i, j in np.argwhere(needs):
            if axial[i].sum() != 2 or not axial[i, (j + 2) % 4]:
                raise _reject("The trimmed wall does not follow two axial columns.")
            for k in (j, (j + 2) % 4):
                u, v = map(int, (rows[i, k], rows[i, (k + 1) % 4]))
                if delta[i, k] @ axis < 0:
                    u, v = v, u
                # Bound the ratio of the long middle interval to the two
                # outside intervals by four, and to either transverse edge
                # by four including a small margin for CAD tolerances.
                fraction = max(1 / 6, (1 - 0.99 * 4 * across[i, k] / length[i, k]) / 2)
                if fraction > 1 / 3:
                    raise _reject("Wall seeds require more than three axial intervals.")
                marks[u, v] = max(marks.get((u, v), 0.0), fraction)
    if not marks:
        return None

    def marked_cells():
        upper = np.zeros(len(xyz) + 1, dtype=np.int64)
        for lo, hi in marks:
            if upper[lo] and upper[lo] != hi:
                raise _reject("Axial refinement meets a split column.")
            upper[lo] = hi
        for key, rows in cells.items():
            if key[1] == 6:
                for a, b in (
                    (0, 1),
                    (1, 2),
                    (2, 0),
                    (3, 4),
                    (4, 5),
                    (5, 3),
                    (0, 3),
                    (1, 4),
                    (2, 5),
                ):
                    if np.any(
                        (upper[rows[:, a]] == rows[:, b])
                        | (upper[rows[:, b]] == rows[:, a])
                    ):
                        raise _reject("A refined axial band terminates on a wedge.")
                continue
            if key[1] != 5:
                raise _reject("Unsupported cell in an axial ring transition.")
            mask = upper[rows[:, :4]] == rows[:, 4:]
            for i in np.flatnonzero(mask.any(1)):
                yield key, i, rows[i], mask[i]

    def pairs(mask):
        if mask.all():
            return ()
        start = np.flatnonzero(
            mask & np.roll(mask, -1) & ~np.roll(mask, 1) & ~np.roll(mask, -2)
        )
        if len(start) != 1:
            raise _reject(
                "A fine cylindrical band has no continuous opposite coarse edge."
            )
        k = int(start[0])
        return ((k, (k + 3) % 4), ((k + 1) % 4, (k + 2) % 4))

    def depth(c, i, j):
        a, b = c[i], c[i + 4]
        p, q = c[j], c[j + 4]
        height = np.linalg.norm(xyz[b - 1] - xyz[a - 1])
        width = np.linalg.norm(xyz[p - 1] - xyz[a - 1])
        if (
            np.linalg.norm((xyz[b - 1] - xyz[a - 1]) - (xyz[q - 1] - xyz[p - 1]))
            > 1e-8 * height
        ):
            raise _reject("An axial transition intersects an inclined cap.")
        return _meridian(width, height, marks[a, b])

    while True:
        extra = {}
        for _, _, c, mask in marked_cells():
            meridians = pairs(mask)
            if meridians and min(depth(c, i, j)[1] for i, j in meridians) < np.sin(
                np.deg2rad(25)
            ):
                for i, j in meridians:
                    edge = (c[j], c[j + 4])
                    extra[edge] = max(extra.get(edge, 0), marks[c[i], c[i + 4]])
        if not extra:
            break
        # Each new mark was the unmarked end of a two-sided projected strip.
        marks.update(extra)
    additions = []
    axial_nodes = {}
    mid_nodes = {}

    def node(point):
        additions.append(point)
        return len(xyz) + len(additions)

    def thirds(a, b):
        key = (int(a), int(b))
        if key not in axial_nodes:
            t = marks[a, b]
            axial_nodes[key] = tuple(
                node((1 - z) * xyz[a - 1] + z * xyz[b - 1]) for z in (t, 1 - t)
            )
        return axial_nodes[key]

    def meridian(c, i, j):
        a, b, p, q = c[i], c[i + 4], c[j], c[j + 4]
        key = (int(a), int(b), int(p), int(q))
        if key not in mid_nodes:
            control, _ = depth(c, i, j)
            low = 0.6 * xyz[a - 1] + 0.4 * xyz[p - 1]
            high = 0.6 * xyz[b - 1] + 0.4 * xyz[q - 1]
            mid_nodes[key] = tuple(
                node((1 - z) * low + z * high) for z in (control, 1 - control)
            )
        u, v = thirds(a, b)
        x, y = mid_nodes[key]
        return np.array(((a, u, x, p), (u, v, y, x), (v, b, q, y), (p, x, y, q)))

    fresh = {}
    touched = {}
    for key, index, c, mask in marked_cells():
        if key not in touched:
            touched[key] = np.zeros(len(cells[key]), dtype=bool)
        touched[key][index] = True
        rows = fresh.setdefault(key, [])
        meridians = pairs(mask)
        if not meridians:
            u, v = np.array([thirds(c[i], c[i + 4]) for i in range(4)]).T
            rows.extend((np.r_[c[:4], u], np.r_[u, v], np.r_[v, c[4:]]))
            continue
        lo, hi = (meridian(c, i, j) for i, j in meridians)
        # With the fine side following the oriented base cycle, the sweep
        # around that edge reverses the (axial, radial) local chart.
        rows.extend(np.column_stack((lo, hi))[:, [0, 3, 2, 1, 4, 7, 6, 5]])
    revised = dict(cells)
    for key, rows in fresh.items():
        revised[key] = np.vstack((cells[key][~touched[key]], rows))
    return np.vstack((xyz, additions)), revised
