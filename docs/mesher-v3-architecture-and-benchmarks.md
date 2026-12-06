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

<a id="iteration-2-verification"></a>

## Iteration 2 measurements, 2 December 2026

Implementation `3dbdddbb9eeb9856accad2d2e658fce7869366d1` uses the coordinator's test revision `dbd05cf7a50bf1794b4ea964737db404e6acddf0`. The product tests and their thresholds are unchanged. The reference mesher now splits overlong tetrahedral edges throughout their incident cells and projects new boundary nodes back onto their original CAD entities. The Windows kernel SHA-256 is `7f6418b2b1bbc31828efbbb42b91051e6c011a2e8b9b61033dada1bbc94e111a`. The existing Linux library SHA-256 is `38947067841ab43843bae59d071e78aa9dfff18e80fadde2146036a95fa79569`. This iteration changes Python and retains the preceding C++17 binaries.

The combined six-file run on Windows reported **`29 failed, 59 passed, 19 warnings in 5937.82s (1:38:57)`**, with zero skips. It collected 88 tests. The failures by case were 11 for the bracket, 4 for the elbow, 0 for the ported housing, 5 for the casting, 3 for the conrod, 2 for the bolted assembly, 1 for the clevis and 3 for the shell. The four kernel, cavity-size, material-junction and planar-contact files passed all 15 controls. Release acceptance remains open.

The pre-existing core regression suite on Windows with Qt offscreen reported `2793 passed, 246 skipped, 929 warnings in 1579.05s (0:26:19)`. The two new rib and boundary-layer regression files reported `7 passed in 42.65s`. The external blind corpus was outside this run.

### CAD and mesh

The following measurements use millimetres. Volumes are in mm³, shell areas are in mm² and family fractions are integrated by volume. The scaled Jacobian columns give minimum, first percentile and volume-weighted raw mean. Values on rejected intermediates describe the actual failure.

| Case and mesh | Cells | FE measure | Hex+wedge / hex fraction | Wall layers | Minimum / p01 / mean SJ | Acceptance |
|---|---:|---:|---|---|---|---|
| 1. Ribbed bracket, canonical linear intermediate | 82,099 | 84,648.025 | 0.43418 / 0 | Volume chord gate unreached | 0.05318 / 0.23151 / 0.48044 | Exterior triangle minimum 26.188° and maximum edge ratio 2.263. The volume fails quality. |
| 2. Elbow, Hex8 | 9,808 | 167,816.181380 | 1 / 1 | 2 along the elbow and both tangents | 0.499571 / 0.499574 / 0.973248 | Canonical geometry passes. Rigid CAD broad-phase rejection described below. |
| 3. Ported housing, Hex8 | 13,918 | 118,129.161526 | 1 / 1 | 4 in the thin ligament | 0.392107 / 0.593744 / 0.904974 | Original volume 118,195.015075. The radial port and imprinted keyway shoulder share the actual swept traces. |
| 4. Ribbed casting | — | Original CAD 56,875.0137 | — | Whole-body audit unreached | — | The prescribed exterior patches clear surface recombination and surface quality in both frames. The inward cavity front still fails. |
| 5. Conrod, canonical linear intermediate | 37,207 | 30,792.336394 | 0.439673 / 0 | 2 | 0.281679 / 0.324791 / 0.474345 | Distribution and thick-region hex requirements fail. |
| 5. Conrod, rigid linear intermediate | 37,318 | 30,792.336392 | 0.437633 / 0 | 2 | 0.253322 / 0.317015 / 0.472847 | Same failures. |
| 5. Conrod, canonical quadratic intermediate | 37,207 | 31,062.807087 | 0.444552 / 0 | 2 | 0.281679 / 0.324791 / 0.475363 | Curved trim and determinant checks pass. Distribution fails. |
| 5. Conrod, rigid quadratic intermediate | 37,318 | 31,062.807087 | 0.442530 / 0 | 2 | 0.253322 / 0.317015 / 0.473899 | Minimum wedge Gauss determinant ratio 0.153852. Distribution fails. |
| 6. Nine-part assembly, CalculiX | 20,712 | 135,322.235697 | 1 / 0.999087 | 2 in the gasket and both washers | 0.440521 / 0.440521 / 0.919863 | Four conformal/tied and shared/independent STEP combinations passed. |
| 7. Clean / dirty clevis, CalculiX | 4,896 / 12,880 | 104,318.7592 / 104,292.7730 | 1 / 1 and 1 / 0.999861 | No prescribed stations | 0.707107 / 0.707107 / 0.987484 and 0.413352 / 0.417127 / 0.953223 | See the preceding comparison of the same swept meshes. The dirty OpenCourant mesh fails. |
| 8A. Joggled shell, S4 / S8 | 1,946 each | 28,293.9518 / 28,280.7921 | All quads by area | Shell | 0.707107 / 0.707107 / 0.989470 and 0.707107 / 0.707107 / 0.989499 | Both CalculiX orders pass the two-grid response comparison. |

