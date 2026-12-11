"""Headless mesh export and CalculiX readback for the WB-09 contract."""

from dataclasses import replace
import errno
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
from types import SimpleNamespace

import gmsh
import numpy as np
import pytest

from calculix_runner import ccx_command
from caelab_prep.adapters.gmsh_backend import GmshBackend
from caelab_prep.adapters.mesher_v3.native_export import ElementBlock, MeshResult
from caelab_prep.application.mesh_candidates import (
    MeshNode, MeshPart, NativeMesh, PhysicalMeshCell, TieSurface, read_mesh_candidate,
)
from caelab_prep.application import mesher_solver_gate
from caelab_prep.application.mesher_solver_gate import write_calculix_mesh_include
from caelab_prep.application.mesher_v3 import generate_mesh_v3, read_mesh_v3
from caelab_prep.cae_core.errors import PrepError


FAMILIES = [
    (2, "S3", 2, 1, (1, 2, 3)),
    (3, "S4", 2, 1, (1, 2, 3, 4)),
    (4, "C3D4", 3, 1, (1, 2, 3, 4)),
    (5, "C3D8", 3, 1, tuple(range(1, 9))),
    (6, "C3D6", 3, 1, tuple(range(1, 7))),
    (9, "S6", 2, 2, tuple(range(1, 7))),
    (11, "C3D10", 3, 2, (1, 2, 3, 4, 5, 6, 7, 8, 10, 9)),
    (16, "S8", 2, 2, tuple(range(1, 9))),
    (17, "C3D20", 3, 2, (1, 2, 3, 4, 5, 6, 7, 8, 9, 12, 14, 10, 17, 19, 20, 18, 11, 13, 15, 16)),
    (18, "C3D15", 3, 2, (1, 2, 3, 4, 5, 6, 7, 10, 8, 13, 15, 14, 9, 11, 12)),
]


def _mesh(kind, name, dimension, order, points):
    nodes = tuple(MeshNode(i, tuple(map(float, point))) for i, point in enumerate(points, 1))
    cell = PhysicalMeshCell(41, dimension, kind, name, order, tuple(n.id for n in nodes), "body")
    part = MeshPart("body", dimension, 7, "Body", (41,))
    return NativeMesh(nodes, (cell,), (part,), "mm", None, "mesh", dimension, (), 0, (), ())


def _result(mesh, connectivity):
    return MeshResult(
        Path("unused.msh"), "calculix", (), (), mesh.ties,
        np.array([n.id for n in mesh.nodes]), np.array([n.xyz for n in mesh.nodes]),
        (ElementBlock(7, mesh.elements[0].element_type, np.array([41]), np.array([connectivity])),),
        None, None, None,
    )


@pytest.mark.parametrize("kind,name,dimension,order,connectivity", FAMILIES, ids=[row[1] for row in FAMILIES])
def test_candidate_and_v3_use_the_same_native_records(tmp_path, kind, name, dimension, order, connectivity):
    mesh = _mesh(kind, name, dimension, order, [(i, -0.12345678901234567, 1.2345678901234568e-120)
                                               for i in range(len(connectivity))])
    path = tmp_path / "candidate.inc"
    assert write_calculix_mesh_include(mesh, path) == {"body": "PART_1"}
    v3_path = tmp_path / "v3.inc"
    assert _result(mesh, connectivity).write_calculix(v3_path) == v3_path
    rows = path.read_text("ascii").splitlines()
    end = 2 + len(connectivity)
    assert rows[:2] == ["** CAELab mesh coordinates in mm", "*NODE"]
    assert rows[end] == f"*ELEMENT,TYPE={name},ELSET=PART_1"
    fields = [row.split(",") for row in rows[2:end]]
    assert all(len(token) <= 20 for row in fields for token in row)
    assert all(float(row[2]) == mesh.nodes[0].xyz[1] for row in fields)
    assert all(row[3] == "1.2345678901235e-120" for row in fields)
    element = ("41", *map(str, connectivity))
    expected = [",".join(element[:16]) + ",", ",".join(element[16:])] if len(element) > 16 else [",".join(element)]
    assert rows[end + 1:] == expected
    assert v3_path.read_text("ascii").splitlines() == [
        rows[0], "*NODE,NSET=ALLN", *rows[2:end], f"*ELEMENT,TYPE={name},ELSET=P7", *expected,
    ]


