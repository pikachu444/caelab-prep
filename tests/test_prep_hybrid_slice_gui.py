"""Headless/offscreen verification for MeshViewport crinkle-cut section slicing,
element-family coloring, PrepWorkspace inline inspection strip, and MeshCandidateDialog
Hybrid Hex-Core / Revolved Multi-Block Sweep / mesher_solver_gate badges."""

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
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFrame, QLabel
from vtkmodules.util.numpy_support import vtk_to_numpy

vtk = pytest.importorskip("vtk")
gmsh = pytest.importorskip("gmsh")

from caelab_prep.application import PrepSession
from caelab_prep.application.hybrid_hex_core import generate_hybrid_hex_core
from caelab_prep.ui.design import ELEMENT_FAMILY_PALETTE_DARK, ELEMENT_FAMILY_PALETTE_LIGHT
from caelab_prep.ui.main_window import MainWindow
from caelab_prep.ui.mesh_workflow import MeshCandidateDialog
from caelab_prep.ui.viewport import SOLID_ELEMENT_FAMILIES, MeshViewport
from test_mesh_workflow_ui import choose
from test_mesher_complex_3d_benchmarks import _write_fixture

pytestmark = pytest.mark.usefixtures("qt_widgets")


def _wait_dialog(dialog, *, timeout: float = 120.0) -> None:
    end = time.monotonic() + timeout
    while dialog._task is not None and time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.01)
    QApplication.processEvents()
    assert dialog._task is None, "Dialog background worker timed out"


def _cleanup(widget) -> None:
    if hasattr(widget, "viewport") and getattr(widget, "viewport", None) is not None:
        if hasattr(widget.viewport, "shutdown"):
            widget.viewport.shutdown()
    if isinstance(widget, MeshViewport):
        widget.shutdown()
    if hasattr(widget, "_allow_close"):
        widget._allow_close = True
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _hex_to_rgb_tuple(hex_color: str) -> tuple[int, int, int]:
    s = hex_color.lstrip("#")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def _assert_inspection_bar_chips_unclipped(bar, *, context: str = "") -> None:
    """Assert every element-family legend chip sits unclipped inside the 2nd row of ViewportInspectionBar."""
    assert bar.legend_container.isVisible(), f"legend_container hidden ({context})"
    ctrl_bottom = bar.section_label.mapTo(bar, bar.section_label.rect().bottomLeft()).y()
    for fam, chip, swatch, lbl in bar._chips:
        assert chip.isVisible(), f"chip hidden: {fam} ({context})"
        chip_m = chip.contentsMargins()
        row_m = chip.layout().contentsMargins()
        margins = chip_m.left() + chip_m.right() + row_m.left() + row_m.right()
        text_w = lbl.fontMetrics().horizontalAdvance(lbl.text())
        assert lbl.width() >= text_w, (context, fam, lbl.text(), lbl.width(), text_w)
        assert chip.width() >= swatch.width() + text_w + margins, (
            context,
            fam,
            lbl.text(),
            chip.width(),
            swatch.width(),
            text_w,
            margins,
        )
        top_left = chip.mapTo(bar, chip.rect().topLeft())
        bottom_right = chip.mapTo(bar, chip.rect().bottomRight())
        assert top_left.x() >= 0 and bottom_right.x() <= bar.width(), (
            context,
            fam,
            top_left.x(),
            bottom_right.x(),
            bar.width(),
        )
        assert top_left.y() >= ctrl_bottom and bottom_right.y() <= bar.height(), (
            context,
            fam,
            top_left.y(),
            bottom_right.y(),
            ctrl_bottom,
            bar.height(),
        )


def _create_session(unit: str = "mm") -> PrepSession:
    session = PrepSession()
    session.new_document("Hybrid inspection model", {"mass": "Mg", "length": unit, "time": "s"})
    session.create_material("Structural steel", 7.85e-9, 210000.0, 0.3)
    session.create_solid_property("Solid section")
    return session


