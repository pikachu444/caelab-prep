"""Bounded feature removal on an imported OCC model with rollback."""

import math
from dataclasses import dataclass

import numpy as np


def face_point(gmsh, face):
    center = gmsh.model.occ.getCenterOfMass(2, face)
    point, _ = gmsh.model.getClosestPoint(2, face, center)
    return np.asarray(point)


def face_normal(gmsh, face, point):
    uv = gmsh.model.getParametrization(2, face, point)
    return np.asarray(gmsh.model.getNormal(face, uv))


@dataclass(frozen=True)
class Feature:
    kind: str
    faces: tuple[int, ...]
    point: tuple[float, ...]
    deviation: float
    collapse: tuple | None = None


def _patch_signature(gmsh, volume, ignored, h):
    occ = gmsh.model.occ
    preserved = []
    diameters = []
    for _, face in gmsh.model.getBoundary([(3, volume)], oriented=False):
        if face in ignored:
            continue
        kind = gmsh.model.getType(2, face)
        area = occ.getMass(2, face)
        p = face_point(gmsh, face)
        if kind == "Cylinder":
            uv = gmsh.model.getParametrization(2, face, p)
            curvature = abs(gmsh.model.getCurvature(2, face, uv)[0])
            if curvature:
                diameters.append(2 / curvature)
        if kind in ("Plane", "Cylinder") and area > h * h:
            preserved.append((kind, area, p))
    return preserved, min(diameters, default=math.inf)


def bounded_repair(gmsh, volume, features, h):
    """Keep a candidate only when material and retained analytic faces survive."""
    if not features:
        return volume, ()
    occ = gmsh.model.occ
    remove = sorted({face for feature in features for face in feature.faces})
    signatures, d_min = _patch_signature(gmsh, volume, remove, h)
    if max(f.deviation for f in features) > min(0.05 * h, 0.02 * d_min):
        return volume, ()
    # Fillet removal extends the incident tangent planes to their sharp
    # intersection. Bound this explicitly by the area of the removed strip.
    extensions = []
    for feature in features:
        if feature.kind != "micro_fillet":
            continue
        for _, edge in gmsh.model.getBoundary([(2, feature.faces[0])], oriented=False):
            for adjacent in gmsh.model.getAdjacencies(1, edge)[0]:
                if (
                    adjacent not in remove
                    and gmsh.model.getType(2, adjacent) == "Plane"
                ):
                    extensions.append(
                        (
                            face_point(gmsh, adjacent),
                            face_normal(gmsh, adjacent, face_point(gmsh, adjacent)),
                            feature.deviation * occ.getMass(1, edge),
                        )
                    )
    source_volume = occ.getMass(3, volume)
    try:
        result = occ.defeature([volume], remove, removeVolume=False)
        occ.synchronize()
    except Exception:
        return volume, ()
    fresh = [tag for dim, tag in result if dim == 3 and tag != volume]
    if len(fresh) == 1:
        (candidate,) = fresh
        valid = abs(occ.getMass(3, candidate) / source_volume - 1) <= 0.01
        new_faces = gmsh.model.getBoundary([(3, candidate)], oriented=False)
        for kind, area, point in signatures:
            if not valid:
                break
            # A planar face can grow slightly when a recess is removed. Check
            # the area as well as the underlying carrier of every protected pad.
            valid = any(
                gmsh.model.getType(2, face) == kind
                and (
                    abs(occ.getMass(2, face) / area - 1) <= 0.005
                    or (
                        kind == "Plane"
                        and 0
                        <= occ.getMass(2, face) - area
                        <= sum(
                            a
                            for p, n, a in extensions
                            if abs((point - p) @ n) < 1e-7 * h
                        )
                        + 1e-8 * h * h
                    )
                )
                and np.linalg.norm(
                    gmsh.model.getClosestPoint(2, face, point)[0] - point
                )
                <= max(1e-8, 1e-7 * h)
                for _, face in new_faces
            )
        if valid:
            occ.remove([(3, volume)], recursive=True)
            occ.synchronize()
            return candidate, tuple(
                {
                    "kind": f.kind,
                    "action": "removed",
                    "point_mm": f.point,
                    "deviation_mm": f.deviation,
                }
                for f in features
            )
    if fresh:
        occ.remove([(3, t) for t in fresh], recursive=True)
        occ.synchronize()
    return volume, ()
