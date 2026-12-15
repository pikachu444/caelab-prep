"""Keep Prep's historical worker entry point available."""

from caelab_mesher.adapters.hybrid_hex_core_worker import (
    _coordinates, generate_checked, main, mesh_solid, read_solid_skin, run, verify_sdk_export,
)

if __name__ == "__main__":
    raise SystemExit(main())
