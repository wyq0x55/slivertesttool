# SILS: derive intent with an empty SBS, then prove each model boundary

A design objective can be well understood before any Silver input can be written. These commands run locally and never change a platform row, apply SBS, bind a model or start Silver. Do not substitute their files for a requested native procedure. Write native steps only through the [separate, authorized CLI handoff](sils-native-procedures.md).

## Generate one semantic case and its binding requirements

Start with the checked, per-objective Japanese design packet produced by [local_procedure pack](sils-workflow-procedures.md). Use only the authorized private working directory on the engineering computer, outside Git. Use the referenced source files there; never send source, reference project rows or model responses to an external model.

```powershell
python -m sils_workflow.native_surface pack --design "$Job/design/packet.json" --out "$Job/surface"
# Send the exact surface/prompt.txt to the designated, company-local Pi + Qwen high route only.
# Capture its final response and independent operator wire receipt; the helper never calls a model.
python -m sils_workflow.native_surface check --packet "$Job/surface/packet.json" --prompt "$Job/surface/prompt.txt" --reply "$Job/response.json" --receipt "$Job/wire.json" --out "$Job/surface-checked"
```

- **semantic.json** records the external stimulus(es), cited design or source point, chosen input values, rising/falling state when documented, selected independent design criterion including all its guards, and timing and reference event. Its structured predicate is optional: a requirement not covered by the bounded grammar stays a complete Japanese clause, not a fabricated numeric check. A source-only design with no oracle stays partial. The requirement, not an implementation result, establishes expected behavior. A source candidate is not proof that a variable is an external input.
- **binding-needs.json** has a separate injection or observation requirement for every operation. It distinguishes unresolved scope, internal proxy, known C symbol only, engineering export, proposed SBS text and currently demonstrated input-write/output-read. A symbol appearing in the same C window as a CAN service is not necessarily where that bus message enters. Writing decoded data bypasses a test of bus decoding. One model read does not demonstrate a write.
- **No values from the reference project are needed.** A caller does not supply individual operands. The local model selects them from what the requirement supports. The bounded checker recognizes some Japanese scalar ranges, explicit values, enums and affirmative compound operations, including dimensionless integer choices and explicitly ordered digital edges. It does not turn negative, alternative or conditional wording into unconditional assignments. One guard mentioning two already-described actions is not a third and fourth action. Missing numeric evidence does not erase the scenario.
- **Do not confuse clocks.** A deadline (“within”), exact sample, sustained hold and consecutive frames are not interchangeable. Keep frame count as frames unless a matched schedule proves conversion. The two artifacts contain no assertion that Silver was run or that a test passed.

## Optional independent engineering evidence

Use `--interface-root ROOT --interface-manifest FILE` for read-only, hash/range-pinned engineering material. The manifest has the same **sils-workflow.native-interface-evidence/1** shape as [native capture](sils-native-procedures.md). With a matching preliminary `--native-packet FILE`, use its numeric target project ID in the manifest; otherwise use the design packet project identity. Matching source snippets already present in the verified design do not need to be supplied again. A static target export alone is not a runtime probe.

The initial checked exporter adapter understands a CSV header with **direction,module,scope,source_symbol,native_path,type** and optional address. It can also carry independently established **boundary_kind** (CAN, HARDWARE, SOFTWARE), **boundary_level** (EXTERNAL, INTERNAL, APPLICATION), and **design_name** to distinguish same-clause endpoints. Use an actual target engineering export or approved collector with traceable artifacts, **not** a table reconstructed from a human project or filled with model guesses. Without such an export the logical case and the list of needed bindings still work.

For checked companion-specification or pinned C macro encoding tables (`kind="interface"`, `.csv` with headers `claim_ref,role,design_term_ja,value_kind,value,op,unit,timing_kind,timing_qty,timing_unit,source_doc,source_doc_sha256,source_ref` and optional `frame_period_ms`, `source_kind`, `macro_name`), `native_surface pack` validates and attaches `spec_encodings` cleanly so local Qwen may bind explicit companion transitions, scalar/state predicates, and `FRAMES` counts (`quantity * frame_period_ms` when matched against a verified periodic schedule) without modifying protocol hashes or guessing unstated values. When `source_kind` is `CODE_MACRO` or `CODE_ENUM`, `macro_name` and `value` are machine-verified against `#define` or `enum` declarations in the matching `source_doc` (`source_doc_sha256`) inside `design["code"]` or `kind="source"` manifest entries (never executable C assignments or comments). `native_path_evidence` likewise accepts single-row `typed_lines` CSV exports carrying `csv_header`.

