"""PR #88: crash-deck material references, authoring and native execution."""
import os
from pathlib import Path
import re
import subprocess
from uuid import uuid4

import pytest

from caelab_prep.application import PrepSession
from caelab_prep.application.external_mesh import import_standalone_mesh
from caelab_prep.application.mesh_candidates import CellInventory, MeshCell, MeshNode, MeshPart, NativeMesh
from caelab_prep.application.rad_provider import RadProvider
from caelab_prep.cae_core import PrepError
from test_mesh_adoption import _native
from test_mesh_candidates import real_candidate
from test_modeling_commands import cli
from test_structured_adoption import quad


def _reals(*values):
    return "".join(f"{value:20.12g}" for value in values)


def _ids(*values):
    return "".join(f"{value:10d}" for value in values)


def _card(session, keyword):
    return next(card for card in session.list_cards() if card["keyword"] == keyword)


def _fields(session, card_id):
    return {field["name"]: field["value"] for field in session.card_fields(card_id)}


def _open_rad(path):
    session = PrepSession()
    session.open_rad(str(path))
    return session


def _imported_law2(identifier, family, *, iflag=0):
    hardening = (270., 450., .6) if iflag == 0 else (270., 362.8, .2885)
    # The Workbench crash builder omits the optional thermal row.
    return [f"/MAT/{family}/{identifier}", f"Steel {identifier}", _reals(7.8e-9),
            _reals(210000, .3) + _ids(iflag, 1), _reals(*hardening, 1e30, 1e30),
            _reals(0, 0) + _ids(1, 0) + _reals(0, 0), ""]


def _build_crash_deck(directory, family="LAW2", length="mm"):
    """Small independent RAD fixture in the five-PART Workbench crash layout."""
    directory.mkdir()
    units = f"{'Mg':>20}{length:>20}{'s':>20}"
    root = ["#RADIOSS STARTER", "/BEGIN", "Five-part crash assembly", _ids(2024), units, units]
    geometry = ["/NODE"]
    elements = []
    for part, name, prop, material in (
        (1, "Bumper beam", 11, 21), (2, "Left crash box", 11, 21),
        (3, "Right crash box", 11, 21), (4, "Solid core", 14, 22), (5, "Impactor", 11, 23),
    ):
        root += [f"/PART/{part}", name, _ids(prop, material, 0)]
        x = 30. * part
        points = [(x, 0, 0), (x + 10, 0, 0), (x, 10, 0)]
        if part == 4:
            points.append((x, 0, 10))
        node_ids = tuple(range(10 * part, 10 * part + len(points)))
        geometry += [_ids(node) + _reals(*point) for node, point in zip(node_ids, points)]
        header = "TETRA4" if part == 4 else "SH3N"
        elements += [f"/{header}/{part}", _ids(part, *node_ids)]
    root += ["/PROP/SHELL/11", "Crash shell", _ids(24, 4, 2, 2) + " " * 20 + _reals(1),
             _reals(0, 0, 0, 0, .015), _ids(5) + " " * 10 + _reals(1.8, 5 / 6) + " " * 10 + _ids(2, 0)]
    root += ["/PROP/SOLID/14", "Core solid", _ids(1, 4, 0, 0, 0, 0, 1000, 1),
             _reals(1.1, .05, .1, 0, 0), _reals(0, 0, 0, 0, 0)]
    for material in (21, 22, 23):
        if family in ("LAW1", "ELAST", "LAW36", "PLAS_TAB", "VOID"):
            rows = [f"/MAT/{family}/{material}", f"Existing {family}", _reals(7.8e-9), _reals(210000, .3)]
            if family in ("LAW36", "PLAS_TAB"):
                # A true-stress curve for the imported tabulated material.
                rows[3] = _reals(210000, .3, 1e30)
                rows += [_ids(1, 0) + _reals(0, 0, 0), _ids(31) + _reals(1) + _ids(0) + _reals(0, 0)]
        else:
            rows = _imported_law2(material, family)
        root += rows
    if family in ("LAW36", "PLAS_TAB"):
        root += ["/FUNCT/31", "Flow stress", _reals(0, 270), _reals(.2, 450)]
    root += ["#include crash_mesh.inc", "/END", ""]
    (directory / "crash_mesh.inc").write_text("\n".join(geometry + elements + ["#enddata", ""]), encoding="ascii")
    path = directory / "crash_0000.rad"
    path.write_text("\n".join(root), encoding="ascii")
    return path


