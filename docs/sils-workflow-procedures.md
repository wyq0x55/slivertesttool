# SILS Stage 3: draft Japanese procedures

For new platform handoffs use [semantic analysis and required SBS bindings](sils-surface-analysis.md), then [native steps via silver-cli](sils-native-procedures.md). This page covers the compatible review-only design format; its files are not a native write.

## Generate one procedure with Pi + local Qwen

The `build` command below is deterministic: it **does not call a language model**. For a Qwen-authored draft use `local_procedure pack`, your authorized local Pi runner, then `local_procedure check`. Work from the source checkout. Use new private directories outside Git and the source tree. No application token is needed by these tools. No matrix, ID, editor, or platform record is changed.

**1. Pack one objective on the authorized computer.** The normal input is the exact checked Stage 1 + Stage 2 pair, a current source root, and independently obtained evidence for the current Silver project/model. The helper reopens only the specified source ranges by relative path and complete file hash. Checked mappings, candidate anchors and design quotations remain distinct. It does not traverse the build tree to look for code, guess a missing path, or send the code anywhere.

```powershell
python -m sils_workflow.local_procedure pack --objectives checked.json --matrix matrix.json --objective obj:P7 --code-root "$Build" --current-bench bench.json --out "$Private/packet"
```

The current bench attestation is a local **operator input**, never returned by the model. Obtain project/model membership and runtime evidence through an authorized read-only mechanism. Preserve independently observed evidence references. The input is a JSON object with:

- `schema: "sils-workflow.current-bench/1"`, `project_id`, `matrix_sha256`, `code_revision`, `source_scope_sha256`, `model: {id, version, sha256}`, `capabilities_sha256`, all matching the selected Stage 2 snapshot.
- `observed_at` (ISO with UTC offset), `project_binding_ref` and `runtime_scope_ref` identify the actual observation. A digest or an assumed “same” build, without that observation, does not verify a live project. These are local attestations, not signatures or permanent claims about a later bench. Re-observe them after changes.
- If unavailable, **omit** `--current-bench`, even when an old matrix says TESTABLE: the draft then records the upstream classification but reports NEEDS_EVIDENCE for the current bench. A mismatched attestation, changed source file, or out-of-root anchor is rejected. An unbound project is not an exclusion.

Alternatively, for project rows without a canonical Stage 1/2 pair, preserve the existing ID and produce a **non-executable design procedure plus an evidence checklist**:

```powershell
python -m sils_workflow.local_procedure pack --unverified-row row.json --code-root "$Build" --out "$Private/packet"
```

`row.json` has `project_id`, `objective_id`, `purpose_ja`, `claims` (array of `{field,ref,quote}`), `code_refs` (array of `{path,line_start,line_end,sha256}`, optional `symbol`), optional string `test_id` and optional uppercase `reason_codes`. Use empty arrays instead of guessing. The original test ID stays a string, including leading zeros; a matrix trace key is **not** converted into a platform test ID. Source refs are relative to the supplied root; code is tagged as a candidate. This mode **always** caps runtime feasibility at NEEDS_EVIDENCE, including when every source quote matches. It still renders numbered design suggestions using the known stimulus and an independent design expectation. Missing values, signal paths or expectations remain explicit, not reasons to discard the whole draft. Do not fabricate a model file to force the normal path. Packets are bounded (24,000 JSON characters, 32 anchors, 80 lines each). If too large, deliberately choose a smaller relevant set of candidate excerpts; never silently truncate a claim or obligation.

**2. Generate with Pi, not an assistant or offline script.** `prompt.txt` contains the Skill bytes, response protocol and one private packet. Send that entire file without surrounding project context. For example, from a private empty working directory with the installed Pi 1.8 CLI:

```powershell
$PromptFile = (Resolve-Path "$Private/packet/prompt.txt").Path
pi --agent-dir "$IsolatedCompanyPiDir" --provider local-qwen --model qwen3.8-flash-next-iq3_s --thinking high --offline --no-tools --no-mcp --no-extensions --no-skills --no-prompt-templates --no-context-files --no-approve --no-session -p "@$PromptFile" 2> "$Private/pi.stderr" | Out-File -Encoding utf8 "$Private/reply.json"
```

