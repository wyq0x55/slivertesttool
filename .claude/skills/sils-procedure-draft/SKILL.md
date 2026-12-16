---
name: sils-procedure-draft
description: Author and verify Japanese SILS procedures with Pi + company-local Qwen using real source code, test-environment harnesses, silver-cli, and Silver execution, plus optional offline packet checks.
---

# SILS Procedure Authoring & Verification

Follow [sils-workflow](../sils-workflow/SKILL.md) and [silver-cli](../silver-cli/SKILL.md) under the approved company-local `local-qwen/qwen3.8-flash-next-iq3_s` (`thinking=high`, zero cloud fallback on private assets) route.

1. **Primary Mode (Tool-Enabled Pi + Local Model):** Read product code (read-only), specs, `*.sbs`, and `overwrite/` freely with tools; build and verify the shared project `const`/`io`/`lib` backbone first; author full initialized multi-step native procedures (never degenerate uninitialized 1-step shells); write via `silver-cli` (`--dry-run` -> `--confirm` -> readback); run real Silver (`task run --wait`) and attribute failures honestly using Grade A/B/C reporting.
2. **Independent Oracles & Honest Scope:** Derive thresholds, encodings, and timing solely from design specs and verified C `#define`/`enum` macros. Keep external stimuli separate from internal latches; mark redundant or revision-disabled cases `不要` with exact code/spec rationale rather than faking checks.
3. **Optional Offline Packet Mode:** When explicitly running `python -m sils_workflow.flow` (`surface` / `native` / `check` / `verify`) for deterministic traceability/replay receipts, follow [native-skill.txt](references/native-skill.txt), [native-protocol.txt](references/native-protocol.txt), and [surface-protocol.txt](references/surface-protocol.txt), distinguish stored vs runtime-proved vs Grade A executed states, and report outputs separately.