def _mesh(dimension, directory=None):
    points = ((0., 0., 0.), (10., 0., 0.), (0., 10., 0.), (0., 0., 10.))[:dimension + 1]
    node_ids = tuple(range(1, len(points) + 1))
    element_type, name = (2, "Triangle 3") if dimension == 2 else (4, "Tetrahedron 4")
    if directory is not None:
        # One actual standalone MSH part. In the solver fixture this also
        # verifies the same file-to-part path used by the CLI.
        directory.mkdir()
        source = directory / "sixth.msh"
        rows = ["$MeshFormat", "2.2 0 8", "$EndMeshFormat", "$Nodes", str(len(points))]
        rows += [" ".join(map(str, (node, *point))) for node, point in zip(node_ids, points)]
        rows += ["$EndNodes", "$Elements", "1", " ".join(map(str, (1, element_type, 2, 0, 1, *node_ids))),
                 "$EndElements", ""]
        source.write_text("\n".join(rows), encoding="ascii")
        return import_standalone_mesh(source, directory / "assets", length_unit="mm").to_native_mesh()
    identity = str(uuid4())
    return NativeMesh(
        tuple(MeshNode(node, point) for node, point in zip(node_ids, points)),
        (MeshCell(1, dimension, element_type, name, 1, node_ids, identity),),
        (MeshPart(identity, dimension, 1, "New part", (1,)),), "mm", None, str(uuid4()), dimension,
        (CellInventory(dimension, element_type, name, 1, 1, "physical", True),), 0, (), (), source_kind="mesher_v3",
    )


def _adopt_crash_parts(session, mesh, family):
    prop, material = (11, 21) if mesh.dimension == 2 else (14, 22)
    section = _card(session, f"/PROP/{'SHELL' if mesh.dimension == 2 else 'SOLID'}/{prop}")["id"]
    existing = _card(session, f"/MAT/{family}/{material}")["id"]
    result = session.adopt_mesh_candidate(mesh, material_id=existing, property_id=section, name="Sixth part")
    assignments = [session.part_assignments(part) for part in result["part_ids"]]
    assert {assignment["material_id"] for assignment in assignments} == {existing}
    assert {assignment["native_part_id"] for assignment in assignments} == set(range(6, 6 + len(mesh.parts)))
    return result, (prop, material)


@pytest.mark.parametrize(("family", "dimension"), [
    ("LAW1", 2), ("ELAST", 3), ("LAW2", 2), ("PLAS_JOHNS", 3), ("LAW36", 3), ("PLAS_TAB", 2),
])
def test_existing_material_adoption_assignment_and_export(tmp_path, family, dimension):
    path = _build_crash_deck(tmp_path / "source", family)
    original = path.read_bytes()
    original_mesh = path.with_name("crash_mesh.inc").read_bytes()
    session = _open_rad(path)
    assert len(session.assignable_materials()) == 3
    material_bytes = {item["id"]: session.card_text(item["id"]) for item in session.assignable_materials()}
    mesh = _mesh(dimension)
    result, assignment = _adopt_crash_parts(session, mesh, family)
    part, = result["part_ids"]
    assert session.describe()["element_count"] == 6
    session.undo()
    assert session.describe()["element_count"] == 5
    session.redo()
    alternate = _card(session, f"/MAT/{family}/23")["id"]
    session.assign_part(part, material_id=alternate)
    assert session.part_assignments(part)["material_id"] == alternate
    session.undo()
    assert _fields(session, part)["material_id"] == assignment[1]
    assert all(session.card_text(card_id) == raw for card_id, raw in material_bytes.items())

    output = tmp_path / "export" / "adopted_0000.rad"
    session.export_rad(str(output))
    nodes, elements, parts = _native(output.read_bytes())
    _, input_elements, _ = _native(original_mesh)
    assert set(parts) == set(range(1, 7)) and parts[6] == assignment
    element_id = result["element_id_map"][1]
    assert element_id not in input_elements
    assert elements[element_id] == (6, tuple(result["node_id_map"][node] for node in mesh.elements[0].node_ids))
    assert nodes == {result["node_id_map"][node.id]: node.xyz for node in mesh.nodes}
    assert path.read_bytes() == original and output.with_name("crash_mesh.inc").read_bytes() == original_mesh


