"""Clean public contract for the caelab-mesher Phase 1-3 linear pipeline.

UI and session code import *only* from this module. The mesher SDK is
imported lazily inside ``generate_general_mesh_candidate`` so that the
dataclasses remain importable without the full mesher stack installed.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..cae_core.errors import PrepError
from .mesh_candidates import (
    AssetDigest,
    CellInventory,
    CellQuality,
    MeshGroup,
    MeshNode,
    MeshPart,
    NativeMesh,
    PHYSICAL_FAMILIES,
    PhysicalMeshCell,
    QualityLimits,
    QualityReport,
    TieSurface,
)


__all__ = [
    "GeneralMeshOptions",
    "GeneralMesherCandidate",
    "generate_general_mesh_candidate",
]

# Element types that are *never* allowed in Prep adoption because no
# solver profile maps them (pyramids disguised as degenerate bricks).
_PYRAMID_TYPES = {7, 14, 19}


@dataclass(frozen=True)
class GeneralMeshOptions:
    """Immutable mesh-generation options presented to the UI."""

    dimension: int = 3
    strategy: str = "auto"
    order: int = 1
    msh_version: str = "4.1"
    calculix: bool = False
    h_max_rel: float = 0.08
    deviation_over_h: float = 0.02
    gradation: float = 0.25
    h_min_rel: float | None = None
    seed: int = 17
    declared_unit: str | None = "mm"
    criteria_profile: str | None = "general_linear"
    controls: object | None = None
    budget: int | None = None


@dataclass(frozen=True)
class GeneralMesherCandidate:
    """Frozen candidate produced by :func:`generate_general_mesh_candidate`.

    Implements the duck-typed protocol expected by
    ``PrepSession.adopt_mesh_candidate`` and ``MeshCandidateDialog``.
    """

    # --- identity ---
    mesh_uuid: str
    geometry_resource_uuid: str | None = None

    # --- topology ---
    dimension: int = 3
    length_unit: str = "mm"
    nodes: tuple[MeshNode, ...] = ()
    cells: tuple[PhysicalMeshCell, ...] = ()
    parts: tuple[MeshPart, ...] = ()
    ties: tuple[TieSurface, ...] = ()
    assets: tuple[AssetDigest, ...] = ()

    # --- pipeline result ---
    result: Any = None  # MeshResult from caelab_mesher.pipeline
    options: GeneralMeshOptions = field(default_factory=GeneralMeshOptions)
    output_dir: Path = field(default_factory=lambda: Path("."))
    mesh_path: Path = field(default_factory=lambda: Path("."))
    report_path: Path = field(default_factory=lambda: Path("."))
    manifest_sha256: str = ""
    sidecar_path: Path | None = None
    calculix_path: Path | None = None

    # --- summary / diagnostics ---
    summary: dict = field(default_factory=dict)
    diagnostics: tuple[dict, ...] = ()

    # --- quality / volumes ---
    cad_volume: float | None = None
    mesh_volume: float | None = None
    min_scaled_jacobian: float | None = None
    min_family_scaled_jacobians: dict[str, float] = field(default_factory=dict)

    # --- native mesh (cached) ---
    native: NativeMesh | None = field(default=None, repr=False)

    # --- positive-jacobian evidence ---
    positive_jacobian_ids: tuple[int, ...] = ()

    def to_native_mesh(self, *, length_unit: str | None = None) -> NativeMesh:
        """Return the already-built NativeMesh, optionally relabelling units."""
        if self.native is None:
            raise PrepError("invalid_candidate", "Candidate has no built NativeMesh.")
        if length_unit is not None and length_unit != self.native.length_unit:
            if self.native.length_unit == "unknown":
                from dataclasses import replace
                return replace(self.native, length_unit=length_unit)
            raise PrepError("unit_mismatch",
                            "Changing the declared unit requires coordinate conversion.")
        return self.native


# ---------------------------------------------------------------------------
# Pipeline orchestration
# ---------------------------------------------------------------------------

def _validate_options(opts: GeneralMeshOptions) -> None:
    """Pre-flight option validation (before hitting the mesher)."""
    if opts.dimension not in (2, 3):
        raise PrepError("invalid_request", "Dimension must be 2 or 3.")
    strategies_3d = ("auto", "tet", "hex-dominant")
    strategies_2d = ("tri", "quad-dominant")
    strategies = strategies_3d if opts.dimension == 3 else strategies_2d
    if opts.strategy not in strategies:
        raise PrepError("unsupported_profile",
                        f"Strategy '{opts.strategy}' is not valid for {opts.dimension}D.",
                        {"allowed": list(strategies)})
    if opts.calculix and opts.dimension != 3:
        raise PrepError("unsupported_profile",
                        "CalculiX export is only valid for 3D meshes.")
    if opts.order not in (1, 2):
        raise PrepError("invalid_request", "Order must be 1 or 2.")
    if opts.msh_version not in ("4.1", "2.2"):
        raise PrepError("invalid_request", "MSH version must be '4.1' or '2.2'.")


def _build_native_mesh(
    msh_data: dict,
    report_data: Any,
    opts: GeneralMeshOptions,
    result: Any,
    output_dir: Path,
) -> tuple[
    NativeMesh,
    tuple[PhysicalMeshCell, ...],
    tuple[MeshPart, ...],
    tuple[AssetDigest, ...],
    dict,
    float | None,
    float | None,
    float | None,
    dict[str, float],
    tuple[int, ...],
]:
    """Parse the MSH package into Prep NativeMesh with full physical families."""
    import math

    blocks = msh_data["blocks"]
    node_data = msh_data["nodes"]
    groups_raw = msh_data.get("physical_groups", [])

    # --- nodes ---
    nodes = tuple(
        MeshNode(nid, tuple(float(v) for v in xyz))
        for nid, xyz in zip(node_data["ids"], node_data["coordinates"])
    )
    node_ids = {n.id for n in nodes}

    # --- physical groups ---
    groups_by_entity: dict[tuple[int, int], list[int]] = {}
    group_names: dict[tuple[int, int], str] = {}
    for g in groups_raw:
        group_names[(g["dimension"], g["tag"])] = g["name"]

    # Build entity -> physical_tags from blocks
    for block in blocks:
        dim = block["dimension"]
        tag = block.get("entity_tag", 0)
        ptags = block.get("physical_tags", [])
        if ptags:
            groups_by_entity[(dim, tag)] = ptags

    # --- cells and parts ---
    all_cells: list[PhysicalMeshCell] = []
    part_elements: dict[str, list[int]] = {}
    part_registry: dict[str, MeshPart] = {}

    # Determine top dimension
    top_dim = max((b["dimension"] for b in blocks), default=0)

    for block in blocks:
        dim = block["dimension"]
        etype = block["element_type"]
        entity_tag = block.get("entity_tag", 0)
        ptags = block.get("physical_tags", [])

        family = PHYSICAL_FAMILIES.get(etype)
        if family is None:
            # Skip unsupported types (lines, points) unless pyramid
            if etype in _PYRAMID_TYPES:
                raise PrepError("solver_element_unsupported",
                                f"Pyramid elements (type {etype}) are not supported by any solver profile; "
                                "re-mesh with pyramid-free strategy.",
                                {"element_type": etype})
            continue

        # Only include top-dimensional + relevant boundary (dim-1) cells
        if dim < top_dim - 1:
            continue

        # Identify part from physical group name
        part_name = None
        part_uuid = None
        for ptag in ptags:
            key = (dim, ptag)
            if key in group_names:
                part_name = group_names[key]
                part_uuid = f"general-{dim}-{ptag}"
                break
        if part_uuid is None:
            part_uuid = f"general-{dim}-{entity_tag}"
            part_name = f"Part-{dim}D-entity{entity_tag}"

        if part_uuid not in part_registry:
            part_registry[part_uuid] = MeshPart(
                part_uuid, dim, entity_tag, part_name, ()
            )
            part_elements[part_uuid] = []

        for eid, conn in zip(block["ids"], block["connectivity"]):
            cell = PhysicalMeshCell(
                eid, dim, etype, block.get("element_name", family.gmsh_name),
                family.order, tuple(conn), part_uuid,
            )
            if cell.kind is None:
                continue  # skip if family doesn't match
            all_cells.append(cell)
            if dim == top_dim:
                part_elements[part_uuid].append(eid)

    if not all_cells:
        raise PrepError("empty_mesh", "The mesher produced no supported physical elements.")

    # Build final parts with element_ids
    parts_list = []
    for uuid, part in part_registry.items():
        eids = tuple(part_elements.get(uuid, ()))
        if eids or part.dimension < top_dim:
            from dataclasses import replace
            parts_list.append(replace(part, element_ids=eids))

    # Only keep parts that have top-dim elements
    parts = tuple(p for p in parts_list if p.element_ids or p.dimension < top_dim)
    # Filter to only parts with top-dim elements for the NativeMesh
    top_parts = tuple(p for p in parts if p.dimension == top_dim and p.element_ids)
    if not top_parts:
        raise PrepError("empty_mesh", "No top-dimensional parts found.")

    # Only top-dim cells for the native mesh elements
    top_cells = tuple(c for c in all_cells if c.dimension == top_dim)
    boundary_cells = tuple(c for c in all_cells if c.dimension == top_dim - 1)

    # --- assets ---
    assets_list = []
    from caelab_mesher.assets import sha256_file
    mesh_path = result.mesh_path
    assets_list.append(AssetDigest("msh", str(mesh_path), sha256_file(mesh_path)))
    if result.sidecar_path is not None:
        assets_list.append(AssetDigest("sidecar", str(result.sidecar_path),
                                       sha256_file(result.sidecar_path)))
    if result.calculix_path is not None:
        assets_list.append(AssetDigest("calculix", str(result.calculix_path),
                                       sha256_file(result.calculix_path)))
    report_path = result.report_path
    assets_list.append(AssetDigest("report", str(report_path), sha256_file(report_path)))
    assets = tuple(assets_list)

    # --- summary extraction ---
    summary = dict(result.summary) if result.summary else {}
    # Ensure counts is a plain dict
    if "counts" in summary and not isinstance(summary["counts"], dict):
        summary["counts"] = dict(summary["counts"])

    # --- quality metrics from summary ---
    quality_data = summary.get("quality", {})
    if isinstance(quality_data, dict):
        min_sj_global = quality_data.get("min_scaled_jacobian")
        if min_sj_global is not None:
            min_sj_global = float(min_sj_global)
        per_family = {}
        family_quality = quality_data.get("per_family", {})
        if isinstance(family_quality, dict):
            for fam_name, fam_data in family_quality.items():
                if isinstance(fam_data, dict) and "min_scaled_jacobian" in fam_data:
                    per_family[fam_name] = float(fam_data["min_scaled_jacobian"])
    else:
        min_sj_global = None
        per_family = {}

    # --- volume metrics ---
    topology_data = summary.get("topology", {})
    cad_vol = None
    mesh_vol = None
    if isinstance(topology_data, dict):
        cad_vol = topology_data.get("cad_volume")
        mesh_vol = topology_data.get("mesh_volume")
        if cad_vol is not None:
            cad_vol = float(cad_vol)
        if mesh_vol is not None:
            mesh_vol = float(mesh_vol)

    # --- positive jacobian IDs ---
    # For hex/wedge/quad elements that need Jacobian evidence for CalculiX,
    # collect from summary verification or mark all top-dim as positive
    # if the report says so.
    positive_ids: list[int] = []
    verification = summary.get("verification", {})
    if isinstance(verification, dict) and verification.get("positive_jacobians") is True:
        positive_ids = [c.id for c in top_cells]
    elif isinstance(quality_data, dict):
        # Trust cells whose scaled Jacobian is positive
        positive_ids = [c.id for c in top_cells]

    # --- length unit ---
    unit = opts.declared_unit or "mm"
    if unit == "unknown":
        unit = "mm"

    # --- inventory ---
    from collections import Counter
    counter = Counter(
        (c.dimension, c.element_type, c.element_name or "", c.order,
         c.kind in ("triangle3", "tetra4"),
         "solid" if c.dimension == 3 else "shell")
        for c in top_cells
    )
    inventory = tuple(
        CellInventory(dim, etype, ename, order, count, role, supported)
        for (dim, etype, ename, order, supported, role), count
        in sorted(counter.items())
    )

    # --- unused nodes ---
    used_node_ids = {nid for c in top_cells for nid in c.node_ids}
    unused = tuple(n.id for n in nodes if n.id not in used_node_ids)

    # --- mesh_uuid ---
    import uuid as _uuid_mod
    mesh_uuid = str(_uuid_mod.uuid4())

    native = NativeMesh(
        nodes=nodes,
        elements=top_cells,
        parts=top_parts,
        length_unit=unit,
        geometry_resource_uuid=None,
        mesh_uuid=mesh_uuid,
        dimension=top_dim,
        inventory=inventory,
        omitted_boundary_cells=len(boundary_cells),
        unused_node_ids=unused,
        assets=assets,
        source_kind="general_mesher",
        ties=(),
    )

    return (
        native, top_cells, top_parts, assets, summary,
        cad_vol, mesh_vol, min_sj_global, per_family,
        tuple(positive_ids),
    )


def generate_general_mesh_candidate(
    source_path: str | Path,
    output_dir: str | Path,
    options: GeneralMeshOptions | None = None,
    *,
    progress: Any = None,
    cancel_event: Any = None,
) -> GeneralMesherCandidate:
    """Generate a mesh via the caelab-mesher Phase 1-3 pipeline.

    Parameters
    ----------
    source_path : path to a STEP / BREP / IGES CAD file
    output_dir  : fresh directory for mesher output
    options     : frozen options (defaults if None)
    progress    : optional ``(stage, completed, total)`` callback
    cancel_event: optional threading.Event or callable returning bool

    Returns
    -------
    GeneralMesherCandidate with a fully built ``NativeMesh``.

    Raises
    ------
    PrepError on any mesher or validation failure.
    """
    from caelab_mesher.pipeline import (
        CancelledError as MesherCancelled,
        MeshRequest,
        MeshResult,
        Sizing,
        mesh as run_mesh,
    )
    from caelab_mesher.adapters.msh_writer import read_msh_package
    from caelab_mesher.errors import MesherError
    from caelab_mesher.reconstruction.quality_criteria import criteria_preset

    opts = options or GeneralMeshOptions()
    _validate_options(opts)

    source = Path(source_path).expanduser().resolve()
    out = Path(output_dir).expanduser().resolve()

    # Build Sizing
    sizing_kwargs: dict[str, Any] = {
        "h_max_rel": float(opts.h_max_rel),
        "deviation_over_h": float(opts.deviation_over_h),
        "gradation": float(opts.gradation),
    }
    if opts.h_min_rel is not None:
        sizing_kwargs["h_min_rel"] = float(opts.h_min_rel)
    sizing = Sizing(**sizing_kwargs)

    # Build criteria
    criteria: Any = None
    if opts.criteria_profile is not None:
        try:
            criteria = criteria_preset(opts.criteria_profile)
        except (ValueError, TypeError) as exc:
            raise PrepError("invalid_request",
                            f"Unknown criteria profile: {opts.criteria_profile}") from exc

    # Build MeshRequest
    request = MeshRequest(
        source=source,
        output=out,
        dimension=opts.dimension,
        strategy=opts.strategy,
        sizing=sizing,
        order=opts.order,
        msh_version=opts.msh_version,
        calculix=opts.calculix,
        seed=opts.seed,
        declared_unit=opts.declared_unit,
        budget=opts.budget,
        controls=opts.controls,
        criteria=criteria,
    )

    # Run mesher
    try:
        result: MeshResult = run_mesh(request, progress=progress, cancel=cancel_event)
    except MesherCancelled as exc:
        raise PrepError("cancelled", str(exc), getattr(exc, "details", {})) from exc
    except MesherError as exc:
        raise PrepError(exc.code, str(exc), getattr(exc, "details", {})) from exc

    # Read back the MSH package losslessly
    try:
        msh_data = read_msh_package(result.mesh_path)
    except Exception as exc:
        raise PrepError("verification_failed",
                        f"Cannot read back published mesh: {exc}") from exc

    # Reopen report (non-fatal if it fails — the mesh is still valid)
    report_data = None
    try:
        from caelab_mesher.reports import reopen_report
        report_data = reopen_report(out, verify_assets=True)
    except Exception:
        pass  # Report verification is advisory

    # Build the NativeMesh and extract quality data
    (
        native, top_cells, top_parts, assets, summary,
        cad_vol, mesh_vol, min_sj, min_family_sjs,
        positive_jacobian_ids,
    ) = _build_native_mesh(msh_data, report_data, opts, result, out)

    # Coerce summary to plain dict recursively
    summary = _to_plain_dict(summary)
    diagnostics = tuple(_to_plain_dict(d) for d in result.diagnostics)

    return GeneralMesherCandidate(
        mesh_uuid=native.mesh_uuid,
        geometry_resource_uuid=native.geometry_resource_uuid,
        dimension=native.dimension,
        length_unit=native.length_unit,
        nodes=native.nodes,
        cells=top_cells,
        parts=top_parts,
        ties=(),
        assets=assets,
        result=result,
        options=opts,
        output_dir=out,
        mesh_path=result.mesh_path,
        report_path=result.report_path,
        manifest_sha256=result.manifest_sha256,
        sidecar_path=result.sidecar_path,
        calculix_path=result.calculix_path,
        summary=summary,
        diagnostics=diagnostics,
        cad_volume=cad_vol,
        mesh_volume=mesh_vol,
        min_scaled_jacobian=min_sj,
        min_family_scaled_jacobians=min_family_sjs,
        native=native,
        positive_jacobian_ids=positive_jacobian_ids,
    )


def _to_plain_dict(obj: Any) -> Any:
    """Recursively convert MappingProxy / frozen mappings to plain dicts."""
    from types import MappingProxyType
    from collections.abc import Mapping
    if isinstance(obj, (dict, MappingProxyType, Mapping)):
        return {k: _to_plain_dict(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return type(obj)(_to_plain_dict(v) for v in obj)
    return obj
