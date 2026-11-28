"""Coincident corners preserve each tied material's independent degrees of freedom."""

from itertools import combinations

import mesher_v3_fixtures as referee
import numpy as np
import pytest

from caelab_prep.application.mesher_v3 import generate_mesh_v3
from caelab_prep.cae_core.errors import PrepError


def _step(path, origins):
    with referee._sdk() as gmsh:
        gmsh.model.add("contacts")
        for origin in origins:
            gmsh.model.occ.addBox(*origin, 1, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))


@pytest.mark.parametrize("solver", ["calculix", "opencourant"])
def test_face_ring_requires_unsupported_junction(tmp_path, solver):
    path = tmp_path / "ring.step"
    _step(path, [(0, 0, 0), (1, 1, 0), (1, 0, 0), (0, 1, 0)])
    out = tmp_path / "output"
    with pytest.raises(PrepError) as rejected:
        generate_mesh_v3(path, out, 0.5, mode="tied", solver_target=solver)
    assert rejected.value.code == "unsupported_tie_junction"
    assert len(rejected.value.details["owners"]) == 4
    assert not list(out.rglob("*.msh"))


@pytest.mark.parametrize("order", [1, 2])
def test_star_keeps_independent_part_nodes(tmp_path, order):
    path = tmp_path / "star.step"
    # The central body is the last owner in the set served by three ties.
    # The fifth body touches those materials along edges and corners only.
    _step(path, [(1, 0, 0), (0, 1, 0), (0, 0, 1), (0, 0, 0), (1, 1, 1)])
    result = generate_mesh_v3(
        path, tmp_path / "mesh", 0.5, order=order, mode="tied", solver_target="calculix"
    )
    assert len(result.parts) == 5
    assert len(result.ties) == 3
    nodes = {b.part: set(map(int, b.nodes.ravel())) for b in result.blocks}
    assert all(a.isdisjoint(b) for a, b in combinations(nodes.values(), 2))
    common = result.node_tags[np.all(np.isclose(result.xyz, [1.0, 1.0, 1.0]), axis=1)]
    assert len(common) == 5
    secondary = [n for t in result.ties for n in t.slave_node_tags]
    assert len(set(secondary)) == len(secondary)
    assert len(set(secondary).intersection(common)) == 3
    origin_owner = {
        tuple(
            result.xyz[np.searchsorted(result.node_tags, list(tags))]
            .min(axis=0)
            .round(8)
        ): owner
        for owner, tags in nodes.items()
    }
    independent = origin_owner[(1.0, 1.0, 1.0)]
    hub = origin_owner[(0.0, 0.0, 0.0)]
    assert all(
        not nodes[independent].intersection(t.slave_node_tags) for t in result.ties
    )
    element_owner = {int(tag): b.part for b in result.blocks for tag in b.tags}
    assert {
        element_owner[tag] for t in result.ties for tag, _ in t.master_element_sides
    } == {hub}
