"""Independent topology and numerical checks for our shell morph profiles.

These tests validate the declared local implementation. They do not establish
numerical equivalence with BeidPrep's protected implementation.
"""
from copy import deepcopy
import math

import pytest

from caelab_prep.cae_core.morph import (
    MorphError,
    ShellFace,
    profile_weight,
    shell_morph_field,
)


def strip(width=7, *, part="plate", source="source", spacing=1.0):
    """A two-row quad strip with source-qualified, non-coordinate node IDs."""
    def key(x, y):
        return source, 2 * x + y + 1

    points = {key(x, y): (spacing * x, spacing * y, 0.0)
              for x in range(width + 1) for y in (0, 1)}
    faces = [ShellFace(part, (key(x, 0), key(x + 1, 0),
                              key(x + 1, 1), key(x, 1)))
             for x in range(width)]
    return points, faces, key


def morph(points, faces, seeds, **options):
    return shell_morph_field(points, faces, seeds, (0.0, 0.0, 0.25), **options)


def test_ring_layers_count_whole_elements_and_stop_exactly_at_requested_ring():
    points, faces, node = strip()
    seed = node(0, 0)
    first = morph(points, faces, [seed], rings=1)
    assert dict(first.positions) == {seed: (0.0, 0.0, 0.25)}
    # The diagonally opposite node shares the first quad: one element layer.
    assert first.distances[node(1, 1)] == 1.0
    assert first.weights[node(1, 1)] == 0.0

    five = morph(points, faces, [seed], rings=5)
    assert five.weights[seed] == 1.0
    for layer in range(1, 5):
        assert five.distances[node(layer, 0)] == layer
        assert 0.0 < five.weights[node(layer, 0)] < 1.0
        assert node(layer, 0) in five.positions
    assert five.distances[node(5, 0)] == 5.0
    assert five.weights[node(5, 0)] == 0.0
    assert node(5, 0) not in five.positions
    assert node(6, 0) not in five.weights


@pytest.mark.parametrize("shape", ["dome", "cone"])
def test_profiles_have_exact_endpoints_and_decrease_with_distance_and_fade(shape):
    assert profile_weight(0.0, fade=1.25, shape=shape) == 1.0
    assert profile_weight(1.0, fade=1.25, shape=shape) == 0.0
    assert profile_weight(2.0, fade=1.25, shape=shape) == 0.0
    samples = [profile_weight(t, fade=1.25, shape=shape)
               for t in (0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0)]
    assert all(left > right for left, right in zip(samples, samples[1:]))
    for t in (0.1, 0.5, 0.9):
        assert 0.0 < profile_weight(t, fade=10.0, shape=shape) < profile_weight(t, fade=1.25, shape=shape) < 1.0


def test_profiles_match_independently_selected_midpoint_values():
    assert profile_weight(0.5, fade=2.0, shape="dome") == 0.25
    assert profile_weight(0.5, fade=2.0, shape="cone") == pytest.approx(0.5 / math.e)


@pytest.mark.parametrize("shape", ["dome", "cone"])
def test_multiple_seeds_take_nearest_influence_without_adding_translations(shape):
    points, faces, node = strip(width=6)
    seeds = [node(0, 0), node(6, 0)]
    options = {"rings": 5, "shape": shape}
    left = morph(points, faces, seeds[:1], **options)
    right = morph(points, faces, seeds[1:], **options)
    both = morph(points, faces, seeds, **options)
    reversed_seeds = morph(points, faces, seeds[::-1], **options)
    assert dict(both.weights) == dict(reversed_seeds.weights)
    assert dict(both.positions) == dict(reversed_seeds.positions)
    for ref in both.weights:
        assert both.weights[ref] == max(left.weights.get(ref, 0.0), right.weights.get(ref, 0.0))
    for seed in seeds:
        assert both.positions[seed][2] == 0.25
    center = node(3, 0)
    assert both.distances[center] == 3.0
    assert both.positions[center][2] == pytest.approx(left.positions[center][2])


