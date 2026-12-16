# Tool-Driven SILS Playbook (Pi + Company-Local Qwen)

This reference provides concrete operational checklists for the [SILS Workflow Skill](../SKILL.md) when Pi runs with tools enabled (`read`, `grep`, `find`, `ls`, `bash`, `edit`, `write`, `silver-cli`) against source code, test-environment harnesses, specifications, and real Synopsys Silver.

---

## 1. Phase 0–1 Checklist: Whole-Project Reconnaissance

1. **Inspect platform state first (read-only):**
   - `python -m silver_cli project show PID --url "$Url"`
   - `python -m silver_cli project context PID --url "$Url"` (existing `const`, `io`, `lib`)
   - `python -m silver_cli model list PID --url "$Url"` (active bound `.sil` / `.dll` / `.sbs`)
   - `python -m silver_cli case list PID --url "$Url"` and `python -m silver_cli task list PID --url "$Url"`
2. **Map the codebase cleanly before editing or writing steps:**
   - Locate entry-point scheduler, periodic tasks, and initialization functions.
   - Read compile switches and global calibration/feature-flag structs (such as `PARA.*`) to verify which pipeline stages actually run in the bound build.
   - Inspect `test_env` (`*.sbs` `modify()` / `output()` declarations, `overwrite/*.c`, build scripts) vs `product_src` (algorithm implementation).
   - Trace the real runtime chain end-to-end: power-up / ADC init -> state transitions / CAN triggers -> active execution gate -> SILS stimulus hooks -> pipeline stage counters -> final output.
3. Save reusable project notes (module map, initialization sequence, task cadence, active feature flags, signal inventory) in a private scratch directory outside any Git worktree. On quantized local models, checkpoint Phase 1 findings (`backbone_report.md` plus deterministic payload scripts) before moving into a fresh or compacted Phase 2–5 session so `silver-cli` writes and Silver execution iterations keep small, fast context windows.

---

## 2. Safe Test-Environment Adaptation & Clean Rebuild

When a specification requires a stimulus or intermediate observation that is not yet exposed cleanly in `test_env`:

1. **Never edit `product_src` or regenerated `copiedProduct/` staging folders.** Every harness change stays in `overwrite/`, `*.sbs`, or test build configuration.
2. **Confirm user authorization** before changing project coupling scope (e.g., standalone vs coupled simulation) or runtime feature switches.
3. **Keep 4-way symbol parity exact:**
   - C global variable or `SILS_*` test hook in `overwrite/`
   - Exact matching `modify(...)` / `output(...)` entry in `*.sbs`
   - Exact matching `io_path` / `const_name` on the Silver platform
   - Exact matching signal / constant name in `steps_doc`
4. **Verify clean build and deployment:**
   - Run the project build script inside its expected shell context, copy built binaries/symbols/SBS to the runtime directory if separate, verify zero missing `.sbs` symbols against source, and sync via `silver-cli model upload` / `use` when updating the platform's bound model.

---

## 3. Shared Project Backbone (`const` / `io` / `lib`) Construction

Build the shared project layer first on `const`, `io`, and `lib` sheets using `silver-cli`:

- **`const`:** Spec thresholds, tolerances, timing bounds, and verified C `#define`/`enum` macro identifiers (`const_name`, `const_value`, `const_dataname`, concise source reference in `const_note`).
- **`io`:** Real `modify()` inputs (CAN/sensor triggers, point-cloud/signal stimuli) and real `output()` observables (mode/state diagnostics, per-stage filter counters, final decision outputs). Never invent paths from unverified C names.
- **`lib`:** Reusable setup and transition sequences (`isinit=True` cold-start initialization, sensing-enable / mode-transition `SetTrigger_*` helpers) whose `lib_stb` follows the same `input_signals` / `expected_signals` / `steps` JSON contract as `test` items.
- **Persistence & Readback:**
  ```powershell
  python -m silver_cli call items.add_pool_entry --url "$Url" --param project_id=$PID --param sheet=const --json "@const.json" --dry-run
  python -m silver_cli call items.add_pool_entry --url "$Url" --param project_id=$PID --param sheet=io --json "@io.json" --dry-run
  python -m silver_cli call items.create_item --url "$Url" --param project_id=$PID --json "@lib.json" --dry-run
  # Replace --dry-run with --confirm once reviewed, then read back:
  python -m silver_cli project context $PID --url "$Url"
  ```