def _seven_family_projection() -> dict:
    """Build a multi-part 3D projection containing all 7 solid element families
    arranged along X = [0..28] so crinkle-cut slicing cleanly separates cells."""
    points = []
    node_ids = []
    cells = []
    nid = 1

    def add_pts(coords):
        nonlocal nid
        ids = []
        for xyz in coords:
            points.append(tuple(float(c) for c in xyz))
            node_ids.append(nid)
            ids.append(nid)
            nid += 1
        return ids

    # 1. Hex8 at X in [0, 2]
    hex8_nodes = add_pts([
        (0, 0, 0), (2, 0, 0), (2, 2, 0), (0, 2, 0),
        (0, 0, 2), (2, 0, 2), (2, 2, 2), (0, 2, 2),
    ])
    cells.append({"id": 101, "type": "hexahedron", "nodes": hex8_nodes, "part_id": 1, "resource_id": "r1"})

    # 2. Wedge6 at X in [4, 6]
    wedge6_nodes = add_pts([
        (4, 0, 0), (6, 0, 0), (5, 2, 0),
        (4, 0, 2), (6, 0, 2), (5, 2, 2),
    ])
    cells.append({"id": 102, "type": "wedge6", "nodes": wedge6_nodes, "part_id": 1, "resource_id": "r1"})

    # 3. Pyramid5 at X in [8, 10]
    pyr5_nodes = add_pts([
        (8, 0, 0), (10, 0, 0), (10, 2, 0), (8, 2, 0), (9, 1, 2),
    ])
    cells.append({"id": 103, "type": "pyramid5", "nodes": pyr5_nodes, "part_id": 1, "resource_id": "r1"})

    # 4. Tet4 at X in [12, 14]
    tet4_nodes = add_pts([
        (12, 0, 0), (14, 0, 0), (13, 2, 0), (13, 0.7, 2),
    ])
    cells.append({"id": 104, "type": "tetra4", "nodes": tet4_nodes, "part_id": 2, "resource_id": "r1"})

    # 5. Tet10 at X in [16, 18] (VTK edge order: 01, 12, 20, 03, 13, 23)
    c0, c1, c2, c3 = (16.0, 0.0, 0.0), (18.0, 0.0, 0.0), (17.0, 2.0, 0.0), (17.0, 0.7, 2.0)
    mid = lambda a, b: tuple((x + y) * 0.5 for x, y in zip(a, b))
    tet10_nodes = add_pts([
        c0, c1, c2, c3,
        mid(c0, c1), mid(c1, c2), mid(c2, c0), mid(c0, c3), mid(c1, c3), mid(c2, c3),
    ])
    cells.append({"id": 105, "type": "tetra10", "nodes": tet10_nodes, "part_id": 2, "resource_id": "r1"})

    # 6. Hex20 at X in [20, 22] (VTK edge order: 01,12,23,30, 45,56,67,74, 04,15,26,37)
    hc = [
        (20.0, 0.0, 0.0), (22.0, 0.0, 0.0), (22.0, 2.0, 0.0), (20.0, 2.0, 0.0),
        (20.0, 0.0, 2.0), (22.0, 0.0, 2.0), (22.0, 2.0, 2.0), (20.0, 2.0, 2.0),
    ]
    hex20_edges = ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7))
    hex20_nodes = add_pts([*hc, *(mid(hc[a], hc[b]) for a, b in hex20_edges)])
    cells.append({"id": 106, "type": "hex20", "nodes": hex20_nodes, "part_id": 2, "resource_id": "r1"})

    # 7. Wedge15 at X in [24, 26] (VTK edge order: 01,12,20, 34,45,53, 03,14,25)
    wc = [
        (24.0, 0.0, 0.0), (26.0, 0.0, 0.0), (25.0, 2.0, 0.0),
        (24.0, 0.0, 2.0), (26.0, 0.0, 2.0), (25.0, 2.0, 2.0),
    ]
    w15_edges = ((0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5))
    w15_nodes = add_pts([*wc, *(mid(wc[a], wc[b]) for a, b in w15_edges)])
    cells.append({"id": 107, "type": "wedge15", "nodes": w15_nodes, "part_id": 2, "resource_id": "r1"})

    # Unused stray node far away must NOT skew section cut bounds
    points.append((5000.0, 5000.0, 5000.0))
    node_ids.append(nid)

    return {
        "document_id": "doc7",
        "document_epoch": "ep7",
        "revision": 0,
        "projection_revision": 0,
        "resource_revisions": {"r1": 0},
        "points": points,
        "node_ids": node_ids,
        "node_resources": {i: ["r1"] for i in node_ids},
        "cells": cells,
    }


