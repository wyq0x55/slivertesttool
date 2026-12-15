# SILS: author for review, without a write or execution path

Use this optional branch to inspect what a local model can author before the current bench, matrix review, directions or timing are complete. It is separate from the [qualified native handoff](sils-native-procedures.md). An accepted candidate is **not** a test, a release, an approval or a platform draft. All input and output stays in fresh private directories on the engineering computer, outside Git.

For 2–8 related objectives, reuse the packets below in [one scene batch](sils-batch-review.md) to avoid repeating context and retry only incomplete cases.

1. Start with a [local procedure design packet](sils-workflow-procedures.md). A verified matrix pair is preferred. An unverified row stays visibly unverified, including when supplied with a test ID. Do not import another case's constants, I/O assignments, library bodies or expected values.
2. Use only independent target CSV records in the [surface manifest format](sils-surface-analysis.md), bound to this design packet and project. The optional interface flags go together. A bare C identifier is not proof of an editor path. Without a grounded path the result may be just an unresolved report.

```powershell
python -m sils_workflow.review pack --design "$Job/design/packet.json" --interface-root "$Job/engineering" --interface-manifest "$Job/ports.json" --out "$Job/request"
# Send request/prompt.txt exactly once per trial through the approved local Pi route.
# Save the final JSON and its separately observed wire receipt unchanged.
python -m sils_workflow.review check --packet "$Job/request/packet.json" --prompt "$Job/request/prompt.txt" --reply "$Job/reply.json" --receipt "$Job/wire.json" --out "$Job/review"
```

Use the [local Pi + Qwen route and receipt requirements](sils-workflow-procedures.md) with high thinking, zero tools and no external fallback. These commands do not call the model. For a blind comparison keep the packet, route and token budget identical, report truncations, and keep a direct control separate: a response without the exact Skill prefix cannot be a Skill receipt.

## Inspect the result

- **review.txt** displays the original Japanese clauses, ordered operations, aligned input / expectation cells, timing, proposed dependencies, explicit assumptions and checks. **review.json** retains the exact reply, receipt, flags and structural counts inside a sealed `sils-workflow.review-only/1` envelope. Counts are populated cells in the proposed documents, not run actions or passed assertions. Each library definition is counted once. A null cell means inactive or unknown, never zero.
- `UNRESOLVED` has no candidate. `REVIEW_ONLY` distinguishes a native-shaped outline (`NATIVE_SHAPE_ONLY`) from a candidate with at least one scalar cell (`NATIVE_WITH_CELLS`). Inspect `NO_NUMERIC_ASSERTION` and `NO_NUMERIC_STIMULUS`; Japanese operation text alone never sets or checks a signal. Review the actual citations and check every assumption even for populated documents.
- The [review protocol](../.claude/skills/sils-procedure-draft/references/review-protocol.txt) uses the native editor keys and the platform's shape validator. Proposal checks cover exact typed paths, references and dependency closure. Use only ordinary argument-free, non-nested libraries. No automatic initialization, target-resource lookup, project modification, runner compilation or execution happens here. Modified visibility is not a runtime role. Both direct checks and checks in a called library need independent design citations.
- Only a documented scalar domain or an explicitly marked provisional input with a linked claim, cited code, literal and concrete follow-up can populate a numeric input. Literal matching does **not** establish physical interpretation. Unsupported encodings, clock semantics or qualitative expectations stay unresolved. A numeric assertion must match a supported named design predicate; implementation behavior is not an independent oracle. The checks do not prove complete coverage or the semantics of free text.

When evidence is resolved, return to the [workflow Skill](../.claude/skills/sils-workflow/SKILL.md) with the original reviewed inputs, current role evidence and fresh local responses. There is no conversion from this review envelope to a CLI write or test run. Never substitute it for a requested registered procedure.

## Serial stop and repair

Use one narrow case at a time for a difficult case. After a complete wire-attested response, `review triage` takes exactly the four inputs to `review check` and a fresh `--out`. It emits a short error location/action and seals a private `triage.json`. On retry pass the preceding file with `--previous`, the same packet and a fresh response/receipt. Keep the chronological chain; the operator, not the model, owns the private archive. Three consecutive equal failure codes and locations, or eight total attempts, returns `STOP`. A duplicate response, different packet, or replay after stop is rejected. Missing semantic evidence returns `EVIDENCE_REQUIRED`: stop and gather, do not exhaust the counter.

A malformed or truncated response cannot supply an ordinary complete-response receipt. Retain its original transport evidence, narrow the request, and never splice JSON. This serial diagnostic does not mark output steps accepted or produce a platform patch. Retain earlier validated case archives; when a revised reply arrives, always rerun whole-case review. The updated protocol requires a freshly packed request; previous archives remain tied to the exact earlier protocol/commit.
