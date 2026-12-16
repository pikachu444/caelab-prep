"""Offscreen PySide6 tests for Phase UI-3 (HyperMesh-style stacked sidebar, floating 3D micro-panel, MeshParametersDialog, QualityRepairDialog, and CAE Korean terminology)."""
from __future__ import annotations

import os
from pathlib import Path
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and Path(r"C:\Windows\Fonts").is_dir():
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import numpy as np
import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QScrollArea, QTabBar, QToolBar

from caelab_mesher.reconstruction.mesh_controls import (
    CurvatureControl,
    EdgeDivisionControl,
    EntitySizingControl,
    FeatureProtectionControl,
    MeshControls,
    WasherControl,
)
from caelab_mesher.reconstruction.tet_optimizer import TetComplex
from caelab_prep.application import PrepSession
from caelab_prep.ui.main_window import MainWindow
from caelab_prep.ui.mesh_controls_dock import MeshControlsDock, MeshParametersDialog
from caelab_prep.ui.mesh_micro_panel import MeshMicroPanel
from caelab_prep.ui.mesh_workflow import MeshCandidateDialog, MeshCandidatePanel
from caelab_prep.ui.quality_repair_dock import QualityRepairDialog, QualityRepairDock
from test_mesh_workflow_ui import choose

pytestmark = pytest.mark.usefixtures("qt_widgets")


def _cleanup(widget) -> None:
    if hasattr(widget, "viewport") and getattr(widget, "viewport", None) is not None:
        if hasattr(widget.viewport, "shutdown"):
            widget.viewport.shutdown()
    if hasattr(widget, "_allow_close"):
        widget._allow_close = True
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _make_holed_bracket_step(path: Path) -> Path:
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        box = gmsh.model.occ.addBox(0, 0, 0, 20, 20, 10)
        cyl = gmsh.model.occ.addCylinder(10, 10, 0, 0, 0, 10, 3.5)
        gmsh.model.occ.cut([(3, box)], [(3, cyl)])
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    return path