The rigid elbow has exactly the same 9,808 hex corner sets as its canonical counterpart. Inverse motion matches all 14,828 nodes within 6.922 × 10⁻¹¹ mm. The original CAD audit rejects 27 singleton quads. The OCC bounding-box filter misses their nodes by up to 0.785988 mm. Direct projection onto the original bounded torus places all 27 within the existing 0.000003 mm tolerance. The product grade includes this failure.

The ported housing has exactly matching corner sets in both frames. The maximum inverse-frame distance across its 17,598 nodes is 4.75734e−8 mm. Its port chart requires a common annular outlet and an open connection to the lumen. Intersecting swept ledges require another transition chart. On a separate rotated through-port tube the public tied API accepted both element orders. A blind stepped drill was excluded from the projecting-port classifier.

The tied bracket and casting still exceed the surface edge ratio of 4. The conrod's explicit tied front cannot be made planar within its permitted displacement. The bracket's one-thread worker exceeded its 180 s limit before a thread comparison. Its practical size-gradation test stopped at solid quality before computing a median or p99 ratio.

A separate whole-casting diagnostic joined 11,402 Hex8, 21,728 Wedge6 and 7,394 Tet4 cells. Canonical FE volume was 56,794.513760 mm³, hex+wedge fraction 0.972055 and hex fraction 0.662455. All canonical exterior facets had original CAD support. Minimum / p01 / weighted mean scaled Jacobian were 0.003748 / 0.134270 / 0.838347, and 917 tetrahedra fell below 0.20. The minimum rib-wall triangle angle was 16.476582°. In the rigid diagnostic, 908 tetrahedra fell below 0.20 and six exterior facets had unresolved trims. Both poses had 19 rib-wall triangles below 25°. The independent topology check on the canonical mesh found 11 tetrahedra bridging both opposing X-rib walls. Neither mesh qualified for a solver run.

The explicit nine-part mesh now quadrangulates the full triangular gussets. It then reaches the edge-length gate. The exposed annulus at a shank has only 0.20 mm of radial space between the shank and the imprinted contact. For an exposed convex quad incident on the shank, an outward radial ray exits across an edge at distance at least the minimum edge length times the minimum corner sine. The limits give 0.60 × 0.40 = 0.24 mm. All of that annulus's vertices lie inside the 4.2 mm disk. The required radial space exceeds its width. In the dirty clevis, bounding the finite 0.10 mm quarter-cylinder and its cap with the full allowed 0.120001 mm deviation gives an end-trace diameter at most 0.407650 mm. The required minimum explicit edge is 0.45 mm. These runs retain the original CAD and gate values.

An independent all-quad refinement of the clevis in both frames retained every body and produced 14,580 Hex8 cells with FE volume 104,292.772981 mm³. The reopened intermediates passed the original CAD and conformal topology checks. Their minimum edge was 0.141421356 mm and minimum scaled Jacobian 0.153679345. They also failed the surface-gradation gate. The product did not publish these intermediates for an explicit solve.

### Native structural solves

The Case 8A reference used 196,070 C3D10 elements and 309,931 nodes on grid 0 and 291,228 elements and 441,239 nodes on grid 1. Their maximum physical corner chords were 2.499999969 and 2.498929883 mm against 2.5 mm. The two solved grids changed by 0.033695% in displacement, 0.100774% in gauge stress and 0.012446% in the larger seat reaction difference. The finer grid gives load-weighted displacement (0.00104993619, 0.00000000626, −0.02413043994) mm and gauge stress 0.04671183763 MPa. The original S4 and S8 product tests reported `2 passed, 67 deselected in 1412.06s (0:23:32)`.

