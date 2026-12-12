"""Native model lifecycle coverage for independently defined shell morphing."""
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys

import pytest

from caelab_prep.application import PrepSession
from caelab_prep.application import mesh_edit_candidates as edits
from caelab_prep.cae_core import PrepError
from caelab_prep.radioss.modeling import material_block, shell_block


def grid_model(folder, *, size=20, spacing=10):
    """400 quads, a shared part boundary, and a disconnected coincident quad."""
    folder.mkdir(parents=True)
    starter = folder / "morph_0000.rad"
    text = "/BEGIN\nShell morph validation\n      2024         0\n" + f"{'Mg':>20}{'mm':>20}{'s':>20}\n" * 2
    text += material_block(41, "Elastic shell", 7.8e-9, 210000, .3) + shell_block(21, "Shell", 1)
    for part in (1, 2):
        text += f"/PART/{part}\nPanel {part}\n{21:10}{41:10}{0:10}\n"
    starter.write_text(text + "#include mesh.inc\n/END\n")
    node_id = lambda x, y: 1 + y * (size + 1) + x
    points = {node_id(x, y): (x * spacing, y * spacing, 0) for y in range(size + 1) for x in range(size + 1)}
    # Identical coordinates do not establish topology, including within one part.
    points.update({1001: (100, 100, 0), 1002: (110, 100, 0), 1003: (110, 110, 0), 1004: (100, 110, 0)})
    mesh = "/NODE\n" + "".join(f"{i:10}{x:20g}{y:20g}{z:20g}\n" for i, (x, y, z) in points.items())
    for part in (1, 2):
        mesh += f"/SHELL/{part}\n"
        for y in range(size):
            for x in range(size):
                if (1 if x < 15 else 2) != part:
                    continue
                values = (1 + y * size + x, node_id(x, y), node_id(x + 1, y), node_id(x + 1, y + 1), node_id(x, y + 1))
                mesh += "".join(f"{value:10}" for value in values) + "\n"
        if part == 1:
            mesh += "".join(f"{value:10}" for value in (1001, 1001, 1002, 1003, 1004)) + "\n"
    (folder / "mesh.inc").write_text(mesh)
    return starter


def opened_grid(tmp_path):
    session = PrepSession()
    session.open_rad(grid_model(tmp_path / "model"))
    return session


def refs(session, *nodes):
    return [session.resolve_entity_reference("node", node)["reference"] for node in nodes]


def points(session):
    view = session.mesh_view()
    return dict(zip(view["node_ids"], view["points"]))


def test_native_morph_preview_apply_undo_redo_save_reopen_export(tmp_path):
    session = opened_grid(tmp_path)
    baseline = points(session)
    original = {resource.id: resource.raw for resource in session._deck_resources()}
    group = session.create_node_group("Moved mount", [221, 222])["card_id"]
    session.create_boundary_condition("Fixed mount", group, [True] * 3, [False] * 3)
    revision = session.document.revision
    tokens = session.document.tokens()
    events = []
    session.subscribe(events.append)
    plan = session.plan_node_morph(refs(session, 221, 222), (0, 0, 1), length_unit="mm", rings=5)
    assert session.document.revision == revision and session.document.tokens() == tokens and events == []
    assert plan["morph"]["seed_count"] == 2 and len(plan["nodes"]) > 50
    assert group in plan["stale_targets"]
    assert all(not quality["problems"] for quality in plan["quality_after"])
    session.apply_node_move(plan["plan_id"], expected_revision=revision, expected_document_id=plan["document_id"])
    assert session.document.revision == revision + 1 and len(events) == 1
    moved = points(session)
    assert moved[221][2] == moved[222][2] == 1
    assert 0 < moved[220][2] < 1
    for node in (226, 227, 1001, 1002, 1003, 1004):
        assert moved[node] == baseline[node]  # Shared boundary, next part, coincident disconnected patch.
    assert all(resource.raw == original[resource.id] for resource in session._deck_resources())
    session.undo()
    assert points(session) == baseline and not session.mesh_relationships()["stale_targets"]
    session.redo()
    assert points(session) == moved
    project = tmp_path / "morphed.caeprep"
    session.save_project(project)
    code = '''import json,sys
from pathlib import Path
from caelab_prep.application import PrepSession
from caelab_prep.cae_core import PrepError
s=PrepSession();s.open_project(sys.argv[1])
try:
 s.export_rad(Path(sys.argv[1]).with_name('blocked_0000.rad'))
except PrepError as e:
 assert e.code == 'stale_mesh_targets'
else:
 raise AssertionError('Export accepted stale morph targets')
print(json.dumps({'mesh':s.mesh_view(mutable=True),'relations':s.mesh_relationships()}))
'''
    reopened = json.loads(subprocess.check_output([sys.executable, "-c", code, str(project)], text=True))
    assert reopened["mesh"]["points"] == [list(p) for p in session.mesh_view()["points"]]
    assert reopened["relations"] == session.mesh_relationships()
    mappings = {card_id: {"mesh_revision": item["mesh_revision"], "mapping": {
        node: refs(session, node)[0] for node in item["members"]}}
        for card_id, item in session.mesh_relationships()["stale_targets"].items()}
    session.reconnect_mesh_targets(mappings)
    exported = tmp_path / "accepted" / "morphed_0000.rad"
    session.export_rad(exported)
    check = PrepSession()
    check.open_rad(exported)
    assert points(check) == moved


