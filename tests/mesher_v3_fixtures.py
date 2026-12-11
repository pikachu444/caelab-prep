"""Industrial CAD and file-based referees for the Phase 3 mesher benchmark.

Canonical geometry and sampling coordinates are in mm. Only the anonymous STEP,
target size, order, mode and solver target cross the generator boundary.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import os
import subprocess
import sys
from uuid import uuid4

import numpy as np


@dataclass(frozen=True)
class CellBlock:
    kind: int                # Gmsh element type
    entity: int              # MSH elementary entity
    physical: tuple[int, ...]
    tags: np.ndarray         # MSH element IDs
    conn: np.ndarray         # zero-based indices in Mesh.xyz, in Gmsh order


@dataclass(frozen=True)
class Mesh:
    xyz: np.ndarray
    node_tags: np.ndarray
    blocks: list[CellBlock]  # top dimension only


# --- CAD cases 1 to 4 ---


def _a_boolean(occ, op, base, tools):
    result, _ = getattr(occ, op)([(3, base)], [(3, t) for t in tools])
    assert len(result) == 1 and result[0][0] == 3, (op, result)
    return result[0][1]


def _a_fillet(occ, solid, radius, where, count):
    """Select design edges by their geometry, before exporting or meshing."""
    import gmsh

    occ.synchronize()
    faces = gmsh.model.getBoundary([(3, solid)], oriented=False)
    edges = {c for f in faces for _, c in gmsh.model.getBoundary([f], oriented=False)}
    chosen = []
    for c in sorted(edges):
        box = np.asarray(occ.getBoundingBox(1, c)).reshape(2, 3)
        if where(box.mean(axis=0), box[1] - box[0], gmsh.model.getType(1, c)):
            chosen.append(c)
    assert len(chosen) == count, (radius, chosen, count)
    result = occ.fillet([solid], chosen, [radius])
    assert len(result) == 1 and result[0][0] == 3
    return result[0][1]


def _a_round_box(occ, xyz, lengths, radius):
    solid = occ.addBox(*xyz, *lengths)
    return _a_fillet(occ, solid, radius, lambda c, d, t: d[2] > lengths[2] - 1e-4, 4)


def _a_prism(occ, corners, vector):
    vertices = [occ.addPoint(*p) for p in corners]
    loop = occ.addCurveLoop([occ.addLine(a, b) for a, b in zip(vertices, vertices[1:] + vertices[:1])])
    face = occ.addPlaneSurface([loop])
    return next(t for d, t in occ.extrude([(2, face)], *vector) if d == 3)


def build_1(occ):
    """Ribbed bracket. The two counterbore seats are on z=5."""
    base = _a_round_box(occ, (0, -25, 0), (80, 50, 10), 6)
    web = occ.addBox(6, -25, 10, 10, 50, 65)
    bracket = _a_boolean(occ, "fuse", base, [web])
    bracket = _a_fillet(occ, bracket, 5, lambda c, d, t:
                        abs(c[0] - 16) < 1e-5 and abs(c[2] - 10) < 1e-5 and d[1] > 49, 1)
    ribs = [_a_prism(occ, [(16, y, 10), (55, y, 10), (16, y, 45)], (0, 8, 0))
            for y in (-20, 12)]
    bracket = _a_boolean(occ, "fuse", bracket, ribs)
    # Each rib has two concave root lines along the foot of the gusset.
    bracket = _a_fillet(occ, bracket, 3, lambda c, d, t:
                        abs(c[2] - 10) < 1e-5 and d[0] > 30 and d[1] < 1e-5
                        and min(abs(abs(c[1]) - k) for k in (12, 20)) < 1e-5, 4)
    boss = occ.addCylinder(16, 0, 57, 12, 0, 0, 13)
    bracket = _a_boolean(occ, "fuse", bracket, [boss])
    cuts = [occ.addCylinder(5, 0, 57, 24, 0, 0, 7)]
    for y in (-13, 13):
        cuts.extend([occ.addCylinder(68, y, -1, 0, 0, 12, 4.2),
                     occ.addCylinder(68, y, 5, 0, 0, 6, 7.5)])
    return [(3, _a_boolean(occ, "cut", bracket, cuts))]


def build_2(occ):
    """Quarter of a torus in the first XY quadrant, with two straight tangents."""
    pipe = occ.addTorus(0, 0, 0, 60, 25, angle=np.pi / 2)
    additions, cuts = [], [occ.addTorus(0, 0, 0, 60, 21, angle=np.pi / 2)]
    for direction, transverse in (([0, -1, 0], [1, 0, 0]), ([-1, 0, 0], [0, 1, 0])):
        axis = np.array(direction)
        radial = np.array(transverse)
        center = 60 * radial
        additions += [occ.addCylinder(*center, *(15 * axis), 25),
                      occ.addCylinder(*(center + 15 * axis), *(10 * axis), 45)]
        cuts.append(occ.addCylinder(*center, *(26 * axis), 21))
        for a in np.arange(4) * np.pi / 2 + np.pi / 4:
            bolt = center + 35 * (np.cos(a) * radial + [0, 0, np.sin(a)])
            cuts.append(occ.addCylinder(*(bolt + 14 * axis), *(12 * axis), 4.5))
    pipe = _a_boolean(occ, "fuse", pipe, additions)
    pipe = _a_fillet(occ, pipe, 4, lambda c, d, t: t == "Circle" and
                     np.isclose(d.max(), 50) and min(abs(c[0]+15), abs(c[1]+15)) < 1e-5, 2)
    return [(3, _a_boolean(occ, "cut", pipe, cuts))]


def build_3(occ):
    """Lower eccentric pocket opens on the z=0 end. Keyways face negative y."""
    base = occ.addCylinder(0, 0, 0, 0, 0, 12, 40)
    barrel = occ.addCylinder(0, 0, 12, 0, 0, 38, 32)
    top = occ.addCone(0, 0, 50, 0, 0, 8, 28, 26)
    boss = occ.addCylinder(6, 23, 35, 0, 20, 0, 9)
    part = _a_boolean(occ, "fuse", base, [barrel, top, boss])
    cuts = [occ.addCylinder(6, 0, -1, 0, 0, 60, 17),
            occ.addCylinder(6, 0, -1, 0, 0, 41, 23),
            occ.addCylinder(6, 0, 35, 0, 44, 0, 4)]
    for r, bottom, height in ((23, -1, 41), (17, 40, 19)):
        key = occ.addBox(2, -r-4, bottom, 8, 8, height)
        key = _a_fillet(occ, key, 0.8, lambda c, d, t:
                        d[2] > height - 1e-5 and abs(c[1] + r + 4) < 1e-5, 2)
        cuts.append(key)
    return [(3, _a_boolean(occ, "cut", part, cuts))]


def _a_cast_rib(occ, angle):
    """2 mm rib, with tangent quarter circles (R1.5) at both root toes."""
    def point(y, z):
        return occ.addPoint(-65, y, z)

    a, b, c, d, e, f = [point(*p) for p in
                         [(-2.5, 2.5), (-1, 4), (-1, 16), (1, 16), (1, 4), (2.5, 2.5)]]
    centers = [point(-2.5, 4), point(2.5, 4)]
    contour = [occ.addCircleArc(a, centers[0], b), occ.addLine(b, c),
               occ.addLine(c, d), occ.addLine(d, e),
               occ.addCircleArc(e, centers[1], f), occ.addLine(f, a)]
    occ.remove([(0, c) for c in centers])
    face = occ.addPlaneSurface([occ.addCurveLoop(contour)])
    rib = next(t for dim, t in occ.extrude([(2, face)], 130, 0, 0) if dim == 3)
    occ.rotate([(3, rib)], 0, 0, 0, 0, 0, 1, angle)
    # Clip inside the tray's outer wall so rib ends cannot form exposed tabs.
    limit = _a_round_box(occ, (-47, -27, 2), (94, 54, 16), 7)
    return _a_boolean(occ, "intersect", rib, [limit])


def build_4(occ):
    """Open casting. Overall 120 x 80 includes the 12 mm peripheral flange."""
    tray = _a_round_box(occ, (-48, -28, 0), (96, 56, 32), 8)
    tray = _a_fillet(occ, tray, 5, lambda c, d, t: abs(c[2]) < 1e-5 and d[2] < 1e-5, 8)
    cavity = _a_round_box(occ, (-45.5, -25.5, 2.5), (91, 51, 33), 5.5)
    cavity = _a_fillet(occ, cavity, 2.5, lambda c, d, t:
                       abs(c[2] - 2.5) < 1e-5 and d[2] < 1e-5, 8)
    flange = _a_round_box(occ, (-60, -40, 28), (120, 80, 4), 20)
    tray = _a_boolean(occ, "fuse", tray, [flange])
    tray = _a_boolean(occ, "cut", tray, [cavity])
    ribs = [_a_cast_rib(occ, a) for a in (0, np.pi / 2, np.arctan2(56, 96))]
    tray = _a_boolean(occ, "fuse", tray, [*ribs, occ.addCylinder(0, 0, 2, 0, 0, 23, 9)])
    holes = [occ.addCylinder(0, 0, -1, 0, 0, 27, 5)]
    holes.extend(occ.addCylinder(x, y, 27, 0, 0, 6, 3.25)
                 for x in (-40, 0, 40) for y in (-34, 34))
    return [(3, _a_boolean(occ, "cut", tray, holes))]


def stations_1(case):
    """Opposing analytic wall points in the canonical frame (mm)."""
    if case == 1:
        return {f"gusset {y}": np.array([[[x, y, z], [x, y+8, z]]
                                         for x in np.linspace(23, 32, 9)
                                         for z in np.linspace(17, 24, 7)])
                for y in (-20, 12)}
    if case == 2:
        chords = []
        for a in np.linspace(0.09, np.pi/2-0.09, 13):
            radial = np.array([np.cos(a), np.sin(a), 0])
            for b in np.arange(12) * np.pi / 6 + 0.13:
                normal = np.cos(b) * radial + np.array([0, 0, np.sin(b)])
                chords.append([60*radial + 21*normal, 60*radial + 25*normal])
        rays = {"elbow": np.array(chords)}
        for name, axis, center in (("inlet tangent", (0,-1,0), (60,0,0)),
                                   ("outlet tangent", (-1,0,0), (0,60,0))):
            axis = np.array(axis)
            transverse = np.cross(axis, [0,0,1])
            tube = []
            for s in np.linspace(1.371, 10.573, 6):
                for b in np.arange(11)*2*np.pi/11 + .137:
                    normal = np.cos(b)*transverse + [0,0,np.sin(b)]
                    p = np.asarray(center) + s*axis
                    tube.append([p+21*normal, p+25*normal])
            rays[name] = np.array(tube)
        return rays
    if case == 3:
        return {"thin ligament": np.array([[[29, 0, z], [32, 0, z]]
                                           for z in np.linspace(13, 39, 61)])}
    if case == 4:
        rays = {
            "skin": np.array([[[x, -28, z], [x, -25.5, z]]
                              for x in np.linspace(9, 32, 11) for z in np.linspace(7, 25, 7)]),
            "floor": np.array([[[x, y, 0], [x, y, 2.5]]
                               for x in np.linspace(12, 30, 11) for y in np.linspace(-17, -8, 7)]),
            "cruciform x": np.array([[[x, -1, z], [x, 1, z]]
                                     for x in np.linspace(15, 38, 11) for z in np.linspace(5, 14, 7)]),
            "cruciform y": np.array([[[-1, y, z], [1, y, z]]
                                     for y in np.linspace(13, 21, 11) for z in np.linspace(5, 14, 7)]),
            "diagonal": np.array([[s*np.array([6, 3.5, 0])/np.hypot(6, 3.5) +
                                   side*np.array([-3.5, 6, 0])/np.hypot(6, 3.5) + [0, 0, z]
                                   for side in (-1, 1)]
                                  for s in np.linspace(18, 38, 11) for z in np.linspace(5, 14, 7)]),
        }
        rays["skin +y"] = rays["skin"] * [1,-1,1]
        for sign in (-1,1):
            rays[f"skin {sign:+}x"] = np.array([
                [[sign*48,y,z], [sign*45.5,y,z]]
                for y in np.linspace(7.29, 17.43, 9) for z in np.linspace(6.11, 25.79, 7)])
        for sx in (-1,1):
            for sy in (-1,1):
                corner = []
                for a in np.linspace(.14, np.pi/2-.14, 9):
                    normal = np.array([sx*np.cos(a), sy*np.sin(a), 0.])
                    for z in np.linspace(17.03, 26.27, 7):
                        center = np.array([sx*40, sy*20, z])
                        corner.append([center+8*normal, center+5.5*normal])
                rays[f"R8 corner {sx:+}x {sy:+}y"] = np.array(corner)
        return rays
    raise ValueError(case)


def elbow_mask(xyz):
    """The full quarter-torus sweep between its tangent planes, including seam points."""
    xyz = np.asarray(xyz)
    return (xyz[..., 0] >= -1e-8) & (xyz[..., 1] >= -1e-8)


# Independently reopened OpenCASCADE 7.x STEP reference volumes (mm³).
CAD_VOLUME_1_4 = {1: 84493.148304, 2: 167375.341145, 3: 118195.015075, 4: 56875.013701}
CAD_EXTENTS_1_4 = {
    1: ((0, -25, 0), (80, 25, 75)),
    2: ((-25, -25, -45), (105, 105, 45)),
    3: ((-40, -40, 0), (40, 43, 58)),
    4: ((-60, -40, 0), (60, 40, 32)),
}


def _a_protected_faces(case):
    """Canonical sample, exact OCC face type, analytic trimmed area if known."""
    pi = np.pi
    if case == 1:
        faces = [
            ((28, 10, 57), "Plane", pi * (13**2 - 7**2)),
            ((21, 7, 57), "Cylinder", 2*pi*7*22),
            ((21, 13, 57), "Cylinder", 2*pi*13*12),
            ((21 - 5/np.sqrt(2), 0, 15 - 5/np.sqrt(2)), "Cylinder", None),
            ((35, 9 + 3/np.sqrt(2), 13 - 3/np.sqrt(2)), "Cylinder", None),
            ((74 + 6/np.sqrt(2), 19 + 6/np.sqrt(2), 3), "Cylinder", pi/2*6*10),
        ]
        for y in (-13, 13):
            faces.extend([((74, y, 5), "Plane", pi*(7.5**2-4.2**2)),
                          ((72.2, y, 2), "Cylinder", 2*pi*4.2*5),
                          ((75.5, y, 8), "Cylinder", 2*pi*7.5*5)])
        return faces
    if case == 2:
        faces = []
        for normal, in_plane in ((np.array([0, -1, 0]), np.array([1, 0, 0])),
                                 (np.array([-1, 0, 0]), np.array([0, 1, 0]))):
            faces.extend([
                (90*in_plane + 25*normal, "Plane", pi*(45**2 - 21**2 - 4*4.5**2)),
                (105*in_plane + 20*normal, "Cylinder", 2*pi*45*10),
                (85*in_plane + 8*normal, "Cylinder", 2*pi*25*11),
                (81*in_plane + 7*normal, "Cylinder", 2*pi*21*25),
                ((89-4/np.sqrt(2))*in_plane + (11+4/np.sqrt(2))*normal, "Torus", None),
            ])
            for ang in np.arange(4)*pi/2 + pi/4:
                hole = (60+35*np.cos(ang))*in_plane + 20*normal + [0, 0, 35*np.sin(ang)]
                faces.append((hole + 4.5*in_plane, "Cylinder", 2*pi*4.5*10))
        return faces
    if case == 3:
        return [
            ((40, 0, 6), "Cylinder", 2*pi*40*12),
            ((32, 0, 24), "Cylinder", None),
            ((27, 0, 54), "Cone", None),
            ((6 + 23*np.sqrt(3)/2, 11.5, 20), "Cylinder", None),
            ((6 + 17*np.sqrt(3)/2, 8.5, 54), "Cylinder", None),
            ((6, -27, 20), "Plane", None), ((6, -21, 52), "Plane", None),
            ((9.2+0.8/np.sqrt(2), -26.2-0.8/np.sqrt(2), 25), "Cylinder", None),
            ((6, 43, 41), "Plane", pi*(9**2 - 4**2)),
            ((6, 40, 39), "Cylinder", None), ((6, 40, 44), "Cylinder", None),
        ]
    if case == 4:
        faces = [
            ((7, 0, 25), "Plane", pi*(9**2 - 5**2)),
            ((5, 0, 20), "Cylinder", 2*pi*5*25),
            ((35, 34, 32), "Plane", (120*80 - (4-pi)*20**2) - (91*51 - (4-pi)*5.5**2)
             - 6*pi*3.25**2),
            ((40 + 8/np.sqrt(2), 20 + 8/np.sqrt(2), 17), "Cylinder", None),
            ((43 + 5/np.sqrt(2), 10, 5 - 5/np.sqrt(2)), "Cylinder", None),
            ((24, 2.5 - 1.5/np.sqrt(2), 4 - 1.5/np.sqrt(2)), "Cylinder", None),
        ]
        faces.extend(((x+3.25, y, 30), "Cylinder", 2*pi*3.25*4)
                     for x in (-40, 0, 40) for y in (-34, 34))
        return faces
    raise ValueError(case)


def audit_cad_1_4(case, transform):
    """Check an exported and reimported STEP independently of its OCC construction tags."""
    import gmsh

    solids = gmsh.model.getEntities(3)
    assert len(solids) == 1
    solid, = solids
    np.testing.assert_allclose(gmsh.model.occ.getMass(*solid), CAD_VOLUME_1_4[case], rtol=1e-7)
    if np.allclose(transform(np.zeros(3)), 0):
        np.testing.assert_allclose(np.reshape(gmsh.model.occ.getBoundingBox(*solid), (2, 3)),
                                   CAD_EXTENTS_1_4[case], atol=2e-4, rtol=0)
    faces = gmsh.model.getBoundary([solid], oriented=False)
    for sample, kind, area in _a_protected_faces(case):
        xyz = np.asarray(transform(np.array(sample)))
        found = []
        for _, face in faces:
            if gmsh.model.getType(2, face) != kind:
                continue
            nearest, uv = gmsh.model.getClosestPoint(2, face, xyz)
            if np.linalg.norm(xyz-nearest) < 2e-6 and gmsh.model.isInside(2, face, uv, True):
                found.append(face)
        assert len(found) == 1, (case, sample, kind, found)
        if area is not None:
            np.testing.assert_allclose(gmsh.model.occ.getMass(2, found[0]), area, rtol=1e-7)
    for label, pairs in stations_1(case).items():
        direction = pairs[:, 1] - pairs[:, 0]
        eps = 0.002 * direction / np.linalg.norm(direction, axis=1, keepdims=True)
        for samples, expected_inside in [(pairs[:, 0] + eps, True), (pairs[:, 1] - eps, True),
                                         (pairs.mean(axis=1), True), (pairs[:, 0] - eps, False),
                                         (pairs[:, 1] + eps, False)]:
            inside = gmsh.model.isInside(*solid, np.ravel(transform(samples)))
            assert inside == expected_inside*len(pairs), (case, label, inside, expected_inside)


# --- CAD cases 5 to 8 ---


BOLT_CENTERS = tuple((x, y) for x in (-33, 33) for y in (-17, 17))
SHELL_HOLES = ((0, 0, 0, 20),) + tuple(
    (x, y, 0 if x < 0 else 5, 5) for x in (-85, 85) for y in (-45, 45)
)


def _b_polygon(occ, xyz):
    pts = [occ.addPoint(*p) for p in xyz]
    edges = [occ.addLine(p, q) for p, q in zip(pts, pts[1:] + pts[:1])]
    return occ.addPlaneSurface([occ.addCurveLoop(edges)])


def _b_extrude(occ, xyz, direction):
    face = _b_polygon(occ, xyz)
    extruded = occ.extrude([(2, face)], *direction)
    return next(tag for dim, tag in extruded if dim == 3)


def _b_fuse(occ, tags):
    parts, _ = occ.fuse([(3, tags[0])], [(3, t) for t in tags[1:]])
    assert len(parts) == 1, f"disconnected material after union: {parts}"
    return parts[0][1]


def _b_cut(occ, tag, cutters):
    parts, _ = occ.cut([(3, tag)], [(3, tool) for tool in cutters])
    assert len(parts) == 1, f"cut did not leave one solid: {parts}"
    return parts[0][1]


def build_5(occ):
    """Eye centers 110 mm apart, with a non-ruled, rotating elliptical section."""
    sections = []
    for s in np.linspace(0, 1, 9):
        twist = np.deg2rad(25 * s)
        edge = occ.addEllipse(
            110 * s, 8 * np.sin(2 * np.pi * s), 0,
            (22 - 10 * s) / 2, (16 - 9 * s) / 2,
            zAxis=[1, 0, 0], xAxis=[0, np.cos(twist), np.sin(twist)],
        )
        sections.append(edge)
    blade = occ.addThruSections([occ.addWire([e]) for e in sections],
                                makeSolid=True, makeRuled=False, maxDegree=3)
    occ.remove([(1, e) for e in sections], recursive=True)
    assert len(blade) == 1 and blade[0][0] == 3
    eyes = [(0, 24, 15, 16), (110, 13, 7, 7)]
    body = _b_fuse(occ, [blade[0][1]] + [
        occ.addCylinder(x, 0, -th / 2, 0, 0, th, ro) for x, ro, _, th in eyes
    ])
    bores = [occ.addCylinder(x, 0, -12, 0, 0, 24, ri) for x, _, ri, _ in eyes]
    # A round-ended R3 milling envelope gives each recess a real cylindrical floor
    # and spherical end walls. Both recesses open on the twisted exterior.
    pockets = []
    for x, y, z in ((26, 7.5, 6.5), (70, -7, -5)):
        pockets.append(_b_fuse(occ, [
            occ.addCylinder(x, y, z, 11, 0, 0, 3),
            occ.addSphere(x, y, z, 3), occ.addSphere(x + 11, y, z, 3),
        ]))
    body = _b_cut(occ, body, bores + pockets)
    occ.synchronize()
    import gmsh
    free = [s for s in gmsh.model.getEntities(0) if not len(gmsh.model.getAdjacencies(*s)[0])]
    occ.remove(free)
    return [(3, body)]


def _b_hex_prism(occ, x, y, z, height):
    radius = 13 / np.sqrt(3)
    angles = np.arange(6) * np.pi / 3
    verts = [(x + radius*np.cos(a), y + radius*np.sin(a), z) for a in angles]
    return _b_extrude(occ, verts, (0, 0, height))


def build_6(occ, shared=False):
    """The variant with shared topology sews only the nine parts' contact faces."""
    bed = occ.addBox(-50, -30, 12, 100, 60, 8)
    upright = occ.addBox(-4, -18, 20, 8, 36, 24)
    gusset = _b_extrude(occ, [(4, -2, 20), (27, -2, 20), (4, -2, 40)], (0, 4, 0))
    bracket = _b_fuse(occ, [bed, upright, gusset])
    plates = [occ.addBox(-50, -30, 0, 100, 60, 10),
              occ.addBox(-50, -30, 10, 100, 60, 2), bracket]
    parts = []
    for plate in plates:
        holes = [occ.addCylinder(x, y, -1, 0, 0, 25, 4.2) for x, y in BOLT_CENTERS]
        parts.append((3, _b_cut(occ, plate, holes)))
    for x, y in BOLT_CENTERS[2:]:
        outer = occ.addCylinder(x, y, 20, 0, 0, 2, 9)
        inner = occ.addCylinder(x, y, 19, 0, 0, 4, 4.2)
        parts.append((3, _b_cut(occ, outer, [inner])))
    for x, y in BOLT_CENTERS:
        seat = 22 if x > 0 else 20
        parts.append((3, _b_fuse(occ, [
            occ.addCylinder(x, y, 0, 0, 0, seat, 4),
            _b_hex_prism(occ, x, y, -6.5, 6.5),
            _b_hex_prism(occ, x, y, seat, 5.3),
        ])))
    if shared:
        parts, _ = occ.fragment(parts[:1], parts[1:])
    assert len(parts) == 9 and all(dim == 3 for dim, _ in parts)
    return list(parts)


def assembly_part_at(points):
    """Geometric labels for material centroids in the canonical frame."""
    x, y, z = np.moveaxis(np.asarray(points), -1, 0)
    label = np.select([z < 10, z < 12], ["base", "gasket"], default="bracket").astype("U12")
    for i, (bx, by) in enumerate(BOLT_CENTERS, 1):
        r = np.hypot(x - bx, y - by)
        seat = 22 if bx > 0 else 20
        if bx > 0:
            label[(r <= 9) & (z >= 20) & (z <= 22)] = f"washer_{i-2}"
        bolt = (r < 4.1) | ((r < 7.51) & ((z < 0) | (z >= seat)))
        label[bolt] = f"bolt_{i}"
    return label


def stations_2(case):
    """Strictly interior ray stations, including both individual washer bodies."""
    if case != 6:
        return {}
    # Irrational offsets keep grid rays off the mesh seed grid and bore seams.
    gx, gy = np.meshgrid(np.linspace(-24.371, 24.829, 10), np.linspace(-23.171, 23.463, 7))
    bottom = np.column_stack([gx.ravel(), gy.ravel(), np.full(gx.size, 10.)])
    probes = {"gasket": np.stack([bottom, bottom + (0, 0, 2)], axis=1)}
    angles = (np.arange(18) + 0.37) * 2 * np.pi / 18
    for i, (x, y) in enumerate(BOLT_CENTERS[2:], 1):
        a, r = np.meshgrid(angles, (5.15, 6.15, 7.15, 8.15))
        bottom = np.column_stack([(x + r * np.cos(a)).ravel(),
                                  (y + r * np.sin(a)).ravel(), np.full(a.size, 20.)])
        probes[f"washer_{i}"] = np.stack([bottom, bottom + (0, 0, 2)], axis=1)
    return probes


def build_7(occ, dirty=True):
    """A bored clevis with two 12 mm ears and a full-width mounting heel."""
    block = occ.addBox(-45, -30, 0, 90, 60, 35)
    slot = occ.addBox(-15, -18, -1, 61, 36, 37)
    bore = occ.addCylinder(25, -31, 17.5, 0, 62, 0, 11)
    body = _b_cut(occ, block, [slot, bore])
    if dirty:
        # At the ends of the internal slot, keep the real fillets off all pads.
        occ.synchronize()
        edges = []
        import gmsh
        for _, tag in gmsh.model.getEntities(1):
            x, y, z = occ.getCenterOfMass(1, tag)
            if abs(x + 15) < 1e-7 and abs(abs(y) - 18) < 1e-7 and abs(z - 17.5) < 1e-7:
                edges.append(tag)
        assert len(edges) == 2
        body = occ.fillet([body], edges, [0.10])[0][1]
        # A 60-micron recess preserves two 0.12 x 25 sliver floors through STEP.
        slivers = [occ.addBox(-33, y, 34.94, 0.12, 25, 1) for y in (-28, 3)]
        body = _b_cut(occ, body, slivers)
    return [(3, body)]


def build_8(occ, solid=False):
    """One midsurface with a 5 mm joggle across 16 mm and two joined T sections."""
    yz_min, yz_max = -60, 60
    profile = [(-100, 0), (32, 0), (48, 5), (100, 5)]
    if solid:
        # Intersect parallel normal offsets at the two folds to make true
        # 2.5 mm-thick mitered plate sections (vertical offset on the ramp differs).
        m = 5 / 16
        miter = 1.25 * (1 - np.sqrt(1 + m*m)) / m
        outline = [(x + (miter if x in (32, 48) else 0), yz_min, z + 1.25)
                   for x, z in profile]
        outline += [(x - (miter if x in (32, 48) else 0), yz_min, z - 1.25)
                    for x, z in reversed(profile)]
        plate = _b_extrude(occ, outline, (0, 120, 0))
        components = [plate]
        for x, z in ((-48, 0), (66, 5)):
            components.extend([occ.addBox(x - 1.25, yz_min, z, 2.5, 120, 12),
                               occ.addBox(x - 6, yz_min, z + 10.75, 12, 120, 2.5)])
        body = _b_fuse(occ, components)
        holes = [occ.addCylinder(x, y, -3, 0, 0, 12, r) for x, y, _, r in SHELL_HOLES]
        return [(3, _b_cut(occ, body, holes))]

    def strip(x0, z0, x1, z1):
        return _b_polygon(occ, [(x0, yz_min, z0), (x1, yz_min, z1),
                                (x1, yz_max, z1), (x0, yz_max, z0)])

    panels = [(2, strip(x0, z0, x1, z1)) for (x0, z0), (x1, z1)
              in zip(profile[:-1], profile[1:])]
    cutters = [(2, occ.addPlaneSurface([occ.addCurveLoop([occ.addCircle(x, y, z, r)])]))
               for x, y, z, r in SHELL_HOLES]
    panels, _ = occ.cut(panels, cutters)
    for x, z in ((-48, 0), (66, 5)):
        panels += [(2, strip(x, z, x, z + 12)), (2, strip(x - 6, z + 12, x + 6, z + 12))]
    joined, _ = occ.fragment(panels[:1], panels[1:])
    assert all(dim == 2 for dim, _ in joined)
    return list(joined)


def assembly_volumes():
    plate_area = 100*60 - 4*np.pi*4.2**2
    volumes = {"base": 10*plate_area, "gasket": 2*plate_area,
               "bracket": 8*plate_area + 8*36*24 + 0.5*23*20*4}
    for i in (1, 2):
        volumes[f"washer_{i}"] = 2*np.pi*(9**2 - 4.2**2)
    for i, (x, _) in enumerate(BOLT_CENTERS, 1):
        seat = 22 if x > 0 else 20
        head_area = np.sqrt(3) * 13**2 / 2
        volumes[f"bolt_{i}"] = np.pi * 4**2 * seat + head_area * (6.5 + 5.3)
    return volumes


