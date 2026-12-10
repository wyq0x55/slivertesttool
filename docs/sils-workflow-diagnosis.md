# SILS stage 4: investigate a failed case without changing it

Run from the SilverTool source checkout. The standard-library CLI reads **local files only**. It does not contact Silver, use a token, approve a finding, edit a case, run a test, or deploy. Write outputs to a new private path outside Git. Do not commit actual project evidence.

## Start with what the platform actually has

For an already-authorized local JSON export made with `silver-cli task report ... --output report.json`, identify one **task**, not just a test name:

```powershell
python -m sils_workflow.diagnosis inspect-report --report report.json --task-id T000001 --out first-look.json
```

The adapter reads the native file's `cases[].latest_run`, selects the exact task and case, and exposes its verdict and structured failed checks. A later case edit, a display model/version, a step's close time, or the failure message is not an immutable execution record. In particular, this export has no complete attempt/model-file/code/formal-plan identity or effective-input readback. The adapter **always** reports `NEEDS_EVIDENCE`. It does not infer what ran from the current editor, combine separate cases, diagnose by log keywords, or simulate missing measurements.

## Compare a pinned failed attempt

1. Obtain the stage-3 `procedures.json` for the failed objective. A `REVIEWABLE_DRAFT` is not an approved executable case. An engineer independently checks the intent against the cited design, confirms the model's signal meanings and units, and identifies the formal case revision and immutable plan snapshot bound to the run.
2. Normalize that **actual frozen formal snapshot**, not the candidate from stage 3, as `{"formal_steps":[...]}` with the scalar operations described below. Do not silently omit tolerances, recurrences, branches, wait windows or a subroutine; if the case cannot be expressed exactly in this subset, do not use this classifier.
3. Create templates. This calculates the known identity and formal-plan digest; actual runtime pins, approvals, audit receipt reference and trace are deliberately **not** filled.

```powershell
python -m sils_workflow.diagnosis prepare --procedures procedures.json --objective-id obj:P1 --formal-steps actual-approved.json --out analysis-inputs
```

4. Make private copies of the two templates. On the binding side, fill the fixed project/document, code revision and source-scope SHA, model ID/version/member-manifest SHA, matrix SHA and both objective/procedure IDs and digests from the recorded review. Supply **run ID, attempt ID, test ID, formal case ID and formal revision**, the independent design review reference (`intent_review_ref`), frozen approval/snapshot reference (`formal_snapshot_ref`), and independently registered attempt receipt reference and digest (`receipt_registration_ref`, `receipt_sha256`). The latter is SHA-256 of canonical UTF-8 JSON of the **whole normalized receipt** (sorted keys, compact separators, literal Unicode, no NaN), from an independent retained audit manifest. Do not “fix” a mismatch by hashing new data into an old binding.
5. Fill the receipt independently from an authorized, immutable execution capture. Reproduce the exact same pin fields **from that run's records, not by copying the template**. `formal_steps_sha256` is the canonical digest of the ordered normalized list (not a digest of mutable current case steps). `run_receipt_ref` names the capture; `run_context_ref` names independent confirmation of the loaded configuration, units, reset/preconditions, clock origin, and instrumentation for this attempt. A CLI cannot attest to a human's identity, authenticate an operator's local files, or prove evidence links are genuine. If records cannot supply these facts or the independent audit registration, stop at `inspect-report` or `NEEDS_EVIDENCE`; do not have a model invent a receipt.

```powershell
python -m sils_workflow.diagnosis analyze --procedures procedures.json --binding verified-binding.json --receipt registered-attempt.json --out diagnosis.json
```

The CLI rejects invalid shapes/unsupported numeric data; with valid but conflicting evidence it returns a review report rather than forcing a diagnosis. It never overwrites existing outputs. Internally it checks the whole stage-3 bundle and row digests, compares project/artefact/run identities, and recomputes the independently registered receipt and formal-plan digests. Hashes detect content drift; **they are not signatures**. The normalized format is a contract for a trusted site collector/reviewer, not a claim that today's server already exports every field.

### Normalized scope and evidence

A formal step has exactly `index, operation, path, comparison, value, unit, at_ms`. Indexes start at 1; times are distinct, increasing, absolute simulation milliseconds. `value` and `at_ms` are finite decimal **strings**, not floats or expressions. `SET` uses a null comparison. `CHECK` accepts `EQ/NE/LT/LE/GT/GE` only. Preserve the exact signal and units (`1` means dimensionless); no automatic unit conversions or tolerance guessing. Example:

```json
{"index":2,"operation":"CHECK","path":"demo.Out","comparison":"GE","value":"2","unit":"V","at_ms":"10"}
```

For a failed numeric assertion set receipt `status:"FAILED"`. Supply the complete contiguous sequence from the first step through the **first failed assertion inclusive** in `observations`. Each record carries `index,operation,path,unit,at_ms,observed,kind,outcome,evidence_ref`. `effective_write_readback/OK` proves a SET was effective, not just requested; `observed_sample/OK|FAIL` supplies the actual value at the stated sampling time, not the time the log line was closed. Example:

```json
{"index":2,"operation":"CHECK","path":"demo.Out","unit":"V","at_ms":"10","observed":"1.5",
 "kind":"observed_sample","outcome":"FAIL","evidence_ref":"attempt-trace#sample-2"}
```

For a verified startup abort use `status:"ABORTED"`, `observations:[]`, and a `startup_blocker` with **all** of: `kind:"runner_terminated_before_start"`, `phase:"BEFORE_EXECUTION"`, a normalized code (`MODEL_ARTIFACT_UNAVAILABLE`, `RUNNER_UNAVAILABLE`, or `BLOCKING_LICENSE_DENIAL`), `terminated_attempt:true`, and immutable event `evidence_ref`. Normalize only an actual attempt-ending transition from the runner evidence, not an INFO line. A late disconnect, optional licence feature warning, or generic stderr alone is insufficient.

| Result | Required evidence / interpretation |
|---|---|
| `PROCEDURE_CANDIDATE` | Prior executed steps matched intent and their facts; the same signal/sample/time/units pass the independently reviewed design assertion but fail the frozen formal threshold/comparator. Check that procedure revision first. |
| `CODE_CANDIDATE` | A verified design stimulus was effective and the comparable measured output failed the same formal and reviewed design assertion. Checked runtime context and code anchor are present. Investigate the anchored implementation/model; this does **not** prove a software defect. |
| `ENVIRONMENT_CANDIDATE` | An independently bound structured abort prevented execution from starting. Investigate the reported blocker before attributing a model behavior. |
| `NEEDS_EVIDENCE` | Unmatched/stale identity, missing attestations, unsupported causal signature, a failed guard, contradictory observation and verdict, or multiple plausible explanations. A passing run is not a failure to diagnose. |

**Repeatable cross-stage example:** `python -m pytest -q tests/test_sils_workflow_chain.py` builds a fictional Japanese DOCX, goes through the real stage 1, 2, 3 and 4 CLIs, and verifies that an incorrectly raised formal threshold points to the procedure, while a mismatched attempt never does. No real model, customer data, network, or runner is used.
