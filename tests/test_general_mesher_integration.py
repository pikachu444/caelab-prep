"""End-to-end integration tests for the general_mesher pipeline contract.

Each test generates a fresh CAD solid/shell via gmsh OCC, runs the full
caelab-mesher pipeline through ``generate_general_mesh_candidate``, and
verifies the resulting ``GeneralMesherCandidate`` / ``NativeMesh`` /
``PrepSession`` adoption / CalculiX export roundtrip.
"""
from __future__ import annotations

import threading
from pathlib import Path

import gmsh
import pytest

from caelab_prep.application import PrepSession
from caelab_prep.application.general_mesher import (
    GeneralMeshOptions,
    GeneralMesherCandidate,
    generate_general_mesh_candidate,
)
from caelab_prep.application.mesh_candidates import NativeMesh, PHYSICAL_FAMILIES
from caelab_prep.application.mesher_solver_gate import write_calculix_mesh_include
from caelab_prep.cae_core.errors import PrepError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_box_step(path: Path, dx=10, dy=10, dz=10):
    """Write a simple box STEP file using gmsh OCC."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addBox(0, 0, 0, dx, dy, dz)
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


def _make_plate_step(path: Path, dx=20, dy=10, thickness=0.5):
    """Write a flat plate STEP as a thin solid — mesher should produce 2D if dimension=2."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.addRectangle(0, 0, 0, dx, dy)
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


def _make_holed_box_step(path: Path):
    """Box with a cylindrical hole — good for hex-dominant testing."""
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        box = gmsh.model.occ.addBox(0, 0, 0, 20, 20, 20)
        cyl = gmsh.model.occ.addCylinder(10, 10, 0, 0, 0, 20, 3)
        gmsh.model.occ.cut([(3, box)], [(3, cyl)])
        gmsh.model.occ.synchronize()
        gmsh.write(str(path))
    finally:
        gmsh.finalize()


def _session_for(native: NativeMesh, *, isolid=None, itet10=False):
    """Create a PrepSession with matching material + property for adoption."""
    session = PrepSession()
    session.new_document("General mesher test", {"mass": "Mg", "length": native.length_unit, "time": "s"})
    material = session.create_material("Steel", 7.8e-9, 210000, 0.3, native_id=41)["card_id"]
    if native.dimension == 2:
        section = session.create_shell_property("Thin", 0.1, native_id=207)["card_id"]
    else:
        if itet10:
            section = session.create_solid_property("Tet10 solid", native_id=207,
                                                     ismstr=4, iale=0, itetra10=1000)["card_id"]
        elif isolid is not None:
            section = session.create_solid_property("Linear solid", native_id=207, isolid=isolid)["card_id"]
        else:
            section = session.create_solid_property("Linear solid", native_id=207)["card_id"]
    return session, material, section


# ---------------------------------------------------------------------------
# Test 1: Linear tet (order=1, msh 4.1) + quadratic tet (order=2, msh 2.2,
#          calculix=True) -> generate -> adopt -> CalculiX export
# ---------------------------------------------------------------------------


class TestLinearAndQuadraticTet:

    def test_linear_tet_order1_msh41(self, tmp_path):
        step = tmp_path / "box.step"
        _make_box_step(step)
        out = tmp_path / "mesh_out"

        opts = GeneralMeshOptions(
            dimension=3, strategy="tet", order=1, msh_version="4.1",
            h_max_rel=0.15, seed=42,
        )
        candidate = generate_general_mesh_candidate(step, out, opts)

        assert isinstance(candidate, GeneralMesherCandidate)
        assert candidate.dimension == 3
        assert candidate.mesh_path.exists()
        assert candidate.report_path.exists()
        assert candidate.sidecar_path is None  # 4.1 has no sidecar
        assert candidate.min_scaled_jacobian is not None and candidate.min_scaled_jacobian > 0
        assert "Tet4" in candidate.min_family_scaled_jacobians
        assert candidate.cad_volume == pytest.approx(1000.0, rel=1e-4)
        assert candidate.mesh_volume == pytest.approx(1000.0, rel=0.005)
        assert len(candidate.positive_jacobian_ids) == len(candidate.cells)

        native = candidate.to_native_mesh()
        assert isinstance(native, NativeMesh)
        assert native.source_kind == "general_mesher"
        assert native.dimension == 3
        assert len(native.nodes) > 4
        assert len(native.elements) > 1
        # All cells should be tetra4
        for cell in native.elements:
            assert cell.kind == "tetra4", f"Expected tetra4, got {cell.kind}"

        # Adopt into PrepSession
        session, mat, prop = _session_for(native)
        adopted = session.adopt_mesh_candidate(
            native, material_id=mat, property_id=prop,
            expected_revision=session.describe()["revision"],
        )
        assert session.describe()["element_count"] == len(native.elements)
        assert len(adopted["part_ids"]) == len(native.parts)

        # Undo / redo
        session.undo()
        assert session.describe()["element_count"] == 0
        session.redo()
        assert session.describe()["element_count"] == len(native.elements)

        # CalculiX export
        ccx_path = tmp_path / "linear_tet.inc"
        part_sets = write_calculix_mesh_include(native, ccx_path)
        assert ccx_path.exists()
        content = ccx_path.read_text("ascii")
        assert "*ELEMENT,TYPE=C3D4" in content
        assert len(part_sets) == len(native.parts)

    def test_quadratic_tet_order2_msh22_calculix(self, tmp_path):
        step = tmp_path / "box.step"
        _make_box_step(step)
        out = tmp_path / "mesh_out"

        opts = GeneralMeshOptions(
            dimension=3, strategy="tet", order=2, msh_version="2.2",
            calculix=True, h_max_rel=0.2, seed=42,
        )
        candidate = generate_general_mesh_candidate(step, out, opts)

        assert candidate.dimension == 3
        assert candidate.sidecar_path is not None  # 2.2 has sidecar
        assert candidate.sidecar_path.exists()
        assert candidate.calculix_path is not None
        assert candidate.calculix_path.exists()

        native = candidate.to_native_mesh()
        assert native.dimension == 3
        # All cells should be tetra10
        for cell in native.elements:
            assert cell.kind == "tetra10", f"Expected tetra10, got {cell.kind}"

        # CalculiX export
        ccx_path = tmp_path / "quadratic_tet.inc"
        part_sets = write_calculix_mesh_include(native, ccx_path)
        assert ccx_path.exists()
        content = ccx_path.read_text("ascii")
        assert "*ELEMENT,TYPE=C3D10" in content