def audit_cad_5_8(case, transform, *, dirty=True, solid=False, shared=False):
    """Check the currently reopened CAD's measures and trim-aware physical probes."""
    import gmsh
    model = gmsh.model
    occ = model.occ
    faces = model.getEntities(2)
    volumes = model.getEntities(3)
    dimension = 2 if case == 8 and not solid else 3
    assert all(len(model.getAdjacencies(*s)[0]) for d in range(dimension)
               for s in model.getEntities(d)), "stray construction geometry in STEP"

    def on_entity(dim, p, kind=None):
        world = transform(np.array(p, dtype=float))
        for _, tag in model.getEntities(dim):
            if kind and model.getType(dim, tag) != kind:
                continue
            xyz, uv = model.getClosestPoint(dim, tag, world)
            if np.linalg.norm(xyz-world) <= 2e-5 and model.isInside(dim, tag, uv, True):
                return tag
        raise AssertionError(f"Case {case} has no {kind or ''} trimmed {dim}D boundary at {p}")

    def bore(center, direction, radius, axial):
        center = np.array(center)
        axis = np.eye(3)[direction]
        u, v = np.roll(axis, 1), np.roll(axis, 2)
        for offset in axial:
            for a in (0.37, 1.71, 3.53, 5.31):
                on_entity(2, center + offset*axis + radius*(u*np.cos(a) + v*np.sin(a)), "Cylinder")

    actual = [occ.getMass(*s) for s in volumes]
    if case == 5:
        # Frozen mass of the analytical primitive booleans and interpolating loft,
        # independently measured on reimport at the fixed OCC/Gmsh revision.
        np.testing.assert_allclose(actual, [31063.59558257], rtol=2e-6)
        bore((0, 0, 0), 2, 15, (-7, 7))
        bore((110, 0, 0), 2, 7, (-3, 3))
        on_entity(2, (-24, 0, 0), "Cylinder")
        on_entity(2, (123, 0, 0), "Cylinder")
        for s in (.25, .5, .75):
            a = np.deg2rad(25*s)
            major = np.array([0., np.cos(a), np.sin(a)]) * (22 - 10*s)/2
            minor = np.array([0., -np.sin(a), np.cos(a)]) * (16 - 9*s)/2
            center = np.array([110*s, 8*np.sin(2*np.pi*s), 0])
            for offset in (major, -major):
                on_entity(2, center + offset, "BSpline surface")
            if s == .5:
                for offset in (minor, -minor):
                    on_entity(2, center + offset, "BSpline surface")
        on_entity(2, (31, 7.5, 3.5), "Cylinder")
        on_entity(2, (75, -7, -2), "Cylinder")
    elif case == 6:
        np.testing.assert_allclose(sorted(actual), sorted(assembly_volumes().values()), rtol=2e-8)
        # A STEP assembly reopens as separate closed shells. Count geometrically
        # matching contact footprints across parts independently of OCC tag reuse.
        planes = [(*occ.getCenterOfMass(*s), occ.getMass(*s)) for s in faces
                  if model.getType(*s) == "Plane"]
        pairs = sum(np.linalg.norm(np.asarray(a)-b) < 2e-6
                    for i, a in enumerate(planes) for b in planes[i+1:])
        assert pairs == (12 if shared else 2), f"{pairs} coincident contact footprints"
        for x, y in BOLT_CENTERS:
            bore((x, y, 0), 2, 4, (4., 11., 15.))
            bore((x, y, 0), 2, 4.2, (4., 11., 15.))
            on_entity(2, (x, y, -6.5), "Plane")
            on_entity(2, (x, y+6.5, -2), "Plane")
            on_entity(2, (x, y+6.5, 24), "Plane")
            if x > 0:
                bore((x, y, 21), 2, 9, (0.,))
                bore((x, y, 21), 2, 4.2, (0.,))
        on_entity(2, (0, 7, 44), "Plane")
        on_entity(2, (15.5, 0, 30), "Plane")
        for chords in stations_2(6).values():
            for ends in chords[::8]:
                for p in ends:
                    on_entity(2, p, "Plane")
    elif case == 7:
        volume = (90*60 - 60*36)*35 - np.pi*11**2*24
        if dirty:
            volume += 2*.1**2*(1-np.pi/4)*35 - 2*.12*25*.06
        np.testing.assert_allclose(actual, [volume], rtol=1e-9)
        bore((25, 0, 17.5), 1, 11, (-29, -19, 19, 29))
        for x, y, area in ((-45, 0, 2100), (45, -24, 420), (45, 24, 420)):
            face = on_entity(2, (x, y, 17.5), "Plane")
            np.testing.assert_allclose(occ.getMass(2, face), area, rtol=2e-10)
        if dirty:
            for y in (-28, 3):
                face = on_entity(2, (-32.94, y+12.5, 34.94), "Plane")
                np.testing.assert_allclose(occ.getMass(2, face), .12*25, rtol=2e-7)
            for sign in (-1, 1):
                x = -14.9 - .1/np.sqrt(2)
                y = sign * (17.9 + .1/np.sqrt(2))
                on_entity(2, (x, y, 15), "Cylinder")
    elif case == 8:
        hole_area = np.pi*(20**2 + 4*5**2)
        area = 120*(184 + np.hypot(16, 5) + 2*(12+12)) - hole_area
        if solid:
            np.testing.assert_allclose(actual, [2.5*area - 2*120*2.5**2], rtol=1e-8)
        else:
            assert not volumes and len(faces) == 11
            np.testing.assert_allclose(sum(occ.getMass(*s) for s in faces), area, rtol=1e-9)
        for x, y, z, r in SHELL_HOLES:
            if solid:
                bore((x, y, z), 2, r, (-.8, .8))
            else:
                for a in (.37, 1.71, 3.53, 5.31):
                    edge = on_entity(1, (x+r*np.cos(a), y+r*np.sin(a), z), "Circle")
                    np.testing.assert_allclose(occ.getMass(1, edge), 2*np.pi*r, rtol=1e-9)
        if not solid:
            on_entity(2, (40, 0, 2.5), "Plane")
            for x, z in ((-48, 0), (66, 5)):
                on_entity(2, (x, 5, z+6), "Plane")
                on_entity(2, (x+4, 5, z+12), "Plane")
    else:
        raise ValueError(case)


# --- Solid integration and quality ---


_SOLID_KIND = {4: (4, 1), 5: (8, 1), 6: (6, 1),
               11: (4, 2), 17: (8, 2), 18: (6, 2)}
_CORNER_TRIPLETS = {
    4: ((0, 1, 2, 3), (1, 0, 3, 2), (2, 0, 1, 3), (3, 0, 2, 1)),
    6: ((0, 1, 2, 3), (1, 2, 0, 4), (2, 0, 1, 5),
        (3, 5, 4, 0), (4, 3, 5, 1), (5, 4, 3, 2)),
    8: ((0, 1, 3, 4), (1, 2, 0, 5), (2, 3, 1, 6), (3, 0, 2, 7),
        (4, 7, 5, 0), (5, 4, 6, 1), (6, 5, 7, 2), (7, 6, 4, 3)),
}


def _q_basis_gradient(ncorners, order, reference_nodes, points):
    """Cardinal interpolation on Pk(tet), serendipity brick or prism nodes.

    Read just the reference node coordinates from the file SDK. The polynomial
    space, gradients, integration rules and physical Jacobians belong to the
    referee. This also checks the SDK node order for every midside degree of freedom.
    """
    from itertools import product

    exponents = []
    for power in product(range(order + 1), repeat=3):
        i, j, k = power
        if ncorners == 4:
            keep = i + j + k <= order
        elif ncorners == 6:
            keep = i + j <= order and (k < 2 or i + j <= 1)
        else:
            keep = sum(v for v in power if v > 1) <= order
        if keep:
            exponents.append(power)
    powers = np.asarray(exponents)
    assert len(powers) == len(reference_nodes)
    vandermonde = (reference_nodes[:, None, :] ** powers).prod(axis=2)
    inverse = np.linalg.inv(vandermonde)
    derivatives = []
    for axis in range(3):
        reduced = powers.copy()
        reduced[:, axis] = np.maximum(0, reduced[:, axis] - 1)
        monomials = (points[:, None, :] ** reduced).prod(axis=2)
        derivatives.append((monomials * powers[:, axis]) @ inverse)
    return np.stack(derivatives, axis=-1)


def _q_rule(corners, *, native):
    """All weights are positive. Duffy integration is exact for curved volumes.

    The four native tet points alone do not integrate a general cubic Tet10
    determinant exactly. Reuse the 27-point brick rule for volume; integrate
    curved prisms and tets using additional Duffy points for the closure gate.
    """
    from itertools import product

    line, lw = np.polynomial.legendre.leggauss(3)
    if corners == 8:
        return np.array(list(product(line, repeat=3))), np.array(
            [a * b * c for a, b, c in product(lw, repeat=3)])
    if native and corners == 4:
        a, b = (5 + 3 * np.sqrt(5)) / 20, (5 - np.sqrt(5)) / 20
        return np.array([[b, b, b], [a, b, b], [b, a, b], [b, b, a]]), np.full(4, 1 / 24)
    if native:
        triangle = [(1/6, 1/6), (2/3, 1/6), (1/6, 2/3)]
        return np.array([(x, y, z) for x, y in triangle for z in line]), np.tile(lw / 6, 3)
    x, w = np.polynomial.legendre.leggauss(4)
    unit, weight = (x + 1) / 2, w / 2
    points, weights = [], []
    for i, j, k in product(range(4), repeat=3):
        u, v, t = unit[[i, j, k]]
        if corners == 4:
            points.append((u, (1-u)*v, (1-u)*(1-v)*t))
            weights.append(weight[i]*weight[j]*weight[k]*(1-u)**2*(1-v))
        else:
            points.append((u, (1-u)*v, x[k]))
            weights.append(weight[i]*weight[j]*w[k]*(1-u))
    return np.asarray(points), np.asarray(weights)


def _q_determinants(xyz, gradient):
    # Translation cancellation matters for small cells far from the origin.
    relative = xyz - xyz[:, :1]
    jac = np.einsum("cnd,gnr->cgdr", relative, gradient, optimize=True)
    det = np.linalg.det(jac)
    assert np.isfinite(det).all() and np.all(det > 0), ("Gauss determinant", det.min())
    return det


def solid_measures(gmsh, mesh):
    """Independent per-element signed integrated volumes, in mesh block order."""
    measures = []
    for block in mesh.blocks:
        corners, order = _SOLID_KIND[block.kind]
        ref = gmsh.model.mesh.getElementProperties(block.kind)[4].reshape(-1, 3)
        native, _ = _q_rule(corners, native=True)
        points, weights = _q_rule(corners, native=False)
        if order == 1 and corners != 8:
            points, weights = _q_rule(corners, native=True)
        gradient = _q_basis_gradient(corners, order, ref, points)
        at_native = _q_basis_gradient(corners, order, ref, native)
        for start in range(0, len(block.tags), 2048):
            xyz = mesh.xyz[block.conn[start:start + 2048]]
            determinant = _q_determinants(xyz, gradient)
            if order == 2:
                d = determinant if corners == 8 else _q_determinants(xyz, at_native)
                ratio = (d.min(axis=1) / d.max(axis=1)).min()
                assert ratio >= 0.15, ("native Gauss determinant ratio", block.kind, ratio)
            measures.append(determinant @ weights)
    assert measures
    return np.concatenate(measures)


def _q_unit(v):
    length = np.linalg.norm(v, axis=-1, keepdims=True)
    assert np.isfinite(length).all() and (length > 0).all(), "zero or invalid edge/normal"
    return v / length


def _q_angles(u, v):
    return np.degrees(np.arccos(np.clip(np.sum(u*v, axis=-1), -1., 1.)))


def _q_metrics(p, corners):
    """Primary-node chord metrics; Verdict normalized scaled Jacobian.

    VTK/Verdict V_TetMetric, V_WedgeMetric and V_HexMetric use ideal-simplex
    factors for tet/prism and evaluate the brick center as well as its corners.
    The separate full-map determinant audit covers quadratic edge curvature.
    """
    triples = []
    for c, i, j, k in _CORNER_TRIPLETS[corners]:
        a, b, d = (_q_unit(p[:, n] - p[:, c]) for n in (i, j, k))
        triples.append((np.cross(a, b) * d).sum(axis=1))
    raw = np.min(triples, axis=0)
    if corners == 8:
        a = _q_unit((p[:, [1, 2, 5, 6]] - p[:, [0, 3, 4, 7]]).sum(axis=1))
        b = _q_unit((p[:, [3, 2, 7, 6]] - p[:, [0, 1, 4, 5]]).sum(axis=1))
        d = _q_unit((p[:, 4:8] - p[:, :4]).sum(axis=1))
        norm = np.minimum(raw, (np.cross(a, b)*d).sum(axis=1))
    else:
        norm = raw * (np.sqrt(2) if corners == 4 else 2/np.sqrt(3))
    faces = FACE_CORNERS[corners]
    normals, lengths = [], []
    skew = np.zeros(len(p))
    for face in faces:
        pts = p[:, face]
        sides = np.roll(pts, -1, axis=1) - pts
        unit = _q_unit(sides)
        lengths.append(np.linalg.norm(sides, axis=2))
        ideal = 180 - 360/len(face)
        angles = _q_angles(unit, -np.roll(unit, 1, axis=1))
        skew = np.maximum(skew, np.maximum((angles-ideal)/(180-ideal), (ideal-angles)/ideal).max(axis=1))
        normals.append(_q_unit(np.cross(pts[:, 1]-pts[:, -1], pts[:, 2]-pts[:, 0])))
    edges = np.hstack(lengths)
    aspect = edges.max(axis=1) / edges.min(axis=1)
    angles = [180 - _q_angles(normals[i], normals[j])
              for j, face in enumerate(faces) for i in range(j) if len(set(face) & set(faces[i])) == 2]
    return raw, norm, aspect, np.min(angles, axis=0), skew


def _q_components(size, pairs):
    """Connected components with arbitrary-order, zero-based face neighbors."""
    parent = np.arange(size)
    while len(pairs):
        a, b = parent[pairs].T
        different = a != b
        if not different.any():
            break
        high = np.maximum(a[different], b[different])
        low = np.minimum(a[different], b[different])
        np.minimum.at(parent, high, low)
        while np.any(parent != parent[parent]):
            parent = parent[parent]
        pairs = pairs[different]
    return parent


def _q_project(gmsh, dim, tag, point):
    closest, _ = gmsh.model.getClosestPoint(dim, tag, point)
    return np.asarray(closest).reshape(3)


def _q_on_trim(gmsh, dim, tag, pt, tol, trims):
    """Include the closure of a face/curve in a tolerance-aware trim check.

    Orthogonal projection of a STEP seam node onto either trimmed surface
    can land just outside the p-curve. In that case check the actual bounded
    trim curve (and its vertices) in physical millimetres.
    """
    if gmsh.model.isInside(dim, tag, pt):
        return True
    if dim == 1:
        ends = gmsh.model.getBoundary([(dim, tag)], oriented=False)
        return any(np.linalg.norm(pt - gmsh.model.getValue(0, v, [])) <= tol for _, v in ends)
    for curve in trims[tag]:
        foot = _q_project(gmsh, 1, curve, pt)
        if np.linalg.norm(foot-pt) <= tol and _q_on_trim(gmsh, 1, curve, foot, tol, trims):
            return True
    return False


