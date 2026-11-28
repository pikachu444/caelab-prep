"""Geometry, topology, argument and thread contracts of the shared C library."""

from collections import Counter
from itertools import combinations
import os
import subprocess
import sys

import numpy as np
import pytest

from caelab_prep.adapters.mesher_v3 import kernel_bridge as kernel


def test_gauss_determinants_preserve_orientation_and_translation():
    points = np.asarray([[0, 0, 0], [2, 0, 0], [0, 3, 0], [0, 0, 4]]) + 2**35
    gradient = np.asarray([[-1, -1, -1], [1, 0, 0], [0, 1, 0], [0, 0, 1]])
    assert kernel.is_native_loaded()
    lo, hi = kernel.gauss_audit(points, [[0, 1, 2, 3], [0, 2, 1, 3]], [gradient])
    np.testing.assert_array_equal(lo, [24, -24])
    np.testing.assert_array_equal(hi, lo)


def test_bvh_ray_limits_and_clamped_wall_advance():
    points = np.array([[0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]])
    faces = [[0, 1, 2], [2, 3, 0]]
    origins = [[.5, .5, 0], [0, 0, 0], [2, 2, 0]]
    directions = [[0, 0, 9]] * 3
    hits = kernel.bvh_chords(points, faces, origins, directions, 1)
    np.testing.assert_array_equal(hits, [1, 1, np.inf])
    np.testing.assert_array_equal(kernel.bvh_chords(points, faces, origins, directions, 2, 1),
                                  np.full(3, np.inf))
    layer = kernel.bl_advance(origins, directions, [2., .125, 5.], hits, .5)
    np.testing.assert_array_equal(layer[:, 2], [.5, .125, 5.])


def test_quad_chart_minimizes_distortion_with_fixed_boundary():
    points = np.array([[x, y] for y in range(3) for x in range(3)], dtype=float)
    quads = [[i, i+1, i+4, i+3] for i in (0, 1, 3, 4)]
    points[4] = [.62, 1.24]
    smooth = kernel.quad_smooth(points, quads, [0]*9, 8)
    np.testing.assert_allclose(smooth[4], [1., 1.], atol=1e-8)
    outer = np.arange(9) != 4
    np.testing.assert_array_equal(smooth[outer], points[outer])
    np.testing.assert_array_equal(kernel.quad_smooth(points, quads, ~outer), points)


def _oriented(points, cells):
    result = np.array(cells)
    for row in result:
        a, b, c, d = points[row]
        if np.dot(b-a, np.cross(c-a, d-a)) < 0:
            row[0], row[1] = row[1], row[0]
    return result


def _skin(cells):
    counts = Counter(tuple(sorted(f)) for cell in cells for f in combinations(cell, 3))
    return {f for f, count in counts.items() if count == 1}


@pytest.mark.parametrize("start,finish", [(2, 3), (3, 2), (4, 4)])
def test_tet_flips_keep_oriented_volume_and_plc_boundary(start, finish):
    if start == 4:
        points = np.array([[1,0,0], [0,1,0], [-1,0,0], [0,-1,0], [0,0,2], [0,0,-2]])
        initial = [[4, 5, i, (i+1)%4] for i in range(4)]
    else:
        height = .25 if start == 2 else 2.
        points = np.array([[1,0,0], [-.5,.866,0], [-.5,-.866,0], [0,0,height], [0,0,-height]])
        initial = ([[0,1,2,3], [1,0,2,4]] if start == 2
                   else [[3,4,i,(i+1)%3] for i in range(3)])
    cells = _oriented(points, initial)
    xyz, flipped = kernel.tet_opt(points, cells, np.ones(len(points), dtype=bool), 1)
    assert len(flipped) == finish
    assert {tuple(sorted(t)) for t in cells} != {tuple(sorted(t)) for t in flipped}
    assert _skin(cells) == _skin(flipped)
    np.testing.assert_array_equal(xyz, points)
    volumes = np.linalg.det(xyz[flipped[:, 1:]] - xyz[flipped[:, :1]])
    assert (volumes > 0).all()
    assert sum(volumes) == pytest.approx(np.linalg.det(xyz[cells[:, 1:]] - xyz[cells[:, :1]]).sum())


def test_raw_status_rejects_invalid_arguments_before_access():
    f = kernel._library().cmv3_bl_advance
    p = np.zeros((1, 3))
    d = np.asarray([[0., 1., 0.]])
    step = np.ones(1)
    span = kernel._Buffer
    pbuf, dbuf = span(p.ctypes.data, 3), span(d.ctypes.data, 3)
    scalar = span(step.ctypes.data, 1)
    output = np.empty_like(p)
    dest = span(output.ctypes.data, 3)
    for bad, status in [(span(None, 3), 1), (span(None, 0), 2), (span(None, 2**64-1), 3)]:
        assert f(bad, dbuf, scalar, scalar, .5, dest) == status
    assert f(pbuf, dbuf, scalar, scalar, .5, span(output.ctypes.data, 2)) == 8
    assert f(pbuf, dbuf, scalar, scalar, float("nan"), dest) == 4
    assert f(pbuf, dbuf, scalar, scalar, 1.1, dest) == 6
    assert f(pbuf, pbuf, scalar, scalar, .5, dest) == 7
    with pytest.raises(kernel.KernelError) as caught:
        kernel.gauss_audit(p, [[-1, 0, 0, 0]], np.ones((1, 4, 3)))
    assert caught.value.status == 5
    with pytest.raises(kernel.KernelError) as caught:
        kernel.gauss_audit(p, [[1.2, 0, 0, 0]], np.ones((1, 4, 3)))
    assert caught.value.status == 5


def test_clamped_plc_surface_and_interior_minimax_smoothing():
    xyz = np.array([[0.,0.,0.], [1.,0.,0.], [0.,1.,0.], [0.,0.,1.], [.03,.03,.02]])
    cells = _oriented(xyz, [[*face, 4] for face in combinations(range(4), 3)])
    updated, result = kernel.tet_opt(xyz, cells, np.array([True]*4+[False]), 3)
    np.testing.assert_array_equal(updated[:4], xyz[:4])
    assert _skin(result) == _skin(cells)
    assert np.linalg.norm(updated[4]-xyz[4]) > .05


def test_kernel_parallel_chart_and_batch_are_reproducible():
    # Independent cells in one color run concurrently for this chart.
    program = """
import hashlib
import numpy as np
from caelab_prep.adapters.mesher_v3 import kernel_bridge as k
n = 35
xy = np.array([[x,y] for y in range(n) for x in range(n)], dtype=float)
quads = [[i,i+1,i+n+1,i+n] for i in range(n*(n-1)) if i%n < n-1]
xy[::7,0] += .15
smoothed = k.quad_smooth(xy, quads, np.zeros(len(xy), dtype=bool), 3)
xyz = np.c_[smoothed, np.ones(len(xy))]
dirs = np.tile([0.,0.,2.], (len(xy),1))
hits = k.bvh_chords(xyz, np.array(quads)[:,[0,1,2]], xyz-dirs, dirs, 3)
moved = k.bl_advance(xyz-dirs, dirs, np.ones(len(xy)), hits)
print(hashlib.sha256(smoothed.tobytes()+hits.tobytes()+moved.tobytes()).hexdigest())
"""
    fingerprints = []
    for threads in (1, 2, 4):
        env = dict(os.environ, OMP_NUM_THREADS=str(threads), OMP_DYNAMIC="FALSE")
        fingerprints.append(subprocess.check_output([sys.executable, "-c", program], env=env))
    assert len(set(fingerprints)) == 1
