"""PR-07 (#94) tests: pre-adoption explicit Courant Δt_min calculation and dialog warning banner."""

from __future__ import annotations

import json
import math
import os
from uuid import uuid4

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

from caelab_prep.application import PrepSession
from caelab_prep.application.explicit_timestep import (
    compute_projection_timestep,
    estimate_candidate_timestep,
)
from caelab_prep.application.external_mesh import ImportedMeshCandidate
from caelab_prep.application.mesh_candidates import (
    AssetDigest,
    MeshCandidate,
    MeshCell,
    MeshNode,
    MeshPart,
    QualityLimits,
    QualityReport,
)
from caelab_prep.ui.mesh_import import ImportMeshDialog
from caelab_prep.ui.mesh_workflow import MeshCandidateDialog


pytestmark = pytest.mark.usefixtures("qt_widgets")


def _cleanup(widget) -> None:
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _steel_session():
    session = PrepSession()
    session.new_document("Explicit dt check", {"mass": "Mg", "length": "mm", "time": "s"})
    steel = session.create_material("Steel LAW1", 7.85e-9, 210000.0, 0.3)["card_id"]
    soft = session.create_material("Foam LAW1", 1.0e-9, 2100.0, 0.3)["card_id"]
    solid = session.create_solid_property("Solid")["card_id"]
    shell = session.create_shell_property("Shell", 2.0)["card_id"]
    return session, steel, soft, solid, shell


