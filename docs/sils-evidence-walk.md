# Evidence discovery before the two SILS passes

Use when a checked Japanese objective's first lexical matches do not establish a source chain. The offline walker does **not** call a model or Silver. Each response must come from the [authorized private Pi + local Qwen route and independent observer](sils-workflow-procedures.md). No tools, automatic fallback, specimen answers, ad hoc hints or edits to model replies.

## Scope

For a project with shared initialization, scheduling or input paths, start with the [project inventory and implementation map](sils-project-context.md). Pass its checked `--project-context` and matching optional `--compile-config` to every walk round. This indexes likely files and symbols. A location becomes eligible for quotation only after a query displays its original lines. Use the linked map and pack commands with `--seed-project` for that walk. The standalone commands below apply to unseeded discovery.

Use a [checked pair and the exact Stage 2 evidence manifest](sils-workflow-matrix.md). Store every output outside Git and the source tree. Start with the same unmodified design and deployment inputs you will use for replay:

```powershell
$Scope = @("--objectives", $Checked, "--matrix", $Matrix, "--objective", $Objective,
           "--evidence", $Evidence, "--code-root", $Build)
# Optional before start: $Scope += @("--sbs-shape", $Reference)
# Optional: $Scope += @("--deployed-sbs", $Installed, "--registry", $Csv, "--registry-manifest", $Manifest)
python -m sils_workflow.evidence_walk start @Scope --out "$Job/r1"
# Send r1/prompt.txt exactly; save the final JSON and separately observed receipt.
python -m sils_workflow.evidence_walk next @Scope --previous "$Job/r1" --reply "$Job/reply1.json" --receipt "$Job/wire1.json" --out "$Job/r2"
```

- **No SBS or registry is required.** `--sbs-shape` preserves only anonymous grammar. `--deployed-sbs` is a distinct, exact name + SHA-256 member of the matrix model, at most 1 MiB. Do not pass a reference project's SBS as deployment evidence.
- For a separately captured registry, use a single physical CSV line per record (up to 16 MiB), with `module,scope,source_symbol,native_path,type,direction` and optional metadata. Supply a JSON manifest with **exactly** `schema` = `sils-workflow.walk-registry/1`, `project_id`, `model` (complete matrix model), `matrix_sha256` (matrix integrity digest) and `sha256` (CSV bytes). This is a scoped operator capture, not a signature or runtime proof. Both registry and deployed SBS require model bytes verified in Stage 2.
- Every invocation reopens the checked objective, matrix, version, source selection, file digests, deployment and registry. A changed scope, foreign ID, incorrect citation, bad receipt or altered prompt is an error. Restart on new evidence; never reseal the old answer for a different prompt.

## Continue or stop

`NEEDS_WALK_RESPONSE` means send only that directory's exact prompt and repeat `next` with it as `--previous` and a new output directory. Keep all original receipts and prompts private. Each packet identifies its predecessors by digest. The [model contract](../.claude/skills/sils-procedure-draft/references/walk-protocol.txt) bounds search to six local responses, eight lookups per request, a 48 KiB cumulative packet payload and 80 lines per range. Paths use local file IDs. Symbol queries are literal, case-sensitive token lookups, including comments and inactive branches, not a compiler. They cannot establish pointer identity, layout or call reachability.

- `UNRESOLVED`: inspect `walk.json` privately for the stopping reason and the last original response's gaps, notes and anchors. No-progress and budget stops are not negative testability judgments. Do not promote partial selections, manufacture operands, or request broader filesystem access through a model response.
- `FINISH`: citation check only. The model selected displayed source passages with literal quotes. Reopen them, e.g. if the terminal directory was r3:

```powershell
python -m sils_workflow.local_procedure pack @Scope --walk "$Job/r3/walk.json" --out "$Job/design"
python -m sils_workflow.flow surface --design "$Job/design/packet.json" --out "$Job/surface"
```

Replay verifies each receipt, prompt, reply and selection against the original scope. A wire receipt is an independent local operator observation, not cryptographic attestation. Walk and downstream response IDs must differ and their timezone-aware observation times must not go backwards. Never treat a valid citation as proof of its interpretation.

With an explicit walk, only confirmed matrix windows and the model's selected source windows enter the design. The pack summary counts omitted unreviewed lexical suggestions; they remain intact in the original matrix. A selected window already completely contained in another retained window is not repeated. Every original citation remains in the private walk report. The usual design and surface size limits still apply.

Continue with [fresh A and B](../.claude/skills/sils-workflow/SKILL.md). The handoff carries **source candidates**, not the walk's conclusions, raw deployment lines or registry. Preserve confirmed anchors and every design clause. An installed replacement or bridge needs **independent** role and engineering evidence in the downstream passes; do not assume the binding survived solely because the walker saw it. A modified variable or duplicate name is not a writable endpoint. For a typed export use the two existing interface manifests separately. Use `--current-bench` on pack only for actual matching observations. Stop if order, repeats, thresholds, encoding, overwrites or clock cannot be established; this walker is not a temporal execution verifier and never authorizes a project write.