def _make_perturbed_cube_tet_complex() -> TetComplex:
    """Build a valid 8-corner + 1-interior-vertex Tet4 complex with skewed/failing tets."""
    pts = np.array(
        [
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [1.0, 1.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
            [1.0, 0.0, 1.0],
            [1.0, 1.0, 1.0],
            [0.0, 1.0, 1.0],
            [0.5, 0.5, 0.04],  # skewed close to z=0 face -> poor quality, positive det
        ],
        dtype=float,
    )
    quads = [
        (0, 3, 2, 1),
        (4, 5, 6, 7),
        (0, 1, 5, 4),
        (2, 3, 7, 6),
        (0, 4, 7, 3),
        (1, 2, 6, 5),
    ]
    tets = []
    for a, b, c, d in quads:
        tets.append((a, b, c, 8))
        tets.append((a, c, d, 8))
    arr = np.asarray(tets, dtype=np.int64)
    for idx in range(len(arr)):
        p = pts[arr[idx]]
        if np.linalg.det(p[1:] - p[0]) < 0:
            arr[idx] = [arr[idx][0], arr[idx][2], arr[idx][1], arr[idx][3]]
    return TetComplex(pts, arr)


def test_mesh_candidate_dialog_backward_compat_and_single_scroll_area():
    session = PrepSession()
    session.new_document("Compat", {"mass": "Mg", "length": "mm", "time": "s"})
    session.create_material("Steel", 7.85e-9, 210000.0, 0.3)
    session.create_solid_property("Solid")

    dialog = MeshCandidateDialog(session, enable_viewport=False, language="ko", theme_mode="dark")
    try:
        required_attrs = (
            "mode_tabs", "source_kind", "source", "output",
            "general_unit", "general_dimension", "general_strategy",
            "general_order", "general_msh_version", "general_calculix",
            "general_h_max_rel", "general_deviation", "general_gradation",
            "general_seed", "general_criteria_profile", "general_criteria_strict",
            "quality", "readout_frame", "general_phase_card",
            "length", "material", "section", "replace",
            "replacement_details", "replacement_reviewed",
            "generate_button", "cancel_job", "adopt_button",
            "review_button", "close_button", "error", "summary",
        )
        for attr in required_attrs:
            assert hasattr(dialog, attr), f"Missing backward-compat attribute: {attr}"

        assert isinstance(dialog.mesh_candidate_panel, MeshCandidatePanel)
        scrolls = dialog.findChildren(QScrollArea)
        assert len(scrolls) == 1
        assert scrolls[0] is dialog.results_scroll

        ancestors = []
        cur = dialog.replacement_reviewed.parentWidget()
        while cur is not None:
            if isinstance(cur, QScrollArea):
                ancestors.append(cur)
            cur = cur.parentWidget()
        assert ancestors == [dialog.results_scroll]
    finally:
        _cleanup(dialog)


def test_mesh_parameters_validation_left_browser_sync_and_options_propagation(tmp_path, monkeypatch):
    dlg = MeshParametersDialog(language="ko", theme_mode="dark")
    compat_dock = MeshControlsDock(language="ko", theme_mode="dark")
    try:
        assert isinstance(dlg, QDialog)
        assert dlg.objectName() == "meshParametersDialog"
        assert compat_dock.objectName() == "meshControlsDock"
        assert dlg.current_controls() is None

        # Verify plain Korean CAE terminology & absence of banned jargon
        tab_labels = [dlg.rule_tabs.tabText(i) for i in range(5)]
        assert tab_labels == ["모서리 분할", "홀 동심층", "곡률 세분화", "파트·면 크기", "형상 보존"]
        assert "적용된 국부 크기 규칙" in dlg.rules_label.text()
        all_texts = " ".join(lbl.text() for lbl in dlg.findChildren(QLabel))
        for banned in ("활성 제어 목록", "캐비티 예산"):
            assert banned not in all_texts

        # 1. EdgeDivisionControl (range + progression + bias)
        dlg.edge_tags_edit.setText("1, 3-4")
        choose(dlg.edge_mode_combo, "divisions")
        dlg.edge_divisions_edit.accept_value("12")
        choose(dlg.edge_distribution_combo, "progression")
        dlg.edge_bias_edit.accept_value("1.25")
        assert dlg.add_edge_division() is True
        assert dlg.error_label.text() == ""

        # Invalid duplicate edge constraint (edge 3) on Hole Washer -> clean error
        dlg.washer_edge_tags_edit.setText("3")
        assert dlg.add_washer() is False
        assert dlg.error_label.text() != ""
        assert len(dlg.current_controls().edge_divisions) == 1
        assert len(dlg.current_controls().washers) == 0

        # Valid WasherControl on edge 2
        dlg.washer_edge_tags_edit.setText("2")
        dlg.washer_circ_divs_edit.accept_value("16")
        dlg.washer_layers_edit.accept_value("2")
        dlg.washer_width_ratio_edit.accept_value("0.5")
        assert dlg.add_washer() is True
        assert dlg.error_label.text() == ""

        # CurvatureControl (global)
        choose(dlg.curv_scope_combo, None)
        dlg.curv_max_angle_edit.accept_value("15.0")
        dlg.curv_min_elems_edit.accept_value("18")
        assert dlg.add_curvature() is True

        # EntitySizingControl
        choose(dlg.entity_dim_combo, 2)
        dlg.entity_tags_edit.setText("1, 2")
        dlg.entity_h_max_edit.accept_value("0.04")
        dlg.entity_h_min_edit.accept_value("0.01")
        dlg.entity_gradation_edit.accept_value("0.2")
        assert dlg.add_entity_sizing() is True

        # Invalid FeatureProtectionControl (angle >= 180)
        dlg.protection_angle_edit.accept_value("190")
        assert dlg.apply_protection() is False
        assert dlg.error_label.text() != ""

        # Valid FeatureProtectionControl
        dlg.protection_angle_edit.accept_value("32")
        dlg.protection_locked_edit.setText("1:5, 2:3")
        assert dlg.apply_protection() is True
        assert dlg.error_label.text() == ""

        controls = dlg.current_controls()
        assert isinstance(controls, MeshControls)
        assert isinstance(controls.edge_divisions[0], EdgeDivisionControl)
        assert controls.edge_divisions[0].edge_tags == (1, 3, 4)
        assert isinstance(controls.washers[0], WasherControl)
        assert isinstance(controls.curvature[0], CurvatureControl)
        assert isinstance(controls.entity_sizing[0], EntitySizingControl)
        assert isinstance(controls.protection, FeatureProtectionControl)
        assert controls.protection.locked_entities == ((1, 5), (2, 3))
        assert dlg.rules_table.rowCount() == 5

        dlg.rules_table.selectRow(0)
        assert dlg.remove_selected_rule() is True
        assert dlg.rules_table.rowCount() == 4
        assert len(dlg.current_controls().edge_divisions) == 0

        # Verify sync to left browser "국부 메시 (4)" tab, 3D MicroPanel chip, and GeneralMeshOptions.controls
        session = PrepSession()
        session.new_document("CtrlProp", {"mass": "Mg", "length": "mm", "time": "s"})
        win = MainWindow(session, enable_viewport=False, ui_language="ko")
        try:
            win.setWindowState(Qt.WindowState.WindowNoState)
            win.resize(1440, 900)
            win.show()
            QApplication.processEvents()
            win.mesh_parameters_dialog.set_controls(dlg.current_controls())
            win.mesh_workflow.general_mesh_action.trigger()
            QApplication.processEvents()
            assert win.mesh_micro_panel.isVisible() is True
            assert "4건" in win.mesh_micro_panel.rules_chip.text()
            assert "4" in win.browser_tabs.tabText(1)
            assert win.local_rules_table.rowCount() == 4
            assert "4건" in win.mesh_candidate_panel.general_controls_badge.text()

            captured = {}
            import caelab_prep.application.general_mesher as gm

            def _fake_generate(source_path, output_dir, options=None, **_kwargs):
                captured["options"] = options
                raise RuntimeError("stop-after-capture")

            monkeypatch.setattr(gm, "generate_general_mesh_candidate", _fake_generate)
            win.mesh_micro_panel.cad_path_edit.setText(str(tmp_path / "dummy.step"))
            win.mesh_candidate_panel.output.setText(str(tmp_path / "runs"))
            win.mesh_micro_panel.generate_button.click()
            deadline = time.monotonic() + 10.0
            while win.mesh_candidate_panel._task is not None and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.01)
            QApplication.processEvents()
            assert "options" in captured
            assert captured["options"].controls == win.mesh_parameters_dialog.current_controls()
        finally:
            _cleanup(win)
    finally:
        _cleanup(dlg)
        _cleanup(compat_dock)