@pytest.fixture
def tet4():
    return _mesh(4, "Tet4", 3, 1, [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)])


def test_v3_exports_complete_calculix_analysis(tmp_path, tet4):
    result = _result(tet4, (1, 2, 3, 4))
    deck = result.export_analysis(
        tmp_path, support_nodes={"fixed": (1, 2, 3)}, nodal_forces={4: (0, 0, -5.25)},
        young_modulus=210000, poisson_ratio=0.3, mass_density=7.8e-9,
    )
    text = deck.read_text("ascii")
    assert "*ELEMENT,TYPE=C3D4,ELSET=P7\n41,1,2,3,4\n" in text
    assert "*ELASTIC\n210000," in text and "*DENSITY\n" in text
    assert "*CLOAD\n4,3,-5.25\n" in text and text.endswith("*END STEP\n")


def test_v3_include_cannot_overwrite_source_mesh(tmp_path, tet4):
    source = tmp_path / "candidate.msh"
    source.write_bytes(b"original mesh")
    result = replace(_result(tet4, (1, 2, 3, 4)), msh_path=source)
    with pytest.raises(PrepError, match="destination must differ"):
        write_calculix_mesh_include(result, source, overwrite=True)
    assert source.read_bytes() == b"original mesh"


def test_returned_elsets_exclude_empty_parts(tmp_path, tet4):
    empty = replace(tet4.parts[0], uuid="empty", element_ids=())
    path = tmp_path / "mesh.inc"
    sets = write_calculix_mesh_include(replace(tet4, parts=(empty, *tet4.parts)), path)
    assert set(sets) == {"body"}
    assert f"ELSET={sets['body']}\n" in path.read_text("ascii")


def test_new_include_does_not_require_hard_links(tmp_path, tet4, monkeypatch):
    def unsupported(*args):
        raise OSError(errno.EOPNOTSUPP, "Filesystem has no hard links")

    monkeypatch.setattr(os, "link", unsupported)
    path = tmp_path / "mesh.inc"
    write_calculix_mesh_include(tet4, path)
    original = path.read_bytes()
    assert b"41,1,2,3,4\n" in original
    with pytest.raises(FileExistsError):
        write_calculix_mesh_include(tet4, path)
    assert path.read_bytes() == original


@pytest.mark.parametrize("collision", [False, True])
def test_posix_copy_publishes_complete_file_exclusively(tmp_path, tet4, monkeypatch, collision):
    path = tmp_path / "mesh.inc"

    def no_links(*args):
        raise OSError(errno.EOPNOTSUPP, "Filesystem has no hard links")

    def copy(source, target):
        target.write(source.read(5))
        target.flush()
        assert not path.exists()
        if collision:
            path.write_bytes(b"concurrent output")
        target.write(source.read())

    monkeypatch.setattr(mesher_solver_gate, "copyfileobj", copy)
    if os.name == "posix":
        monkeypatch.setattr(os, "link", no_links)
    else:
        # Exercise the POSIX copy on Windows with an exclusive publish operation.
        monkeypatch.setattr(mesher_solver_gate, "os", SimpleNamespace(name="posix", link=no_links))
        monkeypatch.setattr(mesher_solver_gate, "_rename_noreplace", os.link)
    if collision:
        with pytest.raises(FileExistsError):
            write_calculix_mesh_include(tet4, path)
        assert path.read_bytes() == b"concurrent output"
    else:
        write_calculix_mesh_include(tet4, path)
        assert path.read_bytes().endswith(b"41,1,2,3,4\n")
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("error", ["duplicate-node", "nonfinite", "coalesced", "duplicate-element",
                                   "unknown-node", "invalid-id", "ambiguous-part", "unsupported"])
