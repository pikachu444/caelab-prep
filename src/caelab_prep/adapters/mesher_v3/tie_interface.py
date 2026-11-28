"""Coplanar quad master patches and independent, closed triangle slave skins."""

from dataclasses import dataclass
import numpy as np

from .quality_audit import quality_error


def _plane_constraints(nodes, quads):
    a, b, c, d = np.moveaxis(nodes[quads], 1, 0)
    ab, ac, ad = b-a, c-a, d-a
    normal = np.cross(ab, ac)
    area = np.linalg.norm(normal, axis=1)
    length = np.maximum.reduce([np.linalg.norm(e, axis=1) for e in (ab, c-b, d-c, ad)])
    if np.any(area <= np.finfo(float).eps * length**2):
        raise quality_error("Degenerate tie master")
    signed_volume = (normal * ad).sum(1)
    db, dc = np.cross(ac, ad), np.cross(ad, ab)
    gradient = np.stack((-db-dc-normal, db, dc, normal), axis=1)
    scale = area * length
    return signed_volume / scale, gradient / scale[:, None, None]


def planarize(nodes, quads, motion_limit):
    """Project the shared vertices onto the simultaneous volume constraints.

    Each quad contributes a scalar oriented tetrahedral volume. The
    minimum-norm Newton correction solves J Jᵀ u = -v without a dense matrix.
    """
    original = np.asarray(nodes, dtype=float)
    points = original.copy()
    for _ in range(16):
        residual, jac = _plane_constraints(points, quads)
        if np.abs(residual).max() <= 8e-13:
            return points
        indices = quads.ravel()

        def transpose(dual):
            values = (jac * dual[:, None, None]).reshape(-1, 3)
            return np.stack([np.bincount(indices, values[:, j], minlength=len(points))
                             for j in range(3)], axis=1)

        diagonal = (jac * jac).sum((1, 2))
        error = -residual.copy()
        dual = np.zeros_like(error)
        direction = error / diagonal
        rr = np.dot(error, direction)
        for _ in range(min(250, len(quads))):
            image = (jac * transpose(direction)[quads]).sum((1, 2))
            denom = np.dot(direction, image)
            if denom <= 0:
                break
            alpha = rr / denom
            dual += alpha * direction
            error -= alpha * image
            if np.abs(error).max() <= max(1e-14, np.abs(residual).max() * 1e-4):
                break
            preconditioned = error / diagonal
            next_rr = np.dot(error, preconditioned)
            direction = preconditioned + (next_rr / rr) * direction
            rr = next_rr
        delta = transpose(dual)
        for scale in (1., .5, .25, .125):
            trial = points + scale * delta
            if np.any(np.linalg.norm(trial-original, axis=1) > motion_limit):
                continue
            if np.abs(_plane_constraints(trial, quads)[0]).max() < np.abs(residual).max():
                points = trial
                break
        else:
            break
    raise quality_error("Cannot planarize tied cavity within wall displacement budget",
                        max_relative_warp=float(np.abs(_plane_constraints(points, quads)[0]).max()))


@dataclass(frozen=True)
class TieSkin:
    volume: int
    master_corners: np.ndarray
    slave_triangles: np.ndarray

    def resolve(self, gmsh):
        """Resolve CCX S1 owner IDs after Gmsh has replaced the linear elements."""
        from .native_export import TieSurface

        keys = {tuple(sorted(row)) for row in self.master_corners}
        slave_nodes = set(map(int, self.slave_triangles.ravel()))
        edges = {tuple(sorted((row[i], row[(i+1) % 3])))
                 for row in self.slave_triangles for i in range(3)}
        masters = []
        mesh = gmsh.model.mesh
        types, tags, nodes = mesh.getElements(3, self.volume)
        for kind, ids, table in zip(types, tags, nodes, strict=True):
            _, _, _, width, local, corners = mesh.getElementProperties(kind)
            cells = table.reshape(-1, width)
            if kind in (5, 17):
                for eid, row in zip(ids, cells, strict=True):
                    if tuple(sorted(row[:4])) in keys:
                        masters.append((int(eid), 1))
            if kind == 11:
                ref = np.asarray(local).reshape(-1, 3)
                for i in range(corners):
                    for j in range(i+1, corners):
                        mid = int(np.argmin(np.linalg.norm(ref - .5*(ref[i]+ref[j]), axis=1)))
                        for a, b, m in cells[:, [i, j, mid]]:
                            if tuple(sorted((a, b))) in edges:
                                slave_nodes.add(int(m))
        if len(masters) != len(keys):
            raise quality_error("Missing or duplicate owner on tied master skin")
        return TieSurface(tuple(sorted(slave_nodes)), tuple(sorted(masters)))


