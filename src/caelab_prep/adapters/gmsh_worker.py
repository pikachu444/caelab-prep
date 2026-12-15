"""Prep surface policy and SDK diagnostics for the standalone Gmsh worker."""

from __future__ import annotations

import argparse
import contextlib
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import sys
import uuid

from caelab_mesher.adapters.gmsh_worker import (
    WorkerFailure, generate as _generate, _uuid, _identity, _entity_closure,
    _prepare_interfaces, _check_mesh_interfaces, _cylinder_material_side_probes, _blend_material_side_probes,
    _conical_material_side_probes, _sdk_nodes, _sdk_blocks, _elements, _metrics,
    _affine_midpoints, _elevation_mapping, _preserve_msh_coordinates, _serialization,
    _surface_boundary, _tet_topology, _volume_inventory,
)


def _start_gmsh(*, version_required_for=None, read_config_files=False, load_error_code="sdk_error"):
    from .gmsh_backend import DependencyError, _GMSH_RUNTIME_HINT, _import_gmsh

    try:
        gmsh = _import_gmsh()
    except DependencyError as exc:
        raise WorkerFailure(exc.code, str(exc), **exc.details) from exc
    if version_required_for and getattr(gmsh, "__version__", None) != "4.15.2":
        raise WorkerFailure("dependency_error", f"{version_required_for} requires the Gmsh 4.15.2 SDK")
    try:
        gmsh.initialize(readConfigFiles=read_config_files, interruptible=False)
    except Exception as exc:
        code = load_error_code if isinstance(exc, (AttributeError, OSError)) else "sdk_error"
        raise WorkerFailure(
            code, f"Gmsh initialization failed. {_GMSH_RUNTIME_HINT} Details: {exc}", diagnostic=str(exc),
        ) from exc
    return gmsh