def test_invalid_mesh_leaves_the_destination_intact(tmp_path, tet4, error):
    mesh = tet4
    a, b, *rest = mesh.nodes
    cell, = mesh.elements
    part, = mesh.parts
    if error == "duplicate-node":
        mesh = replace(mesh, nodes=(a, replace(b, id=a.id), *rest))
    elif error == "nonfinite":
        mesh = replace(mesh, nodes=(replace(a, xyz=(math.nan, 0., 0.)), b, *rest))
    elif error == "coalesced":
        value = -1.234567891234567e100
        mesh = replace(mesh, nodes=(replace(a, xyz=(value, 0., 0.)),
                                    replace(b, xyz=(math.nextafter(value, 0.), 0., 0.)), *rest))
    elif error == "duplicate-element":
        mesh = replace(mesh, elements=(cell, cell))
    elif error == "unknown-node":
        mesh = replace(mesh, elements=(replace(cell, node_ids=(1, 2, 3, 99)),))
    elif error == "invalid-id":
        mesh = replace(mesh, elements=(replace(cell, node_ids=(True, 2, 3, 4)),))
    elif error == "ambiguous-part":
        mesh = replace(mesh, parts=(replace(part, element_ids=(41, 41)),))
    else:
        mesh = replace(mesh, elements=(replace(cell, element_type=7),))
    path = tmp_path / "mesh.inc"
    path.write_bytes(b"prior output")
    with pytest.raises(PrepError) as caught:
        write_calculix_mesh_include(mesh, path, overwrite=True)
    assert caught.value.code == ("solver_element_unsupported" if error == "unsupported" else "invalid_candidate")
    assert path.read_bytes() == b"prior output"
    assert list(tmp_path.iterdir()) == [path]


def test_coincident_tie_nodes_keep_distinct_ids(tmp_path):
    mesh = _mesh(5, "Hex8", 3, 1, [(i, 0, 0) for i in range(8)])
    mesh = replace(mesh, nodes=(*mesh.nodes, MeshNode(9, mesh.nodes[0].xyz),
                                *(MeshNode(i, (float(i), 1., 0.)) for i in range(10, 17))),
                   elements=(*mesh.elements, replace(mesh.elements[0], id=42, part_uuid="tie",
                                                     node_ids=tuple(range(9, 17)))),
                   parts=(*mesh.parts, MeshPart("tie", 3, 8, "Tie part", (42,))),
                   ties=(TieSurface((9,), ((41, 1),)),))
    path = tmp_path / "tied.inc"
    assert write_calculix_mesh_include(mesh, path) == {"body": "PART_1", "tie": "PART_2"}
    text = path.read_text("ascii")
    assert "1,0,0,0\n" in text and "9,0,0,0\n" in text
    assert "*ELEMENT,TYPE=C3D8,ELSET=PART_2\n42,9,10,11,12,13,14,15,16\n" in text
    assert "*SURFACE,NAME=MS1,TYPE=ELEMENT\n41,S1\n*TIE,NAME=T1\nSL1,MS1\n" in text
    result = _result(mesh, mesh.elements[0].node_ids)
    result = replace(result, blocks=(*result.blocks, ElementBlock(8, 5, np.array([42]), np.arange(9, 17)[None])))
    v3 = result.write_calculix(tmp_path / "v3-tied.inc").read_text("ascii")
    assert "*ELEMENT,TYPE=C3D8,ELSET=P8\n42,9,10,11,12,13,14,15,16\n" in v3
    assert v3[v3.index("*NSET,NSET=SLN1"):] == text[text.index("*NSET,NSET=SLN1"):]