| Case and solver | Displacement error | Gauge stress error | Largest per-support error | Force residual relative to applied load | Relative moment residual |
|---|---:|---:|---:|---:|---:|
| 8A, CalculiX 2.21 S4 | 1.739216% | 0.144689% | 0.266693% | 1.760385e−7 | 1.044874e−8 |
| 8A, CalculiX 2.21 S8 | 1.249638% | 0.462139% | 0.052877% | 3.417589e−8 | 5.626185e−10 |
| 2, OpenCourant 20261011 Hex8 | Reference unavailable | Reference unavailable | Reference unavailable | 1.621523e−6 | 1.245523e−6 |
| 2, CalculiX 2.21 Hex8 | Reference unavailable | Reference unavailable | Reference unavailable | 8.236040e−8 | 1.207651e−8 |
| 6, CalculiX 2.21 assembly | Reference unavailable | Reference unavailable | Reference unavailable | 6.482228e−9 | 5.260247e−9 |
| 8A, OpenCourant 20261011 QEPH | Grade stopped at equilibrium | Grade stopped at equilibrium | Grade stopped at equilibrium | 5.486e−6 | 1.211872e−4 |

The two shell seat errors were 0.266693% and 0.266683% for S4 and 0.052877% and 0.052875% for S8. On the assembly, the four computed axial support reactions were 2.502877047, 2.501773441, 2.497197467 and 2.498152098 N under the 10 N load. A per-bolt error needs a converged assembly reference.

The elbow HEPH run used a smooth load ramp and damping during the constant-load hold. The engine terminated normally after 82,679 cycles. In the full-suite run the solver reported 12.74 s for Starter and 385.66 s for Engine, 398.40 s combined. A separate invocation took 994.070353 s of wall time. Maximum listing energy error was 0.4%, maximum hourglass/internal ratio 0, final-window maximum kinetic/internal ratio 1.248e−15 and listing mass error 0. The C3D10 reference with 997,365 cells and 1,425,528 nodes met the 2 mm chord cap. WSL killed CalculiX inside SPOOLES factorization after exhausting 7,780 MiB of RAM and 2,048 MiB of swap. The native DAT file was empty. The shell QEPH original-coordinate moment residual remains above 1e−4. A separate check using deformed nodal positions gave 4.87e−6. The two use different moment arms.

The independently generated grid-0 solid references retain the original chord and geometry requirements. Minimum det is the Gmsh Bézier lower bound. The last column gives the worst min/max ratio at the four native Gauss points, evaluated on coordinates as written in the CalculiX deck.

| Case | C3D10 elements | Nodes | Maximum physical chord (mm) | Minimum det | Minimum Gauss ratio |
|---|---:|---:|---:|---:|---:|
| 1. Bracket | 593,934 | 837,142 | 1.899966427 | 0.04446010 | 0.531325 |
| 2. Elbow | 997,365 | 1,425,528 | 1.999997405 | 0.1235260 | 0.649759 |
| 4. Casting | 357,786 | 536,060 | 1.885480816 | 0.00025145 | 0.456424 |
| 6. Assembly | 828,977 | 1,172,261 | 1.999999979 | 0.05591688 | 0.803291 |

The Case 1 reference was run alone on a healthy WSL instance. At grid 0 the CalculiX process reached a 7,491,468 KiB resident high-water mark. The final sample showed 2,084,352 KiB of process swap and zero free guest swap. CalculiX returned unsuccessfully during the static step and left an empty DAT. WSL responded to a fresh command afterward. The Case 4 reference publisher also ended at grid 0 with a nonzero native return and an empty DAT. WSL subsequently restarted. Only Case 8A of the five structural cases has two converged native response grids.

During the combined run, the Case 6 reference reached zero available guest RAM and zero free swap. The process had a 7,498,664 KiB resident high-water mark and 2,084,736 KiB in swap. It left an empty DAT. The following S4 reference ended during its native run, and the S8 candidate failed at `wslpath`. WSL reported `Wsl/Service/E_UNEXPECTED` before returning Ubuntu to the stopped state. After Ubuntu started cleanly, the two original shell tests, using their separately validated native reference caches, reported `2 passed, 67 deselected in 126.64s (0:02:06)`. Both failures remain in the combined result above.