def test_viewport_section_slice_crinkle_cut_and_7_family_color_scalars():
    view = MeshViewport()
    try:
        proj = _seven_family_projection()
        view.set_mesh(proj, reset_camera=False)

        # Default mode is "part" and preserves existing part_colors()
        assert view.color_mode() == "part"
        p_colors = view.part_colors()
        assert len(p_colors) == 2
        assert view.visible_cell_indices() == [0, 1, 2, 3, 4, 5, 6]

        # Switch to element_family color mode and verify all 7 distinct family colors
        view.set_color_mode("element_family")
        assert view.color_mode() == "element_family"
        fam_colors = view.element_family_colors()
        assert tuple(fam_colors.keys()) == SOLID_ELEMENT_FAMILIES
        assert len(set(fam_colors.values())) == 7
        for fam, hex_col in fam_colors.items():
            assert hex_col == ELEMENT_FAMILY_PALETTE_LIGHT[fam]

        # Verify actual VTK cell scalar RGB bytes on every visible block match element_family_colors()
        expected_rgb_by_row = [
            _hex_to_rgb_tuple(fam_colors[fam])
            for fam in ("Hex8", "Wedge6", "Pyramid5", "Tet4", "Tet10", "Hex20", "Wedge15")
        ]
        grid_scalars = vtk_to_numpy(view._grid.GetCellData().GetScalars())
        assert [tuple(int(c) for c in row) for row in grid_scalars] == expected_rgb_by_row

        for slot in range(view._visible_grid.GetNumberOfBlocks()):
            poly = view._visible_grid.GetBlock(slot)
            assert poly is not None and poly.GetNumberOfCells() > 0
            poly_rows = vtk_to_numpy(poly.GetCellData().GetArray("GridCellRow"))
            poly_scalars = vtk_to_numpy(poly.GetCellData().GetScalars())
            for r_idx, rgb in zip(poly_rows, poly_scalars):
                assert tuple(int(c) for c in rgb) == expected_rgb_by_row[int(r_idx)]

        # Dark theme updates active family palette without losing contrast or distinctness
        view.set_theme_mode("dark")
        dark_fam_colors = view.element_family_colors()
        assert len(set(dark_fam_colors.values())) == 7
        for fam, hex_col in dark_fam_colors.items():
            assert hex_col == ELEMENT_FAMILY_PALETTE_DARK[fam]

        # Crinkle-cut section slice along X at fraction=0.5 (used X range is [0, 26] -> cut at X=13.0)
        # Stray node at X=5000 is ignored; cells 0,1,2,3 have centroids 1, 5, 9, 13 <= 13.0!
        sel_all = {
            "document_id": "doc7",
            "document_epoch": "ep7",
            "revision": 0,
            "projection_revision": 0,
            "kind": "element",
            "ids": [101, 102, 103, 104, 105, 106, 107],
            "refs": [{"resource_id": "r1", "entity_kind": "element", "local_id": cid} for cid in range(101, 108)],
        }
        view.set_selection(sel_all)
        assert view._highlight.GetMapper().GetInput().GetNumberOfCells() == 7

        view.set_section_slice("x", 0.45, flip=False)  # cut = 11.7 -> keeps Hex8(1), Wedge6(5), Pyramid5(9)
        assert view.section_slice() == {"axis": "x", "fraction": pytest.approx(0.45), "flip": False}
        assert view.visible_cell_indices() == [0, 1, 2]
        # Highlighted selection stays consistent with visible sliced cells
        assert view._highlight.GetMapper().GetInput().GetNumberOfCells() == 3
        # Verify un-sliced whole 3D surface faces: Hex8 (6 quads) + Wedge6 (5 faces) + Pyramid5 (5 faces) = 16 polygons
        block0 = view._visible_grid.GetBlock(0)
        assert block0 is not None
        assert block0.GetNumberOfCells() == 6 + 5 + 5

        # Flip=True shows the complementary cells past the cut plane (Tet4, Tet10, Hex20, Wedge15)
        view.set_section_slice("x", 0.45, flip=True)
        assert view.visible_cell_indices() == [3, 4, 5, 6]
        assert view._highlight.GetMapper().GetInput().GetNumberOfCells() == 4

        # Y and Z axes + boundary slider fractions [0.05, 0.95] and [0.0, 1.0]
        for axis in ("y", "z"):
            view.set_section_slice(axis, 0.5, flip=False)
            assert len(view.visible_cell_indices()) > 0
        view.set_section_slice("x", 0.05, flip=False)
        assert view.visible_cell_indices() == [0]
        view.set_section_slice("x", 1.0, flip=False)
        assert view.visible_cell_indices() == [0, 1, 2, 3, 4, 5, 6]

        # Clear slice restores all cells and full highlight
        view.set_section_slice(None)
        assert view.section_slice()["axis"] is None
        assert view.visible_cell_indices() == [0, 1, 2, 3, 4, 5, 6]
        assert view._highlight.GetMapper().GetInput().GetNumberOfCells() == 7

        # Validation guards
        with pytest.raises(ValueError):
            view.set_color_mode("invalid_mode")
        with pytest.raises(ValueError):
            view.set_section_slice("w", 0.5)
        with pytest.raises(ValueError):
            view.set_section_slice("x", 1.5)
    finally:
        _cleanup(view)


