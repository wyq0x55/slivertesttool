# SILS Stage 2: build a review-only candidate matrix

**Input:** the stage-1 Japanese Word check report, a scoped C/C++ source snapshot, and the selected Silver model artifacts. **Output:** one JSON row per objective and an Excel-readable UTF-8 CSV. Input names/text are preserved in JSON; CSV treats formula-like strings as text. This local source-checkout tool never uses a token, calls the platform, executes a model, writes a database, or changes official matrix rows. A candidate is not a Silver execution or approval.

## Produce a first matrix with no manual checksums

Run from the SilverTool repository root (Python 3.10+, no dependencies). Use fresh private directories outside Git; never publish customer inputs or outputs.

```powershell
python -m sils_workflow.matrix init --objectives checked.json --project-id demo --code-root src --code-revision revision-A --model-id demo-model --model-version v1 --model-file model.sil --model-file module.dll --out intake-A
python -m sils_workflow.matrix build --objectives checked.json --evidence intake-A/evidence.json --code-root src --model-file model.sil --model-file module.dll --out matrix-A
```

- Start with `ja_objectives.py check`'s `word-test-spec.ja-objectives/1` report. Its objective citations have already been checked against the DOCX; Stage 2 does not independently repeat the Word check. Draft and ambiguous rows remain visible. The absence of a stated initial condition is not automatically an error.
- Use a meaningful source commit **or** ZIP release label. The tool does not require Git or pretend a ZIP has a commit. It independently fingerprints the selected source files. By default it scans the directory's C/C++ sources and headers, not hidden directories. Repeat `--code-file relative/file.c` to restrict the scope. Use a real source snapshot for that label; this is not a compiler, dependency resolver, or proof that a line was compiled.
- For `--model-file`, include the complete configuration being claimed: the SIL and relevant externally loaded modules, SBS configuration, calibration/build data, etc. The model SHA is the SHA-256 of the canonical sorted list of selected **basenames and byte hashes**, not the SHA of the SIL alone. Names must be distinct, input order does not matter. The build re-reads and hashes each supplied file. If no model files are provided to **build**, no row can be classified as testable or impossible. A missing/stale supplied model member is an error, not a fallback to a label. Member selection/completeness must be independently confirmed by an engineer; the CLI cannot discover dynamic dependencies.
- `init` records a bounded number of **candidate** locations for exact identifier tokens appearing in the original Japanese citations; it ignores C comments/string literals and handles UTF-8 and CP932 source. It does not resolve macros, inactive preprocessor branches, generated code, overloads, types, or semantic equivalence. A keyword appearing 100 times is not 100 confirmed bindings. Each row reports the full hit count even when its stored suggestions are truncated. Source files are bounded to 16 MiB each / 256 MiB per scope / 6,000 files. Narrow large projects.
- Optionally export Silver's project signal dictionary (`GET /api/v1/ai/signals` for the authorized project; no network call by this tool). Wrap the existing display/path/type entries as `{"project_id":"demo","entries":[["入力A","demo.In","uint8"]]}` and pass `--signal-dictionary dict.json` to `init`. Text matches are shown as `signal_candidates` in bindings. Dictionary presence proves neither runtime write nor read access.
- The first build is useful **without any mappings**. Incomplete evidence stays `NEEDS_EVIDENCE`; both verified code locations and visibly separate unconfirmed candidates appear in the CSV. The signal dictionary, model version label, a PDB symbol, or a path alone must never promote a row.

## Review mappings and runtime capability evidence

1. Copy `evidence.json`. The tool has already populated the document SHA, objective hash, code revision/scope SHA, model pin, and file hash on each candidate. Move only **actually reviewed** locations into `code_refs`. If searching the code manually instead, use its source-root-relative path and SHA from `source_files` and real inclusive 1-based line bounds and symbol. Multiple anchors are allowed; each must have the pinned file bytes and an identifier token in its line interval.
2. A reviewer may assign a project-unique `trace_key` for intentional continuity across document revisions. Word's local row key or requirement ID alone is not such a key. List every applicable genuine `signal_links` entry. A link ties an **exact** checked field/ref/quote to a real model signal and to the reviewer’s separate evidence for this mapping, including values/units/limits/timing as applicable. Map all paths needed by a compound claim, not just one of them. Example:

   ```json
   {"field":"expected","ref":"P1","quote":"出力Bを1とする。","path":"demo.Out",
    "role":"observation","claim_evidence_ref":"interface-review-3#output-b-semantics"}
   ```

   A grounded stimulus requires role `stimulus`; an expected outcome requires `observation`. Conditions, preconditions and constraints must also be covered if present (setting a guard is not automatically a permitted test operation). Set `reviewed:true` **only after a human has checked** the whole objective, all links, grounds for the code association, and its pins. The offline tool sees this attestation; it cannot identify the signer or verify arbitrary evidence references. Pi/LLM suggestions belong in a separate draft and do not constitute review.

