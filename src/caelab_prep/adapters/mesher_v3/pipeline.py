"""From immutable STEP to an audited, exclusively published MSH 4.1."""

from collections import defaultdict
from dataclasses import dataclass, replace
import json
from math import isfinite
from numbers import Real
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import RLock

from caelab_prep.application.mesh_candidates import _sha
from caelab_prep.cae_core.errors import PrepError

from ..gmsh_backend import DependencyError, _GMSH_RUNTIME_HINT, _import_gmsh


_sdk_lock = RLock()
_CANDIDATE_ATTRIBUTE = "CAELabV3"


@dataclass(frozen=True)
class Part:
    original_entity: int
    mesh_entities: tuple[int, ...]
    fallback_reason: str | None = None


def _validate(step, h, order, mode, target, fallback):
    if type(order) is not int or order not in (1, 2):
        raise PrepError("invalid_mesh_order", "Mesh order must be 1 or 2")
    if mode not in ("conformal", "tied") or target not in ("calculix", "opencourant"):
        raise PrepError("invalid_mesh_request", "Unknown interface mode or solver target")
    if fallback is not False:
        raise PrepError("unsupported_mesh_policy", "The V3 mesher requires explicit zone ownership")
    if isinstance(h, bool) or not isinstance(h, Real) or not isfinite(h) or h <= 0:
        raise PrepError("invalid_mesh_size", "Target edge length must be positive and finite")
    if not step.is_file():
        raise PrepError("cad_file_missing", f"STEP input does not exist: {step}")
    if mode == "tied" and order == 2 and target == "opencourant":
        raise PrepError("solver_element_unsupported", "OpenCourant mixed ties require linear elements")


def _configure(gmsh, h):
    gmsh.option.setString("Geometry.OCCTargetUnit", "MM")
    gmsh.option.setNumber("General.Terminal", 0)
    gmsh.option.setNumber("General.NumThreads", 1)
    gmsh.option.setNumber("Mesh.Algorithm", 8)
    gmsh.option.setNumber("Mesh.AlgorithmSwitchOnFailure", 0)
    gmsh.option.setNumber("Mesh.Algorithm3D", 10)
    gmsh.option.setNumber("Mesh.CrossFieldClosestPoint", 1)
    gmsh.option.setNumber("Mesh.RecombinationAlgorithm", 3)
    gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
    gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
    gmsh.option.setNumber("Mesh.MeshSizeMin", h)
    gmsh.option.setNumber("Mesh.MeshSizeMax", h)
    gmsh.option.setNumber("Mesh.Renumber", 0)
    gmsh.option.setNumber("Mesh.MshFileVersion", 4.1)
    gmsh.option.setNumber("Mesh.Binary", 1)
    gmsh.option.setNumber("Mesh.SaveAll", 0)


def _physical_parts(gmsh, plan):
    dim = 2 if plan.shell else 3
    owners = defaultdict(list)
    for _, tag in gmsh.model.getEntities(dim):
        owner = tag if plan.shell else plan.owner_by_volume[tag]
        if not len(gmsh.model.mesh.getElementTypes(dim, tag)):
            raise PrepError("unmeshed_cad_entity", f"No mesh on CAD entity {dim}:{tag}")
        owners[owner].append(tag)
    parts = []
    for owner, entities in sorted(owners.items()):
        physical = gmsh.model.addPhysicalGroup(dim, entities, owner)
        gmsh.model.setPhysicalName(dim, physical, f"Part_{owner}")
        parts.append(Part(owner, tuple(entities)))
    return parts


def _candidate_attributes(solver_target, ties):
    payload = json.dumps({
        "version": 1, "solver_target": solver_target,
        "ties": [(tie.slave_node_tags, tie.master_element_sides) for tie in ties],
    }, separators=(",", ":"))
    # Gmsh stores attributes as text lines, including in binary MSH.
    return [payload[i:i + 256] for i in range(0, len(payload), 256)]


def read_result(msh_path):
    from .native_export import TieSurface, create_result
    from .quality_audit import mesh_volume_from_model

    path = Path(msh_path).expanduser().resolve()
    digest = _sha(path)
    try:
        gmsh = _import_gmsh()
    except DependencyError as exc:
        raise PrepError(exc.code, str(exc), exc.details) from exc
    with _sdk_lock:
        if gmsh.isInitialized():
            raise PrepError("gmsh_session_busy", "Read a V3 mesh in a process with a free Gmsh session")
        gmsh.initialize([], readConfigFiles=False, interruptible=False)
        try:
            gmsh.option.setNumber("General.Terminal", 0)
            gmsh.open(str(path))
            if _CANDIDATE_ATTRIBUTE not in gmsh.model.getAttributeNames():
                raise PrepError("candidate_version", "Generate a new V3 candidate with embedded interface data.")
            record = json.loads("".join(gmsh.model.getAttribute(_CANDIDATE_ATTRIBUTE)))
            target = record["solver_target"]
            if type(record["version"]) is not int or record["version"] != 1 or target not in ("calculix", "opencourant"):
                raise PrepError("candidate_version", "Unsupported Mesher V3 candidate metadata.")
            ties = tuple(TieSurface(tuple(slaves), tuple(tuple(side) for side in masters))
                         for slaves, masters in record["ties"])
            dim = gmsh.model.getDimension()
            parts = tuple(Part(tag, tuple(map(int, gmsh.model.getEntitiesForPhysicalGroup(dim, tag))))
                          for _, tag in gmsh.model.getPhysicalGroups(dim))
            if not parts or any(gmsh.model.getPhysicalName(dim, p.original_entity) != f"Part_{p.original_entity}"
                                for p in parts):
                raise PrepError("invalid_candidate", "The V3 mesh has invalid physical part groups.")
            result = create_result(gmsh, path, target, parts, (), ties, source_digest=digest)
            result = replace(result, mesh_volume=mesh_volume_from_model(gmsh))
        except PrepError:
            raise
        except Exception as exc:
            raise PrepError("invalid_candidate", "Cannot read the Mesher V3 candidate.", {"reason": str(exc)}) from exc
        finally:
            gmsh.finalize()
    if _sha(path) != digest:
        raise PrepError("candidate_changed", "The V3 mesh changed while being read.")
    return result