def test_physical_distance_follows_perimeter_not_quad_diagonal_and_ignores_rings():
    points = {"a": (0.0, 0.0, 0.0), "b": (2.0, 0.0, 0.0),
              "c": (2.0, 1.0, 0.0), "d": (0.0, 1.0, 0.0)}
    faces = [ShellFace("plate", ("a", "b", "c", "d"))]
    narrow = morph(points, faces, ["a"], measured_by="distance", radius=4.0, rings=1)
    wide = morph(points, faces, ["a"], measured_by="distance", radius=4.0, rings=30)
    assert dict(narrow.distances) == {"a": 0.0, "b": 2.0, "d": 1.0, "c": 3.0}
    assert dict(narrow.weights) == dict(wide.weights)
    assert dict(narrow.positions) == dict(wide.positions)

    boundary = morph(points, faces, ["a"], measured_by="distance", radius=3.0)
    assert boundary.weights["c"] == 0.0
    assert "c" not in boundary.positions
    assert "b" in boundary.positions


def test_shortest_path_chooses_nearer_of_multiple_seeds_for_distance_mode():
    points, faces, node = strip(width=6)
    field = morph(points, faces, [node(0, 0), node(6, 0)], measured_by="distance", radius=5.0)
    assert field.distances[node(4, 0)] == 2.0
    assert field.distances[node(3, 0)] == 3.0
    assert field.distances[node(3, 1)] == 4.0


@pytest.mark.parametrize("measured_by", ["rings", "distance"])
def test_disconnected_coincident_mesh_with_same_local_ids_stays_unchanged(measured_by):
    points_a, faces_a, a = strip(width=2, source="a")
    points_b, faces_b, b = strip(width=2, source="b")
    # The two disconnected copies even have the same part key and coordinates.
    field = morph({**points_a, **points_b}, [*faces_a, *faces_b], [a(0, 0)],
                  measured_by=measured_by, radius=10.0)
    assert field.positions
    assert not set(field.positions).intersection(points_b)
    assert b(0, 0) not in field.distances


@pytest.mark.parametrize("measured_by", ["rings", "distance"])
def test_nodes_shared_between_parts_are_fixed_and_block_propagation(measured_by):
    points = {1: (0., 0., 0.), 2: (1., 0., 0.), 3: (1., 1., 0.),
              4: (0., 1., 0.), 5: (2., 0., 0.), 6: (2., 1., 0.)}
    faces = [ShellFace("left", (1, 2, 3, 4)), ShellFace("right", (2, 5, 6, 3))]
    field = morph(points, faces, [1], rings=30, measured_by=measured_by, radius=100.0)
    assert field.fixed_nodes == frozenset({2, 3})
    assert set(field.positions) == {1, 4}
    assert not {2, 3, 5, 6}.intersection(field.distances)
    with pytest.raises(MorphError) as error:
        morph(points, faces, [2], measured_by=measured_by, radius=100.0)
    assert error.value.code == "fixed_morph_seed"


@pytest.mark.parametrize("measured_by", ["rings", "distance"])
def test_explicit_fixed_bridge_stops_a_same_part_field(measured_by):
    points = {"a": (0., 0., 0.), "b": (0., 1., 0.), "bridge": (1., 0., 0.),
              "c": (2., 0., 0.), "d": (2., 1., 0.)}
    faces = [ShellFace("plate", ("a", "bridge", "b")),
             ShellFace("plate", ("bridge", "c", "d"))]
    field = morph(points, faces, ["a"], fixed_nodes=["bridge"], measured_by=measured_by, radius=100.0)
    assert field.fixed_nodes == frozenset({"bridge"})
    assert set(field.positions) == {"a", "b"}
    assert "bridge" not in field.distances and "c" not in field.distances


@pytest.mark.parametrize("measured_by", ["rings", "distance"])
def test_scaling_all_lengths_preserves_weights_and_scales_the_result(measured_by):
    points, faces, node = strip(width=5)
    delta = (0.125, -0.25, 0.5)
    options = {"measured_by": measured_by, "radius": 3.5, "rings": 4, "shape": "cone"}
    original = shell_morph_field(points, faces, [node(0, 0)], delta, **options)
    scale = 1000.0
    scaled_points = {ref: tuple(scale * value for value in xyz) for ref, xyz in points.items()}
    scaled = shell_morph_field(scaled_points, faces, [node(0, 0)],
                               tuple(scale * value for value in delta),
                               **{**options, "radius": options["radius"] * scale})
    assert dict(original.weights) == pytest.approx(dict(scaled.weights))
    assert set(original.positions) == set(scaled.positions)
    for ref, xyz in original.positions.items():
        assert scaled.positions[ref] == pytest.approx(tuple(scale * value for value in xyz))