@pytest.mark.parametrize("kind,order,slave,sides,message", [
    (5, 1, 1, (1,), "master face"),
    (17, 2, 12, (1,), "master face"),  # Gmsh slot 12 is a C3D20 S1 midside node.
    (5, 1, 7, (1, 3), "multiple ties"),
])
def test_calculix_rejects_invalid_tie_membership(tmp_path, kind, order, slave, sides, message):
    _, name, dim, _, conn = next(row for row in FAMILIES if row[0] == kind)
    mesh = _mesh(kind, name, dim, order, [(i, 0, 0) for i in range(len(conn))])
    mesh = replace(mesh, ties=tuple(TieSurface((slave,), ((41, side),)) for side in sides))
    path = tmp_path / "mesh.inc"
    with pytest.raises(PrepError, match=message):
        write_calculix_mesh_include(mesh, path)
    assert not path.exists()
    with pytest.raises(PrepError, match=message):
        _result(mesh, conn).write_calculix(path)
    assert not path.exists()


def test_calculix_tie_checks_the_face_instead_of_the_whole_element(tmp_path):
    mesh = _mesh(5, "Hex8", 3, 1, [(i, 0, 0) for i in range(8)])
    mesh = replace(mesh, ties=(TieSurface((5,), ((41, 1),)),))
    path = tmp_path / "mesh.inc"
    write_calculix_mesh_include(mesh, path)
    assert "*NSET,NSET=SLN1\n5\n" in path.read_text("ascii")


@pytest.mark.parametrize("error", ["nonfinite", "duplicate-element", "repeated-node", "missing-node"])
def test_v3_writer_validates_native_blocks_before_publishing(tmp_path, tet4, error):
    result = _result(tet4, (1, 2, 3, 4))
    if error == "nonfinite":
        result.xyz[0, 0] = math.inf
    elif error == "duplicate-element":
        result = replace(result, blocks=result.blocks * 2)
    else:
        result.blocks[0].nodes[0, 3] = 3 if error == "repeated-node" else 99
    with pytest.raises(PrepError, match="distinct positive IDs|duplicate element or node"):
        result.write_calculix(tmp_path / "rejected.inc")
    assert list(tmp_path.iterdir()) == []


