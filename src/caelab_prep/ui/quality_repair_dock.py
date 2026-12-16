"""Dockable Tet4 quality inspection & repair panel wrapping caelab_mesher.reconstruction.tet_optimizer."""
from __future__ import annotations

from collections.abc import Mapping
import math

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDockWidget,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .design import build_stylesheet, tokens_for_theme
from .mesh_controls_dock import parse_tag_list
from .widgets.numeric import NumericEdit


_TET_TYPES = {"tetra", "tetra4", "tet4", "tetrahedron 4"}


def extract_tet_complex_from_projection(projection: Mapping, *, allow_tangled: bool = True) -> tuple[object | None, dict]:
    """Build a TetComplex from a mesh projection dict (session.mesh_view or candidate_projection)."""
    import numpy as np
    from caelab_mesher.reconstruction.tet_optimizer import TetComplex

    cells = list(projection.get("cells") or ())
    if not cells:
        return None, {"status": "empty", "total_cells": 0, "tet_cells": 0}

    tet_cells = [c for c in cells if str(c.get("type") or "").strip().lower() in _TET_TYPES]
    if not tet_cells:
        return None, {"status": "no_tet4", "total_cells": len(cells), "tet_cells": 0}

    node_ids = list(projection.get("node_ids") or ())
    points_raw = list(projection.get("points") or ())
    node_pos = {int(nid): idx for idx, nid in enumerate(node_ids)}

    used_node_ids = sorted({int(nid) for c in tet_cells for nid in c.get("nodes", ())})
    compact_map = {nid: idx for idx, nid in enumerate(used_node_ids)}
    compact_pts = np.asarray([points_raw[node_pos[nid]] for nid in used_node_ids], dtype=float)
    tetrahedra = np.asarray(
        [[compact_map[int(nid)] for nid in c["nodes"]] for c in tet_cells],
        dtype=np.int64,
    )
    region_ids = np.asarray([int(c.get("part_id") or 1) for c in tet_cells], dtype=np.int64)
    orig_cell_ids = [int(c["id"]) for c in tet_cells]

    # Check whether any determinant is non-positive so tangled meshes can still be inspected/untangled
    edge_vecs = compact_pts[tetrahedra[:, 1:]] - compact_pts[tetrahedra[:, :1]]
    dets = np.linalg.det(edge_vecs)
    has_tangled = bool(np.any(dets <= 0))
    if has_tangled and not allow_tangled:
        raise ValueError("Mesh contains inverted or zero-volume tetrahedra.")

    complex_obj = TetComplex(
        compact_pts,
        tetrahedra,
        region_ids=region_ids,
        allow_tangled=has_tangled,
    )
    return complex_obj, {
        "status": "ready",
        "total_cells": len(cells),
        "tet_cells": len(tet_cells),
        "orig_cell_ids": orig_cell_ids,
        "source_document_id": projection.get("document_id"),
    }


def tet_complex_to_projection(
    complex_obj,
    *,
    document_id: str = "tet-quality-repair",
    revision: int = 0,
) -> dict:
    """Convert a TetComplex into a MeshViewport-compatible projection dict."""
    node_ids = list(range(1, len(complex_obj.points) + 1))
    points = [tuple(float(v) for v in xyz) for xyz in complex_obj.points]
    cells = []
    regions = sorted({int(r) for r in complex_obj.region_ids})
    for idx, (tet, reg) in enumerate(zip(complex_obj.tetrahedra, complex_obj.region_ids), start=1):
        cells.append({
            "id": idx,
            "type": "tetra",
            "nodes": tuple(int(v) + 1 for v in tet),
            "part_id": int(reg),
            "resource_id": document_id,
            "formulation": None,
        })
    parts = [{"id": r, "name": f"Region {r}"} for r in regions]
    return {
        "document_id": document_id,
        "document_epoch": document_id,
        "projection_revision": revision,
        "revision": revision,
        "node_ids": node_ids,
        "points": points,
        "cells": cells,
        "parts": parts,
    }


def evaluate_tet_complex(complex_obj, criteria_name: str) -> dict:
    """Evaluate TetComplex quality metrics against a caelab_mesher criteria preset."""
    from caelab_mesher.reconstruction.tet_optimizer import _evaluation, _scale, criteria_preset

    criteria = criteria_preset(criteria_name)
    h_ref = _scale(complex_obj.points[complex_obj.tetrahedra])
    if not math.isfinite(h_ref) or h_ref <= 0:
        raise ValueError("Tetrahedral mesh has degenerate characteristic scale (h_ref <= 0).")
    return _evaluation(complex_obj, h_ref, criteria)


