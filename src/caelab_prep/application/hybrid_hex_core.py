"""Adapt verified mesher output to Prep's extended native mesh record."""

from dataclasses import replace
from pathlib import Path

from caelab_mesher.application.hybrid_hex_core import (
    HybridHexCoreCandidate, generate_hybrid_hex_core as _generate,
)

from ..cae_core.errors import PrepError
from .mesh_candidates import NativeMesh


def _prep_candidate(candidate, source):
    native = NativeMesh(**vars(candidate.native), original_source_path=str(Path(source).expanduser().resolve()))
    return replace(candidate, native=native)


def generate_hybrid_hex_core(source, output_dir, *, length_unit, core_size,
                             boundary_size=None, safety_margin=0., min_scaled_jacobian=.025,
                             min_tet_sicn=.08, relative_volume_tolerance=.03,
                             allow_tet_fallback=False, cancel_event=None, timeout=120.) -> HybridHexCoreCandidate:
    """Generate a single-solid candidate with the reviewed Prep settings."""
    try:
        candidate = _generate(
            source, output_dir, length_unit=length_unit, core_size=core_size,
            boundary_size=boundary_size, safety_margin=safety_margin,
            min_scaled_jacobian=min_scaled_jacobian, min_tet_sicn=min_tet_sicn,
            relative_volume_tolerance=relative_volume_tolerance, allow_tet_fallback=allow_tet_fallback,
            cancel_event=cancel_event, timeout=timeout,
        )
    except PrepError as exc:
        if exc.code != "single_solid_required":
            raise
        # Preserve Prep's worker failure code and expose the more specific reason.
        raise PrepError("hybrid_hex_core", exc.message, {**exc.details, "mesher_code": exc.code}) from exc
    return _prep_candidate(candidate, source)
