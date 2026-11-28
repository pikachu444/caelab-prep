"""Invariant STEP partitioning, prismatic section classification and ownership."""

from dataclasses import dataclass
from itertools import combinations

import numpy as np

from caelab_prep.cae_core.errors import PrepError

from .defeature import bounded_repair, face_normal, face_point
from .interfaces import imprint_assembly
from .surface_quad import rectangular_panel
from .virtual_topology import VirtualTopologyGraph


@dataclass(frozen=True)
class Prism:
    volume: int
    source: int
    target: int
    vector: np.ndarray


@dataclass(frozen=True)
class GeometryPlan:
    owner_by_volume: dict
    residual_volumes: tuple
    defeature_audit: tuple
    shell: bool
    h: float
    mode: str
    solver_target: str
    prisms: tuple = ()
    curved: tuple = ()
    fillets: tuple = ()
    stack: object | None = None


def _faces(gmsh, volume):
    return [tag for _, tag in gmsh.model.getBoundary([(3, volume)], oriented=False)]


def _prism(gmsh, volume, h, axis=None):
    model = gmsh.model
    faces = _faces(gmsh, volume)
    panels = [(f, rectangular_panel(gmsh, f, h)) for f in faces]
    options = []
    for (a, first), (b, second) in combinations(panels, 2):
        if first is None or second is None:
            continue
        if len(first.holes) != len(second.holes):
            continue
        normal = np.cross(*first.axes)
        if axis is not None and abs(normal @ axis) < 1 - 1e-9:
            continue
        if abs(normal @ np.cross(*second.axes)) < 1 - 1e-9:
            continue
        ca, cb = (np.asarray(model.occ.getCenterOfMass(2, f)) for f in (a, b))
        vector = cb - ca
        thickness = float(np.linalg.norm(vector))
        if thickness <= 1e-8 * h or np.linalg.norm(np.cross(vector, normal)) > 1e-8 * h:
            continue
        if abs(
            model.occ.getMass(3, volume) - model.occ.getMass(2, a) * thickness
        ) > 1e-8 * model.occ.getMass(3, volume):
            continue
        if any(
            f not in (a, b) and panel is None and model.getType(2, f) != "Cylinder"
            for f, panel in panels
        ):
            continue
        source_xyz = (
            np.array([model.getValue(0, t, []) for t in first.corners]) + vector
        )
        target_xyz = np.array([model.getValue(0, t, []) for t in second.corners])
        if (
            np.linalg.norm(source_xyz[:, None, :] - target_xyz, axis=2)
            .min(axis=1)
            .max()
            > 1e-7 * h
        ):
            continue
        if not all(
            any(
                abs(s.radius - t.radius) < 1e-7 * h
                and np.linalg.norm(
                    first.origin
                    + s.uv @ first.axes
                    + vector
                    - second.origin
                    - t.uv @ second.axes
                )
                < 1e-7 * h
                for t in second.holes
            )
            for s in first.holes
        ):
            continue
        options.append((thickness, a, b, vector))
    if options:
        _, a, b, vec = min(options, key=lambda x: x[:3])
        return Prism(volume, a, b, vec)
    return None


def _parallel_cylinders(gmsh, volumes):
    axes = []
    for v in volumes:
        for s in _faces(gmsh, v):
            kind = gmsh.model.getType(2, s)
            if kind == "Cylinder":
                lo, hi = gmsh.model.getParametrizationBounds(2, s)
                derivatives = gmsh.model.getDerivative(2, s, (lo + hi) * 0.5).reshape(
                    2, 3
                )
                axis = derivatives[1] / np.linalg.norm(derivatives[1])
                if axes and abs(axis @ axes[0]) < 1 - 1e-9:
                    return None
                axes.append(axis)
            elif kind != "Plane":
                return None
    return axes[0] if axes else None


def _plane_tool(gmsh, center, normal, tangent, size):
    occ = gmsh.model.occ
    v = np.cross(normal, tangent)
    v /= np.linalg.norm(v)
    u = np.cross(v, normal)
    corners = [
        occ.addPoint(*(center + size * (i * u + j * v)))
        for i, j in ((-1, -1), (1, -1), (1, 1), (-1, 1))
    ]
    return occ.addPlaneSurface(
        [
            occ.addCurveLoop(
                [occ.addLine(a, b) for a, b in zip(corners, corners[1:] + corners[:1])]
            )
        ]
    )


