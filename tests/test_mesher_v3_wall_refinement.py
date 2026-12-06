"""An under-resolved wall gap must get physical CAD nodes on both sides."""

import numpy as np
import pytest


def test_nested_skin_uses_material_side_when_one_trim_probe_is_ambiguous(monkeypatch):
    import gmsh

    from caelab_prep.adapters.mesher_v3.boundary_layer import _surface_rows

    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        model = gmsh.model
        model.add("enclosed-void")
        skin = model.occ.addBox(-2, -2, -2, 4, 4, 4)
        pocket = model.occ.addBox(-1, -1, -1, 2, 2, 2)
        volumes, _ = model.occ.cut([(3, skin)], [(3, pocket)])
        model.occ.synchronize()
        model.mesh.generate(2)
        surface = model.getEntities(2)[0][1]
        elements, _ = model.mesh.getElementsByType(2, surface)
        model.mesh.reverseElements(elements[::2])
        classify = model.isInside

        def near_ambiguous_trim(dim, tag, points, **kwargs):
            if dim == 3 and abs(points[0] + 2.) < .05:
                return 0
            return classify(dim, tag, points, **kwargs)

        monkeypatch.setattr(model, "isInside", near_ambiguous_trim)
        _, xyz, faces = _surface_rows(gmsh, volumes[0][1], 3, .8)
        points = xyz[faces]
        pocket = np.abs(points).max(axis=(1, 2)) < 1.5
        a, b, c = points.transpose(1, 0, 2)
        signed = np.einsum("ij,ij->i", a, np.cross(b, c)) / 6
        assert signed[~pocket].sum() == pytest.approx(64.)
        assert signed[pocket].sum() == pytest.approx(-8.)
    finally:
        gmsh.finalize()


def test_quadratic_trim_retains_incident_cylinder_sag():
    import gmsh

    from caelab_prep.adapters.mesher_v3.quality_audit import point_table
    from caelab_prep.adapters.mesher_v3.trim_sag import project_trim_midsides

    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        model = gmsh.model
        model.add("curved-trim")
        model.occ.addCylinder(0, 0, 0, 0, 0, 2, 3)
        model.occ.synchronize()
        curve = next(tag for _, tag in model.getEntities(1) if model.getType(1, tag) == "Circle")
        cylinder = next(tag for tag in model.getAdjacencies(1, curve)[0]
                        if model.getType(2, tag) == "Cylinder")
        mesh = model.mesh
        for _, edge in model.getEntities(1):
            mesh.setTransfiniteCurve(edge, 9)
        mesh.generate(1)
        mesh.setOrder(2)
        _, conn = mesh.getElementsByType(8, curve)
        a, b, mid = map(int, conn.reshape(-1, 3)[2])
        p, q = (mesh.getNode(tag)[0] for tag in (a, b))
        start, end = model.getParametrization(1, curve, np.r_[p, q])
        t = .86 * start + .14 * end
        mesh.setNode(mid, model.getValue(1, curve, [t]), [t])
        ids, before = point_table(gmsh)
        chord = (p + q) / 2
        normal = model.getClosestPoint(2, cylinder, chord)[0] - chord

        def retained():
            return np.dot(mesh.getNode(mid)[0] - chord, normal) / np.dot(normal, normal)

        assert retained() < .5
        project_trim_midsides(gmsh)
        assert retained() >= .5
        position = mesh.getNode(mid)[0]
        np.testing.assert_allclose(position, model.getClosestPoint(1, curve, position)[0], atol=1e-12)
        np.testing.assert_array_equal(point_table(gmsh)[1][ids != mid], before[ids != mid])
    finally:
        gmsh.finalize()


def test_wedge_barrier_repairs_only_the_free_edge():
    import gmsh

    from caelab_prep.adapters.mesher_v3.kernel_bridge import gauss_audit
    from caelab_prep.adapters.mesher_v3.order2 import _repair_midside_stars
    from caelab_prep.adapters.mesher_v3.quality_audit import _solid_rule

    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("curved-wedge")
        region = gmsh.model.addDiscreteEntity(3)
        mesh = gmsh.model.mesh
        xyz = mesh.getElementProperties(18)[4].reshape(15, 3).copy()
        free_edge = 6
        xyz[free_edge, 2] += 2.2
        prescribed = xyz.copy()
        tags = np.arange(1, 16, dtype=np.uint64)
        elements = np.array([1], dtype=np.uint64)
        mesh.addNodes(3, region, tags, xyz.ravel())
        mesh.addElementsByType(region, 18, elements, tags)
        conn = np.arange(15).reshape(1, 15)
        grad = mesh.getBasisFunctions(18, _solid_rule(6).ravel(), "GradLagrange")[1].reshape(-1, 15, 3)

        def grade():
            lo, hi = gauss_audit(xyz, conn, grad)
            bound = mesh.getElementQualities(elements, "minDetJac")[0]
            return lo[0] >= .15 * hi[0] and bound > 0, min(lo[0] / hi[0] - .15, bound / hi[0])

        assert not grade()[0]
        assert _repair_midside_stars(mesh, tags, xyz, [free_edge], [(elements, conn, 6, grad)], grade)
        assert grade()[0]
        locked = np.arange(15) != free_edge
        np.testing.assert_array_equal(xyz[locked], prescribed[locked])
    finally:
        gmsh.finalize()


