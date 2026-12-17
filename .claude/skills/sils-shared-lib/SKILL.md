---
name: sils-shared-lib
description: Design, reuse, and extract shared SILS procedures (isinit startup setup, mode transitions, and parameterized stimulus/fault helpers) across local-Qwen Silver authoring and offline shared_lib extraction. Use for shared setup, repeated test sequences, 共通手順, 重複手順, or building/refactoring const, io, and lib backbones.
---

# Reuse Shared SILS Procedures (`lib` / `const` / `io`)

## Primary Mode: Tool-Enabled Shared Backbone & Parameterized `lib` Authoring

When authoring with Pi + local Qwen and `silver-cli` (follow [sils-workflow](../sils-workflow/SKILL.md) and [silver-step-patterns](../sils-workflow/references/silver-step-patterns.md)):

1. **Read current platform pools first:** Run `silver-cli project context PID` so you reuse existing `const`, `io`, and `lib` rows rather than creating conflicting duplicates.
2. **Design reusable project building blocks early:**
   - One dedicated cold-start initialization library (`isinit=True`, zero expecteds, `-` timing) that clears faults, pins defaults on `modify()` ports, **and drives periodic health-monitor / fail-safe inputs** (supply voltage after ADC divider scaling, internal regulator rails, temperature channels, and keepalive flags) into verified nominal operating windows so delayed fault timers do not shut down multi-second tests.
   - Dedicated mode/trigger libraries (wakeup/sensing request, fault suppression) checked on real Silver.
   - **Parameterized stimulus libraries (`lib_para`):** When multiple cases vary only by thresholds, point counts, CAN flags, or frame counts, expose formal arguments in `lib_para` and invoke the shared subroutine from `steps` with explicit `args` rather than cloning nearly identical `lib` rows.
3. **Persist safely and live-verify:** Create new `const`/`io` rows with `call items.add_pool_entry` (since `row set` only updates existing rows), and create or patch `lib` rows via `call items.create_item` / `items.patch_item` with `lib_stb` encoded as a **JSON string** (`json.dumps(...)`, never a raw nested dict or `row set --set lib_stb=...`, which stores Python `str()` repr and triggers `"Invalid lib_stb JSON"` on `task run`). Always put verbatim Silver `io_path`s (not logical `io_name` aliases) in slot 2 of `input_signals`/`expected_signals`, verify via `--dry-run` -> `--confirm` -> `project context PID` readback, and run real Silver before replicating callers across waves. Respect `409 COLLAB_ACTIVE` locks.

---

## Optional Offline Exact-Block Extractor Mode (`python -m sils_workflow.shared_lib`)

When refactoring checked offline native packets (`python -m sils_workflow.flow`) between native generation and publication, keep private evidence outside Git. The offline extractor is deterministic and does not infer business values, log into SilverTool, or execute Silver:

1. Use [the native procedure workflow](../../../docs/sils-native-procedures.md) independently for each blank target row. Require the exact Pi + company-local Qwen high response, receipt, prompt, identity and successful native validation for each. Do not use an example project's answer, a design draft, a changed reply or unverified model output. Resolve missing target I/O, constants and other prerequisites first. Pause the individual inline writes while factoring.
2. Run the batch command below. The five arguments after **each** `--case` are the unmodified inputs of that row's native check. All captures must agree on server, target, resources and signal dictionary. Do not mix projects, repeated target identities, book-scoped I/O or multiple versions. Keep output outside Git.
3. Compare `plan.json` and the library bodies locally. Shared blocks refer to the same signals, values, comparisons, timing and text in the same order. Only process calls are introduced. Never infer a parameter, promote a prefix to `isinit`, move a reset earlier, or replace similar but different checks. Default minimum: two consecutive active steps in at least two distinct cases. Use `--min-steps 1` if one recurring operation (for example a wide setup row) belongs in the library. Existing calls, arguments and inert rows break a run. The tool selects non-overlapping blocks, longest first, up to 64 steps per block, 256 cases and 8192 steps per batch. It keeps unaffected top-level step numbers and records the original and nested step numbers for every call. Library detail and failure labels will differ from inline logs.
4. Follow the status below. A plan, a creation body and a case patch are **not** authorization or proof of persistence. Do not bypass human approval, project policy, collaboration locks, or user scope. Never replace an existing authored procedure.

```powershell
$cases = @(
  '--case', "$A/capture.json", "$A/packet.json", "$A/reply.json", "$A/wire.json", "$A/prompt.txt",
  '--case', "$B/capture.json", "$B/packet.json", "$B/reply.json", "$B/wire.json", "$B/prompt.txt"
)
python -m sils_workflow.shared_lib @cases --out "$Private/plan"
```

- **NO_COMMON_BLOCK**: retain the original checked native plans. Never insert a dummy helper to meet a count.
- **NEEDS_LIBRARY_READBACK**: check each `lib-N.create.json` and the project identity. Recheck that the key and name are free in the live context. Only where separately authorized, dry-run and confirm each exact new library once with the official CLI. Do not update same-name rows. Capture each target again by ID via `native_procedure capture`; append one `--after` per case, using the **same** original `--case` inputs and extraction options. The only acceptable delta is the specified new library set. A changed version, resource, function body or unrelated field stops the batch.
- **READY_FOR_AUTHORIZED_CLI_WRITE**: an exact existing process may already satisfy the request. Otherwise the required new libraries were checked against fresh captures. Use only the generated `case-IID/case.patch.json` on its matching target item and original version; unchanged cases have no replacement patch. Recheck the live context, then follow the [official dry-run, confirmation and readback instructions](../../../docs/sils-native-procedures.md). For `native_procedure verify` use the capture **after library creation, before the case PATCH** as `--before`, the subsequent server capture as `--after` and `case-IID/result.json` as `--result`. A conflict or uncertain response means stop and read back; writes are independent, not an atomic batch.

```powershell
# Only for approved new resources; repeat for each reviewed create body.
python -m silver_cli call items.create_item --url "$Url" --param "project_id=$Target" --json "@$Private/plan/lib-1.create.json" --dry-run
# After authorized confirmation and fresh captures:
python -m sils_workflow.shared_lib @cases --after "$A/fresh.json" --after "$B/fresh.json" --out "$Private/ready"
```

Report library additions vs reuse, callers, verified writes and any unresolved cases separately. The generated result identifies the original Qwen receipt and step citations; the rewritten document is a proven structural transformation, not a new model response. Report neither model binding nor test success from this workflow.
