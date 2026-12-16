"""Offscreen PySide6 tests for Phase UI-3: docked MeshCandidatePanel, MeshControlsDock, QualityRepairDock, and 8-mode ribbon."""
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
from PySide6.QtWidgets import QApplication, QDockWidget, QScrollArea, QTabBar, QToolBar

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
from caelab_prep.ui.mesh_controls_dock import MeshControlsDock
from caelab_prep.ui.mesh_workflow import MeshCandidateDialog, MeshCandidatePanel
from caelab_prep.ui.quality_repair_dock import QualityRepairDock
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
    # 12 tets: 2 per cube face pointing to interior node 8 (oriented for positive det)
    quads = [
        (0, 3, 2, 1),  # z=0 (outward normal -z)
        (4, 5, 6, 7),  # z=1 (outward normal +z)
        (0, 1, 5, 4),  # y=0
        (2, 3, 7, 6),  # y=1
        (0, 4, 7, 3),  # x=0
        (1, 2, 6, 5),  # x=1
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

        # Verify results_scroll is the ONLY QScrollArea ancestor of replacement_reviewed
        ancestors = []
        cur = dialog.replacement_reviewed.parentWidget()
        while cur is not None:
            if isinstance(cur, QScrollArea):
                ancestors.append(cur)
            cur = cur.parentWidget()
        assert ancestors == [dialog.results_scroll]
    finally:
        _cleanup(dialog)


def test_mesh_controls_dock_all_rules_validation_and_options_propagation(tmp_path, monkeypatch):
    dock = MeshControlsDock(language="ko", theme_mode="dark")
    try:
        assert dock.objectName() == "meshControlsDock"
        assert dock.current_controls() is None

        # 1. EdgeDivisionControl (range + progression + bias)
        dock.edge_tags_edit.setText("1, 3-4")
        choose(dock.edge_mode_combo, "divisions")
        dock.edge_divisions_edit.accept_value("12")
        choose(dock.edge_distribution_combo, "progression")
        dock.edge_bias_edit.accept_value("1.25")
        assert dock.add_edge_division() is True
        assert dock.error_label.text() == ""

        # Invalid duplicate edge constraint (edge 3 already in EdgeDivision) on Washer -> must fail cleanly
        dock.washer_edge_tags_edit.setText("3")
        assert dock.add_washer() is False
        assert dock.error_label.text() != ""
        assert len(dock.current_controls().edge_divisions) == 1
        assert len(dock.current_controls().washers) == 0

        # Valid WasherControl on edge 2
        dock.washer_edge_tags_edit.setText("2")
        dock.washer_circ_divs_edit.accept_value("16")
        dock.washer_layers_edit.accept_value("2")
        dock.washer_width_ratio_edit.accept_value("0.5")
        assert dock.add_washer() is True
        assert dock.error_label.text() == ""

        # CurvatureControl (global)
        choose(dock.curv_scope_combo, None)
        dock.curv_max_angle_edit.accept_value("15.0")
        dock.curv_min_elems_edit.accept_value("18")
        assert dock.add_curvature() is True

        # EntitySizingControl
        choose(dock.entity_dim_combo, 2)
        dock.entity_tags_edit.setText("1, 2")
        dock.entity_h_max_edit.accept_value("0.04")
        dock.entity_h_min_edit.accept_value("0.01")
        dock.entity_gradation_edit.accept_value("0.2")
        assert dock.add_entity_sizing() is True

        # Invalid FeatureProtectionControl (angle >= 180)
        dock.protection_angle_edit.accept_value("190")
        assert dock.apply_protection() is False
        assert dock.error_label.text() != ""

        # Valid FeatureProtectionControl
        dock.protection_angle_edit.accept_value("32")
        dock.protection_locked_edit.setText("1:5, 2:3")
        assert dock.apply_protection() is True
        assert dock.error_label.text() == ""

        controls = dock.current_controls()
        assert isinstance(controls, MeshControls)
        assert isinstance(controls.edge_divisions[0], EdgeDivisionControl)
        assert controls.edge_divisions[0].edge_tags == (1, 3, 4)
        assert isinstance(controls.washers[0], WasherControl)
        assert isinstance(controls.curvature[0], CurvatureControl)
        assert isinstance(controls.entity_sizing[0], EntitySizingControl)
        assert isinstance(controls.protection, FeatureProtectionControl)
        assert controls.protection.locked_entities == ((1, 5), (2, 3))
        assert dock.rules_table.rowCount() == 5

        # Remove one rule and verify controls update
        dock.rules_table.selectRow(0)
        assert dock.remove_selected_rule() is True
        assert dock.rules_table.rowCount() == 4
        assert len(dock.current_controls().edge_divisions) == 0

        # Verify propagation into GeneralMeshOptions.controls on MainWindow docked panel
        session = PrepSession()
        session.new_document("CtrlProp", {"mass": "Mg", "length": "mm", "time": "s"})
        win = MainWindow(session, enable_viewport=False, ui_language="ko")
        try:
            win.setWindowState(Qt.WindowState.WindowNoState)
            win.resize(1280, 800)
            win.show()
            QApplication.processEvents()
            win.mesh_controls_dock.set_controls(dock.current_controls())
            win.mesh_workflow.general_mesh_action.trigger()
            QApplication.processEvents()
            assert win.mesh_candidate_dock.isVisible() is True
            assert "4개" in win.mesh_candidate_panel.general_controls_badge.text()

            captured = {}
            import caelab_prep.application.general_mesher as gm

            def _fake_generate(source_path, output_dir, options=None, **_kwargs):
                captured["options"] = options
                raise RuntimeError("stop-after-capture")

            monkeypatch.setattr(gm, "generate_general_mesh_candidate", _fake_generate)
            win.mesh_candidate_panel.source.setText(str(tmp_path / "dummy.step"))
            win.mesh_candidate_panel.output.setText(str(tmp_path / "runs"))
            assert win.mesh_candidate_panel.generate() is True
            deadline = time.monotonic() + 10.0
            while win.mesh_candidate_panel._task is not None and time.monotonic() < deadline:
                QApplication.processEvents()
                time.sleep(0.01)
            QApplication.processEvents()
            assert "options" in captured
            assert captured["options"].controls == win.mesh_controls_dock.current_controls()
        finally:
            _cleanup(win)
    finally:
        _cleanup(dock)


def test_non_modal_mesh_candidate_dock_shares_central_viewport_and_adopts(tmp_path):
    step_path = _make_holed_bracket_step(tmp_path / "bracket.step")
    session = PrepSession()
    session.new_document("BracketDocked", {"mass": "Mg", "length": "mm", "time": "s"})
    mat = session.create_material("Steel", 7.85e-9, 210000.0, 0.3)["card_id"]
    sec = session.create_solid_property("Solid")["card_id"]

    win = MainWindow(session, enable_viewport=True, ui_language="ko", theme_mode="dark")
    try:
        win.setWindowState(Qt.WindowState.WindowNoState)
        win.resize(1440, 900)
        win.show()
        QApplication.processEvents()

        assert isinstance(win.mesh_candidate_dock, QDockWidget)
        assert win.mesh_candidate_dock.objectName() == "meshCandidateDock"
        assert win.dockWidgetArea(win.mesh_candidate_dock) == Qt.DockWidgetArea.RightDockWidgetArea
        assert win.mesh_candidate_dock.isHidden() is True

        # Trigger "범용 CAD 메시" -> opens non-modal docked panel sharing central viewport
        win.mesh_workflow.general_mesh_action.trigger()
        QApplication.processEvents()
        assert win.mesh_candidate_dock.isVisible() is True
        assert win.mesh_candidate_panel.source_kind.currentData() == "general_mesher"
        assert win.mesh_candidate_panel.close_button.isVisible() is False

        # Add a global curvature control in MeshControlsDock and verify badge updates
        win.mesh_controls_dock.curv_max_angle_edit.accept_value("20")
        assert win.mesh_controls_dock.add_curvature() is True
        assert "1개" in win.mesh_candidate_panel.general_controls_badge.text()

        # Generate real CAD mesh inside docked panel
        panel = win.mesh_candidate_panel
        panel.source.setText(str(step_path))
        panel.output.setText(str(tmp_path / "dock_runs"))
        choose(panel.general_dimension, 3)
        choose(panel.general_strategy, "tet")
        panel.general_h_max_rel.accept_value("0.22")

        assert panel.generate() is True
        deadline = time.monotonic() + 120.0
        while panel._task is not None and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.01)
        QApplication.processEvents()
        assert panel._task is None and panel.candidate is not None, panel.error.text()

        # Candidate preview is rendered directly in MainWindow's central viewport
        assert win._candidate_preview is not None
        assert win.viewport is not None
        assert win.viewport._visible_cell_count > 0

        # Adopt candidate non-modally: model updates, dock remains non-modal & alive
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

        # QualityRepairDock picks up the adopted Tet4 mesh cleanly
        win.quality_repair_action.trigger()
        QApplication.processEvents()
        assert win.quality_repair_dock.isVisible() is True
        assert win.quality_repair_dock._complex is not None
        assert win.quality_repair_dock.fix_quality_button.isEnabled() is True
    finally:
        _cleanup(win)