`--sbs-shape EXAMPLE.sbs` is structure-only. The helper discards the project's values and identifiers, including quoted strings. It accepts only unambiguous, complete, top-level, named-field `modify` forms for its initial renderer. Exact proposal text requires a recognized shape, separately verified target source anchor, matching target field values, role and semantic point. Unsupported positional, multiline, nested or version-specific syntax produces a binding requirement without concrete directive text. No vendor-wide grammar support is claimed. A rendered proposal is neither applied nor compile-verified. Confirm the actual Silver version/dialect and approved target build before any separate SBS change; verify exported ports and opposite-role/unchanged-model controls after a separately approved rebuild.

## Follow unresolved sources

After `flow native` reports `NEEDS_BOUNDARY_EVIDENCE`, retain the checked design, A packet, exact prompt, original answer and independent wire receipt. Start from the [project index](sils-project-context.md) and the complete [scoped CSV](sils-evidence-walk.md#scope) for this matrix and model. Use the same optional compile configuration, deployment and example shape that were used for the project index. If the index lacks the registry, refresh the affected scope and mapping first. Work outside Git and the source tree.

```powershell
$Trace = @("--objectives", $Checked, "--matrix", $Matrix, "--objective", $Objective,
           "--evidence", $Evidence, "--code-root", $Build, "--project-context", $ProjectJson,
           "--registry", $Csv, "--registry-manifest", $RegistryManifest,
           "--design", $Design, "--surface", "$CaseJob/surface",
           "--surface-reply", "$CaseJob/a.json", "--surface-receipt", "$CaseJob/a-wire.json")
# Include the original optional flags when applicable.
# $Trace += @("--deployed-sbs", $Installed, "--compile-config", $Config, "--sbs-shape", $Reference)
python -m sils_workflow.boundary_trace start @Trace --out "$Job/r1"
# Send r1/prompt.txt through the approved private route and capture a separate receipt.
python -m sils_workflow.boundary_trace next @Trace --previous "$Job/r1" --reply "$Job/reply1.json" --receipt "$Job/wire1.json" --out "$Job/r2"
# Repeat next with each new directory while status is NEEDS_WALK_RESPONSE.
# Set $Final to the terminal directory.
python -m sils_workflow.boundary_trace replay @Trace --report "$Final/trace.json"
```

Only local Pi with the designated Qwen model, high effort and zero tools may interpret private evidence. Submit one exact prompt at a time. The offline helper verifies and replays every response. Each input and observation keeps its own role, original claim, source windows and direct lookup result. Qwen may query exact identifiers, source ranges, filenames and ports. Follow setup, initialization, other writers, conversions, resets, task order, the consumer and the published effect. An array index can be cited literally without deciding its runtime value. Preserve uncertainties about build selection, timing, units and encoding. Derive the oracle independently from the design.

Allow up to six rounds including a required lookup. When `--deployed-sbs` is supplied, `BoundaryWalk` automatically seeds `deployment_summary` and `task_periodic`, `sub_module_connection`, `replace`, and `run_in_modify` lines from `"D"` in the initial packet and prioritizes `modified`/`input` symbols ahead of large `output` blocks in `typed_candidates` so both real-code variables and test `SILS_*` variables can be traced directly through replacement stubs and periodic tasks. If all pages no longer fit in 48 KiB, retain the target windows and latest complete page. Earlier pages remain available for replay. If one returned path cites an inaccurate symbol with related evidence, one additional packet requests only that target. Check the entire set again. Never edit a reply, drop a target, or infer missing steps. A repeated lookup without progress, an exhausted round budget or a page too large stops with `UNRESOLVED`.

Inspect `trace.json` for the proposed origin, source locations, unresolved links, registry hash, row numbers, types and directions. A valid trace remains `NEEDS_BOUNDARY_EVIDENCE`. Matching identifiers establish citation locations only. Review causality, the test boundary and competing writers separately. An output cannot drive a stimulus. A modified port only demonstrates registration. Missing or ambiguous matches cannot establish an endpoint.

When present, `interface-manifest.json` selects static candidates by one-based `typed_lines` in the original CSV. The adapter reopens the entire hash-pinned file, checks record structure and uniqueness of each selected source symbol and native path, and keeps the original header and physical row numbers. Never use a sparse selection as a complete modified-variable ledger. Reopen additional source windows in the design walk and regenerate affected inputs if the selected symbol lacks design code evidence.

```powershell
python -m sils_workflow.flow surface --design "$Design" --interface-root (Split-Path $Csv) --interface-manifest "$Final/interface-manifest.json" --out "$Job/new-surface"
```

Obtain a fresh A and run the ordinary native check. A target handoff needs a separately scoped manifest for the captured project with the same original bytes and records. Preserve the existing review, runtime and write gates.

## Modified variables: registration, consumption, current role

With a typed target CSV containing `direction=modified`, `modify` or `M`, surface packets select the [/2 supplement](../.claude/skills/sils-procedure-draft/references/modify-protocol.txt). Ordinary /1 prompt bytes are unchanged. `run_in_modify` can convert all module I/O to modified I/O; this is **not** independent proof of write access. The same declaration class may expose a useful input, an already overwritten internal value, or an observation.

* **No event ledger:** let the local model select an exact record, role, source symbol and supporting code citations, with `form=null`. Keep unresolved values and units null where the matched span has no checked domain. A compatible modified registration is at most `MODIFY_VISIBLE_ONLY`. It cannot use the ordinary directional-export shortcut to generate steps. A missing match stays unresolved; an internal proxy does not cover external reception.
* **Independent static ledger:** for an already reviewed engineering trace, add the three options below to `flow surface` (also supported by `native_surface pack`). Do not ask Qwen to sign its own proof, invent a trace from a prior procedure, or alter the registry to fit the model. Without the evidence, omit all three. A malformed, stale, incomplete or unsupported trace stops packaging.

```powershell
python -m sils_workflow.flow surface --design "$Job/design/packet.json" --interface-root "$Job/engineering" --interface-manifest "$Job/ports.json" --matrix "$Job/matrix.json" --deployed-sbs "$Model/rig.sbs" --modify-trace "$Job/trace.json" --out "$Job/surface"
```

Example **schema** (placeholders, not credentials or usable evidence). Record numbers index the typed target exports; code numbers index the design packet; line numbers are one-based in their original files. `task_line` references the deployed SBS. Keep the complete trace, prompt, original response, wire receipt and matrix local.

```json
{
  "schema":"sils-workflow.modify-trace/1",
  "project_id":"example","design_packet_id":"<design packet digest>",
  "model":{"id":"rig","version":"r1","sha256":"<matrix model digest>"},
  "deployment":{"name":"rig.sbs","sha256":"<deployed member bytes digest>"},
  "registry_sha256":"<typed CSV bytes digest>",
  "review_ref":"<independent storage and writer review>",
  "schedule_ref":"<ordered producer/consumer evidence>",
  "coverage":"ALL_WRITES_AND_ALIASES",
  "stimulus":{"record":1,"line":1},"observation":{"record":2,"line":2},
  "events":[
    {"op":"INJECT","task":"runner","storage":"0x1000"},
    {"op":"READ","task":"Tick","task_line":3,"storage":"0x1000","code":1,"line":3},
    {"op":"PUBLISH","task":"Tick","task_line":3,"storage":"0x1004","code":1,"line":4},
    {"op":"OBSERVE","task":"runner","storage":"0x1004"}
  ]
}
```

The ledger is a private operator attestation, not a signature, runtime trace or proof that arbitrary C is reachable. Its references must independently cover the actual phase of the write, **all** overlapping storage and producers through consumption, replacement dispatch, the tested branch and effect through sampling, including other scheduled tasks. Use one complete, separately scoped registry (header plus at most 159 single-line records) covering every relevant alias. A clipped CSV range or omitted record is not valid evidence. Do not declare coverage if this is unknown. The model sees a digest, not the ledger or deployment text. Keep the generated `modify.json` beside `packet.json` for validation.

The bounded adapter accepts one scalar stimulus and one independently specified scalar observation, exact external boundary metadata (`design_name,boundary_kind,boundary_level`), registered binary member, `scope=global`, hexadecimal module-relative address, non-overlapping fixed-width storage (`[u]int8/16/32` or `float32/64`), matching unit and `encoding=IDENTITY`. It checks a direct positional declaration with alias, internal symbol and optional gain 1/offset 0; an explicit positive period; and a contiguous straight-line task with one exact local read followed by an assignment using that local. One `replace(old,new)` may dispatch to that body. One producer submodule may bridge to the host immediately before the consuming task via `sub_module_connection(destination,module::source,task)`: insert `{"op":"BRIDGE","task":"Tick","storage":"0x1010","record":3,"line":5,"connection_line":6}` before READ, pointing to the destination record, declaration and synchronization; READ then uses the destination address. Unsupported schedules, pointer effects, gaps, writes between events, guessed units, ambiguous names and casts cannot certify a path. A scheduling period is not a design deadline.

* **After the independent local reply:** `TRACE_NOT_MATCHED` means the proposed role, value, scope or citations do not match the trace. `MODIFY_STATIC_PATH` means only that the matching static witness passed. Both stop before a native prompt. Only exact current `runtime_write` **and** `runtime_read` proofs, a verified current bench and a reviewed TESTABLE matrix row can reach `CURRENT_ROLE_PROVED` here. Reopen the same `--deployed-sbs` and identical typed registry for `flow native`. All existing case/review, independent oracle, semantic gap, current capture and authorization checks still apply. The new adapter allows exactly one input then one observation in the same effective native step, not arbitrary multi-event schedules. No step in this process starts Silver, edits SBS or sends a platform write.

### Audit modified writes, reads and run records

Before constructing a static ledger or claiming a `modified` registration is writable or consumed, audit the actual C writers, C value reads, task scheduling, replacements and bridges against the deployed SBS, complete scoped registry and optional read-only `silver-cli task list` JSON snapshot:

```powershell
python -m sils_workflow.modified_access start @Trace --deployed-sbs "$Installed" --boundary-trace "$Final/trace.json" --run-records "$Job/task.json" --out "$Job/mod1"
# Send mod1/prompt.txt through the approved private Pi + local Qwen route and save its receipt.
python -m sils_workflow.modified_access next @Trace --deployed-sbs "$Installed" --boundary-trace "$Final/trace.json" --run-records "$Job/task.json" --previous "$Job/mod1" --reply "$Job/reply1.json" --receipt "$Job/wire1.json" --out "$Job/mod2"
# Repeat next while status is NEEDS_WALK_RESPONSE, then replay the terminal report:
python -m sils_workflow.modified_access replay @Trace --deployed-sbs "$Installed" --boundary-trace "$Final/trace.json" --run-records "$Job/task.json" --report "$FinalMod/modified-access.json"
```

- Pass `--boundary-trace` to auto-discover `modified` symbols from the replayed trace, or `--port-line N` (repeatable, 1–16 physical CSV lines) to audit explicit `modified` rows. Keep `--deployed-sbs` and `--run-records` identical across `start`, `next` and `replay`.
- Every `writes` and `reads` citation must come from displayed `F` source lines containing the exact `source_symbol` outside comments, string literals and `extern`/`typedef` declarations (`D` SBS lines and `R` CSV lines are invalid access citations). If one port has an inaccurate `F` citation, one additional `MODIFIED_ACCESS_REPAIR` round reopens that port while locking the others.
- Each port is classified as `CANDIDATE` (requires at least one verified C value read and a plausible objective link), `UNRELATED` or `UNRESOLVED`. If any port is `CANDIDATE`, the terminal report stops at `NEEDS_RUNTIME_EVIDENCE`; otherwise it stops at `NEEDS_BOUNDARY_EVIDENCE`.
- `--run-records` never enters the model prompt and is verified fail-closed to `NO_PLATFORM_RUNS` (untruncated `total == 0`), `RUN_LIST_TRUNCATED`, `PLATFORM_RUNS_NEED_ATTEMPT_PROOF` (`total > 0`), or `RUN_RECORDS_NOT_SUPPLIED`. Even a `CANDIDATE` read and `PASS` platform tasks keep `runtime_write_proved = false` and `runtime_consumption_proved = false` until direct runtime write/consumption proof is verified.

### Probe live Silver write/read capability on an isolated model copy

After `modified_access` identifies `CANDIDATE` ports, verify live Silver injectability and readability without touching platform rows or `.sbs` files:

```powershell
python -m sils_workflow.silver_probe probe --matrix "$Matrix" --model-dir "$ModelDir" --sil-name host.sil --registry "$Csv" --registry-manifest "$RegistryManifest" --modified-access "$FinalMod/modified-access.json" --out "$Job/probe"
python -m sils_workflow.silver_probe verify --matrix "$Matrix" --registry "$Csv" --registry-manifest "$RegistryManifest" --report "$Job/probe/probe-receipt.json"
python -m sils_workflow.silver_probe bind-bench --matrix "$RebuiltMatrix" --capabilities "$Job/probe/capabilities.json" --probe-receipt "$Job/probe/probe-receipt.json" --out "$Job/bench.json"
```

- `probe` copies only hash-verified pinned `model_files` into an isolated temporary folder, executes two distinct trial writes per `write_line`, checks retention across `1` tick and `--step-ms` (reporting `overwritten_by_dut` if the model overwrites the write), checks `read_effective` on `read_line`, and emits sealed `probe-receipt.json`, `capabilities.json`, and `bench.template.json` (`platform_writes = 0`, `sbs_writes = 0`).
- Rebuild Stage 2 with `--capabilities "$Job/probe/capabilities.json"` and repack the objective with `--current-bench "$Job/probe/bench.template.json"`, then bind `flow surface` with `--modified-access "$FinalMod/modified-access.json" --probe-receipt "$Job/probe/probe-receipt.json"` (mutually exclusive with `--modify-trace`; sparse `typed_lines` manifests are supported).
- A `modified` stimulus reaches `CURRENT_ROLE_PROVED` only when `modified-access/1` classifies it `CANDIDATE` with a cited C read (`source_read_cited = true`), `probe-receipt.json` proves `write_effective = true` and `overwritten_by_dut = false`, and the matching `silver-probe:<sha>#<path>` capability and current bench attestation are pinned.

## Carry the result to native steps

For this two-pass workflow pass **both** `--surface-handoff "$Job/surface-checked" --surface-prompt "$Job/surface/prompt.txt"` to `native_procedure pack`. The checked artifacts, target row, upstream objective and byte-exact observed local-model prompt are verified together. Native validation expands called library bodies and initialization, resolves formal arguments and actual constants, and checks the effective actions against each linked stimulus, transition, observable, scalar/state oracle and supported time relation. Proposed expected `const` entries must cite an `expected` design claim and ground their numeric value either in the design/companion `spec_encodings` quote or in a machine-verified C `#define` or `enum` declaration (`const_name` or `const_dataname`) inside pinned source citations (executable assignments and ungrounded literals are rejected). Missing boundaries, unrepresented actions, unsupported timing, lost edges or additional unplanned operations do not produce a native write payload. Exact sampling, complex multi-phase/event scheduling, categorical encoding that has no documented constant, and frame counts may require a further adapter; retain the original evidence rather than fitting a different test. Existing native-only invocations remain for independently verified legacy workflows, not as a bypass for a blocked semantic case.

Keep the statuses separate: **derived from design**, **source or SBS proposal**, **runtime role proved**, **native write read back**, **executed**, **passed**. Replace only the indicated row's `steps` after the requested native persistence is authorized; do not change IDs, reference projects, other columns, model bindings or SBS as part of semantic generation.
