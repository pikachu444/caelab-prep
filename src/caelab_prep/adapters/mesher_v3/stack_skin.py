"""Recover the original CAD entity classification for lifted column cells."""

from collections import defaultdict

import numpy as np

from caelab_prep.cae_core.errors import PrepError

from .axial_transition import refine_axial_rings
from .quality_audit import _FACE_CYCLES, _single_faces, check_surface


def _volume_skin(cell_table, volume):
    traces = defaultdict(list)
    for (v, kind), cells in cell_table.items():
        if v != volume:
            continue
        for side in _FACE_CYCLES[cells.shape[1]]:
            traces[len(side)].append(cells[:, side])
    return {n: _single_faces(np.concatenate(rows)) for n, rows in traces.items()}


def _inside_trim(model, surface, uv):
    """Group interior tests to amortize crossings of the Python/SDK boundary."""
    out = np.zeros(len(uv), dtype=bool)
    work = [(i, min(i + 128, len(uv))) for i in range(0, len(uv), 128)]
    while work:
        a, b = work.pop()
        found = model.isInside(2, surface, uv[a:b].ravel(), parametric=True)
        if found == b - a:
            out[a:b] = True
        elif found:
            mid = (a + b) // 2
            work.extend(((a, mid), (mid, b)))
    return out


def _support(model, xyz, rows, surfaces, h):
    selected = np.zeros(len(rows), dtype=np.int32)
    eps = 1e-7 * h
    p = xyz[rows - 1]
    lower, upper = p.min(axis=1), p.max(axis=1)
    for surface in surfaces:
        box = np.array(model.getBoundingBox(2, surface)).reshape(2, 3)
        ids = np.flatnonzero(
            (selected == 0)
            & ((lower >= box[0] - eps) & (upper <= box[1] + eps)).all(axis=1)
        )
        if not len(ids):
            continue
        if model.getType(2, surface) == "Plane":
            point = model.getValue(2, surface, [0.0, 0.0])
            normal = model.getNormal(surface, [0.0, 0.0])
            near = np.abs((p[ids] - point) @ normal).max(axis=1) < eps
            ids = ids[near]
            if not len(ids):
                continue
            uv = model.getParametrization(
                2, surface, p[ids].mean(axis=1).ravel()
            ).reshape(-1, 2)
        else:
            nodes, idx = np.unique(rows[ids], return_inverse=True)
            vertices = xyz[nodes - 1]
            projected, _ = model.getClosestPoint(2, surface, vertices.ravel())
            near = np.linalg.norm(projected.reshape(-1, 3) - vertices, axis=1) < eps
            ids = ids[near[idx.reshape(len(ids), -1)].all(axis=1)]
            if not len(ids):
                continue
            _, uv = model.getClosestPoint(2, surface, p[ids].mean(axis=1).ravel())
            uv = uv.reshape(-1, 2)
        selected[ids[_inside_trim(model, surface, uv)]] = surface
    if np.any(selected == 0):
        raise PrepError(
            "unmatched_stack_skin",
            "A column face has no original trimmed CAD support.",
            {"corners": xyz[rows[np.flatnonzero(selected == 0)[0]] - 1].tolist()},
        )
    return selected


def _classify_skin(model, xyz, cell_table, h):
    # Singletons are computed per solid, so physical contacts remain
    # classified on their original two-sided CAD face.
    by_surface = {}
    at_node = np.zeros((len(xyz), 2), dtype=np.int32)
    for vol in sorted({v for v, k in cell_table}):
        surfaces = [s for _, s in model.getBoundary([(3, vol)], oriented=False)]
        for (v, k), c in cell_table.items():
            if v == vol:
                at_node[c.ravel() - 1] = [3, vol]
        for width, rows in _volume_skin(cell_table, vol).items():
            selected = _support(model, xyz, rows, surfaces, h)
            for face in np.unique(selected):
                cells = rows[selected == face]
                key = (int(face), width)
                if key in by_surface:
                    expected = {tuple(sorted(c)) for c in by_surface[key]}
                    if expected != {tuple(sorted(c)) for c in cells}:
                        raise PrepError(
                            "unmatched_stack_skin",
                            "Opposing contact footprints disagree.",
                        )
                else:
                    by_surface[key] = cells
    return by_surface, at_node