**Do not run the illustrative call in an assistant-captured console.** A private runner captures only the final JSON into `reply.json` and does not display private text or send it to another model. Disable automatic provider retries/fallbacks, remote logging, ambient agents and tool access. The explicit Skill is embedded in the prompt, so discovery is disabled. `--offline` suppresses startup discovery; it does *not* restrict the final inference host. Before any project content, verify the company-only final host (no cloud forwarding), actual responding model, on-wire high effort, and zero tool definitions/calls using synthetic content and an independent local transport observer. The company route may return the exact model ID or its specifically approved `-0212` instance. Other backends, unverified routes, timeouts, tool calls, errors, or truncated replies are not successful generations. Do not substitute another model. Allow at most one bounded retry of an invalid reply; never repair it by hand. Save raw replies/receipts only in a private location on the same computer.

**3. Check the choices, without publishing.** The normal v2 protocol asks Qwen to choose the test inputs, values, observation signals and independent specification criteria. **Do not ask the operator to supply individual operands or a parameter plan.** Inputs may use a supported explicitly specified scalar, an enumerated state, or a model-selected integer in a cited range. For example, an operator need not preselect a value when the source says `冷却温度は -5 ～ 5 °C の整数とする。`. Different choices in range yield independent cases; the checker does not pick a value, silently choose one case, or claim boundary coverage. For an unparsed Japanese scenario Qwen can retain the full cited condition **as a qualitative condition**, not present it as a numeric setting. Missing slots stay null. The supported scalar profile is deliberately limited; a full cited expected clause can preserve a qualitative, compound or temporal criterion without inventing an exact output from the implementation.

Each case has separate input-write and output-read evidence. A citation or source match does not prove either runtime operation. Only a complete, current mapping and an independently supported scalar schedule can produce concrete SET/CHECK steps. Even then these are review-only, not Silver steps or a PASS. When unbound, a numbered **design-only** procedure can still say what input condition to create, what to observe, what independent design result to compare, and which slots are unknown. An explicit objective-wide current exclusion deliberately emits no cases. A blocked runtime status is not the absence of design work. Multiple model-selected variants retain their own timings and steps under `cases`; they are not concatenated into a spurious single run. Old explicit-operand receipts can still be checked against their original Skill bytes.

```powershell
python -m sils_workflow.local_procedure check --packet "$Private/packet/packet.json" --reply "$Private/reply.json" --out "$Private/review"
```

Read `review-ja.txt` and `review.json` privately. Checklists are not executable sequences. A verified reference means the selected location exists; a model's claim that it implements an objective still needs review. The code anchor on a step remains **objective-scoped**, not independent proof of a specific signal or oracle. A successful checker exit alone means **shape and grounding**, not that Qwen ran. For optional attribution add `--prompt "$PromptFile" --receipt "$Private/wire.json"`. Use a receipt obtained independently from the local transport, never one authored by the LLM. The checker matches:

- `schema: "sils-workflow.local-pi-receipt/1"`, `runner: "pi"`, `provider: "local-qwen"`, `requested_model`, actual `response_model`, `thinking: "high"`, `http_status: 200`, `tool_definitions: 0`, `tool_calls: 0`, `local_route_verified: true`.
- `packet_id`, SHA-256 of exact sent prompt file bytes (`prompt_sha256`), canonical JSON digest of the parsed final reply (`reply_sha256`, via `sils_workflow.evidence.digest`), actual `response_id`, and time-zoned `observed_at`. No keys, endpoints, raw traffic or reasoning content go into this receipt.
- A matching independent operator receipt is labelled `MATCHED_OPERATOR_WIRE_RECEIPT` (not a cryptographic identity proof); absent one the explicit label is `NOT_VERIFIED_BY_OFFLINE_CHECK`. Supplying a bad or unrelated receipt rejects the result.

When the canonical pair and a matched wire receipt are available, add `--stage3-objectives checked.json --stage3-matrix matrix.json` to `check` to also emit a selected, non-runnable `procedures.json` for the existing Stage 4 tools. Only a single locally generated and checked case is handed off; no gap is filled and additional cases are never silently dropped. The unverified-row path cannot export it. Stage 4 still needs a separate formal procedure, human review and actual run evidence.

## Offline evidence/parameter checker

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
