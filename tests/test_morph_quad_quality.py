"""Independent numerical checks for the opt-in shell morph surface policy.

These fixtures check geometry and the default edit contract. They do not assert
vendor algorithm equivalence, solver acceptance, or native GUI validation.
"""
import math

import pytest

from caelab_prep.application import mesh_edit_candidates as edits


RESOURCE = "00000000-0000-0000-0000-000000000001"
FLAT = ((0., 0., 0.), (1., 0., 0.), (1., 1., 0.), (0., 1., 0.))
MILD = ((0., 0., 0.), (1., 0., 0.), (1., 1., .1), (0., 1., 0.))


def snapshot(points, *, length_unit="mm"):
    owner = edits.Part(edits.Ref(RESOURCE, "part", "panel"), "panel", ("SHELL",), "/PART/1")
    nodes = tuple(edits.Node(edits.Ref(RESOURCE, "node", index), tuple(point))
                  for index, point in enumerate(points, 1))
    cell = edits.Cell(edits.Ref(RESOURCE, "element", 1), "SHELL",
                      tuple(node.ref for node in nodes), owner.ref, "/SHELL/1")
    stamp = edits.SnapshotStamp("00000000-0000-0000-0000-000000000002", 0,
        "00000000-0000-0000-0000-000000000003", (edits.ResourceStamp(RESOURCE, "initial", 0),))
    return edits.MeshSnapshot(stamp, length_unit, nodes, (cell,), (owner,),
                               dependency_closure_complete=True)


def quality(points):
    base = snapshot(points)
    return edits._quality(base.cells[0], base._nodes.__getitem__, allow_warped_quads=True)


def test_mild_warp_requires_explicit_policy_and_leaves_base_unchanged():
    base = snapshot(FLAT)
    digest = base.digest
    updates = {base.nodes[2].ref: MILD[2]}
    with pytest.raises(edits.MeshEditError) as error:
        edits.move_nodes(base, updates, length_unit="mm")
    assert error.value.code == "mesh_quality"
    result = edits.move_nodes(base, updates, length_unit="mm", allow_warped_quads=True)
    assert result.quality_after[0].problems == ()
    assert result.quality_after[0].metric == "quad_min_projected_scaled_jacobian"
    assert result.node_updates[0].xyz == MILD[2]
    assert base.digest == digest and tuple(node.xyz for node in base.nodes) == FLAT


def test_lifted_unit_quad_matches_analytic_projected_area_and_corner_quality():
    result = quality(MILD)
    # The oriented area vector of this polygon is (-h/2, -h/2, 1).
    expected_area = math.sqrt(1 + .1 ** 2 / 2)
    assert result.problems == ()
    assert result.signed_measure == pytest.approx(expected_area)
    assert result.value == pytest.approx(1 / expected_area)


@pytest.mark.parametrize("height,accepted", [(.2, True), (.21, False)])
def test_saddle_crosses_documented_corner_normal_angle_limit(height, accepted):
    points = ((0., 0., height), (1., 0., -height),
              (1., 1., height), (0., 1., -height))
    result = quality(points)
    # The center normal is vertical; a corner tilts atan(2*sqrt(2)*h).
    angle = math.degrees(math.atan(2 * math.sqrt(2) * height))
    assert (angle < 30) == accepted
    assert ("excessive_quad_warpage" not in result.problems) == accepted
    assert result.value == pytest.approx(1 / (1 + 4 * height ** 2))
    assert result.signed_measure == pytest.approx(1.)


@pytest.mark.parametrize("points", [
    ((0., 0., 0.), (1., 1., 0.), (1., 0., 0.), (0., 1., 0.)),  # Bow tie.
    ((0., 0., 0.), (1., 0., 0.), (.2, .2, 0.), (0., 1., 0.)),  # Concavity.
    ((0., 0., 0.), (1., 0., 0.), (1., 0., 0.), (0., 1., 0.)),  # Distinct IDs, coincident coordinates.
    ((0., 0., 0.), (1., 0., 0.), (2., 0., 0.), (3., 0., 0.)),  # Collinear.
    ((0., 0., 0.), (1., 0., 0.), (1., 1e-14, 0.), (0., 1e-14, 0.)),
])
def test_folded_concave_and_degenerate_quads_remain_rejected(points):
    assert "inverted_or_degenerate" in quality(points).problems
    base = snapshot(FLAT)
    updates = {node.ref: point for node, point in zip(base.nodes, points)}
    with pytest.raises(edits.MeshEditError):
        edits.move_nodes(base, updates, length_unit="mm", allow_warped_quads=True)


@pytest.mark.parametrize("factor", [1e-12, 1e-3, 1., 1e8])
def test_quality_is_scale_invariant_and_area_scales_quadratically(factor):
    original = quality(MILD)
    result = quality(tuple(tuple(factor * value for value in point) for point in MILD))
    assert result.problems == ()
    assert result.value == pytest.approx(original.value, rel=1e-12)
    assert result.signed_measure == pytest.approx(original.signed_measure * factor ** 2,
                                                 rel=1e-12, abs=0.)


def test_rigid_rotation_translation_and_cyclic_node_order_preserve_quality():
    a, b = .7, 1.1
    def transform(point):
        x, y, z = point
        u = math.sin(a) * x + math.cos(a) * y
        return (4 + math.cos(a) * x - math.sin(a) * y,
                -2 + math.cos(b) * u - math.sin(b) * z,
                5 + math.sin(b) * u + math.cos(b) * z)
    original = quality(MILD)
    rotated = tuple(transform(point) for point in MILD)
    for offset in range(4):
        result = quality(rotated[offset:] + rotated[:offset])
        assert result.problems == ()
        assert result.value == pytest.approx(original.value, rel=1e-12)
        assert result.signed_measure == pytest.approx(original.signed_measure, rel=1e-12)


def test_morph_policy_keeps_normal_reversal_and_native_unit_guards():
    base = snapshot(FLAT)
    reversed_positions = {node.ref: FLAT[-index % 4]
                          for index, node in enumerate(base.nodes)}
    with pytest.raises(edits.MeshEditError) as reversal:
        edits.move_nodes(base, reversed_positions, length_unit="mm", allow_warped_quads=True)
    assert reversal.value.code == "implicit_normal_reversal"
    with pytest.raises(edits.MeshEditError) as mismatch:
        edits.move_nodes(base, {base.nodes[2].ref: MILD[2]}, length_unit="m", allow_warped_quads=True)
    assert mismatch.value.code == "unit_mismatch"