def _generate_surface_volume(request):
    from .gmsh_backend import _surface_parameters, GmshBackendError
    try:
        parameters = _surface_parameters(request["mesh_size"], length_unit=request["length_unit"],
            **{key: request[key] for key in ("element_order", "smoothing_iterations", "relaxation",
                "minimum_scaled_jacobian", "maximum_edge_aspect_ratio", "volume_optimizer") if key in request})
        if request.get("dimension", 3) != 3:
            raise GmshBackendError("invalid_request", "Surface volume generation requires dimension 3")
    except (GmshBackendError, KeyError) as exc:
        raise WorkerFailure("invalid_request", str(exc)) from exc
    source, out = Path(request["source"]).resolve(), Path(request["output_dir"]).resolve()
    if not source.is_file() or source.suffix.lower() != ".msh":
        raise WorkerFailure("invalid_request", "A captured closed tri3 MSH is required")
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if request.get("source_sha256", digest) != digest:
        raise WorkerFailure("source_changed", "The captured surface bytes changed before generation")
    out.mkdir(parents=True, exist_ok=True)
    msh, metadata = out / "mesh.msh", out / "metadata.json"
    if msh.exists() or metadata.exists():
        raise WorkerFailure("invalid_request", "Surface volume output assets already exist")
    try:
        from ..application.surface_tet import load_closed_surface, tetra_metrics, smooth_tet4
        surface = load_closed_surface(source, length_unit=parameters["length_unit"])
    except Exception as exc:
        raise WorkerFailure(getattr(exc, "code", "invalid_surface"), str(exc), **getattr(exc, "details", {})) from exc
    gmsh = _start_gmsh(version_required_for="Surface volume generation")
    options = {"General.NumThreads": 1, "Mesh.MeshSizeMin": parameters["mesh_size"],
        "Mesh.MeshSizeMax": parameters["mesh_size"], "Mesh.ElementOrder": 1, "Mesh.Algorithm3D": 1,
        "Mesh.MeshOnlyEmpty": 1, "Mesh.Renumber": 0, "Mesh.Optimize": 1,
        "Mesh.OptimizeNetgen": 0, "Mesh.Smoothing": 0, "Mesh.HighOrderOptimize": 0,
        "Mesh.SecondOrderLinear": 1, "Mesh.SaveAll": 1, "Mesh.Binary": 0, "Mesh.MshFileVersion": 4.1}
    try:
        gmsh.option.setNumber("General.Terminal", 1); gmsh.logger.start()
        for name, value in options.items(): gmsh.option.setNumber(name, value)
        gmsh.model.add("caelab-closed-tri-surface")
        tag = gmsh.model.addDiscreteEntity(2)
        gmsh.model.mesh.addNodes(2, tag, list(surface.node_ids), [value for xyz in surface.coordinates for value in xyz])
        gmsh.model.mesh.addElementsByType(tag, 2, list(surface.triangle_ids), [node for tri in surface.triangles for node in tri])
        loop = gmsh.model.geo.addSurfaceLoop([tag])
        volume = gmsh.model.geo.addVolume([loop]); gmsh.model.geo.synchronize()
        gmsh.model.mesh.generate(3)
        nodes = _sdk_nodes(gmsh)
        boundary_blocks, volume_blocks = _sdk_blocks(gmsh, 2, 2), _sdk_blocks(gmsh, 3, 4)
        boundary = _surface_boundary(surface, nodes, boundary_blocks)
        tetrahedra = _elements(volume_blocks)
        topology = _tet_topology(surface, tetrahedra)
        before = _metrics(nodes, tetrahedra, parameters, tetra_metrics)
        if any(row.get("problem") or row["signed_volume"] <= 0 for row in before["cells"]):
            raise WorkerFailure("mesh_topology", "Generated Tet4 contains invalid cells", element_ids=[row["id"] for row in before["cells"] if row.get("problem") or row["signed_volume"] <= 0])
        optimization = {"method": parameters["volume_optimizer"],
            "context": "fresh geo-created volume after Delaunay/default Gmsh optimization and before interior Laplacian",
            "before": _volume_inventory(gmsh, nodes, boundary_blocks, volume_blocks),
            "quality_before": before, "boundary_before": boundary, "topology_before": topology,
            "netgen": {"performed": parameters["volume_optimizer"] == "netgen", "force": False,
                       "niter": 1, "dim_tags": [[3, int(volume)]]}}
        if parameters["volume_optimizer"] == "netgen":
            gmsh.model.mesh.optimize("Netgen", force=False, niter=1, dimTags=[(3, volume)])
            nodes = _sdk_nodes(gmsh)
            boundary_blocks, volume_blocks = _sdk_blocks(gmsh, 2, 2), _sdk_blocks(gmsh, 3, 4)
            tetrahedra = _elements(volume_blocks)
            optimization["after"] = _volume_inventory(gmsh, nodes, boundary_blocks, volume_blocks)
            optimization["quality_after"] = _metrics(nodes, tetrahedra, parameters, tetra_metrics)
            try:
                boundary = _surface_boundary(surface, nodes, boundary_blocks)
                topology = _tet_topology(surface, tetrahedra)
                if any(row.get("problem") or row["signed_volume"] <= 0 for row in optimization["quality_after"]["cells"]):
                    raise WorkerFailure("mesh_topology", "Netgen produced invalid Tet4 cells",
                        element_ids=[row["id"] for row in optimization["quality_after"]["cells"]
                                     if row.get("problem") or row["signed_volume"] <= 0])
            except WorkerFailure as exc:
                optimization["failure"] = {"code": exc.code, "message": str(exc), "details": exc.details}
                evidence = out / "volume-optimization.json"
                with evidence.open("x", encoding="utf-8") as stream:
                    json.dump(optimization, stream, allow_nan=False)
                raise WorkerFailure(exc.code, str(exc), **exc.details, optimization_evidence=str(evidence)) from exc
            optimization.update(boundary_after=boundary, topology_after=topology)
            before = optimization["quality_after"]
        else:
            optimization.update(after=optimization["before"], quality_after=before,
                                boundary_after=boundary, topology_after=topology)
        ids = tuple(nodes)
        moved, smoothing = smooth_tet4(ids, tuple(nodes.values()), tuple(tetrahedra.values()), surface.node_ids,
            iterations=parameters["smoothing_iterations"], relaxation=parameters["relaxation"])
        if len(moved) != len(ids):
            raise WorkerFailure("smoothing_contract", "The smoother changed the node inventory")
        moved = dict(zip(ids, map(tuple, moved)))
        _surface_boundary(surface, moved, boundary_blocks)
        for identifier, xyz in moved.items():
            if xyz != nodes[identifier]: gmsh.model.mesh.setNode(identifier, list(xyz), [])
        nodes = _sdk_nodes(gmsh)
        if nodes != moved:
            raise WorkerFailure("smoothing_contract", "The SDK did not retain the accepted interior coordinates")
        _surface_boundary(surface, nodes, boundary_blocks)
        after = _metrics(nodes, tetrahedra, parameters, tetra_metrics)
        if any(row.get("problem") or row["signed_volume"] <= 0 for row in after["cells"]):
            raise WorkerFailure("mesh_topology", "Smoothing produced nonpositive Tet4 cells")
        elevation = {"performed": False, "element_id_mapping": []}
        if parameters["element_order"] == 2:
            parent_triangles = _elements(boundary_blocks)
            parent_nodes = nodes
            gmsh.model.mesh.setOrder(2)
            elevated_nodes = _sdk_nodes(gmsh)
            if any(elevated_nodes.get(identifier) != xyz for identifier, xyz in parent_nodes.items()):
                raise WorkerFailure("affine_tet10", "Elevation changed original parent node IDs or coordinates")
            mapping = _elevation_mapping(parent_triangles, tetrahedra,
                _elements(_sdk_blocks(gmsh, 2, 9)), _elements(_sdk_blocks(gmsh, 3, 11)))
            if any(row["parent_id"] != row["elevated_id"] for row in mapping):
                gmsh.model.mesh.renumberElements([row["elevated_id"] for row in mapping],
                                                [row["restored_id"] for row in mapping])
            elevation = {"performed": True, "element_id_mapping": mapping,
                         "matching": "oriented cyclic triangle corners and exact ordered tetrahedron corners"}
        order = parameters["element_order"]
        boundary_blocks = _sdk_blocks(gmsh, 2, 2 if order == 1 else 9)
        volume_blocks = _sdk_blocks(gmsh, 3, 4 if order == 1 else 11)
        final_tets = _elements(volume_blocks)
        if {identifier: conn[:4] for identifier, conn in final_tets.items()} != tetrahedra:
            raise WorkerFailure("affine_tet10", "Elevation changed parent Tet4 IDs or corners")
        nodes = _sdk_nodes(gmsh)
        _surface_boundary(surface, nodes, boundary_blocks)
        affine = _affine_midpoints(nodes, final_tets, _elements(boundary_blocks), order)
        gmsh.write(str(msh))
        from .msh_worker import read_msh
        written = read_msh(msh)
        if written["format_version"] != "4.1":
            raise WorkerFailure("serialization_changed", "Surface volume output must be ASCII MSH 4.1")
        _, original_serialization = _serialization(nodes, boundary_blocks + volume_blocks, written)
        encoding = _preserve_msh_coordinates(msh, nodes)
        written = read_msh(msh)
        written_nodes, serialization = _serialization(nodes, boundary_blocks + volume_blocks, written)
        serialization.update(**encoding, gmsh_original=original_serialization)
        written_boundary = [block for block in written["blocks"] if block["dimension"] == 2]
        written_tets = _elements([block for block in written["blocks"] if block["dimension"] == 3])
        written_boundary_report = _surface_boundary(surface, written_nodes, written_boundary)
        written_topology = _tet_topology(surface, written_tets)
        affine_written = _affine_midpoints(written_nodes, written_tets, _elements(written_boundary), order)
        quality = _metrics(written_nodes, written_tets, parameters, tetra_metrics)
        messages = list(gmsh.logger.get())
        errors = [message for message in messages if message.startswith("Error:")]
        if errors: raise WorkerFailure("sdk_error", "Gmsh logged errors", errors=errors)
        with source.open("rb") as stream:
            unchanged = hashlib.file_digest(stream, "sha256").hexdigest() == digest
        if not unchanged:
            raise WorkerFailure("source_changed", "The captured surface changed during generation")
        result = {"schema_version": 1, "source_kind": "surface_tet",
            "status": "quality_passed" if quality["passed"] and affine_written["passed"] else "quality_failed",
            "backend": {"name": "gmsh", "version": gmsh.__version__},
            "mesh_uuid": str(uuid.uuid4()), "length_unit": parameters["length_unit"],
            "source": {"path": request.get("original_source", str(source)), "captured_path": str(source), "sha256": digest},
            "assets": {"source": str(source), "msh": str(msh), "metadata": str(metadata)},
            "source_surface": asdict(surface), "mesh": {"nodes": written["nodes"], "blocks": written["blocks"]},
            "recipe": {**parameters, "algorithm3d": "delaunay", "smoothing_method": "interior_laplacian", "options": options,
                "quality_definitions": {"corner_scaled_jacobian": "surface_tet.tetra_metrics.corner_scaled_jacobian",
                    "edge_aspect_ratio": "maximum corner edge length / minimum corner edge length"}},
            "generation": {"laplacian": smoothing, "elevation": elevation,
                "volume_optimization": optimization,
                "gmsh_optimization": {"enabled": True, "method": "Gmsh default tetrahedral optimization"},
                "inventory": [{"dimension": block["dimension"], "element_type": block["element_type"], "order": block["order"], "count": len(block["ids"])} for block in written["blocks"]],
                "before_smoothing": before, "after_smoothing": after, "sdk_messages": messages},
            "topology": {**written_boundary_report, **written_topology, "positive_parent_volumes": True,
                         "sdk": {**boundary, **topology},
                         "written": {**written_boundary_report, **written_topology}},
            "quality": quality, "affine": {**affine_written, "sdk_maximum_midpoint_error": affine["maximum_midpoint_error"]},
            "serialization": serialization, "diagnostics": [], "sdk_error_count": 0}
        temporary = metadata.with_suffix(".json.tmp")
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, allow_nan=False)
        temporary.replace(metadata)
        return result
    except WorkerFailure:
        raise
    except Exception as exc:
        raise WorkerFailure(getattr(exc, "code", "sdk_error"), str(exc), **getattr(exc, "details", {})) from exc
    finally:
        if gmsh.isInitialized(): gmsh.finalize()


