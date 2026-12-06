"""Geometry, topology, argument and thread contracts of the shared C library."""

from collections import Counter
from itertools import combinations
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from caelab_prep.adapters.mesher_v3 import kernel_bridge as kernel


def test_gauss_determinants_preserve_orientation_and_translation():
    points = np.asarray([[0, 0, 0], [2, 0, 0], [0, 3, 0], [0, 0, 4]]) + 2**35
    gradient = np.asarray([[-1, -1, -1], [1, 0, 0], [0, 1, 0], [0, 0, 1]])
    assert kernel.is_native_loaded()
    lo, hi = kernel.gauss_audit(points, [[0, 1, 2, 3], [0, 2, 1, 3]], [gradient])
    np.testing.assert_array_equal(lo, [24, -24])
    np.testing.assert_array_equal(hi, lo)


def test_bvh_ray_limits_and_clamped_wall_advance():
    points = np.array([[0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]])
    faces = [[0, 1, 2], [2, 3, 0]]
    origins = [[.5, .5, 0], [0, 0, 0], [2, 2, 0]]
    directions = [[0, 0, 9]] * 3
    hits = kernel.bvh_chords(points, faces, origins, directions, 1)
    np.testing.assert_array_equal(hits, [1, 1, np.inf])
    np.testing.assert_array_equal(kernel.bvh_chords(points, faces, origins, directions, 2, 1),
                                  np.full(3, np.inf))
    layer = kernel.bl_advance(origins, directions, [2., .125, 5.], hits, .5)
    np.testing.assert_array_equal(layer[:, 2], [.5, .125, 5.])


def test_quad_chart_minimizes_distortion_with_fixed_boundary():
    points = np.array([[x, y] for y in range(3) for x in range(3)], dtype=float)
    quads = [[i, i+1, i+4, i+3] for i in (0, 1, 3, 4)]
    points[4] = [.62, 1.24]
    smooth = kernel.quad_smooth(points, quads, [0]*9, 8)
    np.testing.assert_allclose(smooth[4], [1., 1.], atol=1e-8)
    outer = np.arange(9) != 4
    np.testing.assert_array_equal(smooth[outer], points[outer])
    np.testing.assert_array_equal(kernel.quad_smooth(points, quads, ~outer), points)


def test_quad_smoother_handles_mirrored_and_collapsed_charts():
    from caelab_prep.cae_core.errors import PrepError

    chart = np.array([[0., 0.], [0., 1.], [1., 1.], [1., 0.]])
    faces = [[0, 1, 2, 3]]
    np.testing.assert_array_equal(kernel.quad_smooth(chart, faces, [0]*4), chart)
    chart[3] = chart[2]
    with pytest.raises(PrepError) as caught:
        kernel.quad_smooth(chart, faces, [0]*4)
    assert caught.value.code == "degenerate_quad_patch"
    assert caught.value.details["kernel_status"] == 7


def _oriented(points, cells):
    result = np.array(cells)
    for row in result:
        a, b, c, d = points[row]
        if np.dot(b-a, np.cross(c-a, d-a)) < 0:
            row[0], row[1] = row[1], row[0]
    return result


def _skin(cells):
    counts = Counter(tuple(sorted(f)) for cell in cells for f in combinations(cell, 3))
    return {f for f, count in counts.items() if count == 1}


@pytest.mark.parametrize("start,finish", [(2, 3), (3, 2), (4, 4)])
def test_tet_flips_keep_oriented_volume_and_plc_boundary(start, finish):
    if start == 4:
        points = np.array([[1,0,0], [0,1,0], [-1,0,0], [0,-1,0], [0,0,2], [0,0,-2]])
        initial = [[4, 5, i, (i+1)%4] for i in range(4)]
    else:
        height = .25 if start == 2 else 2.
        points = np.array([[1,0,0], [-.5,.866,0], [-.5,-.866,0], [0,0,height], [0,0,-height]])
        initial = ([[0,1,2,3], [1,0,2,4]] if start == 2
                   else [[3,4,i,(i+1)%3] for i in range(3)])
    cells = _oriented(points, initial)
    xyz, flipped = kernel.tet_opt(points, cells, np.ones(len(points), dtype=bool), 1)
    assert len(flipped) == finish
    assert {tuple(sorted(t)) for t in cells} != {tuple(sorted(t)) for t in flipped}
    assert _skin(cells) == _skin(flipped)
    np.testing.assert_array_equal(xyz, points)
    volumes = np.linalg.det(xyz[flipped[:, 1:]] - xyz[flipped[:, :1]])
    assert (volumes > 0).all()
    assert sum(volumes) == pytest.approx(np.linalg.det(xyz[cells[:, 1:]] - xyz[cells[:, :1]]).sum())


