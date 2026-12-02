"""Checked NumPy bindings for the CAELab mesher C ABI v1."""

import ctypes as ct
from functools import lru_cache
import operator
from pathlib import Path
import sys

import numpy as np


class KernelError(ValueError):
    """A native C ABI status raised by an operation or its input adapter."""

    def __init__(self, operation, status):
        self.status = status
        descriptions = ("success", "null pointer", "invalid shape", "size overflow",
                        "nonfinite value", "invalid node index", "invalid parameter",
                        "degenerate geometry", "insufficient capacity", "internal error")
        detail = descriptions[status] if 0 <= status < len(descriptions) else "unknown status"
        super().__init__(f"{operation}: {detail} (CMV3 status {status})")


class _Buffer(ct.Structure):
    _fields_ = [("data", ct.c_void_p), ("size", ct.c_uint64)]


@lru_cache(maxsize=1)
def _library():
    filename = "caelab_v3_kernel.dll" if sys.platform == "win32" else "libcaelab_v3_kernel.so"
    lib = ct.CDLL(str(Path(__file__).with_name(filename)))
    lib.cmv3_abi_version.argtypes = []
    lib.cmv3_abi_version.restype = ct.c_uint32
    if lib.cmv3_abi_version() != 1:
        raise OSError("Incompatible CAELab mesher kernel ABI version")
    signatures = {
        "bvh_chords": [_Buffer, _Buffer, _Buffer, _Buffer, ct.c_double, ct.c_double, _Buffer],
        "bl_advance": [_Buffer, _Buffer, _Buffer, _Buffer, ct.c_double, _Buffer],
        "quad_smooth": [_Buffer, _Buffer, _Buffer, ct.c_int32, _Buffer],
        "tet_opt": [_Buffer, _Buffer, _Buffer, ct.c_int32, _Buffer, _Buffer, ct.POINTER(ct.c_uint64)],
        "gauss_audit": [_Buffer, _Buffer, ct.c_uint32, _Buffer, _Buffer, _Buffer],
    }
    for operation, argtypes in signatures.items():
        fn = getattr(lib, f"cmv3_{operation}")
        fn.argtypes = argtypes
        fn.restype = ct.c_int32
    return lib


def is_native_loaded():
    """Load the platform library and verify its version and all five exports."""
    try:
        _library()
    except (OSError, AttributeError):
        return False
    return True


def _array(a, ndim, width=None, *, dtype=np.float64):
    value = np.asarray(a)
    if value.ndim != ndim or not value.size or (width is not None and value.shape[-1] != width):
        raise KernelError("buffer", 2)
    if dtype == np.uint8:
        if value.dtype.kind not in "uib" or np.any((value != 0) & (value != 1)):
            raise KernelError("fixed mask", 6)
    elif dtype == np.int64:
        if value.dtype.kind not in "ui":
            raise KernelError("connectivity", 5)
        if value.dtype.kind == "u" and np.max(value) > np.uint64(np.iinfo(np.int64).max):
            raise KernelError("connectivity", 3)
    elif value.dtype.kind not in "ifu":
        raise KernelError("coordinates", 6)
    return np.require(value, dtype=dtype, requirements=("C", "A"))


def _iterations(value):
    steps = operator.index(value)
    if steps < 0 or steps > 2**31 - 1:
        raise KernelError("iterations", 6)
    return steps


def _call(operation, *args):
    converted = [_Buffer(v.ctypes.data, v.size) if isinstance(v, np.ndarray) else v for v in args]
    return getattr(_library(), f"cmv3_{operation}")(*converted)


def _check(operation, *args):
    status = _call(operation, *args)
    if status:
        raise KernelError(operation, status)


def gauss_audit(xyz, conn, gradients):
    """Return per-cell minimum and maximum signed quadrature determinants."""
    coords = _array(xyz, 2, 3)
    cells = _array(conn, 2, dtype=np.int64)
    deriv = _array(gradients, 3, 3)
    if deriv.shape[1] != cells.shape[1]:
        raise KernelError("gauss_audit", 2)
    low = np.empty(len(cells))
    high = np.empty_like(low)
    _check("gauss_audit", coords, cells, cells.shape[1], deriv, low, high)
    return low, high


def bvh_chords(xyz, triangles, origins, directions, max_distance, min_distance=0.):
    """Return first physical hit distances in (min_distance, max_distance]."""
    coords = _array(xyz, 2, 3)
    faces = _array(triangles, 2, 3, dtype=np.int64)
    starts = _array(origins, 2, 3)
    rays = _array(directions, 2, 3)
    hit = np.empty(len(starts))
    _check("bvh_chords", coords, faces, starts, rays, min_distance, max_distance, hit)
    return hit


def bl_advance(origins, directions, requested, clearance, fraction=.45):
    """Clamp a proposed offset by the measured fraction of each wall chord."""
    starts = _array(origins, 2, 3)
    normals = _array(directions, 2, 3)
    steps = _array(requested, 1)
    room = _array(clearance, 1)
    result = np.empty_like(starts)
    _check("bl_advance", starts, normals, steps, room, fraction, result)
    return result


def quad_smooth(uv, quads, fixed, iterations=5):
    """Smooth a consistently wound quad chart, preserving its input topology."""
    from caelab_prep.cae_core.errors import PrepError

    chart = _array(uv, 2, 2)
    faces = _array(quads, 2, 4, dtype=np.int64)
    locked = _array(fixed, 1, dtype=np.uint8)
    result = np.empty_like(chart)
    steps = _iterations(iterations)
    status = _call("quad_smooth", chart, faces, locked, steps, result)
    if status == 7:
        # A mirrored CAD parametrization is valid. The native energy expects
        # positive corner determinants, so reverse the temporary stencil only.
        corners = chart[faces]
        forward = np.roll(corners, -1, axis=1) - corners
        backward = np.roll(corners, 1, axis=1) - corners
        turns = forward[..., 0] * backward[..., 1] - forward[..., 1] * backward[..., 0]
        if np.all(turns < 0):
            reversed_faces = np.ascontiguousarray(faces[:, ::-1])
            status = _call("quad_smooth", chart, reversed_faces, locked, steps, result)
        if status == 7:
            raise PrepError("degenerate_quad_patch",
                            "Quad smoothing requires a consistently oriented, nondegenerate manifold chart.",
                            {"faces": len(faces), "kernel_status": status})
    if status:
        raise KernelError("quad_smooth", status)
    return result


def tet_opt(xyz, tets, fixed, iterations=3):
    """Improve the worst corner Jacobian over each candidate flip or node star."""
    coords = _array(xyz, 2, 3)
    old = _array(tets, 2, 4, dtype=np.int64)
    locked = _array(fixed, 1, dtype=np.uint8)
    steps = _iterations(iterations)
    result = np.empty_like(coords)
    cells = np.empty_like(old)
    count = ct.c_uint64()
    status = _call("tet_opt", coords, old, locked, steps, result, cells, ct.byref(count))
    if status == 8:
        cells = np.empty((count.value, 4), dtype=np.int64)
        status = _call("tet_opt", coords, old, locked, steps, result, cells, ct.byref(count))
    if status:
        raise KernelError("tet_opt", status)
    return result, cells[:count.value]