def test_cad_preview_adopts_existing_law2(tmp_path, real_candidate):
    _, _, candidate = real_candidate
    mesh = candidate.to_native_mesh()
    session = _open_rad(_build_crash_deck(tmp_path / "source"))
    adopted, _ = _adopt_crash_parts(session, mesh, "LAW2")
    assert len(adopted["part_ids"]) == len(mesh.parts)
    assert session.describe()["element_count"] == 5 + len(mesh.elements)


def test_structured_quad_preview_adopts_existing_law2(tmp_path, quad):
    _, mesh = quad
    session = _open_rad(_build_crash_deck(tmp_path / "source", length=mesh.length_unit))
    adopted, _ = _adopt_crash_parts(session, mesh, "LAW2")
    assert len(adopted["element_id_map"]) == len(mesh.elements)


def test_law2_create_edit_copy_case_export_and_reopen(tmp_path):
    source = _build_crash_deck(tmp_path / "source")
    session = _open_rad(source)
    provider = RadProvider(session)
    imported = _card(session, "/MAT/LAW2/23")
    assert "tmelt" not in _fields(session, imported["id"])  # omitted row stays byte-for-byte intact
    assert "object.copy" in provider.available_operations(provider.ref_for_card(imported))
    copied = session.copy_card(imported["id"], name="Impactor spare", native_id=24)["card_id"]
    assert session.card_text(copied).splitlines()[2:] == session.card_text(imported["id"]).splitlines()[2:]
    session.delete_card(copied)

    assert "material.law2.create" in provider.available_operations()
    spec = provider.operation_spec("material.law2.create")
    assert next(field for field in spec.fields if field.name == "family").choices == ("LAW2", "PLAS_JOHNS")
    created = session.create_material("New steel", 7.8e-9, 210000, .3, family="LAW2", native_id=41,
                                      a=275, b=480, n=.52, c=.015, eps0=1,
                                      m=1.05, tmelt=1790, tr=293, rho_cp=3.5, eps_max=.8, sig_max0=850)["card_id"]
    part = _card(session, "/PART/4")
    mat_field = next(field for field in provider.operation_spec("part.assign", provider.ref_for_card(part)).fields
                     if field.name == "material")
    assert created in {ref.object_id for ref in mat_field.choices if ref is not None}
    session.assign_part(part["id"], material_id=created)
    session.set_fields(created, {"b": 465, "eps_max": .85})
    revision = session.describe()["revision"]
    with pytest.raises(PrepError) as exc:
        session.set_fields(created, {"a": 300, "eps0": 0})
    assert exc.value.code == "invalid_value" and session.describe()["revision"] == revision
    case = session.create_analysis_case("Crash smoke", [], 20e-6, 10e-6, "s")["case_id"]
    project = tmp_path / "crash.caeprep"
    session.save_project(str(project))
    reopened = PrepSession()
    reopened.open_project(str(project))
    assert reopened.part_assignments(part["id"])["material_id"] == created
    assert _fields(reopened, created) == pytest.approx({
        "density": 7.8e-9, "young_modulus": 210000, "poisson_ratio": .3, "a": 275, "b": 465, "n": .52,
        "eps_max": .85, "sig_max0": 850, "c": .015, "eps0": 1, "m": 1.05, "tmelt": 1790, "rho_cp": 3.5, "tr": 293,
    })
    output = tmp_path / "export" / "assigned_0000.rad"
    exported = reopened.export_analysis_case(str(output), case)
    assert Path(exported["engine_path"]).is_file()
    assert _native(output.read_bytes())[2][4] == (14, 41)
    assert output.with_name("crash_mesh.inc").read_bytes() == source.with_name("crash_mesh.inc").read_bytes()
    lines = output.read_text(encoding="ascii").splitlines()
    start = lines.index("/MAT/LAW2/41")
    assert [float(lines[start + 4][i:i + 20]) for i in range(0, 100, 20)] == [275, 465, .52, .85, 850]
    assert [float(lines[start + 6][i:i + 20]) for i in range(0, 80, 20)] == [1.05, 1790, 3.5, 293]