def test_raw_status_rejects_invalid_arguments_before_access():
    f = kernel._library().cmv3_bl_advance
    p = np.zeros((1, 3))
    d = np.asarray([[0., 1., 0.]])
    step = np.ones(1)
    span = kernel._Buffer
    pbuf, dbuf = span(p.ctypes.data, 3), span(d.ctypes.data, 3)
    scalar = span(step.ctypes.data, 1)
    output = np.empty_like(p)
    dest = span(output.ctypes.data, 3)
    for bad, status in [(span(None, 3), 1), (span(None, 0), 2), (span(None, 2**64-1), 3)]:
        assert f(bad, dbuf, scalar, scalar, .5, dest) == status
    assert f(pbuf, dbuf, scalar, scalar, .5, span(output.ctypes.data, 2)) == 8
    assert f(pbuf, dbuf, scalar, scalar, float("nan"), dest) == 4
    assert f(pbuf, dbuf, scalar, scalar, 1.1, dest) == 6
    assert f(pbuf, pbuf, scalar, scalar, .5, dest) == 7
    with pytest.raises(kernel.KernelError) as caught:
        kernel.gauss_audit(p, [[-1, 0, 0, 0]], np.ones((1, 4, 3)))
    assert caught.value.status == 5
    with pytest.raises(kernel.KernelError) as caught:
        kernel.gauss_audit(p, [[1.2, 0, 0, 0]], np.ones((1, 4, 3)))
    assert caught.value.status == 5


def test_clamped_plc_surface_and_interior_minimax_smoothing():
    xyz = np.array([[0.,0.,0.], [1.,0.,0.], [0.,1.,0.], [0.,0.,1.], [.03,.03,.02]])
    cells = _oriented(xyz, [[*face, 4] for face in combinations(range(4), 3)])
    updated, result = kernel.tet_opt(xyz, cells, np.array([True]*4+[False]), 3)
    np.testing.assert_array_equal(updated[:4], xyz[:4])
    assert _skin(result) == _skin(cells)
    assert np.linalg.norm(updated[4]-xyz[4]) > .05


def test_kernel_parallel_chart_and_batch_are_reproducible():
    # Independent cells in one color run concurrently for this chart.
    program = """
import hashlib
import numpy as np
from caelab_prep.adapters.mesher_v3 import kernel_bridge as k
n = 35
xy = np.array([[x,y] for y in range(n) for x in range(n)], dtype=float)
quads = [[i,i+1,i+n+1,i+n] for i in range(n*(n-1)) if i%n < n-1]
xy[::7,0] += .15
smoothed = k.quad_smooth(xy, quads, np.zeros(len(xy), dtype=bool), 3)
xyz = np.c_[smoothed, np.ones(len(xy))]
dirs = np.tile([0.,0.,2.], (len(xy),1))
hits = k.bvh_chords(xyz, np.array(quads)[:,[0,1,2]], xyz-dirs, dirs, 3)
moved = k.bl_advance(xyz-dirs, dirs, np.ones(len(xy)), hits)
print(hashlib.sha256(smoothed.tobytes()+hits.tobytes()+moved.tobytes()).hexdigest())
"""
    fingerprints = []
    for threads in (1, 2, 4):
        env = dict(os.environ, OMP_NUM_THREADS=str(threads), OMP_DYNAMIC="FALSE")
        fingerprints.append(subprocess.check_output([sys.executable, "-c", program], env=env))
    assert len(set(fingerprints)) == 1


def test_result_to_native_mesh_preserves_parts_ties_and_public_ids(tmp_path):
    from dataclasses import replace
    from caelab_prep.adapters.mesher_v3.native_export import ElementBlock, MeshResult, TieSurface
    from caelab_prep.adapters.mesher_v3.pipeline import Part
    from caelab_prep.application.mesh_candidates import NativeMesh
    from caelab_prep.cae_core.errors import PrepError

    # Independent nodes at the square brick face and the coincident prism face.
    xyz = np.array([
        (0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0),
        (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1),
        (1, 0, 0), (2, 0, 0), (1, 1, 0), (1, 0, 1), (2, 0, 1), (1, 1, 1),
        (2, 1, 1), (9, 9, 9),
    ], dtype=float)
    tags = np.arange(20, 20 + len(xyz))
    blocks = (
        ElementBlock(8, 5, np.array([71]), tags[:8].reshape(1, 8)),
        ElementBlock(4, 6, np.array([19]), tags[8:14].reshape(1, 6)),
        ElementBlock(4, 4, np.array([93]), tags[[9, 10, 13, 14]].reshape(1, 4)),
    )
    tie = TieSurface((28, 30, 31, 33), ((71, 4),))
    result = MeshResult(tmp_path / "candidate.msh", "calculix", (Part(8, (1,)), Part(4, (2, 3))),
                        (), (tie,), tags, xyz, blocks, None, None, None)
    native = result.to_native_mesh()
    assert isinstance(native, NativeMesh)
    assert result.to_native_mesh() == native
    assert native.length_unit == "mm" and native.dimension == 3
    assert [node.id for node in native.nodes] == tags.tolist()
    np.testing.assert_array_equal([node.xyz for node in native.nodes], xyz)
    assert [cell.kind for cell in native.elements] == ["hexahedron", "wedge6", "tetra4"]
    parts = {part.backend_tag: part for part in native.parts}
    assert {tag: p.element_ids for tag, p in parts.items()} == {8: (71,), 4: (19, 93)}
    for cell, block in zip(native.elements, blocks, strict=True):
        assert (cell.id, cell.part_uuid, cell.element_type) == (block.tags[0], parts[block.part].uuid, block.kind)
        np.testing.assert_array_equal(cell.node_ids, block.nodes[0])
    assert native.ties == (tie,)
    assert native.unused_node_ids == (35,)
    assert {row.element_type: row.count for row in native.inventory} == {4: 1, 5: 1, 6: 1}
    with pytest.raises(PrepError, match="tie"):
        replace(result, ties=(TieSurface((99,), ((71, 4),)),)).to_native_mesh()
    with pytest.raises(PrepError, match="element type"):
        replace(result, blocks=(replace(blocks[0], kind=7),)).to_native_mesh()


