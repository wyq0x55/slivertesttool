# Validation-project field handoff

Use this optional final step of `sils-test-matrix` only when the deliverable is a validation-project matrix. This follows platform field metadata, not the physical cells, styles or formulas of an Excel workbook. The review matrix and its evidence, the stage-1 extraction and the independent generation stay unchanged. This helper uses only local JSON and Python 3.10+. It is not a field migrator, row importer, or Silver runner.

1. **Select the template.** On the explicitly selected server, read only the human project's identity and field definitions, never its rows, steps, models or dashboard. Use the **same numeric project ID and server** for both reads, no sheet filter. Save each CLI JSON response as UTF-8 in a private working directory and pack it locally:

   ```text
   python -m silver_cli call projects.get_project --param project_id=REFERENCE_ID --url SERVER
   python -m silver_cli call fields.list_fields --param project_id=REFERENCE_ID --url SERVER
   python -m sils_workflow.field_handoff capture --server SERVER --project-id REFERENCE_ID --identity identity.json --fields fields.json --out human-fields.json
   ```

   Use trusted LAN HTTP only with existing authorization. The helper accepts the two specific metadata response shapes, strips the project description/owner and keeps only ID/code/type and definitions. Generate content through the designated local model and Skill independently of human answers; a digest proves consistency, not provenance or approval. This pilot supports a plain Silver project, not a per-book or UT matrix.

2. **Map by stable field key, not by label or column number.** The following is a synthetic `mapping.json` shape. Use the actual matrix project ID and document hash from the independently generated `matrix.json`. Supply a unique validation ID for every objective in this document; do not use human case IDs or assume objective IDs are stable between versions. `reference_id`, `reference_code` and `target_code` are independently selected. Database field IDs are *not* portable.

   ```json
   {
     "reference_id": 101, "reference_code": "REFERENCE", "target_code": "VALIDATION",
     "matrix_project_id": "independent-study", "document_sha256": "<64-lowercase-hex>",
     "bindings": {"test_id": "validation_id", "purpose": "purpose_ja", "upper_req_id": "requirement_id"},
     "case_ids": {"objective-in-this-document": "V-001"}
   }
   ```

   `test_id` is required for row identity. `purpose` and `upper_req_id` are optional, explicit bindings: include them only if the reference uses these keys with these meanings. Check the meaning of requirement IDs; identical field names do not equate different requirement namespaces. The pilot does not infer bindings for other fields, except the fixed working fields in the explicit Japanese layout below. Human field labels, types, options, order, active/required/read-only/system flags, defaults, help and validation rules pass through as definitions. Unknown metadata and ambiguous ordering fail closed. No template rows, formulas, human answers, results, executable procedures, users or defaults are copied into candidate rows.

3. **Prepare the draft using private local files.** See “Japanese working matrix” below for the four working fields and configurable IDs.

   ```text
   python -m sils_workflow.field_handoff prepare --server SERVER --reference human-fields.json --matrix matrix.json --mapping mapping.json --out new-field-plan.json
   ```

   `definitions` is the canonical field contract, including inactive definitions. `columns` gives the active ordered keys per sheet, and each `preview` row follows exactly that sheet's column order. Empty means unsupported, **not an instruction to write null**. Const, IO and Lib data remain empty; their column definitions are still captured. `review_index` ties each validation case to the independent matrix row by its digest. Keep evidence, code positions, testability, draft steps and any later comparison under these private review identities, beside the original `matrix.json` / `procedures.json`; do not turn them into canonical fields or native steps. Unlike the platform, which enforces enum membership on selection fields, the handoff also respects any declared enum/options on mapped text fields. Missing required values, out-of-domain values, malformed option domains, forbidden control characters and unsupported mapped validation rules block handoff (a preview can still exist).

