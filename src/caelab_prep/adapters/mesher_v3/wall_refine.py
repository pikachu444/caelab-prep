"""Refine both CAD skins when an opposed, nonincident wall is under-resolved."""

import numpy as np

from .quality_audit import check_surface, quality_error


def _thin_pairs(points, inward, distances, faces, local_h, threshold):
    """Find the actual facet hit by each short native BVH ray."""
    tolerance = max(np.linalg.norm(np.ptp(points.reshape(-1, 3), axis=0)) * 1e-10,
                    np.abs(points).max() * np.finfo(float).eps * 64)
    lower, upper = points.min(1) - tolerance, points.max(1) + tolerance
    marked = set()
    probes = np.flatnonzero(distances < threshold * local_h[faces].min(1))
    if not len(probes):
        return np.empty(0, dtype=np.intp)
    # The chord already gives the hit position. Search the sorted facet
    # centers within one maximum half-width, then apply the full AABB test.
    axis = np.ptp(points.reshape(-1, 3), axis=0).argmax()
    centers = .5 * (lower[:, axis] + upper[:, axis])
    order = np.argsort(centers)
    centers = centers[order]
    reach = .5 * (upper[:, axis] - lower[:, axis]).max() + tolerance
    for i in probes:
        hit = points[i].mean(0) + distances[i] * inward[i]
        window = order[np.searchsorted(centers, hit[axis] - reach):
                       np.searchsorted(centers, hit[axis] + reach, side="right")]
        near = window[((lower[window] <= hit) & (hit <= upper[window])).all(1)]
        for j in near:
            if inward[i] @ inward[j] >= -.8 or np.intersect1d(faces[i], faces[j]).size:
                continue
            relative = hit - points[j]
            if abs(relative[0] @ inward[j]) > tolerance:
                continue
            edge = np.roll(points[j], -1, axis=0) - points[j]
            if np.all(np.cross(edge, relative) @ -inward[j] >= -tolerance * np.linalg.norm(edge, axis=1)):
                marked.update((i, j))
    return np.asarray(sorted(marked), dtype=np.intp)


