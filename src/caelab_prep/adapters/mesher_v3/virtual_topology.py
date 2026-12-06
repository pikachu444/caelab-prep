"""Trim-aware feature graph used before generating planar partition tools."""

from dataclasses import dataclass
from math import pi

import numpy as np

from .defeature import Feature, face_normal, face_point


@dataclass(frozen=True)
class VirtualTopologyGraph:
    features: tuple[Feature, ...]
    omitted_from_slicing: frozenset[int]

    @classmethod
    def from_volume(cls, gmsh, volume, h):
        occ = gmsh.model.occ
        faces = {s for _, s in gmsh.model.getBoundary([(3, volume)], oriented=False)}
        edges = {
            s: {int(t) for _, t in gmsh.model.getBoundary([(2, s)], oriented=False)}
            for s in faces
        }
        features = []
        for s in sorted(faces):
            kind = gmsh.model.getType(2, s)
            p = face_point(gmsh, s)
            if kind == "Cylinder":
                uv = gmsh.model.getParametrization(2, s, p)
                k = abs(gmsh.model.getCurvature(2, s, uv)[0])
                low, high = gmsh.model.getParametrizationBounds(2, s)
                # A periodic cylinder is a bore or a shaft, regardless of size.
                if k and 1 / k < 0.15 * h and high[0] - low[0] < pi:
                    r = float(1 / k)
                    v = (low[1] + high[1]) * 0.5
                    a, b, opposite = gmsh.model.getValue(
                        2, s, [low[0], v, high[0], v, low[0] + pi, v]
                    ).reshape(3, 3)
                    center = (a + opposite) * 0.5
                    u, w = (a - center) / r, (b - center) / r
                    offset = r * (u + w) / (1 + u @ w)
                    ends = gmsh.model.getValue(
                        2, s, [low[0], low[1], low[0], high[1]]
                    ).reshape(2, 3)
                    axis = ends[1] - ends[0]
                    height = np.linalg.norm(axis)
                    collapse = (
                        (
                            center + offset,
                            axis / height,
                            height,
                            a - center - offset,
                            b - center - offset,
                        )
                        if height > 0
                        else None
                    )
                    features.append(
                        Feature("micro_fillet", (s,), tuple(p), r, collapse)
                    )
            elif kind == "Plane" and len(edges[s]) == 4:
                widths = sorted(occ.getMass(1, e) for e in edges[s])
                if widths[1] >= 0.15 * h or widths[2] < 20 * widths[1]:
                    continue
                # A removable shallow recess has a rectangular floor, four
                # planar sidewalls and a common, parallel enclosing rim face.
                walls = set()
                for edge in edges[s]:
                    walls.update(
                        int(t) for t in gmsh.model.getAdjacencies(1, edge)[0] if t != s
                    )
                if len(walls) != 4 or not all(
                    w in faces and gmsh.model.getType(2, w) == "Plane" for w in walls
                ):
                    continue
                rim = set.intersection(
                    *(
                        {
                            int(t)
                            for edge in edges[w]
                            for t in gmsh.model.getAdjacencies(1, edge)[0]
                        }
                        - walls
                        - {s}
                        for w in walls
                    )
                )
                normal = face_normal(gmsh, s, p)
                for top in sorted(rim):
                    if gmsh.model.getType(2, top) != "Plane":
                        continue
                    q = face_point(gmsh, top)
                    depth = (q - p) @ normal
                    if (
                        0 < depth < 0.15 * h
                        and face_normal(gmsh, top, q) @ normal > 1 - 1e-9
                    ):
                        features.append(
                            Feature(
                                "sliver",
                                tuple(sorted({s, *walls})),
                                tuple(p),
                                float(depth),
                            )
                        )
                        break
        omitted = frozenset(s for f in features for s in f.faces)
        return cls(tuple(features), omitted)
