# Stage 5 Shared-Core Audit (`[CONS-05]`, `caelab-prep#103`)

**Audit Date**: 2026-12-15  
**Base (`caelab-prep`)**: `origin/main` @ `4baf9e9` (`Wave 3B`)  
**Comparison (`REA-BeidPrep`)**: `origin/codex/mesher-placed-volumes` @ `7ec4390`  
**Shared `src/` Paths**: `110` (`61` byte-identical after CRLF normalization, **`49` diverged**)

> **Provenance & Dependency Boundary**:
> - `RESTORED_DERIVED`, `ORACLE`, `product_identity`, `BeidPrep` branding, and `REA`-specific `reconstruction/` plugin hooks are **strictly excluded** from `caelab-prep`.
> - Mesher-owned files (`MESHER_OWNED_STAGE3`) are left untouched here and deferred to Stage 3 (`caelab-mesher` dependency switch).

## Summary Counts

| Classification | Count | Action |
|---|---:|---|
| `MESHER_OWNED_STAGE3` | 14 | Defer to Stage 3 (`caelab-mesher` external package switch) |
| `KEEP_PREP_AHEAD` | 16 | Keep `caelab-prep` (`V3.0`, `PR-01..07`, shell morphing ahead) |
| `CHERRY_PICK_CLEAN` | 9 | Port clean non-REA improvements in small verified batches |
| `SKIP_REA_ONLY_HOOKS` | 10 | Exclude (`BeidPrep` branding, `product_identity`, `reconstruction/` hooks) |
| **Total diverged** | **49** | (+ 61 identical = **110** total shared `src/` files) |

---

## Complete File-by-File Classification (49 Diverged Files)