def _split(xyz, faces, surface, marked, curve_edges, project):
    from .boundary_layer import _triangle_measure, _triangulate

    edges = np.stack((faces, np.roll(faces, -1, axis=1)), axis=2)
    edge, local = np.unique(np.sort(edges, axis=2).reshape(-1, 2), axis=0, return_inverse=True)
    local = local.reshape(-1, 3)
    length = np.linalg.norm(xyz[edge[:, 1]] - xyz[edge[:, 0]], axis=1)
    split = np.zeros(len(edge), dtype=bool)
    split[local[marked]] = True
    # Red-refine a transition if the shared midpoint would halve an already
    # acute corner. Its neighbors then receive the same edge split. A full
    # midpoint subdivision of a flat triangle retains all three angles.
    cos25 = np.cos(np.deg2rad(25.))
    while True:
        before = split.sum()
        counts = split[local].sum(1)
        for count in (1, 2):
            affected = np.flatnonzero(counts == count)
            if not len(affected):
                continue
            sides = local[affected]
            longest = sides[np.arange(len(sides)), length[sides].argmax(1)]
            split[longest] = True
        counts = split[local].sum(1)
        for count in (1, 2):
            rows = np.flatnonzero(counts == count)
            if not len(rows):
                continue
            mask = split[local[rows]]
            start = (mask if count == 1 else ~mask).argmax(1)
            slots = (start[:, None] + np.arange(3)) % 3
            a, b, c = xyz[np.take_along_axis(faces[rows], slots, axis=1)].transpose(1, 0, 2)
            if count == 1:
                u = (a + b) / 2
                choices = [((a, u, c), (u, b, c))]
            else:
                v, w = (b + c) / 2, (c + a) / 2
                choices = [((v, c, w), (a, b, v), (a, v, w)),
                           ((v, c, w), (a, b, w), (b, v, w))]
            worst = np.full(len(rows), np.inf)
            for choice in choices:
                scores = [_triangle_measure(np.stack(tri, axis=1))[0] for tri in choice]
                worst = np.minimum(worst, np.maximum.reduce(scores))
            split[local[rows[worst > cos25]]] = True
        if split.sum() == before:
            break

    chosen = np.flatnonzero(split)
    carrier = {}
    for side in range(3):
        for index, tag in zip(local[:, side], surface, strict=True):
            if not split[index]:
                continue
            ends = tuple(edge[index])
            entity = (1, curve_edges[ends]) if ends in curve_edges else (2, int(tag))
            if index in carrier and carrier[index] != entity:
                raise quality_error("No common CAD trim owns a split edge")
            carrier[index] = entity
    entities = np.asarray([carrier[e] for e in chosen])
    mid = xyz[edge[chosen]].mean(1)
    for dim, tag in np.unique(entities, axis=0):
        selected = (entities == (dim, tag)).all(1)
        mid[selected] = project(int(dim), int(tag), mid[selected])
    first = len(xyz)
    xyz = np.vstack((xyz, mid))
    new_id = np.full(len(edge), -1, dtype=np.intp)
    new_id[chosen] = first + np.arange(len(chosen))
    splits = {}
    for index in chosen:
        ends = tuple(edge[index])
        if ends in curve_edges:
            curve = curve_edges.pop(ends)
            node = new_id[index]
            curve_edges[(ends[0], node)] = curve
            curve_edges[(ends[1], node)] = curve
            splits[ends] = node

    counts = split[local].sum(1)
    updated, face_tags = [], []
    for count in range(4):
        rows = np.flatnonzero(counts == count)
        if not len(rows):
            continue
        nodes, offsets = faces[rows], local[rows]
        if count in (1, 2):
            # Rotate so edge zero is the unique split (one) or intact (two) edge.
            unique_edge = split[offsets] if count == 1 else ~split[offsets]
            rotation = (unique_edge.argmax(1)[:, None] + np.arange(3)) % 3
            nodes = np.take_along_axis(nodes, rotation, axis=1)
            offsets = np.take_along_axis(offsets, rotation, axis=1)
        a, b, c = nodes.T
        u, v, w = new_id[offsets].T
        if count == 0:
            children = [nodes]
        elif count == 1:
            children = [np.column_stack((a, u, c)), np.column_stack((u, b, c))]
        elif count == 2:
            rest = _triangulate(xyz, np.column_stack((a, b, v, w))).reshape(-1, 2, 3)
            children = [rest[:, 0], rest[:, 1], np.column_stack((v, c, w))]
        else:
            children = [np.column_stack(corners) for corners in
                        ((a, u, w), (u, b, v), (w, v, c), (u, v, w))]
        updated.extend(children)
        face_tags.extend([surface[rows]] * len(children))
    return xyz, np.vstack(updated), np.concatenate(face_tags), entities, splits