@pytest.mark.parametrize("gmsh_type", [2, 3, 4, 5, 6, 9, 11, 16, 17, 18])
def test_neutral_cell_connectivity_matches_gmsh_reference_slots(gmsh_type, tmp_path):
    import gmsh
    from caelab_prep.adapters.mesher_v3.native_export import ElementBlock, MeshResult, _native_slots

    gmsh.initialize([], readConfigFiles=False, interruptible=False)
    try:
        prop = gmsh.model.mesh.getElementProperties(gmsh_type)
    finally:
        gmsh.finalize()
    _, dim, order, width, local, _ = prop
    xyz = np.zeros((width, 3))
    xyz[:, :dim] = local.reshape(width, dim)
    tags = np.arange(31, width + 31)
    solver_nodes = tags[_native_slots(prop, gmsh_type)].reshape(1, width)
    result = MeshResult(tmp_path / "candidate.msh", "calculix", (), (), (), tags, xyz,
                        (ElementBlock(1, gmsh_type, np.array([17]), solver_nodes),), None, None, None)
    cell, = result.to_native_mesh().elements
    assert (cell.dimension, cell.order, cell.element_type, cell.element_name) == (dim, order, gmsh_type, prop[0])
    np.testing.assert_array_equal(cell.node_ids, tags)


