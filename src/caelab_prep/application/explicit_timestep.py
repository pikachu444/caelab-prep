"""Explicit Courant minimum time-step estimation prior to mesh adoption."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any, Mapping

import numpy as np


T_SCA_DEFAULT = 0.9

_UNIT_TO_METERS = {
    "mm": 1e-3,
    "cm": 1e-2,
    "m": 1.0,
}

# Structural steel defaults in SI (Pa, kg/m^3, Poisson ratio) for pre-assignment estimation.
_DEFAULT_STEEL_E_PA = 210.0e9
_DEFAULT_STEEL_RHO_KGM3 = 7850.0
_DEFAULT_STEEL_NU = 0.3

# Element kind normalization -> (canonical_family, quadratic_factor, dimension)
_KIND_SPECS: dict[str, tuple[str, float, int]] = {
    "triangle": ("tri", 1.0, 2),
    "triangle3": ("tri", 1.0, 2),
    "tri3": ("tri", 1.0, 2),
    "triangle 3": ("tri", 1.0, 2),
    "triangle6": ("tri", 0.5, 2),
    "tri6": ("tri", 0.5, 2),
    "triangle 6": ("tri", 0.5, 2),
    "quad": ("quad", 1.0, 2),
    "quad4": ("quad", 1.0, 2),
    "shell4": ("quad", 1.0, 2),
    "quadrilateral 4": ("quad", 1.0, 2),
    "quad8": ("quad", 0.5, 2),
    "quadrilateral 8": ("quad", 0.5, 2),
    "tetra": ("tet", 1.0, 3),
    "tetra4": ("tet", 1.0, 3),
    "tet4": ("tet", 1.0, 3),
    "tetrahedron 4": ("tet", 1.0, 3),
    "tetra10": ("tet", 0.5, 3),
    "tet10": ("tet", 0.5, 3),
    "tetrahedron 10": ("tet", 0.5, 3),
    "hexahedron": ("hex", 1.0, 3),
    "brick8": ("hex", 1.0, 3),
    "hex8": ("hex", 1.0, 3),
    "hexahedron 8": ("hex", 1.0, 3),
    "hex20": ("hex", 0.5, 3),
    "hexahedron20": ("hex", 0.5, 3),
    "hexahedron 20": ("hex", 0.5, 3),
    "wedge": ("wedge", 1.0, 3),
    "wedge6": ("wedge", 1.0, 3),
    "prism6": ("wedge", 1.0, 3),
    "prism 6": ("wedge", 1.0, 3),
    "wedge15": ("wedge", 0.5, 3),
    "prism15": ("wedge", 0.5, 3),
    "prism 15": ("wedge", 0.5, 3),
    "pyramid": ("pyramid", 1.0, 3),
    "pyramid5": ("pyramid", 1.0, 3),
    "pyramid 5": ("pyramid", 1.0, 3),
    "line": ("line", 1.0, 1),
    "line2": ("line", 1.0, 1),
    "line 2": ("line", 1.0, 1),
}

_GMSH_SPEC_TO_KIND = {
    (1, 1, 1, 2): "line",
    (2, 2, 1, 3): "triangle",
    (2, 3, 1, 4): "quad",
    (2, 9, 2, 6): "triangle6",
    (2, 10, 2, 9): "quad8",
    (2, 16, 2, 8): "quad8",
    (3, 4, 1, 4): "tetra",
    (3, 5, 1, 8): "hexahedron",
    (3, 6, 1, 6): "wedge",
    (3, 7, 1, 5): "pyramid",
    (3, 11, 2, 10): "tetra10",
    (3, 17, 2, 20): "hex20",
    (3, 18, 2, 15): "wedge15",
}


@dataclass(frozen=True)
class ExplicitTimestepReport:
    """Courant critical time-step summary for pre-adoption candidate review."""

    dt_min: float
    t_sca: float
    controlling_element_id: int | None
    controlling_element_kind: str
    min_char_length: float
    wave_speed: float
    baseline_dt_min: float | None
    slowdown_ratio: float | None
    median_dt: float
    internal_ratio: float
    estimated_material: bool
    severity: str  # "warning" | "info"
    summary_ko: str
    summary_en: str


def timestep_notice_style(severity: str, theme_mode: str = "light") -> str:
    """Return consistent inline QLabel stylesheet for warning/info timestep banners."""
    dark = str(theme_mode).strip().lower() == "dark"
    if severity == "warning":
        if dark:
            return (
                "color: #ffd89b; background: #3b2814; border: 1px solid #d97706; "
                "border-radius: 4px; padding: 6px 8px;"
            )
        return (
            "color: #7c2d12; background: #fff7ed; border: 1px solid #ea580c; "
            "border-radius: 4px; padding: 6px 8px;"
        )
    if dark:
        return (
            "color: #bfdbfe; background: #162436; border: 1px solid #3b82f6; "
            "border-radius: 4px; padding: 6px 8px;"
        )
    return (
        "color: #1e3a5f; background: #eff6ff; border: 1px solid #60a5fa; "
        "border-radius: 4px; padding: 6px 8px;"
    )


def _normalize_length_unit(unit: str | None) -> str:
    key = str(unit or "mm").strip().lower()
    return key if key in _UNIT_TO_METERS else "mm"


def _material_wave_speeds(
    session: Any,
    material_id: str | None,
    length_unit: str,
) -> tuple[dict[int, float], bool, str | None]:
    """Return {dim: wave_speed_in_length_unit_per_s}, estimated_material flag, and deck length unit."""
    target_unit = _normalize_length_unit(length_unit)
    target_scale = _UNIT_TO_METERS[target_unit]

    rho = None
    young = None
    nu = 0.3
    deck_unit: str | None = None

    if session is not None and material_id:
        try:
            fields = session.card_fields(material_id)
        except Exception:
            fields = []
        for field in fields:
            name = str(field.get("name", "")).strip().lower()
            val = field.get("value")
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
                fval = float(val)
                if name in ("density", "rho", "rho_initial") and fval > 0:
                    rho = fval
                elif name in ("young_modulus", "young", "e") and fval > 0:
                    young = fval
                elif name in ("poisson_ratio", "poisson", "nu") and -0.99 < fval < 0.499:
                    nu = fval
            units_meta = field.get("units")
            if deck_unit is None and isinstance(units_meta, Mapping):
                global_units = units_meta.get("global")
                if isinstance(global_units, Mapping) and global_units.get("length"):
                    deck_unit = _normalize_length_unit(str(global_units["length"]))

    if rho is not None and young is not None and rho > 0 and young > 0:
        unit_scale = _UNIT_TO_METERS[deck_unit or target_unit] / target_scale
        denom = (1.0 + nu) * (1.0 - 2.0 * nu)
        c_solid_sq = (young * (1.0 - nu) / (rho * denom)) if denom > 1e-6 else (young / rho)
        c_shell_sq = young / (rho * max(1.0 - nu * nu, 1e-6))
        c_bar_sq = young / rho
        speeds = {
            3: math.sqrt(c_solid_sq) * unit_scale,
            2: math.sqrt(c_shell_sq) * unit_scale,
            1: math.sqrt(c_bar_sq) * unit_scale,
        }
        return speeds, False, deck_unit

    # Fallback: structural steel in SI converted to target length unit per second.
    c_solid_si = math.sqrt(
        _DEFAULT_STEEL_E_PA * (1.0 - _DEFAULT_STEEL_NU)
        / (_DEFAULT_STEEL_RHO_KGM3 * (1.0 + _DEFAULT_STEEL_NU) * (1.0 - 2.0 * _DEFAULT_STEEL_NU))
    )
    c_shell_si = math.sqrt(_DEFAULT_STEEL_E_PA / (_DEFAULT_STEEL_RHO_KGM3 * (1.0 - _DEFAULT_STEEL_NU ** 2)))
    c_bar_si = math.sqrt(_DEFAULT_STEEL_E_PA / _DEFAULT_STEEL_RHO_KGM3)
    inv_scale = 1.0 / target_scale
    return {3: c_solid_si * inv_scale, 2: c_shell_si * inv_scale, 1: c_bar_si * inv_scale}, True, deck_unit


def _tri_area(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> np.ndarray:
    cross = np.cross(b - a, c - a)
    return 0.5 * np.linalg.norm(cross, axis=-1)


def _quad_area(a: np.ndarray, b: np.ndarray, c: np.ndarray, d: np.ndarray) -> np.ndarray:
    return _tri_area(a, b, c) + _tri_area(a, c, d)


def _polyhedron_volume_and_max_face(
    verts: np.ndarray,
    tri_faces: tuple[tuple[int, int, int], ...],
    quad_faces: tuple[tuple[int, int, int, int], ...],
) -> tuple[np.ndarray, np.ndarray]:
    """Compute polyhedron volume and maximum boundary face area for NxKx3 vertex coordinates."""
    centroid = verts.mean(axis=1, keepdims=True)
    vol6 = np.zeros(len(verts), dtype=np.float64)
    max_area = np.zeros(len(verts), dtype=np.float64)

    for i, j, k in tri_faces:
        a, b, c = verts[:, i], verts[:, j], verts[:, k]
        vol6 += np.einsum("ij,ij->i", a - centroid[:, 0], np.cross(b - centroid[:, 0], c - centroid[:, 0]))
        max_area = np.maximum(max_area, _tri_area(a, b, c))

    for i, j, k, m in quad_faces:
        a, b, c, d = verts[:, i], verts[:, j], verts[:, k], verts[:, m]
        vol6 += np.einsum("ij,ij->i", a - centroid[:, 0], np.cross(b - centroid[:, 0], c - centroid[:, 0]))
        vol6 += np.einsum("ij,ij->i", a - centroid[:, 0], np.cross(c - centroid[:, 0], d - centroid[:, 0]))
        max_area = np.maximum(max_area, _quad_area(a, b, c, d))

    return np.abs(vol6) / 6.0, max_area


def _compute_family_lengths(family: str, verts: np.ndarray) -> np.ndarray:
    """Compute element characteristic length L_e (linear formula; quadratic scaling applied by caller)."""
    if family == "tri":
        p0, p1, p2 = verts[:, 0], verts[:, 1], verts[:, 2]
        area = _tri_area(p0, p1, p2)
        e0 = np.linalg.norm(p1 - p0, axis=-1)
        e1 = np.linalg.norm(p2 - p1, axis=-1)
        e2 = np.linalg.norm(p0 - p2, axis=-1)
        lmax = np.maximum(np.maximum(e0, e1), e2)
        return np.where(lmax > 0.0, (2.0 * area) / np.maximum(lmax, 1e-30), 0.0)

    if family == "quad":
        p0, p1, p2, p3 = verts[:, 0], verts[:, 1], verts[:, 2], verts[:, 3]
        area = _quad_area(p0, p1, p2, p3)
        lengths = [
            np.linalg.norm(p1 - p0, axis=-1),
            np.linalg.norm(p2 - p1, axis=-1),
            np.linalg.norm(p3 - p2, axis=-1),
            np.linalg.norm(p0 - p3, axis=-1),
            np.linalg.norm(p2 - p0, axis=-1),
            np.linalg.norm(p3 - p1, axis=-1),
        ]
        lmax = lengths[0]
        for arr in lengths[1:]:
            lmax = np.maximum(lmax, arr)
        return np.where(lmax > 0.0, area / np.maximum(lmax, 1e-30), 0.0)

    if family == "tet":
        p0, p1, p2, p3 = verts[:, 0], verts[:, 1], verts[:, 2], verts[:, 3]
        vol = np.abs(np.einsum("ij,ij->i", p1 - p0, np.cross(p2 - p0, p3 - p0))) / 6.0
        a0 = _tri_area(p0, p1, p2)
        a1 = _tri_area(p0, p1, p3)
        a2 = _tri_area(p0, p2, p3)
        a3 = _tri_area(p1, p2, p3)
        amax = np.maximum(np.maximum(a0, a1), np.maximum(a2, a3))
        return np.where(amax > 0.0, (3.0 * vol) / np.maximum(amax, 1e-30), 0.0)

    if family == "hex":
        vol, amax = _polyhedron_volume_and_max_face(
            verts,
            (),
            (
                (0, 3, 2, 1),
                (4, 5, 6, 7),
                (0, 1, 5, 4),
                (1, 2, 6, 5),
                (2, 3, 7, 6),
                (3, 0, 4, 7),
            ),
        )
        return np.where(amax > 0.0, vol / np.maximum(amax, 1e-30), 0.0)

    if family == "wedge":
        vol, amax = _polyhedron_volume_and_max_face(
            verts,
            ((0, 2, 1), (3, 4, 5)),
            ((0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)),
        )
        return np.where(amax > 0.0, vol / np.maximum(amax, 1e-30), 0.0)

    if family == "pyramid":
        vol, amax = _polyhedron_volume_and_max_face(
            verts,
            ((0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)),
            ((0, 3, 2, 1),),
        )
        return np.where(amax > 0.0, vol / np.maximum(amax, 1e-30), 0.0)

    if family == "line":
        return np.linalg.norm(verts[:, 1] - verts[:, 0], axis=-1)

    return np.empty(0, dtype=np.float64)


_REQUIRED_CORNER_COUNT = {
    "tri": 3,
    "quad": 4,
    "tet": 4,
    "hex": 8,
    "wedge": 6,
    "pyramid": 5,
    "line": 2,
}


def compute_projection_timestep(
    projection: Mapping[str, Any],
    *,
    session: Any = None,
    material_id: str | None = None,
    length_unit: str | None = None,
    t_sca: float = T_SCA_DEFAULT,
    include_baseline: bool = True,
) -> ExplicitTimestepReport | None:
    """Compute minimum explicit Courant time step from a mesh projection dict."""
    node_ids = projection.get("node_ids", ())
    points = projection.get("points", ())
    cells = projection.get("cells", ())
    if not node_ids or not points or not cells:
        return None

    node_index = {int(nid): idx for idx, nid in enumerate(node_ids)}
    pts = np.asarray(points, dtype=np.float64).reshape((-1, 3))
    unit = _normalize_length_unit(length_unit)
    speeds, estimated_material, deck_unit = _material_wave_speeds(session, material_id, unit)

    grouped: dict[tuple[str, float, int, str], list[tuple[int | None, list[int]]]] = {}
    for cell in cells:
        raw_kind = str(cell.get("type", "")).strip().lower()
        spec = _KIND_SPECS.get(raw_kind)
        if spec is None:
            continue
        family, quad_factor, dim = spec
        need = _REQUIRED_CORNER_COUNT[family]
        cnodes = cell.get("nodes", ())
        if len(cnodes) < need:
            continue
        corner_rows: list[int] = []
        valid = True
        for nid in cnodes[:need]:
            row = node_index.get(int(nid))
            if row is None:
                valid = False
                break
            corner_rows.append(row)
        if not valid:
            continue
        grouped.setdefault((family, quad_factor, dim, raw_kind), []).append((cell.get("id"), corner_rows))

    if not grouped:
        return None

    all_dts: list[np.ndarray] = []
    min_dt = math.inf
    ctrl_id: int | None = None
    ctrl_kind = ""
    ctrl_le = 0.0
    ctrl_c = 0.0

    for (family, quad_factor, dim, raw_kind), entries in grouped.items():
        idx_arr = np.asarray([rows for _cid, rows in entries], dtype=np.int64)
        verts = pts[idx_arr]
        le_arr = _compute_family_lengths(family, verts) * quad_factor
        c = speeds[dim]
        if c <= 0.0 or not math.isfinite(c):
            continue
        dt_arr = (float(t_sca) * le_arr) / c
        valid_mask = np.isfinite(dt_arr) & (dt_arr > 0.0)
        if not np.any(valid_mask):
            continue
        valid_dts = dt_arr[valid_mask]
        all_dts.append(valid_dts)
        local_min_pos = int(np.argmin(dt_arr[valid_mask]))
        local_orig_pos = int(np.flatnonzero(valid_mask)[local_min_pos])
        cand_dt = float(dt_arr[local_orig_pos])
        if cand_dt < min_dt:
            min_dt = cand_dt
            raw_cid = entries[local_orig_pos][0]
            ctrl_id = int(raw_cid) if raw_cid is not None else None
            ctrl_kind = raw_kind
            ctrl_le = float(le_arr[local_orig_pos])
            ctrl_c = float(c)

    if not all_dts or not math.isfinite(min_dt):
        return None

    concat_dts = np.concatenate(all_dts)
    median_dt = float(np.median(concat_dts))
    internal_ratio = median_dt / max(min_dt, 1e-30)

    baseline_dt_min: float | None = None
    slowdown_ratio: float | None = None
    if include_baseline and session is not None:
        try:
            base_proj = session.mesh_view()
        except Exception:
            base_proj = None
        if base_proj and base_proj.get("cells"):
            base_unit = deck_unit or unit
            base_report = compute_projection_timestep(
                base_proj,
                session=session,
                material_id=material_id,
                length_unit=base_unit,
                t_sca=t_sca,
                include_baseline=False,
            )
            if base_report is not None and base_report.dt_min > 0.0:
                baseline_dt_min = base_report.dt_min
                slowdown_ratio = baseline_dt_min / max(min_dt, 1e-30)

    is_warning = (
        min_dt < 1e-7
        or (slowdown_ratio is not None and slowdown_ratio >= 5.0)
        or internal_ratio >= 10.0
    )
    severity = "warning" if is_warning else "info"

    mat_tag_ko = "구조강(추정)" if estimated_material else "선택 재료"
    mat_tag_en = "estimated steel" if estimated_material else "selected material"
    elem_ref = f"#{ctrl_id} ({ctrl_kind})" if ctrl_id is not None else ctrl_kind

    base_parts_ko: list[str] = []
    base_parts_en: list[str] = []
    if baseline_dt_min is not None and slowdown_ratio is not None:
        base_parts_ko.append(f"기존 모델 Δt_min {baseline_dt_min:.2e} s 대비 {slowdown_ratio:.1f}× 작음")
        base_parts_en.append(f"{slowdown_ratio:.1f}× smaller than baseline Δt_min {baseline_dt_min:.2e} s")
    elif internal_ratio >= 10.0:
        base_parts_ko.append(f"후보 내 중앙값 대비 {internal_ratio:.1f}× 작음")
        base_parts_en.append(f"{internal_ratio:.1f}× smaller than candidate median Δt")

    if severity == "warning":
        summary_ko = (
            f"⚠ Explicit 시간 간격 주의: 예상 Δt_min ≈ {min_dt:.2e} s "
            f"(T_sca={t_sca:g}, 지배 요소 {elem_ref}, L_e={ctrl_le:.4g} {unit}, {mat_tag_ko})"
        )
        summary_en = (
            f"⚠ Explicit time-step warning: est. Δt_min ≈ {min_dt:.2e} s "
            f"(T_sca={t_sca:g}, controlling {elem_ref}, L_e={ctrl_le:.4g} {unit}, {mat_tag_en})"
        )
        if base_parts_ko:
            summary_ko += f" — {base_parts_ko[0]} · Explicit 해석 시간 급증 예상"
            summary_en += f" — {base_parts_en[0]} · expect higher explicit runtime"
        else:
            summary_ko += " — 미세/세장 요소로 Explicit 계산 비용 증가 가능"
            summary_en += " — fine or sliver element may slow explicit runs"
    else:
        summary_ko = (
            f"예상 Explicit Δt_min ≈ {min_dt:.2e} s "
            f"(T_sca={t_sca:g}, 지배 요소 {elem_ref}, L_e={ctrl_le:.4g} {unit}, {mat_tag_ko})"
        )
        summary_en = (
            f"Estimated explicit Δt_min ≈ {min_dt:.2e} s "
            f"(T_sca={t_sca:g}, controlling {elem_ref}, L_e={ctrl_le:.4g} {unit}, {mat_tag_en})"
        )
        if base_parts_ko:
            summary_ko += f" ({base_parts_ko[0]})"
            summary_en += f" ({base_parts_en[0]})"

    return ExplicitTimestepReport(
        dt_min=min_dt,
        t_sca=float(t_sca),
        controlling_element_id=ctrl_id,
        controlling_element_kind=ctrl_kind,
        min_char_length=ctrl_le,
        wave_speed=ctrl_c,
        baseline_dt_min=baseline_dt_min,
        slowdown_ratio=slowdown_ratio,
        median_dt=median_dt,
        internal_ratio=internal_ratio,
        estimated_material=estimated_material,
        severity=severity,
        summary_ko=summary_ko,
        summary_en=summary_en,
    )


def _candidate_to_projection(candidate: Any) -> tuple[dict[str, Any], str]:
    """Normalize any candidate dataclass or projection dict without importing Qt/UI modules."""
    if isinstance(candidate, Mapping):
        return dict(candidate), _normalize_length_unit(candidate.get("length_unit"))

    source = getattr(candidate, "native", None) or candidate
    nodes = getattr(source, "nodes", None) or getattr(candidate, "nodes", ())
    raw_cells = getattr(source, "elements", None)
    if raw_cells is None:
        raw_cells = getattr(source, "cells", None)
    if raw_cells is None:
        raw_cells = getattr(candidate, "cells", ())

    target_dim = getattr(source, "dimension", getattr(candidate, "dimension", None))
    unit = _normalize_length_unit(getattr(source, "length_unit", getattr(candidate, "length_unit", None)))

    projected_cells = []
    for cell in raw_cells:
        cdim = getattr(cell, "dimension", None)
        if target_dim is not None and cdim is not None and cdim != target_dim:
            continue
        kind = getattr(cell, "kind", None)
        c_nodes = getattr(cell, "node_ids", ())
        if not kind:
            key = (
                cdim,
                getattr(cell, "element_type", None),
                getattr(cell, "order", None),
                len(c_nodes),
            )
            kind = _GMSH_SPEC_TO_KIND.get(key)
        if not kind:
            continue
        projected_cells.append({
            "id": getattr(cell, "id", None),
            "type": kind,
            "nodes": tuple(c_nodes),
        })

    return {
        "node_ids": [getattr(n, "id") for n in nodes],
        "points": [getattr(n, "xyz") for n in nodes],
        "cells": projected_cells,
    }, unit


def estimate_candidate_timestep(
    candidate: Any,
    session: Any = None,
    *,
    material_id: str | None = None,
    length_unit: str | None = None,
    t_sca: float = T_SCA_DEFAULT,
) -> ExplicitTimestepReport | None:
    """Estimate pre-adoption Courant Δt_min for ImportMesh / MeshCandidate dialogs."""
    if candidate is None:
        return None
    projection, inferred_unit = _candidate_to_projection(candidate)
    unit = _normalize_length_unit(length_unit or inferred_unit)
    return compute_projection_timestep(
        projection,
        session=session,
        material_id=material_id,
        length_unit=unit,
        t_sca=t_sca,
        include_baseline=True,
    )
