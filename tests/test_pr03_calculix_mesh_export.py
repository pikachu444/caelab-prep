"""Headless mesh export and CalculiX readback for the WB-09 contract."""

from dataclasses import replace
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

import gmsh
import numpy as np
import pytest

from calculix_runner import ccx_command
from caelab_prep.adapters.gmsh_backend import GmshBackend
from caelab_prep.adapters.mesher_v3.native_export import ElementBlock, MeshResult
from caelab_prep.application.mesh_candidates import MeshNode, MeshPart, NativeMesh, PhysicalMeshCell, TieSurface
from caelab_prep.application.mesher_solver_gate import write_calculix_mesh_include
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


def test_export_cli_reads_persisted_mesh_and_requires_explicit_overwrite(tmp_path):
    step = tmp_path / "block.step"
    gmsh.initialize(readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("block")
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.write(str(step))
    finally:
        gmsh.finalize()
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
