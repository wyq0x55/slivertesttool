---
name: sils-workflow
description: End-to-end SILS test engineering workflow for Pi + company-local Qwen with full codebase, test-harness, silver-cli, build, and real Silver execution tools. Use to analyze architecture, adapt test environments, build shared project backbones, author complete multi-step SILS procedures, run Silver, and triage failures.
---

# Silver SILS Engineering Workflow

Drive SILS authoring from design specifications, source code, and the Silver platform using **Pi + company-local Qwen** (`local-qwen/qwen3.8-flash-next-iq3_s`, high thinking, zero cloud fallback on private assets) with **full local tools enabled** (`read`, `grep`/`find`/`ls`, `bash`, `edit`/`write` on authorized test-harness paths, `silver-cli`, build scripts, and real Silver execution). This Skill supplies engineering discipline, safety boundaries, and verification gates rather than stripping tools or forcing isolated JSON packets. Keep temporary files outside Git and never expose private code, paths, symbols, specifications, or credentials outside authorized private workspaces.

Detailed operational checklists live in [the tool-driven workflow playbook](references/tool-driven-workflow.md).

## Workspace Boundary Contract (Source-Upload Ready)

Treat every local checkout or platform-uploaded source archive according to strict directory ownership:

- **`product_src` (Read-Only):** Target embedded/algorithm product source code and auto-copied build staging (`copiedProduct/`). **Never edit** product code or generated staging copies.
- **`test_env` (Editable Test Harness):** SILS adaptation layers (`overwrite/`, `*.sbs` interface definitions, build scripts, test-only `SILS_*` hooks/shims, test parameter files). Adapt only when justified by code/spec evidence, then rebuild cleanly and sync the updated model via `silver-cli model upload` / `use`.
- **`specifications` (Read-Only Oracle Authority):** Requirements specifications, system specs, CAN/communication tables, and requirement ID lists.
- **`platform` (Official State via `silver-cli`):** Projects, sheet schemas, `const`/`io`/`lib` shared pools, `test` rows, bound models, and Silver task execution logs.

## Six Non-Negotiable Engineering Invariants

1. **Read-Only Product Code & Controlled Harness Changes:** Fix wiring/observability issues in `test_env` (`overwrite/` + `*.sbs`), never in `product_src`. Maintain **4-way symbol parity**: C global symbol <-> `*.sbs` `modify()`/`output()` <-> platform `io`/`const` <-> `steps_doc`. Ask the user before altering product calibration/feature flags (`PARA.*`) or changing MCU/standalone test scope.
2. **Independent Oracles Only:** Derive every threshold, enum/macro encoding, state expectation, and timing limit from `specifications` and verified C `#define`/`enum` declarations that implement those specs. Never adjust thresholds to force `PASS` and never copy observed Silver outputs as expected values.
3. **Build & Live-Verify the Shared Backbone First:** Before writing individual cases on a fresh project, build its reusable project backbone—shared `const` entries, pipeline `io` ports, and reusable `lib` subroutines (startup `isinit=True` setup plus mode/trigger sequences)—and prove the startup -> trigger -> stimulus -> observation loop on real Silver with one baseline case.
4. **No Degenerate Shell Procedures:** Never bypass initialization, wakeup, or mode transitions just to overwrite an internal state flag and assert a cold-boot default (such as a 1-step `0 -> == 0`, `timing="任意"`, `subroutine=null` shortcut). Author realistic full-path multi-step sequences with clean setup (`前提条件の確認` / init `lib`), trigger (`トリガ入力`), and check (`結果確認`) structure, intermediate state assertions, and explicit timing (`N ms 以内` / `N ms 維持`).
5. **Honest Deduplication & Non-Testable Triage:** Read actual feature switches, compile flags, and module boundaries. Mark genuinely redundant objectives (citing the canonical representative `ID;;...`) or revision-disabled / out-of-scope items as not-required (`不要`) with exact `file:line` and spec citations in `description`/`remark` after confirming scope policy with the user—never fabricate synthetic steps.
6. **Real Silver Execution Gate, Collaboration Safety & Honest Grading:** Persist changes exclusively through `silver-cli` (`--dry-run` -> `--confirm` -> fresh readback). Respect `409 COLLAB_ACTIVE` and `VERSION_CONFLICT` locks; never bypass collaboration guards or rewrite another project's answers into the target. Run real Silver (`silver-cli task run ... --wait`) and report explicit evidence grades:
   - **Grade A (Executed):** Real Silver run completed with logged `PASS`/`FAIL`, `jdgrslt`, and failing/passing checks.
   - **Grade B (Written / Built / Probed Only):** Rebuilt or saved to platform and read back cleanly (`live_case_run=False`).
   - **Grade C (Draft / Analysis Only):** Not persisted to platform or executed.

