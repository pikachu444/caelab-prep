"""Generate a V3 mesh from an immutable STEP document."""

from pathlib import Path


def read_mesh_v3(msh_path: str | Path):
    """Reopen a published V3 MSH with its physical parts and interface data."""
    from caelab_prep.adapters.mesher_v3.pipeline import read_result

    return read_result(msh_path)


def generate_mesh_v3(
    step_path: str | Path,
    output_dir: str | Path,
    target_size: float,
    *,
    order: int = 1,
    mode: str = "conformal",
    solver_target: str = "calculix",
    allow_tet_fallback: bool = False,
):
    """Return the audited solid or shell mesh and its native export methods.

    Lengths are millimetres. Source CAD remains owned by the caller. The
    geometry writer preserves STEP part ownership in MSH physical groups.
    """
    from caelab_prep.adapters.mesher_v3.pipeline import generate

    return generate(step_path, output_dir, target_size, order, mode, solver_target,
                    allow_tet_fallback)


def generate_shell_mesh_v3(
    step_path: str | Path, output_dir: str | Path, target_size: float, *,
    order: int = 1, solver_target: str = "calculix",
):
    """Generate from a prepared shell STEP, requiring a surface-only model."""
    from caelab_prep.adapters.mesher_v3.pipeline import generate

    return generate(step_path, output_dir, target_size, order, "conformal", solver_target,
                    False, expected_dimension=2)