def _q_curvature(gmsh, mesh, h, case, transformed=False):
    """Identify carriers from boundary *corners* on the reopened, original CAD.

    A shared CAD trim curve takes precedence over either adjacent surface.
    Test normal sagitta along the OCC projection direction, so moving a middle
    node sideways cannot imitate curvature. Unpaired interior ties are checked
    by the interface referee. No MSH entity IDs are assumed to match STEP IDs.
    """
    boundary = boundary_faces(mesh)
    exterior, _ = _external_faces(gmsh, mesh, boundary, h, case, transformed)
    required = {tuple(sorted(face[:width // 2])) for width, faces in exterior.items() for face in faces}
    mesh_name = gmsh.model.getCurrent()
    tol = max(2e-6, 1e-6*h)
    gmsh.model.setCurrent("cad")
    try:
        surfaces = {s: np.reshape(gmsh.model.getBoundingBox(2, s), (2, 3))
                    for _, s in gmsh.model.getEntities(2)}
        # OCC represents sphere poles by zero-length edges with no 3D curve.
        trims = {s: {abs(t) for _, t in gmsh.model.getBoundary([(2, s)], oriented=False)
                     if gmsh.model.occ.getMass(1, abs(t)) > 1e-12}
                 for s in surfaces}
        edges = {}
        for width, rows in boundary.items():
            if not len(rows):
                continue
            assert width in (6, 8), ("missing quadratic boundary roles", width)
            n = width // 2
            for row in rows:
                corners = mesh.xyz[row[:n]]
                hosts = set()
                for tag, (lo, hi) in surfaces.items():
                    if np.any(corners < lo-tol) or np.any(corners > hi+tol):
                        continue
                    foot, _ = gmsh.model.getClosestPoint(2, tag, corners.ravel())
                    foot = np.asarray(foot).reshape(n, 3)
                    if np.max(np.linalg.norm(corners-foot, axis=1)) > tol:
                        continue
                    if gmsh.model.isInside(2, tag, foot.ravel()) == n or all(
                            _q_on_trim(gmsh, 2, tag, pt, tol, trims) for pt in foot):
                        hosts.add(tag)
                if tuple(sorted(row[:n])) in required:
                    assert hosts, ("exterior quadratic face has no original CAD carrier", row[:n])
                for i in range(n):
                    if hosts:
                        a, b = sorted((int(row[i]), int(row[(i+1) % n])))
                        key = (a, b, int(row[n+i]))
                        edges.setdefault(key, []).append(hosts)
        assert edges, "no quadratic boundary edge is supported by the original CAD"
        curved = 0
        curved_nurbs = 0
        for (a, b, mid), face_hosts in edges.items():
            p, q, pm = mesh.xyz[[a, b, mid]]
            chord = (p+q)/2
            # Geometrically coincident CAD faces in multi-part models may have
            # distinct tags. Demand a matching carrier on each incident face.
            carriers = []
            for hosts in face_hosts:
                best = min(hosts, key=lambda t: np.linalg.norm(pm-_q_project(gmsh, 2, t, pm)))
                carriers.append((2, best))
            unique = set(carriers)
            if len(unique) > 1:
                curves = set.intersection(*(trims[t] for _, t in unique))
                candidates = [t for t in curves
                              if max(np.linalg.norm(pt-_q_project(gmsh, 1, t, pt)) for pt in (p, q)) <= tol]
                if candidates:
                    tag = min(candidates, key=lambda t: np.linalg.norm(chord-_q_project(gmsh, 1, t, chord)))
                    unique.add((1, tag))
            for dim, tag in unique:
                projected = _q_project(gmsh, dim, tag, pm)
                assert np.linalg.norm(projected-pm) <= tol, ("off-CAD midside", a, b, mid, dim, tag)
                assert _q_on_trim(gmsh, dim, tag, projected, tol, trims), ("outside trimmed CAD", mid, tag)
                sag_vector = _q_project(gmsh, dim, tag, chord)-chord
                sag = np.linalg.norm(sag_vector)
                if sag > 4*tol:
                    assert np.dot(pm-chord, sag_vector)/sag >= 0.5*sag, ("flattened midside", mid, sag)
                    curved += 1
                    if dim == 2 and gmsh.model.getType(2, tag) in ("BSpline surface", "Bezier surface"):
                        curved_nurbs += 1
        assert curved > 0, "no measurable curved midside"
        if case == 5:
            assert curved_nurbs > 0, "no measured cambered loft curvature"
    finally:
        gmsh.model.setCurrent(mesh_name)


def _q_parts(mesh, case, centers, volume):
    if case != 6:
        return np.full(len(volume), "part")
    # A chordal corner centroid within a discretized bore can be on the
    # other side of the exact trim. Identify each physical group by its
    # material volume vote. The independent CAD coverage audit also checks
    # all physical groups against each individual original solid.
    assert all(len(b.physical) == 1 for b in mesh.blocks), "each assembly cell needs one physical owner"
    groups = np.concatenate([np.full(len(b.tags), b.physical[0]) for b in mesh.blocks])
    assert len(np.unique(groups)) == 9, "expected nine physical solids"
    labels = assembly_part_at(centers)
    part = np.empty(len(groups), dtype="U12")
    for gid in np.unique(groups):
        take = groups == gid
        names, index = np.unique(labels[take], return_inverse=True)
        votes = np.bincount(index, weights=volume[take])
        winner = votes.argmax()
        assert votes[winner] > votes.sum()/2, ("ambiguous physical owner", int(gid), names, votes)
        part[take] = names[winner]
    assert set(part) == {"base", "bracket", "gasket", "washer_1", "washer_2",
                         "bolt_1", "bolt_2", "bolt_3", "bolt_4"}
    return part


def _q_bulk_regions(case, p, part, h):
    """Canonical material bands, selected by true CAD thickness > 2.2*h.

    All cells in each band are eligible, even those on the exterior or on a
    synthetic zone boundary. Envelopes below are intersected with the actual
    mesh center coordinates in material; openings carry no material volume.
    """
    x, y, z = p.T
    bands = []
    if case == 1:
        bands.extend([("foot", 10., z < 10), ("web", 10., (x <= 16) & (z >= 10)),
                      ("boss annulus", 6., (x >= 16) & (z > 43))])
        for lo in (-20., 12.):
            bands.append((f"gusset at {lo}", 8., (x > 16) & (z > 11) & (z < 43)
                          & (y >= lo) & (y <= lo+8)))
    elif case == 2:
        bands.extend([("first flange", 10., y < -15), ("second flange", 10., x < -15),
                      ("pipe wall", 4., (x > 0) & (y > 0))])
    elif case == 3:
        bands.extend([("lower shoulder", 12., (z < 12) & (x < 0)),
                      ("thick side of barrel", 15., (z > 12) & (z < 40) & (x < -17)),
                      ("upper barrel", 9., (z > 40) & (z < 50) & (x < 0))])
    elif case == 4:
        radial = np.hypot(x, y)
        bands.extend([("floor", 2.5, z < 2.5), ("central boss", 4., (z > 17) & (radial < 9)),
                      ("peripheral flange", 4., (z > 28) & ((abs(x)>48) | (abs(y)>28))),
                      ("side skin", 2.5, (z > 6) & (z < 27) & ((abs(x)>45.5) | (abs(y)>25.5))),
                      ("center ribs", 2., (z > 4) & (z < 16) & (radial > 10) &
                       ((abs(x) < 1) | (abs(y) < 1)))])
    elif case == 5:
        bands.extend([("large eye", 9., np.hypot(x, y) < 24),
                      ("small eye", 6., np.hypot(x-110, y) < 13),
                      ("central blade", 10., (x > 40) & (x < 60))])
    elif case == 6:
        for name in ("base", "bracket", "gasket", "washer_1", "washer_2"):
            thickness = {"base": 10., "bracket": 8.}.get(name, 2.)
            zone = part == name
            if name == "bracket":
                zone = zone & (z <= 20)
            bands.append((name, thickness, zone))
        for i in range(1, 5):
            bolt = part == f"bolt_{i}"
            seat = 20 if i <= 2 else 22
            bands.extend([(f"shank {i}", 8., bolt & (z > 0) & (z < seat)),
                          (f"head {i}", 5.3, bolt & (z >= seat)),
                          (f"nut {i}", 6.5, bolt & (z <= 0))])
    elif case == 7:
        bands.append(("mounting heel", 30., x < -15))
        for sign in (-1, 1):
            bands.append((f"ear {sign}", 12., (x > -15) & (sign*y > 18)))
    return [(name, mask) for name, thickness, mask in bands if thickness > 2.2*h]


def _q_layer_cells(gmsh, mesh, high_aspect, h, adjacency=None):
    """Trace short through-thickness directions across whole faces to real CAD.

    A long needle pointing *into* a wall can have one short end on the wall.
    It is eligible only if the layer depth normal to the outer face is the
    short dimension, including every layer traced on the way to that face.
    """
    eligible = np.zeros(len(high_aspect), dtype=bool)
    if not high_aspect.any():
        return eligible
    pairs = face_adjacency(mesh) if adjacency is None else adjacency
    source = np.r_[pairs[:, 0], pairs[:, 1]]
    neighbors = np.r_[pairs[:, 1], pairs[:, 0]][np.argsort(source, kind="stable")]
    offsets = np.r_[0, np.cumsum(np.bincount(source, minlength=len(eligible)))]
    bounds = np.r_[0, np.cumsum([len(b.conn) for b in mesh.blocks])]
    tol = max(2e-6, 1e-6*h)

    def cell_nodes(cell):
        i = np.searchsorted(bounds, cell, side="right") - 1
        block = mesh.blocks[i]
        count, _ = _SOLID_KIND[block.kind]
        return block.conn[cell-bounds[i], :count]

    def trace(cell, face):
        trail = set()
        while True:
            key = (int(cell), tuple(sorted(face)))
            if key in cache or key in trail:
                result = cache.get(key, False)
                break
            trail.add(key)
            nodes = cell_nodes(cell)
            p = mesh.xyz[face]
            normal = _q_unit(np.cross(p[1]-p[-1], p[2]-p[0]))
            depth = np.ptp((mesh.xyz[nodes]-p[0]) @ normal)
            edges = np.linalg.norm(np.roll(p, -1, axis=0)-p, axis=1)
            if depth > edges.min() + tol:
                result = False
                break
            for tag, (lo, hi) in faces.items():
                if (p < lo-tol).any() or (p > hi+tol).any():
                    continue
                foot, _ = gmsh.model.getClosestPoint(2, tag, p.ravel())
                distances = np.linalg.norm(np.asarray(foot).reshape(-1, 3)-p, axis=1)
                if distances.max() <= tol and gmsh.model.isInside(2, tag, foot) == len(face):
                    result = True
                    break
            else:
                # Walk only through the opposite face of the next swept cell.
                # There is no opposite quad face across a prism side.
                for other in neighbors[offsets[cell]:offsets[cell+1]]:
                    adjacent = cell_nodes(other)
                    if len(adjacent) == 4 or not np.isin(face, adjacent).all():
                        continue
                    opposite = [adjacent[list(c)] for c in FACE_CORNERS[len(adjacent)]
                                if len(c) == len(face) and not np.isin(adjacent[list(c)], face).any()]
                    if len(opposite) == 1:
                        cell, face = other, opposite[0]
                        break
                else:
                    result = False
                    break
                continue
            break
        for key in trail:
            cache[key] = result
        return result

    previous = gmsh.model.getCurrent()
    gmsh.model.setCurrent("cad")
    try:
        faces = {tag: np.reshape(gmsh.model.getBoundingBox(2, tag), (2, 3))
                 for _, tag in gmsh.model.getEntities(2)}
        cache = {}
        for i in np.flatnonzero(high_aspect):
            nodes = cell_nodes(i)
            eligible[i] = any(trace(i, nodes[list(c)]) for c in FACE_CORNERS[len(nodes)])
    finally:
        gmsh.model.setCurrent(previous)
    return eligible


def audit_solid_quality(gmsh, mesh, case, h, order, solver_target, transformed, *, adjacency=None):
    """Recompute release metrics from cell coordinates and original CAD."""
    assert mesh.blocks and all(b.kind in _SOLID_KIND for b in mesh.blocks), "unsupported solid/pyramid"
    assert all(_SOLID_KIND[b.kind][1] == order for b in mesh.blocks), "mixed/incorrect order"
    if solver_target == "opencourant":
        assert all(b.kind not in (6, 18) for b in mesh.blocks), "OpenCourant wedge"
    volume = solid_measures(gmsh, mesh)
    samples, element_corners, entities, centers = [], [], [], []
    for block in mesh.blocks:
        corners, _ = _SOLID_KIND[block.kind]
        bezier = gmsh.model.mesh.getElementQualities(block.tags, "minDetJac")
        assert (np.shape(bezier) == (len(block.tags),)
                and np.isfinite(bezier).all() and np.all(np.asarray(bezier) > 0)), (
            "Bernstein minDetJac", block.kind, np.min(bezier))
        for start in range(0, len(block.tags), 4096):
            pts = mesh.xyz[block.conn[start:start+4096, :corners]]
            samples.append(_q_metrics(pts, corners))
            local = inverse_transform(pts) if transformed else pts
            centers.append(local.mean(axis=1))
            if case == 2 and corners != 8:
                # Reject a non-hex that enters the sweep, even when its
                # centroid lies outside one of the two tangent planes.
                interior = elbow_mask(local) & (local[..., :2] > 1e-7).all(axis=2)
                assert not np.any(interior), "non-hex cell penetrates the elbow body"
        element_corners.append(np.full(len(block.tags), corners))
        entities.append(np.full(len(block.tags), block.entity))
    centers = np.concatenate(centers)
    family = np.concatenate(element_corners)
    entity = np.concatenate(entities)
    raw, norm, ar, angle, skew = (np.concatenate(columns) for columns in zip(*samples))
    assert np.isfinite(np.stack([raw, norm, ar, angle, skew])).all()
    raw_mean = float(np.average(raw, weights=volume))
    norm_mean = float(np.average(norm, weights=volume))
    raw_p01 = float(np.quantile(raw, .01))
    assert raw.min() >= .20 and raw_p01 >= .40, ("raw quality lower tail", raw.min(), raw_p01)
    assert raw_mean >= .70, ("volume-weighted raw quality", raw_mean,
                             "Case 5 diagnostic >=0.65" if case == 5 and raw_mean >= .65 else "")
    assert norm_mean >= .75, ("volume-weighted Verdict quality", norm_mean)
    assert skew.max() <= .85, ("equiangular skew", skew.max())
    hw = family != 4
    assert np.all(angle >= np.where(hw, 25., 10.)), ("minimum interior dihedral", angle.min())
    elongated = ar > 10.
    assert np.all(~elongated | (hw & (raw >= .25) & (ar <= 20.))), ("edge aspect ratio", ar.max())
    assert np.all(~elongated | _q_layer_cells(gmsh, mesh, elongated, h, adjacency)), (
        "elongated cell outside CAD skin layers")
    part = _q_parts(mesh, case, centers, volume)
    pairs = face_adjacency(mesh) if adjacency is None else np.asarray(adjacency)
    if (family == 6).any():
        # A shared whole quadrilateral provides a continuous swept block.
        # Triangular wedge caps can terminate on residual tetrahedra.
        pairs = quad_face_adjacency(mesh)
    same_part = pairs[part[pairs[:, 0]] == part[pairs[:, 1]]]
    hexes = family == 8
    for region, mask in _q_bulk_regions(case, centers, part, h):
        bulk_hex = mask & hexes
        assert np.any(bulk_hex), ("no bulk hex in a thick CAD region", region)
        median = np.median(volume[bulk_hex])
        assert median >= .12*h**3, ("miniaturized bulk hex", region, median, h)
    hw_pairs = same_part[hw[same_part].all(axis=1)]
    hw_groups = _q_components(len(volume), hw_pairs)
    hp = hw_pairs[hexes[hw_pairs].all(axis=1)]
    hp = hp[entity[hp[:, 0]] == entity[hp[:, 1]]]
    hex_groups = _q_components(len(volume), hp)
    # Partition once. Repeatedly scanning every cell for every isolated hex
    # would make a deliberately fragmented candidate quadratic to reject.
    ids = np.flatnonzero(hexes)
    if len(ids):
        ids = ids[np.argsort(hex_groups[ids], kind="stable")]
        for block_ids in np.split(ids, np.flatnonzero(np.diff(hex_groups[ids]))+1):
            local_quality = raw[block_ids]
            assert local_quality.mean() >= .80 and np.median(local_quality) >= .85, (
                "hex block arithmetic mean and median", float(local_quality.mean()), float(np.median(local_quality)))
    thresholds = {1: (.65, .45), 2: (.80, .65), 3: (.60, .40),
                  4: (.65, .45), 5: (.50, 0.), 7: (.60, 0.)}
    fractions = {}
    for name in np.unique(part):
        mask = part == name
        local_hw = mask & hw
        assert local_hw.any(), ("part has no HW cells", name)
        # Bincount accumulates disjoint components without element-count weighting.
        hw_volumes = np.bincount(hw_groups[local_hw], weights=volume[local_hw])
        ratio = hw_volumes.max()/hw_volumes.sum()
        assert ratio >= .65, ("largest HW component / total HW volume", name, ratio)
        total = volume[mask].sum()
        hw_fraction, hex_fraction = volume[local_hw].sum()/total, volume[mask & hexes].sum()/total
        if case == 6 and (name == "gasket" or name.startswith("washer")):
            limits = (1., 1.)
            assert hexes[mask].all(), ("non-hex in thin part", name)
        elif case == 6:
            limits = (.85, .70) if name.startswith("bolt") else (.60, 0.)
        else:
            limits = thresholds[case]
        assert hw_fraction >= limits[0] and hex_fraction >= limits[1], (
            "volume fractions f_HW and f_H", name, hw_fraction, hex_fraction, limits)
        fractions[str(name)] = {"f_HW": float(hw_fraction), "f_H": float(hex_fraction),
                                "largest_hw_component": float(ratio)}
    if case == 2:
        in_body = elbow_mask(centers)
        assert in_body.any() and np.all(hexes[in_body]), "elbow body must be 100% hex"
    if order == 2:
        _q_curvature(gmsh, mesh, h, case, transformed)
    family_fraction = {name: float(volume[family == corners].sum() / volume.sum())
                       for name, corners in (("Hex", 8), ("Wedge", 6), ("Tet", 4))}
    return {"volume": float(volume.sum()), "family_fraction": family_fraction,
            "q_min": float(raw.min()), "q_p01": raw_p01,
            "q_raw_mean": raw_mean, "q_norm_mean": norm_mean, "parts": fractions}


def quality_controls():
    """Exercise every approved native map, including a fold missed by Gauss points."""
    import pytest

    with _sdk() as gmsh:
        for kind, (corners, order) in _SOLID_KIND.items():
            properties = gmsh.model.mesh.getElementProperties(kind)
            ref = properties[4].reshape(-1, 3)
            gmsh.model.add(f"control-{kind}")
            gmsh.model.addDiscreteEntity(3, 1)
            tags = np.arange(1, len(ref)+1)
            gmsh.model.mesh.addNodes(3, 1, tags, ref.ravel())
            gmsh.model.mesh.addElementsByType(1, kind, [1], tags)
            mesh = read_mesh(gmsh)
            expected = {4: 1/6, 6: 1., 8: 8.}[corners]
            np.testing.assert_allclose(solid_measures(gmsh, mesh), expected, rtol=1e-13)
            raw, norm, *_ = _q_metrics(mesh.xyz[mesh.blocks[0].conn[:, :corners]], corners)
            np.testing.assert_allclose(raw, {4: .5, 6: 1/np.sqrt(2), 8: 1.}[corners])
            np.testing.assert_allclose(norm, {4: 1/np.sqrt(2), 6: np.sqrt(2/3), 8: 1.}[corners])
            reflected = Mesh(mesh.xyz * [-1, 1, 1], mesh.node_tags, mesh.blocks)
            with pytest.raises(AssertionError, match="Gauss determinant"):
                solid_measures(gmsh, reflected)
            if order == 2:
                # The SDK's independent full-map seventh-degree rule is only
                # used to test the test, never to supply the production score.
                distorted = ref.copy()
                rng = np.random.default_rng(284)
                distorted[corners:] += rng.uniform(-.02, .02, distorted[corners:].shape)
                for idx in range(corners, len(ref)):
                    gmsh.model.mesh.setNode(idx+1, distorted[idx], [])
                points, weights = gmsh.model.mesh.getIntegrationPoints(kind, "Gauss7")
                _, determinants, _ = gmsh.model.mesh.getJacobians(kind, points, 1)
                np.testing.assert_allclose(solid_measures(gmsh, read_mesh(gmsh)),
                                           determinants @ weights, rtol=1e-10)
            if kind == 11:
                folded = ref.copy()
                folded[4, 0] = .24
                for idx, xyz in enumerate(folded, 1):
                    gmsh.model.mesh.setNode(idx, xyz, [])
                current = read_mesh(gmsh)
                # J is negative at the vertex but positive at all four native
                # samples. A Gauss-only implementation would miss this fold.
                at, _ = _q_rule(4, native=True)
                grad = _q_basis_gradient(4, 2, ref, at)
                assert (_q_determinants(folded[None], grad) > 0).all()
                with pytest.raises(AssertionError, match="Bernstein"):
                    audit_solid_quality(gmsh, current, 5, 4, 2, "calculix", False)
        pairs = np.array([[2, 3], [0, 1], [1, 2], [5, 6]])
        np.testing.assert_array_equal(_q_components(8, pairs), [0, 0, 0, 0, 4, 5, 5, 7])

        gmsh.model.add("cad")
        gmsh.model.occ.addCylinder(0, 0, 0, 0, 0, 3, 2)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMax", .70)
        gmsh.model.mesh.generate(3)
        gmsh.model.mesh.setOrder(2)
        mesh = read_mesh(gmsh)
        _q_curvature(gmsh, mesh, .70, 2)
        straight = mesh.xyz.copy()
        for block in mesh.blocks:
            ref = gmsh.model.mesh.getElementProperties(block.kind)[4].reshape(-1, 3)
            corners = _SOLID_KIND[block.kind][0]
            for a in range(corners):
                for b in range(a):
                    edge = np.flatnonzero(np.all(ref == (ref[a]+ref[b])/2, axis=1))
                    if len(edge):
                        straight[block.conn[:, edge[0]]] = mesh.xyz[block.conn[:, [a, b]]].mean(axis=1)
        with pytest.raises(AssertionError, match="off-CAD midside|flattened midside"):
            _q_curvature(gmsh, Mesh(straight, mesh.node_tags, mesh.blocks), .70, 2)

    with _sdk() as gmsh:
        gmsh.model.add("cad")
        gmsh.model.occ.addBox(0, 0, 0, 32, 32, 32)
        gmsh.model.occ.synchronize()
        ref = (gmsh.model.mesh.getElementProperties(5)[4].reshape(8, 3)+1)/2

        def layer_mesh(cells):
            points, indices = np.unique(np.vstack(cells), axis=0, return_inverse=True)
            block = CellBlock(5, 1, (), np.arange(1, len(cells)+1), indices.reshape(-1, 8))
            return Mesh(points, np.arange(1, len(points)+1), [block])

        needle = layer_mesh([ref*(16, 1, 1) + (0, 10, 10)])
        np.testing.assert_array_equal(_q_layer_cells(gmsh, needle, np.ones(1, bool), 1), [False])
        layers = layer_mesh([ref*(1, 16, 2) + (i, 10, 10) for i in (0, 1)])
        np.testing.assert_array_equal(_q_layer_cells(gmsh, layers, np.ones(2, bool), 1), [True, True])

        def discrete_control(cells, name):
            control = layer_mesh(cells)
            gmsh.model.add(name)
            gmsh.model.addDiscreteEntity(3, 1)
            gmsh.model.mesh.addNodes(3, 1, control.node_tags, control.xyz.ravel())
            block = control.blocks[0]
            gmsh.model.mesh.addElementsByType(1, 5, block.tags, control.node_tags[block.conn].ravel())
            return read_mesh(gmsh)

        # A tiny perfect cube still fails the CAD foot's bulk-size gate.
        miniature = discrete_control([.1*ref + (30, 0, 2)], "tiny hex in foot")
        with pytest.raises(AssertionError, match="miniaturized bulk hex"):
            audit_solid_quality(gmsh, miniature, 1, 4., 1, "calculix", False)
        # Perfect disconnected hexes pass both family fractions and failure
        # must come from the largest-component gate, not from quality.
        islands = discrete_control([ref, ref+(3, 0, 0)], "two islands")
        with pytest.raises(AssertionError, match="largest HW component"):
            audit_solid_quality(gmsh, islands, 4, 4., 1, "calculix", False)


# --- Incidence and wall rays ---


# Outward face cycles for the Gmsh reference solids (Gmsh Reference Manual,
# “Node ordering”). The quadratic edge roles are recovered in reference space.
FACE_CORNERS = {
    4: ((0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3)),
    6: ((0, 2, 1), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5)),
    8: ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
        (2, 3, 7, 6), (3, 0, 4, 7)),
}


def _face_tables(mesh):
    """Group faces by their vertex sets; preserve each owner's outward cycle."""
    import gmsh

    by_width = {}
    offset = 0
    for block in mesh.blocks:
        _, dim, order, _, local, n = gmsh.model.mesh.getElementProperties(block.kind)
        assert dim == 3 and n in FACE_CORNERS and order in (1, 2)
        local = local.reshape(-1, 3)
        owner = np.arange(offset, offset + len(block.conn), dtype=np.int64)
        offset += len(owner)
        for cycle in FACE_CORNERS[n]:
            indices = np.array(cycle)
            if order == 2:
                targets = (local[indices] + np.roll(local[indices], -1, axis=0)) / 2
                mids = np.argmin(np.linalg.norm(local - targets[:, None], axis=2), axis=1)
                np.testing.assert_allclose(local[mids], targets, atol=0)
                indices = np.r_[indices, mids]
            by_width.setdefault(len(cycle), []).append((block.conn[:, indices], owner))
    tables = []
    for n, parts in by_width.items():
        faces = np.concatenate([p[0] for p in parts])
        owners = np.concatenate([p[1] for p in parts])
        corners = faces[:, :n]
        key = np.sort(corners, axis=1)
        assert not np.any(np.diff(key, axis=1) == 0), "repeated vertex on solid face"
        permutation = np.lexsort(key.T)
        equal = np.all(key[permutation[1:]] == key[permutation[:-1]], axis=1)
        assert not np.any(equal[1:] & equal[:-1]), "more than two owners of a face"
        positions = np.flatnonzero(equal)
        left, right = permutation[positions], permutation[positions + 1]
        assert np.all(owners[left] != owners[right])
        # Rotate each cycle to its lowest vertex before comparing opposite winding.
        index = np.arange(n)
        if len(left):
            a = (np.argmin(corners[left], axis=1)[:, None] + index) % n
            b = (np.argmin(corners[right], axis=1)[:, None] - index) % n
            assert np.array_equal(corners[left[:, None], a], corners[right[:, None], b]), (
                "internal face winding or corner cycle mismatch"
            )
            if faces.shape[1] == 2 * n:
                assert np.array_equal(faces[left[:, None], n+a],
                                      faces[right[:, None], n+(b-1) % n]), "split midside"
        single = permutation[~(np.r_[False, equal] | np.r_[equal, False])]
        tables.append((n, faces, owners, single, left, right))
    return tables


def face_adjacency(mesh):
    """Full-face neighbours in block iteration order, using zero-based cell indices."""
    return np.concatenate([np.column_stack((owners[left], owners[right]))
                           for _, _, owners, _, left, right in _face_tables(mesh)])


def quad_face_adjacency(mesh):
    neighbours = [np.column_stack((owners[left], owners[right]))
                  for n, _, owners, _, left, right in _face_tables(mesh) if n == 4]
    return np.concatenate(neighbours) if neighbours else np.empty((0,2), dtype=np.int64)


def boundary_faces(mesh):
    """Singleton faces, outward Gmsh corner cycle followed by the matching mids."""
    return {faces.shape[1]: faces[single]
            for _, faces, _, single, _, _ in _face_tables(mesh) if len(single)}


def _check_global_edge_roles(faces_by_width):
    records = []
    for n, faces, _, single, left, _ in faces_by_width:
        if faces.shape[1] != 2 * n:
            continue
        unique_faces = faces[np.r_[single, left]]
        for edge in range(n):
            pair = np.sort(unique_faces[:, [edge, (edge + 1) % n]], axis=1)
            records.append(np.column_stack((pair, unique_faces[:, n + edge])))
    if records:
        edges = np.concatenate(records)
        idx = np.lexsort((edges[:, 1], edges[:, 0]))
        sorted_edges = edges[idx]
        same = np.all(sorted_edges[1:, :2] == sorted_edges[:-1, :2], axis=1)
        assert np.all(sorted_edges[1:, 2][same] == sorted_edges[:-1, 2][same]), (
            "one geometric mesh edge has distinct midside IDs"
        )
        # A midpoint may not occupy the edge role of two different corner pairs.
        idx = np.argsort(edges[:, 2], kind="stable")
        repeated = np.diff(edges[idx, 2]) == 0
        assert np.all(edges[idx[1:][repeated], :2] == edges[idx[:-1][repeated], :2])


def _trace_shape(width, uv):
    """Linear/quadratic Lagrange triangle or serendipity quad face trace."""
    u, v = np.moveaxis(uv, -1, 0)
    if width in (3, 6):
        l = np.stack((1-u-v, u, v), axis=-1)
        if width == 3:
            return l
        return np.concatenate((l*(2*l-1), 4*l*np.roll(l, -1, axis=-1)), axis=-1)
    assert width in (4, 8)
    a = np.array([-1, 1, 1, -1])
    b = np.array([-1, -1, 1, 1])
    r, s = u[..., None]*a, v[..., None]*b
    linear = (1+r)*(1+s)/4
    if width == 4:
        return linear
    edge = np.stack(((1-u*u)*(1-v), (1-v*v)*(1+u),
                     (1-u*u)*(1+v), (1-v*v)*(1-u)), axis=-1)/2
    return np.concatenate((linear*(r+s-1), edge), axis=-1)


def _trace_basis(width, uv):
    # Polynomials have analytic complex-step derivatives, including at element edges.
    delta = 1e-24j * np.eye(2)
    return (_trace_shape(width, uv),
            _trace_shape(width, uv + delta[0]).imag / 1e-24,
            _trace_shape(width, uv + delta[1]).imag / 1e-24)


def _in_trace(width, uv, tolerance):
    if width in (3, 6):
        return (uv.min(axis=-1) >= -tolerance) & (uv.sum(axis=-1) <= 1+tolerance)
    return np.max(np.abs(uv), axis=-1) <= 1+tolerance


def _skin_volume(xyz, boundary):
    """Divergence theorem on the actual curved isoparametric external skin."""
    volume = 0.0
    origin = xyz.mean(axis=0)
    xi, wt = np.polynomial.legendre.leggauss(5)
    for faces in boundary.values():
        width = faces.shape[1]
        uv = np.array([(u, v) for u in xi for v in xi])
        weights = np.outer(wt, wt).ravel()
        if width in (3, 6):
            uv = (uv + 1)/2
            weights *= (1-uv[:, 0])/4
            uv[:, 1] *= 1-uv[:, 0]
        n, du, dv = _trace_basis(width, uv)
        for start in range(0, len(faces), 2048):
            points = xyz[faces[start:start+2048]] - origin
            area_vectors = np.cross(du @ points, dv @ points)
            volume += np.einsum("fqi,fqi,q->", n @ points, area_vectors, weights)/3
    assert volume > 0
    return volume


class _PointBoxes:
    """A median-split k-d tree. Query many closed axis-aligned boxes in one traversal."""

    def __init__(self, xyz):
        self.xyz = xyz

        def build(ids):
            points = xyz[ids]
            lo, hi = points.min(axis=0), points.max(axis=0)
            if len(ids) <= 32:
                return (lo, hi, ids, None)
            axis = int(np.argmax(hi-lo))
            mid = len(ids)//2
            ordered = ids[np.argpartition(points[:, axis], mid)]
            return lo, hi, build(ordered[:mid]), build(ordered[mid:])

        self.root = build(np.arange(len(xyz)))

    def query(self, low, high):
        def visit(branch, queries):
            lo, hi, left, right = branch
            queries = queries[np.all((high[queries] >= lo) & (low[queries] <= hi), axis=1)]
            if not len(queries):
                return
            if right is None:
                points = self.xyz[left]
                for batch in range(0, len(queries), 1024):
                    q = queries[batch:batch+1024]
                    i, j = np.nonzero(np.all((points >= low[q, None])
                                             & (points <= high[q, None]), axis=2))
                    if len(i):
                        yield q[i], left[j]
            else:
                yield from visit(left, queries)
                yield from visit(right, queries)

        yield from visit(self.root, np.arange(len(low)))


def _trace_boxes(xyz, faces, n, eps):
    corners = xyz[faces[:, :n]]
    pad = eps
    if faces.shape[1] == n*2:
        deviation = xyz[faces[:, n:]] - (corners + np.roll(corners, -1, axis=1))/2
        pad = eps + np.abs(deviation).sum(axis=1)
    return corners.min(axis=1)-pad, corners.max(axis=1)+pad


def _trace_projection(points, query):
    """Isoparametric closest-point coordinates for a batch of face/point pairs."""
    width = points.shape[1]
    uv = np.full((len(points), 2), 1/3 if width in (3, 6) else 0.)
    for _ in range(14):
        n, du, dv = _trace_basis(width, uv)
        residual = query - np.einsum("ij,ijk->ik", n, points)
        tangents = np.stack((np.einsum("ij,ijk->ik", du, points),
                             np.einsum("ij,ijk->ik", dv, points)), axis=2)
        transpose = tangents.transpose(0, 2, 1)
        gram = transpose @ tangents
        singular = np.linalg.det(gram) <= 1e-25
        gram[singular] = np.eye(2)
        update = np.linalg.solve(gram, transpose @ residual[..., None]).squeeze(2)
        uv += np.clip(update, -2, 2)
        if np.max(np.abs(update), initial=0) < 1e-12:
            break
    weights = _trace_shape(width, uv)
    distance = np.linalg.norm(query - np.einsum("ij,ijk->ik", weights, points), axis=1)
    return uv, weights, distance


def _reject_hanging_nodes(mesh, tables, allowed):
    tree = _PointBoxes(mesh.xyz)
    eps = max(1e-10, 1e-10 * np.ptp(mesh.xyz, axis=0).max())
    for n, faces, _, single, left, _ in tables:
        unique_faces = faces[np.r_[single, left]]
        for start in range(0, len(unique_faces), 8192):
            panel = unique_faces[start:start+8192]
            low, high = _trace_boxes(mesh.xyz, panel, n, eps)
            # Gather small leaves into one vectorized narrow-phase solve per batch.
            pairs = list(tree.query(low, high))
            if not pairs:
                continue
            i, k = (np.concatenate(a) for a in zip(*pairs))
            mask = ~np.any(panel[i] == k[:, None], axis=1)
            i, k = i[mask], k[mask]
            for first in range(0, len(i), 8192):
                f = panel[i[first:first+8192]]
                ids = k[first:first+8192]
                uv, weights, distance = _trace_projection(mesh.xyz[f], mesh.xyz[ids])
                hit = (distance <= eps) & _in_trace(f.shape[1], uv, 1e-9)
                for face, node, shape in zip(f[hit], ids[hit], weights[hit]):
                    occupied = set(map(int, face[np.abs(shape) > 1e-8]))
                    assert occupied <= allowed.get(int(node), set()), (
                        f"T-junction: node {mesh.node_tags[node]} on nonincident face "
                        f"{mesh.node_tags[face].tolist()}"
                    )


def _cad_surfaces(gmsh):
    return [(s, np.asarray(gmsh.model.getBoundingBox(2, s)).reshape(2, 3))
            for _, s in gmsh.model.getEntities(2)]


def _cad_hits(gmsh, surface, bbox, points, eps):
    """Indices within tolerance of the trimmed OCC face, including its boundary."""
    # The OCC box of a rotated trimmed torus can under-bound its exact surface.
    padding = 1.5 + eps  # mm, for candidate selection only
    indices = np.flatnonzero(np.all((points >= bbox[0]-padding) & (points <= bbox[1]+padding),
                                     axis=1))
    if not len(indices):
        return indices
    closest, param = gmsh.model.getClosestPoint(2, surface, points[indices].ravel())
    near = np.linalg.norm(closest.reshape(-1, 3)-points[indices], axis=1) <= eps
    return indices[near][np.array([bool(gmsh.model.isInside(2, surface, uv, parametric=True))
                                   for uv in param.reshape(-1, 2)[near]], dtype=bool)]


def _assembly_contact(centers, transformed):
    """Check material on BOTH sides of each designed assembly seat in local mm."""
    x, y, z = (inverse_transform(centers) if transformed else centers).T
    planar = lambda elevation: np.abs(z-elevation) <= 3e-6
    in_plate = (np.abs(x) <= 50) & (np.abs(y) <= 30)
    on_plate = in_plate & (planar(10) | planar(12))
    other = np.zeros(len(centers), dtype=bool)
    flat_angles = (np.arange(6)+.5)*np.pi/3
    for bx, by in BOLT_CENTERS:
        dx, dy = x-bx, y-by
        r = np.hypot(dx, dy)
        on_plate &= r >= 4.2
        head = (r >= 4.2) & np.all(dx[:, None]*np.cos(flat_angles) +
                                  dy[:, None]*np.sin(flat_angles) <= 6.5+1e-7, axis=1)
        seat = 22 if bx > 0 else 20
        other |= head & (planar(0) | planar(seat))
        if bx > 0:
            other |= planar(20) & (r >= 4.2) & (r <= 9)
    return on_plate | other


def _external_faces(gmsh, mesh, boundary, h, case, transformed=False):
    """A singleton on an internal cut or a two-part contact is an interface."""
    model = gmsh.model.getCurrent()
    gmsh.model.setCurrent("cad")
    try:
        faces = _cad_surfaces(gmsh)
        eps = min(.05*h, .12) + 1e-6 if case == 7 else 3e-6
        outer, inner = {}, {}
        for width, rows in boundary.items():
            n = 3 if width in (3, 6) else 4
            corners = rows[:, :n]
            nodes, inverse = np.unique(corners, return_inverse=True)
            local = inverse.reshape(corners.shape)
            outside = np.zeros(len(rows), dtype=bool)
            contact = (_assembly_contact(mesh.xyz[corners].mean(axis=1), transformed) if case == 6
                       else np.zeros(len(rows), dtype=bool))
            for tag, bbox in faces:
                belongs = np.zeros(len(nodes), dtype=bool)
                belongs[_cad_hits(gmsh, tag, bbox, mesh.xyz[nodes], eps)] = True
                candidates = np.flatnonzero(belongs[local].all(axis=1))
                if not len(candidates):
                    continue
                uv_center = np.array([1/3, 1/3]) if n == 3 else np.zeros(2)
                weights = _trace_shape(width, uv_center)
                center = np.einsum("n,fni->fi", weights, mesh.xyz[rows[candidates]])
                closest, params = gmsh.model.getClosestPoint(2, tag, center.ravel())
                closest, params = closest.reshape(-1, 3), params.reshape(-1, 2)
                # A cut face can share boundary vertices with a curved CAD patch.
                # Reject such chords when their midpoint is far from the support.
                span = np.linalg.norm(np.ptp(mesh.xyz[corners[candidates]], axis=1), axis=1)
                near = np.linalg.norm(closest-center, axis=1) < .25 * span + eps
                for i in np.flatnonzero(near):
                    if not gmsh.model.isInside(2, tag, params[i], parametric=True):
                        continue
                    row = candidates[i]
                    outside[row] = True
            outside &= ~contact
            if outside.any():
                outer[width] = rows[outside]
            if (~outside).any():
                inner[width] = rows[~outside]
        return outer, inner
    finally:
        gmsh.model.setCurrent(model)


def _polygon_area(poly):
    if len(poly) < 3:
        return 0.
    return .5 * np.sum(poly[:, 0]*np.roll(poly[:, 1], -1)
                       -poly[:, 1]*np.roll(poly[:, 0], -1))


def _polygon_clip(subject, clip):
    """Convex planar face overlap with winding-independent half-plane clipping."""
    if _polygon_area(clip) < 0:
        clip = clip[::-1]
    for a, b in zip(clip, np.roll(clip, -1, axis=0)):
        edge = b-a
        signed = (subject[:, 1]-a[1])*edge[0] - (subject[:, 0]-a[0])*edge[1]
        result = []
        for i, p in enumerate(subject):
            j = (i+1) % len(subject)
            if signed[i] >= 0:
                result.append(p)
            if (signed[i] < 0) != (signed[j] < 0):
                result.append(p + signed[i]/(signed[i]-signed[j])*(subject[j]-p))
        if len(result) < 3:
            return np.empty((0, 2))
        subject = np.asarray(result)
    return subject


def _tie_geometry(xyz, boundary, *, require_all, contacts=None, master_faces=None):
    """Clip actual opposed skins, check local coverage and interpolate slave nodes."""
    face = [f for rows in boundary.values() for f in rows]
    if not face:
        return [], {}
    corners = [xyz[f[:3 if len(f) in (3, 6) else 4]] for f in face]
    lo = np.array([c.min(axis=0) for c in corners])
    hi = np.array([c.max(axis=0) for c in corners])
    centers, radius = (lo+hi)/2, (hi-lo)/2
    eps = 1e-9 * max(np.ptp(xyz, axis=0))
    tree = _PointBoxes(centers)
    normal = np.array([np.cross(c[1]-c[0], c[2]-c[0]) for c in corners])
    normal /= np.linalg.norm(normal, axis=1)[:, None]
    axis1 = np.array([c[1]-c[0] for c in corners])
    axis1 /= np.linalg.norm(axis1, axis=1)[:, None]
    axes = np.stack((axis1, np.cross(normal, axis1)), axis=2)
    area = np.array([abs(_polygon_area((c-c[0]) @ axes[i])) for i, c in enumerate(corners)])
    tiles = {}
    links, allowed = [], {}
    slave_ids, mapped_ids = set(), set()
    for ii, jj in tree.query(lo-radius.max(axis=0)-eps, hi+radius.max(axis=0)+eps):
        candidate = ((ii < jj) & np.all((hi[ii] >= lo[jj]-eps) & (lo[ii] <= hi[jj]+eps), axis=1)
                     & (np.einsum("ij,ij->i", normal[ii], normal[jj]) < -.999))
        for a, b in zip(ii[candidate], jj[candidate]):
            if max(len(corners[a]), len(corners[b])) != 4:
                continue
            a, b = sorted((a,b), key=lambda k: (len(corners[k]), area[k], -k), reverse=True)
            if master_faces is not None and len(corners[a]) == len(corners[b]):
                key_a = frozenset(face[a][:len(corners[a])])
                key_b = frozenset(face[b][:len(corners[b])])
                if key_b in master_faces and key_a not in master_faces:
                    a, b = b, a
            master, slave = corners[a], corners[b]
            if np.max(np.abs((slave-master[0]) @ normal[a])) > eps:
                continue
            projected = [(c-master[0]) @ axes[a] for c in (slave, master)]
            overlap = _polygon_clip(*projected)
            overlap_area = abs(_polygon_area(overlap))
            if overlap_area <= 1e-11 * min(area[a], area[b]):
                continue
            if contacts is not None:
                contacts.append((face[a], face[b]))
            length = np.max(np.linalg.norm(np.roll(master,-1,axis=0)-master, axis=1))
            assert np.max(np.abs((xyz[face[a]]-master[0]) @ normal[a]))/length <= 1e-12, (
                "internal tied master quad is warped"
            )
            xyz_tile = overlap @ axes[a].T + master[0]
            for k in (a,b):
                local_tile = (xyz_tile-corners[k][0]) @ axes[k]
                for other in tiles.setdefault(k, []):
                    assert abs(_polygon_area(_polygon_clip(local_tile, other))) < 1e-9*area[k], (
                        "overlapping slave/master coverage"
                    )
                tiles[k].append(local_tile)
            slave_ids.update(face[b])
            for source, dest in ((b,a), (a,b)):
                nodes = face[source]
                points = np.broadcast_to(xyz[face[dest]], (len(nodes), len(face[dest]), 3))
                uv, weights, residual = _trace_projection(points, xyz[nodes])
                hit = _in_trace(len(face[dest]), uv, 1e-9) & (residual <= eps)
                for node, w in zip(nodes[hit], weights[hit]):
                    allowed.setdefault(int(node), set()).update(face[dest])
                    if source == b:
                        mapped_ids.add(node)
                        links.append((node, face[dest], w))
    assert not require_all or len(tiles) == len(face), "unmatched internal face"
    assert slave_ids == mapped_ids, "a tied slave node has no master interpolation"
    for k, tiling in tiles.items():
        assert abs(sum(abs(_polygon_area(tile)) for tile in tiling)/area[k]-1) < 1e-8, (
            "gap in tied interface"
        )
    return links, allowed


def audit_tie_jumps(mesh, fields, *, master_faces=None):
    """Compare measured native displacements at the same point on opposite tied traces."""
    import gmsh

    owns = not gmsh.isInitialized()
    if owns:
        gmsh.initialize()
    try:
        links, _ = _tie_geometry(mesh.xyz, boundary_faces(mesh), require_all=False,
                                 master_faces=master_faces)
    finally:
        if owns:
            gmsh.finalize()
    assert links, "no measurable tie in exported mesh"
    tags = [int(t) for t in mesh.node_tags]
    xyz = np.array([fields.coordinates[t] for t in tags])
    np.testing.assert_allclose(xyz, mesh.xyz, atol=1e-5, rtol=1e-7)
    displacement = np.array([fields.displacement[t] for t in tags])
    umax = np.linalg.norm(displacement, axis=1).max()
    assert umax > 0
    jumps = [np.linalg.norm(displacement[node]-weights @ displacement[face])
             for node, face, weights in links]
    assert max(jumps) <= 1e-6 * umax, "displacement discontinuity at tied interface"


def _ray_intersections(points, starts, directions):
    """Intersect a straight ray with a true FE trace, including warped quadratic faces."""
    width = points.shape[1]
    triangle = width in (3, 6)
    seeds = [(1/3, 1/3)] if triangle else [(0., 0.)]
    if width != 3:
        seeds += ([(.05, .05), (.9, .05), (.05, .9)] if triangle else
                  [(-.8, -.8), (.8, -.8), (.8, .8), (-.8, .8)])
    for seed in seeds:
        uv = np.tile(seed, (len(points), 1))
        t = np.zeros(len(points))
        for _ in range(15):
            n, du, dv = _trace_basis(width, uv)
            surface, a, b = [np.einsum("ij,ijk->ik", w, points) for w in (n, du, dv)]
            jac = np.stack((a, b, -directions), axis=2)
            singular = np.abs(np.linalg.det(jac)) < 1e-16
            jac[singular] = np.eye(3)
            residual = starts+t[:, None]*directions-surface
            update = np.linalg.solve(jac, residual[..., None]).squeeze(2)
            update[singular] = 0
            uv += np.clip(update[:, :2], -2, 2)
            t += update[:, 2]
            if np.max(np.abs(update), initial=0) < 1e-11:
                break
        xyz = np.einsum("ij,ijk->ik", _trace_shape(width, uv), points)
        good = (~singular & _in_trace(width, uv, 1e-9) & (t > -.4) & (t < 1.4) &
                (np.linalg.norm(xyz-starts-t[:, None]*directions, axis=1) < 1e-8))
        yield np.flatnonzero(good), t[good]


def _ray_cells(mesh, tables, rays):
    from collections import defaultdict

    starts, ends = rays[:, 0], rays[:, 1]
    directions = ends-starts
    centers = (starts+ends)/2
    radii = np.abs(directions)*.9 + 1e-8
    tree = _PointBoxes(centers)
    hits = [defaultdict(list) for _ in rays]
    for n, faces, owner, single, left, right in tables:
        rows = np.r_[single, left]
        neighbour = np.r_[np.full(len(single), -1), owner[right]]
        for offset in range(0, len(rows), 8192):
            ids = rows[offset:offset+8192]
            lo, hi = _trace_boxes(mesh.xyz, faces[ids], n, 1e-9)
            for i, ray in tree.query(lo-radii.max(axis=0), hi+radii.max(axis=0)):
                valid = np.all((hi[i] >= centers[ray]-radii[ray]) &
                               (lo[i] <= centers[ray]+radii[ray]), axis=1)
                i, ray = i[valid], ray[valid]
                for select, t in _ray_intersections(mesh.xyz[faces[ids[i]]],
                                                    starts[ray], directions[ray]):
                    for face_id, k, distance in zip(i[select], ray[select], t):
                        hits[k][owner[ids[face_id]]].append(distance)
                        other = neighbour[offset+face_id]
                        if other >= 0:
                            hits[k][other].append(distance)
    return hits


def _check_wall_intervals(hits, hw, minimum_fraction=.95):
    layers = []
    for ray, cells in enumerate(hits):
        segments = []
        for cell, intersections in cells.items():
            t = np.sort(intersections)
            crossings = t[np.r_[True, np.diff(t) > 1e-8]]
            if len(crossings) < 2:
                continue
            for lo, hi in zip(crossings[::2], crossings[1::2]):
                lo, hi = max(0., lo), min(1., hi)
                if hi > lo+1e-7:
                    segments.append((lo, hi, bool(hw[cell]), cell))
        assert segments, f"empty wall chord {ray}"
        segments.sort()
        # A ray exactly along a cell boundary can visit both incident columns.
        # Count a coincident interval once and assign its least-favourable family.
        intervals = []
        for lo, hi, is_hw, cell in segments:
            if intervals and max(abs(intervals[-1][0]-lo), abs(intervals[-1][1]-hi)) < 1e-7:
                intervals[-1][2] &= is_hw
            else:
                intervals.append([lo, hi, is_hw, cell])
        traversed = len({v[3] for v in intervals})
        assert traversed >= 2, f"single-cell wall chord {ray}"
        layers.append(traversed)
        for a, b in zip(intervals, intervals[1:]):
            assert abs(a[1]-b[0]) < 1e-7, f"gap or overlap on wall chord {ray}"
        # Permit the geometric chordal error of a faceted outer skin, never an interior gap.
        assert intervals[0][0] <= .1 and intervals[-1][1] >= .9, f"incomplete wall chord {ray}"
        length = sum(v[1]-v[0] for v in intervals)
        good = sum(v[1]-v[0] for v in intervals if v[2])
        assert good/length >= minimum_fraction, f"HW wall chord fraction {good/length} on ray {ray}"
    return min(layers)


def _wall_regions(case, centers, h, part_names=None):
    """Nominal thin material in the design frame; classify cells between sampled chords too."""
    x, y, z = centers.T
    if case == 1:
        gusset = (x >= 16) & (z >= 10) & ((x-16)/39+(z-10)/35 <= 1)
        for lo in (-20., 12.):
            yield f"gusset {lo:g}", gusset & (y >= lo) & (y <= lo+8)
    elif case == 2:
        yield "curved pipe", (x >= 0) & (y >= 0)
        yield "inlet tangent", (y < 0) & (y >= -15) & (np.hypot(x-60, z) <= 25)
        yield "outlet tangent", (x < 0) & (x >= -15) & (np.hypot(y-60, z) <= 25)
    elif case == 3:
        outer = np.hypot(x, y)
        inner = np.hypot(x-6, y)
        # For offset cylindrical surfaces, the sum of the two closest
        # distances gives the local wall gauge at points in the ligament.
        gauge = (32-outer)+(inner-23)
        yield "eccentric thin side", ((z >= 12) & (z <= 40) & (outer <= 32) &
                                      (inner >= 23) & (gauge <= max(3.03, 2.2*h)))
    elif case == 4:
        dx, dy = np.abs(x)-40, np.abs(y)-20
        outer = np.hypot(np.maximum(dx, 0), np.maximum(dy, 0)) + np.minimum(np.maximum(dx,dy), 0)-8
        skin = (outer >= -2.5) & (outer <= 0) & (z >= 5) & (z < 28)
        for name, region in (("+x", (dx>=dy)&(x>=0)), ("-x", (dx>=dy)&(x<0)),
                             ("+y", (dy>dx)&(y>=0)), ("-y", (dy>dx)&(y<0))):
            yield f"casting side {name}", region & skin
        yield "casting floor", (outer < -2.5) & (z <= 2.5)
        rib = (z >= 4) & (z <= 16) & (outer < -2.5) & (np.hypot(x,y) >= 9)
        yield "long cruciform rib", rib & (np.abs(y) <= 1)
        yield "short cruciform rib", rib & (np.abs(x) <= 1)
        yield "diagonal rib", rib & (np.abs(6*y-3.5*x) <= np.hypot(6,3.5))
    elif case == 6:
        for part in ("gasket", "washer_1", "washer_2"):
            yield part, part_names == part


def _check_wall_families(regions, volumes, accepted, pure_hex):
    for name, region in regions:
        assert np.any(region), f"empty CAD wall region {name}"
        if pure_hex:
            assert accepted[region].all(), f"OpenCourant {name} contains a non-hex cell"
        else:
            fraction = np.sum(volumes[region & accepted])/np.sum(volumes[region])
            assert fraction >= .95, f"{name} HW volume fraction {fraction}"


def _check_wall_spanners(gmsh, mesh, case, stations, transformed, part_names=None):
    """Check every cell touching opposing trimmed CAD wall patches, between sample rays too."""
    previous = gmsh.model.getCurrent()
    gmsh.model.setCurrent("cad")
    try:
        surfaces = _cad_surfaces(gmsh)
        memberships = {}
        for name, rays in stations.items():
            endpoint_faces = []
            for points in rays.transpose(1, 0, 2):
                matched = [set() for p in points]
                for tag, bbox in surfaces:
                    for idx in _cad_hits(gmsh, tag, bbox, points, 3e-6):
                        matched[idx].add(tag)
                assert all(matched), f"{name} CAD wall ray has an off-surface endpoint"
                endpoint_faces.append(matched)
            opposites = {(a,b) for aa, bb in zip(*endpoint_faces) for a in aa for b in bb if a!=b}
            assert opposites, f"{name} has no distinct opposing CAD walls"
            for tag in {v for pair in opposites for v in pair} - memberships.keys():
                mask = np.zeros(len(mesh.xyz), dtype=bool)
                bbox = next(box for surface, box in surfaces if surface == tag)
                mask[_cad_hits(gmsh, tag, bbox, mesh.xyz, 3e-6)] = True
                memberships[tag] = mask
            offset = 0
            for block in mesh.blocks:
                n = gmsh.model.mesh.getElementProperties(block.kind)[5]
                conn = block.conn[:, :n]
                if case == 6:
                    conn = conn[part_names[offset:offset+len(conn)] == name]
                offset += len(block.conn)
                for a,b in opposites:
                    spans = memberships[a][conn].any(axis=1) & memberships[b][conn].any(axis=1)
                    assert not spans.any(), f"{name} has {spans.sum()} opposite-wall-spanning cells"
    finally:
        gmsh.model.setCurrent(previous)


def audit_topology(gmsh, mesh, case, h, order, mode, transformed, solver_target="calculix",
                   *, wall_layers=None):
    tables = _face_tables(mesh)
    assert tables
    _check_global_edge_roles(tables)
    skin = {faces.shape[1]: faces[single]
            for _, faces, _, single, _, _ in tables if len(single)}
    exterior, internal = _external_faces(gmsh, mesh, skin, h, case, transformed)
    assert exterior
    allowed = {}
    pairs = np.concatenate([np.column_stack((owners[left], owners[right]))
                            for _, _, owners, _, left, right in tables])
    joined = pairs
    if mode == "tied":
        assert internal, "requested tied interface is missing from mesh"
        contacts = []
        _, allowed = _tie_geometry(mesh.xyz, internal, require_all=True, contacts=contacts)
        owner = {tuple(faces[i]): owners[i] for _, faces, owners, single, _, _ in tables
                 for i in single}
        ties = np.array([(owner[tuple(a)], owner[tuple(b)]) for a, b in contacts])
        joined = np.concatenate([pairs, ties])
    else:
        assert not internal, "unpaired volume faces inside the original CAD"
    _reject_hanging_nodes(mesh, tables, allowed)
    skin_volume = _skin_volume(mesh.xyz, exterior)
    volumes = solid_measures(gmsh, mesh)
    centers = np.concatenate([
        mesh.xyz[b.conn[:, :gmsh.model.mesh.getElementProperties(b.kind)[5]]].mean(axis=1)
        for b in mesh.blocks])
    if transformed:
        centers = inverse_transform(centers)
    labels = _q_components(len(volumes), joined)
    assert np.all(labels == labels[0]), "disconnected solid mesh after all physical interfaces"
    names = None
    if case == 6:
        names = _q_parts(mesh, case, centers, volumes)
        different = joined[names[joined[:, 0]] != names[joined[:, 1]]]
        observed = {frozenset(p) for p in names[different]}
        expected = {frozenset(pair) for pair in (
            ("base","gasket"), ("gasket","bracket"), ("bracket","washer_1"), ("bracket","washer_2"),
            ("bracket","bolt_1"), ("bracket","bolt_2"), ("washer_1","bolt_3"), ("washer_2","bolt_4"),
            *(("base", f"bolt_{i}") for i in range(1, 5)))}
        assert observed == expected, ("unexpected or missing physical contacts", observed ^ expected)
        same = joined[names[joined[:, 0]] == names[joined[:, 1]]]
        local = _q_components(len(volumes), same)
        for name in np.unique(names):
            assert len(np.unique(local[names == name])) == 1, f"disconnected {name}"
    element_volume = np.sum(volumes)
    assert abs(element_volume-skin_volume)/skin_volume <= 1e-8, (
        f"solid/skin volume mismatch: {element_volume} vs {skin_volume}"
    )
    stations = stations_1(case) if case <= 4 else stations_2(case)
    stations = {name: rigid_transform(rays) if transformed else np.asarray(rays)
                for name, rays in stations.items()}
    if case in (1, 2, 3, 4, 6):
        assert stations, f"missing wall stations for case {case}"
    if stations:
        _check_wall_spanners(gmsh, mesh, case, stations, transformed, names)
        pure_hex = solver_target == "opencourant"
        admissible = (5, 17) if pure_hex else (5, 6, 17, 18)
        hw = np.concatenate([np.full(len(b.conn), b.kind in admissible) for b in mesh.blocks])
        _check_wall_families(_wall_regions(case, centers, h, names), volumes, hw, pure_hex)
        for name, rays in stations.items():
            assert rays.ndim == 3 and rays.shape[1:] == (2, 3) and len(rays) >= 50, name
            assert len(np.unique(rays.reshape(len(rays), 6), axis=0)) == len(rays), name
            minimum = _check_wall_intervals(_ray_cells(mesh, tables, rays), hw, 1. if pure_hex else .95)
            if wall_layers is not None:
                wall_layers[name] = minimum
    return pairs


# --- Shell and crinkle views ---


def _washer_ring(xyz, owners, center, radius):
    """Trace the full bore loop and the closed row of edge-adjacent quadrilaterals."""
    from collections import defaultdict

    center = np.asarray(center)
    radial = xyz - center
    on_circle = ((np.abs(radial[:, 2]) <= 1e-6)
                 & (np.abs(np.linalg.norm(radial[:, :2], axis=1) - radius) <= 1e-6))
    loop = defaultdict(set)
    spokes = defaultdict(set)
    cells = set()
    for (a, b), incident in owners.items():
        if not (on_circle[a] and on_circle[b]):
            continue
        assert len(incident) == 1, "Filled bore or overlapping washer cells"
        corners, mid = incident[0]
        assert len(corners) == 4 and corners not in cells, "Bore must have a complete quad ring"
        cells.add(corners)
        loop[a].add(b)
        loop[b].add(a)
        if mid is not None:
            assert on_circle[mid], "Quadratic bore midside misses exact circle"
            chord_mid = (xyz[a] + xyz[b]) / 2
            sagitta = radius - np.linalg.norm(chord_mid - center)
            assert np.linalg.norm(xyz[mid] - chord_mid) >= 0.5 * sagitta
        for inner, neighbor in ((a, b), (b, a)):
            i = corners.index(inner)
            adjacent = {corners[i-1], corners[(i+1) % 4]} - {neighbor}
            assert len(adjacent) == 1
            outer = adjacent.pop()
            assert not on_circle[outer]
            spokes[inner].add(outer)

    assert len(loop) >= 3 and all(len(v) == 2 for v in loop.values()), "Open or absent bore loop"
    # Angularly ordered adjacency rejects multiple loops, doubled arcs and bow-ties.
    nodes = sorted(loop, key=lambda i: np.arctan2(radial[i, 1], radial[i, 0]))
    angles = np.arctan2(radial[nodes, 1], radial[nodes, 0])
    arc = np.diff(np.r_[angles, angles[0] + 2*np.pi])
    assert np.all((arc > 0) & (arc < np.pi)), "Bore loop fails to encircle its axis"
    good = 0
    outer_nodes = set()
    for i, inner in enumerate(nodes):
        assert loop[inner] == {nodes[i-1], nodes[(i+1) % len(nodes)]}
        assert len(spokes[inner]) == 1, "Washer quads do not share a radial edge"
        outer = next(iter(spokes[inner]))
        assert outer not in outer_nodes
        outer_nodes.add(outer)
        assert len(owners[tuple(sorted((inner, outer)))]) == 2
        assert abs(radial[outer, 2]) <= 1e-6 and np.linalg.norm(radial[outer, :2]) > radius
        direction = xyz[outer] - xyz[inner]
        cos_angle = np.dot(direction, radial[inner]) / (np.linalg.norm(direction) * radius)
        good += int(cos_angle >= np.cos(np.radians(15)))
    assert good / len(nodes) >= 0.8, "Washer spokes deviate from bore radii"


def _shell_seams_and_edges(xyz, owners):
    """T-seams must span both panel and cap across the entire y extent."""
    tol = 1e-6
    seams = {(x, z): [] for x, base in ((-48, 0), (66, 5)) for z in (base, base+12)}
    for (a, b), incident in owners.items():
        first, second = xyz[[a, b]]
        matching = [s for s in seams if np.max(np.abs(xyz[[a, b]][:, (0, 2)] - s)) <= tol]
        if matching:
            assert len(incident) == 3, "T-seam lacks two flange owners and a web"
            x, z = matching[0]
            centers = np.array([xyz[list(face)].mean(axis=0) for face, _ in incident])
            assert np.sum(np.abs(centers[:, 0] - x) <= tol) == 1
            assert centers[:, 0].min() < x - tol and centers[:, 0].max() > x + tol
            seams[(x, z)].append(sorted((first[1], second[1])))
        elif len(incident) == 1:
            at_end = any(np.all(np.abs(xyz[[a, b], 1] - y) <= tol) for y in (-60, 60))
            free_side = any(np.all(np.abs(xyz[[a, b]][:, (0, 2)] - xz) <= tol)
                            for xz in ((-100, 0), (100, 5), (-54, 12), (-42, 12), (60, 17), (72, 17)))
            hole = any(np.all(np.abs(xyz[[a, b], 2] - z) <= tol) and np.all(np.abs(
                np.linalg.norm(xyz[[a, b], :2] - (x, y), axis=1) - radius) <= tol)
                       for x, y, z, radius in SHELL_HOLES)
            assert at_end or free_side or hole, "Free edge inside the shell skin"
        else:
            assert len(incident) == 2, "Unexpected non-manifold shell edge"
            def forward(corners):
                return corners[(corners.index(a) + 1) % len(corners)] == b
            assert forward(incident[0][0]) != forward(incident[1][0]), "Inconsistent shell winding"
        assert len({mid for _, mid in incident}) == 1, "Cracked shell midside"
    for pos, intervals in seams.items():
        assert intervals, f"Absent T-seam at x,z={pos}"
        ranges = np.array(sorted(intervals))
        np.testing.assert_allclose(ranges[[0, -1], [0, 1]], [-60, 60], atol=tol, rtol=0)
        np.testing.assert_allclose(ranges[:-1, 1], ranges[1:, 0], atol=tol, rtol=0)


def _shell_patch_areas(points, areas, totals):
    """Fit every shell cell, including its midsides, to one exact CAD strip."""
    tol = 1e-6
    assert np.all(np.abs(points[:, :, 1]) <= 60 + tol)
    # Endpoints are the extrusion profile, viewed along the 120 mm span.
    strips = [((-100, 0), (32, 0)), ((32, 0), (48, 5)), ((48, 5), (100, 5)),
              ((-48, 0), (-48, 12)), ((-54, 12), (-42, 12)),
              ((66, 5), (66, 17)), ((60, 17), (72, 17))]
    covered = np.zeros(len(points), dtype=int)
    xz = points[:, :, (0, 2)]
    for i, (start, end) in enumerate(strips):
        delta = np.subtract(end, start)
        length = np.linalg.norm(delta)
        tangent = delta / length
        offset = xz - start
        t = offset @ tangent
        on = np.all((np.abs(offset @ (-tangent[1], tangent[0])) <= tol) &
                    (t >= -tol) & (t <= length + tol), axis=1)
        covered += on
        totals[i] += np.sum(areas[on])
    assert np.all(covered == 1), "A shell cell misses or straddles a CAD face"


def audit_shell(gmsh, mesh, order, solver_target, transformed):
    from collections import defaultdict

    xyz = inverse_transform(mesh.xyz) if transformed else mesh.xyz
    allowed = {1: {2: 3, 3: 4}, 2: {9: 3, 16: 4}}[order]
    assert solver_target != "opencourant" or order == 1
    owners = defaultdict(list)
    scores = []
    measures = []
    quad_area = 0.
    surface_areas = np.zeros(7)
    for block in mesh.blocks:
        assert block.kind in allowed, f"Unsupported shell family {block.kind}"
        n = allowed[block.kind]
        all_points = xyz[block.conn]
        p = all_points[:, :n]
        edges = np.roll(p, -1, axis=1) - p
        lengths = np.linalg.norm(edges, axis=2)
        assert np.all(lengths > 0) and np.max(lengths.max(1) / lengths.min(1)) <= 5.
        unit = edges / lengths[:, :, None]
        prior = np.roll(unit, 1, axis=1)
        turns = np.cross(prior, unit)
        # Signed corner scaled Jacobian relative to the polygon's oriented area.
        normal = np.cross(edges[:, 0], p[:, 2] - p[:, 0])
        if n == 4:
            normal += np.cross(p[:, 2] - p[:, 0], p[:, 3] - p[:, 0])
            for diag in (0, 1):
                a, b, c, d = np.moveaxis(np.roll(p, diag, axis=1), 1, 0)
                n1, n2 = np.cross(b-a, c-a), np.cross(c-a, d-a)
                cos_warp = np.sum(n1*n2, axis=1) / (np.linalg.norm(n1, axis=1) * np.linalg.norm(n2, axis=1))
                assert np.all(cos_warp >= np.cos(np.radians(15))), "Shell warp exceeds 15 degrees"
        normal /= np.linalg.norm(normal, axis=1)[:, None]
        scores.extend(np.min(np.einsum("ijk,ik->ij", turns, normal), axis=1))
        angles = np.degrees(np.arccos(np.clip(-np.sum(prior*unit, axis=2), -1, 1)))
        bounds = (30., 150.) if n == 3 else (45., 135.)
        assert np.all(angles >= bounds[0] - 1e-9) and np.all(angles <= bounds[1] + 1e-9), (
            "shell corner angle", n, float(angles.min()), float(angles.max()))
        ideal = 60. if n == 3 else 90.
        skew = np.maximum((angles - ideal)/(180 - ideal), (ideal - angles)/ideal)
        assert np.max(skew) <= .65
        sdk = gmsh.model.mesh
        local, weights = sdk.getIntegrationPoints(block.kind, "Gauss5")
        _, grads, _ = sdk.getBasisFunctions(block.kind, local, "GradLagrange")
        basis = np.asarray(grads).reshape(len(weights), block.conn.shape[1], 3)
        derivatives = np.einsum("gnk,enp->egkp", basis[:, :, :2], all_points)
        jac = np.cross(derivatives[:, :, 0], derivatives[:, :, 1])
        assert np.all(np.einsum("egk,ek->eg", jac, normal) > 0), "Folded curved shell"
        areas = np.linalg.norm(jac, axis=2) @ weights
        assert np.all(sdk.getElementQualities(block.tags, "minDetJac") > 0)
        _shell_patch_areas(all_points, areas, surface_areas)
        measures.extend(areas)
        if n == 4:
            quad_area += areas.sum()
        for row in block.conn:
            face = tuple(map(int, row[:n]))
            for i, a in enumerate(face):
                b = face[(i+1) % n]
                mid = int(row[n+i]) if order == 2 else None
                owners[tuple(sorted((a, b)))].append((face, mid))
    assert measures and np.isfinite(measures).all() and np.all(np.array(measures) > 0)
    quad_fraction = quad_area / np.sum(measures)
    q_min = np.min(scores)
    q_p01 = np.percentile(scores, 1)
    q_mean = np.average(scores, weights=measures)
    assert quad_fraction >= .90
    assert q_min >= .35 and q_p01 >= .55 and q_mean >= .80, (
        "shell quality (minimum, p01, area-weighted mean)", q_min, q_p01, q_mean)
    _shell_seams_and_edges(xyz, owners)
    for x, y, z, radius in SHELL_HOLES:
        _washer_ring(xyz, owners, (x, y, z), radius)
    # Planar straight-edge bores enclose polygons; subtract their *actual* area.
    # For a quadratic bore use exact Green integration on its parabolic chords.
    expected = 120 * np.array([132, np.hypot(16, 5), 52, 12, 12, 12, 12])
    for x, y, z, radius in SHELL_HOLES:
        signed = 0.
        for (a, b), incident in owners.items():
            ends = xyz[[a, b]] - (x, y, z)
            if (len(incident) != 1 or np.any(np.abs(ends[:, 2]) > 1e-6)
                    or np.any(np.abs(np.linalg.norm(ends[:, :2], axis=1) - radius) > 1e-6)):
                continue
            va, vb = ends[:, :2]
            def cross2(u, v):
                return u[0]*v[1] - u[1]*v[0]
            c = cross2(va, vb)
            mid = incident[0][1]
            if mid is None:
                signed += abs(c)/2
            else:
                vm = xyz[mid, :2] - (x, y)
                signed += abs((4*cross2(va, vm) + 4*cross2(vm, vb) - c)/6)
        expected[0 if x < 32 else 2] -= signed
    np.testing.assert_allclose(surface_areas, expected, rtol=1e-8, atol=1e-7)
    return {"area": float(np.sum(measures)), "q_min": float(q_min), "q_p01": float(q_p01),
            "q_raw_mean": float(q_mean),
            "family_fraction": {"Quad": float(quad_fraction), "Tri": float(1 - quad_fraction)}}


def _verify_crinkle_cells(grid, cut, axis, plane_value):
    """The extractor must copy whole source cells, including their quadratic edge nodes."""
    from vtk.util.numpy_support import vtk_to_numpy

    cell_ids = vtk_to_numpy(cut.GetCellData().GetArray("input_cell"))
    point_ids = vtk_to_numpy(cut.GetPointData().GetArray("input_point"))
    assert len(cell_ids) > 0 and len(np.unique(cell_ids)) == len(cell_ids)
    assert np.all((cell_ids >= 0) & (cell_ids < grid.GetNumberOfCells()))
    types = vtk_to_numpy(cut.GetCellTypesArray())
    np.testing.assert_array_equal(types, vtk_to_numpy(grid.GetCellTypesArray())[cell_ids])
    source_offsets = vtk_to_numpy(grid.GetCells().GetOffsetsArray())
    cut_offsets = vtk_to_numpy(cut.GetCells().GetOffsetsArray())
    widths = np.diff(cut_offsets)
    np.testing.assert_array_equal(widths, np.diff(source_offsets)[cell_ids])
    nodes = vtk_to_numpy(grid.GetCells().GetConnectivityArray())
    cut_nodes = point_ids[vtk_to_numpy(cut.GetCells().GetConnectivityArray())]
    axis_values = vtk_to_numpy(grid.GetPoints().GetData())[:, axis]
    for width in np.unique(widths):
        rows = np.flatnonzero(widths == width)
        local = np.arange(width)
        actual = cut_nodes[cut_offsets[rows, None] + local]
        np.testing.assert_array_equal(actual, nodes[source_offsets[cell_ids[rows], None] + local])
        x = axis_values[actual]
        assert np.all(x.min(axis=1) <= plane_value) and np.all(x.max(axis=1) >= plane_value)


def crinkle_views(mesh, outdir, metrics=None):
    """Render the uncut cells intersecting each mid-plane, plus the complete mesh."""
    import vtk
    from vtk.util.numpy_support import numpy_to_vtk, numpy_to_vtkIdTypeArray, vtk_to_numpy

    # The VTK quadratic edge sequence differs from the Gmsh sequence on solids.
    cells = {2: (vtk.VTK_TRIANGLE, 3), 3: (vtk.VTK_QUAD, 4),
             4: (vtk.VTK_TETRA, 4), 5: (vtk.VTK_HEXAHEDRON, 8), 6: (vtk.VTK_WEDGE, 6),
             9: (vtk.VTK_QUADRATIC_TRIANGLE, 6), 16: (vtk.VTK_QUADRATIC_QUAD, 8),
             11: (vtk.VTK_QUADRATIC_TETRA, [0,1,2,3,4,5,6,7,9,8]),
             17: (vtk.VTK_QUADRATIC_HEXAHEDRON, [0,1,2,3,4,5,6,7,8,11,13,9,16,18,19,17,10,12,14,15]),
             18: (vtk.VTK_QUADRATIC_WEDGE, [0,1,2,3,4,5,6,9,7,12,14,13,8,10,11])}
    colors = {(2,9): (217,70,239), (3,16): (6,182,212), (4,11): (245,158,11),
              (5,17): (37,99,235), (6,18): (16,185,129)}
    pyramid_rgb = (220, 38, 38)
    indices, sizes, kinds, rgb = [], [], [], []
    for block in mesh.blocks:
        assert block.kind in cells, f"Unexpected element or pyramid in visual evidence: {block.kind}"
        native, perm = cells[block.kind]
        conn = block.conn if isinstance(perm, int) else block.conn[:, perm]
        indices.append(conn.ravel())
        sizes.append(np.full(len(conn), conn.shape[1]))
        kinds.append(np.full(len(conn), native, np.uint8))
        color = next(value for family, value in colors.items() if block.kind in family)
        rgb.append(np.tile(np.uint8(color), (len(conn), 1)))
    array = vtk.vtkCellArray()
    array.SetData(numpy_to_vtkIdTypeArray(np.r_[0, np.cumsum(np.concatenate(sizes))].astype(np.int64), deep=True),
                  numpy_to_vtkIdTypeArray(np.concatenate(indices).astype(np.int64), deep=True))
    points = vtk.vtkPoints()
    points.SetData(numpy_to_vtk(mesh.xyz, deep=True))
    grid = vtk.vtkUnstructuredGrid()
    grid.SetPoints(points)
    grid.SetCells(numpy_to_vtk(np.concatenate(kinds), deep=True), array)
    grid.GetCellData().SetScalars(numpy_to_vtk(np.concatenate(rgb), deep=True))
    for attributes, length, name in ((grid.GetCellData(), grid.GetNumberOfCells(), "input_cell"),
                                     (grid.GetPointData(), grid.GetNumberOfPoints(), "input_point")):
        source_ids = numpy_to_vtkIdTypeArray(np.arange(length, dtype=np.int64), deep=True)
        source_ids.SetName(name)
        attributes.AddArray(source_ids)
    renderer = vtk.vtkRenderer()
    renderer.SetBackground(.97, .97, .97)
    window = vtk.vtkRenderWindow()
    window.SetOffScreenRendering(1)
    window.SetSize(1440, 900)
    window.SetMultiSamples(0)
    window.AddRenderer(renderer)
    mapper = vtk.vtkDataSetMapper()
    mapper.SetColorModeToDirectScalars()
    mapper.SetScalarModeToUseCellData()
    actor = vtk.vtkActor()
    actor.SetMapper(mapper)
    actor.GetProperty().EdgeVisibilityOn()
    actor.GetProperty().SetEdgeColor(.12, .16, .20)
    # Direct, unlit family RGB values are auditable in the saved framebuffer.
    actor.GetProperty().LightingOff()
    renderer.AddActor(actor)
    annotation = vtk.vtkTextActor()
    text_style = annotation.GetTextProperty()
    text_style.SetFontFamilyToArial()
    text_style.SetFontSize(19)
    text_style.SetColor(.10, .13, .16)
    annotation.SetPosition(24, 18)
    renderer.AddViewProp(annotation)  # AddActor2D was removed in VTK 9.7
    center = np.array(grid.GetCenter())
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    paths = []
    try:
        for axis, name in enumerate(("x", "y", "z", "iso")):
            if name == "iso":
                shown = grid
                # Isometric in the part's principal axes so a rigid transform
                # cannot turn a broad panel into an edge-on silhouette.
                _, principal = np.linalg.eigh(np.cov(mesh.xyz, rowvar=False))
                look = principal @ np.array([1., -1., 1.])
            else:
                normal = np.eye(3)[axis]
                plane = vtk.vtkPlane()
                plane.SetOrigin(*center)
                plane.SetNormal(*normal)
                extract = vtk.vtkExtractGeometry()
                extract.SetInputData(grid)
                extract.SetImplicitFunction(plane)
                extract.ExtractBoundaryCellsOn()
                extract.ExtractOnlyBoundaryCellsOn()
                extract.Update()
                shown = extract.GetOutput()
                _verify_crinkle_cells(grid, shown, axis, center[axis])
                # A shell strip viewed along its cut normal can collapse to a
                # line. Keep the cut axis dominant while exposing the intact faces.
                look = np.roll(np.array([1., -.72, .82]), axis)
                if all(b.kind in (2, 3, 9, 16) for b in mesh.blocks):
                    # Each plate forms an actual one-element-wide ribbon. Use
                    # its area-weighted normal to expose that ribbon face-on.
                    cell_offsets = vtk_to_numpy(shown.GetCells().GetOffsetsArray())[:-1]
                    conn = vtk_to_numpy(shown.GetCells().GetConnectivityArray())
                    pt = vtk_to_numpy(shown.GetPoints().GetData())
                    tri = pt[conn[cell_offsets[:, None] + np.arange(3)]]
                    area_vector = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
                    tensor = area_vector.T @ (area_vector / np.linalg.norm(area_vector, axis=1)[:, None])
                    _, directions = np.linalg.eigh(tensor)
                    dominant = directions[:, -1]
                    if dominant @ look < 0:
                        dominant = -dominant
                    look = dominant + .22 * look
            mapper.SetInputData(shown)
            lines = [f"{name.upper()}   |   {shown.GetNumberOfCells():,} of {grid.GetNumberOfCells():,} cells"]
            if metrics is not None:
                measure = "area" if "area" in metrics else "volume"
                fractions = "   ".join(f"{kind} {value:.1%}" for kind, value in metrics["family_fraction"].items())
                lines.append(f"{measure.capitalize()}   {fractions}   |   Min SJ {metrics['q_min']:.3f}")
                if metrics.get("wall_layers"):
                    layers = "   ".join(f"{key} {n}" for key, n in metrics["wall_layers"].items())
                    lines.append(f"Minimum cells across wall   {layers}")
            annotation.SetInput("\n".join(lines))
            camera = renderer.GetActiveCamera()
            camera.SetFocalPoint(*center)
            camera.SetPosition(*(center + look * grid.GetLength()))
            view_up = np.eye(3)[1] if abs(look[2])/np.linalg.norm(look) > .85 else np.eye(3)[2]
            camera.SetViewUp(*view_up)
            camera.ParallelProjectionOn()
            renderer.ResetCamera()
            # ResetCamera fits a world-axis box. Fit the actual projected
            # vertices so rotating a part does not waste image resolution.
            viewed_points = vtk_to_numpy(shown.GetPoints().GetData())
            direction = look / np.linalg.norm(look)
            right = np.cross(view_up, direction)
            right /= np.linalg.norm(right)
            up = np.cross(direction, right)
            uv = (viewed_points - center) @ np.stack((right, up)).T
            lo, hi = uv.min(axis=0), uv.max(axis=0)
            focus = center + ((hi + lo) / 2) @ np.stack((right, up))
            camera.SetFocalPoint(*focus)
            camera.SetPosition(*(focus + direction * grid.GetLength()*2))
            camera.SetParallelScale(.56 * max((hi[0] - lo[0])*900/1440, hi[1]-lo[1]))
            renderer.ResetCameraClippingRange()
            # A saved view contains edge shading. Render the identical geometry
            # and camera once with flat, unblended family labels for pixel audits.
            actor.GetProperty().EdgeVisibilityOff()
            annotation.VisibilityOff()
            window.Render()
            label_capture = vtk.vtkWindowToImageFilter()
            label_capture.SetInput(window)
            label_capture.ReadFrontBufferOff()
            label_capture.Update()
            labels = vtk_to_numpy(label_capture.GetOutput().GetPointData().GetScalars())[:, :3]
            shown_colors = set(map(tuple, np.unique(vtk_to_numpy(shown.GetCellData().GetScalars()), axis=0)))
            assert shown_colors <= set(colors.values())
            face_pixels = np.zeros(len(labels), dtype=bool)
            for color in shown_colors:
                face_pixels |= np.all(labels == color, axis=1)
            assert face_pixels.sum() >= 200, f"Missing cell faces in {name} crinkle family mask"
            assert np.all(labels[~face_pixels] == np.array([247, 247, 247])), (
                f"Unclassified or pyramid-colored pixel in {name} crinkle family mask")
            actor.GetProperty().EdgeVisibilityOn()
            annotation.VisibilityOn()
            window.Render()
            capture = vtk.vtkWindowToImageFilter()
            capture.SetInput(window)
            capture.ReadFrontBufferOff()
            capture.Update()
            output = outdir / f"crinkle-{name}.png"
            writer = vtk.vtkPNGWriter()
            writer.SetFileName(str(output))
            writer.SetInputConnection(capture.GetOutputPort())
            writer.Write()
            reader = vtk.vtkPNGReader()
            reader.SetFileName(str(output))
            reader.Update()
            frame = reader.GetOutput()
            assert frame.GetDimensions() == (1440, 900, 1)
            pixels = vtk_to_numpy(frame.GetPointData().GetScalars())[:, :3]
            assert not np.any(np.all(pixels == pyramid_rgb, axis=1)), "Pyramid color in crinkle view"
            # The saved view must still expose family-colored faces and edges
            # in the same pixels. Text alone cannot pass either check.
            visible = pixels[face_pixels].astype(int)
            assert np.count_nonzero(np.ptp(visible, axis=1) > 50) >= 200, (
                f"Missing family-colored faces in {name} crinkle PNG")
            assert np.any(np.max(np.abs(visible - labels[face_pixels]), axis=1) > 50), (
                f"Missing cell edges in {name} crinkle PNG")
            paths.append(output)
    finally:
        window.Finalize()
    return paths


# --- Solver reference ---


# Gmsh winding and midside slots converted to the native CalculiX order in F0.
_NATIVE_CELLS = {2: "S3", 9: "S6", 3: "S4", 16: "S8", 4: "C3D4",
                 11: "C3D10", 5: "C3D8", 17: "C3D20", 6: "C3D6", 18: "C3D15"}
_NATIVE_SLOTS = {11: (*range(8), 9, 8),
                 17: (*range(8), 8, 11, 13, 9, 16, 18, 19, 17, 10, 12, 14, 15),
                 18: (*range(6), 6, 9, 7, 12, 14, 13, 8, 10, 11)}
_TET_FACES = ((0, 1, 2), (0, 3, 1), (1, 3, 2), (0, 2, 3))
_TET_EDGES = ((0, 1), (1, 2), (2, 0), (0, 3), (1, 3), (2, 3))
_QUAD_EDGES = ((0, 1), (1, 2), (2, 3), (3, 0))
_TRI_EDGES = ((0, 1), (1, 2), (2, 0))
_HEX_FACES = ((0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5),
              (2, 3, 7, 6), (3, 0, 4, 7))
_WEDGE_FACES = ((0, 1, 2), (3, 4, 5), (0, 1, 4, 3), (1, 2, 5, 4), (2, 0, 3, 5))
_HEX_EDGES = _QUAD_EDGES + tuple((a + 4, b + 4) for a, b in _QUAD_EDGES) + tuple((a, a+4) for a in range(4))
_WEDGE_EDGES = _TRI_EDGES + tuple((a+3, b+3) for a, b in _TRI_EDGES) + tuple((a, a+3) for a in range(3))
_PHYS_TOPOLOGY = {
    2: (3, _TRI_EDGES, _TRI_EDGES), 3: (4, _QUAD_EDGES, _QUAD_EDGES),
    4: (4, _TET_FACES, _TET_EDGES), 5: (8, _HEX_FACES, _HEX_EDGES),
    6: (6, _WEDGE_FACES, _WEDGE_EDGES),
}
_LINEAR_PARENT = {9: 2, 16: 3, 11: 4, 17: 5, 18: 6}
_GAUGE = {1: (11, 0, 35), 2: (83 / np.sqrt(2), 83 / np.sqrt(2), 0),
          4: (25, 7, 1.25), 6: (0, 8, 32), 8: (-25, 30, 0)}
_LOAD_PLANE = {1: (0, 28., 1), 2: (0, -25., -1), 4: (2, 25., -1),
               6: (2, 44., -1), 8: (0, 100., 1)}
_SOLVED_REFERENCES = {}


def _native_block(block):
    return block.conn[:, _NATIVE_SLOTS[block.kind]] if block.kind in _NATIVE_SLOTS else block.conn


def _support_nodes(case, xyz, node_ids):
    """Translations fixed at each CAD seat or bolt bore. Coordinates are canonical."""
    x, y, z = xyz.T
    near = lambda coords, value: np.abs(coords - value) < 2e-5
    masks = []
    if case == 1:
        for b in (-13, 13):
            r = np.hypot(x - 68, y - b)
            masks.append(near(z, 5) & (r >= 4.2 - 2e-5) & (r <= 7.5 + 2e-5))
    elif case == 2:
        offset = 35 / np.sqrt(2)
        for a in (-offset, offset):
            for b in (-offset, offset):
                masks.append(near(np.hypot(x - 60 - a, z - b), 4.5)
                             & (y >= -25.00002) & (y <= -14.99998))
    elif case == 4:
        for a in (-40, 0, 40):
            for b in (-34, 34):
                masks.append(near(np.hypot(x - a, y - b), 3.25)
                             & (z >= 27.99998) & (z <= 32.00002))
    elif case == 6:
        for a in (-33, 33):
            for b in (-17, 17):
                masks.append(near(z, -6.5) & (np.hypot(x - a, y - b) < 8))
    elif case == 8:
        # Two bonded mounting seats (5–10 mm radii) on the common neutral
        # surface. Both formulations restrain translations at the same seats.
        for a, b, plane, radius in SHELL_HOLES:
            if a < 0:
                r = np.hypot(x-a, y-b)
                masks.append(near(z, plane) & (r >= radius-2e-5) & (r <= 2*radius+2e-5))
    else:
        raise ValueError(f"no structural load case for {case}")
    groups = {f"support_{i}": tuple(map(int, node_ids[m])) for i, m in enumerate(masks, 1)}
    assert groups and all(len(nodes) >= 3 for nodes in groups.values()), groups
    return groups


def _facet_shapes(ncorners, quadratic, r, s):
    if ncorners == 2:
        return np.array([r*(r-1)/2, r*(r+1)/2, 1-r*r] if quadratic else [(1-r)/2, (1+r)/2])
    if ncorners == 3:
        a, b, c = 1-r-s, r, s
        return np.array([a*(2*a-1), b*(2*b-1), c*(2*c-1), 4*a*b, 4*b*c, 4*c*a]
                        if quadratic else [a, b, c])
    a = np.array([-1, 1, 1, -1])
    b = np.array([-1, -1, 1, 1])
    base = (1+a*r)*(1+b*s)/4
    if not quadratic:
        return base
    return np.r_[base*(a*r+b*s-1), (1-r*r)*(1-s)/2, (1+r)*(1-s*s)/2,
                 (1-r*r)*(1+s)/2, (1-r)*(1-s*s)/2]


def _facet_quadrature(ncorners, quadratic):
    """Shape values and exact polynomial derivatives at positive quadrature stations."""
    points, weights = np.polynomial.legendre.leggauss(4)
    rows = []
    for i, r in enumerate(points):
        for j, s in enumerate(points if ncorners > 2 else [0]):
            u, v, weight = r, s, weights[i]
            if ncorners > 2:
                weight *= weights[j]
            if ncorners == 3:
                u, v = (r+1)/2, (1-r)*(s+1)/4
                weight *= (1-r)/8
            value = _facet_shapes(ncorners, quadratic, u, v)
            du = _facet_shapes(ncorners, quadratic, u+1e-25j, v).imag/1e-25
            dv = _facet_shapes(ncorners, quadratic, u, v+1e-25j).imag/1e-25
            rows.append((weight, value, du, dv))
    return rows


def _load_distribution(case, mesh, xyz):
    """Unit resultant with consistent face (shell edge) traction and virtual-work weights."""
    axis, plane, _ = _LOAD_PLANE[case]
    on_pad = abs(xyz[:, axis] - plane) < 2e-5
    if case == 1:
        on_pad &= np.hypot(xyz[:, 1], xyz[:, 2]-57) <= 13.00002
    elif case == 4:
        on_pad &= np.hypot(xyz[:, 0], xyz[:, 1]) <= 9.00002
    total = np.zeros(len(xyz))
    quadratures = {}
    for block in mesh.blocks:
        conns = _native_block(block)
        nc, faces, edges = _PHYS_TOPOLOGY[_LINEAR_PARENT.get(block.kind, block.kind)]
        quadratic = conns.shape[1] > nc
        for face in faces:
            on_face = on_pad[conns[:, face]].all(axis=1)
            if not np.any(on_face):
                continue
            slots = list(face)
            if quadratic:
                sides = list(zip(face, face[1:]+face[:1]))
                if len(face) == 2:
                    sides = sides[:1]
                for a, b in sides:
                    slots.append(nc + next(i for i, e in enumerate(edges) if set(e) == {a, b}))
            conn = conns[on_face][:, slots]
            coords = xyz[conn]
            key = len(face), quadratic
            if key not in quadratures:
                quadratures[key] = _facet_quadrature(*key)
            for weight, shape, du, dv in quadratures[key]:
                tangent = np.einsum("j,ijk->ik", du, coords)
                jac = tangent if len(face) == 2 else np.cross(tangent, np.einsum("j,ijk->ik", dv, coords))
                measure = weight * np.linalg.norm(jac, axis=1)
                np.add.at(total, conn, measure[:, None] * shape)
    assert np.isfinite(total).all() and total.sum() > 0, f"empty or degenerate traction pad {case}"
    return total / total.sum()


@dataclass
class _Analysis:
    canonical: np.ndarray
    supports: dict
    forces: dict
    load_weights: np.ndarray


def _analysis(case, mesh, transformed):
    xyz = inverse_transform(mesh.xyz) if transformed else mesh.xyz
    axis, _, sign = _LOAD_PLANE[case]
    direction = np.eye(3)[axis] * sign
    if transformed:
        direction = ROTATION @ direction
    weights = _load_distribution(case, mesh, xyz)
    loads = {int(mesh.node_tags[i]): tuple(10 * weights[i] * direction)
             for i in np.flatnonzero(abs(weights) > 1e-14)}
    supports = _support_nodes(case, xyz, mesh.node_tags)
    assert all(set(loads).isdisjoint(v) for v in supports.values())
    return _Analysis(xyz, supports, loads, weights)


def _gauge_stress(case, mesh, canonical, stress):
    """von Mises of the spatially averaged tensor in a fixed 6 mm nonsingular gauge.

    Each cell contributes its mean native IP tensor with a compact radial taper
    and its corner-polyhedron volume (section area times thickness for shells).
    The shell quantity is a membrane tensor, averaged through thickness.
    """
    tensor = np.zeros(6)
    weight_sum = 0.
    for block in mesh.blocks:
        parent = _LINEAR_PARENT.get(block.kind, block.kind)
        nc = _PHYS_TOPOLOGY[parent][0]
        corners = canonical[block.conn[:, :nc]]
        radius = np.linalg.norm(corners.mean(axis=1) - _GAUGE[case], axis=1)/6.
        for i in np.flatnonzero(radius < 1):
            p = corners[i]
            if parent in (2, 3):
                measure = sum(np.linalg.norm(np.cross(p[j]-p[0], p[j+1]-p[0]))/2
                              for j in range(1, nc-1)) * 2.5
            else:
                center = p.mean(axis=0)
                measure = 0.
                for face in _PHYS_TOPOLOGY[parent][1]:
                    a = p[face[0]] - center
                    for j in range(1, len(face)-1):
                        b, c = p[face[j]]-center, p[face[j+1]]-center
                        measure += abs(np.dot(a, np.cross(b, c)))/6
            w = measure*(1-radius[i])**4*(1+4*radius[i])
            samples = np.asarray(stress[int(block.tags[i])]).reshape(-1, 6)
            tensor += w * samples.mean(axis=0)
            weight_sum += w
    assert weight_sum > 0, f"empty stress gauge for case {case}"
    xx, yy, zz, xy, xz, yz = tensor / weight_sum
    return float(np.sqrt(((xx-yy)**2+(yy-zz)**2+(zz-xx)**2)/2 + 3*(xy*xy+xz*xz+yz*yz)))


@dataclass
class _Response:
    displacement: np.ndarray
    gauge_mises: float
    reactions: dict


def _grade_native_fields(case, mesh, analysis, fields):
    """Associate the solved field with every emitted element and node by native ID."""
    ids = list(map(int, mesh.node_tags))
    assert set(fields.coordinates) == set(ids) == set(fields.displacement)
    coordinates = np.array([fields.coordinates[n] for n in ids])
    np.testing.assert_allclose(coordinates, mesh.xyz, rtol=0, atol=2e-5)
    candidate_ids = set()
    for block in mesh.blocks:
        for eid, row in zip(block.tags, mesh.node_tags[_native_block(block)]):
            eid = int(eid)
            candidate_ids.add(eid)
            native_kind = fields.cell_types[eid]
            assert native_kind == _NATIVE_CELLS[block.kind] or (block.kind == 5 and native_kind == "C3D8I")
            assert tuple(fields.connectivity[eid]) == tuple(row), f"native order mismatch at {eid}"
    assert set(fields.connectivity) == candidate_ids == set(fields.stress)
    expected = np.array([analysis.forces.get(n, (0, 0, 0)) for n in ids])
    measured = np.array([fields.external.get(n, (0, 0, 0)) for n in ids])
    assert np.linalg.norm(expected-measured, axis=1).sum() < 1e-4, "native applied loads differ"
    reaction = {name: np.array([fields.reaction[n] for n in support]).sum(axis=0)
                for name, support in analysis.supports.items()}
    applied = measured.sum(axis=0)
    scale = np.linalg.norm(applied)
    assert abs(scale-10) < 1e-4
    residual = np.linalg.norm(applied + sum(reaction.values()))
    assert residual < 1e-4 and residual / scale < 1e-4, f"force imbalance {residual:g} N"
    support_ids = [n for group in analysis.supports.values() for n in group]
    assert max(np.linalg.norm(fields.displacement[n]) for n in support_ids) < 1e-10, "moving fixed support"
    moment_xyz = coordinates
    moment_nodes = fields.coordinates
    if fields.current_shell_coordinates is not None:
        # QEPH resolves forces in the current configuration of the final frame.
        moment_nodes = fields.current_shell_coordinates
        assert set(moment_nodes) == set(ids)
        moment_xyz = np.array([moment_nodes[n] for n in ids], dtype=float)
    support_xyz = np.array([moment_nodes[n] for n in support_ids], dtype=float)
    origin = support_xyz.mean(axis=0)
    force_arm = moment_xyz-origin
    moments = np.cross(force_arm, measured).sum(axis=0)
    moments += np.cross(support_xyz-origin, [fields.reaction[n] for n in support_ids]).sum(axis=0)
    length = np.linalg.norm(force_arm[analysis.load_weights != 0], axis=1).max()
    assert np.linalg.norm(moments)/(scale*length) < 1e-4, f"moment imbalance {moments} N mm"
    u = np.array([fields.displacement[n] for n in ids])
    response = _Response(analysis.load_weights @ u, _gauge_stress(case, mesh, analysis.canonical, fields.stress), reaction)
    assert np.isfinite(u).all() and np.linalg.norm(response.displacement) > 0 and response.gauge_mises > 0
    return response


def _response_errors(a, reference):
    def relative(value, expected):
        norm = np.linalg.norm(expected)
        assert norm > 1e-15 and np.isfinite(norm)
        return float(np.linalg.norm(np.asarray(value)-expected) / norm)

    assert a.reactions.keys() == reference.reactions.keys()
    return {"displacement": relative(a.displacement, reference.displacement),
            "gauge_stress": relative(a.gauge_mises, reference.gauge_mises),
            **{name: relative(a.reactions[name], v) for name, v in reference.reactions.items()}}


def _tet_reference_mesh(case, step, h, transformed, *, chord_limit=None):
    import gmsh

    def bisect_long_chords(limit):
        """Split complete edge stars. Each original CAD entity keeps its mesh classification."""
        model = gmsh.model
        sdk = model.mesh
        edges = {2: ((0, 1),), 3: _TRI_EDGES, 4: _TET_EDGES}
        kinds = (15, 1, 2, 4)
        tetra_tags, _ = sdk.getElementsByType(4)
        if len(tetra_tags) and np.max(sdk.getElementQualities(tetra_tags, "maxEdge")) <= limit*(1-1e-8):
            return
        tags, xyz, _ = sdk.getNodes(returnParametricCoord=False)
        order = np.argsort(tags)
        tags = tags[order]
        xyz = xyz.reshape(-1, 3)[order]
        classification = np.empty((len(tags), 2), dtype=np.int32)
        cells = {width: [] for width in range(1, 5)}
        owners = {width: [] for width in cells}
        for dim, tag in model.getEntities():
            node_ids, _, _ = sdk.getNodes(dim, tag, returnParametricCoord=False)
            classification[np.searchsorted(tags, node_ids)] = (dim, tag)
            types, _, tables = sdk.getElements(dim, tag)
            for kind, table in zip(types, tables, strict=True):
                assert kind == kinds[dim]
                width = dim + 1
                rows = np.searchsorted(tags, table.reshape(-1, width))
                cells[width].append(rows)
                owners[width].append(np.full(len(rows), tag, dtype=np.int32))
        cells = {width: np.concatenate(rows) for width, rows in cells.items()}
        owners = {width: np.concatenate(tags_) for width, tags_ in owners.items()}

        def edge_keys(rows, pairs, stride):
            return np.column_stack([
                np.minimum(rows[:, a], rows[:, b]) * stride + np.maximum(rows[:, a], rows[:, b])
                for a, b in pairs
            ])

        changed = False
        for _ in range(100):
            stride = len(xyz)
            tetra_edges = edge_keys(cells[4], edges[4], stride)
            unique, index = np.unique(tetra_edges, return_inverse=True)
            index = index.reshape(tetra_edges.shape)
            a, b = np.divmod(unique, stride)
            lengths = np.linalg.norm(xyz[a] - xyz[b], axis=1)
            selected = lengths > limit * (1 - 1e-8)
            if not selected.any():
                break
            # Simultaneously split edges which are the longest in *every* incident
            # tet. Breaking ties by canonical edge ID gives disjoint, conforming stars.
            rank = np.empty(len(unique), dtype=np.intp)
            rank[np.lexsort((unique, lengths))] = np.arange(len(unique))
            longest = np.argmax(rank[index], axis=1)
            for slot in range(6):
                selected[index[longest != slot, slot]] = False
            keys = unique[selected]
            assert len(keys)
            midpoints = (xyz[a[selected]] + xyz[b[selected]]) / 2
            new_class = np.empty((len(keys), 2), dtype=np.int32)
            # Lower-dimensional incident elements give a shared midpoint its
            # most restrictive CAD owner, including all internal imprinted seats.
            for width in (4, 3, 2):
                rows = cells[width]
                local = tetra_edges if width == 4 else edge_keys(rows, edges[width], stride)
                match = np.searchsorted(keys, local).clip(max=len(keys)-1)
                parents, slots = np.where(keys[match] == local)
                if not len(parents):
                    continue
                assert len(np.unique(parents)) == len(parents)
                mids = match[parents, slots]
                left, right = np.asarray(edges[width])[slots].T
                children = rows[parents].copy()
                parent_owners = owners[width][parents]
                new_class[mids, 0] = width - 1
                new_class[mids, 1] = parent_owners
                rows[parents, right] = stride + mids
                children[np.arange(len(parents)), left] = stride + mids
                cells[width] = np.vstack((rows, children))
                owners[width] = np.r_[owners[width], parent_owners]
            for dim, tag in np.unique(new_class, axis=0):
                if dim in (1, 2) and model.getType(dim, tag) not in ("Line", "Plane"):
                    positions = np.flatnonzero((new_class == [dim, tag]).all(axis=1))
                    projected, _ = model.getClosestPoint(dim, tag, midpoints[positions].ravel())
                    midpoints[positions] = projected.reshape(-1, 3)
            xyz = np.vstack((xyz, midpoints))
            classification = np.vstack((classification, new_class))
            changed = True
        else:
            raise AssertionError("Reference mesh could not resolve its longest CAD edge")
        if changed:
            sdk.clear()
            for dim, tag in model.getEntities():
                node_ids = np.flatnonzero((classification == [dim, tag]).all(axis=1))
                if len(node_ids):
                    coordinates = xyz[node_ids].ravel()
                    parameters = model.getParametrization(dim, tag, coordinates) if dim in (1, 2) else []
                    sdk.addNodes(dim, tag, node_ids+1, coordinates, parameters)
                rows = cells[dim+1][owners[dim+1] == tag]
                if len(rows):
                    sdk.addElementsByType(tag, kinds[dim], [], (rows+1).ravel())

    # No V3 import: unmodified CAD and a separately generated, all-quadratic mesh.
    assert not gmsh.isInitialized()
    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add("reference")
        occ = gmsh.model.occ
        if case == 8:
            volumes = build_8(occ, solid=True)
            seats = []
            for x, y, z, r in SHELL_HOLES:
                if x < 0:
                    outer = occ.addDisk(x, y, z, 2*r, 2*r)
                    inner = occ.addDisk(x, y, z, r, r)
                    ring, _ = occ.cut([(2, outer)], [(2, inner)])
                    seats.extend(ring)
            if transformed:
                for axis, angle in [((0, 0, 1), 63), ((0, 1, 0), -41), ((1, 0, 0), 27)]:
                    occ.rotate(volumes+seats, 0, 0, 0, *axis, np.deg2rad(angle))
                occ.translate(volumes+seats, 17.341, -83.912, 41.607)
            imprinted, _ = occ.fragment(volumes, seats)
            volumes = [v for v in imprinted if v[0] == 3]
        else:
            volumes = occ.importShapes(str(step))
        assert len(volumes) == (9 if case == 6 else 1) and all(d == 3 for d, _ in volumes)
        if case == 6:
            parts, descendants = occ.fragment(volumes[:1], volumes[1:])
            assert len([p for p in parts if p[0] == 3]) == 9
            assert all(len([d for d in row if d[0] == 3]) == 1 for row in descendants)
        occ.synchronize()
        for option, value in {"Mesh.MeshSizeMin": h, "Mesh.MeshSizeMax": h, "Mesh.Algorithm3D": 10,
                              "Mesh.MeshSizeFromCurvature": 0, "General.NumThreads": 1}.items():
            gmsh.option.setNumber(option, value)
        if case == 6:
            # A 4 mm shank has only 0.2 mm radial clearance. Resolve the two
            # concentric skins before HXT inserts its linear PLC tetrahedra.
            gmsh.option.setNumber("Mesh.MinimumCircleNodes", 32)
            gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 32)
            gmsh.option.setNumber("Mesh.MeshSizeMin", min(h, .75))
        gmsh.model.mesh.generate(3)
        if chord_limit is not None:
            bisect_long_chords(chord_limit)
        gmsh.model.mesh.setOrder(2)
        gmsh.model.mesh.optimize("HighOrder")
        types, tags, connectivity = gmsh.model.mesh.getElements(3)
        assert list(types) == [11] and len(tags[0])
        assert min(gmsh.model.mesh.getElementQualities(tags[0], "minDetJac")) > 0
        all_ids, points, _ = gmsh.model.mesh.getNodes()
        order = np.argsort(all_ids)
        sorted_ids, points = all_ids[order], points.reshape(-1, 3)[order]
        used = np.unique(connectivity[0])
        xyz = points[np.searchsorted(sorted_ids, used)]
        block = CellBlock(11, 1, (), tags[0], np.searchsorted(used, connectivity[0].reshape(-1, 10)))
        return Mesh(xyz, used, [block])
    finally:
        gmsh.finalize()


def _write_reference_ccx(path, mesh, analysis):
    with path.open("w", encoding="ascii") as deck:
        deck.write("*NODE,NSET=ALLN\n")
        for n, p in zip(mesh.node_tags, mesh.xyz):
            deck.write(f"{n},{p[0]:.12e},{p[1]:.12e},{p[2]:.12e}\n")
        deck.write("*ELEMENT,TYPE=C3D10,ELSET=BODY\n")
        block, = mesh.blocks
        for eid, nodes in zip(block.tags, mesh.node_tags[_native_block(block)]):
            deck.write(",".join(map(str, (eid, *nodes)))+"\n")
        deck.write("*MATERIAL,NAME=STEEL\n*ELASTIC\n210000.,0.3\n"
                   "*SOLID SECTION,ELSET=BODY,MATERIAL=STEEL\n*STEP\n*STATIC\n*BOUNDARY\n")
        for group in analysis.supports.values():
            for n in group:
                deck.write(f"{n},1,3,0.\n")
        deck.write("*CLOAD\n")
        for n, vector in analysis.forces.items():
            for dof, value in enumerate(vector, 1):
                if value:
                    deck.write(f"{n},{dof},{value:.12e}\n")
        deck.write("*EL PRINT,ELSET=BODY\nS\n*NODE PRINT,NSET=ALLN\nU,RF\n*END STEP\n")


def _sha256_file(path):
    import hashlib

    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _reference_identity(case, step, h, transformed):
    import gmsh
    import hashlib
    import shutil

    payload = Path(step).read_bytes().replace(b"\r\n", b"\n").split(b"DATA;", 1)[1]
    executable = shutil.which("ccx")
    if executable:
        sha = _sha256_file(executable)
    else:
        assert os.name == "nt", "Install CalculiX 2.21 for the industrial reference solves."
        sha = subprocess.check_output(
            ["wsl", "-d", "Ubuntu", "-e", "sh", "-c", 'sha256sum "$(command -v ccx)"'],
            text=True, timeout=30,
        ).split()[0]
    assert len(sha) == 64 and all(c in "0123456789abcdef" for c in sha)
    return {"case": case, "target_mm": h, "transformed": bool(transformed),
            "step_data_sha256": hashlib.sha256(payload).hexdigest(),
            "referee_sha256": _sha256_file(__file__), "ccx_sha256": sha,
            "gmsh": gmsh.__version__, "numpy": np.__version__, "refinement_ratio": float(np.sqrt(2))}


def _pack_response(values):
    return {"displacement": values.displacement.tolist(), "gauge_mises": values.gauge_mises,
            "reactions": {k: v.tolist() for k, v in values.reactions.items()}}


def _unpack_response(row):
    return _Response(np.asarray(row["displacement"]), float(row["gauge_mises"]),
                     {k: np.asarray(v) for k, v in row["reactions"].items()})


def _assert_native_supports(cards, target, supports):
    """Resolve native restraints to individual zero-translation degrees of freedom."""
    expected = {(node, k) for nodes in supports.values() for node in nodes for k in (1, 2, 3)}
    fixed, sets = set(), {}
    for key, rows in cards:
        if target == "calculix":
            keyword = key.split(",")[0]
            args = _ccx_params(key)
            if keyword in ("*NODE", "*NSET") and "NSET" in args:
                members = sets.setdefault(args["NSET"], set())
                for row in rows:
                    tokens = [v.strip().upper() for v in row.split(",") if v.strip()]
                    if keyword == "*NODE":
                        members.add(int(tokens[0]))
                    elif "GENERATE" in key:
                        low, high, *stride = map(int, tokens)
                        members.update(range(low, high+1, stride[0] if stride else 1))
                    else:
                        for v in tokens:
                            members.update([int(v)] if v.isdecimal() else sets[v])
            if keyword == "*BOUNDARY":
                for row in rows:
                    fields = [v.strip().upper() for v in row.split(",")]
                    nodes = [int(fields[0])] if fields[0].isdecimal() else sets[fields[0]]
                    lo = int(fields[1])
                    hi = int(fields[2]) if len(fields)>2 and fields[2] else lo
                    assert len(fields) < 4 or not fields[3] or float(fields[3]) == 0.
                    fixed.update((int(n), k) for n in nodes for k in range(lo, hi+1))
        elif key.startswith("/GRNOD/NODE/"):
            sets[int(key.split("/")[3])] = {int(row[i:i+10]) for row in rows[1:]
                                            for i in range(0, len(row.rstrip()), 10) if row[i:i+10].strip()}
    if target == "opencourant":
        for key, rows in cards:
            if key.startswith("/BCS/"):
                row = rows[1]
                node_group = int(row[20:30])
                assert "1" not in row[7:10], "unexpected rotational restraint"
                axes = [i+1 for i, flag in enumerate(row[3:6]) if flag == "1"]
                fixed.update((n, k) for n in sets[node_group] for k in axes)
    assert fixed == expected, f"native support DOFs differ: {len(fixed ^ expected)}"


def _tet_edge_lengths(mesh):
    conn = mesh.blocks[0].conn
    longest = np.zeros(len(conn))
    for a, b in _TET_EDGES:
        chords = mesh.xyz[conn[:, a]] - mesh.xyz[conn[:, b]]
        np.maximum(longest, np.linalg.norm(chords, axis=1), out=longest)
    return np.percentile(longest, [50, 95, 100]).tolist()


def _recover_reference_level(level, folder, case, transformed):
    """Recompute measurements from the actual FEM input and DAT on a cold cache hit."""
    inp = folder / level["files"]["input"]["path"]
    dat = folder / level["files"]["dat"]["path"]
    cards = list(_native_cards(_native_lines(inp, "calculix"), "calculix"))
    xyz, cells, types = _mesh_from_cards(cards, "calculix")
    assert set(types.values()) == {"C3D10"} and len(cells) == level["tet10"]
    ids = np.array(sorted(xyz))
    assert len(ids) == level["nodes"]
    eids = np.array(sorted(cells))
    native_conn = np.asarray([cells[int(e)] for e in eids])
    # This edge permutation is its own inverse (last two midside slots exchange).
    conn = np.searchsorted(ids, native_conn[:, _NATIVE_SLOTS[11]])
    mesh = Mesh(np.asarray([xyz[int(n)] for n in ids]), ids, [CellBlock(11, 1, (), eids, conn)])
    np.testing.assert_allclose(_tet_edge_lengths(mesh), level["longest_chord_mm_p50_p95_max"], rtol=1e-9)
    u, rf, stress = _read_ccx_dat(dat)
    assert all(len(s) == 4 for s in stress.values()), "incomplete C3D10 native quadrature output"
    fields = NativeFields(xyz, cells, types, u, rf, stress, _ccx_applied_load(cards), {})
    analysis = _analysis(case, mesh, transformed)
    _assert_native_supports(cards, "calculix", analysis.supports)
    return _grade_native_fields(case, mesh, analysis, fields)


def _read_reference_cache(folder, identity):
    import json

    manifest_path = folder / "reference.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf8"))
    assert manifest["identity"] == identity
    levels = manifest["levels"]
    assert 2 <= len(levels) <= 5
    marker = (str(manifest_path.resolve()), _sha256_file(manifest_path))
    previous = None
    for i, level in enumerate(levels):
        assert 0 < level["h_mm"] <= identity["target_mm"]*.5
        assert level["h_mm"] == levels[0]["h_mm"]/np.sqrt(2.)**i
        assert 0 < level["longest_chord_mm_p50_p95_max"][-1] <= identity["target_mm"]*.5
        assert set(level["files"]) == {"input", "dat", "log"}
        if i:
            assert level["tet10"] > levels[i-1]["tet10"] and level["nodes"] > levels[i-1]["nodes"]
            assert level["files"]["input"]["sha256"] != levels[i-1]["files"]["input"]["sha256"]
        for record in level["files"].values():
            file = (folder / record["path"]).resolve()
            assert file.is_relative_to(folder.resolve())
            assert _sha256_file(file) == record["sha256"], f"altered reference evidence: {file}"
        values = _unpack_response(level["response"])
        if marker not in _SOLVED_REFERENCES:
            log = (folder / level["files"]["log"]["path"]).read_text(errors="replace")
            assert "CalculiX Version 2.21," in log and "Job finished" in log
            assert "*WARNING" not in log.upper() and "*ERROR" not in log.upper()
            recovered = _recover_reference_level(level, folder, identity["case"], identity["transformed"])
            # Regrading uses FEM coordinates rounded to CalculiX's input field precision.
            assert max(_response_errors(values, recovered).values()) < 1e-7
        if previous:
            deltas = _response_errors(previous, values)
            assert deltas == level["change_from_previous"]
        previous = values
    assert max(deltas.values()) < .01, f"unconverged reference: {deltas}"
    _SOLVED_REFERENCES[marker] = True
    return previous, manifest


