---
name: sils-workflow
description: End-to-end SILS test engineering workflow for Pi + company-local Qwen with full codebase, test-harness, silver-cli, build, and real Silver execution tools. Use to analyze architecture, triage projects, adapt test environments, build shared project backbones, author multi-step SILS procedures, run Silver, and triage failures.
---

# Silver SILS Engineering Workflow

Drive SILS authoring from design specifications, source code, and the Silver platform using **Pi + company-local Qwen** (`local-qwen/qwen3.8-flash-next-iq3_s`, high thinking, zero cloud fallback on private assets) with **full local tools enabled** (`read`, `grep`/`find`/`ls`, `bash`, `edit`/`write` on authorized test-harness paths, `silver-cli`, build scripts, and real Silver execution). This Skill supplies engineering discipline, safety boundaries, and verification gates rather than stripping tools or forcing isolated JSON packets. Keep temporary files outside Git and never expose private code, paths, symbols, specifications, or credentials outside authorized private workspaces.

Detailed operational checklists live in [the tool-driven workflow playbook](references/tool-driven-workflow.md) and [Silver step & library patterns](references/silver-step-patterns.md).

## Workspace Boundary Contract (Local Code First & Platform Sync)

Acquire sources via **Mode A (Local Codebase First)** on the local checkout or **Mode B (Platform Source Sync)** via `silver-cli source list` -> `silver-cli source pull PID --dest ./sils_ws` (SHA-256 verified with `.silver-workspace.json`), and enforce strict directory ownership:

- **`product_src` (Read-Only):** Target embedded/algorithm product source code and auto-copied build staging (`copiedProduct/`). **Never edit** product code or generated staging copies.
- **`test_env` (Editable Test Harness):** SILS adaptation layers (`overwrite/`, `*.sbs` interface definitions, build scripts, test-only `SILS_*` hooks/shims, test parameter files). Adapt only when authorized and justified by code/spec evidence, rebuild cleanly, sync the updated model via `silver-cli model upload` / `use`, and sync revised harness code via `silver-cli source upload --kind test_env` when using Mode B.
- **`specifications` (Read-Only Oracle Authority):** Requirements specifications, system specs, CAN/communication tables, and requirement ID lists.
- **`platform` (Official State via `silver-cli`):** Projects, sheet schemas, `const`/`io`/`lib` shared pools, `test` rows, source/model snapshots, and Silver task execution logs.

## Six Non-Negotiable Engineering Invariants

1. **Read-Only Product Code & Controlled Harness Changes:** Fix wiring/observability issues in `test_env` (`overwrite/` + `*.sbs`), never in `product_src`. Maintain **4-way symbol parity**: C global symbol <-> `*.sbs` `modify()`/`output()` <-> platform `io`/`const` <-> `steps_doc`. Ask the user before altering product calibration/feature flags (`PARA.*`), editing `test_env`, or changing MCU/standalone test scope.
2. **Independent Oracles Only:** Derive every threshold, enum/macro encoding, state expectation, and timing limit from `specifications` and verified C `#define`/`enum` declarations that implement those specs. Never adjust thresholds to force `PASS` and never copy observed Silver outputs as expected values.
3. **Build & Live-Verify the Shared Backbone First:** Before mass-authoring cases on a fresh project, build its reusable project backbone—shared `const` entries, pipeline `io` ports, and reusable `lib` subroutines (startup `isinit=True` setup plus mode/trigger sequences)—and prove the startup -> trigger -> stimulus -> observation loop on real Silver with one baseline case.
4. **No Degenerate Shell Procedures:** Never bypass initialization, wakeup, or mode transitions just to overwrite an internal state flag and assert a cold-boot default (such as a 1-step `0 -> == 0`, `timing="任意"`, `subroutine=null` shortcut). Author realistic full-path multi-step sequences with clean setup (`前提条件の確認` / init `lib`), trigger (`トリガ入力`), and check (`結果確認`) structure, intermediate state assertions, and explicit timing (`N ms 以内` / `N ms 維持`).
5. **Honest Deduplication & Non-Testable Triage:** Read actual feature switches, compile flags, and module boundaries. Classify all cases cleanly (`ready_now`, `needs_test_env`, `duplicate`, `out_of_scope`) in `triage_plan.json`, and mark redundant (`ID;;<canonical>`) or out-of-scope (`不要`) items with exact `file:line` and spec citations in `description`/`remark` after confirming scope policy—never fabricate synthetic steps.
6. **Real Silver Execution Gate, Collaboration Safety & Honest Grading:** Persist changes exclusively through `silver-cli` (`--dry-run` -> `--confirm` -> fresh readback). Respect `409 COLLAB_ACTIVE` and `VERSION_CONFLICT` locks; never bypass collaboration guards or rewrite another project's answers into the target. Run real Silver (`silver-cli task run ... --wait`) and report explicit evidence grades:
   - **Grade A (Executed):** Real Silver run completed with logged `PASS`/`FAIL`, `jdgrslt`, and failing/passing checks.
   - **Grade B (Written / Built / Probed Only):** Rebuilt or saved to platform and read back cleanly (`live_case_run=False`).
   - **Grade C (Draft / Analysis Only):** Not persisted to platform or executed.

