"""Solver-neutral shell morph fields over explicit topology.

These are independently defined profiles, not a recovered vendor algorithm.
Ring distance counts shared elements; physical distance follows perimeter edges.
Separate parts and disconnected coincident meshes never become neighbours.
"""
from __future__ import annotations

from collections import deque
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import count
import math
from types import MappingProxyType


class MorphError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ShellFace:
    part: Hashable
    nodes: tuple[Hashable, ...]


@dataclass(frozen=True)
class MorphField:
    positions: Mapping
    weights: Mapping
    distances: Mapping
    fixed_nodes: frozenset


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _point(value):
    if not isinstance(value, (tuple, list)) or len(value) != 3 or not all(_finite(x) for x in value):
        raise MorphError("invalid_morph_coordinate", "Morph coordinates and displacement require three finite numbers.")
    return tuple(value)


def profile_weight(t: float, *, fade: float, shape: str) -> float:
    """Own compact-support profile; both endpoints are returned exactly."""
    if t <= 0:
        return 1.0
    if t >= 1:
        return 0.0
    if shape == "dome":
        return ((1 - t) ** 2 * (1 + 2 * t)) ** fade
    return math.exp(-fade * t) * (1 - t)


def shell_morph_field(points: Mapping, faces: Sequence[ShellFace], seeds: Sequence,
                      displacement, *, rings=5, fade=1.25, shape="dome",
                      measured_by="rings", radius=None, fixed_nodes=()) -> MorphField:
    """Return one translation field from the nearest selected seed.

    ``rings=N`` moves only layers 0..N-1. Distance mode ignores rings and
    requires a physical radius in the same units as points/displacement.
    Nodes shared by parts, and explicitly fixed nodes, stop propagation.
    """
    if not isinstance(points, Mapping) or not points:
        raise MorphError("invalid_morph_topology", "Provide a nonempty point mapping.")
    if type(rings) is not int or not 1 <= rings <= 30:
        raise MorphError("invalid_morph_rings", "Rings must be an integer from 1 to 30.")
    if not _finite(fade) or not 1 < fade <= 10:
        raise MorphError("invalid_morph_fade", "Fade must be greater than 1 and at most 10.")
    if shape not in ("dome", "cone") or measured_by not in ("rings", "distance"):
        raise MorphError("invalid_morph_profile", "Choose Dome or Cone, measured by Rings or Distance.")
    if measured_by == "distance" and (not _finite(radius) or radius <= 0):
        raise MorphError("invalid_morph_radius", "Distance mode requires a finite positive radius.")
    delta = _point(displacement)
    if not any(delta):
        raise MorphError("no_change", "Enter a nonzero displacement.")
    xyz = {key: _point(value) for key, value in points.items()}
    if not isinstance(seeds, (tuple, list)) or not seeds or len(set(seeds)) != len(seeds):
        raise MorphError("invalid_morph_seeds", "Select each seed node once.")
    if any(seed not in xyz for seed in seeds):
        raise MorphError("invalid_morph_seeds", "Every seed must be a current node.")
    fixed = set(fixed_nodes)
    if not fixed.issubset(xyz):
        raise MorphError("invalid_morph_topology", "Every fixed boundary must be a current node.")
    owners = {}
    for face in faces:
        if not isinstance(face, ShellFace) or len(face.nodes) not in (3, 4) or len(set(face.nodes)) != len(face.nodes):
            raise MorphError("invalid_morph_topology", "Only explicit triangle and quadrilateral shell faces are supported.")
        for node in face.nodes:
            if node not in xyz:
                raise MorphError("invalid_morph_topology", "A shell face refers to a missing node.")
            owners.setdefault(node, set()).add(face.part)
    fixed.update(node for node, parts in owners.items() if len(parts) > 1)
    if any(seed not in owners for seed in seeds):
        raise MorphError("unsupported_morph_seed", "Every seed must belong to a triangle or quadrilateral shell.")
    if any(seed in fixed for seed in seeds):
        raise MorphError("fixed_morph_seed", "A seed is shared by parts or non-shell elements. Choose an interior shell node.")
    graph = {node: {} for node in owners if node not in fixed}
    for face in faces:
        n = len(face.nodes)
        pairs = ((i, j) for i in range(n) for j in range(i + 1, n)) if measured_by == "rings" else ((i, (i + 1) % n) for i in range(n))
        for i, j in pairs:
            a, b = face.nodes[i], face.nodes[j]
            if a in fixed or b in fixed:
                continue
            distance = 1.0 if measured_by == "rings" else math.dist(xyz[a], xyz[b])
            if not math.isfinite(distance) or distance <= 0:
                raise MorphError("invalid_morph_topology", "Shell edges must have finite positive lengths.")
            graph[a][b] = distance
            graph[b][a] = distance
    limit = float(rings) if measured_by == "rings" else radius
    distances = {seed: 0.0 for seed in seeds}
    if measured_by == "rings":
        queue = deque(seeds)
        while queue:
            node = queue.popleft()
            following = distances[node] + 1.0
            if following > limit:
                continue
            for neighbour in graph[node]:
                if neighbour not in distances:
                    distances[neighbour] = following
                    queue.append(neighbour)
    else:
        serial = count()
        queue = [(0.0, next(serial), node) for node in seeds]
        while queue:
            distance, _, node = heappop(queue)
            if distance != distances[node]:
                continue
            for neighbour, length in graph[node].items():
                following = distance + length
                if following <= limit and following < distances.get(neighbour, math.inf):
                    distances[neighbour] = following
                    heappush(queue, (following, next(serial), neighbour))
    weights = {node: profile_weight(distance / limit, fade=fade, shape=shape)
               for node, distance in distances.items()}
    positions = {}
    for node, weight in weights.items():
        if weight == 0:
            continue
        value = tuple(x + weight * shift for x, shift in zip(xyz[node], delta))
        positions[node] = _point(value)
    return MorphField(MappingProxyType(positions), MappingProxyType(weights),
                      MappingProxyType(distances), frozenset(fixed))