def prepare_reference(case, output_dir):
    """Generate an engine-independent reference or verify its persisted native evidence."""
    import tempfile

    assert case in _GAUGE
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    inputs = root / f"input-{case}-{_sha256_file(__file__)[:16]}"
    if not inputs.exists():
        stage = Path(tempfile.mkdtemp(prefix=f"input-{case}-", dir=root))
        step = write_step(case, stage)
        (stage/"input.sha256").write_text(_sha256_file(step), encoding="ascii")
        try:
            stage.rename(inputs)
        except OSError:
            if not inputs.is_dir():
                raise
    step, = inputs.glob("*.step")
    assert _sha256_file(step) == (inputs/"input.sha256").read_text(encoding="ascii")
    inspect_cad(step, case, False)
    _, manifest, folder = _reference_solution(case, step, TARGET_MM[case], root, False)
    return {"step": str(step.resolve()), "cache": str(folder.resolve()), **manifest}


def _reference_solution(case, step, h, directory, transformed):
    """Publish only after two solved grids agree on every monitored response."""
    import hashlib
    import json
    import tempfile

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    identity = _reference_identity(case, step, h, transformed)
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    destination = directory / key
    if destination.is_dir():
        values, manifest = _read_reference_cache(destination, identity)
        return values, manifest, destination
    stage = Path(tempfile.mkdtemp(prefix=f"partial-{case}-", dir=directory))
    previous = None
    levels = []
    # An HXT size field is a target. Find a grid satisfying the prescribed
    # *realized* longest corner chord before paying for a native solve.
    cap = h * .5
    first_size = cap
    sizing = []
    for _ in range(5):
        mesh = _tet_reference_mesh(case, step, first_size, transformed, chord_limit=first_size)
        lengths = _tet_edge_lengths(mesh)
        sizing.append({"nominal_h_mm": first_size, "max_corner_chord_mm": lengths[-1]})
        if lengths[-1] <= cap:
            break
        first_size *= .95*cap/lengths[-1]
        del mesh
    else:
        raise AssertionError(f"reference size field missed physical chord limit {cap} mm: {sizing}")
    for level in range(5):
        size = first_size / (np.sqrt(2.)**level)
        folder = stage / f"grid-{level}"
        folder.mkdir()
        if level:
            mesh = _tet_reference_mesh(case, step, size, transformed, chord_limit=first_size)
            lengths = _tet_edge_lengths(mesh)
        assert lengths[-1] <= cap, f"reference grid exceeds maximum physical chord {cap} mm: {lengths}"
        analysis = _analysis(case, mesh, transformed)
        deck = folder / "reference.inp"
        _write_reference_ccx(deck, mesh, analysis)
        response = _grade_native_fields(case, mesh, analysis, run_native_fields(deck, "calculix"))
        dat, = folder.glob("native-*/reference.dat")
        files = {"input": dat.with_suffix(".inp"), "dat": dat, "log": dat.parent / "ccx.log"}
        errors = _response_errors(previous, response) if previous else {}
        if levels:
            assert len(mesh.blocks[0].tags) > levels[-1]["tet10"] and len(mesh.xyz) > levels[-1]["nodes"]
        levels.append({"h_mm": float(size), "tet10": len(mesh.blocks[0].tags), "nodes": len(mesh.xyz),
                       "longest_chord_mm_p50_p95_max": lengths,
                       "response": _pack_response(response), "change_from_previous": errors,
                       "files": {n: {"path": p.relative_to(stage).as_posix(), "sha256": _sha256_file(p)}
                                 for n, p in files.items()}})
        del mesh, analysis
        manifest = {"identity": identity, "sizing_trials": sizing, "levels": levels}
        (stage / "reference.json").write_text(json.dumps(manifest, indent=2), encoding="utf8")
        if errors and max(errors.values()) < .01:
            try:
                stage.rename(destination)
            except OSError:
                if not destination.is_dir():
                    raise
                values, manifest = _read_reference_cache(destination, identity)
                return values, manifest, destination
            marker = (str((destination/"reference.json").resolve()), _sha256_file(destination/"reference.json"))
            _SOLVED_REFERENCES[marker] = True
            return response, manifest, destination
        previous = response
    raise AssertionError(f"C3D10 refinement did not converge below 1%: {errors}; evidence in {stage}")


