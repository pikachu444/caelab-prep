"""Improve incident surface triangles while retaining their original CAD carriers."""

import numpy as np

from .quality_audit import point_indices, point_table


def _grade(points):
    edges = np.roll(points, -1, axis=-2) - points
    length = np.linalg.norm(edges, axis=-1)
    unit = edges / np.maximum(length[..., None], np.finfo(float).tiny)
    worst_cosine = (-unit * np.roll(unit, 1, axis=-2)).sum(-1).max(-1)
    normals = np.cross(edges[..., 0, :], edges[..., 1, :])
    normals /= np.maximum(np.linalg.norm(normals, axis=-1, keepdims=True), np.finfo(float).tiny)
    return np.arccos(np.clip(worst_cosine, -1, 1)), normals


def _trials(model, dim, entity, xyz, step):
    parameter = model.getParametrization(dim, entity, xyz)
    jacobian = model.getDerivative(dim, entity, parameter).reshape(dim, 3)
    scales = np.array([.45, .23, .10, .035, .012])
    if dim == 1:
        speed = np.linalg.norm(jacobian)
        if speed <= np.finfo(float).tiny:
            return None
        change = np.r_[scales, -scales, 0.0][:, None] * step / speed
    else:
        _, r = np.linalg.qr(jacobian.T, mode='reduced')
        if abs(np.linalg.det(r)) <= np.finfo(float).eps * np.linalg.norm(jacobian)**2:
            return None
        angles = np.arange(12) * np.pi / 6
        directions = np.column_stack((np.cos(angles), np.sin(angles)))
        offsets = (scales[:, None, None] * directions).reshape(-1, 2)
        change = np.vstack((offsets * step, [0., 0.])) @ np.linalg.inv(r).T
    uv = parameter + change
    low, high = model.getParametrizationBounds(dim, entity)
    valid = ((uv >= low) & (uv <= high)).all(1)
    valid[-1] = True
    uv = uv[valid]
    sites = model.getValue(dim, entity, uv.ravel()).reshape(-1, 3)
    return sites, uv


def smooth_triangle_traces(gmsh, surfaces, fixed=()):
    model = gmsh.model
    mesh = model.mesh
    tags, xyz = point_table(gmsh)
    rows = [mesh.getElementsByType(2, face)[1].reshape(-1, 3) for face in surfaces]
    triangles = point_indices(tags, np.concatenate(rows))
    if not len(triangles):
        return
    quality, reference = _grade(xyz[triangles])
    if quality.min() >= np.deg2rad(25.0):
        return
    carrier = np.zeros((len(tags), 2), dtype=np.int64)
    for dim in (1, 2):
        for _, entity in model.getEntities(dim):
            nodes = mesh.getNodes(dim, entity, returnParametricCoord=False)[0]
            carrier[point_indices(tags, nodes)] = [dim, entity]
    if len(fixed):
        carrier[point_indices(tags, np.asarray(fixed))] = 0
    stars = [[] for _ in tags]
    for face, row in enumerate(triangles):
        for slot, node in enumerate(row):
            if carrier[node, 0]:
                stars[node].append((face, slot))
    target = np.deg2rad(26.)
    for _ in range(32):
        poor = np.flatnonzero(quality < target)
        seen = set()
        moved = False
        for face in poor[np.argsort(quality[poor])]:
            for node in triangles[face]:
                if node in seen or not stars[node]:
                    continue
                seen.add(node)
                dim, entity = carrier[node]
                faces, slots = np.asarray(stars[node]).T
                local = xyz[triangles[faces]]
                chord = np.linalg.norm((np.roll(local,-1,axis=1)-local), axis=2).min()
                candidates = _trials(model, dim, entity, xyz[node], chord)
                if candidates is None:
                    continue
                sites, uv = candidates
                points = np.broadcast_to(local, (len(sites), *local.shape)).copy()
                points[:, np.arange(len(faces)), slots] = sites[:, None]
                merit, normals = _grade(points)
                minimum = merit.min(1)
                score = minimum + .07*np.minimum(merit, target).mean(1)
                reverse = ((normals*reference[faces]).sum(-1) < .25).any(1)
                score[reverse | (minimum < minimum[-1]-1e-8)] = -np.inf
                for best in np.argsort(-score):
                    if score[best] <= score[-1] + 5e-6:
                        break
                    if model.isInside(dim, entity, uv[best], parametric=True):
                        xyz[node] = sites[best]
                        quality[faces] = merit[best]
                        mesh.setNode(int(tags[node]), sites[best], uv[best])
                        moved = True
                        break
        if not moved or quality.min() >= target:
            break