def test_stacked_layout_micro_panel_live_3d_preview_and_adopt(tmp_path):
    step_path = _make_holed_bracket_step(tmp_path / "bracket.step")
    session = PrepSession()
    session.new_document("BracketPlanA", {"mass": "Mg", "length": "mm", "time": "s"})
    mat = session.create_material("Steel", 7.85e-9, 210000.0, 0.3)["card_id"]
    sec = session.create_solid_property("Solid")["card_id"]

    win = MainWindow(session, enable_viewport=True, ui_language="ko", theme_mode="dark")
    try:
        win.setWindowState(Qt.WindowState.WindowNoState)
        win.resize(1440, 900)
        win.show()
        QApplication.processEvents()

        # 시안 A: Left 1-column stack (properties below model), >= 72% 3D viewport, 0 permanent right dock
        assert win.properties_dock.geometry().top() >= win.model_dock.geometry().bottom() - 2
        assert win.viewport_frame.width() >= 0.72 * win.width()
        initial_vp_w = win.viewport_frame.width()

        # Inspector layout menu switching (beside -> floating -> below)
        win.inspector_beside_action.trigger()
        QApplication.processEvents()
        assert win.properties_dock.geometry().left() > win.model_dock.geometry().left()
        win.inspector_floating_action.trigger()
        QApplication.processEvents()
        assert win.properties_dock.isFloating() is True
        win.inspector_below_action.trigger()
        QApplication.processEvents()
        assert win.properties_dock.isFloating() is False
        assert win.properties_dock.geometry().top() >= win.model_dock.geometry().bottom() - 2
        assert win.viewport_frame.width() >= 0.72 * win.width()

        # All floating panels hidden at startup
        assert isinstance(win.mesh_micro_panel, MeshMicroPanel)
        assert win.mesh_micro_panel.isVisible() is False
        assert isinstance(win.mesh_parameters_dialog, MeshParametersDialog)
        assert win.mesh_parameters_dialog.isVisible() is False
        assert isinstance(win.quality_repair_dialog, QualityRepairDialog)
        assert win.quality_repair_dialog.isVisible() is False

        # Trigger CAD 메시 생성 -> opens sleek floating 3D micro-panel WITHOUT shrinking 3D viewport
        win.mesh_workflow.general_mesh_action.trigger()
        QApplication.processEvents()
        assert win.mesh_micro_panel.isVisible() is True
        assert win.viewport_frame.width() == initial_vp_w
        assert win.mesh_micro_panel.parentWidget() is win.viewport_frame

        # Add curvature control via floating MeshParametersDialog and verify live sync everywhere
        win.mesh_micro_panel.params_button.click()
        QApplication.processEvents()
        assert win.mesh_parameters_dialog.isVisible() is True
        win.mesh_parameters_dialog.curv_max_angle_edit.accept_value("20")
        assert win.mesh_parameters_dialog.add_curvature() is True
        assert "1건" in win.mesh_micro_panel.rules_chip.text()
        assert "1" in win.browser_tabs.tabText(1)
        win.mesh_parameters_dialog.hide()

        # Configure micro-panel and run real CAD mesh generation
        micro = win.mesh_micro_panel
        panel = win.mesh_candidate_panel
        micro.cad_path_edit.setText(str(step_path))
        panel.output.setText(str(tmp_path / "dock_runs"))
        choose(micro.dimension_combo, 3)
        choose(micro.strategy_combo, "tet")
        micro.h_rel_edit.accept_value("0.22")
        QApplication.processEvents()
        assert panel.general_strategy.currentData() == "tet"

        micro.generate_button.click()
        deadline = time.monotonic() + 120.0
        while panel._task is not None and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.01)
        QApplication.processEvents()
        assert panel._task is None and panel.candidate is not None, panel.error.text()
        assert win._candidate_preview is not None
        assert win.viewport._visible_cell_count > 0
        assert micro.adopt_button.isEnabled() is True

        # Adopt candidate directly from floating candidate dialog / micro-panel
        choose(panel.material, mat)
        choose(panel.section, sec)
        assert panel.adopt() is True
        deadline = time.monotonic() + 30.0
        while panel._task is not None and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.01)
        QApplication.processEvents()
        assert session.describe()["element_count"] > 0
        assert win._candidate_preview is None
        assert win.viewport._visible_cell_count > 0

        # QualityRepairDialog opens non-modally without shrinking viewport
        win.quality_repair_action.trigger()
        QApplication.processEvents()
        assert win.quality_repair_dialog.isVisible() is True
        assert win.quality_repair_dialog._complex is not None
        assert win.quality_repair_dialog.fix_quality_button.isEnabled() is True
        assert win.viewport_frame.width() == initial_vp_w
    finally:
        _cleanup(win)


