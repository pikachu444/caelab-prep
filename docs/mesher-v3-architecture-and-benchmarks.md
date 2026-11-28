# CAELab Mesher V3 — Ratified Architecture Decision Record & Hard-Gate Specification

**Ratified 2026-11-28 by the Joint Architecture Council** (`hydrogen-v3-architect`, `neon-adversarial-critic`, Codex `gpt-6.2-astra` swarm).
Supersedes the rejected Round 2 `hybrid_pyramid_free` voxel-bipyramid approach (`0.59%–0.62%` hex volume fraction, `6/7` tet fallbacks, manual per-part grid offsets).

---

## 1. Core Design Principles & Non-Negotiable Constraints

1. **Zero Octree / Zero Hanging Nodes**:
   - No octree grids, no 2:1 hanging-node transitions, and no recursive 8-way Cartesian refinement anywhere in custom kernels or third-party SDK calls.
   - **Strict Gmsh 4.15.2 Allowlist & Octree Exclusion**: Static + runtime AST/option guards explicitly ban `Mesh.Algorithm = 11`, `optimize("QuadQuasiStructured")`, `GFace::meshCompound` / `setCompound`, `automaticMeshSizeField`, `getElementByCoordinates`, and `Mesh.CrossFieldClosestPoint = 0` (`CrossFieldClosestPoint` must remain `1`, using the k-d tree path rather than allocating `MElementOctree`). Only explicitly audited paths (Transfinite Coons/O-grid, non-compound Algorithm `8` + Blossom Full-Quad `RecombinationAlgorithm = 3`, discrete `Extrude` / structured sweep, and HXT constrained residual tet fill under locked analytic sizing) may run.
2. **Uniform Coordinate-Frame-Invariant Entry Point**:
   - Single public API: `generate_mesh_v3(step_path, output_dir, target_size, *, order=1, mode="conformal", solver_target="calculix", allow_tet_fallback=False)` (plus shell API for Case 8A).
   - Zero fixture-name branching, pre-partitioned BREPs, face-ID hints, or per-fixture manual knobs (`grid_offset`, `margin`, `annulus_size`). All geometric heuristics run invariantly under arbitrary rigid transforms `p' = Rx(27°) Ry(-41°) Rz(63°) p + (17.341, -83.912, 41.607)`.
3. **Zero Pyramids & Solver-Tailored Admissibility Fork**:
   - Zero `Pyramid5` cells in any published solver deck or MSH (`CalculiX 2.21` rejects `C3D5`; `OpenCourant 20261011` rejects `/PYRA5`).
   - **`solver_target="calculix"`**: `mode="conformal"` uses `Hex8/20 + Wedge6/15 + Tet4/10` (`Quad4/8 + Tri3/6` shells); `mode="tied"` uses `*TIE` (`order=1, 2`).
   - **`solver_target="opencourant"`**: **Hard invariant `count(Wedge6) == count(Wedge15) == count(Pyramid5) == 0`**. Sweeps & thin walls emit pure `Hex8`/`Hex20` (`Quad4`-extruded walls/sweeps); linear mixed zones explicitly dispatch to `mode="tied"` (`interface_policy="tied_inter_type2"`, `/INTER/TYPE2`, `Hex8 + Tet4`, `order=1`), or raise `PrepError("solver_element_unsupported")` if global conformity or unsupported quadratic mixed ties are forced. Shells emit `Quad4/Tri3` with validated `/SHELL` (`Ishell=24` QEPH) and `/SH3N`.

---

## 2. Six-Stage Pipeline Architecture (`src/caelab_prep/adapters/mesher_v3/`)

1. **Stage 1 — Immutable Import, Protected Feature Detection & Bounded Repair (`defeature.py`)**:
   - Preserve original STEP/BREP provenance, load/support pads, bores, contact seats, seams between boundary conditions, and units.
   - Apply bounded `occ.healShapes` / `occ.defeature` ONLY within `tol <= min(0.05 * h, 0.02 * D_min)` when post-checks confirm preserved protected bore radius / load-pad area `<= 0.5%` and volume change `<= 1.0%`; treat `BOPAlgo_AlertNoFacesToRemove` / no-op repairs cleanly and roll back any breach.
2. **Stage 1.5 — Virtual Topology Graph BEFORE Slicing (`virtual_topology.py`)**:
   - Runs **prior** to MultiZone slicing (`decompose.py`) so micro-fillets (`< 0.15 * h`) and sliver faces (`width < 0.15 * h`, `AR > 20`) where `occ.defeature` refuses do not fragment or derail sweep loop classification.
   - Records every suppressed feature in `defeature_audit` (deviation bounded by `<= defeature_radius`), keeping retained/protected CAD surfaces untouched for Gate #9 midside projection.
