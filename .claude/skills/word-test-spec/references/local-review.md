# Bounded local review for Pi

`ja_review.py` uses only the Python standard library. Neither subcommand starts a model or accesses the network. This supplements the normal full-source and human review; it cannot find unseeded requirements or see pictures outside its packet.

1. Produce the ordinary draft with `ja_objectives.py prepare`. Then create packets outside Git:

   ```powershell
   $review = ".claude/skills/word-test-spec/scripts/ja_review.py"
   python -B -X utf8 -I $review pack "design.docx" --draft "objective-draft/draft.json" --out "packets"
   ```

   `packets/index.json` lists keys in document order and rows skipped because of size or existing review. Each key names its own JSON file. The 7,000-character limit applies to the compact packet, not tokens or the separate prompt. If needed set the same `--max-chars` for both commands, or review oversized rows in the original. Never silently truncate a source unit.

2. For each packet, supply [local-review-prompt.txt](local-review-prompt.txt) and that packet to the explicitly authorized **local** model. Use a fresh context for each; put context, how-to instructions and schema before the untrusted packet. Do not give the reviewing process file access or tools. Start with 2–4 packets; allow **at most one retry per failed reply**, not an unbounded agent loop. Parse only the final assistant text. Store its JSON as `responses/<key>.json` in a separate private directory. Never assign keys by response order or repair a failed reply into an apparent KEEP; missing replies are fine.

   An example when a local Pi provider named `local-qwen` is already configured in an **isolated** agent directory: combine the prompt and one packet into `one-packet.txt` in a private folder, then run from that folder:

   ```powershell
   pi --agent-dir "$LocalAgentDir" --provider local-qwen --model qwen3.8-flash-next-iq3_s --thinking high --offline --no-tools --no-mcp --no-extensions --no-skills --no-prompt-templates --no-context-files --no-approve --no-session -p "@one-packet.txt"
   ```

   Check the installed Pi help for those switches. `--offline` disables startup network checks, **not inference**. Verify the final inference host is your approved local/private server, pin the exact model with no fallback, and disable external relays/telemetry before supplying private material. A localhost gateway can still forward to an outside model. If the route, model identity or tool isolation cannot be confirmed, do not send private data. The packet and reply may contain the original document's text. They are not public fixtures.

3. Merge sparse proposals back without deleting any omitted rows:

   ```powershell
   python -B -X utf8 -I $review merge "design.docx" --draft "objective-draft/draft.json" --responses "responses" --out "objectives-proposed.json"
   ```

   The reply key binds the exact document and checked input row. A stale key, new field, invented quote or bad index fails the entire merge; no partial result is published. Move the invalid reply aside and keep its row outstanding. If retried later, collect successful replies and rerun against the **same base**, into a fresh output. The normal objective schema is preserved. KEEP/EDIT rows remain DRAFT. UNSURE requires a reason and leaves the row AMBIGUOUS. A human can inspect the original, split missing clauses, address coverage gaps, and use the standard `ja_objectives.py check` flow for their separate review. Counts of accepted replies describe processed proposals, not correctness, real SILS testability, or coverage.

### Reply contract

Return exactly one of the three objects in the prompt. `fields` is a sparse replacement: omitted fields are kept, `[]` explicitly clears that field. Entries are zero-based evidence numbers, or `{"at":0,"quote":"exact substring"}` if only part of a quotation should apply. The checker reopens the original Word file and validates all resulting citations. It does not prove a Japanese paraphrase is semantically equivalent.
