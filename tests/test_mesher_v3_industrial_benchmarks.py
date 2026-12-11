"""Release gates for anonymous industrial STEP inputs. Run without solver markers.

The fixture selection exercises the referee without the V3 application. Each
product test imports its entry point directly so an unavailable engine is Red.
"""

from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
from uuid import UUID, uuid4

import numpy as np
import pytest

import mesher_v3_fixtures as referee


@pytest.fixture(scope="session")
def reference_cache(tmp_path_factory):
    configured = os.environ.get("CAELAB_V3_REFERENCE_CACHE")
    return Path(configured).resolve() if configured else tmp_path_factory.mktemp("fine-c3d10")


@pytest.fixture
def anonymous_dir(tmp_path_factory):
    # pytest's normal per-test paths contain the parametrized fixture name.
    return tmp_path_factory.mktemp(uuid4().hex)


@contextmanager
def _anonymous_call():
    # pytest publishes the current parametrized case in the environment,
    # including to Windows worker subprocesses.
    name = os.environ.pop("PYTEST_CURRENT_TEST", None)
    try:
        yield
    finally:
        if name is not None:
            os.environ["PYTEST_CURRENT_TEST"] = name


@contextmanager
def _product_session():
    with _anonymous_call(), referee.gmsh_runtime_guard():
        yield


_DESIGNS = [
    *(pytest.param(i, {}, id=referee.CASE_NAMES[i]) for i in range(1, 9)),
    pytest.param(6, {"shared": True}, id="assembly-shared"),
    pytest.param(7, {"dirty": False}, id="clevis-clean"),
    pytest.param(8, {"solid": True}, id="shell-equivalent-solid"),
]


@pytest.mark.parametrize("case,options", _DESIGNS)
def test_fixture_sanity(tmp_path, case, options):
    measurements = []
    paths = set()
    for transformed in (False, True):
        step = referee.write_step(case, tmp_path, transformed=transformed, **options)
        uid = UUID(step.stem)
        assert uid.version == 4 and step.name == uid.hex + ".step" and uid not in paths
        paths.add(uid)
        report = referee.inspect_cad(step, case, transformed, **options)
        measurements.append(report["measures"])
        print(f"{referee.CASE_NAMES[case]} {options} transformed={transformed}: {report}")
    np.testing.assert_allclose(*measurements, rtol=2e-7, atol=1e-6)


def test_rigid_frame_oracle():
    # Sequential plane rotations check the specified column-vector composition.
    points = np.eye(3)
    rx, ry, rz = np.deg2rad((27., -41., 63.))
    rotated = points.copy()
    for i, j, angle in ((0, 1, rz), (2, 0, ry), (1, 2, rx)):
        a, b = rotated[:, i].copy(), rotated[:, j].copy()
        rotated[:, i] = np.cos(angle)*a - np.sin(angle)*b
        rotated[:, j] = np.sin(angle)*a + np.cos(angle)*b
    world = rotated + (17.341, -83.912, 41.607)
    np.testing.assert_allclose(referee.rigid_transform(points), world, atol=1e-13, rtol=0)
    np.testing.assert_allclose(referee.inverse_transform(world), points, atol=1e-13, rtol=0)


def test_octree_guard_negative_controls():
    referee.guard_negative_control()


def test_referee_rejects_forbidden_native_includes(tmp_path):
    include = tmp_path / "body.inc"
    (tmp_path / "model.inp").write_text("*INCLUDE, INPUT=body.inc\n", encoding="ascii")
    include.write_text("*ELEMENT, TYPE=C3D4\n1,1,2,3,4\n", encoding="ascii")
    referee.audit_published_decks(tmp_path)
    include.write_text("*ELEMENT, TYPE=C3D5\n1,1,2,3,4,5\n", encoding="ascii")
    with pytest.raises(AssertionError, match="C3D5"):
        referee.audit_published_decks(tmp_path)
    (tmp_path / "model.inp").unlink()
    (tmp_path / "model_0000.rad").write_text("#include body.inc\n", encoding="ascii")
    for card in ("/PYRA5/1", "/PENTA6/1", "/PENTA15/1"):
        include.write_text(card + "\n", encoding="ascii")
        with pytest.raises(AssertionError, match=card):
            referee.audit_published_decks(tmp_path)


# --- Referee controls ---