def test_cli_create_assign_and_inspect_plas_johns(tmp_path):
    path = _build_crash_deck(tmp_path / "source")
    code, form = cli("model", path, "material.law2.create", "--describe")
    assert code == 0 and {"family", "a", "b", "n", "tmelt"} <= {field["name"] for field in form["fields"]}
    created = tmp_path / "created.caeprep"
    code, result = cli("model", path, "material.law2.create", "--set", "family=PLAS_JOHNS",
                       "--set", "native_id=42", "--set", "density=7.8e-9", "--set", "young_modulus=210000",
                       "--set", "a=.285", "--unit", "a=GPa", "--output", created)
    assert code == 0, result
    assigned = tmp_path / "assigned.caeprep"
    code, result = cli("model", created, "part.assign", "--target", "/PART/1",
                       "--set", "material=/MAT/PLAS_JOHNS/42", "--output", assigned)
    assert code == 0, result
    code, fields = cli("fields", assigned, "--card", "/MAT/PLAS_JOHNS/42")
    assert code == 0
    values = {field["name"]: field["value"] for field in fields}
    assert (values["a"], values["b"], values["n"], values["c"], values["tmelt"]) == (285, 0, 1, 0, 0)
    output = tmp_path / "export" / "cli_0000.rad"
    code, result = cli("export", assigned, "--output", output)
    assert code == 0, result
    assert _native(output.read_bytes())[2][1] == (11, 42)


def test_reject_nonstructural_and_keep_unsupported_law2_variant_raw(tmp_path):
    path = _build_crash_deck(tmp_path / "source")
    root = path.read_text(encoding="ascii")
    unit_row = f"{'Mg':>20}{'mm':>20}{'s':>20}"
    extra = "\n".join(["/UNIT/4", "Card units", unit_row, *_imported_law2("29/4", "PLAS_JOHNS", iflag=1),
                       "/MAT/VOID/51", "Void", ""])
    path.write_text(root.replace("/END", extra + "/END"), encoding="ascii")
    session = _open_rad(path)
    variant = _card(session, "/MAT/PLAS_JOHNS/29/4")["id"]
    assert variant in {card["id"] for card in session.assignable_materials()}
    assert set(_fields(session, variant)).isdisjoint({"a", "b", "n"})
    copy = session.copy_card(variant, native_id=52)["card_id"]
    assert session.card_text(copy).splitlines()[0] == "/MAT/PLAS_JOHNS/52/4"
    session.set_field(copy, "young_modulus", 200000)
    assert _fields(session, copy)["young_modulus"] == 200000
    part = _card(session, "/PART/1")["id"]
    session.assign_part(part, material_id=variant)
    assert session.part_assignments(part)["material_id"] == variant
    void = _card(session, "/MAT/VOID/51")["id"]
    shell = _card(session, "/PROP/SHELL/11")["id"]
    assert void not in {card["id"] for card in session.assignable_materials(part_id=part)}
    assert session.assignable_materials(element_kind="tetra10") == []
    assert session.assignable_materials(part_id=part, element_kind="tetra10") == []
    revision = session.describe()["revision"]
    with pytest.raises(PrepError) as assignment_error:
        session.assign_part(part, material_id=void)
    with pytest.raises(PrepError) as adoption_error:
        session.adopt_mesh_candidate(_mesh(2), material_id=void, property_id=shell)
    assert assignment_error.value.code == adoption_error.value.code == "unsupported_operation"
    assert session.describe()["revision"] == revision