def _write_step(step, *, two_parts=False, length=1):
    gmsh.initialize(readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("block")
        gmsh.model.occ.addBox(0, 0, 0, length, 1, 1)
        if two_parts:
            gmsh.model.occ.addBox(1, 0, 0, 1, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.write(str(step))
    finally:
        gmsh.finalize()


@pytest.mark.parametrize("mode", ["conformal", "tied"])
def test_export_cli_reopens_a_real_v3_candidate(tmp_path, mode):
    step = tmp_path / "blocks.step"
    _write_step(step, two_parts=mode == "tied")
    result = generate_mesh_v3(step, tmp_path / "v3", 0.2 if mode == "tied" else 0.5, mode=mode)
    assert bool(result.ties) == (mode == "tied")
    output = tmp_path / "mesh.inc"
    command = [sys.executable, "-m", "caelab_prep.cli", "export-calculix", str(result.msh_path),
               "--output", str(output)]
    process = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert process.returncode == 0, process.stdout + process.stderr
    python_output = tmp_path / "python.inc"
    assert json.loads(process.stdout)["part_elsets"] == write_calculix_mesh_include(result, python_output)
    assert output.read_bytes() == python_output.read_bytes()
    assert (b"*TIE," in output.read_bytes()) == (mode == "tied")
    output.write_bytes(b"old include")
    process = subprocess.run([*command, "--overwrite"], capture_output=True, text=True, timeout=60)
    assert process.returncode == 0, process.stdout + process.stderr
    assert output.read_bytes() == python_output.read_bytes()
    original = result.msh_path.read_bytes()
    process = subprocess.run(
        [*command[:-1], str(result.msh_path), "--overwrite"], capture_output=True, text=True, timeout=60,
    )
    assert process.returncode == 1
    assert json.loads(process.stdout)["error"]["code"] == "invalid_request"
    with pytest.raises(PrepError, match="destination must differ"):
        write_calculix_mesh_include(result.to_native_mesh(), result.msh_path, overwrite=True)
    assert result.msh_path.read_bytes() == original


def test_v3_reopen_rejects_ungrouped_volume_with_matching_entity_tag(tmp_path):
    path = tmp_path / "ungrouped.msh"
    gmsh.initialize(readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("volumes")
        ungrouped = gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        grouped = gmsh.model.occ.addBox(2, 0, 0, 1, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.model.addPhysicalGroup(3, [grouped], ungrouped, f"Part_{ungrouped}")
        gmsh.model.mesh.generate(3)
        gmsh.option.setNumber("Mesh.Binary", 1)
        gmsh.option.setNumber("Mesh.SaveAll", 1)
        gmsh.model.setAttribute("CAELabV3", ['{"version":1,"solver_target":"calculix","ties":[]}'])
        gmsh.write(str(path))
    finally:
        gmsh.finalize()
    with pytest.raises(PrepError, match="exactly one physical part"):
        read_mesh_v3(path)


def test_v3_reopen_preserves_default_opencourant_ramp(tmp_path):
    step = tmp_path / "beam.step"
    _write_step(step, length=12)
    result = generate_mesh_v3(step, tmp_path / "v3", 0.5, solver_target="opencourant")
    x = result.xyz[:, 0]
    supports = tuple(map(int, result.node_tags[x == x.min()]))
    load_node = int(result.node_tags[x.argmax()])
    options = dict(support_nodes={"fixed": supports}, nodal_forces={load_node: (0, 0, -5)},
                   young_modulus=210000, poisson_ratio=0.3, mass_density=7.8e-9)
    original = result.export_analysis(tmp_path / "original", **options)
    reopened = read_mesh_v3(result.msh_path)
    exported = reopened.export_analysis(tmp_path / "reopened", **options)
    assert exported.with_name("model_0001.rad").read_bytes() == original.with_name("model_0001.rad").read_bytes()
    assert exported.read_bytes() == original.read_bytes()
    assert reopened.mesh_volume == result.mesh_volume > 0


def test_v3_reopen_rejects_folded_hex20_with_positive_volume(tmp_path):
    step = tmp_path / "block.step"
    _write_step(step)
    generated = generate_mesh_v3(step, tmp_path / "v3", 1.0, order=2)
    assert read_mesh_v3(generated.msh_path).mesh_volume == generated.mesh_volume
    folded = tmp_path / "folded.msh"
    gmsh.initialize(readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(generated.msh_path))
        mesh = gmsh.model.mesh
        elements, connectivity = mesh.getElementsByType(17)
        bricks = connectivity.reshape(-1, 20)
        brick = next(row for row in bricks if np.count_nonzero(bricks == row[8]) == 1)
        start = mesh.getNode(int(brick[0]))[0]
        end = mesh.getNode(int(brick[1]))[0]
        mesh.setNode(int(brick[8]), start + 0.95 * (end - start), [])
        nodes = mesh.getElementProperties(17)[4]
        gauss, weights = mesh.getIntegrationPoints(17, "Gauss5")
        nodal_det = mesh.getJacobians(17, nodes)[1]
        gauss_det = mesh.getJacobians(17, gauss)[1]
        assert nodal_det.min() < 0 and gauss_det.min() < 0
        assert (gauss_det.reshape(len(elements), -1) @ weights).sum() == pytest.approx(generated.mesh_volume)
        gmsh.option.setNumber("Mesh.Binary", 1)
        gmsh.write(str(folded))
    finally:
        gmsh.finalize()
    with pytest.raises(PrepError, match="Jacobian"):
        read_mesh_v3(folded)


@pytest.mark.parametrize("extension", [".step", ".stp", ".brep"])
def test_v3_cli_refuses_to_overwrite_source_cad(tmp_path, extension):
    step = tmp_path / ("block.brep" if extension == ".brep" else "block.step")
    _write_step(step)
    if extension == ".stp":
        step = step.rename(step.with_suffix(extension))
    generated = generate_mesh_v3(step, tmp_path / "v3", 1.0)
    original = step.read_bytes()
    process = subprocess.run(
        [sys.executable, "-m", "caelab_prep.cli", "export-calculix", str(generated.msh_path),
         "--output", str(step), "--overwrite"], capture_output=True, text=True, timeout=60,
    )
    assert process.returncode == 1, process.stdout + process.stderr
    assert json.loads(process.stdout)["error"]["code"] == "invalid_request"
    assert step.read_bytes() == original


@pytest.mark.parametrize("structured,keyword", [(False, "C3D10"), (True, "C3D20")])
def test_export_reads_generated_quadratic_metadata(tmp_path, structured, keyword):
    step = tmp_path / "block.step"
    _write_step(step)
    result = GmshBackend().generate(
        step, tmp_path / "generated", 0.5, dimension=3, structured_blocks=structured, element_order=2,
    )
    candidate = read_mesh_candidate(result["assets"]["metadata"])
    output = tmp_path / "mesh.inc"
    assert write_calculix_mesh_include(candidate, output) == {result["volumes"][0]["uuid"]: "PART_1"}
    assert f"*ELEMENT,TYPE={keyword},ELSET=PART_1\n" in output.read_text("ascii")
    with pytest.raises(PrepError, match="poor-quality elements"):
        candidate.to_native_mesh()


@pytest.mark.parametrize("structured,element_type", [(False, 11), (True, 17)], ids=["Tet10", "Hex20"])
def test_legacy_export_rejects_nonpositive_quadratic_jacobian(tmp_path, structured, element_type):
    step = tmp_path / "block.step"
    _write_step(step)
    data = GmshBackend().generate(step, tmp_path / "generated", 0.5, dimension=3,
                                  structured_blocks=structured, element_order=2)
    msh = Path(data["assets"]["msh"])
    gmsh.initialize(readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.open(str(msh))
        mesh = gmsh.model.mesh
        elements, connectivity = mesh.getElementsByType(element_type)
        a, b = map(int, connectivity[:2])
        a_xyz, a_params, _, _ = mesh.getNode(a)
        b_xyz, b_params, _, _ = mesh.getNode(b)
        mesh.setNode(a, b_xyz, a_params)
        mesh.setNode(b, a_xyz, b_params)
        assert mesh.getElementQualities(elements[:1], "minDetJac")[0] < 0
        gmsh.option.setNumber("Mesh.Binary", 1)
        gmsh.option.setNumber("Mesh.SaveAll", 1)
        gmsh.write(str(msh))
    finally:
        gmsh.finalize()
    for node, new_xyz in ((a, b_xyz), (b, a_xyz)):
        i = data["mesh"]["nodes"]["ids"].index(node)
        data["mesh"]["nodes"]["coordinates"][i] = new_xyz.tolist()
    metadata = Path(data["assets"]["metadata"])
    metadata.write_text(json.dumps(data), encoding="utf-8")
    candidate = read_mesh_candidate(metadata)
    output = tmp_path / "mesh.inc"
    with pytest.raises(PrepError, match="poor-quality elements") as error:
        write_calculix_mesh_include(candidate, output)
    assert int(elements[0]) in error.value.details["element_ids"]
    assert not output.exists()


def test_export_cli_reads_persisted_mesh_and_requires_explicit_overwrite(tmp_path):
    step = tmp_path / "block.step"
    _write_step(step)
    result = GmshBackend().generate(step, tmp_path / "generated", 0.5, dimension=3)
    metadata = Path(result["assets"]["metadata"])
    original = metadata.read_bytes()
    output = tmp_path / "mesh.inc"
    command = [sys.executable, "-m", "caelab_prep.cli", "export-calculix", str(metadata),
               "--length-unit", "mm", "--output"]

    def run(path, *flags):
        process = subprocess.run([*command, str(path), *flags], capture_output=True, text=True, timeout=60)
        return process.returncode, json.loads(process.stdout)

    assert run(output) == (0, {"output": str(output), "part_elsets": {result["volumes"][0]["uuid"]: "PART_1"}})
    exported = output.read_bytes()
    assert b"*ELEMENT,TYPE=C3D4,ELSET=PART_1\n" in exported
    output.write_bytes(b"existing")
    status, report = run(output)
    assert status == 1 and report["error"]["code"] == "FileExistsError"
    assert output.read_bytes() == b"existing"
    assert run(output, "--overwrite")[0] == 0
    assert output.read_bytes() == exported
    assert run(metadata, "--overwrite")[0] == 1
    assert metadata.read_bytes() == original


def test_legacy_export_cannot_overwrite_original_step(tmp_path):
    step = tmp_path / "block.step"
    _write_step(step)
    data = GmshBackend().generate(step, tmp_path / "generated", 0.5, dimension=3)
    original = step.read_bytes()
    process = subprocess.run(
        [sys.executable, "-m", "caelab_prep.cli", "export-calculix", data["assets"]["metadata"],
         "--output", str(step), "--overwrite"], capture_output=True, text=True, timeout=60,
    )
    assert process.returncode == 1, process.stdout + process.stderr
    assert json.loads(process.stdout)["error"]["code"] == "invalid_request"
    assert step.read_bytes() == original
    candidate = read_mesh_candidate(data["assets"]["metadata"])
    with pytest.raises(PrepError, match="destination must differ"):
        write_calculix_mesh_include(candidate.to_native_mesh(), step, overwrite=True)


@pytest.mark.parametrize("kind,name,dimension,order,connectivity", [FAMILIES[6], FAMILIES[8]],
                         ids=["Tet10", "Hex20"])
def test_ccx_solves_quadratic_include(tmp_path, kind, name, dimension, order, connectivity):
    command = ccx_command(tmp_path, "control", required=os.environ.get("CAELAB_REQUIRE_CCX") == "1")
    gmsh.initialize(readConfigFiles=False)
    try:
        points = np.array(gmsh.model.mesh.getElementProperties(kind)[4]).reshape(-1, dimension)
    finally:
        gmsh.finalize()
    mesh = _mesh(kind, name, dimension, order, points)
    assert write_calculix_mesh_include(mesh, tmp_path / "mesh.inc") == {"body": "PART_1"}
    floor = [str(n.id) for n in mesh.nodes if n.xyz[2] == points[:, 2].min()]
    load = next(n.id for n in mesh.nodes if n.xyz[2] == points[:, 2].max())
    deck = ["*INCLUDE,INPUT=mesh.inc", "*MATERIAL,NAME=STEEL", "*ELASTIC", "200000,0.3",
            "*SOLID SECTION,ELSET=PART_1,MATERIAL=STEEL", "*NSET,NSET=SUPPORT", ",".join(floor),
            "*BOUNDARY", "SUPPORT,1,3", "*STEP", "*STATIC", "*CLOAD", f"{load},3,-5",
            "*NODE PRINT,NSET=SUPPORT,TOTALS=ONLY", "RF", "*END STEP"]
    (tmp_path / "control.inp").write_text("\n".join(deck) + "\n", encoding="ascii")
    solve = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, OMP_NUM_THREADS="1"))
    assert solve.returncode == 0 and "Job finished" in solve.stdout, solve.stdout + solve.stderr
    data = (tmp_path / "control.dat").read_text(encoding="ascii")
    match = re.search(r"total force[^\n]*\n\s*([-+\d.E]+)\s+([-+\d.E]+)\s+([-+\d.E]+)", data, flags=re.I)
    assert match, data
    assert tuple(map(float, match.groups())) == pytest.approx((0, 0, 5), abs=1e-6)