def audit_solver_e2e(case, step, mesh, result, target_size, solver_target, output_dir, cache_dir,
                     *, transformed=False, tied=False, compare_reference=True):
    """Export the analysis on the delivered mesh using public nodal IDs and physical inputs.

    export_analysis returns the exact runnable .inp or _0000.rad. The analysis needs
    all displacements and support reactions, all element stresses, the final applied
    loads, and the native explicit energy histories. Units are N, mm, Mg and s.
    """
    analysis = _analysis(case, mesh, transformed)
    deck = Path(result.export_analysis(
        Path(output_dir), support_nodes=analysis.supports, nodal_forces=analysis.forces,
        young_modulus=210000., poisson_ratio=.3, mass_density=7.85e-9,
        shell_thickness_mm=2.5 if case == 8 else None,
    ))
    assert deck.is_file() and deck.resolve().is_relative_to(Path(output_dir).resolve())
    cards = list(_native_cards(_native_lines(deck, solver_target), solver_target))
    _assert_native_supports(cards, solver_target, analysis.supports)
    del cards
    master_faces = audit_exported_ties(deck, solver_target, mesh) if tied else None
    fields = run_native_fields(deck, solver_target)
    candidate = _grade_native_fields(case, mesh, analysis, fields)
    if tied:
        assert master_faces
        audit_tie_jumps(mesh, fields, master_faces=master_faces)
    if not compare_reference:
        # The candidate deck, its native solve and field grading are complete;
        # only the fine C3D10 reference comparison is left to the full test.
        return candidate
    reference, _, _ = _reference_solution(case, step, target_size, cache_dir, transformed)
    errors = _response_errors(candidate, reference)
    assert errors["displacement"] < .03 and errors["gauge_stress"] < .05, errors
    assert all(errors[name] < .05 for name in analysis.supports), errors


