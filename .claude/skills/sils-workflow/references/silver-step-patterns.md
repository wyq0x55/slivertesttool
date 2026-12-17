# Silver Native Step & Library Engineering Patterns

Use this reference alongside [the workflow playbook](tool-driven-workflow.md) when authoring `const`, `io`, `lib`, and `test` procedures in Japanese SILS projects.

---

## 1. Native `steps_doc` & `lib_stb` JSON Contract

Every runnable `test` procedure (`steps` field) and reusable `lib` subroutine (`lib_stb` field) shares one structured JSON schema:

```json
{
  "input_signals": [["Display Label", "exact_io_path"]],
  "expected_signals": [["Display Label", "exact_io_path"]],
  "steps": [
    {
      "no": 1,
      "purpose": "前提条件の確認",
      "operation": "Initialize system guards and cold-boot defaults",
      "subroutine": "SystemInit",
      "args": null,
      "inputs": [],
      "expecteds": [],
      "timing": "-"
    }
  ]
}
```

- **Slot 2 is verbatim `io_path` (not `io_name` alias):** Every `["Display Label", "silver_path"]` pair in `input_signals` and `expected_signals` passes slot 2 (`silver_path`) **verbatim** to the Silver runner. Never put a logical alias (`io_name`) in slot 2 when `io_name != io_path`; always copy the exact Silver variable path (`io_path`) verified in `project context PID` / deployed `.sbs`.
- **Serialize `lib_stb` as a JSON string when writing `lib` rows:** When creating or patching a `lib` row via `silver-cli call items.create_item` or `items.patch_item`, encode `lib_stb` as a JSON **string** (`json.dumps(...)` inside the request JSON), never as a raw nested JSON object. Do **not** pass JSON object text via `silver-cli row set --set lib_stb=...`, because `--set` auto-parses valid JSON into a `dict` that the server stringifies with Python `str()` (producing single-quoted Python repr and causing `"Invalid lib_stb JSON"` during `task run`).
- **Strict parity between header arrays and step tokens:** Every signal token inside `steps[i].inputs` (of form `<label>(<const_or_value>)` or subroutine call arguments) must resolve against `input_signals` -> `io` `modify()` / `const`, and every token inside `steps[i].expecteds` must resolve against `expected_signals` -> `io` `output()` / `const`.
- **Keep parentheses `(` `)` out of signal display labels:** Because step tokens use `<label>(<expr>)` delimiter syntax, avoid parentheses inside `input_signals` / `expected_signals` slot-1 display labels (use underscores `_` instead) so labels never collide with token parsing.
- **`operation` is a comment:** Keep Japanese/English step explanations clear, but never rely on prose in `operation` to drive signals or checks. Signal mutations live solely in `inputs`/`subroutine`, and assertions live solely in `expecteds`.
- **Step ordering rules:** Increment `no` sequentially (`1, 2, ...`). Separate initialization (`前提条件の確認`), trigger/stimulus (`トリガ入力`), and check (`結果確認`) rows cleanly rather than stuffing uninitialized writes and assertions into a single arbitrary row.

---

## 2. Initialization Hoisting & Sequencing Pattern

In real Synopsys Silver execution, `isinit=True` startup libraries follow the runner's `pre_init` / initial-condition discipline:

1. **Cold-start initialization step (`step 1`):** Call the project's shared `isinit=True` startup library (`lib_func`) to pin all external guards, faults, CAN triggers, and stimulus counters to clean defaults, with `expecteds: []` and `timing: "-"`.
   - **Initialize periodic health-monitor and fail-safe inputs, not just software flags:** In integrated ECU+algorithm SILS models, also drive supply/battery voltage rails (accounting for pre-division scaling in the ADC driver), internal regulator voltage channels, temperature sensors, and communication keepalive flags to verified nominal operating ranges from source thresholds. Otherwise, delayed under-voltage/sensor fault debounce timers (such as a 5 s latch) can silently shut down the active state machine mid-run on longer multi-second scenarios while falsely passing short `expect == 0` checks.
