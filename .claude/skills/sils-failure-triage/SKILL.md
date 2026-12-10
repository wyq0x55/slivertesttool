---
name: sils-failure-triage
description: Inspect a Silver SILS failed case or compare a frozen run with a stage-3 procedure draft to distinguish code, procedure, environment and insufficient-evidence candidates. Use after a run, not to generate, approve, modify, or rerun one.
---

# SILS failure triage

Use the offline Python CLI from the SilverTool source checkout. A failing judge proves neither a code defect nor a wrong hand-written procedure.

1. If only a native JSON `silver-cli task report --output ...` is available, use `python -m sils_workflow.diagnosis inspect-report --help` and select the exact task. Deliver the failing checks and what is missing; do not silently reuse the current editor's steps or label a cause.
2. If an independently reviewed objective and the frozen official plan exist, use `prepare` to link the stage-3 row and create blank receipt/binding templates. Never fill missing runtime observations, approvals, registration, units, time or source/model identity with guesses.
3. With an independently registered matching receipt, run `analyze`. Report the first comparable failed check or proven pre-start abort, the relevant evidence references, the classifier's reason and the next review. Keep code/procedure/environment candidates separate from confirmed causes; treat `NEEDS_EVIDENCE` as a valid result.
4. Do not run Silver, edit official steps, alter code, open evidence links or send local project files elsewhere. See the [input and trust contract](../../../docs/sils-workflow-diagnosis.md).