class QualityRepairPanel(QWidget):
    """Panel exposing caelab_mesher.reconstruction.tet_optimizer fix_quality & reconstruct_cavity."""

    repairApplied = Signal(object)

    def __init__(
        self,
        session=None,
        parent: QWidget | None = None,
        *,
        viewport=None,
        host=None,
        language: str | None = None,
        theme_mode: str | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("qualityRepairPanel")
        self.session = session
        self._host = host
        self._viewport = viewport
        self.ui_language = "ko" if str(language or getattr(parent, "ui_language", "en")).strip().lower() == "ko" else "en"
        self.theme_mode = "dark" if str(theme_mode or getattr(parent, "theme_mode", "dark")).strip().lower() == "dark" else "light"

        self._complex = None
        self._explicit_complex = False
        self._source_key = None
        self._orig_cell_ids: list[int] = []
        self._repaired = False
        self._repair_revision = 0
        self._last_evaluation: dict | None = None
        self._last_result = None
        self._failing_ui_ids: list[int] = []

        tokens = tokens_for_theme(self.theme_mode)
        pad = tokens["space_sm"]
        gap = tokens["space_xs"]

        root = QVBoxLayout(self)
        root.setContentsMargins(pad, pad, pad, pad)
        root.setSpacing(gap)

        # Guidance / source status card
        self.guidance_label = QLabel(self)
        self.guidance_label.setObjectName("propertySubtitle")
        self.guidance_label.setWordWrap(True)
        root.addWidget(self.guidance_label)

        # Criteria & thresholds
        form = QFormLayout()
        form.setContentsMargins(0, gap, 0, gap)
        form.setHorizontalSpacing(tokens["form_column_gap"])
        form.setVerticalSpacing(tokens["form_spacing"])

        self.criteria_combo = QComboBox(self)
        self.criteria_combo.addItem("", "general_linear")
        self.criteria_combo.addItem("", "calculix_structural")
        self.criteria_combo.addItem("", "radioss_explicit")
        self._criteria_lbl = QLabel(self)
        form.addRow(self._criteria_lbl, self.criteria_combo)

        self.thresholds_label = QLabel(self)
        self.thresholds_label.setObjectName("propertySubtitle")
        self.thresholds_label.setWordWrap(True)
        self._thresholds_lbl = QLabel(self)
        form.addRow(self._thresholds_lbl, self.thresholds_label)

        self.seed_elements_edit = QLineEdit(self)
        self._seeds_lbl = QLabel(self)
        form.addRow(self._seeds_lbl, self.seed_elements_edit)

        self.rings_work_widget = QWidget(self)
        rw_lay = QHBoxLayout(self.rings_work_widget)
        rw_lay.setContentsMargins(0, 0, 0, 0)
        rw_lay.setSpacing(gap)
        self.rings_edit = NumericEdit("1", integer=True, minimum=0, maximum=10, parent=self.rings_work_widget)
        self.rings_edit.setMinimumWidth(46)
        self.max_work_edit = NumericEdit("128", integer=True, minimum=1, maximum=10000, parent=self.rings_work_widget)
        self.max_work_edit.setMinimumWidth(56)
        self._rings_cap = QLabel(self.rings_work_widget)
        self._rings_cap.setObjectName("propertySubtitle")
        self._work_cap = QLabel(self.rings_work_widget)
        self._work_cap.setObjectName("propertySubtitle")
        rw_lay.addWidget(self._rings_cap)
        rw_lay.addWidget(self.rings_edit, 1)
        rw_lay.addWidget(self._work_cap)
        rw_lay.addWidget(self.max_work_edit, 1)
        self._params_lbl = QLabel(self)
        form.addRow(self._params_lbl, self.rings_work_widget)

        root.addLayout(form)

        # Operator toggles
        toggles = QHBoxLayout()
        toggles.setSpacing(tokens["space_md"])
        self.allow_flips_check = QCheckBox(self)
        self.allow_flips_check.setChecked(True)
        self.allow_smoothing_check = QCheckBox(self)
        self.allow_smoothing_check.setChecked(True)
        self.allow_insertion_check = QCheckBox(self)
        self.allow_insertion_check.setChecked(False)
        toggles.addWidget(self.allow_flips_check)
        toggles.addWidget(self.allow_smoothing_check)
        toggles.addWidget(self.allow_insertion_check)
        toggles.addStretch(1)
        root.addLayout(toggles)

        # Action buttons
        actions_top = QHBoxLayout()
        actions_top.setSpacing(gap)
        self.inspect_button = QPushButton(self)
        self.highlight_button = QPushButton(self)
        self.use_selected_button = QPushButton(self)
        actions_top.addWidget(self.inspect_button)
        actions_top.addWidget(self.highlight_button)
        actions_top.addWidget(self.use_selected_button)
        root.addLayout(actions_top)

        actions_run = QHBoxLayout()
        actions_run.setSpacing(gap)
        self.fix_quality_button = QPushButton(self)
        self.fix_quality_button.setObjectName("primaryAction")
        self.reconstruct_cavity_button = QPushButton(self)
        actions_run.addWidget(self.fix_quality_button, 1)
        actions_run.addWidget(self.reconstruct_cavity_button, 1)
        root.addLayout(actions_run)

        # Before / after statistics card
        self.stats_frame = QFrame(self)
        self.stats_frame.setObjectName("candidateMetricsReadout")
        stats_lay = QVBoxLayout(self.stats_frame)
        stats_lay.setContentsMargins(tokens["space_md"], tokens["space_sm"], tokens["space_md"], tokens["space_sm"])
        stats_lay.setSpacing(gap)
        self.stats_title = QLabel(self.stats_frame)
        self.stats_title.setObjectName("groupTitle")
        self.before_after_label = QLabel(self.stats_frame)
        self.before_after_label.setWordWrap(True)
        self.accepted_ops_label = QLabel(self.stats_frame)
        self.accepted_ops_label.setObjectName("propertySubtitle")
        self.accepted_ops_label.setWordWrap(True)
        stats_lay.addWidget(self.stats_title)
        stats_lay.addWidget(self.before_after_label)
        stats_lay.addWidget(self.accepted_ops_label)
        root.addWidget(self.stats_frame)

        # Worst / failing elements table
        self.table_label = QLabel(self)
        self.table_label.setObjectName("groupTitle")
        root.addWidget(self.table_label)

        self.elements_table = QTableWidget(0, 4, self)
        self.elements_table.verticalHeader().hide()
        self.elements_table.verticalHeader().setDefaultSectionSize(tokens["row_height"])
        self.elements_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.elements_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.elements_table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.elements_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.elements_table.setAlternatingRowColors(True)
        root.addWidget(self.elements_table, 1)

        self.error_label = QLabel(self)
        self.error_label.setObjectName("inputError")
        self.error_label.setWordWrap(True)
        root.addWidget(self.error_label)

        # Connections
        self.criteria_combo.currentIndexChanged.connect(self._on_criteria_changed)
        self.inspect_button.clicked.connect(lambda: self.refresh_from_host(force=True))
        self.highlight_button.clicked.connect(self.highlight_failing_elements)
        self.use_selected_button.clicked.connect(self.populate_seeds_from_selection)
        self.fix_quality_button.clicked.connect(self.run_fix_quality)
        self.reconstruct_cavity_button.clicked.connect(self.run_reconstruct_cavity)
        self.elements_table.itemSelectionChanged.connect(self._on_table_selection_changed)

        self.apply_theme_mode(self.theme_mode)
        self.apply_ui_language(self.ui_language)
        self.refresh_from_host(force=False)

    def _ko(self) -> bool:
        return self.ui_language == "ko"

    def _active_viewport(self):
        if self._viewport is not None:
            return self._viewport
        if self._host is not None:
            return getattr(self._host, "viewport", None)
        return None

    def _selected_criteria_name(self) -> str:
        return str(self.criteria_combo.currentData() or "general_linear")

    def _update_thresholds_text(self) -> None:
        from caelab_mesher.reconstruction.tet_optimizer import criteria_preset

        crit = criteria_preset(self._selected_criteria_name())
        by_metric = {t.metric: t for t in crit.thresholds}
        parts = []
        if "sj" in by_metric:
            t = by_metric["sj"]
            parts.append(f"SJ≥{t.fail:.2g} (warn<{t.warn:.2g})")
        if "sicn" in by_metric:
            t = by_metric["sicn"]
            parts.append(f"SICN≥{t.fail:.2g}")
        if "aspect_ratio" in by_metric:
            t = by_metric["aspect_ratio"]
            parts.append(f"AR≤{t.fail:.2g}")
        if "skew_deg" in by_metric:
            t = by_metric["skew_deg"]
            parts.append(f"Skew≤{t.fail:.2g}°")
        if "min_angle_deg" in by_metric and "max_angle_deg" in by_metric:
            parts.append(f"∠{by_metric['min_angle_deg'].fail:.0f}°–{by_metric['max_angle_deg'].fail:.0f}°")
        self.thresholds_label.setText(" · ".join(parts))

    def _on_criteria_changed(self) -> None:
        self._update_thresholds_text()
        if self._complex is not None:
            self._evaluate_current_complex()

    def set_complex(self, complex_obj, *, label: str | None = None) -> None:
        """Bind an explicit TetComplex directly (useful for testing or in-memory workflows)."""
        self._complex = complex_obj
        self._explicit_complex = complex_obj is not None
        self._source_key = ("explicit", id(complex_obj)) if complex_obj is not None else None
        self._repaired = False
        self._last_result = None
        if complex_obj is not None:
            self._orig_cell_ids = list(range(1, len(complex_obj.tetrahedra) + 1))
        else:
            self._orig_cell_ids = []
        self.error_label.clear()
        self._evaluate_current_complex(source_label=label)

    def refresh_from_host(self, *, force: bool = False) -> bool:
        """Load Tet4 mesh from active candidate or session mesh_view."""
        if self._explicit_complex and not force:
            return self._complex is not None

        projection = None
        source_key = None
        source_label = None

        # 1. Prefer an active candidate on the docked/host MeshCandidatePanel
        panel = getattr(self._host, "mesh_candidate_panel", None) if self._host is not None else None
        candidate = getattr(panel, "candidate", None) if panel is not None else None
        if candidate is not None:
            from .mesh_workflow import candidate_projection

            projection = candidate_projection(candidate)
            source_key = ("candidate", getattr(candidate, "mesh_uuid", id(candidate)))
            source_label = "후보 메시" if self._ko() else "Candidate mesh"
        elif self.session is not None:
            desc = self.session.describe()
            if desc.get("document_id") and desc.get("element_count", 0) > 0:
                projection = self.session.mesh_view()
                source_key = ("session", desc.get("document_id"), desc.get("document_epoch"), desc.get("projection_revision"))
                source_label = desc.get("name") or ("활성 모델" if self._ko() else "Active model")

        if not force and source_key is not None and source_key == self._source_key and self._complex is not None:
            return True

        self._explicit_complex = False
        self._source_key = source_key
        self._last_result = None
        self._repaired = False
        self.error_label.clear()

        if projection is None:
            self._complex = None
            self._orig_cell_ids = []
            self._last_evaluation = None
            self._present_empty_state("empty")
            return False

        try:
            complex_obj, info = extract_tet_complex_from_projection(projection, allow_tangled=True)
        except Exception as exc:
            self._complex = None
            self._orig_cell_ids = []
            self._last_evaluation = None
            self.error_label.setText(str(exc))
            self._present_empty_state("error")
            return False

        if complex_obj is None:
            self._complex = None
            self._orig_cell_ids = []
            self._last_evaluation = None
            self._present_empty_state(info["status"])
            return False

        self._complex = complex_obj
        self._orig_cell_ids = list(info["orig_cell_ids"])
        self._evaluate_current_complex(source_label=source_label)
        return True

    def _present_empty_state(self, status: str) -> None:
        ko = self._ko()
        if status == "no_tet4":
            self.guidance_label.setText(
                "현재 모델/후보에 Tet4 사면체 요소가 없습니다. Tet4 메시를 생성하거나 연 뒤 다시 검사하세요."
                if ko
                else "No Tet4 elements found in the current model/candidate. Open or generate a Tet4 mesh first."
            )
        elif status == "error":
            self.guidance_label.setText(
                "사면체 메시를 분석할 수 없습니다. 아래 오류 메시지를 확인하세요."
                if ko
                else "Unable to analyze tetrahedral mesh; check the error message below."
            )
        else:
            self.guidance_label.setText(
                "로드된 사면체(Tet4) 메시가 없습니다. RAD/프로젝트를 열거나 메시 생성 탭에서 Tet4 후보를 생성하세요."
                if ko
                else "No tetrahedral (Tet4) mesh is loaded. Open a RAD/project or generate a Tet4 candidate first."
            )
        self.fix_quality_button.setEnabled(False)
        self.reconstruct_cavity_button.setEnabled(False)
        self.highlight_button.setEnabled(False)
        self.use_selected_button.setEnabled(False)
        self.elements_table.setRowCount(0)
        self._failing_ui_ids = []
        self.before_after_label.setText("—" if not ko else "평가 대기 중")
        self.accepted_ops_label.clear()

    def _ui_id_for_eval_id(self, eval_id: int) -> int:
        idx = int(eval_id) - 1
        if not self._repaired and 0 <= idx < len(self._orig_cell_ids):
            return self._orig_cell_ids[idx]
        return int(eval_id)

    def _row_for_ui_id(self, ui_id: int) -> int:
        if not self._repaired and self._orig_cell_ids:
            try:
                return self._orig_cell_ids.index(ui_id)
            except ValueError as exc:
                raise ValueError(f"Element ID {ui_id} is not in the current Tet4 mesh.") from exc
        n = len(self._complex.tetrahedra) if self._complex is not None else 0
        if ui_id < 1 or ui_id > n:
            raise ValueError(f"Element ID {ui_id} out of range [1, {n}].")
        return ui_id - 1

    def _evaluate_current_complex(self, *, source_label: str | None = None) -> None:
        if self._complex is None:
            self._present_empty_state("empty")
            return
        ko = self._ko()
        try:
            ev = evaluate_tet_complex(self._complex, self._selected_criteria_name())
        except Exception as exc:
            self.error_label.setText(str(exc))
            return
        self._last_evaluation = ev
        n_tet = len(self._complex.tetrahedra)
        n_pts = len(self._complex.points)
        off = int(ev.get("off_count", 0))
        qidx = float(ev.get("quality_index", 0.0))
        sj_min = float(ev["metrics"]["sj"]["min"])
        sicn_min = float(ev["metrics"]["sicn"]["min"])
        lbl = f" ({source_label})" if source_label else ""
        if ko:
            self.guidance_label.setText(
                f"Tet4 사면체 {n_tet:,}개 · 절점 {n_pts:,}개{lbl} | 불합격 {off:,}개 · 품질지수 {qidx:.3f}"
            )
        else:
            self.guidance_label.setText(
                f"{n_tet:,} Tet4 cells · {n_pts:,} nodes{lbl} | {off:,} failing · QI {qidx:.3f}"
            )

        self.fix_quality_button.setEnabled(True)
        self.reconstruct_cavity_button.setEnabled(True)
        self.use_selected_button.setEnabled(True)

        self._populate_eval_table(ev)
        if self._last_result is None:
            if ko:
                self.before_after_label.setText(
                    f"현재 상태: 품질지수 {qidx:.3f} · 불합격 {off:,}개 · 최소 SJ {sj_min:.4f} · 최소 SICN {sicn_min:.4f}"
                )
                self.accepted_ops_label.setText("수정 실행 전입니다. 전체 불량 요소 자동 개선 또는 선택 주변 재메시를 실행하세요.")
            else:
                self.before_after_label.setText(
                    f"Current: QI {qidx:.3f} · fail {off:,} · min SJ {sj_min:.4f} · min SICN {sicn_min:.4f}"
                )
                self.accepted_ops_label.setText("Ready. Run Auto-Repair Failing Elements or Local Remesh Around Selection.")

    def _populate_eval_table(self, ev: dict) -> None:
        ko = self._ko()
        status_ko = {"ideal": "이상", "good": "양호", "warn": "주의", "fail": "불합격"}
        worst = list(ev.get("worst_elements") or ())
        self._failing_ui_ids = [self._ui_id_for_eval_id(eid) for eid in (ev.get("failing_element_ids") or ())]
        self.highlight_button.setEnabled(bool(self._failing_ui_ids) and self._active_viewport() is not None)

        self.elements_table.blockSignals(True)
        try:
            self.elements_table.setRowCount(len(worst))
            for r_idx, item in enumerate(worst):
                ui_id = self._ui_id_for_eval_id(item["element_id"])
                st = str(item.get("status") or "")
                st_txt = status_ko.get(st, st) if ko else st
                pen_txt = f"{float(item.get('penalty', 0.0)):.3f}"
                failed = ", ".join(item.get("failed_metrics") or ()) or "—"
                for c_idx, val in enumerate((str(ui_id), st_txt, pen_txt, failed)):
                    cell_item = QTableWidgetItem(val)
                    cell_item.setData(Qt.ItemDataRole.UserRole, ui_id)
                    self.elements_table.setItem(r_idx, c_idx, cell_item)
        finally:
            self.elements_table.blockSignals(False)

    def _parse_seed_rows(self, *, required: bool) -> list[int] | None:
        raw = self.seed_elements_edit.text().strip()
        if not raw:
            selected_rows = self.elements_table.selectionModel().selectedRows()
            if selected_rows:
                ids = [int(self.elements_table.item(idx.row(), 0).data(Qt.ItemDataRole.UserRole)) for idx in selected_rows]
                return [self._row_for_ui_id(eid) for eid in ids]
            if required:
                raise ValueError(
                    "선택 주변 재메시에는 대상 요소 ID(예: 1, 2)를 입력하거나 표에서 요소를 선택해야 합니다."
                    if self._ko()
                    else "Enter target element ID(s) or select rows in the table for local remeshing."
                )
            return None
        ui_ids = parse_tag_list(raw)
        return [self._row_for_ui_id(eid) for eid in ui_ids]

    def _render_repair_stats(self, res) -> None:
        ko = self._ko()
        before = res.before_evaluation
        after = res.after_evaluation
        self._last_evaluation = after

        b_qi = float(before.get("quality_index", 0.0))
        a_qi = float(after.get("quality_index", 0.0))
        b_off = int(before.get("off_count", 0))
        a_off = int(after.get("off_count", 0))
        b_sj = float(before["metrics"]["sj"]["min"])
        a_sj = float(after["metrics"]["sj"]["min"])
        b_sicn = float(before["metrics"]["sicn"]["min"])
        a_sicn = float(after["metrics"]["sicn"]["min"])

        accepted_count = int(
            res.flips_2_3
            + res.flips_3_2
            + res.flips_4_4
            + res.ring_flips
            + res.insertions
            + res.smoothed_nodes
            + res.untangled_cells
        )

        if ko:
            self.before_after_label.setText(
                f"품질지수: {b_qi:.3f} → {a_qi:.3f}  |  불합격: {b_off:,} → {a_off:,}개\n"
                f"최소 SJ: {b_sj:.4f} → {a_sj:.4f}  |  최소 SICN: {b_sicn:.4f} → {a_sicn:.4f}"
            )
            self.accepted_ops_label.setText(
                f"수락된 개선 연산: {accepted_count:,}건 "
                f"(플립 {res.flips_2_3 + res.flips_3_2 + res.flips_4_4 + res.ring_flips}, "
                f"스무딩 절점 {res.smoothed_nodes}, 삽입 {res.insertions}, 꼬임해소 {res.untangled_cells}, "
                f"롤백 {res.rollbacks}, 작업량 {res.work_units})"
            )
        else:
            self.before_after_label.setText(
                f"Quality Index: {b_qi:.3f} → {a_qi:.3f}  |  Fail: {b_off:,} → {a_off:,}\n"
                f"Min SJ: {b_sj:.4f} → {a_sj:.4f}  |  Min SICN: {b_sicn:.4f} → {a_sicn:.4f}"
            )
            self.accepted_ops_label.setText(
                f"Accepted ops: {accepted_count:,} "
                f"(flips {res.flips_2_3 + res.flips_3_2 + res.flips_4_4 + res.ring_flips}, "
                f"smoothed {res.smoothed_nodes}, inserted {res.insertions}, untangled {res.untangled_cells}, "
                f"rollbacks {res.rollbacks}, work {res.work_units})"
            )

        n_tet = len(res.complex.tetrahedra)
        n_pts = len(res.complex.points)
        self.guidance_label.setText(
            f"Tet4 사면체 {n_tet:,}개 · 절점 {n_pts:,}개 (개선 미리보기) | 불합격 {a_off:,}개 · 품질지수 {a_qi:.3f}"
            if ko
            else f"{n_tet:,} Tet4 cells · {n_pts:,} nodes (repaired preview) | {a_off:,} failing · QI {a_qi:.3f}"
        )
        self._populate_eval_table(after)

    def _apply_repair_result(self, res) -> None:
        self._last_result = res
        self._complex = res.complex
        self._repaired = True
        self._repair_revision += 1
        self._orig_cell_ids = list(range(1, len(res.complex.tetrahedra) + 1))
        self._render_repair_stats(res)
        self._push_preview_and_highlight()
        self.repairApplied.emit(res)

    def _push_preview_and_highlight(self) -> None:
        if self._complex is None:
            return
        proj = tet_complex_to_projection(
            self._complex,
            document_id="tet-quality-repair",
            revision=self._repair_revision,
        )
        if self._host is not None and hasattr(self._host, "preview_candidate_mesh"):
            title = "품질 개선 미리보기 (Tet4)" if self._ko() else "Quality repair preview (Tet4)"
            self._host.preview_candidate_mesh(proj, title=title, reset_camera=False)
        elif self._viewport is not None:
            self._viewport.set_mesh(proj, reset_camera=False)
        if self._failing_ui_ids:
            self.highlight_elements(self._failing_ui_ids)
        else:
            self.highlight_elements([])

    def run_fix_quality(self):
        from caelab_mesher.reconstruction.tet_optimizer import fix_quality

        if self._complex is None:
            msg = (
                "품질 개선을 실행할 Tet4 사면체 메시가 없습니다."
                if self._ko()
                else "No Tet4 tetrahedral mesh loaded for fix_quality."
            )
            self.error_label.setText(msg)
            return None
        try:
            max_work = int(self.max_work_edit.numeric_value())
            targets = self._parse_seed_rows(required=False)
            res = fix_quality(
                self._complex,
                criteria=self._selected_criteria_name(),
                target_elements=targets,
                max_work=max_work,
                allow_flips=bool(self.allow_flips_check.isChecked()),
                allow_smoothing=bool(self.allow_smoothing_check.isChecked()),
                allow_insertion=bool(self.allow_insertion_check.isChecked()),
            )
        except Exception as exc:
            self.error_label.setText(str(exc))
            return None
        self.error_label.clear()
        self._apply_repair_result(res)
        return res

    def run_reconstruct_cavity(self):
        from caelab_mesher.reconstruction.tet_optimizer import reconstruct_cavity

        if self._complex is None:
            msg = (
                "선택 주변 재메시를 실행할 Tet4 사면체 메시가 없습니다."
                if self._ko()
                else "No Tet4 tetrahedral mesh loaded for local remeshing."
            )
            self.error_label.setText(msg)
            return None
        try:
            rings = int(self.rings_edit.numeric_value())
            max_work = int(self.max_work_edit.numeric_value())
            seeds = self._parse_seed_rows(required=True)
            res = reconstruct_cavity(
                self._complex,
                seeds,
                rings=rings,
                criteria=self._selected_criteria_name(),
                max_work=max_work,
                allow_insertion=bool(self.allow_insertion_check.isChecked()),
            )
        except Exception as exc:
            self.error_label.setText(str(exc))
            return None
        self.error_label.clear()
        self._apply_repair_result(res)
        return res

    def populate_seeds_from_selection(self) -> list[int]:
        rows = self.elements_table.selectionModel().selectedRows()
        ids = sorted({int(self.elements_table.item(idx.row(), 0).data(Qt.ItemDataRole.UserRole)) for idx in rows})
        if not ids and self._failing_ui_ids:
            ids = list(self._failing_ui_ids[:5])
        if ids:
            self.seed_elements_edit.setText(", ".join(str(i) for i in ids))
        return ids

    def _on_table_selection_changed(self) -> None:
        rows = self.elements_table.selectionModel().selectedRows()
        ids = [int(self.elements_table.item(idx.row(), 0).data(Qt.ItemDataRole.UserRole)) for idx in rows]
        if ids:
            self.highlight_elements(ids)

    def highlight_failing_elements(self) -> None:
        self.highlight_elements(list(self._failing_ui_ids))

    def highlight_elements(self, ui_ids: list[int]) -> None:
        vp = self._active_viewport()
        if vp is None:
            return
        stamp = dict(getattr(vp, "_projection_stamp", {}) or {})
        doc_id = stamp.get("document_id")
        if not doc_id:
            return
        cells = getattr(vp, "_cells", ()) or ()
        id_set = set(int(i) for i in ui_ids)
        refs = []
        for cell in cells:
            if int(cell.get("id", -1)) in id_set:
                refs.append({
                    "resource_id": cell.get("resource_id"),
                    "entity_kind": "element",
                    "local_id": cell["id"],
                    "formulation": cell.get("formulation"),
                })
        vp.set_selection({
            "document_id": doc_id,
            "document_epoch": stamp.get("document_epoch"),
            "projection_revision": stamp.get("projection_revision"),
            "revision": stamp.get("revision", 0),
            "kind": "element",
            "ids": list(ui_ids),
            "resource_revisions": dict(stamp.get("resource_revisions") or {}),
            "refs": refs,
        })

    def apply_theme_mode(self, mode: str) -> None:
        self.theme_mode = "dark" if str(mode).strip().lower() == "dark" else "light"
        qss = build_stylesheet(self.theme_mode)
        if self.theme_mode == "light" and self._ko():
            qss += "\nQWidget { font-family: 'Malgun Gothic', 'Segoe UI'; }\n"
        self.setStyleSheet(qss)

    def apply_ui_language(self, lang: str) -> None:
        self.ui_language = "ko" if str(lang).strip().lower() == "ko" else "en"
        ko = self._ko()

        self._criteria_lbl.setText("품질 기준" if ko else "Criteria")
        with QSignalBlocker(self.criteria_combo):
            self.criteria_combo.setItemText(0, "일반 선형 (general_linear)" if ko else "General linear (general_linear)")
            self.criteria_combo.setItemText(1, "CalculiX 구조 (calculix_structural)" if ko else "CalculiX structural (calculix_structural)")
            self.criteria_combo.setItemText(2, "OpenRadioss 양해법 (radioss_explicit)" if ko else "OpenRadioss explicit (radioss_explicit)")
        self._thresholds_lbl.setText("임계값" if ko else "Thresholds")
        self._update_thresholds_text()

        self._seeds_lbl.setText("대상 요소 ID" if ko else "Target elements")
        self.seed_elements_edit.setPlaceholderText("비우면 전체 불합격 요소 (예: 1, 3-5)" if ko else "Blank = all failing (e.g. 1, 3-5)")
        self._params_lbl.setText("재메시 범위 · 반복" if ko else "Remesh Scope · Limit")
        self._rings_cap.setText("주변 확장 층 (Ring)" if ko else "Expansion rings")
        self._work_cap.setText("최대 반복 횟수" if ko else "Max iterations")

        self.allow_flips_check.setText("위상 플립 허용" if ko else "Allow flips")
        self.allow_smoothing_check.setText("절점 스무딩 허용" if ko else "Allow smoothing")
        self.allow_insertion_check.setText("절점 삽입 허용" if ko else "Allow insertion")

        self.inspect_button.setText("검사 / 새로고침" if ko else "Inspect / Refresh")
        self.highlight_button.setText("불량 요소 3D 강조" if ko else "Highlight failing")
        self.use_selected_button.setText("선택 → 대상 입력" if ko else "Use selected")
        self.fix_quality_button.setText("전체 불량 요소 자동 개선" if ko else "Auto-Repair Failing Elements")
        self.reconstruct_cavity_button.setText("선택 주변 재메시" if ko else "Local Remesh")

        self.stats_title.setText("개선 전·후 품질 통계" if ko else "Before / After quality statistics")
        self.table_label.setText("최저 품질 · 불합격 사면체 요소" if ko else "Worst / failing tetrahedral elements")
        self.elements_table.setHorizontalHeaderLabels(
            ["요소 ID", "상태", "페널티", "위반 지표"] if ko else ["Element", "Status", "Penalty", "Failed metrics"]
        )

        if self._last_result is not None:
            self._render_repair_stats(self._last_result)
        elif self._complex is not None:
            self._evaluate_current_complex()
        else:
            self._present_empty_state("empty")


class QualityRepairDialog(QDialog):
    """Non-modal floating Quality Check & Auto-Repair dialog hosting QualityRepairPanel."""

    repairApplied = Signal(object)

    def __init__(
        self,
        session=None,
        parent: QWidget | None = None,
        *,
        viewport=None,
        host=None,
        language: str | None = None,
        theme_mode: str | None = None,
    ):
        super().__init__(parent)
        self.setObjectName("qualityRepairDialog")
        self.setModal(False)
        self.resize(600, 560)
        self.setMinimumSize(500, 440)

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        self.panel = QualityRepairPanel(
            session,
            self,
            viewport=viewport,
            host=host,
            language=language,
            theme_mode=theme_mode,
        )
        root.addWidget(self.panel, 1)

        footer = QHBoxLayout()
        footer.setContentsMargins(2, 0, 2, 0)
        footer.addStretch(1)
        self.close_button = QPushButton(self)
        self.close_button.clicked.connect(self.hide)
        footer.addWidget(self.close_button)
        root.addLayout(footer)

        self.panel.repairApplied.connect(self.repairApplied.emit)
        self.apply_theme_mode(self.panel.theme_mode)
        self.apply_ui_language(self.panel.ui_language)
        self.hide()

    def apply_theme_mode(self, mode: str) -> None:
        self.panel.apply_theme_mode(mode)
        self.setStyleSheet(build_stylesheet(self.panel.theme_mode))

    def apply_ui_language(self, lang: str) -> None:
        self.panel.apply_ui_language(lang)
        ko = self.panel.ui_language == "ko"
        self.setWindowTitle("품질 검사 · 자동 개선 — CourantPrep 2026" if ko else "Quality check & repair — CourantPrep 2026")
        self.close_button.setText("닫기" if ko else "Close")

    def __getattr__(self, name: str):
        panel = self.__dict__.get("panel")
        if panel is not None and hasattr(panel, name):
            return getattr(panel, name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")


class QualityRepairDock(QDockWidget):
    """Dock wrapper kept for backward compatibility; hosts QualityRepairPanel."""

    repairApplied = Signal(object)

    def __init__(
        self,
        session=None,
        parent: QWidget | None = None,
        *,
        viewport=None,
        host=None,
        language: str | None = None,
        theme_mode: str | None = None,
    ):
        super().__init__("Quality & repair", parent)
        self.setObjectName("qualityRepairDock")
        self.setMinimumWidth(160)
        self.setAllowedAreas(Qt.DockWidgetArea.AllDockWidgetAreas)
        self.panel = QualityRepairPanel(
            session,
            self,
            viewport=viewport,
            host=host,
            language=language,
            theme_mode=theme_mode,
        )
        self.setWidget(self.panel)
        self.panel.repairApplied.connect(self.repairApplied.emit)
        self.apply_ui_language(self.panel.ui_language)

    def apply_theme_mode(self, mode: str) -> None:
        self.panel.apply_theme_mode(mode)

    def apply_ui_language(self, lang: str) -> None:
        self.panel.apply_ui_language(lang)
        self.setWindowTitle("품질 검사 · 자동 개선" if self.panel.ui_language == "ko" else "Quality & repair")

    def __getattr__(self, name: str):
        panel = self.__dict__.get("panel")
        if panel is not None and hasattr(panel, name):
            return getattr(panel, name)
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")