def refine_opposed_skin(gmsh, volume, node_tags, xyz, faces):
    """Resolve a measured thin ligament, retaining every original node and trim."""
    from .boundary_layer import _improve_triangles, _opposed_chords, _triangle_measure, _wall_direction

    local_h = _wall_direction(xyz, faces)[2]
    points, normals, chords = _opposed_chords(xyz, faces)
    if not len(_thin_pairs(points, normals, chords, faces, local_h, .65)):
        return node_tags, xyz, faces

    model = gmsh.model
    mesh = model.mesh
    old_faces, sense, curve_ids = {}, {}, set()
    entity_rows = []
    for _, face in model.getBoundary([(3, volume)], combined=False, oriented=False):
        ids, flat = mesh.getElementsByType(2, face)
        old_faces[face] = ids
        first = flat[:3]
        row = node_tags[faces[sum(len(a) for a in entity_rows)]]
        sense[face] = np.array_equal(row, first)
        if not sense[face] and not np.array_equal(row, first[::-1]):
            raise quality_error("Cannot recover the orientation of the original CAD triangle")
        entity_rows.append(np.full(len(ids), face))
        curve_ids.update(t for _, t in model.getBoundary([(2, face)], oriented=False))
    surface = np.concatenate(entity_rows)
    curves, curve_edges = {}, {}
    for curve in curve_ids:
        ids, flat = mesh.getElementsByType(1, curve)
        ends = np.searchsorted(node_tags, flat.reshape(-1, 2))
        if len(flat) and (ends.max() >= len(node_tags) or not np.array_equal(node_tags[ends].ravel(), flat)):
            raise quality_error("Cannot locate the original CAD trim on the wall")
        curves[curve] = (ids, ends)
        for edge in np.sort(ends, axis=1):
            curve_edges[tuple(edge)] = curve

    def project(dim, tag, samples):
        foot, _ = model.getClosestPoint(dim, tag, samples.ravel())
        foot = np.asarray(foot).reshape(-1, 3)
        if not np.isfinite(foot).all():
            raise quality_error("Could not project a refined wall node to CAD", entity=tag)
        param = model.getParametrization(dim, tag, foot.ravel())
        if model.isInside(dim, tag, param, parametric=True) != len(foot):
            raise quality_error("A refined wall node escaped its CAD trim", entity=tag)
        return foot

    carriers, splits = [], {}
    for _ in range(8):
        # Opposing columns can each use up to .32 of the true chord. Leave
        # enough room for the .65 local-size cavity after both advances.
        marked = _thin_pairs(points, normals, chords, faces, local_h, .65 / (1 - 2 * .32))
        if not len(marked):
            break
        xyz, faces, surface, new, split_edges = _split(xyz, faces, surface, marked, curve_edges, project)
        carriers.append(new)
        splits.update(split_edges)
        local_h = _wall_direction(xyz, faces)[2]
        points, normals, chords = _opposed_chords(xyz, faces)
    # A curve midpoint is projected to its exact CAD trim. Its projection
    # can change the best diagonal relative to the straight-edge prediction.
    # Recover these planar stars with boundary curves and feature edges fixed.
    acute = _triangle_measure(xyz[faces])[0] > np.cos(np.deg2rad(25.))
    changed = False
    for face in np.unique(surface[acute]):
        take = surface == face
        if np.count_nonzero(take) == len(old_faces[face]) or model.getType(2, int(face)) != "Plane":
            continue
        revised = _improve_triangles(xyz, faces[take], curve_edges)
        if not np.array_equal(faces[take], revised):
            faces[take] = revised
            changed = True
    if changed:
        local_h = _wall_direction(xyz, faces)[2]
        points, normals, chords = _opposed_chords(xyz, faces)
    if len(_thin_pairs(points, normals, chords, faces, local_h, .65)):
        raise quality_error("Opposed wall refinement did not resolve the measured ligament")
    check_surface(xyz, faces)
    changed_faces = {tag for tag, ids in old_faces.items() if np.count_nonzero(surface == tag) != len(ids)}
    for face in changed_faces:
        adjacent = model.getAdjacencies(2, face)[0]
        if any(int(v) != volume and len(mesh.getElementTypes(3, int(v))) for v in adjacent):
            raise quality_error("A refined interface requires a common swept-volume footprint", surface=face)
    new_entities = np.vstack(carriers)
    for curve in np.unique(new_entities[new_entities[:, 0] == 1, 1]):
        if set(model.getAdjacencies(1, int(curve))[0]) - old_faces.keys():
            raise quality_error("A refined trim requires a common neighboring surface footprint", curve=int(curve))

    new_tags = np.arange(mesh.getMaxNodeTag() + 1, mesh.getMaxNodeTag() + 1 + len(new_entities), dtype=np.uint64)
    all_tags = np.concatenate((node_tags, new_tags))
    coords = xyz[len(node_tags):]
    for dim, tag in np.unique(new_entities, axis=0):
        take = (new_entities == (dim, tag)).all(1)
        coord = coords[take].ravel()
        param = model.getParametrization(int(dim), int(tag), coord)
        mesh.addNodes(int(dim), int(tag), new_tags[take], coord, param)
    for curve, (ids, ends) in curves.items():
        changed = [i for i, edge in enumerate(ends) if tuple(sorted(edge)) in splits]
        if not changed:
            continue
        segments = []
        todo = [tuple(e) for e in ends[changed]]
        while todo:
            a, b = todo.pop()
            middle = splits.get(tuple(sorted((a, b))))
            if middle is None:
                segments.append((a, b))
            else:
                todo.extend(((a, middle), (middle, b)))
        mesh.removeElements(1, curve, ids[changed])
        mesh.addElementsByType(curve, 1, [], all_tags[np.asarray(segments)].ravel())
    for face in changed_faces:
        revised = faces[surface == face]
        mesh.removeElements(2, face, old_faces[face])
        mesh.addElementsByType(face, 2, [], all_tags[revised if sense[face] else revised[:, ::-1]].ravel())
    return all_tags, xyz, faces
