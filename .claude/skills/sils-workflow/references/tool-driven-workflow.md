# Tool-Driven SILS Playbook (Pi + Company-Local Qwen)

This reference provides concrete operational checklists for the [SILS Workflow Skill](../SKILL.md) and complements [Silver Step & Library Patterns](silver-step-patterns.md) when Pi runs with tools enabled (`read`, `grep`, `find`, `ls`, `bash`, `edit`, `write`, `silver-cli`) against local or platform-synced repositories and real Synopsys Silver.

---

## 0. Workspace Acquisition (Local Code First & Platform Source Sync)

Choose the workspace source explicitly before starting Phase 0:

### Mode A: Local Codebase First (Default When Repository Exists on Workstation)
1. Identify local paths cleanly:
   - `product_src`: read-only product C/C++ tree (plus generated build-staging copies such as `copiedProduct/`).
   - `test_env`: editable SILS harness (`overwrite/`, `*.sbs`, build scripts, stub drivers).
   - `specifications`: read-only design documents, CAN/communication tables, and requirement lists.
2. Create an isolated scratch directory outside Git and the target checkout (`.../scratch/`) for `project_map.md`, `triage_plan.json`, `wave_ledger.json`, and temporary `silver-cli` JSON payloads.

### Mode B: Platform Source Sync (`silver-cli source`, Distributed / Uploaded Workspaces)
When the codebase and test environment live on the Silver platform (`源码与环境` tab):

```powershell
# 1. Inspect available active source snapshots (product_src, test_env, specifications, workspace)
python -m silver_cli source list $PID --url "$Url"
# 2. Pull verified snapshots (checks SHA-256) into local workspace & inspect .silver-workspace.json
python -m silver_cli source pull $PID --dest "$WsDir" --url "$Url"
# Optional remote search/read before or without full pull:
python -m silver_cli source search $PID $SOURCE_ID --q "SYMBOL" --glob "*.c" --url "$Url"
python -m silver_cli source read $PID $SOURCE_ID --path "overwrite/hook.c" --start-line 1 --end-line 120 --url "$Url"
```

After editing `$WsDir/test_env`, rebuilding, verifying 4-way symbol parity, and uploading the updated Silver model (`model upload` + `model use`), persist the updated harness back to the platform cleanly:

```powershell
python -m silver_cli source upload $PID --kind test_env --dir "$WsDir/test_env" --version "$Ver" --note "$Note" --dry-run --url "$Url"
python -m silver_cli source upload $PID --kind test_env --dir "$WsDir/test_env" --version "$Ver" --note "$Note" --confirm --url "$Url"
```

Respect `.silver-workspace.json`: never modify `editable: false` directories (`product_src`, `specifications`).

---

## 1. Phase 0–1 Checklist: Whole-Project Reconnaissance & Triage (`triage_plan.json`)

1. **Inspect platform state first (read-only):**
   - `python -m silver_cli project show PID --url "$Url"`
   - `python -m silver_cli project context PID --url "$Url"` (existing `const`, `io`, `lib`)
   - `python -m silver_cli model list PID --url "$Url"` (active bound `.sil` / `.dll` / `.sbs`)
   - `python -m silver_cli source list PID --url "$Url"` (if platform source bundles exist)
   - `python -m silver_cli case list PID --url "$Url"` and `python -m silver_cli task list PID --url "$Url"`
2. **Map the whole architecture before editing or writing steps:**
   - Locate entry-point scheduler, periodic task cadences (`10ms`, `200ms`, etc.), and initialization sequences.
   - Read compile switches and global calibration/feature-flag structs (such as `PARA.*`) to verify which pipeline stages actually run in the bound build.
   - Inspect `test_env` (`*.sbs` `modify()` / `output()` declarations, `overwrite/*.c`, build scripts) vs `product_src` (algorithm implementation).
   - Trace the real runtime chain end-to-end: power-up / ADC init -> state transitions / CAN triggers -> active execution gate -> SILS stimulus hooks -> pipeline stage counters -> final output.
