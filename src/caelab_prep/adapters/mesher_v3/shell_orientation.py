"""Orient each connected skin of a residual CAD solid, including enclosed voids."""

import numpy as np

from .quality_audit import quality_error


def _consistent_components(faces, volume):
    """Propagate facet winding along the two uses of every manifold edge."""
    width = faces.shape[1]
    a, b = faces.ravel(), np.roll(faces, -1, axis=1).ravel()
    low, high = np.minimum(a, b), np.maximum(a, b)
    order = np.lexsort((high, low))
    start = np.r_[True, (np.diff(low[order]) != 0) | (np.diff(high[order]) != 0)]
    if np.any(a == b) or np.any(np.diff(np.r_[np.flatnonzero(start), len(a)]) != 2):
        raise quality_error("Residual shell has a collapsed, open or nonmanifold edge", volume=volume)
    partner = np.empty_like(order)
    partner[order] = order.reshape(-1, 2)[:, ::-1].ravel()
    adjacent = (partner // width).reshape(faces.shape)
    relative = np.where((a < b) == (a[partner] < b[partner]), -1, 1).reshape(faces.shape)
    signs = np.zeros(len(faces), dtype=np.int8)
    components = []
    for seed in range(len(faces)):
        if signs[seed]:
            continue
        frontier = np.array([seed])
        signs[seed] = 1
        connected = []
        while len(frontier):
            connected.append(frontier)
            neighbors = adjacent[frontier]
            unseen = signs[neighbors] == 0
            destinations = neighbors[unseen]
            signs[destinations] = (signs[frontier, None] * relative[frontier])[unseen]
            frontier = np.unique(destinations)
        components.append(np.concatenate(connected))
    if np.any(signs[adjacent] != signs[:, None] * relative):
        raise quality_error("Residual shell winding is inconsistent around an edge cycle", volume=volume)
    faces[signs < 0] = faces[signs < 0, ::-1]
    return components


def _inside_shell(triangles, point):
    """The signed solid angle sums to ±4π inside a closed oriented shell."""
    if np.any(point < triangles.min(axis=(0, 1))) or np.any(point > triangles.max(axis=(0, 1))):
        return False
    rays = triangles - point
    norms = np.linalg.norm(rays, axis=2)
    if np.any(norms == 0):
        raise quality_error("Distinct residual shells meet at a vertex")
    unit = rays / norms[:, :, None]
    a, b, c = unit.transpose(1, 0, 2)
    cosine_sum = np.einsum("ij,ij->i", a, b) + np.einsum("ij,ij->i", b, c) + np.einsum("ij,ij->i", c, a)
    sine = np.einsum("ij,ij->i", a, np.cross(b, c))
    return abs(np.arctan2(sine, 1 + cosine_sum).sum()) > np.pi


def _cad_vote(model, volume, surface, polygon, size):
    # Use the CAD foot of a facet interior. A polygon centroid can be off a
    # curved surface by much more than the wall thickness.
    foot, _ = model.getClosestPoint(2, surface, polygon.mean(axis=0))
    uv = model.getParametrization(2, surface, foot)
    if not model.isInside(2, surface, uv, parametric=True):
        return 0
    normal = model.getNormal(surface, uv)
    length = np.linalg.norm(normal)
    area = np.cross(polygon[1] - polygon[0], polygon[-1] - polygon[0])
    if length <= 0 or abs(area @ normal) < .5 * np.linalg.norm(area) * length:
        return 0
    normal = normal / length * np.sign(area @ normal)
    spacing = min(size, np.linalg.norm(np.roll(polygon, -1, axis=0) - polygon, axis=1).min())
    # Begin close to the trim and increase only while the classifier cannot
    # distinguish the two sides. This avoids spanning the opposite thin wall.
    for fraction in (1e-5, 1e-4, 1e-3, 1e-2):
        delta = max(64 * np.spacing(max(1., np.max(np.abs(foot)))), fraction * spacing)
        plus = model.isInside(3, volume, foot + delta * normal)
        minus = model.isInside(3, volume, foot - delta * normal)
        if plus != minus:
            return int(minus) - int(plus)
    return 0


def orient_shell(model, volume, xyz, faces, surfaces, size):
    """Validate unsigned nesting and CAD material on each consistently wound skin."""
    components = _consistent_components(faces, volume)
    shells = []
    for indices in components:
        component = faces[indices]
        triangles = component[:, :3]
        if component.shape[1] == 4:
            triangles = np.vstack((triangles, component[:, [0, 2, 3]]))
        shells.append(xyz[triangles])

    for i, (indices, triangles) in enumerate(zip(components, shells, strict=True)):
        point = triangles[0, 0]
        nesting = sum(_inside_shell(other, point) for j, other in enumerate(shells) if j != i)
        a, b, c = (triangles - point).transpose(1, 0, 2)
        contributions = np.einsum("ij,ij->i", a, np.cross(b, c))
        volume6 = contributions.sum()
        if abs(volume6) <= 64 * np.finfo(float).eps * abs(contributions).sum():
            raise quality_error("Residual skin encloses no resolvable signed volume", volume=volume)
        sign = np.sign(volume6) * (-1 if nesting % 2 else 1)
        # Large, well-shaped facets have centers farther from CAD trim edges.
        # Sample different CAD faces first so a single seam cannot decide the vote.
        polygons = xyz[faces[indices]]
        edges = np.roll(polygons, -1, axis=1) - polygons
        area = np.linalg.norm(np.cross(edges[:, 0], -edges[:, -1]), axis=1)
        radius = area / np.maximum(np.linalg.norm(edges, axis=2).sum(axis=1), np.finfo(float).tiny)
        ranked = np.argsort(-radius, kind="stable")
        labels = surfaces[indices][ranked]
        _, first = np.unique(labels, return_index=True)
        first = np.sort(first)
        others = np.ones(len(ranked), dtype=bool)
        others[first] = False
        votes = []
        for k in np.r_[ranked[first], ranked[others]][:32]:
            vote = _cad_vote(model, volume, int(surfaces[indices[k]]), polygons[k], size)
            if vote:
                votes.append(vote)
            if len(votes) >= 5:
                break
        if votes and sign * sum(votes) < 0:
            raise quality_error("CAD material votes conflict with residual shell nesting", volume=volume)
        if sign < 0:
            faces[indices] = faces[indices, ::-1]