def test_quality_repair_dock_fix_quality_cavity_and_empty_guidance():
    session = PrepSession()
    session.new_document("EmptyDoc", {"mass": "Mg", "length": "mm", "time": "s"})
    win = MainWindow(session, enable_viewport=True, ui_language="ko", theme_mode="dark")
    try:
        win.setWindowState(Qt.WindowState.WindowNoState)
        win.resize(1440, 900)
        win.show()
        QApplication.processEvents()

        # Empty model surfaces clear guidance & disables repair buttons
        win.quality_repair_action.trigger()
        QApplication.processEvents()
        qdock = win.quality_repair_dock
        assert qdock.isVisible() is True
        assert qdock.fix_quality_button.isEnabled() is False
        assert qdock.reconstruct_cavity_button.isEnabled() is False
        assert "Tet4" in qdock.guidance_label.text()

        # Bind skewed TetComplex -> inspects failing elements and repairs via fix_quality
        cx = _make_perturbed_cube_tet_complex()
        qdock.set_complex(cx, label="Skewed cube")
        QApplication.processEvents()
        assert qdock.fix_quality_button.isEnabled() is True
        assert qdock.elements_table.rowCount() >= 1
        before_qi = float(qdock._last_evaluation["quality_index"])
        before_off = int(qdock._last_evaluation["off_count"])
        assert before_off > 0

        # Cavity repair without seed when none selected -> clean inline error
        qdock.seed_elements_edit.clear()
        qdock.elements_table.clearSelection()
        assert qdock.run_reconstruct_cavity() is None
        assert qdock.error_label.text() != ""

        # Run fix_quality (with smoothing + flips) -> improves quality_index and reduces failing tets
        qdock.allow_flips_check.setChecked(True)
        qdock.allow_smoothing_check.setChecked(True)
        qdock.max_work_edit.accept_value("64")
        res_fix = qdock.run_fix_quality()
        QApplication.processEvents()
        assert res_fix is not None
        assert qdock.error_label.text() == ""
        assert res_fix.after_evaluation["quality_index"] < before_qi
        assert res_fix.after_evaluation["off_count"] <= before_off
        assert "→" in qdock.before_after_label.text()
        assert win._candidate_preview is not None

        # Run reconstruct_cavity on seed element 1 with rings=1
        qdock.seed_elements_edit.setText("1")
        qdock.rings_edit.accept_value("1")
        res_cav = qdock.run_reconstruct_cavity()
        QApplication.processEvents()
        assert res_cav is not None
        assert qdock.error_label.text() == ""
    finally:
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

        # Mesh Generate tab (index 2) includes Mesh Controls & General CAD
        tabs.setCurrentIndex(2)
        QApplication.processEvents()
        mesh_actions = ctx.actions()
        assert win.mesh_controls_action in mesh_actions
        assert win.mesh_workflow.general_mesh_action in mesh_actions

        # Quality · Repair tab (index 4) includes Quality Repair
        tabs.setCurrentIndex(4)
        QApplication.processEvents()
        qual_actions = ctx.actions()
        assert win.quality_repair_action in qual_actions

        # Triggering ribbon actions opens/raises corresponding right docks
        win.mesh_controls_action.trigger()
        QApplication.processEvents()
        assert win.mesh_controls_dock.isVisible() is True

        win.quality_repair_action.trigger()
        QApplication.processEvents()
        assert win.quality_repair_dock.isVisible() is True

        # Switch theme Light & language EN dynamically
        win.apply_theme_mode("light")
        win.apply_ui_language("en")
        QApplication.processEvents()
        assert win.mesh_candidate_dock.windowTitle() == "Mesh generator"
        assert win.mesh_controls_dock.windowTitle() == "Mesh controls"
        assert win.quality_repair_dock.windowTitle() == "Quality & repair"
        assert win.mesh_controls_dock.panel.theme_mode == "light"
        assert win.quality_repair_dock.panel.theme_mode == "light"
        assert win.mesh_candidate_panel.theme_mode == "light"
    finally:
        _cleanup(win)
