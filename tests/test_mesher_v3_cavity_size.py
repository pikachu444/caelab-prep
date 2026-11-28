import numpy as np

from caelab_prep.adapters.mesher_v3.tet_fill import _cavity_size


def test_cavity_size_matches_distance_cones_across_bins_and_rigid_frames():
    # Two separated triangular wall patches set different local length scales.
    points = np.array(
        [
            [0.0, 0.0, 0.0],
            [0.2, 0.0, 0.0],
            [0.0, 0.4, 0.0],
            [9.9, 0.0, 0.0],
            [10.7, 0.0, 0.0],
            [9.9, 1.0, 0.0],
        ]
    )
    triangles = np.array([[0, 1, 2], [3, 4, 5]])
    probes = np.array(
        [[0.1, -0.2, 0.1], [4.99, 0.0, 0.0], [5.01, 0.0, 0.0], [10.01, -0.3, 0.2], [20.0, 0.0, 0.0]]
    )
    lengths = np.array([0.2, 0.2, 0.4, 0.8, 0.8, 1.0])
    expected = np.minimum(1.0, (lengths + np.linalg.norm(probes[:, None] - points, axis=2) / 5).min(axis=1))
    angle = 0.73
    cs, sn = np.cos(angle), np.sin(angle)
    rotate = np.array([[cs, -sn, 0.0], [sn, cs, 0.0], [0.0, 0.0, 1.0]])
    for rotation, shift in ((np.eye(3), np.zeros(3)), (rotate, np.array([3.0, -6.0, 0.7]))):
        minimum, field = _cavity_size(points @ rotation + shift, triangles, 1.0)
        np.testing.assert_allclose(minimum, 0.2)
        actual = [field(3, 1, *p, 1.0) for p in probes @ rotation + shift]
        np.testing.assert_allclose(actual, expected)

    assert _cavity_size(points, triangles, 0.1) == (0.1, None)