# ---------------------------------------------------------------------------
# Test 2: 2D quad-dominant (dimension=2, strategy="quad-dominant")
# ---------------------------------------------------------------------------


class TestQuadDominant2D:

    def test_quad_dominant_order1(self, tmp_path):
        step = tmp_path / "plate.step"
        _make_plate_step(step)
        out = tmp_path / "mesh_out"

        opts = GeneralMeshOptions(
            dimension=2, strategy="quad-dominant", order=1,
            h_max_rel=0.15, seed=42,
        )
        candidate = generate_general_mesh_candidate(step, out, opts)

        assert candidate.dimension == 2
        assert candidate.min_scaled_jacobian is not None and candidate.min_scaled_jacobian > 0
        assert any(k in candidate.min_family_scaled_jacobians for k in ("Quad4", "Tri3"))
        native = candidate.to_native_mesh()
        assert native.dimension == 2

        kinds = {cell.kind for cell in native.elements}
        # Should have at least quads
        assert "quad" in kinds or "triangle3" in kinds

        # Adopt into PrepSession
        session, mat, prop = _session_for(native)
        adopted = session.adopt_mesh_candidate(
            native, material_id=mat, property_id=prop,
        )
        assert session.describe()["element_count"] == len(native.elements)

    def test_quad_dominant_order2(self, tmp_path):
        step = tmp_path / "plate.step"
        _make_plate_step(step)
        out = tmp_path / "mesh_out"

        opts = GeneralMeshOptions(
            dimension=2, strategy="quad-dominant", order=2,
            h_max_rel=0.15, seed=42,
        )
        candidate = generate_general_mesh_candidate(step, out, opts)

        assert candidate.dimension == 2
        assert candidate.min_scaled_jacobian is not None and candidate.min_scaled_jacobian > 0
        assert any(k in candidate.min_family_scaled_jacobians for k in ("Quad8", "Tri6"))
        native = candidate.to_native_mesh()

        kinds = {cell.kind for cell in native.elements}
        # Quadratic: should have quad8 or triangle6
        assert kinds & {"quad8", "triangle6"}


# ---------------------------------------------------------------------------
# Test 3: 3D hex-dominant on a holed solid
# ---------------------------------------------------------------------------


class TestHexDominant3D:

    def test_hex_dominant_order1(self, tmp_path):
        step = tmp_path / "holed.step"
        _make_holed_box_step(step)
        out = tmp_path / "mesh_out"

        opts = GeneralMeshOptions(
            dimension=3, strategy="hex-dominant", order=1,
            h_max_rel=0.12, seed=42,
        )
        candidate = generate_general_mesh_candidate(step, out, opts)

        assert candidate.dimension == 3
        assert candidate.min_scaled_jacobian is not None and candidate.min_scaled_jacobian > 0
        assert "Hex8" in candidate.min_family_scaled_jacobians
        assert candidate.cad_volume is not None and candidate.cad_volume > 0
        assert candidate.mesh_volume == pytest.approx(candidate.cad_volume, rel=0.005)
        native = candidate.to_native_mesh()

        kinds = {cell.kind for cell in native.elements}
        # Hex-dominant should have hexahedra and possibly wedges/tets
        assert "hexahedron" in kinds or "tetra4" in kinds

        # CalculiX export
        ccx_path = tmp_path / "hex_dom.inc"
        part_sets = write_calculix_mesh_include(native, ccx_path)
        assert ccx_path.exists()
        content = ccx_path.read_text("ascii")
        # Should have at least one of these element types
        assert any(t in content for t in ("C3D8", "C3D4", "C3D6"))

    def test_hex_dominant_order2(self, tmp_path):
        step = tmp_path / "holed.step"
        _make_holed_box_step(step)
        out = tmp_path / "mesh_out"

        opts = GeneralMeshOptions(
            dimension=3, strategy="hex-dominant", order=2,
            h_max_rel=0.12, seed=42,
        )
        candidate = generate_general_mesh_candidate(step, out, opts)

        native = candidate.to_native_mesh()
        kinds = {cell.kind for cell in native.elements}
        # Quadratic hex-dominant: hex20, wedge15, tet10
        assert kinds & {"hex20", "wedge15", "tetra10"}