def _project_contacts(model, xyz, by_surface, tolerance):
    """Put shared nodes on their original CAD planes before creating tie traces."""
    nodes_by_face = {}
    planes = {}
    for (face, _width), rows in by_surface.items():
        if len(model.getAdjacencies(2, face)[0]) < 2 or model.getType(2, face) != "Plane":
            continue
        origin = model.getValue(2, face, [0.0, 0.0])
        normal = model.getNormal(face, [0.0, 0.0])
        ids = np.unique(rows) - 1
        if face in nodes_by_face:
            ids = np.union1d(ids, nodes_by_face[face])
        nodes_by_face[face] = ids
        planes[face] = (origin, normal)

    # A node at a line or corner must satisfy every incident contact plane.
    # Project each group in one solve, preserving its tangential coordinates.
    incidence = defaultdict(list)
    for face, ids in nodes_by_face.items():
        for node in ids:
            incidence[node].append(face)
    groups = defaultdict(list)
    for node, faces in incidence.items():
        groups[tuple(sorted(faces))].append(node)
    for faces, ids in groups.items():
        origins = np.stack([planes[face][0] for face in faces])
        normals = np.stack([planes[face][1] for face in faces])
        offsets = np.einsum("nfd,fd->nf", xyz[ids, None] - origins, normals)
        correction = offsets @ np.linalg.pinv(normals, rcond=np.sqrt(np.finfo(float).eps)).T
        if np.linalg.norm(correction, axis=1).max() > tolerance:
            raise PrepError("unmatched_stack_skin", "A tie contact lies outside its CAD plane tolerance.")
        xyz[ids] -= correction


def publish_stack(gmsh, xyz, cell_table, h, axis, *, tied=False):
    model, sdk = gmsh.model, gmsh.model.mesh
    by_surface, at_node = _classify_skin(model, xyz, cell_table, h)
    curved = (rows for (s, width), rows in by_surface.items()
              if width == 4 and model.getType(2, s) == "Cylinder")
    refined = refine_axial_rings(xyz, cell_table, curved, axis)
    if refined is not None:
        xyz, cell_table = refined
        by_surface, at_node = _classify_skin(model, xyz, cell_table, h)
    if tied:
        _project_contacts(model, xyz, by_surface, gmsh.option.getNumber("Geometry.Tolerance"))
    for (s, width), rows in by_surface.items():
        # Evaluate the true lifted skin, including inclined faces and both
        # sides of an original part contact, before adding any solid elements.
        check_surface(xyz, rows - 1)
        at_node[rows.ravel() - 1] = [2, s]
    curves = defaultdict(set)
    eps = 1e-7 * h
    for s in sorted({f for f, w in by_surface}):
        traces = []
        for (f, w), rows in by_surface.items():
            if s == f:
                traces.append(
                    np.stack((rows, np.roll(rows, -1, axis=1)), axis=2).reshape(-1, 2)
                )
        pairs = np.unique(np.sort(np.concatenate(traces), axis=1), axis=0)
        nodes, idx = np.unique(pairs, return_inverse=True)
        p = xyz[nodes - 1]
        # Lines on the periodic seam can be interior to the cylindrical chart.
        for _, curve in model.getBoundary([(2, s)], oriented=False, combined=False):
            box = np.array(model.getBoundingBox(1, curve)).reshape(2, 3)
            possible = ((p >= box[0] - eps) & (p <= box[1] + eps)).all(axis=1)
            if not possible.any():
                continue
            q, params = model.getClosestPoint(1, curve, p[possible].ravel())
            good = np.zeros(len(nodes), bool)
            lo, hi = model.getParametrizationBounds(1, curve)
            good[possible] = (
                (np.linalg.norm(q.reshape(-1, 3) - p[possible], axis=1) < eps)
                & (params >= lo[0] - eps)
                & (params <= hi[0] + eps)
            )
            curves[curve].update(
                map(tuple, pairs[good[idx.reshape(-1, 2)].all(axis=1)])
            )
    for c, edges in curves.items():
        if edges:
            at_node[np.asarray(list(edges)).ravel() - 1] = [1, c]
    vertices = {}
    edge_nodes = np.flatnonzero(at_node[:, 0] == 1)
    curve_xyz = xyz[edge_nodes]
    for _, v in model.getEntities(0):
        at = np.flatnonzero(
            np.linalg.norm(curve_xyz - model.getValue(0, v, []), axis=1) <= eps
        )
        if len(at) == 1:
            vertices[v] = edge_nodes[at[0]] + 1
            at_node[edge_nodes[at]] = [0, v]
    order = np.lexsort((at_node[:, 1], at_node[:, 0]))
    cuts = np.flatnonzero((at_node[order[1:]] != at_node[order[:-1]]).any(axis=1)) + 1
    for ids in np.split(order, cuts):
        dim, tag = at_node[ids[0]]
        p = xyz[ids].ravel()
        params = model.getParametrization(dim, tag, p) if dim in (1, 2) else []
        sdk.addNodes(int(dim), int(tag), ids + 1, p, params)
    for v, nid in vertices.items():
        sdk.addElementsByType(v, 15, [], [nid])
    for c, edges in curves.items():
        if edges:
            sdk.addElementsByType(c, 1, [], np.asarray(sorted(edges)).ravel())
    for (s, w), rows in by_surface.items():
        sdk.addElementsByType(s, 3 if w == 4 else 2, [], rows.ravel())
    for (v, k), rows in sorted(cell_table.items()):
        sdk.addElementsByType(v, k, [], rows.ravel())
