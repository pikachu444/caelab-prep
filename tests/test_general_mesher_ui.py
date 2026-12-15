"""Offscreen PySide6 + VTK UI tests for Track B2 General CAD Mesher UX and MainWindow polish."""
from __future__ import annotations

import os
from pathlib import Path
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and Path(r"C:\Windows\Fonts").is_dir():
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

gmsh = pytest.importorskip("gmsh")
vtk = pytest.importorskip("vtk")

from caelab_prep.application import PrepSession
from caelab_prep.cae_core.errors import PrepError
from caelab_prep.ui.main_window import MainWindow
from caelab_prep.ui.mesh_workflow import MeshCandidateDialog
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


def _wait_dialog(dialog: MeshCandidateDialog, *, timeout: float = 120.0) -> None:
    end = time.monotonic() + timeout
    while dialog._task is not None and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.01)
    QApplication.processEvents()
    assert dialog._task is None, "MeshCandidateDialog worker timed out"


def _make_holed_step(path: Path) -> None:
    """Create a realistic holed block STEP CAD fixture (multi-feature 3D solid)."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        box = gmsh.model.occ.addBox(0, 0, 0, 20, 20, 12)
        cyl = gmsh.model.occ.addCylinder(10, 10, 0, 0, 0, 12, 3.5)
        gmsh.model.occ.cut([(3, box)], [(3, cyl)])
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


def _create_session_with_isolid1() -> tuple[PrepSession, str, str]:
    session = PrepSession()
    session.new_document("Holed Bracket Assembly", {"mass": "Mg", "length": "mm", "time": "s"})
    mat_id = session.create_material("Structural Steel S355", 7.85e-9, 210000.0, 0.3)["card_id"]
    sec_id = session.create_solid_property("Solid Isolid=1", element_family="hexa8")["card_id"]
    return session, mat_id, sec_id


def test_general_mesher_dimension_strategy_and_strict_ui_controls(tmp_path):
    session, _, _ = _create_session_with_isolid1()
    dialog = MeshCandidateDialog(
        session, enable_viewport=False, language="ko", theme_mode="dark",
        initial_source_kind="general_mesher",
    )
    try:
        dialog.show()
        QApplication.processEvents()
        assert dialog.source_kind.currentData() == "general_mesher"
        assert dialog.mode_tabs.currentIndex() == dialog.source_kind.currentIndex()
        assert dialog.general_dimension.currentData() == 3
        assert [dialog.general_strategy.itemData(i) for i in range(dialog.general_strategy.count())] == [
            "auto", "tet", "hex-dominant"
        ]
        assert dialog.general_calculix.isEnabled() is True
        assert dialog.advanced_panel.isVisible() is False

        # Switching to 2D filters strategies and disables CalculiX export
        choose(dialog.general_dimension, 2)
        assert [dialog.general_strategy.itemData(i) for i in range(dialog.general_strategy.count())] == [
            "quad-dominant", "tri"
        ]
        assert dialog.general_calculix.isChecked() is False
        assert dialog.general_calculix.isEnabled() is False

        # Switching back to 3D re-enables CalculiX and restores 3D strategies
        choose(dialog.general_dimension, 3)
        assert dialog.general_calculix.isEnabled() is True

        # Criteria profile "strict" checks & locks strict checkbox; None unchecks & disables
        choose(dialog.general_criteria_profile, "strict")
        assert dialog.general_criteria_strict.isChecked() is True
        assert dialog.general_criteria_strict.isEnabled() is False

        choose(dialog.general_criteria_profile, None)
        assert dialog.general_criteria_strict.isChecked() is False
        assert dialog.general_criteria_strict.isEnabled() is False

        choose(dialog.general_criteria_profile, "general_linear")
        assert dialog.general_criteria_strict.isEnabled() is True

        # Advanced drawer toggles output folder + seed cleanly
        QTest.mouseClick(dialog.advanced_toggle, Qt.MouseButton.LeftButton)
        assert dialog.advanced_panel.isVisible() is True
    finally:
        _cleanup(dialog)


def test_general_mesher_holed_hex_dominant_generate_inspect_preview_and_adopt(tmp_path):
    step_path = tmp_path / "holed_bracket.step"
    _make_holed_step(step_path)

    session, mat_id, sec_id = _create_session_with_isolid1()
    settings = QSettings(str(tmp_path / "ui.ini"), QSettings.Format.IniFormat)
    win = MainWindow(session, enable_viewport=True, settings=settings, theme_mode="light", ui_language="ko")
    win._allow_close = True
    try:
        win.show()
        win.setWindowState(Qt.WindowState.WindowNoState)
        win.resize(1440, 900)
        QApplication.processEvents()

        dialog = MeshCandidateDialog(
            session, win, enable_viewport=True, language="ko", theme_mode="light",
            initial_source_kind="general_mesher",
        )
        try:
            dialog.resize(1280, 860)
            dialog.show()
            QApplication.processEvents()

            stages_seen: list[tuple[str, int, int]] = []
            dialog.generationProgress.connect(lambda s, c, t: stages_seen.append((s, c, t)))

            dialog.source.setText(str(step_path))
            dialog.output.setText(str(tmp_path / "gen_runs"))
            choose(dialog.general_dimension, 3)
            choose(dialog.general_strategy, "hex-dominant")
            choose(dialog.general_order, 1)
            choose(dialog.general_msh_version, "4.1")
            dialog.general_calculix.setChecked(True)
            dialog.general_h_max_rel.accept_value("0.14")
            choose(dialog.general_criteria_profile, "general_linear")

            assert dialog.generate()
            _wait_dialog(dialog, timeout=120.0)
            assert dialog.candidate is not None, dialog.error.text()
            assert len(stages_seen) >= 4
            assert stages_seen[-1][0] == "verified"

            # Zero duplicate metric widgets: family_counts_label is hidden while quality table owns family breakdown
            assert dialog.readout_frame.isVisible() is True
            assert dialog.family_counts_label.isVisible() is False
            assert dialog.volume_error_label.isVisible() is True
            assert "상대 CAD 체적 오차:" in dialog.volume_error_label.text()
            assert "최소 스케일드 야코비안:" in dialog.jacobian_sicn_label.text()

            # Single clean family breakdown table (no empty columns)
            assert dialog.quality.rowCount() >= 1
            assert dialog.quality.isColumnHidden(3) is False
            headers = [dialog.quality.horizontalHeaderItem(c).text() for c in range(4)]
            assert headers == ["요소 계열", "개수", "비율", "최소 야코비안"]

            # Phase 2/3 contextual card shows hybrid fraction and criteria summary
            assert dialog.general_phase_card.isVisible() is True
            assert dialog.general_hybrid_label.isVisible() is True
            assert "육면체 체적 비율" in dialog.general_hybrid_label.text()
            assert dialog.general_criteria_label.isVisible() is True
            assert "general_linear" in dialog.general_criteria_label.text()
            assert dialog.general_high_order_label.isVisible() is False

            # Zero parser/internal jargon in visible labels
            for qlabel in dialog.findChildren(QLabel):
                if qlabel.isVisible() and qlabel.text():
                    low = qlabel.text().lower()
                    for forbidden in ("traceback", "mappingproxy", "stdout", "stderr"):
                        assert forbidden not in low, qlabel.text()

            # VTK viewport & inspection bar show element families
            assert dialog.viewport is not None
            assert sum(dialog.viewport.element_family_counts().values()) == len(dialog.candidate.cells)
            assert dialog.send_to_workspace_preview() is True
            assert win.viewport is not None
            assert sum(win.viewport.element_family_counts().values()) == len(dialog.candidate.cells)

            # Second generation inside the same dialog allocates a fresh subdir cleanly
            choose(dialog.general_strategy, "tet")
            assert dialog.generate()
            _wait_dialog(dialog, timeout=120.0)
            assert dialog.candidate is not None, dialog.error.text()

            # Adopt into PrepSession
            choose(dialog.material, mat_id)
            choose(dialog.section, sec_id)
            assert dialog.adopt_button.isEnabled() is True
            expected_count = len(dialog.candidate.native.elements)
            assert dialog.adopt() is True
            _wait_dialog(dialog, timeout=60.0)
            assert dialog.result is not None, dialog.error.text()
            assert session.describe()["element_count"] == expected_count
            session.undo()
            assert session.describe()["element_count"] == 0
            session.redo()
            assert session.describe()["element_count"] == expected_count
        finally:
            _cleanup(dialog)
    finally:
        _cleanup(win)


def test_general_mesher_order2_bernstein_card_and_cancellation(tmp_path):
    step_path = tmp_path / "holed_order2.step"
    _make_holed_step(step_path)

    session, _, _ = _create_session_with_isolid1()
    dialog = MeshCandidateDialog(
        session, enable_viewport=False, language="ko", theme_mode="dark",
        initial_source_kind="general_mesher",
    )
    try:
        dialog.show()
        dialog.source.setText(str(step_path))
        dialog.output.setText(str(tmp_path / "order2_runs"))
        choose(dialog.general_dimension, 3)
        choose(dialog.general_strategy, "tet")
        choose(dialog.general_order, 2)
        choose(dialog.general_msh_version, "2.2")
        dialog.general_calculix.setChecked(True)
        dialog.general_h_max_rel.accept_value("0.22")

        assert dialog.generate()
        _wait_dialog(dialog, timeout=120.0)
        assert dialog.candidate is not None, dialog.error.text()

        # Order-2 Bernstein certification readout is visible; CalculiX gate passes; Radioss adoption blocked
        assert dialog.general_phase_card.isVisible() is True
        assert dialog.general_high_order_label.isVisible() is True
        assert "Bernstein" in dialog.general_high_order_label.text()
        assert dialog.ccx_gate_badge.property("solverAdmissible") is True
        assert dialog.adopt_button.isEnabled() is False
        assert "1차 요소" in dialog.adopt_button.toolTip()

        # Direct cancellation handling clears busy state cleanly
        dialog._task = object()
        dialog._running(True)
        dialog._failed(PrepError("cancelled", "Meshing cancelled"))
        assert dialog._task is None
        assert dialog.generate_button.isEnabled() is True
        assert dialog.progress_widget.isVisible() is False
        assert "취소" in dialog.summary.text()
    finally:
        _cleanup(dialog)


def test_mainwindow_dark_icons_and_narrow_responsive_bars(tmp_path):
    session, mat_id, sec_id = _create_session_with_isolid1()
    settings = QSettings(str(tmp_path / "resp.ini"), QSettings.Format.IniFormat)
    win = MainWindow(session, enable_viewport=True, settings=settings, theme_mode="light", ui_language="ko")
    win._allow_close = True
    try:
        win.show()
        win.setWindowState(Qt.WindowState.WindowNoState)
        win.resize(900, 700)
        QApplication.processEvents()

        # Verify dark theme updates ModelTree icons (not light stroke)
        win.apply_theme_mode("dark")
        QApplication.processEvents()
        assert win.model_tree._theme_mode == "dark"
        mat_group = next(
            win.model_tree.model().item(r, 0)
            for r in range(win.model_tree.model().rowCount())
            if win.model_tree.model().item(r, 0).text() == "재료"
        )
        mat_icon_img = mat_group.child(0, 0).icon().pixmap(20, 20).toImage()
        bright_pixels = sum(
            1
            for y in range(mat_icon_img.height())
            for x in range(mat_icon_img.width())
            if mat_icon_img.pixelColor(x, y).alpha() > 80 and mat_icon_img.pixelColor(x, y).lightness() > 170
        )
        assert bright_pixels > 0

        # Verify ViewportInspectionBar wraps cleanly without "..." clipping at 900x700
        bar = win.viewport_inspection_bar
        for btn in (*bar.axis_buttons.values(), bar.flip_button, *bar.color_buttons.values()):
            text_w = btn.fontMetrics().horizontalAdvance(btn.text())
            assert btn.width() >= text_w, (btn.text(), btn.width(), text_w)

        # Verify bottom view toolbar switches to icon-only at narrow viewport width so pick_mode fits
        if win.viewport_frame.width() < 560:
            assert win._model_view_toolbar.toolButtonStyle() == Qt.ToolButtonStyle.ToolButtonIconOnly
            assert win.pick_mode.mapTo(win.viewport_frame, win.pick_mode.rect().bottomRight()).x() <= win.viewport_frame.width()
    finally:
        _cleanup(win)