def test_analytic_courant_dt_min_hex8_quad4_tri_and_tet_sliver():
    session, steel, _soft, _solid, _shell = _steel_session()
    E, rho, nu = 210000.0, 7.85e-9, 0.3
    c_solid = math.sqrt(E * (1.0 - nu) / (rho * (1.0 + nu) * (1.0 - 2.0 * nu)))
    c_shell = math.sqrt(E / (rho * (1.0 - nu ** 2)))

    hex_proj = {
        "node_ids": [1, 2, 3, 4, 5, 6, 7, 8],
        "points": [
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (1.0, 1.0, 0.0),
            (0.0, 1.0, 0.0),
            (0.0, 0.0, 1.0),
            (1.0, 0.0, 1.0),
            (1.0, 1.0, 1.0),
            (0.0, 1.0, 1.0),
        ],
        "cells": [{"id": 11, "type": "hexahedron", "nodes": [1, 2, 3, 4, 5, 6, 7, 8]}],
    }
    hex_rep = compute_projection_timestep(hex_proj, session=session, material_id=steel, length_unit="mm")
    assert hex_rep is not None
    assert hex_rep.min_char_length == pytest.approx(1.0, rel=1e-6)
    assert hex_rep.dt_min == pytest.approx(0.9 * 1.0 / c_solid, rel=1e-6)
    assert hex_rep.controlling_element_id == 11
    assert hex_rep.estimated_material is False

    quad_proj = {
        "node_ids": [1, 2, 3, 4],
        "points": [(0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (2.0, 2.0, 0.0), (0.0, 2.0, 0.0)],
        "cells": [{"id": 22, "type": "quad", "nodes": [1, 2, 3, 4]}],
    }
    quad_rep = compute_projection_timestep(quad_proj, session=session, material_id=steel, length_unit="mm")
    assert quad_rep is not None
    assert quad_rep.min_char_length == pytest.approx(math.sqrt(2.0), rel=1e-6)
    assert quad_rep.dt_min == pytest.approx(0.9 * math.sqrt(2.0) / c_shell, rel=1e-6)

    tri6_proj = {
        "node_ids": [1, 2, 3, 4, 5, 6],
        "points": [
            (0.0, 0.0, 0.0),
            (2.0, 0.0, 0.0),
            (0.0, 2.0, 0.0),
            (1.0, 0.0, 0.0),
            (1.0, 1.0, 0.0),
            (0.0, 1.0, 0.0),
        ],
        "cells": [{"id": 33, "type": "triangle6", "nodes": [1, 2, 3, 4, 5, 6]}],
    }
    tri6_rep = compute_projection_timestep(tri6_proj, session=session, material_id=steel, length_unit="mm")
    assert tri6_rep is not None
    assert tri6_rep.min_char_length == pytest.approx(0.5 * math.sqrt(2.0), rel=1e-6)


def test_baseline_comparison_detects_sliver_slowdown_warning(tmp_path):
    # Open a baseline coarse 10x10x10 mm brick Radioss deck
    coords = [
        (0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (10.0, 10.0, 0.0), (0.0, 10.0, 0.0),
        (0.0, 0.0, 10.0), (10.0, 0.0, 10.0), (10.0, 10.0, 10.0), (0.0, 10.0, 10.0),
    ]
    nodes_txt = "".join(f"{i:10d}{x:20.12g}{y:20.12g}{z:20.12g}\n" for i, (x, y, z) in enumerate(coords, 1))
    brick_txt = "".join(f"{v:10d}" for v in (1, 1, 2, 3, 4, 5, 6, 7, 8)) + "\n"
    rad_path = tmp_path / "coarse_0000.rad"
    rad_path.write_text(
        "#RADIOSS STARTER\n"
        "/BEGIN\n"
        "Coarse Baseline\n"
        "      2021         0\n"
        "                  Mg                  mm                   s\n"
        "                  Mg                  mm                   s\n"
        "/MAT/LAW1/1\n"
        "Steel LAW1\n"
        "               7.85e-9\n"
        "              210000.0                 0.3\n"
        "/PROP/SOLID/1\n"
        "Solid Brick\n"
        "         0         0         0         0         0\n"
        "/NODE\n"
        + nodes_txt
        + "/PART/1\nCoarseBlock\n         1         1         0\n"
        + f"/BRICK/1\n{brick_txt}"
        + "/END\n",
        encoding="utf-8",
    )
    session = PrepSession()
    session.open_rad(str(rad_path))
    steel = next(c["id"] for c in session.list_cards() if "/MAT/LAW1" in c["keyword"])

    part2 = MeshPart(str(uuid4()), 3, 1, "FineSliver", (77,))
    nodes2 = (
        MeshNode(1, (20.0, 0.0, 0.0)),
        MeshNode(2, (22.0, 0.0, 0.0)),
        MeshNode(3, (20.0, 2.0, 0.0)),
        MeshNode(4, (20.0, 0.0, 0.02)),
    )
    cell2 = MeshCell(77, 3, 4, "Tetrahedron 4", 1, (1, 2, 3, 4), part2.uuid)
    sliver_cand = ImportedMeshCandidate(
        mesh_uuid=str(uuid4()),
        length_unit="mm",
        dimension=3,
        nodes=nodes2,
        cells=(cell2,),
        parts=(part2,),
        groups=(),
        inventory=(),
        quality=QualityReport(QualityLimits(), (), ()),
        assets=(),
        format_version="4.1",
    )
    report = estimate_candidate_timestep(sliver_cand, session, material_id=steel, length_unit="mm")
    assert report is not None
    assert report.controlling_element_id == 77
    assert report.baseline_dt_min is not None
    assert report.slowdown_ratio is not None and report.slowdown_ratio > 50.0
    assert report.severity == "warning"


def test_import_and_candidate_dialogs_display_and_update_timestep_notice():
    session, steel, soft, _solid, _shell = _steel_session()
    part_uuid = str(uuid4())
    part = MeshPart(part_uuid, 3, 1, "FinePart", (5,))
    nodes = (
        MeshNode(1, (0.0, 0.0, 0.0)),
        MeshNode(2, (0.2, 0.0, 0.0)),
        MeshNode(3, (0.0, 0.2, 0.0)),
        MeshNode(4, (0.0, 0.0, 0.02)),
    )
    cell = MeshCell(5, 3, 4, "Tetrahedron 4", 1, (1, 2, 3, 4), part_uuid)
    import_cand = ImportedMeshCandidate(
        mesh_uuid=str(uuid4()),
        length_unit="mm",
        dimension=3,
        nodes=nodes,
        cells=(cell,),
        parts=(part,),
        groups=(),
        inventory=(),
        quality=QualityReport(QualityLimits(), (), ()),
        assets=(),
        format_version="4.1",
    )

    imp_dlg = ImportMeshDialog(session, enable_viewport=False)
    try:
        assert imp_dlg.timestep_notice.isHidden()
        imp_dlg.present_candidate(import_cand)
        assert not imp_dlg.timestep_notice.isHidden()
        assert "Δt_min" in imp_dlg.timestep_notice.text()
        assert imp_dlg._timestep_report is not None
        est_dt = imp_dlg._timestep_report.dt_min

        imp_dlg.material.setCurrentIndex(imp_dlg.material.findData(soft))
        assert imp_dlg._timestep_report.dt_min > est_dt * 1.5
        assert imp_dlg._timestep_report.estimated_material is False

        imp_dlg._invalidate_candidate()
        assert imp_dlg.timestep_notice.isHidden()
    finally:
        _cleanup(imp_dlg)

    tet_uuid = str(uuid4())
    tet_part = MeshPart(tet_uuid, 3, 1, "FineTetPart", (9,))
    tet_nodes = (
        MeshNode(1, (0.0, 0.0, 0.0)),
        MeshNode(2, (0.05, 0.0, 0.0)),
        MeshNode(3, (0.0, 0.05, 0.0)),
        MeshNode(4, (0.0, 0.0, 0.05)),
    )
    tet_cell = MeshCell(9, 3, 4, "Tetrahedron 4", 1, (1, 2, 3, 4), tet_uuid)
    mesh_cand = MeshCandidate(
        geometry_resource_uuid=str(uuid4()),
        geometry_revision=1,
        mesh_uuid=str(uuid4()),
        mesh_revision=1,
        length_unit="mm",
        dimension=3,
        nodes=tet_nodes,
        cells=(tet_cell,),
        parts=(tet_part,),
        inventory=(),
        quality=QualityReport(QualityLimits(), (), ()),
        assets=(),
        backend_version="test",
    )
    cand_dlg = MeshCandidateDialog(session, enable_viewport=False, language="ko")
    try:
        assert cand_dlg.timestep_notice.isHidden()
        cand_dlg.material.setCurrentIndex(cand_dlg.material.findData(steel))
        cand_dlg.present_candidate(mesh_cand)
        assert not cand_dlg.timestep_notice.isHidden()
        assert "Δt_min" in cand_dlg.timestep_notice.text()
        assert cand_dlg._timestep_report is not None and cand_dlg._timestep_report.severity == "warning"

        cand_dlg._invalidate_candidate()
        assert cand_dlg.timestep_notice.isHidden()
    finally:
        _cleanup(cand_dlg)
