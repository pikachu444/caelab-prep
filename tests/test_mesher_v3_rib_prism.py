import numpy as np
import pytest

from caelab_prep.adapters.mesher_v3.prism_caps import quadrangulate_ribs
from caelab_prep.adapters.mesher_v3.stack_skin import _volume_skin


@pytest.mark.parametrize("rotated", [False, True])
def test_swept_rib_preserves_all_lateral_quads(rotated):
    gmsh = pytest.importorskip("gmsh")
    base = np.array([[0.0, 0, 0], [6.0, 0, 0], [0.5, 4.0, 0]])
    travel = np.array([0.0, 0, 2.7])
    if rotated:
        axis = np.array([-1.0, 2.0, 3.0]) / np.sqrt(14.0)
        skew = np.cross(axis, np.eye(3))
        rotation = np.eye(3) + np.sin(1.13) * skew + (1 - np.cos(1.13)) * (skew @ skew)
        base = base @ rotation + [19.4, -8.3, 125.6]
        travel = travel @ rotation
    rim = np.vstack((base, 0.5 * (base + np.roll(base, -1, axis=0))))
    xyz = np.vstack((rim, rim + travel))
    tri = np.array([[1, 4, 6], [4, 2, 5], [6, 5, 3], [4, 5, 6]])
    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        model = gmsh.model
        model.add("rib")
        occ = model.occ
        v = [occ.addPoint(*p) for p in base]
        edges = [occ.addLine(a, b) for a, b in zip(v, v[1:] + v[:1])]
        face = occ.addPlaneSurface([occ.addCurveLoop(edges)])
        solid = next(tag for dim, tag in occ.extrude([(2, face)], *travel) if dim == 3)
        occ.synchronize()
        cells = {(solid, 6): np.column_stack((tri, tri + 6))}
        ids = np.arange(len(xyz))
        updated, blocks, footprint = quadrangulate_ribs(model, xyz, cells, ids, 1e-8)
    finally:
        gmsh.finalize()
    assert set(blocks) == {(solid, 5)}
    assert len(blocks[solid, 5]) == 3
    skin = _volume_skin(blocks, solid)[4]
    old = _volume_skin(cells, solid)[4]
    corners = footprint[skin - 1]
    lateral = corners[np.all(corners < len(xyz), axis=1)]
    assert set(map(tuple, np.sort(lateral, axis=1))) == set(map(tuple, np.sort(old - 1, axis=1)))
    np.testing.assert_allclose(updated[: len(xyz)], xyz)
    quads = updated[blocks[solid, 5][:, :4] - 1]
    area = np.cross(quads[:, 2] - quads[:, 0], quads[:, 3] - quads[:, 1]) / 2
    expected = np.cross(base[1] - base[0], base[2] - base[0]) @ travel / 2
    np.testing.assert_allclose(np.sum(area @ travel), expected)
