"""Offscreen PySide6 tests for Phase UI-1 + Phase UI-2 engineering chrome, ribbon, and CalculiX GUI export."""
from __future__ import annotations

import os
from pathlib import Path
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt" and Path(r"C:\Windows\Fonts").is_dir():
    os.environ.setdefault("QT_QPA_FONTDIR", r"C:\Windows\Fonts")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QSettings, Qt
from PySide6.QtWidgets import QApplication, QMessageBox, QTabBar, QToolBar, QToolButton, QWidget

from caelab_prep.application import PrepSession
from caelab_prep.ui import main_window
from caelab_prep.ui.main_window import MainWindow
from caelab_prep.ui.mesh_workflow import MeshCandidateDialog
from caelab_prep.ui.reference_profiles import PROFILES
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


def test_default_dark_theme_toggle_and_isolated_persistence(tmp_path, monkeypatch):
    monkeypatch.delenv("CAELAB_THEME_MODE", raising=False)
    monkeypatch.delenv("CAELAB_UI_LANGUAGE", raising=False)
    ini_path = tmp_path / "prep_theme.ini"

    s1 = QSettings(str(ini_path), QSettings.Format.IniFormat)
    s1.setFallbacksEnabled(False)
    win1 = MainWindow(enable_viewport=False, settings=s1)
    try:
        assert win1.theme_mode == "dark"
        assert win1.dark_theme_action.isChecked() is True
        assert "#141920" in win1.styleSheet()
        assert "#151b23" in win1.styleSheet()

        win1.dark_theme_action.trigger()
        QApplication.processEvents()
        assert win1.theme_mode == "light"
        assert win1.dark_theme_action.isChecked() is False
        assert "#dbe1e7" in win1.styleSheet()
    finally:
        _cleanup(win1)

    s2 = QSettings(str(ini_path), QSettings.Format.IniFormat)
    s2.setFallbacksEnabled(False)
    win2 = MainWindow(enable_viewport=False, settings=s2)
    try:
        assert win2.theme_mode == "light"
        assert win2.dark_theme_action.isChecked() is False
    finally:
        _cleanup(win2)


def test_beidprep_tabular_property_grid_and_compact_rows():
    assert PROFILES["beidprep"].property_mode == "columns"

    session = PrepSession()
    session.open_rad(Path(__file__).resolve().parents[1] / "examples/rad/solid_blocks_0000.rad")
    win = MainWindow(session, enable_viewport=False, ui_language="ko")
    try:
        win.setWindowState(Qt.WindowState.WindowNoState)
        win.resize(1360, 900)
        win.show()
        QApplication.processEvents()

        mat = next(card for card in session.list_cards() if card["keyword"].startswith("/MAT/"))
        assert win.select_card(mat["id"])
        QApplication.processEvents()

        editor = win.property_editor
        assert editor.presentation == "columns"
        assert editor.column_header.isVisible() is True
        headers = [editor._header_model.headerData(i, Qt.Orientation.Horizontal) for i in range(3)]
        assert headers == ["항목", "값", "단위"]

        rows = editor.findChildren(QWidget, "propertyRow")
        assert rows
        for row in rows:
            assert row.property("tabular") is True
            assert row.height() <= 30
            for index, cell in enumerate((row.label, row.value_cell, row.unit_cell)):
                x = cell.mapTo(editor.scroll.viewport(), QPoint()).x()
                assert x == editor.column_header.sectionViewportPosition(index)
                assert cell.width() == editor.column_header.sectionSize(index)
            if row.unit_widget is not None and hasattr(row.unit_widget, "wordWrap"):
                assert row.unit_widget.wordWrap() is True
    finally:
        _cleanup(win)


