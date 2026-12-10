# SILS Stage 3: draft Japanese procedures

Run this pilot from the SilverTool source checkout using Python 3.10+ (stdlib only). Use local private directories outside Git. It reads an **exact pair**: the original checked objectives used by Stage 2 and the resulting JSON matrix. A DOCX hash alone is not enough: two reviews of the same DOCX can annotate an objective differently.

```powershell
python -m sils_workflow.procedures build --objectives checked.json --matrix matrix-A/matrix.json --out procedures-A
```

Open **`procedures-ja.txt`** for a Japanese review sheet; **`procedures.json`** is the evidence-carrying handoff. For every selected objective:

| Status | What is present | What to do |
| --- | --- | --- |
| `BLOCKED` | Original reason codes, status, source refs and any known code anchors. No instructions or concrete steps. | Resolve the upstream gap or retain the documented exclusion. |
| `NEEDS_PARAMETERS` | One Japanese planning prompt per mapped claim/signal, with the exact quote and cited code/signal evidence. No concrete steps. | Review scalar values, units, comparisons and absolute sample times. Keep unresolved requirements open. |
| `REVIEWABLE_DRAFT` | Ordered, source- or reviewer-grounded SET/CHECK candidates, with exact values/units/times and per-step evidence. | Compare against the requirement and bench conditions. This is not formal approval or a Silver run. |

Stage 3 checks matrix integrity, document identity, the exact set and digests of checked rows, the model manifest digest and the positive evidence of every TESTABLE row. Code references remain identified by source version, file, line range, symbol and file digest. It uses **confirmed** refs, never lexical candidates or the implementation itself as the test oracle. The program consumes the preceding stage's source/model attestations, not the live code/model at today's HEAD. A SHA detects stale content; it is not a signature. Keep the checked report, matrix and inputs from your authorized review process.

## Where concrete values come from

In the restricted automatic profile, **each complete original citation** must specify the exact verified signal path, absolute time in ms, a decimal value, an explicit unit and one supported operation. For example, two **distinct** fictional citations could read:

```text
時刻 0 ms に demo.In を 1 V に設定する。
時刻 10 ms に demo.Out が 2 V 以上であること。
```

These produce a proposed SET of 1 V at 0 ms and a CHECK of at least 2 V at 10 ms. Supported comparisons are equality, inequality and explicit scalar bounds. Negation, ranges, compound/multiline clauses, relative times, descriptive aliases, guards and implicit units are **not** semantically guessed. A lack of a precondition is not a license to assume a reset value. Units are not converted; `1` is an explicitly dimensionless unit. The pilot requires distinct, nonnegative, increasing absolute times, and a grounded stimulus preceding the expected output. It does not synthesize delay, settling time, tolerance or flush cycles.

For nonliteral but scalar cases, the CLI creates **`parameters.template.json`** with the exact matrix and objective pins. Copy it privately. Each mapping index corresponds to a cited instruction in `procedures.json`. Complete `value`, `unit`, `at_ms`, `parameter_evidence_ref` and `timing_evidence_ref` from the checked specification, approved interface metadata or documented test setup; never derive the expected output from the current implementation. Numeric parameters are **strings**, not floating-point JSON numbers. Use a CHECK comparison (`EQ`, `NE`, `LT`, `LE`, `GT`, `GE`); leave comparison null for SET. Repeat mappings where warranted and order them by time, covering every mapped stimulus, observation and guard. No nulls are filled by default.

Only a human who has reviewed the entire row, timing origin, signal values/units, hardware constraints, and the sufficiency of a scalar point schedule should supply `review_evidence_ref` and change `reviewed` to true. This is review of the supplemental **parameters**, not approval of the procedure. For continuous windows, compound temporal logic, unsupported units, aliases with unknown meaning or insufficient evidence, leave the plan unreviewed and keep the row as a draft. A reviewed plan cannot contradict a complete recognized source literal. Free-form items are human attestations: this local tool does not open their cited external receipts or certify their contents.

```powershell
python -m sils_workflow.procedures build --objectives checked.json --matrix matrix-A/matrix.json --plan reviewed-parameters.json --out procedures-A2
```

## Incremental changes and execution boundary

After a design, source or model change, rebuild Stage 2. Supply the current `new_id` entries from the verified matrix diff that need new drafts:

```powershell
python -m sils_workflow.procedures build --objectives checked-B.json --matrix matrix-B/matrix.json --objective obj:P7 --objective obj:P12 --out procedures-B-changed
```

A selected output is a **partial** snapshot. It does not delete retired items, copy old approvals or reuse an old parameter file against a new matrix. Keep previous snapshots immutable. Rebuilding the same row against unchanged inputs gives the same `procedure_sha256` regardless of selection. The digest binds the complete row (without its digest) and its project, document SHA, source revision/scope and model identity; the enclosing integrity hash binds the full artifact and exact upstream matrix. Any actual execution receipt must also identify the independently reviewed procedure that was run and the particular run/attempt.

No platform token, form submission, API import, test startup, DB write or automatic approval occurs. This draft schema intentionally is **not** a platform editor `steps_doc`: its absolute times, engineering units, comparisons and source receipt bindings have no proven lossless direct mapping to that schema. Do not upload it as executable steps. The real platform review/approval process remains authoritative.