def test_quality_repair_dialog_fix_quality_remesh_and_cae_terminology():
    session = PrepSession()
    session.new_document("EmptyDoc", {"mass": "Mg", "length": "mm", "time": "s"})
    win = MainWindow(session, enable_viewport=True, ui_language="ko", theme_mode="dark")
    compat_qdock = QualityRepairDock(session, language="ko", theme_mode="dark")
    try:
        win.setWindowState(Qt.WindowState.WindowNoState)
        win.resize(1440, 900)
        win.show()
        QApplication.processEvents()

        assert compat_qdock.objectName() == "qualityRepairDock"

        # Empty model surfaces clear guidance & disables repair buttons
        win.quality_repair_action.trigger()
        QApplication.processEvents()
        qdlg = win.quality_repair_dialog
        assert qdlg.isVisible() is True
        assert qdlg.fix_quality_button.isEnabled() is False
        assert qdlg.reconstruct_cavity_button.isEnabled() is False
        assert "Tet4" in qdlg.guidance_label.text()
        assert qdlg.reconstruct_cavity_button.text() == "선택 주변 재메시"
        assert "확장 층" in qdlg._rings_cap.text()
        assert "캐비티 예산" not in qdlg._params_lbl.text()

        # Bind skewed TetComplex -> inspects failing elements and repairs via fix_quality
        cx = _make_perturbed_cube_tet_complex()
        qdlg.set_complex(cx, label="Skewed cube")
        QApplication.processEvents()
        assert qdlg.fix_quality_button.isEnabled() is True
        assert qdlg.elements_table.rowCount() >= 1
        before_qi = float(qdlg._last_evaluation["quality_index"])
        before_off = int(qdlg._last_evaluation["off_count"])
        assert before_off > 0

        # Local remesh without seed when none selected -> clean inline error
        qdlg.seed_elements_edit.clear()
        qdlg.elements_table.clearSelection()
        assert qdlg.run_reconstruct_cavity() is None
        assert qdlg.error_label.text() != ""

        # Run fix_quality -> improves quality_index and reduces failing tets
        qdlg.allow_flips_check.setChecked(True)
        qdlg.allow_smoothing_check.setChecked(True)
        qdlg.max_work_edit.accept_value("64")
        res_fix = qdlg.run_fix_quality()
        QApplication.processEvents()
        assert res_fix is not None
        assert qdlg.error_label.text() == ""
        assert res_fix.after_evaluation["quality_index"] < before_qi
        assert res_fix.after_evaluation["off_count"] <= before_off
        assert "→" in qdlg.before_after_label.text()
        assert win._candidate_preview is not None

        # Run reconstruct_cavity ("선택 주변 재메시") on seed element 1 with rings=1
        qdlg.seed_elements_edit.setText("1")
        qdlg.rings_edit.accept_value("1")
        res_cav = qdlg.run_reconstruct_cavity()
        QApplication.processEvents()
        assert res_cav is not None
        assert qdlg.error_label.text() == ""
    finally:
        _cleanup(compat_qdock)
        _cleanup(win)