# --- Native solver output ---


@dataclass(frozen=True)
class NativeFields:
    """Native IDs throughout. Stress components are xx, yy, zz, xy, xz, yz."""

    coordinates: dict
    connectivity: dict
    cell_types: dict
    displacement: dict
    reaction: dict
    stress: dict
    external: dict
    rotation_reaction: dict
    current_shell_coordinates: dict | None = None


_CCX_ARITY = {
    "C3D4": 4, "C3D6": 6, "C3D8": 8, "C3D8I": 8, "C3D10": 10,
    "C3D15": 15, "C3D20": 20, "S3": 3, "S4": 4, "S6": 6, "S8": 8,
}
_RAD_SHAPES = {
    "BRICK": "C3D8", "BRIC20": "C3D20", "TETRA4": "C3D4",
    "TETRA10": "C3D10", "SHELL": "S4", "SH3N": "S3",
}


def _native_lines(path, target, stage=None, parents=()):
    """Expand native INCLUDEs and optionally stage exact source bytes in a fresh run."""
    import re
    import shutil

    path = Path(path).resolve()
    assert path not in parents, ("cyclic INCLUDE", path, parents)
    if stage is not None:
        stage.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, stage)
    lines = iter(path.read_text(encoding="utf-8-sig").splitlines())
    for line in lines:
        name = None
        if target == "calculix" and re.match(r"^\s*\*INCLUDE\s*,", line, re.I):
            name = re.search(r"\bINPUT\s*=\s*([^,]+)", line, re.I)[1]
        elif target == "opencourant" and re.match(r"^\s*#INCLUDE\b", line, re.I):
            pieces = line.strip().split(maxsplit=1)
            name = pieces[1] if len(pieces) > 1 else next(lines)
        if name is None:
            yield line
            continue
        name = name.strip().strip("\042'")
        relative = Path(name)
        assert not relative.is_absolute() and ".." not in relative.parts, ("nonportable INCLUDE", name)
        yield from _native_lines(
            path.parent / relative, target, stage.parent / relative if stage else None, (*parents, path)
        )


def _native_cards(lines, target):
    """Yield keyword and data rows, retaining RAD fixed-field alignment."""
    head, rows = "", []
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "**", "$")):
            continue
        if stripped.startswith("*" if target == "calculix" else "/"):
            if head:
                yield head, rows
            head, rows = stripped.upper(), []
        else:
            rows.append(line)
    if head:
        yield head, rows


def _ccx_params(head):
    return dict(part.strip().split("=", 1) for part in head.split(",")[1:] if "=" in part)


def _mesh_from_cards(cards, target):
    nodes, cells, kinds = {}, {}, {}
    part_prop, solid_prop, shell_prop, rad_part = {}, {}, {}, {}

    def add_element(eid, ids, kind):
        assert eid > 0 and eid not in cells
        assert len(set(ids)) == len(ids) == _CCX_ARITY[kind], (kind, eid, ids)
        cells[eid], kinds[eid] = tuple(ids), kind

    for head, rows in cards:
        if target == "calculix":
            key = head.split(",")[0]
            if key == "*NODE":
                for row in rows:
                    n, *xyz = row.split(",")
                    n = int(n)
                    assert n > 0 and n not in nodes and len(xyz) == 3
                    nodes[n] = np.array(xyz, float)
            if key != "*ELEMENT":
                continue
            kind = _ccx_params(head)["TYPE"]
            assert kind in _CCX_ARITY, ("unsupported CalculiX element", kind)
            data = []
            for row in rows:
                data.extend(int(x) for x in row.split(",") if x.strip())
                if len(data) >= _CCX_ARITY[kind] + 1:
                    add_element(data[0], data[1:], kind)
                    data = []
            assert not data, (kind, "truncated connectivity")
            continue

        key = head.split("/")[1]
        assert key not in {"PYRA5", "PENTA6", "PENTA15", "SH4N"}, ("unsupported RAD element", head)
        if key == "NODE":
            for row in rows:
                n = int(row[:10])
                assert n > 0 and n not in nodes
                nodes[n] = np.array([row[10+i*20:30+i*20] for i in range(3)], float)
        if key == "PART":
            part_prop[int(head.split("/")[2])] = int(rows[1][:10])
        if key == "PROP" and head.split("/")[2] in {"SOLID", "SHELL", "TYPE1", "TYPE14"}:
            family = head.split("/")[2]
            props = shell_prop if family in ("SHELL", "TYPE1") else solid_prop
            props[int(head.split("/")[3])] = int(rows[1][:10].strip() or 0)
        if key in _RAD_SHAPES:
            kind, data = _RAD_SHAPES[key], []
            for row in rows:
                data.extend(int(row[j:j+10]) for j in range(0, len(row.rstrip()), 10)
                            if row[j:j+10].strip())
                if len(data) >= _CCX_ARITY[kind] + 1:
                    eid, *ids = data
                    if key == "BRIC20":
                        ids = ids[:12] + ids[16:20] + ids[12:16]
                    add_element(eid, ids, kind)
                    rad_part[eid] = int(head.split("/")[2])
                    data = []
            assert not data, (head, "truncated connectivity")
    assert nodes and cells and all(np.isfinite(x).all() for x in nodes.values())
    assert all(node in nodes for ids in cells.values() for node in ids)
    for eid, part in rad_part.items():
        if kinds[eid] in ("S3", "S4"):
            assert shell_prop[part_prop[part]] == 24, (part, "Ishell must be 24")
        if kinds[eid] == "C3D20":
            assert solid_prop[part_prop[part]] == 16, (part, "Isolid must be 16")
    return nodes, cells, kinds


def native_mesh_geometry(deck, target):
    return _mesh_from_cards(_native_cards(_native_lines(deck, target), target), target)


def _oriented_tie_face(nodes):
    """Canonical cyclic start, retaining the outward winding and quadratic edge roles."""
    nodes = tuple(map(int, nodes))
    n = 3 if len(nodes) in (3, 6) else 4
    assert len(nodes) in {3, 4, 6, 8} and len(set(nodes)) == len(nodes)
    i = nodes[:n].index(min(nodes[:n]))
    mid = nodes[n:]
    return nodes[i:n] + nodes[:i] + mid[i:] + mid[:i]


def _ccx_tie_groups(cards, geometry):
    _, cells, kinds = geometry
    nsets, elsets, surfaces = {}, {}, {}

    def expand(name, groups):
        return {int(name)} if name.isdecimal() else groups[name]

    for head, rows in cards:
        key, args = head.split(",")[0], _ccx_params(head)
        if key in {"*NSET", "*ELSET"}:
            groups = elsets if key == "*ELSET" else nsets
            members = groups.setdefault(args[key[1:]], set())
            for row in rows:
                values = [v.strip().upper() for v in row.split(",") if v.strip()]
                if "GENERATE" in head:
                    a, b, *stride = map(int, values)
                    members.update(range(a, b+1, stride[0] if stride else 1))
                else:
                    for v in values:
                        members.update(expand(v, groups))
        if key == "*NODE" and "NSET" in args:
            nsets.setdefault(args["NSET"], set()).update(int(row.split(",")[0]) for row in rows)
        if key == "*ELEMENT" and "ELSET" in args:
            # A trailing comma continues an element's node list onto the next line.
            continued = False
            members = elsets.setdefault(args["ELSET"], set())
            for row in rows:
                if not continued:
                    members.add(int(row.split(",")[0]))
                continued = row.rstrip().endswith(",")
        if key == "*SURFACE":
            name = args["NAME"]
            nodal = args.get("TYPE", "ELEMENT") == "NODE"
            assert name not in surfaces
            surfaces[name] = nodal, rows

    def surface(name):
        nodal, rows = surfaces[name]
        found = set()
        for row in rows:
            names = [v.strip().upper() for v in row.split(",")]
            if nodal:
                found.update(expand(names[0], nsets))
                continue
            assert len(names) == 2 and names[1].startswith("S")
            side = int(names[1][1:]) - 1
            for eid in expand(names[0], elsets):
                ids, kind = cells[eid], kinds[eid]
                n, edges = {"C3D4": (4, _TET_EDGES), "C3D10": (4, _TET_EDGES),
                            "C3D8": (8, _HEX_EDGES), "C3D8I": (8, _HEX_EDGES),
                            "C3D20": (8, _HEX_EDGES), "C3D6": (6, _WEDGE_EDGES),
                            "C3D15": (6, _WEDGE_EDGES)}[kind]
                assert 0 <= side < len(FACE_CORNERS[n])
                cycle = FACE_CORNERS[n][side]
                face = [ids[i] for i in cycle]
                if len(ids) > n:
                    mids = {frozenset(edge): ids[n+i] for i, edge in enumerate(edges)}
                    face.extend(mids[frozenset((a,b))] for a,b in zip(cycle, cycle[1:]+cycle[:1]))
                found.add(_oriented_tie_face(face))
        return nodal, found

    for head, rows in cards:
        if head.split(",")[0] != "*TIE":
            continue
        for row in rows:
            secondary, main = (field.strip().upper() for field in row.split(","))
            nodal, members = surface(secondary)
            main_nodal, facets = surface(main)
            assert not main_nodal
            yield members if nodal else {n for face in members for n in face}, facets


def _rad_tie_groups(cards):
    node_groups, segments = {}, {}
    for head, rows in cards:
        if head.startswith("/GRNOD/NODE/"):
            n = int(head.split("/")[3])
            assert n not in node_groups
            node_groups[n] = {int(row[i:i+10]) for row in rows[1:]
                              for i in range(0, len(row.rstrip()), 10) if row[i:i+10].strip()}
        elif head.startswith("/SURF/SEG/"):
            n = int(head.split("/")[3])
            assert n not in segments
            segments[n] = set()
            for row in rows[1:]:
                segment, *ids = [int(row[i:i+10]) for i in range(0, len(row.rstrip()), 10)]
                assert segment > 0 and len(ids) == 4, "expected labelled, ordered RAD master quad"
                face = _oriented_tie_face(ids)
                assert face not in segments[n]
                segments[n].add(face)
    for head, rows in cards:
        if head.startswith("/INTER/TYPE2/"):
            line = rows[1]
            group, main, ignore, spotflag = [int(line[i:i+10].strip() or "0") for i in (0,10,20,30)]
            assert ignore == 0 and spotflag == 1, ("unsupported F0 TYPE2 settings", ignore, spotflag)
            yield node_groups[group], segments[main]


def audit_exported_ties(deck, target, mesh):
    """Resolve the actual native tie definitions and match them to mesh-side contacts."""
    import gmsh

    cards = list(_native_cards(_native_lines(deck, target), target))
    groups = list(_ccx_tie_groups(cards, _mesh_from_cards(cards, target))
                  if target == "calculix" else _rad_tie_groups(cards))
    index = {int(tag): i for i, tag in enumerate(mesh.node_tags)}
    master_faces = set()
    for _, main in groups:
        for face in main:
            assert len(face) in (4, 8), "the structural master must be a quadrilateral"
            master_faces.add(frozenset(index[node] for node in face[:4]))
    owns = not gmsh.isInitialized()
    if owns:
        gmsh.initialize([], readConfigFiles=False)
    try:
        contacts = []
        links, _ = _tie_geometry(mesh.xyz, boundary_faces(mesh), require_all=False,
                                 contacts=contacts, master_faces=master_faces)
    finally:
        if owns:
            gmsh.finalize()
    assert links and contacts, "no physical master/slave overlap"
    tags = mesh.node_tags
    expected = {_oriented_tie_face(tags[master]) for master, _ in contacts}
    expected_nodes = {int(tags[n]) for _, face in contacts for n in face}
    candidates = {}
    for n, face, _ in links:
        candidates.setdefault(int(tags[n]), set()).add(_oriented_tie_face(tags[face]))
    assigned, masters = set(), set()
    for secondary, main in groups:
        assert secondary and main and not (assigned & secondary), "empty or redundant native tie"
        assert main <= expected, "exported master is outside the interface or has wrong winding"
        assert all(candidates.get(n, set()) & main for n in secondary), "slave misses its named master"
        assigned.update(secondary)
        masters.update(main)
    assert expected_nodes == assigned, ("omitted or extraneous native slave nodes", expected_nodes ^ assigned)
    assert expected == masters, ("incomplete native master surface", expected ^ masters)
    return master_faces


def _ccx_applied_load(cards):
    """Resolve the exported nodal static load in the native basic coordinate frame."""
    sets, applied = {}, {}
    for head, rows in cards:
        key, args = head.split(",")[0], _ccx_params(head)
        if key in {"*NODE", "*NSET"} and "NSET" in args:
            members = sets.setdefault(args["NSET"], set())
            for row in rows:
                fields = [x.strip().upper() for x in row.split(",") if x.strip()]
                if key == "*NODE":
                    members.add(int(fields[0]))
                elif "GENERATE" in head:
                    a, b, k = map(int, fields)
                    members.update(range(a, b + 1, k))
                else:
                    for value in fields:
                        members.update([int(value)] if value.isdecimal() else sets[value])
        if key == "*BOUNDARY":
            for row in rows:
                fields = row.split(",")
                last = fields[2] if len(fields) >= 3 and fields[2].strip() else fields[1]
                assert 1 <= int(fields[1]) <= int(last) <= 3
        if key == "*CLOAD":
            assert "AMPLITUDE" not in args, "benchmark uses a single static end load"
            for row in rows:
                selector, axis, force = (x.strip().upper() for x in row.split(","))
                for node in ([int(selector)] if selector.isdecimal() else sets[selector]):
                    assert 1 <= int(axis) <= 3
                    applied.setdefault(node, np.zeros(3))[int(axis)-1] += float(force)
    return applied


def _read_ccx_dat(path):
    import re

    names = {"stresses": {}, "displacements": {}, "forces": {}}
    pattern = re.compile(r"^\s*(stresses|displacements|forces)\s+\(.*?\).*?\btime\s+(\S+)", re.I)
    final_time = None
    with path.open(encoding="ascii", errors="strict") as stream:
        section = None
        for line in stream:
            header = pattern.match(line)
            if header:
                section = header[1].lower()
                t = float(header[2].upper().replace("D", "E"))
                assert final_time is None or t >= final_time, "unexpected load step in native DAT"
                if t != final_time:
                    for table in names.values():
                        table.clear()
                    final_time = t
                continue
            if not section or not line.strip():
                continue
            fields = line.split()
            if not fields[0].isdigit():
                section = None
                continue
            width = 6 if section == "stresses" else 3
            offset = 2 if section == "stresses" else 1
            key = tuple(map(int, fields[:offset]))
            values = np.asarray([float(s.upper().replace("D", "E")) for s in fields[offset:offset+width]])
            assert len(values) == width and np.isfinite(values).all()
            if key in names[section]:
                np.testing.assert_array_equal(names[section][key], values)
            names[section][key] = values
    assert final_time is not None and final_time > 0 and all(names.values()), "missing final U,RF,S in DAT"
    stress = {}
    for (eid, ip), tensor in names["stresses"].items():
        stress.setdefault(eid, {})[ip] = tensor
    return (
        {n: v for (n,), v in names["displacements"].items()},
        {n: v for (n,), v in names["forces"].items()},
        {e: np.asarray([ips[i] for i in sorted(ips)]) for e, ips in stress.items()},
    )


def _native_process(argv, folder, log_name, env=None):
    """Stream solver logs to disk. Keep failed cases available beside the exported deck."""
    log_path = folder / log_name
    with log_path.open("wb") as log:
        result = subprocess.run(argv, cwd=folder, env=env, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, timeout=1800)
    output = log_path.read_text(encoding="utf-8", errors="replace")
    assert result.returncode == 0, (log_path, output[-2500:])
    return output


def _native_ccx(deck, geometry, cards):
    import re
    from calculix_runner import ccx_command

    folder = deck.parent
    command = ccx_command(folder, deck.stem)
    if command[0] == "wsl":
        command[-3:-3] = ["timeout", "-k", "10s", "29m"]
    log = _native_process(command, folder, "ccx.log", dict(os.environ, OMP_NUM_THREADS="1"))
    assert re.search(r"CalculiX Version 2\.21\b", log, re.I) and "Job finished" in log
    assert not re.search(r"\*(?:WARNING|ERROR)|WarnNodeMissMasterIntersect", log, re.I), folder
    u, rf, stress = _read_ccx_dat(deck.with_suffix(".dat"))
    xyz, cells, kinds = geometry
    assert set(u) == set(xyz) and set(rf) == set(xyz) and set(stress) == set(cells)
    # S4/S8 are expanded internally to solid elements by CalculiX 2.21 (Workbench F0).
    points = {"C3D4": 1, "C3D10": 4, "C3D8": 8, "C3D8I": 8, "C3D20": 27,
              "C3D6": 2, "C3D15": 9, "S3": 2, "S6": 9, "S4": 8, "S8": 27}
    assert all(len(stress[e]) == points[k] for e, k in kinds.items())
    return NativeFields(xyz, cells, kinds, u, rf, stress, _ccx_applied_load(cards), {})


def _audit_rad_energies(folder, model, env, exe):
    """Use Engine listing percentages and the native global T01 energy histories."""
    import csv
    import re

    listing = (folder / f"{model}_0001.out").read_text(errors="replace")
    assert "NORMAL TERMINATION" in listing and "ERROR TERMINATION" not in listing
    assert not re.search(r"WARNING\s+ID\s*:", listing, re.I)
    header = re.search(r"(?m)^\s*CYCLE\s+TIME\s+TIME-STEP\s+ELEMENT\s+ERROR\s+I-ENERGY"
                       r"\s+K-ENERGY T\s+K-ENERGY R\s+EXT-WORK\s+MAS\.ERR", listing)
    assert header, "missing labelled error and mass-error columns"
    rows = [line.split() for line in listing[header.end():].splitlines()
            if re.match(r"^\s*\d+\s+[\d.ED+\-]+\s+[\d.ED+\-]+\s+\w+", line, re.I)
            and "%" in line]
    assert rows
    for row in rows:
        i = next(i for i, word in enumerate(row) if word.endswith("%"))
        assert abs(float(row[i][:-1])) < 2.0, ("energy error, percent", row)
        assert abs(float(row[i+5])) < 1e-4, ("relative mass error", row)
    time, dt = map(float, rows[-1][1:3])
    assert time > 0 and dt > 0
    _native_process([exe, model + "T01", "history"], folder, "history-converter.log", env)
    with (folder / "history.csv").open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.reader(stream)
        header = [s.strip().upper() for s in next(reader)]
        columns = [header.index(x) for x in ("TIME", "INTERNAL ENERGY", "HOURGLASS ENERGY",
                                             "KINETIC ENERGY", "ROTATION ENERGY")]
        data = np.asarray([[float(r[i]) for i in columns] for r in reader if r])
    assert len(data) >= 3 and np.isfinite(data).all() and (np.diff(data[:, 0]) > 0).all()
    loaded = data[:, 1] > 0
    assert loaded.any() and (data[:, 1] >= 0).all()
    assert (data[~loaded, 2] == 0).all()
    assert np.max(abs(data[loaded, 2]) / data[loaded, 1]) < .05, "hourglass energy / internal energy"
    settled = data[data[:, 0] >= .9 * time]
    assert len(settled) >= 2, "sample at least twice in the last 10% of the hold"
    assert abs(data[-1, 0] - time) <= max(2 * dt, .01 * time)
    _, ie, _, kt, kr = settled.T
    assert (ie > 0).all() and (kt >= 0).all() and (kr >= 0).all()
    assert np.max((kt + kr) / ie) < .01, "settled kinetic energy / internal energy"
    return time, dt


def _read_rad_animation(path, geometry, time, dt):
    from vtkmodules.util.numpy_support import vtk_to_numpy
    from vtkmodules.vtkIOLegacy import vtkUnstructuredGridReader

    reader = vtkUnstructuredGridReader()
    reader.SetFileName(str(path))
    reader.ReadAllScalarsOn()
    reader.ReadAllVectorsOn()
    reader.ReadAllTensorsOn()
    reader.Update()
    grid = reader.GetOutput()
    pd, cd = grid.GetPointData(), grid.GetCellData()

    def array(fields, name):
        a = fields.GetArray(name)
        assert a is not None, (path, name)
        result = vtk_to_numpy(a)
        assert np.isfinite(result).all(), (path, name)
        return result

    frame_time = array(grid.GetFieldData(), "TIME")[0]
    assert abs(frame_time - time) <= max(2 * dt, .01 * time), ("stale animation", frame_time, time)
    xyz, cells, kinds = geometry
    nids, eids = array(pd, "NODE_ID"), array(cd, "ELEMENT_ID")
    assert len(nids) == len(xyz) and set(nids) == set(xyz)
    assert len(eids) == len(cells) and set(eids) == set(cells)
    assert (array(cd, "EROSION_STATUS") == 1).all()
    u = array(pd, "Displacement")
    current_xyz = vtk_to_numpy(grid.GetPoints().GetData())
    np.testing.assert_allclose(current_xyz - u,
                               [xyz[n] for n in nids], rtol=2e-5, atol=2e-5)
    stress = {}
    for i in range(cd.GetNumberOfArrays()):
        field = cd.GetArrayName(i)
        if "STRESS" not in field.upper() or cd.GetArray(i).GetNumberOfComponents() != 9:
            continue
        tensors = array(cd, field).reshape(-1, 3, 3)
        for eid, tensor in zip(eids, tensors, strict=True):
            if (kinds[int(eid)].startswith("S")) != field.upper().startswith("2D"):
                continue
            assert eid not in stress, ("ambiguous membrane or solid stress", field, eid)
            stress[int(eid)] = tensor[[[0, 1, 2, 0, 0, 1]], [[0, 1, 2, 1, 2, 2]]]
    assert stress.keys() == cells.keys(), "request /ANIM/{BRICK,SHELL}/TENS/STRESS (MEMB for shells)"
    by_node = lambda values: dict(zip(nids.tolist(), values, strict=True))
    moments = by_node(array(pd, "Reaction_Moments")) if pd.HasArray("Reaction_Moments") else {}
    shell_kinds = set(kinds.values())
    has_qeph_shell = "S4" in shell_kinds and shell_kinds <= {"S3", "S4"}
    qeph_positions = by_node(current_xyz) if has_qeph_shell else None
    return NativeFields(xyz, cells, kinds, by_node(u), by_node(array(pd, "Reaction_Forces")),
                        stress, by_node(array(pd, "External_Forces")), moments, qeph_positions)