def generate(step_path, output_dir, target_size, order, mode, solver_target, allow_tet_fallback,
             *, expected_dimension=None, cancel_event=None):
    step = Path(step_path).resolve()
    out = Path(output_dir).resolve()
    _validate(step, target_size, order, mode, solver_target, allow_tet_fallback)

    def _check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise PrepError("generation_cancelled", "Mesh generation cancelled.")

    _check_cancel()

    try:
        gmsh = _import_gmsh()
    except DependencyError as exc:
        raise PrepError(exc.code, str(exc), exc.details) from exc
    from .boundary_layer import fill_residual
    from .decompose import prepare_geometry
    from .native_export import TieSurface, create_result
    from .order2 import elevate, repair_interior
    from .quality_audit import audit_current_model, audit_incidence
    from .sweep import mesh_zones
    from .tie_interface import detach_part_contacts, detach_sweep_contact

    out.mkdir(parents=True, exist_ok=True)
    published = out / "candidate.msh"
    if published.exists():
        raise FileExistsError(published)
    with _sdk_lock, TemporaryDirectory(dir=out, prefix=".mesher-") as temporary:
        staged = Path(temporary) / "candidate.msh"
        try:
            if gmsh.isInitialized():
                raise PrepError("gmsh_session_busy", "Generate a V3 mesh in a process with a free Gmsh session")
            gmsh.initialize([], readConfigFiles=False, interruptible=False)
        except PrepError:
            raise
        except Exception as exc:
            raise PrepError(
                "sdk_error", f"Gmsh initialization failed. {_GMSH_RUNTIME_HINT} Details: {exc}",
                {"diagnostic": str(exc)},
            ) from exc
        try:
            _configure(gmsh, target_size)
            model = gmsh.model
            model.add("source")
            model.occ.importShapes(str(step))
            model.occ.synchronize()
            if model.getDimension() not in (2, 3):
                raise PrepError("unsupported_cad_dimension", "Expected solid or sheet CAD")
            if expected_dimension is not None and model.getDimension() != expected_dimension:
                raise PrepError("unsupported_cad_dimension", "The shell API requires surface-only CAD")
            if model.getDimension() == 2 and solver_target == "opencourant" and order != 1:
                raise PrepError("solver_element_unsupported", "OpenCourant shell export requires linear elements")
            cad_volume = sum(model.occ.getMass(3, tag) for _, tag in model.getEntities(3))
            plan = prepare_geometry(gmsh, target_size, mode, solver_target, step=step)
            _check_cancel()
            if plan.residual_volumes and mode == "conformal" and solver_target == "opencourant":
                raise PrepError("solver_element_unsupported", "A residual OpenCourant volume requires tied mode")
            if plan.residual_volumes and not (plan.prisms or plan.curved):
                from .residual_surface import open_periodic_charts
                plan = open_periodic_charts(gmsh, plan)
            _check_cancel()
            zone_interfaces = mesh_zones(gmsh, plan) or ()
            _check_cancel()
            skins = []
            for volume in plan.residual_volumes:
                _check_cancel()
                skin = fill_residual(gmsh, volume, target_size, mode, solver_target)
                if skin is not None:
                    skins.append(skin)
            parts = _physical_parts(gmsh, plan)
            _check_cancel()
            if order == 2:
                if plan.curved or plan.ported:
                    from .pipe_skin import elevate as elevate_curved
                    elevate_curved(gmsh)
                else:
                    elevate(gmsh)
                repair_interior(gmsh)
            _check_cancel()
            ties = tuple(skin if isinstance(skin, TieSurface) else skin.resolve(gmsh)
                         for skin in (*zone_interfaces, *skins))
            if mode == "tied" and len(parts) > 1 and not plan.shell:
                ties += detach_part_contacts(gmsh, plan.owner_by_volume)
            elif mode == "tied" and len(plan.prisms) > 1:
                # The partition already provides coincident CAD traces between
                # sweep zones within this part. Preserve its original physical ID.
                ties += detach_sweep_contact(gmsh, plan.prisms)
            if mode == "tied" and not ties:
                raise PrepError("missing_tie_interface", "No independent tie interface on this model")
            audit_incidence(gmsh, ties)
            _check_cancel()
            model.setAttribute(_CANDIDATE_ATTRIBUTE, _candidate_attributes(solver_target, ties))
            gmsh.write(str(staged))
            model.add("published")
            gmsh.merge(str(staged))
            mesh_volume, minimum = audit_current_model(gmsh, solver_target, order, target_size)
            result = create_result(gmsh, published, solver_target, parts, plan.defeature_audit, ties,
                                   source_digest=_sha(staged),
                                   cad_volume=cad_volume, mesh_volume=mesh_volume, min_scaled_jacobian=minimum)
        finally:
            gmsh.finalize()
        _check_cancel()
        if order == 2:
            audit = subprocess.run([sys.executable, "-m", __package__ + ".quality_audit",
                                    str(staged), solver_target, str(order), str(target_size)],
                                   capture_output=True, text=True)
            if audit.returncode:
                raise PrepError("mesh_reopen_failed", "Quadratic mesh failed independent file audit",
                                {"diagnostic": audit.stderr.strip()})
        _check_cancel()
        os.link(staged, published)
    return result
