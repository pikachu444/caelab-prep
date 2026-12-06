"""Practical CAE coverage gates: explicit timestep L_min health & size-gradation sanity."""

from __future__ import annotations

from uuid import uuid4

import numpy as np
import pytest

import mesher_v3_fixtures as referee


def _cell_edge_lengths_and_neighbors(mesh: referee.Mesh) -> tuple[np.ndarray, float]:
    """Compute per-element mean characteristic size & minimum edge length for 3D solids."""
    min_edges = []
    mean_edges = []
    for blk in mesh.blocks:
        if blk.kind not in (4, 11, 5, 17, 6, 18) or not len(blk.conn):
            continue
        pts = mesh.xyz[blk.conn]
        if blk.kind in (4, 11):
            pairs = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
        elif blk.kind in (5, 17):
            pairs = ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7))
        elif blk.kind in (6, 18):
            pairs = ((0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5))
        else:
            continue
        lens = np.stack([np.linalg.norm(pts[:, a] - pts[:, b], axis=1) for a, b in pairs], axis=1)
        min_edges.append(lens.min(axis=1))
        mean_edges.append(lens.mean(axis=1))
    assert min_edges, "Expected 3D solid elements for timestep/size check."
    all_min = np.concatenate(min_edges)
    all_mean = np.concatenate(mean_edges)
    return all_mean, float(all_min.min())


@pytest.mark.parametrize("case", [1, 2, 4])
def test_opencourant_explicit_timestep_lmin_floor(tmp_path, case):
    """Ensure explicit OpenCourant meshes avoid sliver edges collapsing dt_min = L_min / c."""
    from caelab_prep.application.mesher_v3 import generate_mesh_v3

    step = referee.write_step(case, tmp_path / uuid4().hex)
    h = referee.TARGET_MM[case]
    out = tmp_path / uuid4().hex
    mode = "conformal" if case == 2 else "tied"
    with referee.gmsh_runtime_guard():
        generate_mesh_v3(step, out, h, order=1, mode=mode, solver_target="opencourant", allow_tet_fallback=False)
    mesh = referee.mesh_from_file(referee.find_msh(out))
    _mean_edges, l_min = _cell_edge_lengths_and_neighbors(mesh)
    # Explicit dynamics requires minimum characteristic length >= 15% of target_size
    assert l_min >= 0.15 * h, f"Case {case}: L_min={l_min:.4f} < 0.15 * h ({h})"


def _signed_tet_vol(pts: np.ndarray, a: int, b: int, c: int, d: int) -> np.ndarray:
    return np.einsum("ij,ij->i", np.cross(pts[:, b] - pts[:, a], pts[:, c] - pts[:, a]), pts[:, d] - pts[:, a]) / 6.0


def _approx_block_volumes(xyz: np.ndarray, blk: referee.CellBlock) -> np.ndarray:
    pts = xyz[blk.conn]
    if blk.kind in (4, 11):
        return np.abs(_signed_tet_vol(pts, 0, 1, 2, 3))
    if blk.kind in (6, 18):
        return (
            np.abs(_signed_tet_vol(pts, 0, 1, 2, 3))
            + np.abs(_signed_tet_vol(pts, 1, 2, 4, 3))
            + np.abs(_signed_tet_vol(pts, 2, 4, 5, 3))
        )
    if blk.kind in (5, 17):
        tets = (
            (0, 1, 3, 4), (1, 2, 3, 6), (4, 5, 6, 1),
            (4, 6, 7, 3), (1, 3, 4, 6),
        )
        return sum(np.abs(_signed_tet_vol(pts, *t)) for t in tets)
    raise AssertionError(f"Unsupported solid element type {blk.kind}")


def test_mesh_v3_size_gradation_smoothness(tmp_path):
    """Verify adjacent 3D solid element size ratio stays well-bounded (p99 <= 2.20, median <= 1.35)."""
    from caelab_prep.application.mesher_v3 import generate_mesh_v3

    step = referee.write_step(1, tmp_path / uuid4().hex)
    h = referee.TARGET_MM[1]
    out = tmp_path / uuid4().hex
    with referee.gmsh_runtime_guard():
        generate_mesh_v3(step, out, h, order=1, mode="conformal", solver_target="calculix", allow_tet_fallback=False)
    mesh = referee.mesh_from_file(referee.find_msh(out))
    pairs = referee.face_adjacency(mesh)
    cell_sizes = []
    for blk in mesh.blocks:
        if blk.kind not in (4, 11, 5, 17, 6, 18) or not len(blk.conn):
            continue
        vol = _approx_block_volumes(mesh.xyz, blk)
        cell_sizes.append(np.cbrt(np.maximum(vol, 1e-18)))
    sizes = np.concatenate(cell_sizes)
    if len(pairs):
        a, b = pairs[:, 0], pairs[:, 1]
        ratios = np.maximum(sizes[a] / sizes[b], sizes[b] / sizes[a])
        assert float(np.median(ratios)) <= 1.35, f"Median gradation ratio too steep: {np.median(ratios):.3f}"
        assert float(np.percentile(ratios, 99.0)) <= 2.20, f"99th pct gradation ratio too steep: {np.percentile(ratios, 99.0):.3f}"