def test_ribbon_wiring_and_theme_language_propagation():
    session = PrepSession()
    session.new_document("RibbonUI3", {"mass": "Mg", "length": "mm", "time": "s"})
    win = MainWindow(session, enable_viewport=False, ui_language="ko", theme_mode="dark")
    try:
        win.setWindowState(Qt.WindowState.WindowNoState)
        win.resize(1440, 900)
        win.show()
        QApplication.processEvents()

        tabs = win.findChild(QTabBar, "prepModeTabs")
        ctx = win.findChild(QToolBar, "prepContextBar")
        assert tabs is not None and ctx is not None

        tabs.setCurrentIndex(2)
        QApplication.processEvents()
        mesh_actions = ctx.actions()
        assert win.mesh_controls_action in mesh_actions
        assert win.mesh_workflow.general_mesh_action in mesh_actions

        tabs.setCurrentIndex(4)
        QApplication.processEvents()
        qual_actions = ctx.actions()
        assert win.quality_repair_action in qual_actions

        win.mesh_controls_action.trigger()
        QApplication.processEvents()
        assert win.mesh_parameters_dialog.isVisible() is True

        win.quality_repair_action.trigger()
        QApplication.processEvents()
        assert win.quality_repair_dialog.isVisible() is True

        # Switch theme Light & language EN dynamically
        win.apply_theme_mode("light")
        win.apply_ui_language("en")
        QApplication.processEvents()
        assert "Mesh parameters" in win.mesh_parameters_dialog.windowTitle()
        assert "Quality check & repair" in win.quality_repair_dialog.windowTitle()
        assert "Mesh candidate" in win.mesh_candidate_dialog.windowTitle()
        assert win.mesh_parameters_dialog.panel.theme_mode == "light"
        assert win.quality_repair_dialog.panel.theme_mode == "light"
        assert win.mesh_micro_panel.theme_mode == "light"
        assert win.mesh_candidate_panel.theme_mode == "light"
        assert win.browser_tabs.tabText(0) == "Model"
        assert "Mesh rules" in win.browser_tabs.tabText(1)
    finally:
        _cleanup(win)