# ---------------------------------------------------------------------------
# Test 4: MeshControls & QualityCriteria pass-through + invalid profile error
# ---------------------------------------------------------------------------


class TestControlsAndCriteria:

    def test_criteria_profile_general_linear(self, tmp_path):
        step = tmp_path / "box.step"
        _make_box_step(step)
        out = tmp_path / "mesh_out"

        opts = GeneralMeshOptions(
            dimension=3, strategy="tet", order=1,
            h_max_rel=0.2, criteria_profile="general_linear", seed=42,
        )
        candidate = generate_general_mesh_candidate(step, out, opts)
        # Should complete without error
        assert candidate.summary is not None
        assert candidate.summary["criteria_evaluation"]["criteria_name"] == "general_linear"

    def test_criteria_strict_and_edge_division_controls(self, tmp_path):
        from caelab_mesher.reconstruction.mesh_controls import EdgeDivisionControl, MeshControls

        step = tmp_path / "box.step"
        _make_box_step(step)
        opts = GeneralMeshOptions(
            dimension=3, strategy="tet", order=1, h_max_rel=0.25,
            criteria_profile="calculix_structural", criteria_strict=True,
            controls=MeshControls(edge_divisions=(EdgeDivisionControl((1,), 4),)),
            seed=42,
        )
        candidate = generate_general_mesh_candidate(step, tmp_path / "strict_out", opts)
        eval_block = candidate.summary["criteria_evaluation"]
        assert eval_block["criteria_name"] == "calculix_structural"
        assert eval_block["off_count"] == 0
        # Also verify "strict" string maps cleanly to strict general_linear
        strict_shortcut = generate_general_mesh_candidate(
            step, tmp_path / "strict_shortcut",
            GeneralMeshOptions(dimension=3, strategy="tet", order=1, h_max_rel=0.25, criteria_profile="strict"),
        )
        assert strict_shortcut.summary["criteria_evaluation"]["off_count"] == 0

    def test_unsupported_dimension_strategy_combination(self, tmp_path):
        step = tmp_path / "plate.step"
        _make_plate_step(step)
        out = tmp_path / "mesh_out"

        opts = GeneralMeshOptions(
            dimension=2, strategy="hex-dominant",
        )
        with pytest.raises(PrepError) as exc_info:
            generate_general_mesh_candidate(step, out, opts)
        assert exc_info.value.code in ("unsupported_profile", "invalid_request")

    def test_unsupported_criteria_profile(self, tmp_path):
        step = tmp_path / "box.step"
        _make_box_step(step)
        out = tmp_path / "mesh_out"

        opts = GeneralMeshOptions(
            dimension=3, strategy="tet", order=1,
            criteria_profile="nonexistent_profile", seed=42,
        )
        with pytest.raises(PrepError) as exc_info:
            generate_general_mesh_candidate(step, out, opts)
        assert exc_info.value.code == "invalid_request"


# ---------------------------------------------------------------------------
# Test 5: Cancellation / failure cleanliness
# ---------------------------------------------------------------------------


class TestCancellationAndFailure:

    def test_cancellation_raises_prep_error(self, tmp_path):
        step = tmp_path / "box.step"
        _make_box_step(step)
        out = tmp_path / "mesh_out"

        # Pre-set cancel event
        cancel = threading.Event()
        cancel.set()

        opts = GeneralMeshOptions(dimension=3, strategy="tet", order=1, h_max_rel=0.2)
        with pytest.raises(PrepError) as exc_info:
            generate_general_mesh_candidate(step, out, opts, cancel_event=cancel)
        assert exc_info.value.code == "cancelled"

    def test_nonexistent_source_raises_prep_error(self, tmp_path):
        out = tmp_path / "mesh_out"
        opts = GeneralMeshOptions(dimension=3, strategy="tet", order=1)
        with pytest.raises(PrepError):
            generate_general_mesh_candidate(
                tmp_path / "nonexistent.step", out, opts,
            )

    def test_output_already_exists_raises_prep_error(self, tmp_path):
        step = tmp_path / "box.step"
        _make_box_step(step)
        out = tmp_path / "mesh_out"
        out.mkdir()  # Pre-create output dir -> mesher rejects it

        opts = GeneralMeshOptions(dimension=3, strategy="tet", order=1)
        with pytest.raises(PrepError):
            generate_general_mesh_candidate(step, out, opts)