def test_trimmed_half_cylinder_uses_full_angular_period():
    import gmsh

    from caelab_prep.adapters.mesher_v3.residual_surface import (
        _prepare_chart,
        _trim_rows,
    )

    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        model = gmsh.model
        model.add("half-cylinder")
        solid = model.occ.addCylinder(0, 0, -2, 0, 0, 4, 5)
        cutter = model.occ.addBox(-10, 0, -3, 20, 10, 6)
        model.occ.cut([(3, solid)], [(3, cutter)])
        model.occ.synchronize()
        cylinder, = (s for _, s in model.getEntities(2) if model.getType(2, s) == "Cylinder")
        for _, edge in model.getEntities(1):
            model.mesh.setTransfiniteCurve(edge, 7)
        model.mesh.generate(1)
        rings = _trim_rows(model, cylinder)
        projected, inverse = _prepare_chart(model, cylinder, rings)
        for ring in projected:
            np.testing.assert_allclose(ring[0][1][0], ring[-1][1][-1], atol=1e-10)
            for tags, chart in ring:
                expected = np.array([model.mesh.getNode(int(node))[0] for node in tags])
                np.testing.assert_allclose(inverse(chart)[0], expected, atol=1e-10)
    finally:
        gmsh.finalize()


@pytest.mark.parametrize("rotated", [False, True])
def test_opposed_plate_faces_receive_conforming_refinement(tmp_path, rotated):
    import gmsh

    from caelab_prep.adapters.mesher_v3 import boundary_layer, quality_audit
    from caelab_prep.adapters.mesher_v3.pipeline import _configure
    from caelab_prep.adapters.mesher_v3.wall_refine import refine_opposed_skin

    gmsh.initialize([], readConfigFiles=False)
    try:
        _configure(gmsh, 2.)
        model = gmsh.model
        model.add("source")
        volume = model.occ.addBox(0, 0, 0, 8, 8, 1)
        if rotated:
            model.occ.rotate([(3, volume)], 0, 0, 0, .56, .13, .79, 1.1)
        model.occ.synchronize()
        path = tmp_path / "plate.step"
        gmsh.write(str(path))
        model.remove()
        gmsh.open(str(path))
        volume, = (v for _, v in model.getEntities(3))
        for _, edge in model.getEntities(1):
            segments = int(np.ceil(model.occ.getMass(1, edge) / 2 - 1e-8))
            model.mesh.setTransfiniteCurve(edge, 1 + segments)
        surfaces = [tag for _, tag in model.getEntities(2)]
        for face in surfaces:
            model.mesh.setTransfiniteSurface(face)
            model.mesh.setRecombine(2, face)
        model.mesh.generate(2)
        boundary_layer.triangulate_cad_caps(gmsh, surfaces)

        def shortest_chord(points, triangles):
            _, _, chords = boundary_layer._opposed_chords(points, triangles)
            local_h = boundary_layer._wall_direction(points, triangles)[2]
            return (chords / local_h[triangles].min(1)).min()

        tags, xyz, triangles = boundary_layer._surface_rows(gmsh, volume, 3, 2.)
        assert shortest_chord(xyz, triangles) < .65
        refine_opposed_skin(gmsh, volume, tags, xyz, triangles)
        new_tags, new_xyz, new_triangles = boundary_layer._surface_rows(gmsh, volume, 3, 2.)
        assert len(new_tags) > len(tags)
        assert shortest_chord(new_xyz, new_triangles) >= .65
        quality_audit.check_surface(new_xyz, new_triangles)
        boundary_layer.fill_residual(gmsh, volume, 2., "conformal", "calculix")
        assert set(model.mesh.getElementTypes(3, volume)) == {4, 6}
        quality_audit.audit_incidence(gmsh)
    finally:
        gmsh.finalize()