def test_boundary_seed_units_geometry_and_stale_requests_are_atomic(tmp_path):
    session = opened_grid(tmp_path)
    state = session.describe(), session.document.tokens()
    for seeds, delta, options, code in (
        ((226,), (0, 0, 1), {}, "fixed_morph_seed"),
        ((221,), (0, 0, 1), {"length_unit": "m"}, "unit_mismatch"),
        ((221,), (0, 0, 1000), {"rings": 1}, "mesh_quality"),
        ((221,), (0, 0, 1), {"radius": 0, "measured_by": "distance"}, "invalid_morph_radius"),
    ):
        with pytest.raises(PrepError) as error:
            session.plan_node_morph(refs(session, *seeds), delta, **{"length_unit": "mm", **options})
        assert error.value.code == code
        assert (session.describe(), session.document.tokens()) == state
    plan = session.plan_node_morph(refs(session, 221), (0, 0, 1), length_unit="mm", rings=1)
    assert len(plan["nodes"]) == 1
    with pytest.raises(PrepError):
        session.plan_node_morph(refs(session, 226), (0, 0, 1), length_unit="mm")
    with pytest.raises(PrepError, match="fresh"):
        session.apply_node_move(plan["plan_id"])
    plan = session.plan_node_morph(refs(session, 221), (0, 0, 1), length_unit="mm", rings=1)
    session.create_node_group("External change", [1])
    with pytest.raises(PrepError) as error:
        session.apply_node_move(plan["plan_id"])
    assert error.value.code == "stale_mesh_candidate"


def test_non_shell_connectivity_and_beam_orientation_are_fixed(tmp_path, monkeypatch):
    session = opened_grid(tmp_path)
    snapshot = session._mesh_edit_snapshot()
    rid = snapshot.nodes[0].ref.resource_id
    node = lambda i: edits.Ref(rid, "node", i)
    part = edits.Part(edits.Ref(rid, "part", "beam-test"), "beam-test", ("BEAM",), "/PART/3")
    beam = edits.Cell(edits.Ref(rid, "element", 2001), "BEAM", (node(1), node(2)), part.ref, rid, node(221))
    mixed = replace(snapshot, cells=snapshot.cells + (beam,), parts=snapshot.parts + (part,))
    monkeypatch.setattr(session, "_mesh_edit_snapshot", lambda: mixed)
    for identifier in (1, 2, 221):
        with pytest.raises(PrepError) as error:
            session.plan_node_morph(refs(session, identifier), (0, 0, 1), length_unit="mm")
        assert error.value.code == "fixed_morph_seed"


def test_morph_near_shared_part_boundary_does_not_cross_it(tmp_path):
    session = opened_grid(tmp_path)
    plan = session.plan_node_morph(refs(session, 225), (0, 0, 1), length_unit="mm", rings=5)
    moved = {node["reference"]["local_id"]: node["after"] for node in plan["nodes"]}
    assert moved[225][2] == 1 and 0 < moved[224][2] < 1
    # Nodes 227/228 are within four element layers geometrically, but are across
    # shared fixed column 15 and must not enter the influence field.
    assert not {226, 227, 228}.intersection(moved)
    assert all((identifier - 1) % 21 < 15 for identifier in moved)