2. **Post-init readiness assertion (`step 2`):** Assert initial SDK/RFIC/system readiness states (with explicit `N s 以内` / `N ms 以内`) **before** applying wakeup or sensing triggers. Never assume frame-0 state before initialization completes.
3. **Mode/sensing enable trigger (`step 3`):** Apply mode-transition stimulus via CAN/hardware `io` (or a dedicated shared `lib`), verify mode acceptance and power-up readiness **before** the algorithm's startup gate expires.
4. **Test stimulus (`step 4+`):** Apply stimulus via real `modify()` hooks or parameterized `lib` calls. Where multi-point or multi-signal geometry matters, verify intermediate pipeline acceptance counters right after stimulus application.
5. **Timed buffer window (`N s 維持` / frame counter check):** For sliding-window or debounce algorithms (`K` frames at period `T_ms`), hold or wait cleanly past `(K + 1) * T_ms` (or assert frame counter `>= threshold` using a verified `const`) before checking the downstream decision output.
6. **Final requirement assertion:** Assert both the internal decision state and its external CAN/actuator output using spec/macro constants.

---

## 3. Parameterized vs. Fixed `lib` Subroutines

Reuse recurring setup and trigger blocks cleanly without duplicating long step arrays across cases:

- **Fixed shared `lib`:** Best for deterministic whole-project cold-boot (`isinit=True`) or single-mode activation sequences where all signal values are fixed (`lib_para: ""`, `args: null`).
- **Parameterized `lib`:** When multiple cases need the same multi-signal pattern with varying counts, coordinates, CAN flags, or frame limits:
  - Declare formal parameters in `lib_para` (matching project `lib` column convention) and reference those formal parameter names inside `lib_stb.steps[].inputs` / `expecteds`.
  - Invoke from test cases with `subroutine: "<lib_func>"` and concrete `args` matching the declared formal parameter order.
  - Keep startup `isinit=True` separate from mid-test stimulus helpers; never mark a mid-run fault-injection helper `isinit=True`.

---

## 4. Unit-Scaling, Macro Encoding & `.sbs` Verification Checklist

Before saving `const` or `io` rows on the platform:

1. **Trace unit conversion at the injection point:** Read the exact C statement in `test_env` (`overwrite/`) and `product_src` that scales each SILS hook variable (for example raw integers divided by `10000` for `0.1 mm -> m`, fixed-point scaling, or signed/unsigned casts). Never guess metric units from intuition.
2. **Ground every numeric constant:** Every `const` value must cite either the exact `Specification/` clause or the `#define` / `enum` declaration (`file:line`) implementing it.
3. **Check deployed `*.sbs` symbols, not static locals:** Verify the symbol exists as `modify(...)` (for inputs) or `output(...)` (for expecteds) in the active model's deployed `.sbs` file. Static C locals (`static uint8 ...`) or unexported globals cannot be observed unless exported via `output()` in `.sbs`. Exported C structs (`struct_var.member`) and C arrays (`array_var[0]`) declared via `modify()` / `output()` in `.sbs` can usually be addressed directly in `io_path` without rebuilding the model for scalar wrappers (always confirm on a real Silver run).
4. **Match `io` directions strictly:** Never put an `output()`-only port in `inputs`, and verify writable `modify()` hooks actually survive periodic task overwrites (`overwrite/` runs in the right call order relative to the product step function).

---

## 5. Timing Operators & `jdgrslt` Discipline

- **`N ms 以内` / `N s 以内`:** Passes as soon as all `expecteds` hold within `N` time units and advances cleanly.
- **`N ms 維持` / `N s 維持`:** Enforces continuous satisfaction over the entire hold window. Use `維持` when the specification requires stability across `M` frames or holds previous output across a suppression interval.
- **Reading `task failures`, `task log`, and `jdgrslt`:**
  - `status=passed` AND `jdgrslt` overall verdict `PASS` -> genuine **Grade A `PASS`**.
  - Execution timeout, killed process, or truncated `jdgrslt` before the final verdict (`verdict=UNKNOWN`) -> **NOT PASS** (treat as `FAIL` / incomplete evidence and inspect `task log` for deadlock, missing trigger, or unregistered symbol).

---

## 6. Non-Testable (`不要`) & Duplicate (`ID;;<canonical>`) Formatting

Only after confirming project disposition policy with the user:

1. **Never overwrite unrelated columns:** Read back `case show PID TEST_ID` first and update both `description` and `remark` together in one `silver-cli case set PID TEST_ID --set description=... --set remark=... --confirm` command so neither field is silently wiped.
2. **Duplicate objectives:** Reference the canonical representative test ID (`ID;;<canonical_id>`) and explain why their runtime behavior and assertions are identical.
3. **Out-of-scope / non-testable objectives (`不要`):** Cite the exact `file:line` compile switch (`#ifdef`), disabled calibration flag (`PARA.*`), naming-only clause, or hardware-physical constraint showing why the active model cannot exercise the requirement. Never invent dummy steps to inflate pass counts.
