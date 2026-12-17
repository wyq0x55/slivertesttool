---
name: sils-procedure-draft
description: Author and verify Japanese SILS procedures with Pi + company-local Qwen using real source code, test-environment harnesses, silver-cli, and Silver execution, plus optional offline packet checks.
---

# SILS Procedure Authoring & Verification

Follow [sils-workflow](../sils-workflow/SKILL.md), [silver-step-patterns](../sils-workflow/references/silver-step-patterns.md), and [silver-cli](../silver-cli/SKILL.md) under company-local `local-qwen/qwen3.8-flash-next-iq3_s` (`thinking=high`, zero cloud fallback on private assets).

1. **Primary Mode (Tool-Enabled Pi + Local Model):** Acquire local or platform-synced (`silver-cli source pull`) codebases respecting read-only `product_src`/`specifications` vs editable `test_env`. Build and verify shared project `const`/`io`/`lib` (including `isinit=True` startup and parameterized `lib` helpers, storing `lib_stb` as a JSON string via `items.create_item`/`items.patch_item` and using verbatim Silver `io_path` in slot 2 of `input_signals`/`expected_signals`) first; author multi-step initialized procedures (never 1-step shells) in focused 3–5 case waves; persist via `silver-cli` (`--dry-run` -> `--confirm` -> readback); execute real Silver (`task run --wait`) and attribute failures honestly using Grade A/B/C reporting.
2. **Independent Oracles & Honest Scope:** Ground thresholds, encodings, unit scaling, and hold timings strictly in specs and verified C macros/`*.sbs` symbols. Keep external stimuli separate from internal latches; mark confirmed duplicates (`ID;;<canonical>`) or disabled/untestable cases (`不要`) with exact citations after scope confirmation.
3. **Optional Offline Packet Mode:** When explicitly running `python -m sils_workflow.flow` (`surface` / `native` / `check` / `verify`) for deterministic traceability receipts, follow [native-skill.txt](references/native-skill.txt), [native-protocol.txt](references/native-protocol.txt), and [surface-protocol.txt](references/surface-protocol.txt), keeping stored, runtime-proved, and Grade A executed states distinct.
