# SILS: one local review response per scene

Group **2–8** related objectives from a single project, evidence basis and snapshot. Choose a stable scene ID for cases with the same preparation or control boundary; do not group by row position or treat the scene as a test ID. For an isolated case use [individual review](sils-review.md). Both paths are private and non-executable. Neither replaces a requested, authorized native write.

## Prepare and check

Use the platform Python environment. Start with the original `review pack` outputs, not a previous answer. Use fresh private directories outside Git and any source tree.

```powershell
python -m sils_workflow.batch_review pack --scene-id voltage-rise --case "$A/packet.json" --case "$B/packet.json" --out "$Job/request"
# Send request/prompt.txt unchanged through the independently observed local Pi route.
python -m sils_workflow.batch_review check --packet "$Job/request/packet.json" --prompt "$Job/request/prompt.txt" --reply "$Job/reply.json" --receipt "$Job/wire.json" --out "$Job/checked"
```

Only company-local Pi + `local-qwen/qwen3.8-flash-next-iq3_s`, high thinking, zero tools and no external fallback. These commands do **not** call the model. Use the [independent wire receipt](sils-workflow-procedures.md) for the **whole batch**, not fabricated receipts for individual rows. Only a matching response and exact prompt pass this check. The receipt is operator evidence, not a cryptographic signature.

- The packet pools exact code windows and typed interface evidence once, preserving each case's own citation order. Split an oversized scene; never truncate a requirement to fit the 180,000-byte prompt limit. The local model chooses operands from design and code evidence. A derived value or a previous result is not an independent test oracle.
- Optional `pack --baseline roles.json` supplies independently reviewed methods. For example, the following **illustrative** input describes a single enum mapping, not a generic ON/OFF convention. Replace the placeholders with the canonical JSON digest of the exact case `source_pins` and the corresponding interface file SHA-256. Never invent a mapping. Leave the option off for unknown mappings.

```json
{
  "schema": "sils-workflow.review-roles/1",
  "project_id": "demo",
  "source_pins_sha256": "<digest of source_pins>",
  "roles": [{
    "native_path": "fixture.enable",
    "interface_sha256": "<typed CSV hash>",
    "role": "stimulus",
    "method": "External pin through the reviewed fixture",
    "review_ref": "fixture-review-8",
    "unit": null,
    "enum": {"ON": 0, "OFF": 1}
  }]
}
```

Roles are `stimulus`, `observation` or `both`; use a physical unit and an empty enum for measured signals. Include only this scene's ports. The baseline is a review hint, **not** evidence of the current runtime or an independent expected value. Conflicting units, reversed registered directions, out-of-domain numbers and unsupported enum inputs cannot be accepted on this basis. A tentative encoding still needs the ordinary linked assumption. Unknown type or unit, unresolved M direction and missing numeric assertions remain visible.

## Inspect and retry

Inspect `checked/index.json` and each retained `checked/<case packet_id>/review.txt` and `review.json`. Identity comes from packet IDs, never response order. Resolve a verified objective's null test ID through the reviewed field handoff, not a trace key. A checked candidate is always `REVIEW_ONLY`, never a run or approval. An accepted text-only step is not an executable assertion.

- The [batch protocol](../.claude/skills/sils-procedure-draft/references/batch-review-protocol.txt) permits an earlier independently checked resource's values to be referenced by key. Each consumer must supply **its own** design, code, interface and library step citations. Every row is revalidated using the individual review rules and native reachability checks. The index separates const, I/O and ordinary lib proposals and their users. No initialization, argument expansion, unused dependencies, registry writes or automatic refactoring. To extract verified repeated operations later, use the [shared library Skill](../.claude/skills/sils-shared-lib/SKILL.md).
- `PARTIAL` means inspect `retry_reason` and unmatched count, not discard the batch. Malformed, duplicate, missing and unresolved cases stay separate. The checker also marks missing numeric stimuli/assertions, unlinked expectations and text-only steps as incomplete. No retry can manufacture missing external evidence.
- Retry only failures a second local response can address. The command replays the original archive, checks for edits, pins the parent index and carries only selected cases plus diagnostics. Omit `--objective` for all eligible rows. Preserve original and retry archives; use them in that order for incremental review. A retry cannot itself be retried. After that stop for human review or gather genuinely new evidence.

```powershell
python -m sils_workflow.batch_review retry --checked "$Job/checked" --objective "case-b" --out "$Job/retry"
# Fresh Pi response and independent wire receipt, then check as above into another new folder.
```

Do not edit archives in place or map them to platform patches. Store manual corrections separately. To publish, return to the [official workflow](../.claude/skills/sils-workflow/SKILL.md) with current evidence, independent responses, and explicit write authority.