def test_eight_mode_ribbon_localization_and_calculix_gui_export(tmp_path, monkeypatch):
    monkeypatch.delenv("CAELAB_THEME_MODE", raising=False)
    monkeypatch.delenv("CAELAB_UI_LANGUAGE", raising=False)

    session = PrepSession()
    session.new_document("EmptyModel", {"mass": "Mg", "length": "mm", "time": "s"})
    win = MainWindow(session, enable_viewport=False, ui_language="ko")
    try:
        win.setWindowState(Qt.WindowState.WindowNoState)
        win.resize(1440, 900)
        win.show()
        QApplication.processEvents()

        tabs = win.findChild(QTabBar, "prepModeTabs")
        ctx_bar = win.findChild(QToolBar, "prepContextBar")
        doc_bar = win.findChild(QToolBar, "documentToolbar")
        assert tabs is not None and ctx_bar is not None and doc_bar is not None
        assert tabs.count() == 8
        ko_titles = [tabs.tabText(i) for i in range(8)]
        assert ko_titles == [
            "홈·파일",
            "형상·검토",
            "메시 생성",
            "메시 편집",
            "품질·수정",
            "재료·단면",
            "경계·하중·접촉",
            "내보내기·검증",
        ]
        assert doc_bar.height() + ctx_bar.height() <= 68
        assert win.viewport_inspection_bar.height() <= 32

        for idx in range(8):
            tabs.setCurrentIndex(idx)
            QApplication.processEvents()
            actions = ctx_bar.actions()
            assert len(actions) >= 3
            assert all(act.text() for act in actions)

        # Switch dynamically to English and verify tab translation
        win.apply_ui_language("en")
        QApplication.processEvents()
        en_titles = [tabs.tabText(i) for i in range(8)]
        assert en_titles[0] == "Home · File"
        assert en_titles[-1] == "Export · Verify"

        # Empty-mesh CalculiX export shows clear Korean guidance without writing a file
        win.apply_ui_language("ko")
        notices = []
        monkeypatch.setattr(
            main_window,
            "QMessageBox",
            type("_Msg", (), {"information": staticmethod(lambda _p, title, text: notices.append((title, text)))}),
        )
        assert win.mesh_workflow.export_calculix() is False
        assert notices and "메시" in notices[0][1]

        # Open a real Radioss deck and export CalculiX .inp via GUI action
        session.open_rad(Path(__file__).resolve().parents[1] / "examples/rad/solid_blocks_0000.rad")
        win.refresh_document()
        QApplication.processEvents()
        assert win.mesh_workflow.export_calculix_action.isEnabled() is True

        out_inp = tmp_path / "exported_mesh.inp"
        monkeypatch.setattr(
            main_window,
            "QFileDialog",
            type("_Dlg", (), {"getSaveFileName": staticmethod(lambda *args, **kwargs: (str(out_inp), "CalculiX (*.inp)"))}),
        )
        assert win.mesh_workflow.export_calculix() is True
        assert out_inp.is_file()
        content = out_inp.read_text(encoding="ascii")
        assert "*NODE" in content and "*ELEMENT" in content
    finally:
        _cleanup(win)


def test_mesh_candidate_dialog_unclipped_quality_table_and_alignment(tmp_path):
    gmsh = pytest.importorskip("gmsh")

    step_path = tmp_path / "holed_bracket.step"
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        box = gmsh.model.occ.addBox(0, 0, 0, 20, 20, 12)
        cyl = gmsh.model.occ.addCylinder(10, 10, 0, 0, 0, 12, 3.5)
        gmsh.model.occ.cut([(3, box)], [(3, cyl)])
        gmsh.model.occ.synchronize()
        gmsh.write(str(step_path))
    finally:
        gmsh.finalize()

    session = PrepSession()
    session.new_document("Bracket", {"mass": "Mg", "length": "mm", "time": "s"})
    session.create_material("Steel", 7.85e-9, 210000.0, 0.3)
    session.create_solid_property("Solid", element_family="hexa8")

    dialog = MeshCandidateDialog(
        session, enable_viewport=False, language="ko", theme_mode="dark",
        initial_source_kind="general_mesher",
    )
    try:
        dialog.resize(1280, 860)
        dialog.show()
        QApplication.processEvents()

        # Verify 1-row sizing, Column-1 checkbox alignment, and primary generate button
        assert dialog.generate_button.objectName() == "primaryAction"
        assert abs(dialog.general_h_max_rel.y() - dialog.general_deviation.y()) <= 2
        assert abs(dialog.general_deviation.y() - dialog.general_gradation.y()) <= 2
        assert dialog.general_calculix.x() >= dialog.general_unit.x() - 2

        dialog.source.setText(str(step_path))
        dialog.output.setText(str(tmp_path / "runs"))
        choose(dialog.general_dimension, 3)
        choose(dialog.general_strategy, "hex-dominant")
        dialog.general_h_max_rel.accept_value("0.16")

        assert dialog.generate()
        deadline = time.monotonic() + 120.0
        while dialog._task is not None and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.01)
        QApplication.processEvents()
        assert dialog._task is None and dialog.candidate is not None, dialog.error.text()

        assert dialog.quality.rowCount() >= 1
        assert dialog.quality.height() >= 96
        assert dialog.readout_frame.isVisible() is True
        assert dialog.general_phase_card.isVisible() is True
        assert dialog.adopt_button.isVisible() is True
    finally:
        _cleanup(dialog)
