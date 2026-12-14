# Freeze and compare a SILS project

Use [the workflow](../.claude/skills/sils-workflow/SKILL.md) with immutable local engineering files. This tool reads evidence, not the platform. It never authors meaning, approves text, copies answers, calls a model, produces a patch or runs Silver. Keep snapshots, archives and manifests private: even file names, test IDs and port names can be sensitive.

## 1. Pin a revision

Start with the checked Japanese design, a [matrix](sils-workflow-matrix.md) built with the actual model members and an unblocked [field handoff](sils-field-handoff.md). `init` produces only an editable index of the exact test IDs; it does **not** grant reviewed status.

```powershell
$Pair = @('--objectives', $Checked, '--matrix', $Matrix, '--handoff', $Plan)
python -m sils_workflow.incremental init @Pair --out "$Job/index.json"
$Freeze = @('--document', $Docx, '--code-root', $Build, '--evidence', $Evidence, '--index', "$Job/index.json")
# Repeat --model-file for every original member. Optional: current compiler configuration,
# deployed SBS member, full typed CSV and an existing read-only native capture.
python -m sils_workflow.incremental freeze @Pair @Freeze --model-file "$Model" --model-file "$Sbs" --deployed-sbs "$Sbs" --compile-config "$Config" --registry "$Csv" --capture "$Capture" --out "$Job/baseline.json"
```

The `sils-workflow.incremental-index/1` index binds the project, exact matrix and full handoff digest. Keep all IDs with leading zeros. A project trace key or Word-local objective ID is not a business ID. Each row may also declare:

- `source_files`: extra file dependencies relative to the source root (for example, an indirectly called module or header already in the evidence). Never remove confirmed locations. `ports`: additional exact native paths in the typed CSV. These are dependencies for invalidation, not role assignments.
- `ownership`: `MANUAL` or `REVIEWED` to **protect** existing work. Neither asserts design review or current runtime support. Retain these markers across revisions. A captured procedure with content is protected even if no marker was provided.
- `review`: a single, unmodified [local review](sils-review.md) archive such as `{"packet":"request/packet.json","prompt":"request/prompt.txt","result":"checked/review.json"}`. All archive paths are relative to the index directory. Original claims, source windows, exact typed records and independent local response receipts must replay. A standalone unverified row must already have the matching test ID and complete citations; this does **not** upgrade it.

Alternatively add `"batches":["scene/checked","scene/retry-checked"]` at the top level after the [scene review](sils-batch-review.md). The original archive must precede its partial retry. Only a replayed failed/incomplete item with the same packet, scene and parent index may be superseded. Never list a row twice otherwise. An archived batch index and this project index are different artifacts. Grouping follows supplied scene membership; the tool does not infer common behavior from similar names.

Use a **new** output file to freeze again with review attachments. `sils-workflow.baseline/1` links each business ID to its objective, shared exact prerequisites, inputs, independent expected clauses, typed ports, source files, referenced resources and owned steps. A clock hash identifies an authored timing cell; a registry hash includes type, unit and encoding when supplied. Neither proves correctness. Use the **same CSV bytes** pinned by the review packets. Matching names from a separately cut table cannot stand in for the original registry. Resource IDs are `sheet:sha256(canonical JSON name)`, using the native constant name, port path or library key. Review edges use actual model citations and ordinary library calls. Unknown dependency names in existing steps are checked with the offline platform converter, not by running a model.

## 2. Compare, then recheck only the affected work

Rebuild the changed upstream artifacts and a fresh index. Do **not** attach a stale model reply to a different matrix. Use the earlier baseline to find affected users before requesting fresh model work.

```powershell
python -m sils_workflow.incremental diff --before "$Old/baseline.json" --after "$New/baseline.json" --out "$New/impact.json"
```

- `regenerate` lists only `PROPOSE_DIFF` IDs. These are suggestions for fresh local analysis, not authorization to replace content. `retryable` lists unchanged, unprotected partial batch cases, separately from changed evidence. `NEEDS_REVIEW` holds identity collisions, removed rows, resource conflicts, target drift and impacted protected content. Preserve both sides; never delete a removed case automatically. `ALREADY_REVIEWED`, `PRESERVE_MANUAL` and `UNCHANGED` require no regeneration from this diff.
- `affected_resources` and `affected_steps` are review pointers into the **old** candidate, not edit instructions. If the same original sentence backs both an expectation and an output mapping, review both. An empty list may mean no old candidate or insufficient detail, not proof of no impact. An implementation or routing change alone never changes the independently quoted design oracle.
- The known dependency set determines precision. A changed referenced source file, typed record or installed constant/library affects its users. A single unambiguous positional SBS port edit can be isolated; unknown dialects, duplicate aliases, schedule or bridge changes trigger broad rebinding. Compile settings, changed model binaries or an unexplained revision trigger broad rechecks. Unscoped rows are conservatively revisited. A missing optional artifact is not a verification; compare `versions_changed` and recheck upstream coverage even when no automatic regeneration is suggested.

Hashes detect drift, not forgery. They cannot establish compilation provenance, completeness of a code graph, live registration, deployment, authorization or a PASS. Never reuse old runtime proof for a new scope. Resume the normal fresh A/B and authorized CLI checks from the workflow after independent review.