def detach_sweep_contact(gmsh, zones):
    """Separate a terminal sweep across its full planar internal footprint."""
    model = gmsh.model
    adjacency = {zone.volume: {} for zone in zones}
    for _, face in model.getEntities(2):
        adjacent = model.getAdjacencies(2, face)[0]
        if len(adjacent) == 2:
            a, b = map(int, adjacent)
            adjacency[a].setdefault(b, []).append(face)
            adjacency[b].setdefault(a, []).append(face)
    candidates = []
    for volume, neighbors in adjacency.items():
        if len(neighbors) != 1:
            continue
        faces = next(iter(neighbors.values()))
        if all(model.getType(2, surface) == "Plane" for surface in faces):
            area = sum(model.occ.getMass(2, surface) for surface in faces)
            candidates.append((area, model.occ.getMass(3, volume), volume))
    if not candidates:
        return ()
    *_, terminal = max(candidates)
    return detach_part_contacts(gmsh, {v: int(v == terminal) for v in adjacency})


def detach_part_contacts(gmsh, owner_by_volume):
    """Turn CAD-imprinted shared part faces into independent matched traces.

    The first owner of a shared node keeps its public ID. Each other part
    receives one copy across all its zones, including midsides. Connectivity
    away from material interfaces keeps its existing node numbering.
    """
    from collections import defaultdict
    from .native_export import TieSurface
    from .quality_audit import point_indices, point_table

    model = gmsh.model
    mesh = model.mesh
    tags, xyz = point_table(gmsh)
    contacts = defaultdict(list)
    at_node = defaultdict(set)
    representative = {}
    for _, surface in model.getEntities(2):
        adjacent = model.getAdjacencies(2, surface)[0]
        owners = sorted({owner_by_volume[v] for v in adjacent if v in owner_by_volume})
        if len(owners) < 2:
            continue
        if len(owners) > 2:
            raise quality_error("Three materials share a complete interface face", surface=surface)
        master, slave = owners
        for volume in adjacent:
            representative.setdefault(owner_by_volume[volume], int(volume))
        types, _, node_tables = mesh.getElements(2, surface)
        if not len(types) or any(kind not in (3, 16) for kind in types):
            raise quality_error("Tied material contact requires a complete quad trace", surface=surface)
        for kind, table in zip(types, node_tables, strict=True):
            width = mesh.getElementProperties(kind)[3]
            for row in np.asarray(table).reshape(-1, width):
                points = xyz[point_indices(tags, row)]
                normal = np.cross(points[1]-points[0], points[2]-points[0])
                length = np.linalg.norm(np.roll(points[:4], -1, axis=0) - points[:4], axis=1).max()
                if length <= 0 or np.linalg.norm(normal) == 0:
                    raise quality_error("Degenerate tied material contact", surface=surface)
                if np.max(np.abs((points-points[0]) @ normal)) > 1e-12 * length * np.linalg.norm(normal):
                    raise quality_error("Material interface is curved or warped", surface=surface)
                contacts[master, slave].append(row)
                for n in row:
                    at_node[int(n)].update(owners)
    if not contacts:
        return ()
    copies = defaultdict(dict)
    next_node = mesh.getMaxNodeTag() + 1
    for node, owners in sorted(at_node.items()):
        for owner in sorted(owners)[1:]:
            copies[owner][node] = next_node
            next_node += 1
    for owner, mapping in copies.items():
        coords = xyz[point_indices(tags, np.array(list(mapping), dtype=np.uint64))]
        mesh.addNodes(3, representative[owner], list(mapping.values()), coords.ravel())
    needed = defaultdict(dict)
    master_sides = defaultdict(list)
    for (master, slave), rows in contacts.items():
        for row in rows:
            key = tuple(sorted(int(n) for n in row[:4]))
            needed[master][key] = slave
    sides = ((0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
             (2, 3, 7, 6), (3, 0, 4, 7))
    for volume, owner in owner_by_volume.items():
        mapping = copies[owner]
        old_ids = np.array(sorted(mapping), dtype=np.uint64)
        new_ids = np.array([mapping[n] for n in old_ids], dtype=np.uint64)
        types, elements, tables = mesh.getElements(3, volume)
        for kind, ids, table in zip(types, elements, tables, strict=True):
            width = mesh.getElementProperties(kind)[3]
            cells = np.asarray(table).reshape(-1, width)
            if owner in needed and kind in (5, 17):
                for i, face in enumerate(sides, 1):
                    for eid, row in zip(ids, cells[:,face], strict=True):
                        slave = needed[owner].pop(tuple(sorted(row)), None)
                        if slave is not None:
                            master_sides[owner, slave].append((int(eid), i))
            if len(old_ids):
                positions = np.searchsorted(old_ids, cells).clip(max=len(old_ids)-1)
                changed = old_ids[positions] == cells
                affected = np.any(changed, axis=1)
                if np.any(affected):
                    modified = np.where(changed, new_ids[positions], cells)[affected]
                    mesh.removeElements(3, volume, ids[affected])
                    mesh.addElementsByType(volume, kind, ids[affected], modified.ravel())
    if any(needed.values()):
        raise quality_error("An imprinted material face has no master brick side")
    ties = []
    assigned = set()
    for pair, rows in sorted(contacts.items()):
        slave = pair[1]
        members = {copies[slave].get(int(n), int(n)) for row in rows for n in row} - assigned
        if not members:
            raise quality_error("Material contact has no independent secondary nodes")
        ties.append(TieSurface(tuple(sorted(members)), tuple(sorted(master_sides[pair]))))
        assigned.update(members)
    return tuple(ties)