## Six-Phase Tool-Driven Workflow

1. **Phase 0 — Workspace & Platform Reconnaissance:** Inspect target `silver-cli project show`, `project context PID` (`const`/`io`/`lib`), `model list PID`, `case list PID`, and recent `task list PID` alongside local `product_src`, `test_env`, `*.sbs`, build scripts, and `specifications`. Ask if product calibration scope or missing assets block reconnaissance.
2. **Phase 1 — Whole-Project Architecture, Schedule & Dataflow Analysis:** Read entry points, task schedulers, initialization sequences, feature-flag gates, CAN/sensor decoders, and `overwrite/` bridges across files. Record a reusable private project-context map (outside Git) covering runtime prerequisites, active/disabled pipeline stages, and observation paths. When running quantized local models across large repositories, checkpoint Phase 1 findings (`backbone_report.md` and payload generator scripts) to the private scratch directory and start a fresh or compacted session for Phase 2–5 so long context never stalls execution.
3. **Phase 2 — Test-Env Adaptation (If Needed) & Shared Backbone Verification:** When required test hooks or `.sbs` signals are missing, update `test_env`, cleanly rebuild and verify `.sbs` <-> C parity, and upload/select the model when updating the platform target. Author and confirm project `const`, `io`, and `lib` rows (`--dry-run` -> `--confirm` -> readback), then run one baseline case through real Silver to prove startup and pipeline propagation.
4. **Phase 3 — Objective Mapping, Deduplication & Triage:** Use specifications and full source search (`grep`/`read`) to map each requirement to exact functions, preconditions, stimuli, timing, and observations. Identify exact duplicates and non-testable items (`不要`) with code/spec citations before mass authoring.
5. **Phase 4 — Complete Multi-Step Native Procedure Authoring:** Author multi-step `steps_doc` procedures built on the verified shared `lib`/`const`/`io` backbone. Use `silver-cli steps set` / `case set` / `items.patch_item` (`--dry-run` -> `--confirm` -> `steps show` readback), matching target field schemas.
6. **Phase 5 — Real Silver Execution & Root-Cause Attribution:** Run `silver-cli task run PID --test-id ... --wait --confirm` (or authorized batch execution) and inspect `task failures` / `task log` / `jdgrslt`:
   - *Procedure / timing / missing precondition error:* fix `steps_doc` / `lib` args and re-run.
   - *Missing hook / wrong `.sbs` wiring / stale DLL:* fix `test_env`, rebuild, re-upload if needed, and re-run.
   - *True DUT defect or code-vs-spec mismatch:* keep specification thresholds fixed, document `FAIL` evidence with exact `file:line` and observed vs expected values, and report to the user.
7. **Phase 6 — Honest Reporting & Hygiene:** Report Grade A/B/C status per item with actual `task_key`, verdict counts, response/commit metadata, and remaining constraints. Ensure private logs, scratch files, and session artifacts never enter Git.

## Optional Deterministic Offline CLI Helpers

When structured offline validation, traceability bundles, or isolated helper checks are useful, Pi/local models or operators may invoke these platform modules via CLI (without replacing full-context engineering or real Silver execution):

- **Word spec extraction:** [word-test-spec](../word-test-spec/SKILL.md)
- **Testability matrix & field handoff:** [sils-test-matrix](../sils-test-matrix/SKILL.md), [field handoff docs](../../../docs/sils-field-handoff.md)
- **Isolated port write/read probe:** `python -m sils_workflow.silver_probe` (`probe` / `verify` / `bind-bench`)
- **Shared step extraction:** [sils-shared-lib](../sils-shared-lib/SKILL.md)
- **Structured failure comparison:** [sils-failure-triage](../sils-failure-triage/SKILL.md)
- **Strict offline packet flow:** `python -m sils_workflow.flow` (`surface` / `native` / `check` / `verify`; see [docs/sils-native-procedures.md](../../../docs/sils-native-procedures.md))
