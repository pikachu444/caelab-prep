"""Coplanar quad master patches and independent, closed triangle slave skins."""

from dataclasses import dataclass
import numpy as np

from caelab_prep.cae_core.errors import PrepError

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

    Each quad contributes a scalar oriented tetrahedral volume.
    The Newton step minimizes motion relative to each column's allowable
    displacement. Each backtracked trial stays within its original wall budget.
    """
    original = np.asarray(nodes, dtype=float)
    points = original.copy()
    limits = np.broadcast_to(np.asarray(motion_limit, dtype=float), (len(points),))
    if np.any(limits < 0) or not np.isfinite(limits).all():
        raise quality_error("Invalid tie master displacement budget")
    mobility = (limits / max(float(limits.max()), np.finfo(float).tiny)) ** 2
    indices = quads.ravel()
    for _ in range(32):
        residual, jac = _plane_constraints(points, quads)
        if np.abs(residual).max() <= 8e-13:
            return points

        def transpose(dual):
            values = (jac * dual[:, None, None]).reshape(-1, 3)
            return np.stack([np.bincount(indices, values[:, j], minlength=len(points))
                             for j in range(3)], axis=1) * mobility[:, None]

        diagonal = ((jac * jac).sum(2) * mobility[quads]).sum(1)
        if np.any((diagonal == 0) & (np.abs(residual) > 8e-13)):
            break
        diagonal = np.where(diagonal > 0, diagonal, 1.)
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
        for backtrack in range(12):
            displacement = (points - original) + (0.5 ** backtrack) * delta
            distance = np.linalg.norm(displacement, axis=1)
            # An exhausted thin column can stop locally while adjacent columns
            # continue flattening their shared patch.
            scale = np.ones_like(distance)
            outside = distance > limits
            scale[outside] = limits[outside] / distance[outside]
            trial = original + scale[:, None] * displacement
            try:
                candidate, _ = _plane_constraints(trial, quads)
            except PrepError:
                continue
            warp = np.max(np.abs(candidate))
            if warp <= 8e-13:
                return trial
            if warp < np.max(np.abs(residual)):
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


def _junction_roles(surfaces):
    """Orient complete CAD faces so each independent secondary node has one primary."""
    from collections import defaultdict

    incident = defaultdict(list)
    neighbors = defaultdict(set)
    required = defaultdict(set)
    for face, (owners, rows) in surfaces.items():
        for node in np.unique(np.concatenate(rows)):
            incident[int(node)].append(face)

    for node, faces in incident.items():
        by_pair = defaultdict(list)
        for face in faces:
            by_pair[surfaces[face][0]].append(face)
        # Different CAD patches of a pair that share a node must agree on
        # the roles of those two copies, even at a fold between the patches.
        for patches in by_pair.values():
            neighbors[patches[0]].update(patches[1:])
            for patch in patches[1:]:
                neighbors[patch].add(patches[0])
        if len(by_pair) < 2:
            continue
        # The coincidence of isolated edges or points alone cannot introduce
        # a new bond. Connect only owners joined by an actual contact face.
        pending = set(by_pair)
        while pending:
            first = pending.pop()
            component = {first}
            owners = set(first)
            while joined := {pair for pair in pending if owners.intersection(pair)}:
                pending.difference_update(joined)
                component.update(joined)
                owners.update(owner for pair in joined for owner in pair)
            if len(component) == 1:
                continue
            # A secondary copy can have only one kinematic equation. With
            # independent nodes and no chains, a connected group must have
            # exactly one primary copy on all of its physical contact pairs.
            centers = set.intersection(*(set(pair) for pair in component))
            if len(centers) != 1:
                raise PrepError(
                    "unsupported_tie_junction",
                    "Coincident material nodes require a chained or redundant native tie",
                    {
                        "node": node,
                        "owners": sorted(owners),
                        "interfaces": sorted(component),
                    },
                )
            primary = centers.pop()
            for pair in component:
                for face in by_pair[pair]:
                    required[face].add(primary)

    roles = {}
    pending = set(surfaces)
    while pending:
        face = min(pending)
        connected = {face}
        search = [face]
        while search:
            more = neighbors[search.pop()] - connected
            connected.update(more)
            search.extend(more)
        pending.difference_update(connected)
        choices = {owner for patch in connected for owner in required[patch]}
        if len(choices) > 1:
            raise PrepError(
                "unsupported_tie_junction",
                "Connected contact faces require conflicting native primary nodes",
                {"faces": sorted(connected), "owners": sorted(choices)},
            )
        a, b = surfaces[face][0]
        primary = next(iter(choices), a)
        for patch in connected:
            roles[patch] = (a, b) if primary == a else (b, a)
    return roles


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
    surfaces = {}
    representative = {}
    at_node = defaultdict(set)
    # All actual solid nodes participate in ownership, including midsides and
    # parts that touch a face-contact junction only at an edge or a point.
    first_owner = np.full(len(tags), -1, dtype=np.int64)
    for volume, owner in owner_by_volume.items():
        representative.setdefault(owner, volume)
        tables = mesh.getElements(3, volume)[2]
        if not len(tables):
            continue
        occupied = np.unique(np.concatenate(tables))
        indices = point_indices(tags, occupied)
        seen = first_owner[indices]
        common = (seen != -1) & (seen != owner)
        for node, other in zip(occupied[common],seen[common],strict=True):
            at_node[int(node)].update((int(other),owner))
        first_owner[indices[seen == -1]] = owner
    for _, surface in model.getEntities(2):
        adjacent = model.getAdjacencies(2, surface)[0]
        owners = sorted({owner_by_volume[v] for v in adjacent if v in owner_by_volume})
        if len(owners) < 2:
            continue
        if len(owners) > 2:
            raise quality_error("Three materials share a complete interface face", surface=surface)
        contact_rows = []
        owner_set = set(owners)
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
                contact_rows.append(row)
                if any(not owner_set.issubset(at_node.get(int(n), ())) for n in row):
                    raise quality_error("Imprinted contact nodes are missing from adjacent solid elements")
        surfaces[surface] = tuple(owners),contact_rows
    roles = _junction_roles(surfaces)
    contacts = defaultdict(list)
    for surface, (_, rows) in surfaces.items():
        contacts[roles[surface]].extend(rows)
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
        members = {copies[slave].get(int(n), int(n)) for row in rows for n in row}
        if not members or not members.isdisjoint(assigned):
            raise quality_error("Material contact has missing or redundant secondary assignments")
        ties.append(TieSurface(tuple(sorted(members)), tuple(sorted(master_sides[pair]))))
        assigned.update(members)
    return tuple(ties)