---

## 4. Good vs. Anti-Pattern Native `steps_doc`

| Dimension | Valid Multi-Step SILS Procedure | Forbidden Degenerate Shell |
|---|---|---|
| Startup & State Reach | Calls shared `lib` init (`isinit=True`), verifies `Ready`, invokes mode/trigger `lib`, verifies `Active` before applying test stimulus | Skips init & wakeup (`subroutine: null`) and directly overwrites an internal state flag |
| Input Signals | Real upstream external/SILS stimuli driving the target behavior (plus explicit guard settings) | Single internal state variable forced to its cold-boot `0` |
| Expected Signals & Checks | Checks intermediate mode/stage variables alongside final requirement output | Single check `output == 0` matching cold-boot power-on memory |
| Step Separation | Separates init/setup (`前提条件の確認`), stimulus application (`トリガ入力`), and timed assertion (`結果確認`) clearly | Collapses uninitialized assign + assert into one step with `timing: "任意"` |
| Constant Grounding | Uses verified `const` names or spec/macro values (`const_dataname` / spec chapter cited) | Bare magic numbers with no spec/macro provenance, or observed values copied after failure |

---

## 5. Real Silver Execution & Failure Attribution

Run real Silver after persisting procedures (never treat `steps set` / `VERIFIED_NATIVE_WRITE` as `PASS`):

```powershell
python -m silver_cli task run $PID --test-id $TEST_ID --dry-run
python -m silver_cli task run $PID --test-id $TEST_ID --wait --confirm
python -m silver_cli task failures $PID --task $TASK_KEY
python -m silver_cli task log $PID $TASK_KEY --tail 200
python -m silver_cli task report $PID --test-id $TEST_ID --output "$Private/report.md"
```

Use a strict 3-way attribution tree when a run fails (`failed` / `FAIL` / error):

1. **Procedure / Timing Issue -> Fix `steps` / `lib` and Re-Run:** Missed initialization precondition, missing trigger step, insufficient wait (`N ms 以内`), signal/constant typo, or unit conversion bug (e.g., `mm` vs `0.1mm` scale).
2. **Test Harness / Environment Bug -> Fix `test_env`, Rebuild, Re-Run:** Missing `overwrite/` cycle propagation, first-frame initialization overwriting a static `SILS_*` latch before periodic task execution, unexported `.sbs` symbol, or stale DLL mismatch.
3. **True DUT Behavior / Spec-vs-Code Gap -> Document Honestly, Keep Oracle Fixed:** Compiled feature flag disables the tested stage, or product algorithm violates specification. Record exact `file:line`, observed vs spec-expected values, keep thresholds untouched, and report Grade A `FAIL` (or triage as `不要` if product scope explicitly excludes the feature in this build).

---

## 6. Concurrency, Collaboration & Write Safety

- **`409 COLLAB_ACTIVE`:** Structural REST endpoints (`items.add_pool_entry`, `items.create_item`, `items.delete_item`, `items.bulk_delete_items`) reject writes while an active real-time collaboration room holds the project. Stop, inform the user, and wait until the collaboration view is closed—never attempt bypasses.
- **`VERSION_CONFLICT`:** Always pass the latest readback `version` on `items.patch_item` / `case set`; never retry blindly without reading back the server item first.
- **`case set` Note:** When updating `description` and `remark` together on redundant or non-testable (`不要`) items, supply both fields cleanly in the same command so neither is cleared.
- **Grade Labels in Final Reports:** Always distinguish **Grade A** (`PASS`/`FAIL` from real Silver run with `task_key`), **Grade B** (`steps` saved/readback or harness rebuilt without full case run, `live_case_run=False`), and **Grade C** (offline analysis/draft only).