4. **Check afresh before a separately authorized import.** Repeat the two read-only calls and the local capture from step 1 for both the same reference and the intended validation target on the same server. Run:

   ```text
   python -m sils_workflow.field_handoff check --server SERVER --reference fresh-human.json --target fresh-validation.json --target-id VALIDATION_ID --matrix matrix.json --mapping mapping.json --plan new-field-plan.json
   ```

   A nonzero exit means **stop**: the inputs drifted, the target has missing/extra/changed definitions (including disabled ones), or a row is blocked. If the target has no fields, there is no match. Report the differences, do not repair the project. When the captures match, `SCHEMA_MATCH_REVIEW_ONLY` means only that the supplied snapshots and local preview agree; it is not authorization or evidence of successful import. The fields endpoint does not include the owning project ID in its response. Two arbitrary local files cannot prove a common source: do not use unverified captures. The helper cannot authenticate a saved capture or lock the live service. If an import is separately requested, use the authorized endpoint and its normal concurrency/permission checks; stop and reconcile on conflict. For a future, explicitly requested **new empty project**, present the proposed definitions separately; only provisioning authorized for that fresh target may apply them. No human rows or review-only columns belong in the new schema. For existing projects with populated custom columns, leave the project untouched and present a separate migration dry run only if asked.

## Japanese working matrix: categories, viewpoints and IDs

For a matrix using the Japanese working convention, add `work_layout` to the same mapping. The canonical test fields must contain the writable keys `category` (テスト区分), `category_name` (テスト区分名), `viewpoint` (テスト観点), `test_no` (テスト番号), and `test_id` (テストID). Keep their actual labels and order from the captured template. Use the `test_id` binding above; the four working fields are bound automatically.

Choose one ID policy:

- **Existing target rows:** keep the reviewed top-level `case_ids` map, one unique original string per objective, and omit `work_layout.id_format`. Even if sorting or classification changes, `"00-X9"` stays with its objective. Pin `test_numbers` when the numbering must also remain fixed. Do not infer existing IDs from row positions.
- **New IDs:** omit `case_ids` and use `work_layout.id_format` as below. A mixture of the two policies or partial ID coverage stops the preview.

For the [native handoff](../.claude/skills/sils-workflow/SKILL.md), a prepared preview is not a live row. Match the four populated working fields to the actual selected target item. Its mapped non-null purpose and upper requirement must also match the reviewed objective. A mismatch is a review stop, never permission to repair the target automatically.

```json
{
  "id_format": "SIL-{category:03d}-{test_no:03d}",
  "categories": {"3": "入力判定", "7": "状態遷移"},
  "classifications": {
    "objective-a": {"category": 3, "viewpoint": "判定しきい値の境界"},
    "objective-b": {"category": 7, "viewpoint": "無効入力からの復帰"}
  }
}
```

- Take category codes/names and the ID format from the operator or approved project rules. Do not guess from column labels or copy completed human tests. Pass the approved categories, any declared viewpoint options, and the independently checked objective IDs, Japanese purpose and evidence into Pi Agent with the designated local model and this Skill. Ask for the **classifications object only**, one entry for every objective. Propose a concise Japanese behavior/condition as each viewpoint, not the full purpose or a SILS result. If evidence cannot select an approved category/viewpoint, return `null` for the unsupported value so the handoff rejects the draft and reports the affected objective. Do not ask the model to assign case numbers, rename categories, or format IDs.
- The formatter numbers within each category in source matrix order, starting from 1 (or explicit `first_test_no`) and outputs rows by category then number. IDs use both placeholders exactly once. Use `{category}`/`{test_no}` or zero-pad with `:01d` to `:06d`. For example, `{category:03d}{test_no:03d}` produces `003001`; `SIL-{category:03d}-{test_no:03d}` produces `SIL-003-001`. Zero-padding is a minimum width; IDs must be unique strings. Where a revision needs existing case IDs retained, supply a reviewed `test_numbers` object keyed by the **current document's objective IDs**, pinning every number, with the same ID format and category membership. Reconcile retained assignments using reviewed cross-version identities (not raw objective IDs); no refresh or automatic renumbering of a live project.
- The result is an offline matrix only. Reject missing classifications, unknown categories, duplicate numbers/IDs, incompatible definitions and out-of-domain viewpoints. Keep evidence and procedures separate. A custom ID here does not change the platform's native workbook exporter, which currently generates IDs from prefix + 3-digit category + 3-digit number.

Append `--csv new-matrix.csv` to `prepare` for a UTF-8 review CSV in canonical order, alongside lossless JSON. No CSV is emitted on a blocked preview. Spreadsheet programs may infer types from CSV; import テストID as text to preserve leading zeros, or read the JSON. Cells that start like formulas are escaped in the review CSV, not altered in JSON. Neither output writes to a project.
