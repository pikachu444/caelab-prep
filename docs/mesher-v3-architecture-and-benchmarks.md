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

<a id="step-2-verification"></a>

## Step 2 verification

Implementation commit `61dff9d7ebd67f1b46cdd1f2d6a5d35427af37d9` includes STEP meshing and native export from `c59e74366f0eb8fbaa417c35284ea5e3bba55a21` and C++17 kernel commit `a979727fdcbdf7c4b3f3a18c61162f913d729a43`. Industrial acceptance and release remain pending. The solver accuracy gates require separately converged references for Cases 1, 2, 4, 6 and 8A.

The fixed-source Windows run used WSL CalculiX 2.21 and native OpenCourant 20261011. The industrial and practical suites reported `34 failed, 39 passed, 11 warnings in 3435.21s (0:57:15)` with zero skips. The existing core suite reported `2793 passed, 246 skipped, 929 warnings in 1059.03s (0:17:39)`. The separate blind test reported `1 skipped in 0.26s` with its directory unset.

The following canonical V3 meshes passed independent MSH reopening, CAD and quality checks. The force residual uses the applied forces and support reactions from CalculiX 2.21. The relative moment residual uses the load magnitude and the maximum load arm. Displacement and stress errors still require converged fine references.

| Case and element | Cells | Integrated FE measure | Element share | Wall layers | Minimum / p01 / weighted mean scaled Jacobian | Force residual (N) | Relative moment residual |
|---|---:|---:|---|---|---|---:|---:|
| 2, Hex8 elbow | 9,808 | 167,816.1814 mm³ (CAD 167,375.3411 mm³) | 100% Hex8 by volume | 2 at elbow and both tangents | 0.499571 / 0.499574 / 0.973248 | 8.24e−7 | 1.21e−8 |
| 6, nine-part assembly | 20,736 | 135,322.2357 mm³ (CAD 135,325.2017 mm³) | 99.8908% Hex8, 0.1092% Wedge6 by volume | 2 in the gasket and both washers | 0.440521 / 0.440521 / 0.920106 | 2.81e−8 | 1.62e−9 |
| 7, Hex8 clean twin | 4,896 | 104,318.7592 mm³ (CAD 104,276.8149 mm³) | 100% Hex8 by volume | No prescribed wall stations | 0.707107 / 0.707107 / 0.987484 | No structural load case | No structural load case |
| 7, dirty clevis | 12,880 | 104,292.7730 mm³ (CAD 104,276.6052 mm³) | 99.9861% Hex8, 0.0139% Wedge6 by volume | No prescribed wall stations | 0.413352 / 0.417127 / 0.953223 | No structural load case | No structural load case |
| 8A, Quad4 shell | 1,946 | 28,293.9518 mm² | 100% Quad4 by area | Shell | 0.707107 / 0.707107 / 0.989470 | 1.76e−6 | 1.04e−8 |
| 8A, Quad8 shell | 1,946 | 28,280.7921 mm² | 100% Quad8 by area | Shell | 0.707107 / 0.707107 / 0.989499 | 3.42e−7 | 5.63e−10 |

| Case | Outstanding check |
|---|---|
| 1, ribbed L-bracket | Adjacent surface edge lengths exceeded the ratio limit of 4. The candidate stopped before volume meshing. |
| 3, eccentric keyway housing | The surface mesh left an incomplete full-quad patch. A conforming block around the crossing bores remains open. |
| 4, thin ribbed casting | An incomplete full-quad patch stopped the candidate before a volume mesh could establish the skin and rib layer counts. |
| 5, curved conrod blade | The repaired inner cavity passed the 25° surface and 0.65 clearance gates in both frames. The canonical two-layer trial had 11,176 Wedge6 and 23,032 Tet4, integrated volume 30,758.3438 mm³ and wedge volume fraction 0.507646. Its minimum / p01 / weighted mean SJ were 0.113658 / 0.249419 / 0.489813. The normalized mean was 0.617727. Both order-2 product runs rejected the rod before publishing an MSH. |
| 8B, cold scale | On the fixed source the bracket exceeded the 75 s worker limit. The nine-part assembly stopped on its first requested grid when a column face inside a solid lacked a matching face. Neither run produced a qualifying 4N/N pair. A separate run of the same commit at 0.653995961 mm produced 657,638 cells in 26.3862 s, wrote the CalculiX deck in 4.4996 s and reached 1,310.5 MiB peak private commit. The earlier sizing campaign had also missed its required 592,384–607,193-cell window with a final trial of 613,360 cells. |

The practical timestep helper reads `CellBlock.dim` and `CellBlock.type`, while the shared fixture stores the Gmsh type in `CellBlock.kind`. On the canonical elbow the test stopped at its first field access. The uniform-arc flange revision passed the external skin audit with a maximum adjacent-edge ratio of 2.916535 and a minimum quad scaled Jacobian of 0.522845. A separate edge measurement on the updated Hex8 mesh gave 0.823840 mm against the 0.600000 mm floor. The practical test retains its failing result.