@pytest.mark.parametrize("options,code", [
    ({"rings": 0}, "invalid_morph_rings"),
    ({"rings": 31}, "invalid_morph_rings"),
    ({"rings": True}, "invalid_morph_rings"),
    ({"rings": 2.0}, "invalid_morph_rings"),
    ({"fade": 1.0}, "invalid_morph_fade"),
    ({"fade": 10.1}, "invalid_morph_fade"),
    ({"fade": math.inf}, "invalid_morph_fade"),
    ({"fade": math.nan}, "invalid_morph_fade"),
    ({"fade": True}, "invalid_morph_fade"),
    ({"shape": "unknown"}, "invalid_morph_profile"),
    ({"measured_by": "euclidean"}, "invalid_morph_profile"),
    ({"measured_by": "distance"}, "invalid_morph_radius"),
    ({"measured_by": "distance", "radius": 0}, "invalid_morph_radius"),
    ({"measured_by": "distance", "radius": -1}, "invalid_morph_radius"),
    ({"measured_by": "distance", "radius": math.nan}, "invalid_morph_radius"),
    ({"measured_by": "distance", "radius": math.inf}, "invalid_morph_radius"),
    ({"measured_by": "distance", "radius": True}, "invalid_morph_radius"),
])
def test_invalid_options_are_rejected_without_mutating_input(options, code):
    points, faces, node = strip(width=1)
    before = deepcopy(points), deepcopy(faces)
    with pytest.raises(MorphError) as error:
        morph(points, faces, [node(0, 0)], **options)
    assert error.value.code == code
    assert (points, faces) == before


@pytest.mark.parametrize("seeds,code", [
    ([], "invalid_morph_seeds"),
    ([1, 1], "invalid_morph_seeds"),
    ([99], "invalid_morph_seeds"),
    (None, "invalid_morph_seeds"),
    ([4], "unsupported_morph_seed"),
])
def test_invalid_or_isolated_seeds_are_rejected(seeds, code):
    points = {1: (0., 0., 0.), 2: (1., 0., 0.), 3: (0., 1., 0.), 4: (0., 0., 1.)}
    with pytest.raises(MorphError) as error:
        morph(points, [ShellFace("plate", (1, 2, 3))], seeds)
    assert error.value.code == code


@pytest.mark.parametrize("xyz", [(0., 0.), (0., math.nan, 0.), (0., math.inf, 0.), (False, 0., 0.)])
def test_invalid_coordinates_and_displacement_are_rejected(xyz):
    valid = {1: (0., 0., 0.), 2: (1., 0., 0.), 3: (0., 1., 0.)}
    faces = [ShellFace("plate", (1, 2, 3))]
    with pytest.raises(MorphError) as error:
        morph({**valid, 1: xyz}, faces, [2])
    assert error.value.code == "invalid_morph_coordinate"
    with pytest.raises(MorphError) as error:
        shell_morph_field(valid, faces, [1], xyz)
    assert error.value.code == "invalid_morph_coordinate"


@pytest.mark.parametrize("faces", [
    [ShellFace("plate", (1, 2))],
    [ShellFace("plate", (1, 2, 2))],
    [ShellFace("plate", (1, 2, 99))],
    [object()],
])
def test_malformed_faces_are_rejected(faces):
    points = {1: (0., 0., 0.), 2: (1., 0., 0.), 3: (0., 1., 0.)}
    with pytest.raises(MorphError) as error:
        morph(points, faces, [1])
    assert error.value.code == "invalid_morph_topology"


def test_unknown_fixed_boundary_zero_displacement_and_collapsed_distance_edge_are_rejected():
    points = {1: (0., 0., 0.), 2: (1., 0., 0.), 3: (0., 1., 0.)}
    faces = [ShellFace("plate", (1, 2, 3))]
    with pytest.raises(MorphError) as error:
        morph(points, faces, [1], fixed_nodes=[99])
    assert error.value.code == "invalid_morph_topology"
    with pytest.raises(MorphError) as error:
        shell_morph_field(points, faces, [1], (0., 0., 0.))
    assert error.value.code == "no_change"
    with pytest.raises(MorphError) as error:
        morph({**points, 2: points[1]}, faces, [1], measured_by="distance", radius=2.0)
    assert error.value.code == "invalid_morph_topology"


def test_inputs_and_returned_field_are_immutable_across_a_successful_call():
    points, faces, node = strip(width=3)
    seeds = [node(0, 0)]
    before = deepcopy((points, faces, seeds))
    result = morph(points, faces, seeds)
    assert (points, faces, seeds) == before
    for mapping in (result.positions, result.weights, result.distances):
        with pytest.raises(TypeError):
            mapping[node(0, 0)] = None