def _partition_prismatic(gmsh, owners, axis, h, exclude):
    """Continue internal planar shoulders with planes parallel/normal to the travel."""
    occ = gmsh.model.occ
    vertices = np.array(
        [gmsh.model.getValue(0, t, []) for _, t in gmsh.model.getEntities(0)]
    )
    if not len(vertices):
        return None
    center = vertices.mean(axis=0)
    scale = np.linalg.norm(vertices - center, axis=1).max()
    tools, planes = [], []
    for face in sorted({f for v in owners for f in _faces(gmsh, v)} - set(exclude)):
        if gmsh.model.getType(2, face) != "Plane":
            continue
        p = face_point(gmsh, face)
        normal = face_normal(gmsh, face, p)
        if 1e-9 < abs(normal @ axis) < 1 - 1e-9:
            continue
        span = (vertices - p) @ normal
        if min(span) >= -1e-7 * h or max(span) <= 1e-7 * h:
            continue
        if any(
            abs((q - p) @ normal) < 1e-7 * h and abs(n @ normal) > 1 - 1e-9
            for q, n in planes
        ):
            continue
        tangent = gmsh.model.getDerivative(2, face, [0.0, 0.0])[:3]
        planes.append((p, normal))
        anchor = center + ((p - center) @ normal) * normal
        tools.append((2, _plane_tool(gmsh, anchor, normal, tangent, 2 * scale)))
    if not tools:
        return None
    originals = [(3, v) for v in owners]
    copies = occ.copy(originals)
    _, mapping = occ.fragment(copies, tools)
    occ.synchronize()
    new = {
        t: owners[src]
        for (_, src), row in zip(originals, mapping)
        for d, t in row
        if d == 3
    }
    sweeps = [_prism(gmsh, v, h, axis) for v in new]
    accepted = bool(sweeps) and all(s is not None for s in sweeps)
    occ.remove(originals if accepted else [(3, v) for v in new], recursive=True)
    occ.synchronize()
    for dim in (2, 1, 0):
        loose = [
            (dim, t)
            for _, t in gmsh.model.getEntities(dim)
            if not len(gmsh.model.getAdjacencies(dim, t)[0])
        ]
        if loose:
            occ.remove(loose, recursive=True)
            occ.synchronize()
    return (new, tuple(sweeps)) if accepted else None


def prepare_geometry(gmsh, h, mode, solver_target):
    model = gmsh.model
    roots = model.getEntities(3)
    if not roots:
        sheets = model.getEntities(2)
        if not sheets:
            raise PrepError(
                "unsupported_cad_dimension", "The STEP model has no sheet or solid."
            )
        if len(sheets) > 1:
            model.occ.fragment(sheets[:1], sheets[1:])
            model.occ.synchronize()
        return GeometryPlan({}, (), (), True, h, mode, solver_target)
    provenance, audit, exclude, fillets = {}, [], set(), []
    for _, v in roots:
        graph = VirtualTopologyGraph.from_volume(gmsh, v, h)
        candidate, repaired = bounded_repair(gmsh, v, graph.features, h)
        if candidate == v:
            exclude.update(graph.omitted_from_slicing)
            audit.extend(
                {
                    "kind": f.kind,
                    "action": "virtual_slicing",
                    "point_mm": f.point,
                    "deviation_mm": 0.0,
                }
                for f in graph.features
            )
        if repaired:
            fillets.extend(
                f.collapse
                for f in graph.features
                if f.collapse is not None and np.linalg.norm(f.collapse[3]) <= 0.05 * h
            )
        provenance[candidate] = v
        audit.extend(repaired)
    assembly = imprint_assembly(gmsh, [(3, v) for v in provenance])
    owners = {v: provenance[src] for v, src in assembly.owner_by_volume.items()}
    if len(owners) == 1:
        from .curved_sweep import classify

        (volume,) = owners
        curved = classify(gmsh, volume, h)
        if curved is not None:
            return GeometryPlan(
                owners,
                (),
                tuple(audit),
                False,
                h,
                mode,
                solver_target,
                curved=((volume, curved),),
            )
    axis = _parallel_cylinders(gmsh, owners)
    sweeps = tuple(_prism(gmsh, v, h, axis) for v in owners)
    if all(s is not None for s in sweeps):
        return GeometryPlan(
            owners,
            (),
            tuple(audit),
            False,
            h,
            mode,
            solver_target,
            sweeps,
            fillets=tuple(fillets),
        )
    if axis is not None and len(owners) > 1:
        from .section_stack import classify_stack

        stack = classify_stack(gmsh, owners, axis, h)
        if stack is not None:
            return GeometryPlan(
                owners, (), tuple(audit), False, h, mode, solver_target, stack=stack
            )
    if axis is not None:
        split = _partition_prismatic(gmsh, owners, axis, h, exclude)
        if split:
            owners, sweeps = split
            return GeometryPlan(
                owners,
                (),
                tuple(audit),
                False,
                h,
                mode,
                solver_target,
                sweeps,
                fillets=tuple(fillets),
            )
        from .section_stack import classify_stack

        stack = classify_stack(gmsh, owners, axis, h)
        if stack is not None:
            return GeometryPlan(
                owners, (), tuple(audit), False, h, mode, solver_target, stack=stack
            )
    return GeometryPlan(
        owners, tuple(owners), tuple(audit), False, h, mode, solver_target
    )