Both shell orders and the clean clevis passed the rigid-frame MSH checks. The earlier 13,880-cell dirty clevis passed the volume-geometry referee in both frames with a measured microfillet deviation of 0.0293 mm and a sliver-floor change of 0.0600 mm. Its physical surface had a maximum adjacent-edge ratio of 8.69152 against 4.0. A local fillet transition reduced the maximum physical ratio to 3.96. The new 12,880-cell dirty mesh passed the original comparison against the 4,896-cell clean twin in both frames. Checks on the same STEP after rigid motion matched all 15,712 nodes, ordered cell connectivity and ownership. The maximum inverse-frame node distance was 9.94e−10 mm. The OpenCourant variant still fails the minimum-edge requirement at the fillet. On the rotated elbow prior to uniform-arc flange seeding, the frozen topology check labeled 27 exterior quads as unpaired inside the CAD. Independent OCC projection placed all 27 on the trimmed torus surfaces. The Gmsh boxes used to prefilter candidate nodes omitted 12 on one torus and 11 on the other, with maximum box misses of 0.786 and 0.660 mm. The uniform-arc revision also failed the rotated topology gate.

A Windows probe ran all five kernel operations in fresh processes at 1, 2 and 4 OpenMP threads. It checked the BVH hit distance, clamped offset, quadrilateral smoothing, oriented tetrahedron boundary and volume preservation, and per-cell signed determinants. The output arrays had identical SHA-256 `b8d8651f1289fff04fddb39572418773dadfdccfaebc7acff1daca798437400b` for these inputs. The nine-part assembly passed the full-mesh 1/2/4-thread comparison, all four shared/independent and conformal/tied interface combinations, and the rotated solid test. With the CAD-derived 3:1 axial transition, inverse rotation and translation paired all 25,604 assembly nodes within 8.02e−11 mm. The 20,736 cells retained their local connectivity and part ownership in both frames. The exposed faces of the conformal assembly measured 27,636.7742 mm² against 27,642.7612 mm² on the union of the original STEP solids. The maximum adjacent edge ratio on the physical skin was 3.960000. The four supports carried axial reactions of 2.502862, 2.501764, 2.497213 and 2.498161 N under a 10 N load.

On the earlier 167,841.9626 mm³ elbow mesh, the OpenCourant 20261011 fully integrated brick deck reached 6.5607 ms of its requested 28.7476 ms before the 1,800 s engine timeout. Its largest recorded energy error was 49.3%. A separate control using the same mesh completed 48,952 cycles in 1,443.25 s after shortening the ramp and hold to three estimated periods each. Its energy error reached 9.9%, its final force residual was 0.01039 N, and its relative moment residual was 0.000760. On the final uniform-arc flange revision the 1,800 s native run reached cycle 101,290 and 10.720 ms of 28.7476 ms. The maximum absolute listing energy error was 47.0% at cycle 30.

The canonical OpenCourant QEPH shell completed 685,953 explicit steps using a five-period smooth ramp and an equally long hold. The maximum absolute energy error was 0.4%, the settled kinetic/internal energy ratio was 0.0000314, and the force residual was 0.0000546 N. Its moment residual in the original coordinates was 0.0001212 against the 0.0001 limit. A diagnostic calculation using the deformed coordinates gave 0.00000487. The prescribed shell solver gate failed on the original-coordinate moment.

At the start of implementation, commit `4b9b9d9` had 21 passing referee controls and 52 failing product tests across the industrial and practical suites. The benchmark target and tolerances above remain in force.

The earlier bracket trial used nominal 4.00 and 2.83 mm C3D10 grids. The gauge changed 8.90% and the two support reactions changed 7.35% and 7.09%. At the industrial target of 4 mm, the reference requires every physical corner chord to be at most 2 mm. On the canonical bracket, Gmsh 4.15.2 produced 985,207 C3D10 cells and 1,411,749 nodes at nominal size 0.700922 mm. The maximum chord was 1.895881 mm. The physical grid-size check passed. The first Case 8A canonical reference grid, with 749,468 nodes and 437,908 C3D10 elements, exhausted the WSL guest memory. The guest reported 7,780 MiB RAM, 2,048 MiB swap and a CalculiX out-of-memory kill at 6,975,652 KiB anonymous RSS. Displacement, gauge-stress and individual reaction errors remain ungraded until two qualifying native response measurements converge.

Separate solver-writer controls used an independently constructed mesh with a Hex8 tied to six Tet4 cells. CalculiX 2.21 and OpenCourant 20261011 both returned a −1.0 N support reaction under a 1.0 N tensile load and passed the interface displacement check. A one-element OpenCourant QEPH membrane patch with a 1.0 N tensile load, 1 mm width and 0.1 mm thickness produced 10.0 MPa axial stress. These runs check native connectivity, load transfer and field output. The industrial response grades require a V3 mesh of the benchmark STEP and a converged C3D10 reference.

The Windows x64 and WSL Ubuntu x64 wheels built from the implementation commit passed all nine native kernel tests in fresh virtual environments. The installed application produced an 80-Hex8 prism of 252 mm³ on both systems. The hosts supplied the MSVC/OpenMP or GNU OpenMP and C++ runtimes.

Original node and cell connectivity were also checked at material junctions. The nine-part tied assembly retained 4,774 coincident contact-node groups across 12 interfaces. The independent two-part and four-part star controls transferred a 1 N load with CalculiX 2.21 and OpenCourant 20261011. A four-part face cycle without a common primary returned an error before changing the mesh. Parts meeting only at a point or edge kept separate node IDs. Native validation used fixed translations on independent degrees of freedom.

The native C ABI definitions and numbered status enum are in [cmv3.h](../src/caelab_prep/adapters/mesher_v3/_native/include/cmv3.h). Its dense, zero-based buffers carry explicit lengths and output capacities. The ADR specifies the five operations and ABI version. The header defines their binary signatures.