A separate elbow sizing experiment embedded a body-centred lattice inside the same CAD boundary, retriangulated it and contracted admissible interior edges. It produced 388,597 C3D10 cells, 573,898 nodes, a 1.990669 mm maximum chord, a positive minimum Bézier determinant of 0.00133089, a minimum Gauss ratio of 0.323427 and an integrated volume of 167,375.670033 mm³. This smaller direct solve also exhausted WSL memory. The kernel recorded 7,521,840 KiB of anonymous RSS for the killed process. Its final memory-recovery interval overlapped a full-suite elbow candidate launch. The exact 1.35 MB candidate deck subsequently completed alone in 11.539478 s of reported CalculiX time and passed the native equilibrium grader. The smaller experimental reference produced no DAT response and was never published to the reference cache.

The smallest physically qualified experimental elbow mesh had 353,942 C3D10 cells and 529,031 nodes, maximum chord 1.998078 mm and minimum determinant ratio 0.296120. It has no native response or two-grid convergence result.

The original Case 2 CalculiX test was also repeated alone after the combined suite. The candidate passed its equilibrium checks, and the test stopped in the grid-0 reference solve with `1 failed in 467.62s (0:07:47)`.

For the shell, using `Ismstr=1` gave relative moment residuals of 1.21267e−4 in original coordinates and 4.78599e−6 in current coordinates on the same final native frame. QEPH constructs its local axes from current positions even with the small-strain switch. The 3% displacement gate on the converged reference requires a transverse load-weighted displacement magnitude above 0.02340584 mm. Dividing by the 194.550765 mm reference load arm gives a lower bound of 1.20307e−4 for the original-coordinate moment of an exactly equilibrated current-configuration solution on this mesh. The solver input fixes translations, leaves rotations free and applies 10 N along the original global load axis. [OpenCourant QEPH implementation](https://github.com/OpenCourant/OpenCourant/blob/cb760c206e346eff12161a2268b134ef9d48a4ef/engine/source/elements/shell/coquez/czcorc.F#L147-L305) · [Shell property reference](https://2025.help.altair.com/2025/hwsolvers/rad/topics/solvers/rad/prop_type1_shell_starter_r.htm)

### Assembly cold scale and thread determinism

The cold-scale and thread-determinism tests both passed in the combined run. Each row below is a fresh invocation of the original cold worker on the same STEP at the same grid size. For each row, the complete ordered mesh digest matched its independently graded combined-run MSH, and the timed deck matched the mesh. An earlier standalone cold-scale test reported `1 passed in 649.86s (0:10:49)`. On the 20,712-cell assembly the 1/2/4-thread mesh digest was identical in three fresh processes in the combined run, SHA-256 `fcf00f7987b4ebeb21873fe06f255ebb2cfba17cc77fbc3384f23d09287fa589`.

| Nominal h (mm) | Cells | Generation (s) | Writer (s) | Peak private commit (MiB) | Volume (mm³) | Hex fraction | Minimum / p01 / mean SJ |
|---:|---:|---:|---:|---:|---:|---:|---|
| 1.013472052 | 141,334 | 4.693849 | 1.057448 | 346.957031 | 135,324.344447 | 0.999720881 | 0.513433 / 0.731591 / 0.978814 |
| 0.756370104 | 328,524 | 10.701268 | 2.241907 | 695.347656 | 135,324.725563 | 0.999800104 | 0.656179 / 0.732231 / 0.981551 |
| 0.629091837 | 569,205 | 17.930352 | 3.922154 | 1,146.824219 | 135,324.829042 | 0.999824297 | 0.656179 / 0.730651 / 0.984312 |

The high/low cell ratio was 4.027375 and the generation-time ratio was 3.819968. The gasket had two, two and three layers respectively. Both washers had two layers on each grid. The ribbed bracket has no qualifying cold-scale pair.

On the fixed implementation the first bracket scale worker returned a cavity-triangle angle below 25°. It produced neither a timed export nor an accepted cell count for the size and time ratio.

### Changed files

All adapter modules below are under `src/caelab_prep/adapters/mesher_v3/`.

| Work | Created | Modified |
|---|---|---|
| CAD sections, trims and sweep | `annular_slabs.py`, `cusp_seeds.py`, `ledge_sweep.py`, `offset_sections.py`, `port_patch.py`, `ported_ledge.py`, `ported_sections.py`, `ported_sweep.py`, `prism_caps.py`, `trace_smooth.py`, `trim_quality.py` | `decompose.py`, `pipe_skin.py`, `pipeline.py`, `planar_sections.py`, `residual_surface.py`, `section_stack.py`, `stack_skin.py`, `surface_quad.py`, `sweep.py` |
| Wall layers and order elevation | `front_opt.py`, `trim_sag.py`, `wall_front.py`, `wall_refine.py` | `boundary_layer.py`, `order2.py` |
| Solver output | — | `native_export.py` |
| Reference sizing and regression controls | `tests/test_mesher_v3_rib_prism.py`, `tests/test_mesher_v3_wall_refinement.py` | `tests/mesher_v3_fixtures.py` |
| Status and usage | — | `CURRENT_STATE.md`, `README.md`, `docs/usage.md`, this ADR |

<a id="v30-stop-line-and-v31-roadmap"></a>

## 5. V3.0 Production Baseline Stop-Line & V3.1+ Deferred Roadmap

- **V3.0 Stop-Line (`feature/prep-mesher-v3`, `4affee5` + `PrepSession` Adoption Bridge)**:
  - **Public Verified Benchmarks**: Case 2 curved pipe elbow (`9,808` Hex8, OpenCourant energy error `0.4%`), Case 3 eccentric housing (`13,918` Hex8, `0` failed), Case 6 9-part bolted assembly (`20,736` cells; cold-scale `569,205` cells in `17.930352 s`, `1,146.824219 MiB`, 1/2/4-thread SHA-256 determinism), Case 7 clevis (`4,896` clean / `12,880` dirty), Case 8A joggled shell (`1.74%` S4 and `1.25%` S8 converged displacement match within the 3% gate + OpenCourant deformed-coordinate moment residual `< 1e-4`), and Case 8B assembly cold-scale runs (bracket cold-scale pair deferred to V3.1+).
  - **34-Model Blind External CAD Gauntlet** (external git-ignored corpus, 90 s cap): **`PASS_CONFORMAL: 2` (`10_turbine_rotor_slots`, `13_ac_axial_shroud_and_fins`), `PASS_SHELL: 1` (`07_stamped_shell_crossmember`), `CLEAN_PREP_ERROR: 25`, `TIMEOUT_90S: 6`, `UNHANDLED_EXCEPTION: 0`, `Pyramid5: 0`, `octree: 0`, `neg_SJ: 0`**.
  - **Session Adoption, Material Envelope & V3.0 GUI Bridge**: `validate_native_mesh` and `PrepSession._prepare_mesh_adoption` support `source_kind="mesher_v3"` for single and mixed OpenCourant/Radioss families (`BRICK`, `TETRA4`, separate-PART `TETRA10`, `SHELL`, `SH3N`) plus collision-free `/GRNOD/NODE` + `/SURF/SEG` + `/INTER/TYPE2` tied interfaces (strictly rejecting `Pyramid5` and Radioss-unsupported `Wedge6`, while CalculiX export retains `Wedge6` `C3D6`). `LiveMaterialBinder.prepare_apply` accepts optional `axes=None` in the frozen D18/D19 live IPC envelope (`UNSUPPORTED_ATOMIC_APPLY` on non-empty `axes` for `radioss_law1_elastic_v1`). `MeshCandidateDialog` exposes `mesher_v3` (`CAELab 메시 V3`), Korean `PrepError` guidance (`_format_v3_failure`), solver compatibility badges, and guarded session adoption, while `ViewportInspectionBar._rebuild_legend()` unparents stale legend chips immediately on mesh switch (**229 passed, 7 skipped, 0 failed** across the 10 focused GUI/kernel/binding/case/modeling suites + dark Korean 1440×900 visual verification).
- **Explicitly Deferred to V3.1+ Extension Packs**:
  - Completing industrial cavity/ref-solve acceptance on Cases 1, 4, and 5 and generalizing Auto-MultiZone surface/volume decomposition.
  - Selective porting of complementary algorithms from the read-only `REA-BeidPrep` technical archive (`C:\SourceCodes\REA-BeidPrep`, synced to `bf3ca67`): `Adaptive THEx` (`tet_to_hex`), `HybridMeshingStrategy` retry portfolio (`thin_wall_retry`, curvature-adaptive fallback), midsurface sheet extraction, and saved-CAD mesh recovery.
