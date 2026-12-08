"""PR-01 (#88): Qt offscreen UI tests for LAW2/PLAS_JOHNS adoption, PART assignment, and authoring."""
from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import time
from uuid import uuid4

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from caelab_prep.application import PrepSession
from caelab_prep.application.mesh_candidates import CellInventory, MeshCell, MeshNode, MeshPart, NativeMesh
from caelab_prep.ui.main_window import MainWindow
from caelab_prep.ui.mesh_import import ImportMeshDialog
from caelab_prep.ui.mesh_workflow import MeshCandidateDialog, MesherV3Candidate
from test_pr01_material_law2_adoption import _build_crash_deck, _card, _fields

pytestmark = pytest.mark.usefixtures("qt_widgets")


def _pump(rounds: int = 4) -> None:
    for _ in range(rounds):
        QApplication.processEvents()


def _wait_dialog_task(dialog, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while dialog._task is not None and time.monotonic() < deadline:
        QApplication.processEvents()
        time.sleep(0.005)
    _pump()
    assert dialog._task is None


def _enter(panel, name: str, value) -> None:
    editor = panel.editor.editors[name]
    editor.setFocus()
    QTest.keyClick(editor, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClicks(editor, str(value))


def _combo_items(combo) -> list[tuple[str, object]]:
    return [(combo.itemText(i), combo.itemData(i)) for i in range(combo.count())]


def _write_standalone_msh(path, *, tet10: bool = False) -> None:
    if not tet10:
        pts = ((0.0, 0.0, 0.0), (12.0, 0.0, 0.0), (0.0, 12.0, 0.0), (0.0, 0.0, 12.0))
        elem_type = 4  # Tet4
    else:
        c0, c1, c2, c3 = (0.0, 0.0, 0.0), (12.0, 0.0, 0.0), (0.0, 12.0, 0.0), (0.0, 0.0, 12.0)
        mid = lambda p, q: tuple(0.5 * (a + b) for a, b in zip(p, q))
        # Gmsh 10-node tetrahedron ordering: corners 1..4, edges (1-2, 2-3, 3-1, 1-4, 3-4, 2-4)
        pts = (
            c0, c1, c2, c3,
            mid(c0, c1), mid(c1, c2), mid(c2, c0),
            mid(c0, c3), mid(c2, c3), mid(c1, c3),
        )
        elem_type = 11  # Tet10
    node_ids = tuple(range(1, len(pts) + 1))
    lines = [
        "$MeshFormat",
        "2.2 0 8",
        "$EndMeshFormat",
        "$PhysicalNames",
        "1",
        '3 1 "ImportedSolid"',
        "$EndPhysicalNames",
        "$Nodes",
        str(len(pts)),
        *(" ".join(map(str, (nid, *pt))) for nid, pt in zip(node_ids, pts)),
        "$EndNodes",
        "$Elements",
        "1",
        " ".join(map(str, (1, elem_type, 2, 1, 1, *node_ids))),
        "$EndElements",
        "",
    ]
    path.write_text("\n".join(lines), encoding="ascii")


def _make_v3_candidate(output_dir, dimension: int = 3, *, tet10: bool = False) -> MesherV3Candidate:
    from types import SimpleNamespace

    part_uuid = str(uuid4())
    order = 2 if tet10 else 1
    if dimension == 2:
        pts = ((0.0, 0.0, 0.0), (15.0, 0.0, 0.0), (15.0, 15.0, 0.0), (0.0, 15.0, 0.0))
        elem_type, elem_name = 3, "Quad4"
    elif tet10:
        c0, c1, c2, c3 = (0.0, 0.0, 0.0), (12.0, 0.0, 0.0), (0.0, 12.0, 0.0), (0.0, 0.0, 12.0)
        mid = lambda p, q: tuple(0.5 * (a + b) for a, b in zip(p, q))
        pts = (
            c0, c1, c2, c3,
            mid(c0, c1), mid(c1, c2), mid(c2, c0),
            mid(c0, c3), mid(c2, c3), mid(c1, c3),
        )
        elem_type, elem_name = 11, "Tet10"
    else:
        pts = ((0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (0.0, 10.0, 0.0), (0.0, 0.0, 10.0))
        elem_type, elem_name = 4, "Tet4"
    nids = tuple(range(1, len(pts) + 1))
    native = NativeMesh(
        tuple(MeshNode(nid, pt) for nid, pt in zip(nids, pts)),
        (MeshCell(1, dimension, elem_type, elem_name, order, nids, part_uuid),),
        (MeshPart(part_uuid, dimension, 1, "BracketCore", (1,)),),
        "mm",
        None,
        str(uuid4()),
        dimension,
        (CellInventory(dimension, elem_type, elem_name, order, 1, "physical", True),),
        0,
        (),
        (),
        source_kind="mesher_v3",
    )
    stub_result = SimpleNamespace(cad_volume=166.67, mesh_volume=166.67, min_scaled_jacobian=0.82)
    return MesherV3Candidate(
        mesh_result=stub_result,
        native=native,
        solver_target="opencourant",
        mode="conformal",
        order=order,
        output_dir=output_dir,
    )


def test_crash_deck_law2_populates_mesh_adoption_and_part_pickers_while_guarding_tet10(tmp_path) -> None:
    deck_path = _build_crash_deck(tmp_path / "crash_src", family="LAW2")
    raw = deck_path.read_text(encoding="ascii")
    deck_path.write_text(raw.replace("/END", "/MAT/VOID/51\nVoid filler\n/END"), encoding="ascii")

    session = PrepSession()
    session.open_rad(str(deck_path))
    law2_21 = _card(session, "/MAT/LAW2/21")["id"]
    law2_22 = _card(session, "/MAT/LAW2/22")["id"]
    law2_23 = _card(session, "/MAT/LAW2/23")["id"]
    void_51 = _card(session, "/MAT/VOID/51")["id"]
    solid_14 = _card(session, "/PROP/SOLID/14")["id"]

    window = MainWindow(session, enable_viewport=False, ui_language="ko", theme_mode="dark")
    window._allow_close = True
    try:
        window.resize(1920, 1080)
        window.show()
        _pump()

        # 1) Standalone ImportMeshDialog: linear profile lists LAW2 cards (excludes VOID), straight_tet10 excludes LAW2
        imp_dialog = ImportMeshDialog(session, window, enable_viewport=False)
        imp_dialog.show()
        _pump()
        mat_ids_linear = [data for _, data in _combo_items(imp_dialog.material) if data is not None]
        assert mat_ids_linear == [law2_21, law2_22, law2_23]
        assert void_51 not in mat_ids_linear

        # Switching profile to straight_tet10 refreshes dropdown immediately -> no LAW1 exists yet, so empty!
        imp_dialog.element_profile.setCurrentIndex(imp_dialog.element_profile.findData("straight_tet10"))
        _pump()
        assert [data for _, data in _combo_items(imp_dialog.material) if data is not None] == []

        # Create one LAW1 card and verify straight_tet10 shows ONLY LAW1 while linear shows LAW2 + LAW1
        law1_card = session.create_material("Elastic mount", 7.8e-9, 210000.0, 0.3, native_id=31)["card_id"]
        imp_dialog._references()
        assert [data for _, data in _combo_items(imp_dialog.material) if data is not None] == [law1_card]

        imp_dialog.element_profile.setCurrentIndex(imp_dialog.element_profile.findData("linear"))
        _pump()
        assert [data for _, data in _combo_items(imp_dialog.material) if data is not None] == [
            law2_21, law2_22, law2_23, law1_card,
        ]

        # Inspect and adopt a linear Tet4 standalone MSH using existing /MAT/LAW2/22 via UI
        msh_file = tmp_path / "linear_tet4.msh"
        _write_standalone_msh(msh_file, tet10=False)
        imp_dialog.source.setText(str(msh_file))
        imp_dialog.output.setText(str(tmp_path / "imp_assets"))
        imp_dialog.length.setCurrentIndex(imp_dialog.length.findData("mm"))
        QTest.mouseClick(imp_dialog.inspect_button, Qt.MouseButton.LeftButton)
        _wait_dialog_task(imp_dialog)
        assert imp_dialog.candidate is not None and imp_dialog.candidate.quality.passed

        imp_dialog.material.setCurrentIndex(imp_dialog.material.findData(law2_22))
        imp_dialog.section.setCurrentIndex(imp_dialog.section.findData(solid_14))
        QTest.mouseClick(imp_dialog.adopt_button, Qt.MouseButton.LeftButton)
        _wait_dialog_task(imp_dialog)
        assert imp_dialog.result is not None
        adopted_part = imp_dialog.result["part_ids"][0]
        assert session.part_assignments(adopted_part)["material_id"] == law2_22

        # 2) MeshCandidateDialog: lists LAW2 for linear/V3 order-1, restricts to LAW1 for V3 order-2 / Tet10 candidate
        cand_dialog = MeshCandidateDialog(session, window, enable_viewport=False, language="ko", theme_mode="dark")
        cand_dialog.show()
        _pump()
        assert [data for _, data in _combo_items(cand_dialog.material) if data is not None] == [
            law2_21, law2_22, law2_23, law1_card,
        ]

        cand_dialog.source_kind.setCurrentIndex(cand_dialog.source_kind.findData("mesher_v3"))
        cand_dialog.v3_order.setCurrentIndex(cand_dialog.v3_order.findData(2))
        _pump()
        assert [data for _, data in _combo_items(cand_dialog.material) if data is not None] == [law1_card]

        cand_dialog.present_candidate(_make_v3_candidate(tmp_path / "v3_lin", 3, tet10=False))
        _pump()
        assert [data for _, data in _combo_items(cand_dialog.material) if data is not None] == [
            law2_21, law2_22, law2_23, law1_card,
        ]
        cand_dialog.present_candidate(_make_v3_candidate(tmp_path / "v3_tet10", 3, tet10=True))
        _pump()
        assert [data for _, data in _combo_items(cand_dialog.material) if data is not None] == [law1_card]
        cand_dialog.reject()

        # 3) PART inspector & part.assign operation picker allow LAW2 on shell/linear-solid PARTs, restrict Tet10 PART
        window.refresh_document(rebuild_viewport=False)
        _pump()
        part1 = _card(session, "/PART/1")["id"]
        assert window.select_card(part1)
        _pump()
        inspector_mat_combo = window.property_editor.editors["material"]
        inspector_ids = [
            data.object_id for _, data in _combo_items(inspector_mat_combo) if data is not None
        ]
        assert inspector_ids == [law2_21, law2_22, law2_23, law1_card]

        window.modeling.actions["part.assign"].trigger()
        _pump()
        assign_combo = window.modeling.panel.editor.editors["material"]
        ref_23 = window.provider.ref_for_card(_card(session, "/MAT/LAW2/23"))
        assert assign_combo.findData(ref_23) >= 0
        assign_combo.setCurrentIndex(assign_combo.findData(ref_23))
        QTest.mouseClick(window.modeling.panel.apply_button, Qt.MouseButton.LeftButton)
        _pump()
        assert not window.modeling.active
        assert session.part_assignments(part1)["material_id"] == law2_23

        # Adopt an actual Tet10 part (with LAW1 + Tet10 solid section) and verify its PART picker excludes LAW2!
        tet10_sec = session.create_solid_property("Tet10 solid", element_family="tetra10", native_id=19)["card_id"]
        tet10_msh = tmp_path / "tet10.msh"
        _write_standalone_msh(tet10_msh, tet10=True)
        tet_dialog = ImportMeshDialog(session, window, enable_viewport=False)
        tet_dialog.show()
        tet_dialog.source.setText(str(tet10_msh))
        tet_dialog.output.setText(str(tmp_path / "tet10_assets"))
        tet_dialog.length.setCurrentIndex(tet_dialog.length.findData("mm"))
        tet_dialog.element_profile.setCurrentIndex(tet_dialog.element_profile.findData("straight_tet10"))
        QTest.mouseClick(tet_dialog.inspect_button, Qt.MouseButton.LeftButton)
        _wait_dialog_task(tet_dialog)
        assert [data for _, data in _combo_items(tet_dialog.material) if data is not None] == [law1_card]
        tet_dialog.material.setCurrentIndex(tet_dialog.material.findData(law1_card))
        tet_dialog.section.setCurrentIndex(tet_dialog.section.findData(tet10_sec))
        QTest.mouseClick(tet_dialog.adopt_button, Qt.MouseButton.LeftButton)
        _wait_dialog_task(tet_dialog)
        tet10_part_id = tet_dialog.result["part_ids"][0]

        window.refresh_document(rebuild_viewport=False)
        _pump()
        assert window.select_card(tet10_part_id)
        _pump()
        tet10_inspector_ids = [
            data.object_id for _, data in _combo_items(window.property_editor.editors["material"]) if data is not None
        ]
        assert tet10_inspector_ids == [law1_card]
    finally:
        window.close()


@pytest.mark.parametrize(("ui_lang", "presentation"), [("en", "beidprep"), ("ko", "beidprep"), ("en", "prepomax")])
def test_create_law2_and_plas_johns_material_via_menu_and_model_selector(tmp_path, ui_lang: str, presentation: str) -> None:
    deck_path = _build_crash_deck(tmp_path / f"src_{ui_lang}_{presentation}", family="LAW2")
    session = PrepSession()
    session.open_rad(str(deck_path))
    window = MainWindow(session, presentation=presentation, enable_viewport=False, ui_language=ui_lang)
    window._allow_close = True
    try:
        window.resize(1920, 1080)
        window.show()
        _pump()
        op = window.modeling

        # 1) Direct action: material.law2.create creates /MAT/LAW2/41 with unit conversion (GPa -> MPa)
        assert op.actions["material.law2.create"].isEnabled()
        assert "material.law2.create" not in op.actions["material.law2.create"].text()
        op.actions["material.law2.create"].trigger()
        _pump()
        assert op.active and op.spec.key == "material.law2.create"
        assert op.panel.material_model_row.isVisible()
        assert op.panel.material_model_selector.currentData() == "material.law2.create"

        # Verify family dropdown shows descriptive labels (no raw bare code only) while keeping data="LAW2"/"PLAS_JOHNS"
        fam_combo = op.panel.editor.editors["family"]
        assert [fam_combo.itemData(i) for i in range(fam_combo.count())] == ["LAW2", "PLAS_JOHNS"]
        assert all("/MAT/" in fam_combo.itemText(i) for i in range(fam_combo.count()))

        for fname, val in {
            "name": "DP980 Crash Rail",
            "native_id": 41,
            "density": 7.85e-9,
            "young_modulus": 210000,
            "poisson_ratio": 0.3,
            "a": 590,
            "b": 680,
            "n": 0.45,
            "c": 0.014,
            "eps0": 1.0,
        }.items():
            _enter(op.panel, fname, val)

        QTest.mouseClick(op.panel.apply_button, Qt.MouseButton.LeftButton)
        _pump()
        assert not op.active, op.panel.error.text()
        created_law2 = _card(session, "/MAT/LAW2/41")
        assert created_law2["title"] == "DP980 Crash Rail"
        vals = _fields(session, created_law2["id"])
        assert vals["a"] == pytest.approx(590.0)
        assert vals["b"] == pytest.approx(680.0)
        assert vals["n"] == pytest.approx(0.45)
        assert vals["c"] == pytest.approx(0.014)
        assert vals["eps0"] == pytest.approx(1.0)

        # 2) Start from 'material.create' (LAW1), type shared fields, switch selector -> 'material.law2.create' (PLAS_JOHNS)
        op.actions["material.create"].trigger()
        _pump()
        assert op.active and op.spec.key == "material.create"
        assert op.panel.material_model_row.isVisible()
        assert op.panel.material_model_selector.currentData() == "material.create"

        _enter(op.panel, "name", "Al6061 Crush Foam")
        _enter(op.panel, "native_id", 42)
        _enter(op.panel, "density", 2.7e-9)
        _enter(op.panel, "young_modulus", 69000)

        # Switch constitutive model selector inside OperationPanel from LAW1 to Johnson-Cook
        jc_idx = op.panel.material_model_selector.findData("material.law2.create")
        assert jc_idx >= 0
        op.panel.material_model_selector.setCurrentIndex(jc_idx)
        _pump()
        assert op.spec.key == "material.law2.create"
        assert op.panel.editor.editors["name"].text() == "Al6061 Crush Foam"

        fam_combo = op.panel.editor.editors["family"]
        fam_combo.setCurrentIndex(fam_combo.findData("PLAS_JOHNS"))
        _enter(op.panel, "a", 240)
        _enter(op.panel, "b", 180)
        _enter(op.panel, "n", 0.34)

        QTest.mouseClick(op.panel.apply_button, Qt.MouseButton.LeftButton)
        _pump()
        assert not op.active, op.panel.error.text()
        created_pj = _card(session, "/MAT/PLAS_JOHNS/42")
        assert created_pj["title"] == "Al6061 Crush Foam"
        pj_vals = _fields(session, created_pj["id"])
        assert pj_vals["density"] == pytest.approx(2.7e-9)
        assert pj_vals["young_modulus"] == pytest.approx(69000.0)
        assert pj_vals["a"] == pytest.approx(240.0)
        assert pj_vals["b"] == pytest.approx(180.0)
        assert pj_vals["n"] == pytest.approx(0.34)
    finally:
        window.close()


def test_material_model_switch_preserves_unit_binding_and_law2_draft(tmp_path):
    """Regressions: (1) 210 GPa -> LAW2 -> MPa stores 210,000 MPa; (2) LAW2 -> LAW1 -> LAW2 preserves PLAS_JOHNS/a/b."""
    deck = _build_crash_deck(tmp_path / "crash")
    session = PrepSession()
    session.open_rad(str(deck))
    window = MainWindow(session, enable_viewport=False)
    window._allow_close = True
    window.show()
    _pump()
    try:
        op = window.modeling

        # Start in LAW1, enter 210 GPa, switch to LAW2, then convert to MPa
        op.actions["material.create"].trigger()
        _pump()
        e_unit = op.panel.editor.unit_selectors["young_modulus"]
        assert e_unit.findText("GPa") >= 0
        e_unit.setCurrentText("GPa")
        _enter(op.panel, "young_modulus", 210)
        _enter(op.panel, "density", 7.85e-9)
        _enter(op.panel, "poisson_ratio", 0.3)
        _enter(op.panel, "name", "High Modulus Steel")
        _enter(op.panel, "native_id", 43)

        op.panel.material_model_selector.setCurrentIndex(
            op.panel.material_model_selector.findData("material.law2.create")
        )
        _pump()
        assert op.panel.editor.unit_selectors["young_modulus"].currentText() == "GPa"
        op.panel.editor.unit_selectors["young_modulus"].setCurrentText("MPa")
        _pump()
        assert op.panel.editor.editors["young_modulus"].numeric_value() == pytest.approx(210000.0)

        # Configure PLAS_JOHNS + a/b, bounce LAW2 -> LAW1 -> LAW2, verify retained
        fam_combo = op.panel.editor.editors["family"]
        fam_combo.setCurrentIndex(fam_combo.findData("PLAS_JOHNS"))
        _enter(op.panel, "a", 285)
        _enter(op.panel, "b", 450)
        op.panel.material_model_selector.setCurrentIndex(
            op.panel.material_model_selector.findData("material.create")
        )
        _pump()
        assert op.spec.key == "material.create"
        op.panel.material_model_selector.setCurrentIndex(
            op.panel.material_model_selector.findData("material.law2.create")
        )
        _pump()
        assert op.spec.key == "material.law2.create"
        assert op.panel.editor.editors["family"].currentData() == "PLAS_JOHNS"
        assert op.panel.editor.editors["a"].numeric_value() == pytest.approx(285.0)
        assert op.panel.editor.editors["b"].numeric_value() == pytest.approx(450.0)

        QTest.mouseClick(op.panel.apply_button, Qt.MouseButton.LeftButton)
        _pump()
        assert not op.active, op.panel.error.text()
        created = _card(session, "/MAT/PLAS_JOHNS/43")
        vals = _fields(session, created["id"])
        assert vals["young_modulus"] == pytest.approx(210000.0)
        assert vals["a"] == pytest.approx(285.0)
        assert vals["b"] == pytest.approx(450.0)
    finally:
        window.close()