def _native_opencourant(deck, geometry):
    import hashlib
    import re

    folder, model = deck.parent, deck.stem.removesuffix("_0000")
    home = Path(os.environ["CAELAB_OPENCOURANT"]).resolve()
    programs = home / "exec"
    platform = "win64" if os.name == "nt" else "linux64"
    suffix = "_win64.exe" if os.name == "nt" else "_linux64_gf"
    libs = [home / "extlib" / f"{p}/{platform}" for p in ("hm_reader", "h3d/lib")]
    env = dict(os.environ, OPENCOURANT_PATH=str(home), OPENRADIOSS_PATH=str(home),
               RAD_CFG_PATH=str(home / "hm_cfg_files"), RAD_H3D_PATH=str(libs[-1]), OMP_NUM_THREADS="1")
    if os.name == "nt":
        env["KMP_STACKSIZE"] = "400m"
        env["PATH"] = os.pathsep.join([str(home / "extlib/intelOneAPI_runtime/win64"),
                                      *map(str, libs), os.environ["PATH"]])
        env.pop("OMP_STACKSIZE", None)
    else:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(map(str, libs))
        env["OMP_STACKSIZE"] = "400m"
    for stage, windows_digest, number in (
        ("starter", "606b8d9785bb79305ede5e1467fff6e07331678ae619fe9d4e118df6c5c1309e", "0000"),
        ("engine", "7530cba04c5e73fa93167496d5e11476318084c84fff9c6b0dfccc35267a81a9", "0001"),
    ):
        exe = programs / f"{stage}{suffix}"
        digest = windows_digest if os.name == "nt" else os.environ[f"CAELAB_{stage.upper()}_SHA256"]
        with exe.open("rb") as stream:
            assert hashlib.file_digest(stream, "sha256").hexdigest() == digest, (stage, "expected F0 20261011")
        log = _native_process([exe, "-i", f"{model}_{number}.rad", "-nt", "1"], folder, stage + ".log", env)
        assert "NORMAL TERMINATION" in log and "ERROR TERMINATION" not in log
        assert not re.search(r"WARNING\s+(?:ID\s*:|#\d+)|[1-9]\d*\s+WARNING\(S\)", log, re.I)
        if stage == "starter":
            assert re.search(r"\b0\s+WARNING\(S\)", log) and list(folder.glob(model + "_0000*.rst"))
    t, dt = _audit_rad_energies(folder, model, env, programs / f"th_to_csv{suffix}")
    frames = {int(p.name[len(model) + 1:]): p for p in folder.glob(model + "A*")
              if re.fullmatch(re.escape(model) + r"A\d+", p.name)}
    assert len(frames) >= 2
    vtk = folder / "last.vtk"
    with vtk.open("wb") as stream:
        subprocess.run([programs / f"anim_to_vtk{suffix}", frames[max(frames)].name], cwd=folder,
                       env=env, stdout=stream, check=True, timeout=300)
    return _read_rad_animation(vtk, geometry, t, dt)


def run_native_fields(deck, target):
    """Execute untouched deck bytes in a clean directory without inherited result files."""
    import tempfile

    deck = Path(deck).resolve()
    assert target in ("calculix", "opencourant")
    if target == "calculix":
        assert deck.suffix.lower() == ".inp"
    else:
        assert deck.name.endswith("_0000.rad")
    run = Path(tempfile.mkdtemp(prefix="native-", dir=deck.parent))
    staged = run / deck.name
    cards = list(_native_cards(_native_lines(deck, target, staged), target))
    geometry = _mesh_from_cards(cards, target)
    if target == "calculix":
        return _native_ccx(staged, geometry, cards)
    engine = deck.with_name(deck.stem.removesuffix("_0000") + "_0001.rad")
    list(_native_lines(engine, target, run / engine.name))
    return _native_opencourant(staged, geometry)


# --- Runtime and scale guards ---

_RETIRED_V3 = {
    "hybrid_pyramid_free", "hybrid_grid_connectivity", "tet_shape_optimization",
    "axisymmetric_blocks", "select_core", "validate_tie_interfaces",
    "conformal_core", "_transition_template",
}
_OCTREE_APIS = {
    "setcompound", "meshcompound", "automaticmeshsizefield",
    "getelementbycoordinates", "getelementsbycoordinates",
}


def _sdk_call_check(api, args):
    name = api.replace("_", "").casefold()
    first = str(args[0]).casefold() if args else ""
    if name in _OCTREE_APIS:
        raise AssertionError(f"forbidden Gmsh API {api}")
    if name == "setnumber" and len(args) >= 2:
        if ((first == "mesh.algorithm" and args[1] == 11)
                or (first == "mesh.crossfieldclosestpoint" and args[1] != 1)):
            raise AssertionError(f"forbidden Gmsh option {args}")
    if name == "setalgorithm" and len(args) >= 3 and args[2] == 11:
        raise AssertionError("forbidden per-entity Mesh.Algorithm 11")
    if name == "optimize" and first == "quadquasistructured":
        raise AssertionError("forbidden QuadQuasiStructured optimizer")
    if name == "add" and first in ("automaticmeshsizefield", "octree"):
        raise AssertionError(f"forbidden Gmsh field {first}")