| File | Diff (`prep-` / `rea+`) | Category | Rationale & Notes |
|---|---|---|---|
| `src/caelab_prep/adapters/gmsh_backend.py` | `-35 / +0` | `MESHER_OWNED_STAGE3` | `prep` adds `PR-02` Gmsh install vs native load error guidance; Stage 3 switch target. |
| `src/caelab_prep/adapters/gmsh_quality.py` | `-0 / +14` | `MESHER_OWNED_STAGE3` | REA `+14` has `reconstruction` hook (do NOT port to `prep`). |
| `src/caelab_prep/adapters/gmsh_worker.py` | `-25 / +27` | `MESHER_OWNED_STAGE3` | Extracted in `caelab-mesher`; Stage 3 dependency switch. |
| `src/caelab_prep/adapters/hybrid_assembly.py` | `-15 / +92` | `MESHER_OWNED_STAGE3` | Extracted in `caelab-mesher`; Stage 3 dependency switch. |
| `src/caelab_prep/adapters/hybrid_hex_core_geometry.py` | `-14 / +62` | `MESHER_OWNED_STAGE3` | Extracted in `caelab-mesher`; Stage 3 dependency switch. |
| `src/caelab_prep/adapters/hybrid_hex_core_worker.py` | `-46 / +225` | `MESHER_OWNED_STAGE3` | Extracted in `caelab-mesher`; Stage 3 dependency switch. |
| `src/caelab_prep/adapters/msh_worker.py` | `-1 / +1` | `MESHER_OWNED_STAGE3` | Rewritten `CLEAN` MSH 4.1 reader in `caelab-mesher`. |
| `src/caelab_prep/application/hybrid_assembly.py` | `-5 / +9` | `MESHER_OWNED_STAGE3` | Mesher-owned candidate assembly model; Stage 3 switch. |
| `src/caelab_prep/application/hybrid_hex_core.py` | `-24 / +71` | `MESHER_OWNED_STAGE3` | Mesher-owned hex-core workflow; Stage 3 switch. |
| `src/caelab_prep/application/mesh_candidates.py` | `-172 / +32` | `MESHER_OWNED_STAGE3` | `prep` `V3.0` + `PR-01` ahead; Stage 3 boundary between mesher & adoption. |
| `src/caelab_prep/application/structured_geometry.py` | `-16 / +10` | `MESHER_OWNED_STAGE3` | Structured geometry validation; Stage 3/4 evaluation. |
| `src/caelab_prep/application/structured_mesh.py` | `-27 / +17` | `MESHER_OWNED_STAGE3` | Structured mesher backend; Stage 3/4 evaluation. |
| `src/caelab_prep/application/structured_mesh_worker.py` | `-35 / +31` | `MESHER_OWNED_STAGE3` | Structured worker; Stage 3/4 evaluation. |
| `src/caelab_prep/application/surface_tet.py` | `-33 / +81` | `MESHER_OWNED_STAGE3` | Rewritten `CLEAN` in `caelab-mesher`. |
| `src/caelab_prep/application/analysis_cases.py` | `-86 / +7` | `KEEP_PREP_AHEAD` | `prep` has V3.0 / `PR-03` solver analysis cases ahead; REA `+7` adds `ELEMENT_GROUP_PAIRS`. |
| `src/caelab_prep/application/material_binding.py` | `-10 / +2` | `KEEP_PREP_AHEAD` | `prep` V3 ahead; REA `+2` only adds REA `provenance_fields`. |
| `src/caelab_prep/application/mesh_edit_candidates.py` | `-7 / +3` | `KEEP_PREP_AHEAD` | `prep` includes warped-quad shell morph validation. |
| `src/caelab_prep/application/mesher_solver_gate.py` | `-234 / +87` | `KEEP_PREP_AHEAD` | `prep` owns `PR-03` shared CalculiX writer & `caelab_prep` solver gates; REA mixes `reconstruction`. |
| `src/caelab_prep/application/node_moves.py` | `-12 / +2` | `KEEP_PREP_AHEAD` | `prep` shell morphing (`#100`) ahead. |
| `src/caelab_prep/application/rad_provider.py` | `-25 / +10` | `KEEP_PREP_AHEAD` | `prep` `PR-01` (`LAW2`) & V3 ahead. |
| `src/caelab_prep/radioss/modeling.py` | `-84 / +10` | `KEEP_PREP_AHEAD` | `prep` `PR-01` (`LAW2`/`PLAS_JOHNS`) ahead; REA `+10` experimental profile comment. |
| `src/caelab_prep/ui/mesh_import.py` | `-52 / +5` | `KEEP_PREP_AHEAD` | `prep` `PR-01` assignable materials + `PR-07` Courant $\Delta t_{\min}$ warning ahead. |
| `src/caelab_prep/ui/mesh_workflow.py` | `-744 / +394` | `KEEP_PREP_AHEAD` | `prep` `PR-01` + `PR-07` + V3.0 ahead (REA `BEIDPREP_REPLICA_*` & `revolved_mesh` excluded). |
| `src/caelab_prep/ui/modeling.py` | `-186 / +16` | `KEEP_PREP_AHEAD` | `prep` `PR-01` LAW2 UI ahead. |
| `src/caelab_prep/ui/native_commands.py` | `-2 / +4` | `KEEP_PREP_AHEAD` | `prep` command wiring cleaner; REA exposes extra mesher menu actions only. |
| `src/caelab_prep/ui/node_moves.py` | `-11 / +11` | `KEEP_PREP_AHEAD` | `prep` morph UI (`#100`) ahead. |
| `src/caelab_prep/ui/reference_components.py` | `-3 / +3` | `KEEP_PREP_AHEAD` | `prep` `PR-05` wide dock sizing (`250..340` px) ahead; REA has `BeidPrep Replica` title + `170` px. |
| `src/caelab_prep/ui/reference_profiles.py` | `-3 / +1` | `KEEP_PREP_AHEAD` | `prep` profile descriptions updated. |
| `src/caelab_prep/ui/viewport.py` | `-473 / +296` | `KEEP_PREP_AHEAD` | `prep` V3.0 theme/slicing + `PR-05` highlight + `PR-06` lazy `vtkmodules` ahead (optionally evaluate `VTK_VERTEX`/`_indexed_part` later). |
| `src/caelab_prep/ui/widgets/tree.py` | `-12 / +5` | `KEEP_PREP_AHEAD` | `prep` `PR-05` non-truncated columns & tooltips ahead. |
| `src/caelab_prep/application/storage.py` | `-8 / +176` | `CHERRY_PICK_CLEAN` | Clean cross-platform memory/disk preflight (`available_memory()`, `require_memory()`, atomic streaming container). Zero REA hooks. |
| `src/caelab_prep/application/recipe_archives.py` | `-8 / +9` | `CHERRY_PICK_CLEAN` | Clean archive validation/streaming hardening alongside `storage.py`. |
| `src/caelab_prep/cae_core/document.py` | `-1 / +6` | `CHERRY_PICK_CLEAN` | Adds optional `validate=` callback on `Document.__init__`. |
| `src/caelab_prep/application/source_models.py` | `-1 / +7` | `CHERRY_PICK_CLEAN` | Source sibling/relative path helpers (exclude `FeatureArchive` import if absent in `prep`). |
| `src/caelab_prep/ui/source_models.py` | `-12 / +69` | `CHERRY_PICK_CLEAN` | Non-blocking threaded read-review dialog (`_ReviewReadTask`, `NativeDialog` cancel support; exclude REA `FeatureArchive` branch). |
| `src/caelab_prep/radioss/deck.py` | `-112 / +228` | `CHERRY_PICK_CLEAN` | Mixed: port ONLY clean `_text_lines`/`_include_layout` parsing & emission speedups + `condition_scalar_default`; **exclude** `..reconstruction.meshing_process` import (inject `threading.Event` / callback instead). |
| `src/caelab_prep/radioss/relations.py` | `-1 / +6` | `CHERRY_PICK_CLEAN` | Clean `BRICK` `Isolid` 1/17 validation check from Radioss starter spec. |
| `src/caelab_prep/radioss/assembly.py` | `-2 / +2` | `CHERRY_PICK_CLEAN` | Expands `REFERENCE_FREE_PAIRS` (`BEAM`, `TYPE3`, `TRUSS`, `TYPE2`). |
| `src/caelab_prep/ui/design/tokens.py` | `-0 / +2` | `CHERRY_PICK_CLEAN` | Adds light/dark `"Particle"` palette hex token (optional 2-line UI polish). |
| `src/caelab_prep/application/mcp_server.py` | `-2 / +15` | `SKIP_REA_ONLY_HOOKS` | `BeidPrep Replica` server title & package string only. |
| `src/caelab_prep/application/session.py` | `-268 / +424` | `SKIP_REA_ONLY_HOOKS` | `prep` V3/`PR-01` ahead; REA `+424` tightly coupled to `FeatureArchive` / `StructuredRecipeArchive` / `reconstruction` state. (Revisit clean `storage` wiring separately if needed.) |
| `src/caelab_prep/cli.py` | `-22 / +27` | `SKIP_REA_ONLY_HOOKS` | Imports `beidprep_replica_bootstrap`, `product_identity`, and `reconstruction.*` subcommands. |
| `src/caelab_prep/ui/comparison.py` | `-1 / +1` | `SKIP_REA_ONLY_HOOKS` | `BeidPrep Replica` window title only. |
| `src/caelab_prep/ui/gallery.py` | `-3 / +4` | `SKIP_REA_ONLY_HOOKS` | `product_identity.product_settings` + `BeidPrep Replica` window title. |
| `src/caelab_prep/ui/live_control.py` | `-6 / +96` | `SKIP_REA_ONLY_HOOKS` | Imports `reconstruction.automation.{policy,hub}` & `reconstruction_automation`. |
| `src/caelab_prep/ui/main_window.py` | `-15 / +77` | `SKIP_REA_ONLY_HOOKS` | Imports `product_identity`, `BEIDPREP_REPLICA_*` env, and 7 `reconstruction_*` menu installers. |
| `src/caelab_prep/ui/prep_controller.py` | `-12 / +33` | `SKIP_REA_ONLY_HOOKS` | Imports `reconstruction.files.{native,project}` + `native_lifecycle`. |
| `src/caelab_prep/ui/prep_workspace.py` | `-19 / +11` | `SKIP_REA_ONLY_HOOKS` | `"BeidPrep Replica"` title + `native_lifecycle`. |
| `src/caelab_prep/ui/shell.py` | `-2 / +2` | `SKIP_REA_ONLY_HOOKS` | Imports `product_identity.temporary_directory`. |