3. **Classify ALL project test cases into 4 explicit triage buckets:**
   Write `scratch/project_map.md` and `scratch/triage_plan.json` covering every `test_id` from `case list`:
   - `ready_now`: testable directly with current `*.sbs` / `overwrite/` and active build switches.
   - `needs_test_env`: requires authorized `test_env` adaptation (`overwrite/` hook / `*.sbs` signal export + rebuild + `model upload`), naming exact missing symbols.
   - `duplicate`: exact duplicate of another canonical test objective (`ID;;<canonical_id>`), citing why runtime trigger and assertion match.
   - `out_of_scope`: non-SILS naming/convention rule, hardware-physical-only geometry, or compile/calibration disabled feature (`不要`), citing exact `file:line` and spec chapter.
4. On quantized local models, **stop Wave 0–1 cleanly after writing `scratch/project_map.md`, `scratch/triage_plan.json`, and `scratch/backbone_report.md`**, then proceed in fresh or compacted wave sessions so long context never stalls execution.

---

## 2. Safe Test-Environment Adaptation & Clean Rebuild

When `triage_plan.json` identifies `needs_test_env` cases whose specification requires a stimulus or intermediate observation not yet exposed in `test_env`:

1. **Never edit `product_src` or regenerated `copiedProduct/` staging folders.** Every harness change stays in `overwrite/`, `*.sbs`, or test build configuration.
2. **Confirm user authorization** before modifying files under `test_env`, altering project coupling scope (e.g., standalone vs coupled simulation), or changing runtime feature switches (`PARA.*`).
3. **Keep 4-way symbol parity exact:**
   - C global variable or `SILS_*` test hook in `overwrite/`
   - Exact matching `modify(...)` / `output(...)` entry in `*.sbs`
   - Exact matching `io_path` / `const_name` on the Silver platform
   - Exact matching signal / constant name in `steps_doc`
4. **Verify clean build and deployment:**
   - Run the project build script inside its expected shell context, copy built `.dll`/`.pdb`/`.sbs` artifacts to the runtime directory if separate, verify zero missing `.sbs` symbols against source, sync the model (`silver-cli model upload` / `use`), and upload the revised `test_env` snapshot (`silver-cli source upload --kind test_env` when using Mode B).

---

## 3. Shared Project Backbone (`const` / `io` / `lib`) Construction

Build the shared project layer first on `const`, `io`, and `lib` sheets using `silver-cli` (following [Silver Step Patterns](silver-step-patterns.md)):

- **`const`:** Spec thresholds, tolerances, timing bounds, and verified C `#define`/`enum` macro identifiers (`const_name`, `const_value`, `const_dataname`, concise source reference in `const_note`).
- **`io`:** Real `modify()` inputs (CAN/sensor triggers, point-cloud/signal stimuli) and real `output()` observables (mode/state diagnostics, per-stage filter counters, final decision outputs). Never invent paths from unverified C names.
- **`lib`:** Reusable setup and transition sequences (`isinit=True` cold-start initialization, sensing-enable / mode-transition helpers, and parameterized stimulus/fault helpers) whose `lib_stb` follows the same `input_signals` / `expected_signals` / `steps` JSON contract as `test` items.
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
| Startup & State Reach | Calls shared `lib` init (`isinit=True`), verifies readiness, invokes mode/trigger `lib`, verifies active state before applying test stimulus | Skips init & wakeup (`subroutine: null`) and directly overwrites an internal state flag |
| Input Signals | Real upstream external/SILS stimuli driving the target behavior (plus explicit guard settings) | Single internal state variable forced to its cold-boot `0` |
| Expected Signals & Checks | Checks intermediate mode/stage variables alongside final requirement output | Single check `output == 0` matching cold-boot power-on memory |
| Step Separation | Separates init/setup (`前提条件の確認`), stimulus application (`トリガ入力`), and timed assertion (`結果確認`) clearly | Collapses uninitialized assign + assert into one step with `timing: "任意"` |
| Constant Grounding | Uses verified `const` names or spec/macro values (`const_dataname` / spec chapter cited) | Bare magic numbers with no spec/macro provenance, or observed values copied after failure |

