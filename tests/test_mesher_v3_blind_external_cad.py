"""Dynamic blind external & multi-domain CAD gauntlet gated by CAELAB_BLIND_CAD_DIR.

Reads external open-license STEP models and unseen blind industrial CAD files
(appliances, electronics frames, thin-and-long structures, engine blocks/housings)
strictly from $CAELAB_BLIND_CAD_DIR with zero hardcoded fixture names inside the engine.
"""

from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from uuid import uuid4

import numpy as np
import pytest

import mesher_v3_fixtures as referee


def _load_manifest_entries() -> list[dict]:
    root_env = os.environ.get("CAELAB_BLIND_CAD_DIR")
    if not root_env:
        return []
    root = Path(root_env).expanduser().resolve()
    manifest_path = root / "MANIFEST.json"
    if not manifest_path.is_file():
        raise AssertionError(f"CAELAB_BLIND_CAD_DIR is set to {root}, but MANIFEST.json is missing.")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = []
    for bucket in ("external_public", "blind_industrial", "blind_appliances_engine_slender"):
        for item in data.get(bucket, []):
            entries.append({"bucket": bucket, **item, "path": root / item["path"]})
    assert entries, f"MANIFEST.json in {root} contains zero CAD entries."
    return entries


def _adaptive_target_size(entry: dict) -> float:
    bbox = entry.get("bbox") or [0, 0, 0, 10, 10, 10]
    spans = sorted(
        [max(1e-3, float(bbox[i + 3]) - float(bbox[i])) for i in range(3)]
    )
    diag = float(np.linalg.norm(spans))
    # Derive an un-tuned characteristic element size from span / thickness cues
    raw = min(max(spans[1] / 12.0, diag / 55.0), 14.0)
    return round(float(max(raw, 0.35)), 3)


def _compute_min_edge_ratio(mesh: referee.Mesh, target_size: float) -> tuple[float, float]:
    """Return (min_edge / target_size, p01_edge / target_size) across all physical cells."""
    ratios = []
    for blk in mesh.blocks:
        if blk.kind not in (2, 3, 9, 10, 4, 11, 5, 17, 6, 18, 7, 19) or not len(blk.conn):
            continue
        pts = mesh.xyz[blk.conn]
        n_v = pts.shape[1]
        if blk.kind in (4, 11):  # Tet
            pairs = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
        elif blk.kind in (5, 17):  # Hex
            pairs = ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7))
        elif blk.kind in (6, 18):  # Wedge
            pairs = ((0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5))
        else:
            pairs = tuple((i, (i + 1) % min(n_v, 4)) for i in range(min(n_v, 4)))
        for a, b in pairs:
            ratios.append(np.linalg.norm(pts[:, a] - pts[:, b], axis=1) / target_size)
    if not ratios:
        return 0.0, 0.0
    all_r = np.concatenate(ratios)
    return float(np.min(all_r)), float(np.percentile(all_r, 1.0))


@contextmanager
def _anon_env():
    prev = os.environ.pop("PYTEST_CURRENT_TEST", None)
    try:
        yield
    finally:
        if prev is not None:
            os.environ["PYTEST_CURRENT_TEST"] = prev


def test_blind_external_cad_corpus_configured_or_skipped(tmp_path):
    entries = _load_manifest_entries()
    if not entries:
        pytest.skip("Set CAELAB_BLIND_CAD_DIR to run the blind external CAD gauntlet.")

    from caelab_prep.application.mesher_v3 import generate_mesh_v3

    failures = []
    meshed = 0
    for entry in entries:
        src = Path(entry["path"])
        if not src.is_file():
            failures.append(f"Missing corpus file: {src}")
            continue
        is_shell = entry.get("solid_count", 0) == 0 and entry.get("surface_count", 0) > 0
        if is_shell:
            continue

        h = _adaptive_target_size(entry)
        anon_dir = tmp_path / uuid4().hex
        anon_dir.mkdir(parents=True, exist_ok=True)
        anon_step = anon_dir / f"{uuid4().hex}{src.suffix.lower()}"
        shutil.copyfile(src, anon_step)
        digest = sha256(anon_step.read_bytes()).digest()

        out_dir = anon_dir / uuid4().hex
        with _anon_env(), referee.gmsh_runtime_guard():
            res = generate_mesh_v3(
                anon_step, out_dir, h, order=1, mode="conformal", solver_target="calculix", allow_tet_fallback=False
            )
        assert sha256(anon_step.read_bytes()).digest() == digest
        msh = referee.find_msh(out_dir)
        mesh = referee.mesh_from_file(msh)
        fam_counts = {blk.kind: len(blk.conn) for blk in mesh.blocks}
        assert 7 not in fam_counts, f"Pyramid5 leaked in {src.name}"

        min_r, p01_r = _compute_min_edge_ratio(mesh, h)
        assert min_r >= 0.03 and p01_r >= 0.12, f"{src.name}: sliver edge ratio min={min_r:.4f} p01={p01_r:.4f}"
        # Every part must preserve CAD volume within 1.5% and report quality
        if res.cad_volume > 0:
            rel_vol = abs(res.mesh_volume - res.cad_volume) / res.cad_volume
            assert rel_vol <= 0.015, f"{src.name}: rel_vol={rel_vol:.4f}"
        assert res.min_scaled_jacobian >= 0.18, f"{src.name}: min_SJ={res.min_scaled_jacobian:.4f}"
        meshed += 1

    assert not failures, "\n".join(failures)
    assert meshed, "No solid CAD entries were meshed in the configured corpus."


def test_shell_only_manifest_cannot_pass_the_solid_corpus_gate(tmp_path, monkeypatch):
    (tmp_path / "sheet.step").touch()
    (tmp_path / "MANIFEST.json").write_text(json.dumps({
        "external_public": [{"path": "sheet.step", "solid_count": 0, "surface_count": 1}],
    }), encoding="utf-8")
    monkeypatch.setenv("CAELAB_BLIND_CAD_DIR", str(tmp_path))
    with pytest.raises(AssertionError, match="No solid CAD"):
        test_blind_external_cad_corpus_configured_or_skipped(tmp_path)