3. An authorized engineer copies `capabilities.template.json` for the exact project and model. The template starts empty and incomplete. Keep the generated `schema`, `project_id`, and `model` intact. Only attest `scope_complete:true` if the pinned artifact set really identifies the runtime environment used by the referenced evidence. For each signal direction there must be a durable receipt/reference for the **specific role**. An example `signals` array is:

   ```json
   [{"path":"demo.In","role":"stimulus","availability":"SUPPORTED","evidence_kind":"runtime_write","evidence_ref":"bench-receipt-A#verified-write"},
    {"path":"demo.Out","role":"observation","availability":"SUPPORTED","evidence_kind":"runtime_read","evidence_ref":"bench-receipt-A#recorded-read"}]
   ```

   Positive `runtime_write`/ `runtime_read` attestations must refer to actual evidence, not a name in a registry. For a documented build-only parameter, use `UNSUPPORTED` with `evidence_kind:"documented_limitation"` for the requested role. This blocks that route; it does **not** prove there is no other way to test the objective. If an independent restriction rules out the **entire** objective on this model, add a specific entry to `exclusions`:

   ```json
   {"document_sha256":"<from intake>","objective_id":"obj:P1","objective_sha256":"<from binding>",
    "code_revision":"revision-A","source_scope_sha256":"<from intake>","reason":"Required physical measurement is outside this model",
    "evidence_ref":"reviewed-scope-A#measurement-limit"}
   ```

   Raw receipt interpretation and authorship are human checks. The tool validates the structured declarations, project/model/file/source identity and cited claim membership; it does not fetch a receipt, parse a vendor license, or claim to have exercised the real Silver model.

4. Build with the reviewed inputs:

   ```powershell
   python -m sils_workflow.matrix build --objectives checked.json --evidence reviewed-bindings.json --capabilities reviewed-capabilities.json --code-root src --model-file model.sil --model-file module.dll --out matrix-A-reviewed
   ```

| Row | Meaning | Next action |
| --- | --- | --- |
| `TESTABLE` | Text-checked, no open text issues, code ref(s) verified, model files verified, positive runtime evidence for the cited actions, guards/constraints and outcome. | Draft a procedure; never auto-approve. |
| `NOT_TESTABLE` | Operator-provided, objective-wide exclusion tied to this document/row/code/model; no conflicting full positive route. | Show the evidence and consider another environment. |
| `NEEDS_EVIDENCE` | Draft/ambiguous/absent ground truth, stale inputs, missing mapping/proof, or contradictory records. | Resolve the listed reasons. Do not call it impossible or a code defect. |

No stated stimulus/oracle means the MVP cannot prove testability. A wholly passive test or a timing constraint without grounded capabilities needs review, not an invented stimulus or a guessed observation rate. Disagreements between an exclusion and a fully evidenced positive route remain unresolved.

## Update only affected work

Keep each `matrix.json` and its reviewed inputs as an immutable private snapshot. After a design/code/model update, re-run `init` and check the new or affected evidence. Supply the prior matrix to the next `build`:

```powershell
python -m sils_workflow.matrix build --objectives new/checked.json --evidence new/reviewed.json --capabilities new/capabilities.json --code-root src --model-file model.sil --model-file module.dll --previous matrix-A-reviewed/matrix.json --out matrix-B
```

`changes.json` lists `added`, `removed`, `changed` (with reason codes), and `unchanged`, with old/new local IDs. Across different DOCX hashes, only intentionally reviewed trace keys may pair rows; unpaired rows are removals/additions, **not** guessed renames. Within the same document, local ID is the fallback. The checked row fingerprint includes every field and citation. Code changes produce evidence/decision invalidation, and a model change requires rechecking all retained rows. A new source snapshot cannot keep an old binding pin; the operator must verify dependencies and rebind it. If the source changes after evidence was prepared, decisions are blocked until a new consistent capture. File/source fingerprints are integrity checks, not signatures. If the full project cannot be inspected, document the selected scope and do not claim complete dependency impact.

`matrix.json` is the handoff for the next stage: match its document SHA and per-row `objective_sha256` before consuming `code_refs`/`signal_refs`. Objective and manifest digests use SHA-256 over UTF-8 canonical JSON (sort keys, compact separators, preserve non-ASCII). This pilot does not import the CSV into the platform, write formal steps, or run Silver. Use the platform’s normal project/review gates for any later import.