## Tool-Driven Workflow & Wave Execution

1. **Phase 0–1 — Whole-Project Reconnaissance & Triage (`triage_plan.json`):** Inspect `silver-cli project show`, `project context PID`, `model list PID`, `source list PID`, `case list PID`, and recent `task list PID` alongside `product_src`, `test_env`, `*.sbs`, build scripts, and `specifications`. Trace schedulers, initialization gates, feature switches, decoders, and `.sbs` wiring; checkpoint `scratch/project_map.md`, `scratch/triage_plan.json` (classifying every objective into `ready_now`, `needs_test_env`, `duplicate`, or `out_of_scope`), and `scratch/backbone_report.md` outside Git before wave execution.
2. **Phase 2 — Test-Env Adaptation (When Authorized) & Shared Backbone Verification:** Adapt `test_env` only where `triage_plan.json` proves missing hooks/observability, rebuild and verify 4-way symbol parity, sync updated model (`model upload`/`use`) and harness (`source upload --kind test_env`), build/verify shared `const`, `io`, and `lib` rows, and prove startup -> trigger -> stimulus -> observation on real Silver with one baseline case.
3. **Phase 3–4 — Wave-Based Multi-Case Authoring (`3–5` cases per fresh session):** Process `ready_now` objectives in waves of `3–5` related cases per fresh or compacted Pi session reading `scratch/project_map.md` + fresh `project context PID`. Extend shared `const`/`io`/`lib` cleanly (`--dry-run` -> `--confirm` -> readback) and author multi-step `steps_doc` procedures via `silver-cli steps set` / `case set` / `items.patch_item`.
4. **Phase 5 — Real Silver Execution & 3-Way Attribution:** Run `silver-cli task run PID --test-id ... --wait --confirm` in wave batches and inspect `task failures` / `task log` / `jdgrslt` (iterate up to 3 bounded fixes per failing case):
   - *Procedure / timing / missing precondition error:* fix `steps_doc` / `lib` args and re-run.
   - *Missing hook / wrong `.sbs` wiring / stale DLL:* fix `test_env`, rebuild, re-upload if needed, and re-run.
   - *True DUT defect or code-vs-spec mismatch:* keep specification thresholds fixed, document `FAIL` evidence with exact `file:line` and observed vs expected values, and report to the user.
5. **Phase 6 — Wave Ledger & Honest Hygiene:** Record each case's `item_id`, `task_key`, verdict, and Grade A/B/C status in `scratch/wave_ledger.json`; keep private logs, scratch files, and session artifacts outside Git.

## Companion Skills & Optional Deterministic Offline Helpers

- **Platform CLI & source sync:** [silver-cli](../silver-cli/SKILL.md)
- **Step authoring:** [sils-procedure-draft](../sils-procedure-draft/SKILL.md)
- **Project triage & matrix:** [sils-test-matrix](../sils-test-matrix/SKILL.md), [field handoff docs](../../../docs/sils-field-handoff.md)
- **Shared subroutine reuse:** [sils-shared-lib](../sils-shared-lib/SKILL.md)
- **Failure attribution:** [sils-failure-triage](../sils-failure-triage/SKILL.md)
- **Word spec extraction:** [word-test-spec](../word-test-spec/SKILL.md)
- **Isolated port probe & strict offline packet flow:** `python -m sils_workflow.silver_probe`, `python -m sils_workflow.flow` (see [docs/sils-native-procedures.md](../../../docs/sils-native-procedures.md))