---

## Stage 5 Ordered Implementation Batches (Resumable Checklist)

1. **Batch 1 — Storage Preflight & Async Read Review** (`storage.py`, `cae_core/document.py`, `source_models.py`, `ui/source_models.py`, `recipe_archives.py`)
   - Exclude all `FeatureArchive` references; keep `caelab-prep`'s `.caeprep` project schema intact.
   - Verify with: `pytest -q tests/test_document_core.py tests/test_project_roundtrip.py tests/test_source_models.py tests/test_source_models_ux_and_launcher.py`.
   - **Status**: ✅ **Done** — commit `d69dc81` (`Stage 5 Batch 1`). 135 passed, 1 skipped.
2. **Batch 2 — Radioss Deck Parsing Performance & Starter Validation** (`radioss/deck.py` clean portions, `radioss/relations.py`, `radioss/assembly.py`)
   - Replace `..reconstruction.meshing_process` cancellation helper with standard `threading.Event` check.
   - Also ports: `ui/design/tokens.py` Particle palette; `_text_lines`/`_first_line` helpers; SPHCEL/SPRING/PENTA6/PYRA5 element support; `session.py` import fix (`MAX_RECIPE_BYTES` → `structured_geometry`).
   - Verify with: `pytest -q tests/test_document_core.py tests/test_project_roundtrip.py tests/test_source_models.py tests/test_source_models_ux_and_launcher.py tests/test_radioss_editing.py tests/test_mixed_relations.py tests/test_projection_contract.py tests/test_radioss_modeling.py tests/test_cons05_stage5_shared_core.py`.
   - **Status**: ✅ **Done** — 244 passed, 3 skipped.
3. **Stage 3 Handoff Dependency Note**:
   - After `caelab-mesher#2` (`440a9e1`/`faf2053`) merges and `REA-BeidPrep#30` (`[CONS-03A]`) validates external `caelab-mesher` consumption, Stage 3B will switch `caelab-prep`'s 14 `MESHER_OWNED_STAGE3` modules onto `caelab-mesher`.