def test_referee_solid_integration():
    referee.quality_controls()


def _brick_patch(boxes):
    """Weld adjacent bricks using their physical coordinates as point keys."""
    unit = np.array([(0,0,0), (1,0,0), (1,1,0), (0,1,0),
                     (0,0,1), (1,0,1), (1,1,1), (0,1,1)])
    points = {}
    cells = []
    for low, high in boxes:
        corners = np.array(low) + unit * (np.array(high) - low)
        cells.append([points.setdefault(tuple(p), len(points)) for p in corners])
    block = referee.CellBlock(5, 1, (1,), np.arange(1, len(cells)+1), np.array(cells))
    return referee.Mesh(np.array(list(points), dtype=float), np.arange(1, len(points)+1), [block])


def test_referee_wall_chords():
    rays = np.array([[(0, y, z), (2, y, z)] for y in np.linspace(.11, .91, 8)
                     for z in np.linspace(.07, .89, 7)])
    with referee._sdk() as gmsh:
        gmsh.model.add("cad")
        gmsh.model.occ.addBox(0, 0, 0, 2, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.model.add("candidate")
        layered = _brick_patch([((0,0,0), (1,1,1)), ((1,0,0), (2,1,1))])
        hits = referee._ray_cells(layered, referee._face_tables(layered), rays)
        referee._check_wall_intervals(hits, np.array([True, True]))
        referee._check_wall_spanners(gmsh, layered, 5, {"wall": rays}, False)
        with pytest.raises(AssertionError, match="HW wall chord fraction"):
            referee._check_wall_intervals(hits, np.array([False, True]))
        coarse = _brick_patch([((0,0,0), (2,1,1))])
        with pytest.raises(AssertionError, match="single-cell wall chord"):
            referee._check_wall_intervals(
                referee._ray_cells(coarse, referee._face_tables(coarse), rays), [True])
        with pytest.raises(AssertionError, match="opposite-wall-spanning"):
            referee._check_wall_spanners(gmsh, coarse, 5, {"wall": rays}, False)
    # Two canonical gussets. Hide a small non-HW volume entirely between rays.
    centers = np.array([(25, -16, 20), (26, -16, 20), (25, 16, 20)])
    regions = list(referee._wall_regions(1, centers, 5))
    accepted = np.array([True, False, True])
    volumes = np.array([.97, .03, 1.])
    referee._check_wall_families(regions, volumes, accepted, False)
    with pytest.raises(AssertionError, match="OpenCourant.*non-hex"):
        referee._check_wall_families(regions, volumes, accepted, True)
    with pytest.raises(AssertionError, match="HW volume fraction"):
        referee._check_wall_families(regions, np.array([.9, .1, 1.]), accepted, False)


def test_referee_tied_traces():
    from types import SimpleNamespace

    with referee._sdk() as gmsh:
        gmsh.model.add("cad")
        gmsh.model.occ.addBox(0, 0, 0, 1, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.model.add("candidate")
        low = _brick_patch([((0,0,0), (1,1,.5))])
        xyz = np.vstack((low.xyz, low.xyz+(0,0,.5)))
        # The upper half has six positive tetrahedra, two independent slave
        # triangles across a single square master, and distinct seam node IDs.
        tets = 8+np.array([(0,1,2,6), (0,2,3,6), (0,3,7,6), (0,7,4,6), (0,4,5,6), (0,5,1,6)])
        mesh = referee.Mesh(xyz, np.arange(1,17), [*low.blocks,
            referee.CellBlock(4, 2, (1,), np.arange(2,8), tets)])
        referee.audit_topology(gmsh, mesh, 5, 1., 1, "tied", False)
        with pytest.raises(AssertionError, match="unpaired volume faces"):
            referee.audit_topology(gmsh, mesh, 5, 1., 1, "conformal", False)
        fields = SimpleNamespace(coordinates=dict(zip(mesh.node_tags, xyz)),
                                 displacement=dict(zip(mesh.node_tags, xyz*.001)))
        referee.audit_tie_jumps(mesh, fields)
        fields.displacement[9] = fields.displacement[9] + (0, .001, 0)
        with pytest.raises(AssertionError, match="displacement discontinuity"):
            referee.audit_tie_jumps(mesh, fields)
        face = np.arange(4, 8)
        mids = (xyz[face]+xyz[np.roll(face, -1)])/2
        extended = np.vstack((xyz, mids))
        faces = {8: np.array([np.r_[face, np.arange(16,20)]]),
                 3: np.array([[8,10,9], [8,11,10]])}
        referee._tie_geometry(extended, faces, require_all=True)
        extended[16, 2] += 1e-7
        with pytest.raises(AssertionError, match="tied master quad is warped"):
            referee._tie_geometry(extended, faces, require_all=True)


def test_referee_curved_face_at_trim():
    # A narrow curved Tri6 follows the boundary of a hole. Its straight
    # vertex centroid lies in the void and its isoparametric center lies on CAD.
    theta = np.array([-.4, .4, 0., 0., .2, -.2])
    radius = np.array([1., 1., 1.02, 1., 1.035, 1.035])
    xyz = np.column_stack((radius*np.cos(theta), radius*np.sin(theta), np.zeros(6)))
    assert np.linalg.norm(xyz[:3].mean(axis=0)) < 1.
    mesh = referee.Mesh(xyz, np.arange(1,7), [])
    with referee._sdk() as gmsh:
        gmsh.model.add("cad")
        occ = gmsh.model.occ
        sheet, bore = occ.addDisk(0,0,0,2,2), occ.addDisk(0,0,0,1,1)
        occ.cut([(2,sheet)], [(2,bore)])
        occ.synchronize()
        gmsh.model.add("candidate")
        outer, inner = referee._external_faces(gmsh, mesh, {6:np.arange(6)[None]}, 1., 5)
        assert len(outer[6]) == 1 and not inner


def test_referee_interior_and_skin():
    full = [((0,0,0), (1,1,1)), ((1,0,0), (2,1,1))]
    mesh = _brick_patch(full)
    with referee._sdk() as gmsh:
        gmsh.model.add("cad")
        gmsh.model.occ.addBox(0, 0, 0, 2, 1, 1)
        gmsh.model.occ.synchronize()
        gmsh.model.add("mesh")
        # No wall rays are prescribed for Case 5. The CAD oracle here is a 2 mm bar.
        referee.audit_topology(gmsh, mesh, 5, 1., 1, "conformal", False)
        assert np.array_equal(np.sort(referee.face_adjacency(mesh)), [[0, 1]])
        boundary = referee.boundary_faces(mesh)
        assert len(boundary[4]) == 10
        assert referee._skin_volume(mesh.xyz, boundary) == pytest.approx(2.)
        # Each x-end is 1 mm from the origin of the flux integral and has area 1.
        keep = np.any(mesh.xyz[boundary[4], 0] != 2., axis=1)
        flux_after_losing_end = referee._skin_volume(mesh.xyz, {4: boundary[4][keep]})
        assert flux_after_losing_end == pytest.approx(2. - 1./3)
        with pytest.raises(AssertionError, match="unpaired volume faces"):
            referee.audit_topology(gmsh, _brick_patch(full[:1]), 5, 1., 1, "conformal", False)
        with pytest.raises(AssertionError, match="winding"):
            referee.face_adjacency(_brick_patch([full[0], full[0]]))


def test_referee_hanging_face_nodes():
    # The fine-side center and edge nodes lie on the coarse face, even though
    # each half has valid hexahedra and an independently closed boundary.
    coarse = [((0,0,0), (1,1,1))]
    fine = [((1,y,z), (2,y+.5,z+.5)) for y in (0,.5) for z in (0,.5)]
    with referee._sdk():
        for boxes in (coarse, fine):
            side = _brick_patch(boxes)
            referee._reject_hanging_nodes(side, referee._face_tables(side), {})
        joined = _brick_patch(coarse + fine)
        with pytest.raises(AssertionError, match="T-junction"):
            referee._reject_hanging_nodes(joined, referee._face_tables(joined), {})


def test_referee_curved_washer_ring():
    from collections import defaultdict

    sectors = 16
    theta = 2 * np.pi * np.arange(sectors) / sectors
    xyz = np.vstack([np.column_stack((r*np.cos(t), r*np.sin(t), np.zeros(sectors)))
                     for r, t in ((5., theta), (7., theta), (5., theta + np.pi/sectors))])
    owners = defaultdict(list)
    for i in range(sectors):
        j = (i + 1) % sectors
        face = (i, i+sectors, j+sectors, j)
        for a, b in zip(face, face[1:] + face[:1]):
            # Only the bore midsides enter the radial/sagitta referee.
            mid = 2*sectors + i if (a, b) == (j, i) else None
            owners[tuple(sorted((a, b)))].append((face, mid))
    referee._washer_ring(xyz, owners, (0,0,0), 5.)
    straightened = xyz.copy()
    straightened[2*sectors] = (xyz[0] + xyz[1])/2
    with pytest.raises(AssertionError, match="midside misses"):
        referee._washer_ring(straightened, owners, (0,0,0), 5.)
    del owners[(0, 1)]
    with pytest.raises(AssertionError, match="bore loop"):
        referee._washer_ring(xyz, owners, (0,0,0), 5.)


def _generate(api, anonymous_dir, case, *, order=1, mode="conformal", solver="calculix",
              transformed=False, shared=False, dirty=True, visuals=False):
    step = referee.write_step(case, anonymous_dir / uuid4().hex, transformed=transformed,
                              shared=shared, dirty=dirty)
    digest = sha256(step.read_bytes()).digest()
    out = anonymous_dir / uuid4().hex
    result = api(step, out, referee.TARGET_MM[case], order=order, mode=mode,
                 solver_target=solver, allow_tet_fallback=False)
    assert sha256(step.read_bytes()).digest() == digest, "producer changed its input"
    msh = referee.find_msh(out)
    referee.audit_published_decks(out)
    metrics = referee.audit_output(step, msh, case, referee.TARGET_MM[case], order, solver,
                                   mode, transformed, dirty, visuals)
    if case == 6:
        assert len(result.parts) == 9
        assert all(part.fallback_reason is None for part in result.parts)
    return step, msh, result, metrics


@pytest.mark.parametrize("case", [1, 2, 3, 4, 5, 6], ids=referee.CASE_NAMES.get)
@pytest.mark.parametrize("transformed", [False, True], ids=["canonical", "rigid"])
@_product_session()
def test_industrial_solid(anonymous_dir, case, transformed):
    from caelab_prep.application.mesher_v3 import generate_mesh_v3

    _generate(generate_mesh_v3, anonymous_dir, case, transformed=transformed,
              order=2 if case == 5 else 1, visuals=True)


@pytest.mark.parametrize("shared", [False, True], ids=["independent-step", "shared-step"])
@pytest.mark.parametrize("mode", ["conformal", "tied"])
@_product_session()
def test_nine_part_interfaces(anonymous_dir, shared, mode):
    from caelab_prep.application.mesher_v3 import generate_mesh_v3

    _generate(generate_mesh_v3, anonymous_dir, 6, mode=mode, shared=shared)


@pytest.mark.parametrize("transformed", [False, True], ids=["canonical", "rigid"])
@_product_session()
def test_dirty_clevis_against_clean_twin(anonymous_dir, transformed):
    from caelab_prep.application.mesher_v3 import generate_mesh_v3

    _, _, _, clean = _generate(generate_mesh_v3, anonymous_dir, 7, dirty=False,
                               transformed=transformed)
    _, _, result, dirty = _generate(generate_mesh_v3, anonymous_dir, 7, dirty=True,
                                     transformed=transformed, visuals=True)
    assert dirty["cells"] <= 3 * clean["cells"]
    referee.audit_clevis_repair(result.defeature_audit, clean["cad"], dirty["cad"], transformed)


@pytest.mark.parametrize("order,solver", [(1, "calculix"), (2, "calculix"), (1, "opencourant")])
@pytest.mark.parametrize("transformed", [False, True], ids=["canonical", "rigid"])
@_product_session()
def test_joggled_shell(anonymous_dir, order, solver, transformed):
    from caelab_prep.application.mesher_v3 import generate_mesh_v3

    _generate(generate_mesh_v3, anonymous_dir, 8, order=order, solver=solver,
              transformed=transformed, visuals=True)


_SOLVES = [
    (1, 1, "conformal", "calculix"), (1, 1, "tied", "calculix"),
    (1, 2, "tied", "calculix"), (1, 1, "tied", "opencourant"),
    (2, 1, "conformal", "calculix"), (2, 1, "conformal", "opencourant"),
    (4, 1, "conformal", "calculix"), (4, 1, "tied", "opencourant"),
    (6, 1, "conformal", "calculix"), (6, 1, "tied", "opencourant"),
    (8, 1, "conformal", "calculix"), (8, 2, "conformal", "calculix"),
    (8, 1, "conformal", "opencourant"),
]


@pytest.mark.parametrize("case,order,mode,solver,transformed", [
    *((*row, False) for row in _SOLVES),
    (1, 1, "conformal", "calculix", True),
    (2, 1, "conformal", "opencourant", True),
])
@_anonymous_call()
def test_real_solver_response(anonymous_dir, reference_cache, case, order, mode, solver, transformed):
    with referee.gmsh_runtime_guard():
        from caelab_prep.application.mesher_v3 import generate_mesh_v3

        step, msh, result, _ = _generate(generate_mesh_v3, anonymous_dir, case, order=order,
                                         mode=mode, solver=solver, transformed=transformed)
    referee.audit_solver_e2e(case, step, referee.mesh_from_file(msh), result,
                             referee.TARGET_MM[case], solver, anonymous_dir / "solve",
                             reference_cache, transformed=transformed, tied=mode == "tied")


@pytest.mark.parametrize("case,order,mode,solver,transformed", [
    *((*row, False) for row in _SOLVES),
    (1, 1, "conformal", "calculix", True),
    (2, 1, "conformal", "opencourant", True),
])
@_anonymous_call()
def test_real_solver_candidate(anonymous_dir, case, order, mode, solver, transformed):
    """Candidate export, native solve and field grading without the fine reference.

    Hosted CI runs this; test_real_solver_response adds the fine C3D10 reference
    comparison, which needs more memory than a hosted runner has.
    """
    with referee.gmsh_runtime_guard():
        from caelab_prep.application.mesher_v3 import generate_mesh_v3

        step, msh, result, _ = _generate(generate_mesh_v3, anonymous_dir, case, order=order,
                                         mode=mode, solver=solver, transformed=transformed)
    referee.audit_solver_e2e(case, step, referee.mesh_from_file(msh), result,
                             referee.TARGET_MM[case], solver, anonymous_dir / "solve",
                             None, transformed=transformed, tied=mode == "tied", compare_reference=False)


@pytest.mark.parametrize("case", [3, 5, 7], ids=referee.CASE_NAMES.get)
@_product_session()
def test_opencourant_solid_families(anonymous_dir, case):
    from caelab_prep.application.mesher_v3 import generate_mesh_v3

    _generate(generate_mesh_v3, anonymous_dir, case, solver="opencourant", mode="tied")


@_product_session()
def test_opencourant_forced_quadratic_tie(anonymous_dir):
    from caelab_prep.application.mesher_v3 import generate_mesh_v3
    from caelab_prep.cae_core.errors import PrepError

    step = referee.write_step(1, anonymous_dir)
    with pytest.raises(PrepError) as caught:
        generate_mesh_v3(step, anonymous_dir / "candidate", referee.TARGET_MM[1], order=2,
                         solver_target="opencourant", mode="tied", allow_tet_fallback=False)
    assert caught.value.code == "solver_element_unsupported"
    assert not list((anonymous_dir / "candidate").rglob("*.rad"))


@_product_session()
def test_v3_sources_exclude_octree_and_retired_paths():
    from caelab_prep.application.mesher_v3 import generate_mesh_v3

    assert callable(generate_mesh_v3)
    referee.assert_octree_free()


@pytest.mark.parametrize("case", [1, 6], ids=referee.CASE_NAMES.get)
@_anonymous_call()
def test_cold_industrial_scale(anonymous_dir, case):
    from caelab_prep.application.mesher_v3 import generate_mesh_v3

    assert callable(generate_mesh_v3)
    step = referee.write_step(case, anonymous_dir)
    volume = sum(referee.inspect_cad(step, case)["measures"])
    referee.audit_scale(case, step, anonymous_dir / "scale", volume)


@pytest.mark.parametrize("case", [1, 6], ids=referee.CASE_NAMES.get)
@_anonymous_call()
def test_native_thread_determinism(anonymous_dir, case):
    from caelab_prep.application.mesher_v3 import generate_mesh_v3

    assert callable(generate_mesh_v3)
    step = referee.write_step(case, anonymous_dir)
    referee.audit_thread_determinism(case, step, anonymous_dir / "threads", referee.TARGET_MM[case])