3. **Stage 2 — Invariant MultiZone Decomposition & Global Interface Graph (`decompose.py`, `interfaces.py`)**:
   - Classifies sub-volumes without axis-aligned assumptions:
     - **`CurvedPipeSweep`**: Spine/torus loops transported via $G^1$ Rotation-Minimizing (Bishop) frames with radial O-grid layers (`>= 2` across pipe wall) and OCC projection.
     - **`Sweep2p5D`**: Arbitrary-orientation planar/cylindrical/stepped regions split at rib roots, flange shoulders, and cross-port bands (`X/Z` root collars, `Z` cross-port axial bands so lateral sweep walls remain 100% `Quad4`-to-`Quad4`, restricting any `Wedge6`-footprint `Tri3` patches strictly to end caps!).
     - **`ThinWallSheet`**: Paired opposing trimmed walls (`T <= 2.2 * h`) meshed directly across thickness with `>= 2` solid layers (`Hex8` or `Wedge6` by `solver_target`, zero opposite-wall-spanning cells).
     - **`FreeBL`**: Non-sweepable pockets handled by Stage 3/4.
   - **Global Assembly Interface Graph (Case 6)**: Globally imprints washer (`OD 18 / ID 8.4`) and bolt (`AF 13`) footprints across touching solids, solves a unified integer equality + sum-constraint (`n1 + n2 = n3`, even-loop parity) seed solver, and isolates Bracket gusset `Wedge6` transitions to upper non-gasket faces so the Gasket and both Washers stay `100%` pure `Hex`.