def generate(request):
    if request.get("source_kind") == "sdk_probe":
        gmsh = _start_gmsh(read_config_files=True, load_error_code="dependency_error")
        gmsh.finalize()
        return {"schema_version": 1}
    if request.get("source_kind") != "closed_tri_surface":
        return _generate(request)
    cad_only = {"advanced", "minimum_mesh_size", "expected_coordinate_length_unit",
                "probe_cylinder_material_side", "probe_cylindrical_blends", "probe_conical_blends",
                "washer_rim_divisions", "washer_width", "washer_layers", "fillet_suppression_threshold"}
    if cad_only.intersection(request):
        raise WorkerFailure("unsupported_criteria", "CAD criteria require a CAD source",
                            criteria=sorted(cad_only.intersection(request)))
    return _generate_surface_volume(request)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--mesh-size", type=float)
    parser.add_argument("--dimension", type=int, default=3)
    args = parser.parse_args(argv)
    if args.request:
        try:
            request = json.loads(args.request.read_text(encoding="utf-8"))
        except Exception as exc:
            request = None
            failure = {"code": "invalid_request", "message": str(exc)}
    elif args.source is not None and args.output_dir is not None and args.mesh_size is not None:
        request = {"source": str(args.source), "output_dir": str(args.output_dir),
                   "mesh_size": args.mesh_size, "dimension": args.dimension}
    else:
        parser.error("provide --request or --source, --output-dir and --mesh-size")
    # Native libraries can write directly to fd 1: redirect it, not only Python print.
    protocol = os.fdopen(os.dup(sys.stdout.fileno()), "w", encoding="utf-8")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    with contextlib.redirect_stdout(sys.stderr):
        try:
            if request is None:
                response = {"ok": False, "error": failure}
            else:
                response = {"ok": True, "result": generate(request)}
        except WorkerFailure as exc:
            response = {"ok": False, "error": {"code": exc.code, "message": str(exc)}}
            if exc.details: response["error"]["details"] = exc.details
        except Exception as exc:
            response = {"ok": False, "error": {"code": "invalid_request", "message": str(exc)}}
        protocol.write(json.dumps(response, ensure_ascii=False, allow_nan=False) + "\n")
        protocol.flush()
        protocol.close()
    return 0 if response["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