def _seed_v3_starter(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    starter = root / "v3_0000.rad"
    units = f"{'Mg':>20}{'mm':>20}{'s':>20}"
    starter.write_bytes(
        "\n".join(
            [
                "#RADIOSS STARTER",
                "/BEGIN",
                "V3 Adoption Test",
                "      2024         0",
                units,
                units,
                "/MAT/LAW1/1",
                "Steel",
                "            7.85e-09",
                "              210000                 0.3",
                "/PROP/SOLID/1",
                "Solid Isolid1",
                "         1         4         0         0         0         0      1000         1                   0",
                "                 1.1                0.05                 0.1                   0                   0",
                "                   0                   0                   0                   0                   0",
                "/END",
                "",
            ]
        ).encode("latin1")
    )
    return starter


def test_prep_session_adopts_mesher_v3_hex8_mixed_and_tied_and_rejects_unsupported(tmp_path):
    from dataclasses import replace
    from caelab_prep.adapters.mesher_v3.native_export import ElementBlock, MeshResult
    from caelab_prep.application.mesh_candidates import MeshCell, TieSurface
    from caelab_prep.application.session import PrepSession
    from caelab_prep.cae_core import PrepError

    xyz = np.array(
        [
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [1.0, 1.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
            [1.0, 0.0, 1.0],
            [1.0, 1.0, 1.0],
            [0.0, 1.0, 1.0],
            [2.0, 0.0, 0.0],
            [2.0, 1.0, 0.0],
            [2.0, 0.0, 1.0],
            [3.0, 1.0, 1.0],
        ],
        dtype=float,
    )
    tags = np.arange(1, 13, dtype=int)

    # 1. Pure Hex8 adoption
    starter1 = _seed_v3_starter(tmp_path / "case_hex")
    res_hex = MeshResult(
        tmp_path / "hex.msh",
        "opencourant",
        (),
        (),
        (),
        tags[:8],
        xyz[:8],
        (ElementBlock(1, 5, np.array([10]), np.array([[1, 2, 3, 4, 5, 6, 7, 8]])),),
        None,
        None,
        None,
    )
    s1 = PrepSession()
    s1.open_rad(starter1)
    mat_id = next(c["id"] for c in s1.list_cards() if c["keyword"] == "/MAT/LAW1/1")
    prop_id = next(c["id"] for c in s1.list_cards() if c["keyword"] == "/PROP/SOLID/1")
    res1 = s1.adopt_mesh_candidate(res_hex.to_native_mesh(), material_id=mat_id, property_id=prop_id)
    assert len(res1["part_ids"]) == 1
    assert any(c["keyword"].startswith("/BRICK/") for c in s1.list_cards())

    # 2. Mixed Hex8 + Tet4 on the same part + multi-part TieSurface -> /INTER/TYPE2
    starter2 = _seed_v3_starter(tmp_path / "case_mixed_tied")
    blocks_mixed = (
        ElementBlock(1, 5, np.array([10]), np.array([[1, 2, 3, 4, 5, 6, 7, 8]])),
        ElementBlock(1, 4, np.array([11]), np.array([[2, 9, 3, 6]])),
        ElementBlock(2, 4, np.array([12]), np.array([[9, 10, 11, 12]])),
    )
    tie = TieSurface((11, 12), ((10, 4),))
    res_mixed = MeshResult(
        tmp_path / "mixed.msh",
        "opencourant",
        (),
        (),
        (tie,),
        tags,
        xyz,
        blocks_mixed,
        None,
        None,
        None,
    )
    s2 = PrepSession()
    s2.open_rad(starter2)
    mat_id = next(c["id"] for c in s2.list_cards() if c["keyword"] == "/MAT/LAW1/1")
    prop_id = next(c["id"] for c in s2.list_cards() if c["keyword"] == "/PROP/SOLID/1")
    s2.adopt_mesh_candidate(res_mixed.to_native_mesh(), material_id=mat_id, property_id=prop_id)
    keywords = [c["keyword"] for c in s2.list_cards()]
    assert sum(k.startswith("/BRICK/") for k in keywords) == 1
    assert sum(k.startswith("/TETRA4/") for k in keywords) == 2
    assert any(k.startswith("/GRNOD/NODE/") for k in keywords)
    assert any(k.startswith("/SURF/SEG/") for k in keywords)
    assert any(k.startswith("/INTER/TYPE2/") for k in keywords)

    # 3. Reject Wedge6 (CalculiX-only solid) & forged Pyramid5 on Radioss Starter session adoption
    res_wedge = MeshResult(
        tmp_path / "wedge.msh",
        "calculix",
        (),
        (),
        (),
        tags[:6],
        xyz[:6],
        (ElementBlock(1, 6, np.array([20]), np.array([[1, 2, 3, 4, 5, 6]])),),
        None,
        None,
        None,
    )
    s3 = PrepSession()
    s3.open_rad(starter1)
    mat_id = next(c["id"] for c in s3.list_cards() if c["keyword"] == "/MAT/LAW1/1")
    prop_id = next(c["id"] for c in s3.list_cards() if c["keyword"] == "/PROP/SOLID/1")
    with pytest.raises(PrepError) as w_exc:
        s3.adopt_mesh_candidate(res_wedge.to_native_mesh(), material_id=mat_id, property_id=prop_id)
    assert w_exc.value.code == "solver_element_unsupported"

    native_valid = res_hex.to_native_mesh()
    forged_pyramid = replace(
        native_valid,
        elements=(MeshCell(10, 3, 7, "Pyramid 5", 1, (1, 2, 3, 4, 5), native_valid.parts[0].uuid),),
    )
    with pytest.raises(PrepError) as p_exc:
        s3.adopt_mesh_candidate(forged_pyramid, material_id=mat_id, property_id=prop_id)
    assert p_exc.value.code == "solver_element_unsupported"


def test_prep_session_v3_codex_qa_regressions(tmp_path):
    from dataclasses import replace
    from threading import Event
    from caelab_prep.adapters.mesher_v3.native_export import ElementBlock, MeshResult
    from caelab_prep.adapters.mesher_v3.pipeline import generate as generate_v3
    from caelab_prep.application.mesh_candidates import MeshPart, TieSurface, validate_native_mesh
    from caelab_prep.application.session import PrepSession
    from caelab_prep.cae_core import PrepError

    xyz = np.array(
        [
            [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0], [1.0, 0.0, 1.0], [1.0, 1.0, 1.0], [0.0, 1.0, 1.0],
            [2.0, 0.0, 0.0], [2.0, 1.0, 0.0], [2.0, 0.0, 1.0], [3.0, 1.0, 1.0],
        ],
        dtype=float,
    )
    tags = np.arange(1, 13, dtype=int)

    # 1. Existing /SURF/GRBRIC/EXT/1 must not collide with V3 /SURF/SEG/ allocation, and
    #    adopted V3 tied deck must pass validate_analysis_case cleanly.
    starter = _seed_v3_starter(tmp_path / "case_surf_coll")
    starter.write_bytes(
        starter.read_bytes().replace(
            b"/END",
            b"/SURF/GRBRIC/EXT/1\nExisting surf\n         1\n/END",
        )
    )
    res_tied = MeshResult(
        tmp_path / "tied.msh",
        "opencourant",
        (),
        (),
        (TieSurface((11, 12), ((10, 4),)),),
        tags,
        xyz,
        (
            ElementBlock(1, 5, np.array([10]), np.array([[1, 2, 3, 4, 5, 6, 7, 8]])),
            ElementBlock(2, 4, np.array([11]), np.array([[9, 10, 11, 12]])),
        ),
        2.0,
        2.0,
        0.8,
    )
    s = PrepSession()
    s.open_rad(starter)
    mat_id = next(c["id"] for c in s.list_cards() if c["keyword"] == "/MAT/LAW1/1")
    prop_id = next(c["id"] for c in s.list_cards() if c["keyword"] == "/PROP/SOLID/1")
    s.adopt_mesh_candidate(res_tied.to_native_mesh(), material_id=mat_id, property_id=prop_id)
    surf_kws = sorted(c["keyword"] for c in s.list_cards() if c["keyword"].startswith("/SURF/SEG/"))
    assert surf_kws == ["/SURF/SEG/2"]

    # Clean V3 tied adoption (/SURF/SEG/1 + /INTER/TYPE2/1) must pass downstream validate_analysis_case
    starter_clean = _seed_v3_starter(tmp_path / "case_tied_clean")
    s_clean = PrepSession()
    s_clean.open_rad(starter_clean)
    mat_c = next(c["id"] for c in s_clean.list_cards() if c["keyword"] == "/MAT/LAW1/1")
    prop_c = next(c["id"] for c in s_clean.list_cards() if c["keyword"] == "/PROP/SOLID/1")
    s_clean.adopt_mesh_candidate(res_tied.to_native_mesh(), material_id=mat_c, property_id=prop_c)
    case_id = s_clean.create_analysis_case("V3 tied case", [], 0.01, 0.001, "s")["case_id"]
    val = s_clean.validate_analysis_case(case_id)
    assert val["case"]["id"] == case_id

    # 2. Inverted Hex8 (5,6,7,8,1,2,3,4) & post-rounding planar-collapsed Hex8 fail adoption
    inv_hex = MeshResult(
        tmp_path / "inv.msh", "opencourant", (), (), (), tags[:8], xyz[:8],
        (ElementBlock(1, 5, np.array([1]), np.array([[5, 6, 7, 8, 1, 2, 3, 4]])),), None, None, None,
    )
    with pytest.raises(PrepError) as inv_exc:
        s.adopt_mesh_candidate(inv_hex.to_native_mesh(), material_id=mat_id, property_id=prop_id)
    assert inv_exc.value.code == "native_precision"

    flat_xyz = xyz[:8].copy()
    flat_xyz[4:, 2] = 1e-22
    flat_hex = MeshResult(
        tmp_path / "flat.msh", "opencourant", (), (), (), tags[:8], flat_xyz,
        (ElementBlock(1, 5, np.array([1]), np.array([[1, 2, 3, 4, 5, 6, 7, 8]])),), None, None, None,
    )
    with pytest.raises(PrepError) as flat_exc:
        s.adopt_mesh_candidate(flat_hex.to_native_mesh(), material_id=mat_id, property_id=prop_id)
    assert flat_exc.value.code == "native_precision"

    # 3. Duplicate / self-face TieSurface, dim-2 brick part, and multiline provenance fail validation
    base_native = res_tied.to_native_mesh()
    with pytest.raises(PrepError, match="self|own"):
        validate_native_mesh(replace(base_native, ties=(TieSurface((1,), ((10, 1),)),)))
    with pytest.raises(PrepError, match="duplicate"):
        validate_native_mesh(replace(base_native, ties=(TieSurface((11,), ((10, 4),)), TieSurface((11,), ((10, 4),)))))
    bad_part = replace(base_native.parts[0], dimension=2)
    with pytest.raises(PrepError, match="dimension"):
        validate_native_mesh(replace(base_native, parts=(bad_part, base_native.parts[1])))
    with pytest.raises(PrepError, match="single-line"):
        validate_native_mesh(replace(base_native, mesh_uuid="bad\n#injected"))

    # 4. Mixed Hex8 + Tet10 on the same PART is rejected up front
    starter_t10 = _seed_v3_starter(tmp_path / "t10")
    starter_t10.write_bytes(
        starter_t10.read_bytes().replace(
            b"/PROP/SOLID/1\nSolid Isolid1\n         1         4         0         0         0         0      1000         1                   0",
            b"/PROP/SOLID/1\nSolid Tet10\n         1         4         0         0      1000         0         0         0                   0",
        )
    )
    # Minimal straight 10-node Tet10 + Hex8 on Part 1
    xyz_t10 = np.vstack([
        xyz[:8],
        [[2.0, 0.0, 0.0], [3.0, 0.0, 0.0], [2.0, 1.0, 0.0], [2.0, 0.0, 1.0],
         [2.5, 0.0, 0.0], [2.5, 0.5, 0.0], [2.0, 0.5, 0.0], [2.0, 0.0, 0.5], [2.5, 0.0, 0.5], [2.0, 0.5, 0.5]],
    ])
    tags_t10 = np.arange(1, 19, dtype=int)
    res_mix10 = MeshResult(
        tmp_path / "mix10.msh", "opencourant", (), (), (), tags_t10, xyz_t10,
        (
            ElementBlock(1, 5, np.array([10]), np.array([[1, 2, 3, 4, 5, 6, 7, 8]])),
            ElementBlock(1, 11, np.array([11]), np.array([list(range(9, 19))])),
        ),
        None, None, None,
    )
    s_t10 = PrepSession()
    s_t10.open_rad(starter_t10)
    with pytest.raises(PrepError) as m10_exc:
        s_t10.adopt_mesh_candidate(
            res_mix10.to_native_mesh(),
            material_id=next(c["id"] for c in s_t10.list_cards() if c["keyword"] == "/MAT/LAW1/1"),
            property_id=next(c["id"] for c in s_t10.list_cards() if c["keyword"] == "/PROP/SOLID/1"),
        )
    assert m10_exc.value.code == "incompatible_property"

    # 5. cancel_event cancels pipeline.generate before creating output msh
    dummy_step = tmp_path / "empty.step"
    dummy_step.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
    ev = Event()
    ev.set()
    with pytest.raises(PrepError) as c_exc:
        generate_v3(dummy_step, tmp_path / "cancelled_out", 1.0, 1, "conformal", "opencourant", False, cancel_event=ev)
    assert c_exc.value.code == "generation_cancelled"
    assert not (tmp_path / "cancelled_out" / "candidate.msh").exists()


def test_prep_session_v3_reverify_qa_regressions(tmp_path):
    """Regression suite for Codex re-verify findings #1-#5 on Mesher V3 session & DTO validation."""
    import tracemalloc
    from dataclasses import replace
    from caelab_prep.adapters.mesher_v3.native_export import ElementBlock, MeshResult, TieSurface
    from caelab_prep.application.mesh_candidates import validate_native_mesh
    from caelab_prep.application.session import PrepSession
    from caelab_prep.cae_core.errors import PrepError

    xyz = np.array(
        [
            [0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0], [1.0, 0.0, 1.0], [1.0, 1.0, 1.0], [0.0, 1.0, 1.0],
            [2.0, 0.0, 0.0], [2.0, 1.0, 0.0], [2.0, 0.0, 1.0], [3.0, 1.0, 1.0],
        ],
        dtype=float,
    )
    tags = np.arange(1, 13, dtype=int)
    res_tied = MeshResult(
        tmp_path / "tied_unit.msh",
        "opencourant",
        (),
        (),
        (TieSurface((11, 12), ((10, 4),)),),
        tags,
        xyz,
        (
            ElementBlock(1, 5, np.array([10]), np.array([[1, 2, 3, 4, 5, 6, 7, 8]])),
            ElementBlock(2, 4, np.array([11]), np.array([[9, 10, 11, 12]])),
        ),
        2.0,
        2.0,
        0.8,
    )

    # #1. Existing /SURF/GRBRIC/EXT/1/99 and /SURF/SEG/1/99 (unit_ID=99) reserve surface ID 1 -> emit /SURF/SEG/2
    for surf_kw in ("/SURF/GRBRIC/EXT/1/99\nSurf with unit\n         1", "/SURF/SEG/1/99\nSeg with unit\n         1         1         2         3         4"):
        starter_u = _seed_v3_starter(tmp_path / f"surf_unit_{'ext' if 'GRBRIC' in surf_kw else 'seg'}")
        starter_u.write_bytes(starter_u.read_bytes().replace(b"/END", surf_kw.encode("ascii") + b"\n/END"))
        su = PrepSession()
        su.open_rad(starter_u)
        su.adopt_mesh_candidate(
            res_tied.to_native_mesh(),
            material_id=next(c["id"] for c in su.list_cards() if c["keyword"] == "/MAT/LAW1/1"),
            property_id=next(c["id"] for c in su.list_cards() if c["keyword"] == "/PROP/SOLID/1"),
        )
        seg_kws = sorted(c["keyword"] for c in su.list_cards() if c["keyword"].startswith("/SURF/SEG/"))
        assert "/SURF/SEG/1" not in seg_kws and "/SURF/SEG/2" in seg_kws

    # #2a. Hex8 with 8 positive corners but negative center determinant (-0.015625) fails adoption
    bad_center_xyz = np.array(
        [[0, 0, 0], [2, -1, 2], [3, -1, 2], [0, 1, 0], [0, 0, 1], [2, 2, 3], [1, 1, 1], [-2, -1, 1]],
        dtype=float,
    )
    bad_center = MeshResult(
        tmp_path / "bad_center.msh", "opencourant", (), (), (), tags[:8], bad_center_xyz,
        (ElementBlock(1, 5, np.array([1]), np.array([[1, 2, 3, 4, 5, 6, 7, 8]])),), None, None, None,
    )
    starter_c = _seed_v3_starter(tmp_path / "bad_center_case")
    sc = PrepSession()
    sc.open_rad(starter_c)
    with pytest.raises(PrepError) as c_exc:
        sc.adopt_mesh_candidate(
            bad_center.to_native_mesh(),
            material_id=next(c["id"] for c in sc.list_cards() if c["keyword"] == "/MAT/LAW1/1"),
            property_id=next(c["id"] for c in sc.list_cards() if c["keyword"] == "/PROP/SOLID/1"),
        )
    assert c_exc.value.code == "native_precision"

    # #2b. Valid 1e-7 mm square Quad4 shell survives scale-invariant adoption
    starter_sh = tmp_path / "tiny_quad"
    starter_sh.mkdir()
    rad_sh = starter_sh / "tiny_0000.rad"
    rad_sh.write_text(
        "/BEGIN\nTiny Quad\n      2024         0\n         kg        mm        ms\n"
        "/NODE\n         1               0.0               0.0               0.0\n"
        "         2               1.0               0.0               0.0\n"
        "         3               1.0               1.0               0.0\n"
        "         4               0.0               1.0               0.0\n"
        "/MAT/LAW1/1\nSteel\n 7.85e-06\n    210000       0.3\n"
        "/PROP/SHELL/1\nShell 1\n         1         0         0         0         0\n       1.0\n"
        "/PART/1\nOld\n         1         1         0\n"
        "/SHELL/1\n         1         1         2         3         4\n/END\n",
        encoding="utf-8",
    )
    tiny_q = MeshResult(
        tmp_path / "tiny_q.msh", "opencourant", (), (), (), np.arange(1, 5),
        np.array([[0.0, 0.0, 0.0], [1e-7, 0.0, 0.0], [1e-7, 1e-7, 0.0], [0.0, 1e-7, 0.0]]),
        (ElementBlock(1, 3, np.array([1]), np.array([[1, 2, 3, 4]])),), None, None, None,
    )
    ss = PrepSession()
    ss.open_rad(rad_sh)
    ss.adopt_mesh_candidate(
        tiny_q.to_native_mesh(),
        material_id=next(c["id"] for c in ss.list_cards() if c["keyword"] == "/MAT/LAW1/1"),
        property_id=next(c["id"] for c in ss.list_cards() if c["keyword"] == "/PROP/SHELL/1"),
    )

    # #3a. Same secondary node in two ties with different master faces fails DTO validation
    base_native = res_tied.to_native_mesh()
    xyz2 = np.vstack([xyz, [[3.0, 0.0, 0.0], [4.0, 0.0, 0.0], [4.0, 1.0, 0.0], [3.0, 1.0, 0.0],
                            [3.0, 0.0, 1.0], [4.0, 0.0, 1.0], [4.0, 1.0, 1.0], [3.0, 1.0, 1.0]]])
    res_two_master = MeshResult(
        tmp_path / "two_master.msh", "opencourant", (), (), (), np.arange(1, 21), xyz2,
        (
            ElementBlock(1, 5, np.array([10, 20]), np.array([[1, 2, 3, 4, 5, 6, 7, 8], list(range(13, 21))])),
            ElementBlock(2, 4, np.array([11]), np.array([[9, 10, 11, 12]])),
        ),
        None, None, None,
    ).to_native_mesh()
    with pytest.raises(PrepError, match="secondary node"):
        validate_native_mesh(replace(res_two_master, ties=(TieSurface((11,), ((10, 4),)), TieSurface((11,), ((20, 4),)))))

    # #3b. Large valid tie (256 slaves x 256 master bricks) does not allocate O(S*M) tie pairs
    n_sl, n_ms = 256, 256
    big_nodes = tuple(
        type(base_native.nodes[0])(i + 1, (float(i % 16), float(i // 16), 0.0))
        for i in range(n_sl + n_ms * 8)
    )
    big_hexes = tuple(
        replace(
            base_native.elements[0],
            id=1000 + b,
            dimension=3,
            element_type=5,
            order=1,
            node_ids=tuple(n_sl + 1 + b * 8 + k for k in range(8)),
            part_uuid=base_native.parts[0].uuid,
        )
        for b in range(n_ms)
    )
    big_tets = tuple(
        replace(
            base_native.elements[0],
            id=5000 + s,
            dimension=3,
            element_type=4,
            order=1,
            node_ids=(1 + (s % (n_sl - 3)), 2 + (s % (n_sl - 3)), 3 + (s % (n_sl - 3)), 4 + (s % (n_sl - 3))),
            part_uuid=base_native.parts[1].uuid,
        )
        for s in range(n_sl - 4)
    )
    big_parts = (
        replace(base_native.parts[0], element_ids=tuple(c.id for c in big_hexes)),
        replace(base_native.parts[1], element_ids=tuple(c.id for c in big_tets)),
    )
    big_native = replace(
        base_native,
        nodes=big_nodes,
        elements=big_hexes + big_tets,
        parts=big_parts,
        ties=(TieSurface(tuple(range(1, n_sl - 3)), tuple((1000 + b, 4) for b in range(n_ms))),),
    )
    tracemalloc.start()
    validate_native_mesh(big_native)
    _cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak < 5 * 1024 * 1024

    # #4. Dangling /INTER/TYPE2 (GRNOD 999 / SURF 888) and dangling /SURF/SEG nodes fail validate_analysis_case
    starter_d = _seed_v3_starter(tmp_path / "dangling_type2")
    starter_d.write_bytes(
        starter_d.read_bytes().replace(
            b"/END",
            b"/INTER/TYPE2/99\nDangling tie\n       999       888         0         1\n/END",
        )
    )
    sd = PrepSession()
    sd.open_rad(starter_d)
    dc = sd.create_analysis_case("Dangling tie", [], 0.01, 0.001, "s")["case_id"]
    with pytest.raises(PrepError) as d_exc:
        sd.validate_analysis_case(dc)
    assert d_exc.value.code == "dangling_reference"

    starter_seg = _seed_v3_starter(tmp_path / "dangling_seg")
    starter_seg.write_bytes(
        starter_seg.read_bytes().replace(
            b"/END",
            b"/SURF/SEG/55\nDangling seg\n         1         1         2         3       999\n/END",
        )
    )
    sg = PrepSession()
    sg.open_rad(starter_seg)
    sc_id = sg.create_analysis_case("Dangling seg", [], 0.01, 0.001, "s")["case_id"]
    with pytest.raises(PrepError) as sg_exc:
        sg.validate_analysis_case(sc_id)
    assert sg_exc.value.code == "dangling_reference"

    # #5. Vertical tab \v in mesh_uuid, string omitted_boundary_cells, float/unhashable element_type fail cleanly
    with pytest.raises(PrepError) as vt_exc:
        validate_native_mesh(replace(base_native, mesh_uuid="bad\vuuid"))
    assert vt_exc.value.code == "invalid_native_mesh"
    with pytest.raises(PrepError) as ob_exc:
        validate_native_mesh(replace(base_native, omitted_boundary_cells="0"))
    assert ob_exc.value.code == "invalid_native_mesh"
    with pytest.raises(PrepError) as fl_exc:
        validate_native_mesh(replace(base_native, elements=(replace(base_native.elements[0], element_type=5.0), *base_native.elements[1:])))
    assert fl_exc.value.code == "invalid_native_mesh"
    with pytest.raises(PrepError) as ls_exc:
        validate_native_mesh(replace(base_native, elements=(replace(base_native.elements[0], element_type=[]), *base_native.elements[1:])))
    assert ls_exc.value.code == "invalid_native_mesh"

    # #6. Locally inverted Hex8 (positive 8 corners + center, negative Gauss2 det) fails adoption
    gauss_inv_xyz = np.array(
        [[1, 0.5, 1], [0, -1, 1], [2, 0, 0.5], [1, 0, -1], [0.5, -0.5, 1.5], [2, -0.5, 1.5], [0.5, 2, 0.5], [-1, 2, 1.5]],
        dtype=float,
    )
    gauss_inv = MeshResult(
        tmp_path / "gauss_inv.msh", "opencourant", (), (), (), tags[:8], gauss_inv_xyz,
        (ElementBlock(1, 5, np.array([1]), np.array([[1, 2, 3, 4, 5, 6, 7, 8]])),), None, None, None,
    )
    with pytest.raises(PrepError) as g_exc:
        sc.adopt_mesh_candidate(
            gauss_inv.to_native_mesh(),
            material_id=next(c["id"] for c in sc.list_cards() if c["keyword"] == "/MAT/LAW1/1"),
            property_id=next(c["id"] for c in sc.list_cards() if c["keyword"] == "/PROP/SOLID/1"),
        )
    assert g_exc.value.code == "native_precision"

    # #7. /SURF/SEG blank optional seg_id passes validate_analysis_case; repeated node (zero-area facet) fails
    starter_blank_seg = _seed_v3_starter(tmp_path / "blank_seg_id")
    s_bs = PrepSession()
    s_bs.open_rad(starter_blank_seg)
    s_bs.adopt_mesh_candidate(
        res_tied.to_native_mesh(),
        material_id=next(c["id"] for c in s_bs.list_cards() if c["keyword"] == "/MAT/LAW1/1"),
        property_id=next(c["id"] for c in s_bs.list_cards() if c["keyword"] == "/PROP/SOLID/1"),
    )
    surf_card = next(c for c in s_bs.list_cards() if c["keyword"].startswith("/SURF/SEG/"))
    surf_txt = s_bs.card_text(surf_card["id"]).splitlines()
    blanked = "\n".join([surf_txt[0], surf_txt[1], "          " + surf_txt[2][10:]]) + "\n"
    blank_file = tmp_path / "blank_seg_0000.rad"
    s_bs.export_rad(blank_file)
    doc_bytes = blank_file.read_text(encoding="latin1").replace(surf_txt[2], "          " + surf_txt[2][10:])
    blank_file.write_text(doc_bytes, encoding="latin1")
    s_bs2 = PrepSession()
    s_bs2.open_rad(blank_file)
    c_bs2 = s_bs2.create_analysis_case("Blank seg id", [], 0.01, 0.001, "s")["case_id"]
    assert s_bs2.validate_analysis_case(c_bs2)["case"]["id"] == c_bs2

    rep_seg_file = tmp_path / "rep_seg_0000.rad"
    rep_seg_file.write_text(
        blank_file.read_text(encoding="latin1").replace(
            "          " + surf_txt[2][10:],
            "                   1         1         1         1",
        ),
        encoding="latin1",
    )
    s_rep = PrepSession()
    s_rep.open_rad(rep_seg_file)
    c_rep = s_rep.create_analysis_case("Repeated seg node", [], 0.01, 0.001, "s")["case_id"]
    with pytest.raises(PrepError) as rep_exc:
        s_rep.validate_analysis_case(c_rep)
    assert rep_exc.value.code == "invalid_reference"
