---
name: sils-failure-triage
description: Investigate Silver SILS failures by reading task logs and jdgrslt, tracing signal flow in source code and test_env, distinguishing procedure/timing vs harness vs DUT defects, and driving bounded fixes or structured diagnosis. Use after a failed run or to compare a frozen run with a procedure draft.
---

# SILS Failure Triage & Root-Cause Attribution

## Primary Mode: Tool-Enabled 3-Way Attribution & Bounded Iterative Repair

When investigating real Silver runs executed via Pi + `silver-cli` (follow [sils-workflow](../sils-workflow/SKILL.md) Phase 5):

1. **Collect complete runtime evidence:** Run `silver-cli task failures PID --task TID`, `silver-cli task log PID TID --tail 200`, and `silver-cli task show PID TID`. Distinguish real verdicts from incomplete evidence (`UNKNOWN` on timeout/crash/missing final verdict is **NOT** `PASS`).
2. **Trace exact failure step in code and `*.sbs`:** Check deployed `.sbs` (`modify()`/`output()`), `overwrite/` adapters, periodic task execution order, calibration switches (`PARA.*`), and scale factors against specs.
3. **Apply the strict 3-way attribution & action rule (up to 3 fix iterations per case):**
   - **Procedure / Timing Bug:** Wrong init order, missing wakeup trigger, unit scale error, `以内` vs `維持` timing bug, or buffer window shorter than algorithm frame depth -> fix `steps_doc` / `lib` args via `silver-cli` and re-run `task run --wait`.
   - **`test_env` Harness Bug:** Unexported `.sbs` variable, `overwrite/` cycle overwrite or first-frame init clearing a `SILS_*` latch, or stale DLL -> pause/confirm `test_env` scope, fix harness, rebuild + `model upload` (`source upload --kind test_env` if synced), and re-run.
   - **True DUT Defect or Spec-vs-Code Gap:** Never relax specification thresholds or match failed actual outputs. Document exact `file:line`, spec clause, expected vs observed values, and report **Grade A `FAIL`** (or mark `不要` if disabled by build scope after user confirmation).

---

## Optional Offline Structured Diagnosis CLI Mode

When asked specifically to perform offline inspection or compare a frozen run against a stage-3 draft (`python -m sils_workflow.diagnosis`):

1. If only a native JSON `silver-cli task report --output ...` is available, use `python -m sils_workflow.diagnosis inspect-report --help` and select the exact task. Deliver the failing checks and what is missing; do not silently reuse the current editor's steps or label a cause.
2. If an independently reviewed objective and the frozen official plan exist, use `prepare` to link the stage-3 row and create blank receipt/binding templates. Never fill missing runtime observations, approvals, registration, units, time or source/model identity with guesses.
3. With an independently registered matching receipt, run `analyze`. Report the first comparable failed check or proven pre-start abort, the relevant evidence references, the classifier's reason and the next review. Keep code/procedure/environment candidates separate from confirmed causes; treat `NEEDS_EVIDENCE` as a valid result.
4. In this offline CLI helper mode, do not run Silver, edit official steps, alter code, open evidence links or send local project files elsewhere. See the [input and trust contract](../../../docs/sils-workflow-diagnosis.md).