4. **Stage 3 — Wall-First Boundary Layer & Pyramid-Free Transition (`surface_quad.py`, `sweep.py`, `boundary_layer.py`, `tie_interface.py`)**:
   - **`mode="conformal"`**: Swept/O-grid source `Quad4` (Transfinite / non-compound Blossom Full-Quad) + Winslow chart smoother; selective `Wedge6`-footprint columns terminating ONLY on matching cap triangles + closed oriented `Tri3`/`Tri6` pocket cavity.
   - **`mode="tied"`**: **Skin-First Priority** (`Quad4 -> Hex8/Hex20` layers inward from outer structural skins) with **zero-warp planarized internal master quads** (`|n·(d-a)| / L_face <= 1e-12`, strictly enforced by new `tie_interface.py`, retiring R2's unverified `validate_tie_interfaces`).
5. **Stage 4 & 5 — Pre-3D Gate, C++17 Kernel Optimization & Order-2 Elevation (`tet_fill.py`, `order2.py`, `quality_audit.py`, `_native/`)**:
   - **Stage 5A Pre-3D Gate**: Enforce 2D boundary quality (`min_tri_angle >= 25°`, `min_quad_SJ >= 0.40`, `adjacent_edge_ratio <= 4.0`) and BVH cavity clearance (`>= 0.65 * h_local`) BEFORE 3D fill.
   - **C++17 Native Kernel (`caelab_v3_kernel.dll` / `libcaelab_v3_kernel.so`, C ABI v1)**: Zero third-party deps (C++17 STL + OpenMP), deterministic graph-colored updates & sorted ID reductions, ops: `BVH_CHORDS`, `TET_OPT` (2<->3 / 4<->4 flips + minimax smoothing), `QUAD_SMOOTH`, `BL_ADVANCE`, `GAUSS_AUDIT`. Compiled via CMake on both Windows (`MSVC cl.exe`) and CI (`g++` / `MSVC`). Benchmarks assert `assert kernel_bridge.is_native_loaded()`.
   - **Order 2 & Independent Audit**: Global edge-role midside elevation, OCC curve/surface projection + barrier determinant untangling, fresh-process MSH reopen auditing `27/9/4` Gauss determinants (`min/max |det| >= 0.15`), Bernstein/Bézier `minDetJac > 0`, and full oriented face/closure/midside incidence checks.

---

## 3. Narrow Carry-Over vs Complete Retirement from Round 2
- **Carry Over (Strictly Scoped)**: Verified quadratic solver node-order permutations (`native_hex20_nodes`, `native_wedge15_nodes`, `native_tet10_nodes`, `S8/S6`), `/BRIC20` `Isolid=16` & `/INTER/TYPE2` writer primitives (`mesher_solver_gate.py`), `Wedge6`/`Wedge15` corner/quality definitions (`gmsh_quality.py`), 8-ULP node precision & manifold link helpers (`hybrid_hex_core_geometry.py`), signed sweep seed orientation (`gmsh_sweep.py`), 1-to-1 fragment descendant audit (`gmsh_worker.py`), and Workbench F0 oracle (`a049bb6`).
- **Retired Completely (Zero Import / Zero Reuse in V3)**: `hybrid_pyramid_free.py` (including `_transition_template`, `conformal_core`, and `validate_tie_interfaces`), `select_core` / `hybrid_grid_connectivity.py`, `tet_shape_optimization.py`, `axisymmetric_blocks.py`, and silent `allow_tet_fallback=True`.

---

## 4. Frozen 8-Case Industrial CAD Benchmark Suite & 16 Hard Gates

*(Enforced verbatim in `tests/test_mesher_v3_industrial_benchmarks.py` with zero waivers)*:
- **Case 1**: Ribbed L-Bracket (`80×50×10` base, `65` web, two `t=8` gussets, `R5`/`R3` fillets, `Ø26/Ø14` boss, 2× counterbores) — `f_HW >= 0.65`, `f_H >= 0.45`, rigid-transform test, CCX & OpenCourant E2E.
- **Case 2**: Curved 90° Pipe Elbow (`R60`, `R_o=25/R_i=21`, `t=4 mm`) + bolted flanges (`OD90`) — `f_HW >= 0.80`, `f_H >= 0.65`, **`100%` pure Hex** in elbow body, `>= 2` wall layers across `4 mm`, rigid-transform test, CCX & OpenCourant E2E.
- **Case 3**: Eccentric Stepped Housing + Keyway (`Ø46` pocket offset `+6 mm` -> `3 mm` thin side) + `Ø8` cross-port — `f_HW >= 0.60`, `f_H >= 0.40`, `>= 2` layers across `3 mm` ligament, rigid-transform test.
- **Case 4**: Thin-Walled Ribbed Casting (`120×80×32`, `2.5 mm` skin, `2.0 mm` cruciform+diagonal ribs) — `f_HW >= 0.65`, `f_H >= 0.45`, `>= 2` layers on BOTH `2.5 mm` skin & `2.0 mm` ribs, rigid-transform test, CCX & OpenCourant E2E.
- **Case 5**: Twisted S-Camber Forged Conrod / Blade (`L=110`, `25°` twist, `8 mm` camber, `16->7 mm` thickness, recessed `R3` pockets, both eyes) — `f_HW >= 0.50` in primary CCX `order=2` **conformal** mode, `0` nonpositive Gauss/Bézier determinants, curved NURBS projection within tolerance.
- **Case 6**: 9-Part Bolted Assembly (`Base`, `t=2` Gasket, `Bracket`, `2× t=2` Washers, `4×` Bolts) — shared & independent variants, `0/9` Tet fallback (`fallback_reason is None`), **per-part** gates (Gasket & Washers `100%` Hex + `>= 2` layers; Bolts `>= 0.85` HW / `>= 0.70` H; Base/Bracket `>= 0.60` HW), CCX & OpenCourant E2E.
- **Case 7**: Dirty CAD Clevis (`90×60×35`, `Ø22` bore, `0.1 mm` micro-fillets + `0.12×25 mm` slivers, `h=3 mm`) — `f_HW >= 0.60`, cell count `<= 3.0×` clean twin, `|ΔV|/V <= 1.0%`, protected bore/load-pad area error `<= 0.5%`, explicit `defeature_audit`.
- **Case 8A (2D Shell)** & **Case 8B (Large Scale)**:
  - **8A**: Joggled stiffener plate + `Ø40` + `4× Ø10` holes — Quad area `>= 0.90`, all 5 loops have complete pure-quad washer ring (`>= 80%` radial edges within `±15°`), T-seam valence `== 3`, CCX `S4`/`S8` & OpenCourant `/SHELL` (`Ishell=24`) E2E.
  - **8B**: Cold large runs on Cases 1 & 6 (`300k–500k+`, including `>= 500k` endpoint) — **wall `< 60 s`**, **peak private commit `< 3,072 MiB`**, `T(4N)/T(N) <= 5.5`, CCX writer `<= 10 s`, preserving all parent quality/fraction gates.

**Global Quality, Solver & Visual Gates**:
- Solid elements: `min(q_raw) >= 0.20`, `p01(q_raw) >= 0.40`, volume-weighted `mean(q_raw) >= 0.70` (all cases), volume-weighted Verdict `mean(q_norm) >= 0.75`, edge `AR <= 10` (`<= 20` BL HW w/ `SJ >= 0.25`), dihedral `>= 10°` (`>= 25°` HW), skew `<= 0.85`.
- Anti-THex per hex block: `mean(q_raw) >= 0.80` & `p50(q_raw) >= 0.85`.
- Shell quality: `min >= 0.35`, `p01 >= 0.55`, `mean >= 0.80`, `AR <= 5`, warp `<= 15°`, skew `<= 0.65`.
- Solver E2E vs fine converged `C3D10` reference (`h_ref <= 0.5h`): displacement error `< 3%`, gauge von Mises stress error `< 5%`, `||ΣRF + ΣF_ext|| / F* < 1e-4` AND `< 1e-4 N`, moment balance `< 1e-4`, per-support/per-bolt reaction `< 5%`, OpenCourant `0` warnings / `|mass err| < 1e-4` / `|energy err| < 2%` / `HG/IE < 5%` / settled `KE/IE < 1%`.
- `1440×900` VTK crinkle-slice PNG visual verification across X/Y/Z + isometric with zero pyramid cells/colors.
