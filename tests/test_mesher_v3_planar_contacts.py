import numpy as np
import pytest

from caelab_prep.adapters.mesher_v3.stack_skin import _project_contacts
from caelab_prep.cae_core.errors import PrepError


def test_planarize_respects_individual_wall_budgets_on_adjacent_quads():
    from caelab_prep.adapters.mesher_v3.tie_interface import planarize

    nodes = np.array([[0., 0., 0.], [1., 0., 0.], [2., 0., 0.],
                      [0., 1., 0.], [1., 1., .04], [2., 1., -.03]])
    faces = np.array([[0, 1, 4, 3], [1, 2, 5, 4]])
    budget = np.array([0., 0., 0., 0., .05, .05])
    flat = planarize(nodes, faces, budget)
    assert np.all(np.linalg.norm(flat - nodes, axis=1) <= budget)
    for a, b, c, d in flat[faces]:
        normal = np.cross(b - a, c - a)
        assert abs(np.dot(normal, d - a)) < 1e-12 * np.linalg.norm(normal)
    with pytest.raises(PrepError, match="displacement budget"):
        planarize(nodes, faces, budget * .01)


def test_shared_corner_satisfies_both_original_cad_planes():
    gmsh = pytest.importorskip("gmsh")
    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        model = gmsh.model
        model.add("contact")
        occ = model.occ
        blocks = [(3, occ.addBox(x, y, 0, 2, 2, 2)) for x, y in [(0, 0), (2, 0), (0, 2)]]
        occ.fragment(blocks[:1], blocks[1:])
        occ.synchronize()
        planes = {}
        for _, face in model.getEntities(2):
            if len(model.getAdjacencies(2, face)[0]) == 2:
                planes[np.argmax(np.abs(model.getNormal(face, [0, 0])))] = face
        faces = {
            (planes[0], 4): np.array([[1, 2, 3, 4]]),
            (planes[1], 4): np.array([[2, 5, 6, 3]]),
        }
        exact = np.array([[2., 0, 0], [2, 2, 0], [2, 2, 2], [2, 0, 2], [0, 2, 0], [0, 2, 2]])
        points = exact.copy()
        points[:4, 0] += [2e-11, -3e-11, 1e-11, 1e-11]
        points[[1, 2, 4, 5], 1] += [2e-11, 3e-11, -1e-11, 1e-11]
        _project_contacts(model, points, faces, 1e-8)
        np.testing.assert_allclose(points, exact, rtol=0, atol=2e-15)

        points[0, 0] += 0.1
        with pytest.raises(PrepError, match="CAD plane tolerance"):
            _project_contacts(model, points, faces, 1e-8)
    finally:
        gmsh.finalize()