def _solver():
    root_path = os.environ.get("OPENCOURANT_PATH")
    starter_path = os.environ.get("CAELAB_STARTER")
    engine_path = os.environ.get("CAELAB_ENGINE")
    if not (root_path or starter_path or engine_path):
        pytest.skip("Set OPENCOURANT_PATH or CAELAB_STARTER and CAELAB_ENGINE for native smoke.")
    platform = "win64" if os.name == "nt" else "linux64"
    suffix = "_win64.exe" if os.name == "nt" else "_linux64_gf"
    root = Path(root_path).resolve() if root_path else Path(starter_path or engine_path).resolve().parents[1]
    starter = Path(starter_path or root / "exec" / ("starter" + suffix)).resolve()
    engine = Path(engine_path or root / "exec" / ("engine" + suffix)).resolve()
    assert starter.is_file() and engine.is_file(), (starter, engine)
    libraries = [root / f"extlib/hm_reader/{platform}", root / f"extlib/h3d/lib/{platform}"]
    env = dict(os.environ, OPENCOURANT_PATH=str(root), OPENRADIOSS_PATH=str(root),
               RAD_CFG_PATH=os.environ.get("RAD_CFG_PATH", str(root / "hm_cfg_files")),
               RAD_H3D_PATH=os.environ.get("RAD_H3D_PATH", str(libraries[-1])),
               OMP_NUM_THREADS="1", OMP_STACKSIZE="400m")
    if os.name == "nt":
        libraries += [root / "extlib/intelOneAPI_runtime/win64"]
        env["PATH"] = os.pathsep.join([str(path) for path in libraries] + [env.get("PATH", "")])
    else:
        env["LD_LIBRARY_PATH"] = os.pathsep.join([str(path) for path in libraries] + [env.get("LD_LIBRARY_PATH", "")])
    return starter, engine, env


@pytest.mark.parametrize("dimension", [2, 3], ids=["shell", "solid"])
def test_actual_crash_law2_starter_and_engine(tmp_path, dimension):
    starter, engine, env = _solver()
    session = _open_rad(_build_crash_deck(tmp_path / "source"))
    _adopt_crash_parts(session, _mesh(dimension, tmp_path / "msh"), "LAW2")
    family = "LAW2" if dimension == 2 else "PLAS_JOHNS"
    new_mat = session.create_material("New Johnson-Cook steel", 7.85e-9, 205000, .29,
                                       family=family, a=285, b=445, n=.55, c=.015,
                                       eps0=1., m=1.05, tmelt=1790, tr=293, rho_cp=3.5)["card_id"]
    session.assign_part(_card(session, "/PART/5")["id"], material_id=new_mat)
    moving = session.create_node_group("Impactor nodes", [50, 51, 52])["card_id"]
    session.create_initial_velocity("Impactor velocity", moving, [-10000., 0., 0.])
    output = session.export_solver_inputs(str(tmp_path / "export" / "crash_0000.rad"), 2e-5, 1e-5)
    cwd = Path(output["starter_path"]).parent
    for executable, args, label in (
        (starter, ["-i", "crash_0000.rad", "-np", "1"], "starter"),
        (engine, ["-i", "crash_0001.rad"], "engine"),
    ):
        run = subprocess.run([str(executable), *args], cwd=cwd, env={**env, "PWD": str(cwd)},
                             capture_output=True, text=True, errors="replace", timeout=60)
        log = run.stdout + run.stderr
        (cwd / f"{label}.stdout.log").write_text(log, encoding="utf-8")
        assert run.returncode == 0 and "NORMAL TERMINATION" in log, log
        if label == "starter":
            assert "0 ERROR(S)" in log and "0 WARNING(S)" in log, log
        else:
            cycles = re.search(r"TOTAL NUMBER OF CYCLES\s*:\s*(\d+)", log)
            assert cycles and int(cycles[1]) > 1, log
    assert any(path.stat().st_size for path in cwd.glob("crashA*"))
