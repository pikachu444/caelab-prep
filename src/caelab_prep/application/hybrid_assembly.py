"""Generate an audited conformal Cartesian hex-core assembly."""

from caelab_mesher.application.hybrid_assembly import (
    HybridAssemblyCandidate, generate_hybrid_assembly as _generate,
)

from .hybrid_hex_core import _prep_candidate


def generate_hybrid_assembly(source, output_dir, *, length_unit, core_size, boundary_size=None,
                             safety_margin=0., min_scaled_jacobian=.025, min_tet_sicn=.08,
                             relative_volume_tolerance=.03, allow_tet_fallback=False,
                             cancel_event=None, timeout=120.) -> HybridAssemblyCandidate:
    """Mesh closed OCC solids with one fragmented mesh on each shared CAD face.

    A Tet fallback applies per owning solid only when permitted. Part identities,
    shared face ownership, quality and the specific fallback reason remain in the report.
    """
    candidate = _generate(
        source, output_dir, interface_policy="conformal", length_unit=length_unit,
        core_size=core_size, boundary_size=boundary_size, safety_margin=safety_margin,
        min_scaled_jacobian=min_scaled_jacobian, min_tet_sicn=min_tet_sicn,
        relative_volume_tolerance=relative_volume_tolerance, allow_tet_fallback=allow_tet_fallback,
        cancel_event=cancel_event, timeout=timeout,
    )
    return _prep_candidate(candidate, source)