@pytest.mark.parametrize("origin, dx", [(1234567900.1234, .001), (-1234567890123456., 1.)])
def test_large_coordinates_keep_small_displacements_and_other_axes(tmp_path, origin, dx):
    session = opened_grid(tmp_path)
    mesh = tmp_path / "model" / "mesh.inc"
    rows = mesh.read_text().splitlines(keepends=True)
    end = next(i for i, row in enumerate(rows) if row.startswith("/SHELL"))
    for i in range(1, end):
        x = origin + float(rows[i][10:30])
        rows[i] = rows[i][:10] + format(x, ".17g" if abs(x) > 1e12 else "").rjust(20) + rows[i][30:]
    mesh.write_text("".join(rows))
    session = PrepSession()
    session.open_rad(tmp_path / "model" / "morph_0000.rad")
    plan = session.plan_node_morph(refs(session, 221), (dx, 0, 0), length_unit="mm", rings=1)
    before, after = plan["nodes"][0]["before"], plan["nodes"][0]["after"]
    assert after[0] - before[0] == pytest.approx(dx, rel=1e-3) and after[1:] == before[1:]
    plan = session.plan_node_morph(refs(session, 221), (0, 0, 1), length_unit="mm")
    assert all(node["after"][:2] == node["before"][:2] for node in plan["nodes"])
    expected = {node["reference"]["local_id"]: node["after"] for node in plan["nodes"]}
    session.apply_node_move(plan["plan_id"])
    view = session.mesh_view()
    written = dict(zip(view["node_ids"], view["points"]))
    assert all(list(written[identifier]) == xyz for identifier, xyz in expected.items())


def test_morphed_quads_stay_editable_but_planar_quads_stay_planar(tmp_path):
    session = opened_grid(tmp_path)
    plan = session.plan_node_morph(refs(session, 221), (0, 0, 1), length_unit="mm")
    session.apply_node_move(plan["plan_id"])
    relations = session._relations_resource()
    state = relations.snapshot()
    state["stale_targets"] = {}
    relations.restore(state)
    snapshot = session._mesh_edit_snapshot()
    warped = [cell for cell in snapshot.cells if cell.family == "SHELL" and "unsupported_warped_quad"
              in edits._quality(cell, snapshot._nodes.__getitem__).problems]
    assert warped
    cell = warped[0]
    assert edits.flip_shell_normals(snapshot, [cell.ref]).cell_updates
    other = next(part.ref for part in snapshot.parts if part.ref != cell.part)
    assert edits.reassign_parts(snapshot, {cell.ref: other}).cell_updates
    interior = next(node for node in snapshot.nodes if node.ref.local_id == 221)
    x, y, z = interior.xyz
    moved = edits.move_nodes(snapshot, {interior.ref: (x + .1, y, z)}, length_unit="mm")
    assert all(not item.problems for item in moved.quality_after)
    corner = next(node for node in snapshot.nodes if node.ref.local_id == 1)
    with pytest.raises(edits.MeshEditError) as error:
        edits.move_nodes(snapshot, {corner.ref: (*corner.xyz[:2], 1.)}, length_unit="mm")
    assert error.value.code == "mesh_quality"


def test_displacement_the_native_field_cannot_hold_is_refused(tmp_path):
    session = opened_grid(tmp_path)
    snapshot = session._mesh_edit_snapshot()
    huge = replace(snapshot, nodes=tuple(
        replace(node, xyz=(100000000000000016. + 1024 * node.xyz[0], 1024 * node.xyz[1], 0.)) for node in snapshot.nodes))
    session._mesh_edit_snapshot = lambda: huge
    with pytest.raises(PrepError) as error:
        session.plan_node_morph(refs(session, 221), (16., 0, 0), length_unit="mm", rings=1)
    assert error.value.code == "coordinate_precision"


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_unpadded_node_rows_keep_every_node_in_rad_output(tmp_path, ending):
    starter = grid_model(tmp_path / "model")
    mesh = tmp_path / "model" / "mesh.inc"
    rows = mesh.read_text().splitlines()
    end = next(i for i, row in enumerate(rows) if row.startswith("/SHELL"))
    rows[1:end] = [row[:50] + "0." for row in rows[1:end]]
    mesh.write_bytes((ending.join(rows) + ending).encode())
    session = PrepSession()
    session.open_rad(starter)
    plan = session.plan_node_morph(refs(session, 221), (0, 0, 1), length_unit="mm")
    session.apply_node_move(plan["plan_id"])
    resource = next(item for item in session._deck_resources() if item.id != session._root_id)
    written = resource.render().decode("latin1")
    nodes = written[:written.index("/SHELL")].split(ending)[1:-1]
    assert [int(row[:10]) for row in nodes] == [int(row[:10]) for row in rows[1:end]]