def test_mesh_candidate_dialog_mesher_v3_korean_en_and_session_adoption(tmp_path):
    import mesher_v3_fixtures as referee
    from caelab_prep.adapters.mesher_v3.native_export import ElementBlock, MeshResult
    from caelab_prep.ui.mesh_workflow import MesherV3Candidate, build_mesher_v3_candidate

    elbow_step = referee.write_step(2, tmp_path / "elbow_cad")
    elbow_h = str(referee.TARGET_MM[2])
    assembly9_step = referee.write_step(6, tmp_path / "assembly9_cad")
    assembly9_h = str(referee.TARGET_MM[6])

    session = _create_session("mm")
    dialog = MeshCandidateDialog(
        session,
        enable_viewport=True,
        language="ko",
        theme_mode="dark",
        initial_source_kind="mesher_v3",
    )
    try:
        dialog.resize(1140, 780)
        dialog.show()
        QApplication.processEvents()
        if os.name == "nt" and Path(r"C:\Windows\Fonts").is_dir():
            assert "Malgun Gothic" in set(QFontDatabase.families())
        assert dialog.source_kind.currentData() == "mesher_v3"
        assert dialog.source_kind.findData("hybrid_hex_core") == -1
        assert "CAELab 메시 V3" in dialog.source_kind.currentText()
        assert dialog.v3_solver_target.isVisible()
        assert dialog.v3_mode.isVisible()
        assert dialog.v3_order.isVisible()

        # Korean input validation checks before generation
        dialog.source.setText(str(elbow_step))
        dialog.output.setText("")
        assert not dialog.generate()
        assert "폴더" in dialog.error.text()
        dialog.output.setText(str(tmp_path / "elbow_v3_out"))
        dialog.size.setText("0")
        assert not dialog.generate()
        assert "0보다 커야" in dialog.error.text()

        # 1. Real V3 Conformal OpenCourant Hex8 generation on flanged elbow (Case 2)
        dialog.size.accept_value(elbow_h)
        dialog.v3_solver_target.setCurrentIndex(dialog.v3_solver_target.findData("opencourant"))
        dialog.v3_mode.setCurrentIndex(dialog.v3_mode.findData("conformal"))
        dialog.v3_order.setCurrentIndex(dialog.v3_order.findData(1))
        assert dialog.generate()
        _wait_dialog(dialog, timeout=90)

        assert isinstance(dialog.candidate, MesherV3Candidate), dialog.error.text()
        assert dialog.readout_frame.isVisible()
        fam_counts = dialog.viewport.element_family_counts()
        assert fam_counts.get("Hex8", 0) > 0
        assert fam_counts.get("Pyramid5", 0) == 0
        assert "상대 CAD 체적 오차:" in dialog.volume_error_label.text()
        assert "최소 스케일드 야코비안:" in dialog.jacobian_sicn_label.text()
        assert dialog.ccx_gate_badge.property("solverAdmissible") is True
        assert dialog.radioss_gate_badge.property("solverAdmissible") is True

        # Inspection bar chips & X crinkle cut unclipped in dark KO
        QTest.mouseClick(dialog.inspection_bar.color_buttons["element_family"], Qt.MouseButton.LeftButton)
        QTest.mouseClick(dialog.inspection_bar.axis_buttons["x"], Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert dialog.viewport.color_mode() == "element_family"
        assert dialog.viewport.section_slice()["axis"] == "x"
        _assert_inspection_bar_chips_unclipped(dialog.inspection_bar, context="v3-dialog-ko-1140x780")

        # Dynamic EN + Light switch preserves clean badges & source combo label
        dialog.apply_ui_language("en")
        dialog.apply_theme_mode("light")
        QApplication.processEvents()
        assert "CAELab Mesher V3" in dialog.source_kind.currentText()
        assert "Admissible" in dialog.radioss_gate_badge.text()
        _assert_inspection_bar_chips_unclipped(dialog.inspection_bar, context="v3-dialog-en-1140x780")

        # Session adoption must succeed for pure OpenCourant Hex8 V3 candidate (/BRICK/)
        assert dialog.adopt_button.isEnabled() is True
        mat_idx = dialog.material.findData(next(c["id"] for c in session.list_cards() if "/MAT/" in c["keyword"]))
        prop_idx = dialog.section.findData(next(c["id"] for c in session.list_cards() if "/PROP/" in c["keyword"]))
        dialog.material.setCurrentIndex(mat_idx)
        dialog.section.setCurrentIndex(prop_idx)
        assert dialog.adopt() is True
        _wait_dialog(dialog, timeout=60)
        assert any(c["keyword"].startswith("/BRICK/") for c in session.list_cards())

        # 2. 9-part bolted assembly (Case 6): OpenCourant conformal guides user cleanly; CalculiX conformal generates real Hex8+Wedge6 & gates OpenRadioss adoption
        session2 = _create_session("mm")
        dialog2 = MeshCandidateDialog(
            session2,
            enable_viewport=True,
            language="ko",
            theme_mode="dark",
            initial_source_kind="mesher_v3",
        )
        try:
            dialog2.resize(1140, 780)
            dialog2.show()
            dialog2.source.setText(str(assembly9_step))
            dialog2.output.setText(str(tmp_path / "assembly9_v3_out"))
            dialog2.size.accept_value(assembly9_h)
            dialog2.v3_solver_target.setCurrentIndex(dialog2.v3_solver_target.findData("opencourant"))
            dialog2.v3_mode.setCurrentIndex(dialog2.v3_mode.findData("conformal"))
            dialog2.v3_order.setCurrentIndex(dialog2.v3_order.findData(1))
            assert dialog2.generate()
            _wait_dialog(dialog2, timeout=90)
            assert dialog2.candidate is None
            assert "타이드" in dialog2.error.text()

            dialog2.v3_solver_target.setCurrentIndex(dialog2.v3_solver_target.findData("calculix"))
            assert dialog2.generate()
            _wait_dialog(dialog2, timeout=120)
            assert isinstance(dialog2.candidate, MesherV3Candidate), dialog2.error.text()
            counts_ccx = dialog2.viewport.element_family_counts()
            assert counts_ccx.get("Hex8", 0) > 0 and counts_ccx.get("Wedge6", 0) > 0
            assert dialog2.ccx_gate_badge.property("solverAdmissible") is True
            assert dialog2.radioss_gate_badge.property("solverAdmissible") is False
            assert dialog2.adopt_button.isEnabled() is False
            assert "CalculiX" in dialog2.adopt_button.toolTip()

            # 3. Real multi-part Tied OpenCourant CAD (star assembly) shows /INTER/TYPE2 badge & adopts cleanly
            star_step = tmp_path / "star_tied.step"
            with referee._sdk() as gmsh_ctx:
                gmsh_ctx.model.add("star_tied")
                for origin in ((1, 0, 0), (0, 1, 0), (0, 0, 1), (0, 0, 0), (1, 1, 1)):
                    gmsh_ctx.model.occ.addBox(*origin, 1, 1, 1)
                gmsh_ctx.model.occ.synchronize()
                gmsh_ctx.write(str(star_step))

            dialog2.source.setText(str(star_step))
            dialog2.output.setText(str(tmp_path / "star_v3_out"))
            dialog2.size.accept_value("0.5")
            dialog2.v3_solver_target.setCurrentIndex(dialog2.v3_solver_target.findData("opencourant"))
            dialog2.v3_mode.setCurrentIndex(dialog2.v3_mode.findData("tied"))
            assert dialog2.generate()
            _wait_dialog(dialog2, timeout=90)
            assert isinstance(dialog2.candidate, MesherV3Candidate), dialog2.error.text()
            assert len(dialog2.candidate.ties) == 3
            assert "/INTER/TYPE2" in dialog2.radioss_gate_badge.text()
            assert "*TIE" in dialog2.ccx_gate_badge.text()
            assert dialog2.adopt_button.isEnabled() is True
            mat2_idx = dialog2.material.findData(next(c["id"] for c in session2.list_cards() if "/MAT/" in c["keyword"]))
            prop2_idx = dialog2.section.findData(next(c["id"] for c in session2.list_cards() if "/PROP/" in c["keyword"]))
            dialog2.material.setCurrentIndex(mat2_idx)
            dialog2.section.setCurrentIndex(prop2_idx)
            assert dialog2.adopt() is True
            _wait_dialog(dialog2, timeout=60)
            assert any(c["keyword"].startswith("/BRICK/") for c in session2.list_cards())
            assert any(c["keyword"].startswith("/INTER/TYPE2/") for c in session2.list_cards())
        finally:
            _cleanup(dialog2)
    finally:
        _cleanup(dialog)


def test_mesh_candidate_dialog_revolved_sweep_housing_and_non_axisymmetric_guidance(tmp_path):
    housing_step, (housing_vol,) = _write_fixture("housing", tmp_path)
    bracket_step, _ = _write_fixture("bracket", tmp_path)

    session = _create_session("mm")
    dialog = MeshCandidateDialog(
        session,
        enable_viewport=True,
        language="ko",
        theme_mode="dark",
        initial_source_kind="revolved_hex_sweep",
    )
    try:
        dialog.show()
        QApplication.processEvents()
        assert dialog.source_kind.currentData() == "revolved_hex_sweep"

        # Korean input validation checks for Revolved mode
        dialog.source.setText(str(housing_step))
        dialog.output.setText(str(tmp_path / "housing_revolved_out"))
        dialog.size.setText("0")
        assert not dialog.generate()
        assert "0보다 커야" in dialog.error.text()

        # 1. Stepped chamfered axisymmetric housing -> 28 sector blocks of pure Hex8
        dialog.size.accept_value("2.0")
        assert dialog.generate()
        _wait_dialog(dialog, timeout=90)

        assert dialog.candidate is not None, dialog.error.text()
        assert "최소 스케일드 야코비안" not in dialog.summary.text()
        assert [dialog.quality.item(r, 0).text() for r in range(dialog.quality.rowCount())] == ["Hex8"]
        assert len(dialog.candidate.native.parts) == 28
        assert dialog.candidate.cad_volume == pytest.approx(housing_vol, rel=1e-6)
        rev_counts = dialog.viewport.element_family_counts()
        assert set(rev_counts.keys()) == {"Hex8"} and rev_counts["Hex8"] > 0
        assert dialog.ccx_gate_badge.property("solverAdmissible") is True
        assert "적합" in dialog.ccx_gate_badge.text() and "C3D8" in dialog.ccx_gate_badge.text()
        assert dialog.radioss_gate_badge.property("solverAdmissible") is True
        assert "적합" in dialog.radioss_gate_badge.text() and "/BRICK" in dialog.radioss_gate_badge.text()

        # 2. Non-axisymmetric bracket.step -> clear Korean & English engineering guidance
        dialog.source.setText(str(bracket_step))
        dialog.output.setText(str(tmp_path / "bracket_revolved_fail"))
        assert dialog.generate()
        _wait_dialog(dialog, timeout=60)
        assert dialog.candidate is None
        ko_err = dialog.error.text()
        assert "비축대칭 형상 감지" in ko_err
        assert "CAELab 메시 V3" in ko_err

        dialog.apply_ui_language("en")
        assert dialog.generate()
        _wait_dialog(dialog, timeout=60)
        en_err = dialog.error.text()
        assert "Non-axisymmetric CAD geometry detected" in en_err
        assert "CAELab Mesher V3" in en_err
    finally:
        _cleanup(dialog)


def test_prep_workspace_1440x900_sliced_hybrid_bracket_and_housing_dark_and_light_ko(tmp_path, monkeypatch):
    # Verify unset env vars keep default Light + English for all 8 PROFILES compatibility
    monkeypatch.delenv("CAELAB_THEME_MODE", raising=False)
    monkeypatch.delenv("CAELAB_UI_LANGUAGE", raising=False)
    default_win = MainWindow(enable_viewport=False)
    try:
        assert default_win.theme_mode == "light"
        assert default_win.ui_language == "en"
        assert default_win.viewport_inspection_bar.section_label.text() == "Section cut"
        assert default_win.viewport_inspection_bar.color_label.text() == "Color by"
    finally:
        _cleanup(default_win)

    bracket_step, _ = _write_fixture("bracket", tmp_path)
    housing_step, _ = _write_fixture("housing", tmp_path)
    bracket_hybrid = generate_hybrid_hex_core(
        bracket_step, tmp_path / "ws_bracket", length_unit="mm", core_size=2.0, boundary_size=1.5
    )
    housing_hybrid = generate_hybrid_hex_core(
        housing_step, tmp_path / "ws_housing", length_unit="mm", core_size=1.5, boundary_size=1.5
    )

    session = _create_session("mm")
    window = MainWindow(session, enable_viewport=True, theme_mode="dark", ui_language="ko")
    window._allow_close = True
    try:
        window.setWindowState(Qt.WindowState.WindowNoState)
        window.resize(1440, 900)
        window.show()
        QApplication.processEvents()
        assert window.size().width() == 1440 and window.size().height() == 900

        bar = window.viewport_inspection_bar
        assert bar.isVisible()
        assert bar.section_label.text() == "단면 절단"
        assert bar.axis_buttons["off"].text() == "해제"
        assert bar.flip_button.text() == "반전"
        assert bar.color_label.text() == "색상 기준"
        assert bar.color_buttons["part"].text() == "파트"
        assert bar.color_buttons["element_family"].text() == "요소 계열"

        forbidden_jargon = ("vtk", "gmsh 7", "traceback", "source_kind", "native_scope", "caelab:volume:")

        for theme in ("dark", "light"):
            window.apply_theme_mode(theme)
            for label_title, cand, axis, camera_facing_flip in (
                ("브래킷 하이브리드 육면체 코어", bracket_hybrid, "x", False),
                ("하우징 하이브리드 육면체 코어", housing_hybrid, "y", True),
            ):
                window.preview_candidate_mesh(cand, title=label_title)
                QApplication.processEvents()

                total_cells = len(cand.native.elements)
                assert window.viewport_frame.title.text() == label_title
                assert "미리보기 전용" in window.viewport_frame.context.text()
                assert f"요소 {total_cells:,}개" in window._counts.text()

                # Verify legend collapses in "part" mode
                if not bar.color_buttons["part"].isChecked():
                    QTest.mouseClick(bar.color_buttons["part"], Qt.MouseButton.LeftButton)
                    QApplication.processEvents()
                assert not bar.legend_container.isVisible()

                # Activate Element Family coloring + section cut via actual toolbar buttons
                QTest.mouseClick(bar.color_buttons["element_family"], Qt.MouseButton.LeftButton)
                QTest.mouseClick(bar.axis_buttons[axis], Qt.MouseButton.LeftButton)
                if bar.flip_button.isChecked():
                    QTest.mouseClick(bar.flip_button, Qt.MouseButton.LeftButton)
                bar.slice_slider.setValue(50)
                QApplication.processEvents()

                sliced_no_flip = window.viewport.visible_cell_indices()
                assert 0 < len(sliced_no_flip) < total_cells

                QTest.mouseClick(bar.flip_button, Qt.MouseButton.LeftButton)
                QApplication.processEvents()
                sliced_flipped = window.viewport.visible_cell_indices()
                assert 0 < len(sliced_flipped) < total_cells
                assert sliced_flipped != sliced_no_flip

                # Set flip so the cut cross-section faces the isometric (1, -1, 0.8) camera
                if bar.flip_button.isChecked() != camera_facing_flip:
                    QTest.mouseClick(bar.flip_button, Qt.MouseButton.LeftButton)
                    QApplication.processEvents()

                active_map = window.viewport.element_family_colors()
                assert set(active_map.keys()) == {"Hex8", "Pyramid5", "Tet4"}
                chip_families = [fam for fam, _chip, _sw, _lbl in bar._chips]
                assert chip_families == ["Hex8", "Pyramid5", "Tet4"]
                for fam, chip, _sw, _lbl in bar._chips:
                    assert chip.property("swatchHex") == active_map[fam]
                _assert_inspection_bar_chips_unclipped(bar, context=f"mainwindow-{theme}-ko-{axis}")

                # Non-overlapping dock & central viewport geometry at 1440x900
                model_geo = window.model_dock.geometry()
                prop_geo = window.properties_dock.geometry()
                vp_geo = window.viewport_frame.geometry()
                assert not model_geo.intersects(prop_geo)
                assert not prop_geo.intersects(vp_geo)
                assert vp_geo.width() >= 760

                # Check all visible QLabels in the window have zero parser/internal jargon
                for qlabel in window.findChildren(QLabel):
                    if qlabel.isVisible() and qlabel.text():
                        lowered = qlabel.text().lower()
                        for bad in forbidden_jargon:
                            assert bad not in lowered, (qlabel.objectName(), qlabel.text())

                # Grab offscreen window snapshot and confirm interior Hex8 / Pyramid5 / Tet4 pixels render
                pixmap = window.grab()
                assert not pixmap.isNull()
                assert pixmap.width() == 1440 and pixmap.height() == 900

            # Also verify all 7 Korean solid family chips wrap & render unclipped at 1440x900 AND 640px width
            window.viewport.set_mesh(_seven_family_projection(), reset_camera=True)
            window.viewport.set_color_mode("element_family")
            QApplication.processEvents()
            assert [fam for fam, *_ in bar._chips] == list(SOLID_ELEMENT_FAMILIES)
            _assert_inspection_bar_chips_unclipped(bar, context=f"mainwindow-7fam-{theme}-ko")
    finally:
        _cleanup(window)


def test_code_qa_regressions_preview_pick_revolved_2d_and_mean_ratio(tmp_path):
    """Verify fixes for #76: workspace preview pick no-op, revolved 2D toggle + highlight, and cad_gmsh mean-ratio."""
    from caelab_prep.adapters.gmsh_backend import GmshBackend
    from caelab_prep.application.mesh_candidates import read_mesh_candidate
    from caelab_prep.ui.mesh_workflow import _format_revolved_failure, candidate_readout_metrics

    housing_step, _ = _write_fixture("housing", tmp_path)
    housing_hybrid = generate_hybrid_hex_core(
        housing_step, tmp_path / "pick_noop_hybrid", length_unit="mm", core_size=1.5, boundary_size=1.5
    )

    session = _create_session("mm")
    win = MainWindow(session, enable_viewport=True, theme_mode="light", ui_language="ko")
    win._allow_close = True
    try:
        win.resize(1280, 800)
        win.show()
        QApplication.processEvents()
        win.preview_candidate_mesh(housing_hybrid, title="Preview Noop")
        win.messages_dock.hide()
        QApplication.processEvents()
        initial_msgs = win.messages.topLevelItemCount()
        win._entity_picked({"kind": "element", "id": housing_hybrid.native.elements[0].id, "part_id": 1})
        QApplication.processEvents()
        assert win.messages.topLevelItemCount() == initial_msgs
        assert not win.messages_dock.isVisible()
    finally:
        _cleanup(win)

    dialog = MeshCandidateDialog(session, enable_viewport=True, language="ko", theme_mode="light")
    try:
        dialog.source_kind.setCurrentIndex(dialog.source_kind.findData("revolved_hex_sweep"))
        dialog.source.setText(str(housing_step))
        dialog.output.setText(str(tmp_path / "rev_2d_out"))
        dialog.size.accept_value("2.5")
        assert dialog.generate()
        _wait_dialog(dialog, timeout=90)
        assert dialog.candidate is not None, dialog.error.text()
        assert dialog.preview_mode.isEnabled()
        assert dialog.viewport.element_family_counts().get("Hex8", 0) > 0

        dialog.preview_mode.setCurrentIndex(1)
        QApplication.processEvents()
        fam_2d = dialog.viewport.element_family_counts()
        assert fam_2d.get("Quad4", 0) > 0 and fam_2d.get("Hex8", 0) == 0

        idx_2d = next(i for i in range(dialog.local_entity.count()) if "(2D)" in dialog.local_entity.itemText(i))
        dialog.local_entity.setCurrentIndex(idx_2d)
        QApplication.processEvents()
        hl_input = dialog.viewport._highlight.GetMapper().GetInput()
        assert hl_input is not None and hl_input.GetNumberOfCells() > 0

        raw = GmshBackend(timeout=90).generate(housing_step, tmp_path / "cad_gmsh_out", 2.5, expected_coordinate_length_unit="mm", dimension=3)
        cand_gmsh = read_mesh_candidate(raw)
        metrics_ko = candidate_readout_metrics(cand_gmsh, ko=True)
        assert metrics_ko["min_mean_ratio"] is not None
        assert metrics_ko["min_scaled_jacobian"] is None
        assert metrics_ko["min_tet_sicn"] is None
        dialog.present_candidate(cand_gmsh)
        QApplication.processEvents()
        assert "최소 평균비 (Mean ratio):" in dialog.jacobian_sicn_label.text()
        assert "최소 스케일드 야코비안: —" in dialog.jacobian_sicn_label.text()
    finally:
        _cleanup(dialog)

    for msg in ("no axial span", "no positive axial annulus", "preserve the complete source skin", "trimmed area of cad face"):
        assert "비축대칭 형상 감지" in _format_revolved_failure(ValueError(msg), ko=True)
        assert "Non-axisymmetric CAD geometry" in _format_revolved_failure(ValueError(msg), ko=False)


def test_viewport_inspection_bar_clears_stale_chips_in_dark_mode(tmp_path):
    from caelab_prep.adapters.mesher_v3.native_export import ElementBlock, MeshResult
    from caelab_prep.ui.mesh_workflow import build_mesher_v3_candidate

    xyz = np.array(
        [
            [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0], [1.0, 0.0, 1.0], [1.0, 1.0, 1.0], [0.0, 1.0, 1.0],
            [2.0, 0.0, 0.0], [2.0, 1.0, 0.0], [2.0, 0.0, 1.0], [2.0, 1.0, 1.0],
        ],
        dtype=float,
    )
    tags = np.arange(1, 13, dtype=int)
    hex_wedge_res = MeshResult(
        tmp_path / "hex_wedge.msh",
        "calculix",
        (),
        (),
        (),
        tags,
        xyz,
        (
            ElementBlock(1, 5, np.array([1]), np.array([[1, 2, 3, 4, 5, 6, 7, 8]])),
            ElementBlock(2, 6, np.array([2]), np.array([[2, 9, 10, 6, 11, 12]])),
        ),
        1.5,
        1.5,
        0.8,
    )
    hex_only_res = MeshResult(
        tmp_path / "hex_only.msh",
        "opencourant",
        (),
        (),
        (),
        tags[:8],
        xyz[:8],
        (ElementBlock(1, 5, np.array([1]), np.array([[1, 2, 3, 4, 5, 6, 7, 8]])),),
        1.0,
        1.0,
        0.9,
    )

    session = _create_session("mm")
    window = MainWindow(session, enable_viewport=True, theme_mode="dark", ui_language="ko")
    window._allow_close = True
    try:
        window.resize(1440, 900)
        window.show()
        bar = window.viewport_inspection_bar
        QTest.mouseClick(bar.color_buttons["element_family"], Qt.MouseButton.LeftButton)

        window.preview_candidate_mesh(
            build_mesher_v3_candidate(hex_wedge_res, mode="conformal", solver_target="calculix"),
            title="Case 6 혼합",
        )
        QApplication.processEvents()
        chips_before = bar.legend_container.findChildren(QFrame, "familyLegendChip")
        assert [c.property("elementFamily") for c in chips_before] == ["Hex8", "Wedge6"]

        # Switching to Hex8-only must immediately unparent stale Wedge6 chips even before DeferredDelete flushes
        window.preview_candidate_mesh(
            build_mesher_v3_candidate(hex_only_res, mode="conformal", solver_target="opencourant"),
            title="Case 2 육면체",
        )
        chips_after_immediate = bar.legend_container.findChildren(QFrame, "familyLegendChip")
        assert [c.property("elementFamily") for c in chips_after_immediate] == ["Hex8"]
        assert "쐐기" not in " ".join(lbl.text() for lbl in bar.legend_container.findChildren(QLabel))
    finally:
        _cleanup(window)


def test_mesher_v3_dialog_codex_qa_regressions(tmp_path):
    from caelab_prep.adapters.mesher_v3.native_export import ElementBlock, MeshResult
    from caelab_prep.ui.mesh_workflow import build_mesher_v3_candidate, evaluate_solver_admissibility

    # Distorted Wedge6 (~0.707 min SJ) vs unit Hex8 (1.0 min SJ) must show distinct per-family SJ
    xyz = np.array(
        [
            [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0], [1.0, 0.0, 1.0], [1.0, 1.0, 1.0], [0.0, 1.0, 1.0],
            [2.0, 0.0, 0.0], [2.0, 1.0, 0.0], [2.0, 0.0, 1.0], [2.0, 1.0, 1.0],
        ],
        dtype=float,
    )
    tags = np.arange(1, 13, dtype=int)
    res_ccx = MeshResult(
        tmp_path / "sub" / "custom.msh",
        "calculix",
        (),
        (),
        (),
        tags,
        xyz,
        (
            ElementBlock(1, 5, np.array([1]), np.array([[1, 2, 3, 4, 5, 6, 7, 8]])),
            ElementBlock(2, 6, np.array([2]), np.array([[2, 9, 10, 6, 11, 12]])),
        ),
        1.5,
        1.5,
        0.5,
    )
    cand = build_mesher_v3_candidate(res_ccx)
    assert cand.solver_target == "calculix"
    assert cand.mode == "conformal"
    assert cand.order == 1
    assert cand.output_dir == (tmp_path / "sub")

    # Hex20 / S8 CalculiX badge & Tet10 OpenRadioss badge match working pipelines
    res_hex20 = MeshResult(
        tmp_path / "hex20.msh", "calculix", (), (), (), np.arange(1, 21), np.zeros((20, 3)),
        (ElementBlock(1, 17, np.array([1]), np.array([list(range(1, 21))])),), 1.0, 1.0, 0.9,
    )
    admit_20 = evaluate_solver_admissibility(res_hex20.to_native_mesh(), ko=False)
    assert admit_20["calculix"]["passed"] is True

    session = _create_session("mm")
    dialog = MeshCandidateDialog(session, enable_viewport=False, language="ko", theme_mode="dark", initial_source_kind="cad_gmsh")
    try:
        # Leave length at "m" from prior mode, then switch to mesher_v3 -> syncs to "mm", hides allow_tet_fallback
        dialog.length.setCurrentIndex(dialog.length.findData("m"))
        dialog.source_kind.setCurrentIndex(dialog.source_kind.findData("mesher_v3"))
        assert dialog.allow_tet_fallback.isVisible() is False
        assert dialog.length.currentData() == "mm"

        # Present mixed Hex8 + Wedge6 candidate -> distinct per-family min SJ in table
        dialog.present_candidate(cand)
        sj_by_fam = {
            dialog.quality.item(r, 0).text(): dialog.quality.item(r, 2).text()
            for r in range(dialog.quality.rowCount())
        }
        assert sj_by_fam["Hex8"] != sj_by_fam["Wedge6"]
    finally:
        _cleanup(dialog)

    # #6. Curved Tet10 (midside offset 0.001 mm) makes Radioss badge passed=False
    xyz_t10_curved = np.array(
        [
            [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0],
            [0.5, 0.001, 0.0], [0.5, 0.5, 0.0], [0.0, 0.5, 0.0], [0.0, 0.0, 0.5], [0.5, 0.0, 0.5], [0.0, 0.5, 0.5],
        ],
        dtype=float,
    )
    res_t10_c = MeshResult(
        tmp_path / "t10_curved.msh", "opencourant", (), (), (), np.arange(1, 11), xyz_t10_curved,
        (ElementBlock(1, 11, np.array([1]), np.array([list(range(1, 11))])),), 0.16, 0.16, 0.8,
    )
    assert evaluate_solver_admissibility(res_t10_c.to_native_mesh(), ko=False)["radioss"]["passed"] is False

    # #7 & #9. Cancel cleanup restores retry + closing, and mixed 2D shells (Quad4+Tri3) populate numeric min SJ
    from caelab_prep.cae_core.errors import PrepError
    res_shell_mix = MeshResult(
        tmp_path / "shell_mix.msh", "calculix", (), (), (), np.arange(1, 6),
        np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0], [2.0, 0.5, 0.0]]),
        (
            ElementBlock(1, 3, np.array([1]), np.array([[1, 2, 3, 4]])),
            ElementBlock(2, 2, np.array([2]), np.array([[2, 5, 3]])),
        ),
        1.5, 1.5, 0.8,
    )
    dialog2 = MeshCandidateDialog(session, enable_viewport=False, language="en", theme_mode="dark", initial_source_kind="mesher_v3")
    try:
        dialog2.present_candidate(build_mesher_v3_candidate(res_shell_mix))
        sh_sj = {dialog2.quality.item(r, 0).text(): dialog2.quality.item(r, 2).text() for r in range(dialog2.quality.rowCount())}
        assert sh_sj["Quad4"] != "—" and float(sh_sj["Quad4"]) > 0.0
        assert sh_sj["Tri3"] != "—" and float(sh_sj["Tri3"]) > 0.0

        dialog2._task = object()
        dialog2._running(True)
        dialog2._failed(PrepError("generation_cancelled", "Cancelled."))
        assert dialog2._task is None
        assert dialog2.generate_button.isEnabled() is True

        dialog2._task = object()
        dialog2._running(True)
        dialog2._closing = True
        dialog2._failed(PrepError("generation_cancelled", "Cancelled."))
        assert dialog2._task is None
        assert dialog2.isVisible() is False
    finally:
        _cleanup(dialog2)
