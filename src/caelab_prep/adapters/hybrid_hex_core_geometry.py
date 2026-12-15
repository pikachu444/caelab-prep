"""Stage 3B shim: delegate hex-core geometry utilities to caelab-mesher."""
from caelab_mesher.adapters.hybrid_hex_core_geometry import (  # noqa: F401
    CORNERS,
    DIRECTIONS,
    HEX_FACES,
    CELL_FACES,
    MAX_GRID_VOXELS,
    require,
    add, sub, scale, dot, cross, use_ids, opposite,
    audit_faces,
    audit_assembly_faces,
    build_core,
    select_core,
    shell_components,
    signed_shell_volume,
    same_cycle,
    _add_back_core_cells,
)
