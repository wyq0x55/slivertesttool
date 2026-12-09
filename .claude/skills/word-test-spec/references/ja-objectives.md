# Japanese objective extraction and textual review

`prepare DOCX --out NEW_DIR` writes `source.json`, `draft.json`, `coverage.json`. Copy the draft for semantic review; keep the intake unchanged. `check DOCX --draft REVIEWED_JSON --out NEW_FILE` recomputes the source inventory and validates every quote. It needs only the DOCX and reviewed list. Both commands are local and never overwrite existing outputs. The original version 1 `extract/search/get` bundle is unchanged.

## Inventory and scope

- The source identity is the Word basename, SHA-256 and `word/document.xml`. `P3` is the third top-level Word body paragraph, not page 3. `T2/R4/C3/P1` is the second body table, fourth row, third starting grid column and first paragraph inside that cell. Nested `Tn` segments identify nested tables. Indices start at 1 within the same parent and kind; blank paragraphs count toward positions.
- `source.json.units` holds visible text, structural role, nearest heading, record, source requirement ID, list metadata when available and representation gaps. Its `records` index links raw field text, including constraints, declared interfaces and upper references. Only vertical ID/adjacent-value plus description, purpose or expected-result fields form a recognized record. A horizontal glossary header is not an ID. Do not infer an omitted ID from a previous record. Header/cell/paragraph data outside such records remains in the inventory.
- DOCX body text uses the existing guarded XML/ZIP reader. Headers/footers, notes, unresolved drawings, field codes, changes and vertical merges have limitations; diagnostics indicate known omissions. Deleted and struck text is not revived. Embedded figures/equations are not interpreted as text. Numbering is not rendered and vertical merges are not filled down; never reconstruct a numerical condition from visual layout.
- Seeding is deliberately conservative. Japanese normative paragraphs and explicit condition/result clauses are candidates. A simple shared lead with parallel results or complete alternating condition/result pairs can split into multiple seeds. Nested or densely connected clauses may remain **one grouped draft**. A seed may also be contextual noise. Use the source to reconcile groups and add missing behaviors. The source is not limited to lines that happened to match a phrase.

## Objective row

All evidence is an exact, nonempty quote and a source-unit locator. `purpose_ja` may be restated in Japanese; `purpose_evidence` always cites the verbatim basis. Other fields are lists of citations, **not** free-form values. Keep numeric comparisons and their unit/scope intact. Optional `requirement_id_source` cites a prose ID not recognized as separate metadata, otherwise use null for an absent ID. Each objective ID is a local unique key, not a manufactured requirement ID.

A fictional example whose source paragraph reads `モードAの場合、表示要求Bを0にすること。`:

```json
{
  "id": "O-demo-1",
  "requirement_id": "REQ-DEMO",
  "purpose_ja": "モードAで表示要求Bを0にすることを確認する。",
  "source_refs": ["T1/R2/C2/P1"],
  "purpose_evidence": [{"ref":"T1/R2/C2/P1","quote":"モードAの場合、表示要求Bを0にすること。"}],
  "conditions": [{"ref":"T1/R2/C2/P1","quote":"モードAの場合、"}],
  "preconditions": [],
  "stimuli": [],
  "expected": [{"ref":"T1/R2/C2/P1","quote":"表示要求Bを0にすること。"}],
  "constraints": [],
  "interfaces": [],
  "references": [],
  "review_state": "TEXT_CHECKED",
  "issues": []
}
```

- `conditions`: a guard/state under which the requirement holds. `preconditions`: a separately stated initial or prior condition. `stimuli`: an explicit triggering event or input. Do **not** turn a guard into a test operation or assume an input needs to be forced.
- `expected`: independently grounded expected behavior. An unresolved “別紙参照”, general explanation or interface name alone is not an oracle. Keep the citation in `references` or purpose evidence and the expectation empty. If contradictory outcomes share a guard, neither is authoritative just because it occurs first; cite both and mark the ambiguity.
- `constraints`, `interfaces`, `references`: retain exact text separate from expected behavior. A dash/TBD is not a value. A declared absence explicitly stated in Japanese should remain as evidence, not be replaced by an assumed default. If constraints belong to a shared record, verify which branches they apply to.
- `review_state` is only about **text interpretation**: `DRAFT` for seeds/unchecked items, `TEXT_CHECKED` for a source-reviewed interpretation, or `AMBIGUOUS` with `issues` for unresolved readings. `text_findings` is derived again by the checker; e.g. `NO_STATED_EXPECTED_RESULT` is not a license to supply one. An unstated precondition can be normal.
- `source_refs` must include all cited units for this row. When splitting an objective, assign distinct row IDs, retain the same real requirement ID when applicable, and cite common qualifications on the appropriate branches. Do not mix unrelated source requirement IDs. Use a new `reviewed.json` rather than changing `source.json`.

## Coverage and delivery

`coverage` reports source role counts, unassigned body/requirement/unclassified-table refs, records without candidates and known source gaps. An untouched candidate remains `DRAFT`. Only use `dispositions` for a genuinely irrelevant/contextual source unit, e.g. `{"ref":"P4","kind":"NOT_A_REQUIREMENT","reason_ja":"改訂履歴の説明である。"}` (or `CONTEXT_ONLY`). Do not dispose an unanalysed objection, missing result, unsupported figure or ambiguous table as “not a requirement”. One paragraph reference alone does **not** prove all clauses, conditions, or pictures were captured. Report the gaps rather than equating the number of seeds with completed objectives.