def _scan_v3_python(source, filename):
    import ast

    tree = ast.parse(source, filename)
    aliases = {}
    literals = {}

    def constant(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return literals.get(node.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = constant(node.left), constant(node.right)
            if type(left) is type(right) and isinstance(left, (int, float, str)):
                return left + right
        return None

    def name(node):
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        return ""

    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            components = [part.name for part in node.names]
            components.append(getattr(node, "module", "") or "")
            for module in components:
                assert not _RETIRED_V3.intersection(module.split(".")), (filename, module)
            for entry in node.names:
                aliases[entry.asname or entry.name] = entry.name.rsplit(".", 1)[-1]
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    literals[target.id] = constant(node.value)
                    aliases[target.id] = name(node.value)

    for node in ast.walk(tree):
        if isinstance(node, (ast.Attribute, ast.Name)):
            symbol = name(node)
            assert symbol not in _RETIRED_V3, (filename, node.lineno, symbol)
            _sdk_call_check(symbol, [])
        if not isinstance(node, ast.Call):
            continue
        symbol = name(node.func)
        args = [constant(arg) for arg in node.args]
        keywords = {kw.arg: constant(kw.value) for kw in node.keywords}
        parameters = {"setnumber": ("name", "value"), "setalgorithm": ("dim", "tag", "val"),
                      "optimize": ("method",), "add": ("fieldType",)}
        for parameter in parameters.get(symbol.replace("_", "").lower(), ())[len(args):]:
            args.append(keywords.get(parameter))
        # An unknown dynamic value is checked at the SDK boundary when run.
        if None not in args:
            _sdk_call_check(symbol, args)
        if symbol in ("getattr", "import_module", "__import__"):
            for arg in args:
                if isinstance(arg, str):
                    assert not _RETIRED_V3.intersection(arg.split(".")), (filename, arg)
                    _sdk_call_check(arg, [])


def assert_octree_free(source_roots=None):
    """Scan both V3 entry surfaces and native/geo sources reachable in the package."""
    import re

    if source_roots is None:
        package = Path(__file__).resolve().parents[1] / "src" / "caelab_prep"
        source_roots = (package / "application" / "mesher_v3.py",
                        package / "adapters" / "mesher_v3")
    sources = []
    for root in map(Path, source_roots):
        assert root.exists(), f"missing V3 source {root}"
        sources.extend(root.rglob("*") if root.is_dir() else [root])
    checked = 0
    for path in sources:
        if not path.is_file():
            continue
        if path.suffix == ".py":
            _scan_v3_python(path.read_text(encoding="utf-8-sig"), str(path))
        elif path.suffix.lower() in {".c", ".h", ".cpp", ".cxx", ".hpp", ".geo"}:
            source = path.read_text(encoding="utf-8-sig")
            source = re.sub(r"/\*.*?\*/|//[^\n]*", " ", source, flags=re.S)
            for pattern in (r"\b(?:MElementOctree|Octree|QuadQuasiStructured|automaticMeshSizeField)\b",
                            r"(?:meshCompound|set_?Compound|get_?Elements?_?By_?Coordinates)\s*\(",
                            r"Mesh\.Algorithm[\"']?\s*[,=]\s*11\b",
                            r"Mesh\.CrossFieldClosestPoint[\"']?\s*[,=]\s*0\b"):
                assert not re.search(pattern, source, re.I), (path, pattern)
        else:
            continue
        checked += 1
    assert checked > 0, "empty V3 source scan"


@contextmanager
def gmsh_runtime_guard(*, children=True, native_trace=None):
    """Intercept resolved SDK arguments, both public spellings, before V3 imports."""
    from contextlib import ExitStack
    from functools import wraps
    from inspect import signature
    from unittest.mock import patch
    import gmsh
    import re

    violations = []
    marker = os.environ.get("CAELAB_REFEREE_VIOLATION")
    logging_active = False

    def record(error):
        violations.append(str(error))
        active_marker = os.environ.get("CAELAB_REFEREE_VIOLATION")
        if active_marker:
            Path(active_marker).write_text(str(error), encoding="utf-8")

    def options():
        if gmsh.isInitialized():
            for key in ("Mesh.Algorithm", "Mesh.CrossFieldClosestPoint"):
                _sdk_call_check("setNumber", [key, gmsh.option.getNumber(key)])

    def observe_dispatch(function, args, kwargs, api):
        # Gmsh 4.15.2 reports the resolved method per entity, including
        # automatic transfinite selection and entity-level algorithm overrides.
        # Reading global options alone cannot distinguish either situation.
        owned = not logging_active and not gmsh.logger.get()
        if owned:
            gmsh.logger.start()
        start = len(gmsh.logger.get())
        verbosity = gmsh.option.getNumber("General.Verbosity")
        gmsh.option.setNumber("General.Verbosity", max(5, verbosity))
        try:
            if api == "recombine":
                assert gmsh.option.getNumber("Mesh.RecombinationAlgorithm") == 3, "forbidden recombiner"
            value = function(*args, **kwargs)
            lines = gmsh.logger.get()[start:]
            quad = {}
            for line in lines:
                surface = re.search(r"Meshing surface (\d+) \(([^)]*)\)", line)
                if surface:
                    tag, method = int(surface[1]), surface[2]
                    if method.endswith(", Frontal-Delaunay for Quads"):
                        quad[tag] = method
                    else:
                        assert method in ("Transfinite", "Extruded"), f"forbidden surface method: {line}"
                volume = re.search(r"Meshing volume \d+ \(([^)]*)\)", line)
                if volume:
                    assert volume[1] in ("Transfinite", "Extruded"), f"forbidden volume method: {line}"
                if re.search(r"3D Meshing \d+ volume", line):
                    assert gmsh.option.getNumber("Mesh.Algorithm3D") == 10, "forbidden residual fill (requires HXT)"
                assert "switching to MeshAdapt" not in line, f"forbidden surface fallback: {line}"
            if quad:
                assert gmsh.option.getNumber("Mesh.RecombinationAlgorithm") == 3, "forbidden recombiner"
                # A model with one recombined surface and one untouched
                # triangle surface must not qualify as the full-quad route.
                for tag in quad:
                    types = gmsh.model.mesh.getElementTypes(2, tag)
                    assert len(types) and all(gmsh.model.mesh.getElementProperties(t)[5] == 4
                                              for t in types), f"surface {tag} missed full-quad recombination"
            return value
        finally:
            gmsh.option.setNumber("General.Verbosity", verbosity)
            if owned:
                gmsh.logger.stop()

    def checked(api, function):
        sig = signature(function)

        @wraps(function)
        def intercepted(*args, **kwargs):
            nonlocal logging_active
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            try:
                _sdk_call_check(api, list(bound.arguments.values()))
                if api in ("generate", "recombine", "optimize"):
                    options()
                if api in ("generate", "recombine"):
                    return observe_dispatch(function, args, kwargs, api)
                value = function(*args, **kwargs)
                if api in ("start", "stop"):
                    logging_active = api == "start"
                if api in ("initialize", "merge", "open", "restoreDefaults", "parse"):
                    options()
                return value
            except AssertionError as exc:
                record(exc)
                raise

        return intercepted

    assert gmsh.__version__ == "4.15.2", "the SDK allowlist is version specific"
    options()
    with ExitStack() as stack:
        if children:
            import tempfile
            import textwrap
            bootstrap = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            # V3 may use a Python/Gmsh worker. Install the guards before any
            # application import there as well. site.py otherwise swallows
            # initialization errors, so a broken guard must terminate the child.
            (bootstrap / "sitecustomize.py").write_text(textwrap.dedent("""
                import os
                try:
                    import atexit
                    from mesher_v3_fixtures import gmsh_runtime_guard, _native_calls
                    _sdk_guard = gmsh_runtime_guard(children=False)
                    _sdk_guard.__enter__()
                    atexit.register(_sdk_guard.__exit__, None, None, None)
                    if "CAELAB_REFEREE_TRACE" in os.environ:
                        _native_guard = _native_calls(os.environ["CAELAB_REFEREE_TRACE"],
                                                      bytes.fromhex(os.environ["CAELAB_REFEREE_KEY"]))
                        _native_guard.__enter__()
                        atexit.register(_native_guard.__exit__, None, None, None)
                except BaseException:
                    import traceback
                    traceback.print_exc()
                    os._exit(91)
                """), encoding="utf-8")
            marker = str(bootstrap / "violation")
            env = {"PYTHONPATH": os.pathsep.join((str(bootstrap),
                    str(Path(__file__).resolve().parent), os.environ.get("PYTHONPATH", ""))),
                   "CAELAB_REFEREE_VIOLATION": marker}
            if native_trace is not None:
                trace_dir, key = native_trace
                env["CAELAB_REFEREE_TRACE"] = str(trace_dir)
                env["CAELAB_REFEREE_KEY"] = key.hex()
            stack.enter_context(patch.dict(os.environ, env))
        for owner, names in ((gmsh, ("initialize", "open", "merge")),
                             (gmsh.option, ("setNumber", "restoreDefaults")),
                             (gmsh.logger, ("start", "stop")),
                             (gmsh.parser, ("parse",)),
                             (gmsh.model.mesh.field, ("add",)),
                             (gmsh.model.geo.mesh, ("setAlgorithm",)),
                             (gmsh.model.mesh, ("setAlgorithm", "generate", "recombine", "optimize",
                                                "setCompound", "getElementByCoordinates",
                                                "getElementsByCoordinates"))):
            for canonical in names:
                snake = re.sub(r"(?<!^)(?=[A-Z])", "_", canonical).lower()
                wrapped = checked(canonical, getattr(owner, canonical))
                for spelling in {canonical, snake}:
                    if hasattr(owner, spelling):
                        stack.enter_context(patch.object(owner, spelling, wrapped))
        yield
        options()
        assert not violations, violations
        if marker and Path(marker).exists():
            raise AssertionError(Path(marker).read_text(encoding="utf-8"))


def guard_negative_control():
    """Reject each excluded route without ever executing the forbidden SDK call."""
    import gmsh
    import pytest

    for statement in (
        "gmsh.option.set_number('Mesh.Algorithm', 11)",
        "f = gmsh.option.setNumber\nf(name='Mesh.CrossFieldClosestPoint',value=0)",
        "gmsh.model.mesh.optimize('QuadQuasiStructured')",
        "gmsh.model.mesh.setCompound(2, [7])",
        "gmsh.model.mesh.field.add('AutomaticMeshSizeField')",
        "gmsh.model.mesh.get_element_by_coordinates(0.,0.,0.)",
        "from ..hybrid_grid_connectivity import select_core",
    ):
        with pytest.raises(AssertionError):
            _scan_v3_python(statement, "<forbidden control>")
    _scan_v3_python("gmsh.option.setNumber('Mesh.Algorithm', 8)", "<allowed control>")
    for owner, name, args in ((gmsh.option, "setNumber", ("Mesh.Algorithm", 11)),
                              (gmsh.option, "set_number", ("Mesh.CrossFieldClosestPoint", 0)),
                              (gmsh.model.geo.mesh, "set_algorithm", (2, 1, 11)),
                              (gmsh.model.mesh, "optimize", ("QuadQuasiStructured",)),
                              (gmsh.model.mesh, "set_compound", (2, [7])),
                              (gmsh.model.mesh.field, "add", ("AutomaticMeshSizeField",)),
                              (gmsh.model.mesh, "getElementByCoordinates", (0., 0., 0.))):
        with pytest.raises(AssertionError, match="forbidden"), gmsh_runtime_guard(children=False):
            getattr(owner, name)(*args)
    # A worker that catches an SDK exception must still fail the parent gate.
    with pytest.raises(AssertionError, match="forbidden"), gmsh_runtime_guard():
        subprocess.run([sys.executable, "-B", "-c",
                        "import gmsh\ntry: gmsh.option.setNumber('Mesh.Algorithm',11)"
                        "\nexcept AssertionError: pass"], check=True, capture_output=True)
    for route in ("transfinite", "blossom", "global-delaunay", "entity-delaunay",
                  "simple-recombine", "residual-delaunay", "hxt"):
        from contextlib import nullcontext
        expected = (nullcontext() if route in ("transfinite", "blossom", "hxt")
                    else pytest.raises(AssertionError, match="forbidden"))
        with _sdk() as sdk:
            sdk.model.add("route")
            occ = sdk.model.occ
            if route in ("transfinite", "residual-delaunay", "hxt"):
                occ.addBox(0, 0, 0, 1, 1, 1)
            else:
                occ.addRectangle(0, 0, 0, 1, 1)
            occ.synchronize()
            if route in ("residual-delaunay", "hxt"):
                # Independent, already-meshed triangular cavity surface.
                sdk.model.mesh.generate(2)
                sdk.option.setNumber("Mesh.Algorithm3D", 10 if route == "hxt" else 1)
            with expected, gmsh_runtime_guard(children=False):
                if route == "transfinite":
                    sdk.model.mesh.setTransfiniteAutomatic()
                if route in ("blossom", "simple-recombine", "entity-delaunay"):
                    sdk.option.setNumber("Mesh.Algorithm", 8)
                    sdk.option.setNumber("Mesh.RecombinationAlgorithm", 0 if route == "simple-recombine" else 3)
                    sdk.model.mesh.setRecombine(2, 1)
                if route == "entity-delaunay":
                    sdk.model.mesh.setAlgorithm(2, 1, 5)
                if route == "global-delaunay":
                    sdk.option.setNumber("Mesh.Algorithm", 5)
                sdk.model.mesh.generate(sdk.model.getDimension())
    import json
    import tempfile
    with tempfile.TemporaryDirectory() as trace:
        key = os.urandom(32)
        with _native_calls(trace, key):
            assert _native_operation("caelab_v3_kernel.dll", "mock_dispatch") is None
            assert _native_operation("unused.dll", "bvh_chords") is None
        with pytest.raises(AssertionError, match="no successful named"):
            _require_observed_native(trace, key)
        Path(trace, "native-42.json").write_text(json.dumps(["", '[42,{"gauss_audit":1}]']), "ascii")
        with pytest.raises(AssertionError):
            _require_observed_native(trace, key)


def _native_operation(library_name, symbol):
    if Path(str(library_name)).name.lower() in {"caelab_v3_kernel.dll", "libcaelab_v3_kernel.so"}:
        export = str(symbol).lower()
        for op in ("bvh_chords", "tet_opt", "quad_smooth", "bl_advance", "gauss_audit"):
            if export == op or export.endswith("_" + op):
                return op
    return None


@contextmanager
def _native_calls(trace_dir, key):
    """Observe named C ABI operations (void or zero-success status) at DLL resolution."""
    import ctypes
    import hmac
    import json
    from collections import Counter
    from contextlib import ExitStack
    from importlib.util import find_spec
    from unittest.mock import patch

    counts = Counter()
    original = ctypes.CDLL.__getitem__

    class CountedFunction:
        def __init__(self, function, operation):
            object.__setattr__(self, "_function", function)
            object.__setattr__(self, "_operation", operation)

        def __getattr__(self, key):
            return getattr(self._function, key)

        def __setattr__(self, key, value):
            setattr(self._function, key, value)

        def __call__(self, *args, **kwargs):
            result = self._function(*args, **kwargs)
            if result is None or result == 0:
                counts[self._operation] += 1
            return result

    def resolve(library, symbol):
        function = original(library, symbol)
        operation = _native_operation(library._name, symbol)
        if operation is not None:
            return CountedFunction(function, operation)
        return function

    with ExitStack() as stack:
        stack.enter_context(patch.object(ctypes.CDLL, "__getitem__", resolve))
        if find_spec("cffi") is not None:
            import cffi
            dlopen = cffi.FFI.dlopen
            dlclose = cffi.FFI.dlclose

            class ObservedLibrary:
                def __init__(self, library, path):
                    self.library, self.path = library, path

                def __getattr__(self, symbol):
                    function = getattr(self.library, symbol)
                    operation = _native_operation(self.path, symbol)
                    return CountedFunction(function, operation) if operation else function

            def observed_dlopen(ffi, name, *args, **kwargs):
                library = dlopen(ffi, name, *args, **kwargs)
                if Path(str(name)).name.lower() in {"caelab_v3_kernel.dll", "libcaelab_v3_kernel.so"}:
                    return ObservedLibrary(library, name)
                return library

            def observed_dlclose(ffi, library):
                if isinstance(library, ObservedLibrary):
                    library = library.library
                return dlclose(ffi, library)

            stack.enter_context(patch.object(cffi.FFI, "dlopen", observed_dlopen))
            stack.enter_context(patch.object(cffi.FFI, "dlclose", observed_dlclose))
        yield
    if counts:
        from caelab_prep.adapters.mesher_v3 import kernel_bridge

        assert kernel_bridge.is_native_loaded(), "C ABI calls without a loaded native kernel"
        payload = json.dumps((os.getpid(), counts), sort_keys=True)
        signature = hmac.digest(key, payload.encode("ascii"), "sha256").hex()
        Path(trace_dir, f"native-{os.getpid()}.json").write_text(json.dumps([signature, payload]), "ascii")


def _require_observed_native(trace_dir, key):
    import hmac
    import json

    traces = sorted(Path(trace_dir).glob("native-*.json"))
    assert traces, "no successful named C ABI operation observed at the native library"
    for trace in traces:
        signature, payload = json.loads(trace.read_text("ascii"))
        assert hmac.compare_digest(signature, hmac.digest(key, payload.encode("ascii"), "sha256").hex())
        pid, counts = json.loads(payload)
        assert trace.name == f"native-{pid}.json" and counts and min(counts.values()) > 0


def _cold_worker(step, output_dir, h, measure_writer):
    import time
    import json
    import tempfile

    out = Path(output_dir)
    key = os.urandom(32)
    with tempfile.TemporaryDirectory() as trace:
        with gmsh_runtime_guard(native_trace=(trace, key)), _native_calls(trace, key):
            from caelab_prep.application.mesher_v3 import generate_mesh_v3

            result = generate_mesh_v3(Path(step), out, float(h), order=1,
                                      mode="conformal", solver_target="calculix",
                                      allow_tet_fallback=False)
            generated_at = time.perf_counter()
        # Only actual generation can earn the native dispatch credit.
        _require_observed_native(trace, key)
    parts = getattr(result, "parts", ())
    fallback = [part.fallback_reason for part in parts]
    writer_seconds = None
    if measure_writer:
        deck = out / "timed-export.inp"
        assert not deck.exists()
        started = time.perf_counter()
        result.write_calculix(deck)
        writer_seconds = time.perf_counter() - started
        assert deck.is_file() and deck.stat().st_size > 0, "empty timed CCX export"
    (out / "clock.json").write_text(json.dumps([generated_at, writer_seconds, fallback]), encoding="ascii")


@contextmanager
def _windows_job():
    """NT's high-water mark for aggregate private commit includes exited children."""
    import ctypes as c
    from ctypes import wintypes as w

    assert os.name == "nt", "8B private commit is specified on Windows"
    api = c.WinDLL("kernel32", use_last_error=True)

    class Basic(c.Structure):
        _fields_ = [("PerProcessUserTimeLimit", c.c_int64), ("PerJobUserTimeLimit", c.c_int64),
                    ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", c.c_size_t),
                    ("MaximumWorkingSetSize", c.c_size_t), ("ActiveProcessLimit", w.DWORD),
                    ("Affinity", c.c_size_t), ("PriorityClass", w.DWORD),
                    ("SchedulingClass", w.DWORD)]

    class Extended(c.Structure):
        _fields_ = [("basic", Basic), ("io", c.c_uint64 * 6),
                    ("ProcessMemoryLimit", c.c_size_t), ("JobMemoryLimit", c.c_size_t),
                    ("PeakProcessMemoryUsed", c.c_size_t), ("PeakJobMemoryUsed", c.c_size_t)]

    def bind(name, result, *parameters):
        function = getattr(api, name)
        function.restype = result
        function.argtypes = parameters
        return function

    def require(result):
        if not result:
            raise c.WinError(c.get_last_error())
        return result

    handle = require(bind("CreateJobObjectW", w.HANDLE, c.c_void_p, w.LPCWSTR)(None, None))
    assign = bind("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
    set_limits = bind("SetInformationJobObject", w.BOOL, w.HANDLE, c.c_int, c.c_void_p, w.DWORD)
    query = bind("QueryInformationJobObject", w.BOOL, w.HANDLE, c.c_int, c.c_void_p,
                 w.DWORD, c.c_void_p)
    close = bind("CloseHandle", w.BOOL, w.HANDLE)
    limits = Extended()
    limits.basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    try:
        require(set_limits(handle, 9, c.byref(limits), c.sizeof(limits)))

        def attach(process):
            require(assign(handle, int(process._handle)))

        def peak():
            require(query(handle, 9, c.byref(limits), c.sizeof(limits), None))
            assert limits.PeakJobMemoryUsed > 0, "Windows returned no private commit measurement"
            return limits.PeakJobMemoryUsed

        yield attach, peak
    finally:
        require(close(handle))


def _run_cold(case, step, out, h, threads, scale):
    import hashlib
    import json
    import time
    from contextlib import ExitStack

    out.mkdir(parents=True, exist_ok=False)
    original_step = hashlib.sha256(Path(step).read_bytes()).digest()
    command = (
        "import sys; assert sys.stdin.buffer.read(1) == b'G'; "
        "from mesher_v3_fixtures import _cold_worker; "
        "_cold_worker(sys.argv[1], sys.argv[2], float(sys.argv[3]), sys.argv[4]=='1')"
    )
    env = {**os.environ, "OMP_NUM_THREADS": str(threads), "OMP_DYNAMIC": "FALSE",
           "OPENBLAS_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    tests_dir = Path(__file__).resolve().parent
    inherited = os.environ.get("PYTHONPATH", "").split(os.pathsep)
    env["PYTHONPATH"] = os.pathsep.join(str(path) for path in (
        tests_dir, tests_dir.parent / "src", *(Path(p).resolve() for p in inherited if p),
    ))
    with ExitStack() as stack:
        if scale:
            attach, peak = stack.enter_context(_windows_job())
        log = stack.enter_context((out / "worker.log").open("wb"))
        start = time.perf_counter()
        process = subprocess.Popen(
            [sys.executable, "-B", "-c", command, str(Path(step).resolve()),
             str(out.resolve()), str(h), str(int(scale))], cwd=out, env=env,
            stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)
        try:
            if scale:
                attach(process)
            process.communicate(b"G", timeout=75 if scale else 180)
            if process.returncode:
                log.flush()
                raise AssertionError((out / "worker.log").read_text("utf-8", errors="replace")[-4000:])
            memory = peak() if scale else None
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            if process.stdin:
                process.stdin.close()

    assert hashlib.sha256(Path(step).read_bytes()).digest() == original_step
    generated, writer, fallback = json.loads((out / "clock.json").read_text("ascii"))
    if case == 6:
        assert fallback == [None] * 9, fallback
    wall = generated - start
    if scale:
        assert 0 < wall < 60.0, f"cold wall {wall:.3f} s"
        assert 0 < writer <= 10.0, f"CalculiX export {writer:.3f} s"
        assert memory < 3072 * 1024**2, f"peak job private commit {memory / 1024**2:.1f} MiB"
    return wall, find_msh(out)


def _mesh_identity(path):
    """Hash IDs, coordinates, family, entity ownership and complete ordered connectivity."""
    import hashlib

    digest = hashlib.sha256()
    count = 0

    def feed(array, dtype):
        data = np.ascontiguousarray(array, dtype=dtype)
        digest.update(np.array([data.ndim, *data.shape], dtype="<u8").tobytes())
        digest.update(data.tobytes())

    mesh = mesh_from_file(path)
    feed(mesh.node_tags, "<u8")
    feed(mesh.xyz, "<f8")
    for block in sorted(mesh.blocks, key=lambda b: (b.entity, b.kind)):
        feed([block.entity, block.kind, *sorted(block.physical)], "<u8")
        idx = np.argsort(block.tags)
        feed(block.tags[idx], "<u8")
        feed(mesh.node_tags[block.conn[idx]], "<u8")
        count += len(idx)
    assert count, "empty exported solid mesh"
    return count, digest.hexdigest()


def _assert_timed_deck_matches(deck, msh):
    """A timed empty/partial/cached export cannot stand in for the measured mesh."""
    mesh = mesh_from_file(msh)
    nodes, connectivity, types = native_mesh_geometry(Path(deck), "calculix")
    assert len(nodes) == len(mesh.xyz)
    expected_cells = sum(len(block.tags) for block in mesh.blocks)
    assert len(connectivity) == len(types) == expected_cells
    # The public writer may renumber nodes and elements. Compare ordered
    # geometry per family, including multiplicities at coincident interfaces.
    from collections import Counter

    family_by_kind = {4: "C3D4", 5: "C3D8", 6: "C3D6"}
    coords, indices, counts = np.unique(mesh.xyz, axis=0, return_inverse=True, return_counts=True)
    indices = indices.ravel()
    actual = np.asarray(list(nodes.values()))
    distances = np.full(len(actual), np.inf)
    matches = np.full(len(actual), -1, dtype=np.intp)
    for i, j in _PointBoxes(coords).query(actual - 1e-9, actual + 1e-9):
        delta = np.linalg.norm(actual[i] - coords[j], axis=1)
        for a, b, dist in zip(i, j, delta, strict=True):
            if dist < distances[a]:
                distances[a], matches[a] = dist, b
    assert (matches >= 0).all(), "CCX node coordinates differ from MSH"
    assert np.array_equal(np.bincount(matches, minlength=len(coords)), counts)
    native_indices = dict(zip(nodes, matches, strict=True))
    expected = Counter()
    for block in mesh.blocks:
        family = family_by_kind[block.kind]
        expected.update((family, row.tobytes()) for row in indices[block.conn])
    forms = {"C3D8I": "C3D8", "C3D8R": "C3D8"}
    for element, ordered in connectivity.items():
        family = forms.get(types[element], types[element])
        row = np.asarray([native_indices[node] for node in ordered], dtype=indices.dtype)
        entry = (family, row.tobytes())
        assert expected[entry] > 0, f"extra or altered CCX element {element}"
        expected[entry] -= 1
    assert not any(expected.values()), "CCX export omitted MSH cells"


def audit_thread_determinism(case, step_path, output_dir, h):
    identities = []
    for threads in (1, 2, 4):
        _, msh = _run_cold(case, step_path, Path(output_dir) / f"omp-{threads}", h, threads, False)
        identities.append(_mesh_identity(msh))
        audit_output(step_path, msh, case, h)
    assert len(set(identities)) == 1, f"1/2/4-thread outputs differ: {identities}"


def audit_scale(case, step_path, output_dir, volume_mm3):
    """Compare cold solves at actual N and at least 4N; keep every trial's quality gates."""
    from math import cbrt

    assert case in (1, 6) and volume_mm3 > 0
    observations = []

    def measure(target, lower, upper):
        # A uniform h maps to a different cell count for each mesher. Adjust
        # the physical size from the observed count only, never from its time.
        if observations:
            previous_h, previous_n, _ = observations[-1]
            h = previous_h * cbrt(previous_n / target)
        else:
            h = cbrt(volume_mm3 / target)
        for _ in range(6):
            out = Path(output_dir) / f"grid-{len(observations)}"
            wall, msh = _run_cold(case, step_path, out, h, 4, True)
            count, _ = _mesh_identity(msh)
            audit_output(step_path, msh, case, h)
            _assert_timed_deck_matches(out / "timed-export.inp", msh)
            observations.append((h, count, wall))
            if lower <= count <= upper:
                return count, wall
            h *= cbrt(count / target)
        raise AssertionError(f"Could not exercise requested scale {lower}..{upper}: {observations}")

    low_n, low_time = measure(130_000, 125_000, 150_000)
    measure(340_000, 300_000, 420_000)
    high_n, high_time = measure(4.04 * low_n, 4 * low_n, 4.1 * low_n)
    assert high_n >= 500_000 and high_time / low_time <= 5.5, observations
    return observations


# --- Independent file handoff ---


def _surface_measures(xyz, faces):
    """Integrate |x,u cross x,v| on each actual (possibly curved) trace."""
    width = faces.shape[1]
    xi, weight = np.polynomial.legendre.leggauss(5)
    uv = np.array([(u, v) for u in xi for v in xi])
    weights = np.outer(weight, weight).ravel()
    if width in (3, 6):
        uv = (uv + 1) / 2
        weights *= (1 - uv[:, 0]) / 4
        uv[:, 1] *= 1 - uv[:, 0]
    _, du, dv = _trace_basis(width, uv)
    measures = []
    for start in range(0, len(faces), 2048):
        points = xyz[faces[start:start + 2048]]
        points = points - points[:, :1]
        jac = np.cross(du @ points, dv @ points)
        measures.append(np.linalg.norm(jac, axis=2) @ weights)
    return np.concatenate(measures)


def _covered_cad_faces(gmsh, xyz, patches, surfaces, *, tolerance=3e-6):
    """Accumulate the actual trace area on each *trimmed* STEP support."""
    by_surface = dict.fromkeys(surfaces, 0.)
    for width, rows in patches.items():
        if not len(rows):
            continue
        n = 3 if width in (3, 6) else 4
        nodes, local = np.unique(rows[:, :n], return_inverse=True)
        corner_ids = local.reshape(-1, n)
        area = _surface_measures(xyz, rows)
        assigned = np.zeros(len(rows), dtype=bool)
        for tag in surfaces:
            bbox = np.reshape(gmsh.model.getBoundingBox(2, tag), (2, 3))
            on = np.zeros(len(nodes), dtype=bool)
            on[_cad_hits(gmsh, tag, bbox, xyz[nodes], tolerance)] = True
            possible = np.flatnonzero(on[corner_ids].all(axis=1) & ~assigned)
            if not len(possible):
                continue
            # Trim loops can be coplanar. A facet capping a circular hole
            # shares corners with the annular end face, but its center is void.
            centers = xyz[rows[possible, :n]].mean(axis=1)
            _, params = gmsh.model.getClosestPoint(2, tag, centers.ravel())
            inside = np.array([bool(gmsh.model.isInside(2, tag, uv, parametric=True))
                               for uv in params.reshape(-1, 2)])
            selected = possible[inside]
            assigned[selected] = True
            by_surface[tag] += float(area[selected].sum())
    return by_surface


def _clevis_defects():
    """Sample along both cylindrical R0.10 blends and across both real slot floors."""
    defects = {}
    for sign in (-1, 1):
        phi, z = np.meshgrid(np.linspace(.12, np.pi/2 - .12, 5), np.linspace(2, 33, 7))
        xyz = np.column_stack(((-14.9 - .1*np.cos(phi)).ravel(),
                               (sign*(17.9 + .1*np.sin(phi))).ravel(), z.ravel()))
        defects[f"micro_fillet_{sign}"] = xyz
    for y0 in (-28, 3):
        x, y = np.meshgrid(np.linspace(-32.99, -32.89, 3), np.linspace(y0+.1, y0+24.9, 9))
        defects[f"sliver_{y0}"] = np.column_stack((x.ravel(), y.ravel(), np.full(x.size, 34.94)))
    return defects


def _local_trace_distance(xyz, patches, query, bound):
    """Distance to the FE skin, allowing the closest point to lie on a trim edge."""
    distance = np.inf
    for width, rows in patches.items():
        n = 3 if width in (3, 6) else 4
        lo, hi = _trace_boxes(xyz, rows, n, bound)
        hits = np.all((query >= lo) & (query <= hi), axis=1)
        points = xyz[rows[hits]]
        if not len(points):
            continue
        uv, _, residual = _trace_projection(points, query)
        distance = min(distance, np.min(residual[_in_trace(width, uv, 1e-9)], initial=np.inf))
        # Restricted 1-D isoparametric trace (the nearest point on an
        # unclipped face can project beyond the edge of that element).
        for i in range(n):
            a, b = points[:, i], points[:, (i+1) % n]
            mid = points[:, i+n] if width == 2*n else (a+b)/2
            c, d = (a+b)/2 - mid, (b-a)/2
            t = np.zeros(len(points))
            for _ in range(8):
                tangent = d + 2*t[:, None]*c
                delta = mid - query + t[:, None]*(d + t[:, None]*c)
                gradient = np.sum(delta*tangent, axis=1)
                curvature = np.sum(tangent*tangent + 2*delta*c, axis=1)
                step = np.divide(gradient, curvature, out=np.zeros_like(t), where=curvature > 0)
                t = np.clip(t - step, -1., 1.)
            q = mid + t[:, None]*(d + t[:, None]*c)
            distance = min(distance, np.linalg.norm(q-query, axis=1).min(),
                           np.linalg.norm(a-query, axis=1).min())
    return float(distance)


def _clevis_metrics(mesh, skin, transformed, dirty, h):
    xyz = inverse_transform(mesh.xyz) if transformed else mesh.xyz
    pad_area = np.zeros(3)
    bore_area = np.zeros(2)
    bore_error = np.zeros(2)
    for width, faces in skin.items():
        points = xyz[faces]
        areas = _surface_measures(xyz, faces)
        x, y, z = points.transpose(2, 0, 1)
        heel = np.all(np.abs(x + 45) < 3e-6, axis=1)
        pad_area[0] += areas[heel].sum()
        radius = np.hypot(x - 25, z - 17.5)
        normal = np.cross(points[:, 1] - points[:, 0], points[:, 2] - points[:, 0])
        toward_axis = normal[:, 0]*(25-x.mean(axis=1)) + normal[:, 2]*(17.5-z.mean(axis=1))
        for i, sign in enumerate((-1, 1)):
            ear = np.all((sign*y >= 18-3e-6) & (sign*y <= 30+3e-6), axis=1)
            pad = np.all(np.abs(x - 45) < 3e-6, axis=1) & ear
            pad_area[i+1] += areas[pad].sum()
            # The annular end face has constant y. The bore wall spans y.
            bore = ear & (np.ptp(y, axis=1) > 3e-6) & (toward_axis > 0) & (radius.min(1) < 17.5)
            bore_error[i] = max(bore_error[i], np.max(np.abs(radius[bore] / 11 - 1), initial=0.))
            bore_area[i] += areas[bore].sum()
    assert np.all(bore_error <= .005), ("bore node radius", bore_error)
    np.testing.assert_allclose(bore_area, 2*np.pi*11*12, rtol=.005, atol=0)
    np.testing.assert_allclose(pad_area, (2100, 420, 420), rtol=.005, atol=0)
    defects = {}
    if dirty:
        limit = min(.05*h, .02*22)
        for name, probes in _clevis_defects().items():
            measured = max(_local_trace_distance(xyz, skin, probe, limit) for probe in probes)
            assert measured <= limit, ("mesh departure from original feature (mm)", name, measured, limit)
            defects[name] = measured
    return {"pad_area": pad_area.tolist(), "bore_area": bore_area.tolist(),
            "bore_node_radius_error": bore_error.tolist(), "defect_deviation_mm": defects}


def _on_trimmed_chord(gmsh, solid, surfaces, corners, center):
    """Allow only the measured sagitta of this cell's own CAD-boundary chords."""
    from itertools import combinations

    tol = 3e-6
    on_skin = np.zeros(len(corners), dtype=bool)
    gap_is_explained = False
    for tag, box in surfaces:
        on = _cad_hits(gmsh, tag, box, corners, tol)
        on_skin[on] = True
        if len(on) < 2:
            continue
        foot, uv = gmsh.model.getClosestPoint(2, tag, center)
        if not gmsh.model.isInside(2, tag, uv, True):
            continue
        span = corners[on]
        midpoints = [(a+b)/2 for a, b in combinations(span, 2)]
        probes = np.vstack([span.mean(axis=0), midpoints])
        projected, _ = gmsh.model.getClosestPoint(2, tag, probes.ravel())
        sagitta = np.max(np.linalg.norm(projected.reshape(-1, 3)-probes, axis=1))
        gap_is_explained |= np.linalg.norm(foot-center) <= sagitta + tol
    interior = corners[~on_skin]
    return gap_is_explained and (not len(interior) or
                                 gmsh.model.isInside(3, solid, interior.ravel()) == len(interior))


def _audit_point_material(gmsh, solid, centers, xyz, corner_ids, case, transformed, dirty):
    """Check material occupancy. A box disjoint from all STEP faces has one material state."""
    ids = np.arange(len(centers))
    if case == 7 and dirty:
        p = inverse_transform(centers) if transformed else centers
        sliver = ((p[:, 0] >= -33) & (p[:, 0] <= -32.88) &
                  (p[:, 2] >= 34.94) & (p[:, 2] <= 35) &
                  (((p[:, 1] >= -28) & (p[:, 1] <= -3)) |
                   ((p[:, 1] >= 3) & (p[:, 1] <= 28))))
        ids = ids[~sliver]
    boundary = gmsh.model.getBoundary([(3, solid)], oriented=False)
    boxes = np.array([gmsh.model.getBoundingBox(*face) for face in boundary]).reshape(-1, 2, 3)
    surfaces = [(t, box) for (_, t), box in zip(boundary, boxes, strict=True)]
    pending = [(ids, boxes)] if len(ids) else []
    while pending:
        ids, faces = pending.pop()
        points = centers[ids]
        lo, hi = points.min(axis=0), points.max(axis=0)
        intersects = np.all((lo <= faces[:, 1]+2e-6) & (hi >= faces[:, 0]-2e-6), axis=1)
        homogeneous = not intersects.any()
        if homogeneous or len(points) <= 96:
            probes = points[0:1] if homogeneous else points
            if gmsh.model.isInside(3, solid, probes.ravel()) == len(probes):
                continue
            for idx in ids:
                p = centers[idx]
                if homogeneous or not gmsh.model.isInside(3, solid, p):
                    assert _on_trimmed_chord(gmsh, solid, surfaces, xyz[corner_ids[idx]], p), (
                        "cell center outside owning CAD solid beyond boundary chord", solid, p)
        else:
            axis = np.argmax(hi-lo)
            middle = len(points)//2
            order = np.argpartition(points[:, axis], middle)
            possible = faces[intersects]
            pending.extend([(ids[order[:middle]], possible), (ids[order[middle:]], possible)])


def audit_cad_match(gmsh, mesh, case, h, transformed, dirty):
    """Compare positive FE measure and material occupancy with the reopened STEP."""
    model = gmsh.model.getCurrent()
    try:
        return _compare_cad_model(gmsh, mesh, case, h, transformed, dirty)
    finally:
        gmsh.model.setCurrent(model)


def _protected_face_areas(gmsh, case, transformed, tags, covered):
    protected = (_a_protected_faces(case) if case < 5 else [
        ((0, 15, 0), "Cylinder", None), ((110, 7, 0), "Cylinder", None),
        ((31, 7.5, 3.5), "Cylinder", None), ((75, -7, -2), "Cylinder", None),
    ])
    measurements = {}
    for point, kind, _ in protected:
        point = rigid_transform(point) if transformed else np.asarray(point)
        supports = [t for t in tags if gmsh.model.getType(2, t) == kind and
                    len(_cad_hits(gmsh, t, np.reshape(gmsh.model.getBoundingBox(2, t), (2, 3)),
                                  point.reshape(1, 3), 3e-6))]
        # A cut can split a cylindrical floor at its periodic seam. A point
        # on that seam belongs to both trimmed faces.
        assert supports and all(covered[t] > 0 for t in supports), (
            "missing protected CAD surface in mesh", case, point, kind)
        for tag in supports:
            measurements[str(tag)] = {"cad_area": gmsh.model.occ.getMass(2, tag),
                                      "mesh_area": covered[tag]}
    return measurements


def _compare_cad_model(gmsh, mesh, case, h, transformed, dirty):
    if case == 8:
        gmsh.model.setCurrent("cad")
        tags = [t for _, t in gmsh.model.getEntities(2)]
        patches = {width: np.concatenate([b.conn for b in mesh.blocks if b.conn.shape[1] == width])
                   for width in {b.conn.shape[1] for b in mesh.blocks}}
        covered = _covered_cad_faces(gmsh, mesh.xyz, patches, tags)
        result = {}
        for tag, measured in covered.items():
            exact = gmsh.model.occ.getMass(2, tag)
            assert abs(measured/exact - 1.) < .025, ("shell STEP face area", tag, measured, exact)
            result[str(tag)] = {"cad_area": exact, "mesh_area": measured}
        return {"parts": result}

    volumes = solid_measures(gmsh, mesh)
    gmsh.model.setCurrent("cad")
    solids = [v for _, v in gmsh.model.getEntities(3)]
    assert len(solids) == (9 if case == 6 else 1)
    # Resolve physical tags to original solids by interior material probes.
    # Matching body names/volumes alone cannot distinguish congruent bolts.
    physical = {}
    offset = 0
    for block in mesh.blocks:
        assert len(block.physical) == 1, ("ambiguous physical part", block.entity, block.physical)
        group, = block.physical
        _, _, order, _, local, n = gmsh.model.mesh.getElementProperties(block.kind)
        if order == 1:
            centers = mesh.xyz[block.conn[:, :n]].mean(axis=1)
        else:
            reference_center = local.reshape(-1, 3)[:n].mean(axis=0)
            _, basis, _ = gmsh.model.mesh.getBasisFunctions(block.kind, reference_center, "Lagrange")
            centers = np.einsum("n,cnd->cd", basis, mesh.xyz[block.conn], optimize=True)
        if group not in physical:
            found = solids if len(solids) == 1 else []
            for point in centers:
                if len(found) == 1:
                    break
                found = [v for v in solids if gmsh.model.isInside(3, v, point)]
            assert len(found) == 1, ("part has no unique CAD owner", group, found)
            physical[group] = (found[0], [], [])
        solid, blocks, pieces = physical[group]
        _audit_point_material(gmsh, solid, centers, mesh.xyz, block.conn[:, :n],
                              case, transformed, dirty)
        blocks.append(block)
        pieces.append(volumes[offset:offset+len(centers)])
        offset += len(centers)
    assert len(physical) == len(solids) and {p[0] for p in physical.values()} == set(solids)
    result = {}
    clevis = {}
    for group, (solid, blocks, pieces) in physical.items():
        exact_volume = gmsh.model.occ.getMass(3, solid)
        measured_volume = sum(float(v.sum()) for v in pieces)
        # The preceding industrial oracle budgets 2.5% for faceted round
        # boundaries. The frozen clean/dirty clevis gate tightens this to 1%.
        limit = .01 if case == 7 else .025
        assert abs(measured_volume/exact_volume - 1.) <= limit, (
            "part volume", group, measured_volume, exact_volume, limit)
        part_mesh = Mesh(mesh.xyz, mesh.node_tags, blocks)
        skin = boundary_faces(part_mesh)
        tags = [t for _, t in gmsh.model.getBoundary([(3, solid)], oriented=False)]
        exact_area = sum(gmsh.model.occ.getMass(2, t) for t in tags)
        covered = _covered_cad_faces(gmsh, mesh.xyz, skin, tags)
        measured_area = sum(covered.values())
        protected_area = {}
        assert abs(measured_area/exact_area - 1.) < .025, (
            "surface area on original CAD", group, measured_area, exact_area)
        if case in (1, 2, 3, 4, 5):
            protected_area = _protected_face_areas(gmsh, case, transformed, tags, covered)
        if case == 6:
            # Through bores, washers and imprinted contact seats each belong to
            # a specific part; coverage elsewhere in the stack cannot replace one.
            assert all(covered[t] > 0 for t in tags), ("missing assembly face", group, covered)
        if case == 7:
            clevis = _clevis_metrics(mesh, skin, transformed, dirty, h)
        result[str(group)] = {"cad_volume": exact_volume, "mesh_volume": measured_volume,
                              "cad_area": exact_area, "mesh_area_on_cad": measured_area,
                              "protected_face_areas": protected_area}
    return {"parts": result, **clevis}


def audit_clevis_repair(entries, clean_metrics, dirty_metrics, transformed=False):
    """Match explicit repair records to the four independently measured CAD patches.

    Each record supplies kind ('micro_fillet' or 'sliver'), a point_mm on the
    feature in the STEP frame and deviation_mm for its actual/virtual repair.
    A separately logged no-operation uses kind and action 'no_op' and zero
    deviation. It provides no evidence of coverage.
    """
    from collections.abc import Mapping

    expected = set(_clevis_defects())
    observed = dirty_metrics["defect_deviation_mm"]
    assert set(observed) == expected and max(observed.values()) <= .15
    matched = set()
    for entry in entries:
        assert isinstance(entry, Mapping), entry
        point = np.asarray(entry["point_mm"], dtype=float)
        assert point.shape == (3,) and np.all(np.isfinite(point))
        x, y, z = inverse_transform(point) if transformed else point
        deviation = float(entry["deviation_mm"])
        assert 0 <= deviation <= .15, entry
        if entry["kind"] == "no_op":
            assert entry.get("action") == "no_op" and deviation == 0, entry
            continue
        assert entry.get("action") != "no_op", ("no-op recorded as a geometric repair", entry)
        if entry["kind"] == "micro_fillet":
            sign = 1 if y > 0 else -1
            radius = np.hypot(x + 14.9, abs(y) - 17.9)
            assert abs(radius - .1) <= 2e-5 and 0 <= z <= 35
            assert x <= -14.9 + 2e-5 and abs(y) >= 17.9-2e-5
            feature = f"micro_fillet_{sign}"
        elif entry["kind"] == "sliver":
            start = -28 if y < 0 else 3
            assert start-2e-5 <= y <= start+25+2e-5 and -33-2e-5 <= x <= -32.88+2e-5
            assert 34.94-2e-5 <= z <= 35+2e-5
            assert min(abs(z-34.94), abs(x+33), abs(x+32.88),
                       abs(y-start), abs(y-start-25)) <= 2e-5, ("point off the sliver face", entry)
            feature = f"sliver_{start}"
        else:
            raise AssertionError(f"unidentified clevis repair {entry!r}")
        assert feature not in matched, ("duplicate clevis repair", feature)
        matched.add(feature)
    assert matched == expected, ("unaccounted CAD features", expected - matched)
    for name in ("pad_area", "bore_area"):
        np.testing.assert_allclose(dirty_metrics[name], clean_metrics[name], rtol=.005, atol=0)
    clean, = clean_metrics["parts"].values()
    dirty, = dirty_metrics["parts"].values()
    assert abs(dirty["mesh_volume"]/clean["mesh_volume"] - 1.) <= .01


CASE_NAMES = {
    1: "industrial_ribbed_l_bracket",
    2: "industrial_pipe_elbow_flanges",
    3: "industrial_eccentric_keyway_housing",
    4: "industrial_thin_ribbed_casting",
    5: "industrial_curved_conrod_blade",
    6: "industrial_9part_bolted_assembly",
    7: "industrial_dirty_clean_clevis_pair",
    8: "industrial_joggled_shell_stiffener",
}
TARGET_MM = {1: 4., 2: 4., 3: 3., 4: 4., 5: 4., 6: 4., 7: 3., 8: 5.}
TRANSLATION = np.array([17.341, -83.912, 41.607])
ANGLES = np.deg2rad([27., -41., 63.])


def _rotation():
    (cx, cy, cz), (sx, sy, sz) = np.cos(ANGLES), np.sin(ANGLES)
    rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    return rx @ ry @ rz


ROTATION = _rotation()


def rigid_transform(xyz):
    return np.asarray(xyz) @ ROTATION.T + TRANSLATION


def inverse_transform(xyz):
    return (np.asarray(xyz) - TRANSLATION) @ ROTATION


@contextmanager
def _sdk():
    import gmsh

    assert not gmsh.isInitialized(), "referee requires its own empty Gmsh session"
    gmsh.initialize([], readConfigFiles=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setString("Geometry.OCCTargetUnit", "MM")
        yield gmsh
    finally:
        gmsh.finalize()


def write_step(case, directory, *, transformed=False, dirty=True, shared=False, solid=False):
    """Write only the design's highest-dimensional shapes in an empty neutral model."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (uuid4().hex + ".step")
    with _sdk() as gmsh:
        gmsh.model.add("model")
        occ = gmsh.model.occ
        if case == 6:
            roots = build_6(occ, shared=shared)
        elif case == 7:
            roots = build_7(occ, dirty=dirty)
        elif case == 8:
            roots = build_8(occ, solid=solid)
        else:
            roots = {1: build_1, 2: build_2, 3: build_3, 4: build_4, 5: build_5}[case](occ)
        dim = roots[0][0]
        assert set(occ.getEntities(dim)) == set(roots), "unexpected top-level shape"
        # OCC fillet/loft construction can leave free profiles, points and arc
        # centers. Only serialize the closure of the explicitly built body.
        for d in reversed(range(dim)):
            occ.synchronize()
            free = [(d, tag) for _, tag in occ.getEntities(d)
                    if len(gmsh.model.getAdjacencies(d, tag)[0]) == 0]
            if free:
                occ.remove(free, recursive=True)
        if transformed:
            for axis, angle in zip(np.eye(3)[::-1], ANGLES[::-1]):
                occ.rotate(roots, 0., 0., 0., *axis, angle)
            occ.translate(roots, *TRANSLATION)
        occ.synchronize()
        gmsh.write(str(path))
    return path


def _open_cad(gmsh, step):
    gmsh.model.add("cad")
    gmsh.model.occ.importShapes(str(step))
    gmsh.model.occ.synchronize()


def _inspect_cad(step_path, case, transformed=False, dirty=True, solid=False, shared=False):
    with _sdk() as gmsh:
        _open_cad(gmsh, step_path)
        dim = 2 if case == 8 and not solid else 3
        assert gmsh.model.getDimension() == dim
        shapes = gmsh.model.getEntities(dim)
        if dim == 3:
            assert len(shapes) == (9 if case == 6 else 1), (case, shapes)
        transform = rigid_transform if transformed else np.asarray
        if case <= 4:
            audit_cad_1_4(case, transform)
        else:
            audit_cad_5_8(case, transform, dirty=dirty, solid=solid, shared=shared)
        measures = sorted(gmsh.model.occ.getMass(d, t) for d, t in shapes)
        assert min(measures) > 0 and np.all(np.isfinite(measures))
        return {"measures": measures, "dimension": dim, "case": case, "step": str(step_path)}


def read_mesh(gmsh):
    """Resolve sparse IDs, keeping the file's local connectivity and ownership."""
    node_tags, xyz, _ = gmsh.model.mesh.getNodes(returnParametricCoord=False)
    sort = np.argsort(node_tags)
    node_tags = np.asarray(node_tags)[sort]
    xyz = np.asarray(xyz).reshape(-1, 3)[sort]
    assert len(xyz) and np.isfinite(xyz).all()
    assert node_tags[0] > 0 and np.all(node_tags[1:] > node_tags[:-1])
    blocks = []
    for _, entity in gmsh.model.getEntities(gmsh.model.getDimension()):
        dim = gmsh.model.getDimension()
        physical = tuple(map(int, gmsh.model.getPhysicalGroupsForEntity(dim, entity)))
        types, element_ids, connectivity = gmsh.model.mesh.getElements(dim, entity)
        for kind, tags, nodes in zip(types, element_ids, connectivity, strict=True):
            n = gmsh.model.mesh.getElementProperties(kind)[3]
            ids = np.asarray(nodes).reshape(-1, n)
            conn = np.searchsorted(node_tags, ids)
            assert (conn < len(xyz)).all() and np.array_equal(node_tags[conn], ids)
            assert not np.any(np.diff(np.sort(conn, axis=1), axis=1) == 0)
            assert len(tags) == len(conn) > 0
            blocks.append(CellBlock(int(kind), entity, physical, np.asarray(tags), conn))
    assert blocks, "empty mesh"
    ids = np.concatenate([block.tags for block in blocks])
    assert ids.min() > 0 and len(np.unique(ids)) == len(ids)
    return Mesh(xyz, node_tags, blocks)


def mesh_from_file(path):
    with _sdk() as gmsh:
        gmsh.open(str(path))
        return read_mesh(gmsh)


def find_msh(directory):
    files = list(Path(directory).rglob("*.msh"))
    assert len(files) == 1, f"expected one published mesh in {directory}, found {files}"
    return files[0]


def audit_published_decks(directory):
    """Check every emitted native entry deck, including cards supplied by INCLUDE."""
    for path in Path(directory).rglob("*"):
        if path.suffix.lower() not in {".inp", ".rad"}:
            continue
        target = "calculix" if path.suffix.lower() == ".inp" else "opencourant"
        for head, _ in _native_cards(_native_lines(path, target), target):
            if target == "calculix" and head.split(",")[0].strip() == "*ELEMENT":
                params = {k.strip(): v.strip() for k, v in _ccx_params(head).items()}
                assert params["TYPE"] in _CCX_ARITY, (path, head)
            if target == "opencourant":
                card = head.split("/")[1]
                assert not card.startswith(("PYRA", "PENTA", "WEDGE")), (path, head)


def _grade_mesh(step_path, msh_path, case, h, order, solver_target, mode,
                transformed, dirty, visuals):
    with _sdk() as gmsh:
        _open_cad(gmsh, step_path)
        # merge into an explicitly named, independent model. open() would
        # silently reuse the file stem if it matches the CAD model name.
        gmsh.model.add("candidate")
        gmsh.merge(str(msh_path))
        expected_dim = 2 if case == 8 else 3
        assert gmsh.model.getDimension() == expected_dim
        mesh = read_mesh(gmsh)
        allowed = (({2, 3} if order == 1 else {9, 16}) if case == 8 else
                   ({4, 5, 6} if order == 1 else {11, 17, 18}))
        if solver_target == "opencourant":
            allowed -= {6, 18}
        kinds = {b.kind for b in mesh.blocks}
        assert kinds <= allowed, (solver_target, order, kinds - allowed)
        if case == 8:
            info = audit_shell(gmsh, mesh, order, solver_target, transformed)
        else:
            wall_layers = {}
            adjacency = audit_topology(gmsh, mesh, case, h, order, mode, transformed, solver_target,
                                       wall_layers=wall_layers)
            info = audit_solid_quality(gmsh, mesh, case, h, order, solver_target,
                                       transformed, adjacency=adjacency)
            info["wall_layers"] = wall_layers
        cad = audit_cad_match(gmsh, mesh, case, h, transformed, dirty)
        if visuals:
            crinkle_views(mesh, Path(msh_path).parent / "referee-views", info)
        return {"cells": sum(len(b.tags) for b in mesh.blocks), "quality": info, "cad": cad}


def _child(action, *args):
    """Send only paths and scalar test settings to a clean interpreter."""
    import json

    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join([str(Path(__file__).resolve().parent),
                                        env.get("PYTHONPATH", "")])
    payload = json.dumps([action, *args], default=os.fspath)
    worker = subprocess.run([sys.executable, "-m", "mesher_v3_fixtures", payload],
                            env=env, capture_output=True, text=True, errors="replace")
    assert worker.returncode == 0, worker.stdout[-1000:] + worker.stderr
    return json.loads(worker.stdout.splitlines()[-1])


def inspect_cad(step_path, case, transformed=False, dirty=True, solid=False, shared=False):
    return _child("cad", step_path, case, transformed, dirty, solid, shared)


def audit_output(step_path, msh_path, case, h, order=1, solver_target="calculix",
                 mode="conformal", transformed=False, dirty=True, visuals=False):
    return _child("mesh", step_path, msh_path, case, h, order, solver_target,
                  mode, transformed, dirty, visuals)


def _main():
    import argparse
    import json

    if sys.argv[1:2] == ["reference"]:
        parser = argparse.ArgumentParser(description="Solve independent fine C3D10 references")
        parser.add_argument("--case", type=int, action="append", choices=(1, 2, 4, 6, 8),
                            help="Repeat to select cases. Default: all five in series.")
        parser.add_argument("--output-dir", required=True, type=Path,
                            help="Referee-owned directory for native jobs and convergence evidence")
        options = parser.parse_args(sys.argv[2:])
        for case in options.case or (1, 2, 4, 6, 8):
            report = prepare_reference(case, options.output_dir)
            print(json.dumps(report, allow_nan=False, default=lambda value: value.tolist()))
        return
    action, *params = json.loads(sys.argv[1])
    report = {"cad": _inspect_cad, "mesh": _grade_mesh}[action](*params)
    print(json.dumps(report, allow_nan=False, default=lambda value: value.tolist()))


if __name__ == "__main__":
    _main()