---

## 5. Wave-Based Multi-Case Execution & Iteration

Scale across an entire project without blowing up quantized local-model context:

1. **Wave size:** Execute **3–5 related cases per session** (grouped by shared pipeline feature or prerequisite) inside a fresh Pi session reading `scratch/project_map.md`, `scratch/triage_plan.json`, and fresh `silver-cli project context PID`.
2. **Extend backbone incrementally:** Add only missing `const`/`io`/`lib` entries cleanly (`--dry-run` -> `--confirm` -> readback) before patching the wave's `test` cases.
3. **Batch author, readback, and run:**
   ```powershell
   python -m silver_cli steps set $PID --test-id $TEST_ID --json "@steps.json" --confirm
   python -m silver_cli case show $PID $TEST_ID --context
   python -m silver_cli task run $PID --test-id $CASE_1 --test-id $CASE_2 --test-id $CASE_3 --dry-run
   python -m silver_cli task run $PID --test-id $CASE_1 --test-id $CASE_2 --test-id $CASE_3 --wait --confirm
   ```
4. **3-way failure attribution & bounded retry loop (up to 3 fix iterations per failing case):**
   ```powershell
   python -m silver_cli task failures $PID --task $TASK_KEY
   python -m silver_cli task log $PID $TASK_KEY --tail 200
   python -m silver_cli task report $PID --test-id $TEST_ID --output "$Private/report.md"
   ```
   - **Procedure / Timing Issue -> Fix `steps` / `lib` and Re-Run:** Missed initialization precondition, missing trigger step, insufficient hold/wait (`N ms 以内` vs `N s 維持`), signal/constant typo, or unit conversion bug (e.g., `mm` vs `0.1mm`).
   - **Test Harness / Environment Bug -> Stop & Check Scope -> Fix `test_env`, Rebuild, Re-Run:** Missing `overwrite/` cycle propagation, init overwriting a static latch, unexported `.sbs` symbol, or stale DLL mismatch.
   - **True DUT Behavior / Spec-vs-Code Gap -> Document Honestly, Keep Oracle Fixed:** Compiled feature flag disables the tested stage, or product algorithm violates specification. Record exact `file:line`, observed vs spec-expected values, keep thresholds untouched, and report Grade A `FAIL` (or triage as `不要` if product scope explicitly excludes the feature in this build).
5. **Update wave ledger (`scratch/wave_ledger.json`):** Record `test_id`, `item_id`, `version`, `task_key`, `verdict`, `grade`, and `evidence_note` after every wave so the next session never redoes completed work.

---

## 6. Concurrency, Collaboration & Write Safety

- **`409 COLLAB_ACTIVE`:** Structural REST endpoints (`items.add_pool_entry`, `items.create_item`, `items.delete_item`, `items.bulk_delete_items`) reject writes while an active real-time collaboration room holds the project. Stop, inform the user, and wait until the collaboration view is closed—never attempt bypasses.
- **`VERSION_CONFLICT`:** Always pass the latest readback `version` on `items.patch_item` / `case set`; never retry blindly without reading back the server item first.
- **`case set` Note:** When updating `description` and `remark` together on redundant or non-testable (`不要`) items, supply both fields cleanly in the same command so neither is cleared.
- **Grade Labels in Final Reports:** Always distinguish **Grade A** (`PASS`/`FAIL` from real Silver run with `task_key`), **Grade B** (`steps` saved/readback or harness rebuilt without full case run, `live_case_run=False`), and **Grade C** (offline analysis/draft only).
