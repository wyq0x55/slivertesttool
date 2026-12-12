# Appearance verification on real pages

Run this gate from the repository root. It starts a fresh, password-protected PostgreSQL instance on a random loopback port, creates only synthetic projects and runs, and serves the real Flask routes, templates, CSS, JS, fonts and vendored bundles to a fresh Chromium/Edge profile. No production DSN, model, proprietary project, Silver runner, or browser profile is used. No projects are submitted for execution.

## Run

Requirements: the project's Python dependencies, an unprivileged PostgreSQL installation with `initdb` and `pg_ctl`, a supported local Playwright installation available to Node, and Edge (or set `APPEARANCE_BROWSER=chrome` for Chrome). No additional npm dependencies are needed by the application.

```powershell
# From the repository root; substitute paths on your machine.
$env:PYTHON = (Resolve-Path .venv/Scripts/python.exe).Path
$env:PG_BIN = 'C:\Program Files\PostgreSQL\18\bin'
$env:NODE_PATH = 'C:\path\to\playwright-installation\node_modules'
$env:APPEARANCE_REPORT = Join-Path $env:TEMP 'silver-appearance-routes.json'
node frontend/tests/browser/appearance-routes.cjs
```

The default matrix is **every registered scenario × all nine presets × light and dark × 1280, 390 and 320 CSS pixels**. Every discovered full page in `app/templates/lanmatrix` must have a scenario, and every setup must reach its expected visible UI. A failed visual assertion or a missing/redirected scene returns a nonzero process status. Focus indicators are sampled after CSS transitions settle. A known-bad 1:1 text fixture guards against a vacuous pass.

Environment variables for investigation:
- `APPEARANCE_SCENES`: regular expression on scenario names (e.g. `^silver-(matrix|imports|steps|curves|sbs)$`).
- `APPEARANCE_WIDTHS`, `APPEARANCE_MODES`, `APPEARANCE_COLORS`: comma-separated subsets.
- `APPEARANCE_ARTIFACTS` sets the output folder for full-page PNGs. The default samples desktop/light and phone/dark. Set `APPEARANCE_CAPTURE_ALL=1` to capture every requested width and mode, for example `APPEARANCE_WIDTHS=1280,1920` with `APPEARANCE_COLORS=default` for a desktop review. Viewports at least 1920 px wide use a height of 1080 px. Smaller widths use 800 px.
- `APPEARANCE_CAPTURE_COLORS=yuzu,sakura,aotake,asagi` selects presets for screenshots (default `default`). `APPEARANCE_CAPTURE_SCENES` restricts screenshots to a scene-name regex without limiting the checks. `APPEARANCE_REPORT` saves the exact scene, width, mode, palette and measured ratios/colors for failed selectors.
- For parallel local development only, `APPEARANCE_FIXTURE` may point to a **private directory from the fixture** (not a URL). Only its localhost origin is accepted. Its rendezvous file contains a temporary password. Do not publish it. When managing a separate fixture, create a `stop` file in its directory to shut it down. Normal runs start/stop their own fixture.

## Inventory and interpretation

| Surface | Real interaction or data |
| --- | --- |
| Anonymous and account | Login, registration, password change, personal tokens and notification panel. Keyboard checks open and close optional registration fields and the account menu. |
| Workspace and projects | Workspace tasks with and without selection, reviews, projects tab, appearance picker, list and create dialog with all three actual project types. |
| Administration | Accounts, task management, license/concurrency, AI settings, database browser with and without a selected table and SQL console with a keyboard check for its table list. |
| All project types | Dashboards, audit and membership under ordinary Silver, multi-book Silver and unit test. |
| Both Silver types | Actual Univer matrix, its Data ribbon to the import dialog, seeded task table, hover row then open real Univer procedure drawer, model manager, upload window, field settings, execution settings, AI drafts, trash. Multi-book registry contains a real synthetic book. |
| Silver detail | Synthetic output.csv and judge log enable the trace canvas and populated raw-data tab. Bundle text opens the SBS/CodeMirror editor. Additional scenes select a task and open model creation, upload options, audit filters, review policy and draft generation. |
| Unit test | Three indexed functions, unqueued filter, two batches, job selection, active generation and review, stage timings, manual revision, TestCSV editor, toolchain preset and paths, binding with MC/DC, advanced settings, rule catalog and manifest. Check incomplete binding, keyboard disclosures and desktop timestamp wrapping. No revision or job is submitted. |

The DOM probe composites CSS foreground, alpha layers and ancestor backgrounds before measuring luminance. It checks rendered direct text, placeholders and selected option text against 4.5:1 (3:1 for large text), visible text-field boundaries and selected native accent fills against 3:1, plus representative keyboard-focused controls against 3:1. Disabled or visually hidden content is not treated as an active label. Reports count measurements, not unique features or users. Whole-document horizontal overflow and modal viewport bounds fail the check. Local scroll inside wide matrices/tables is intentional. An unexpected redirect, absent canvas, missing raw-data table or unopenable UI is a failure, not a skipped pass.

Separate tests cover painted chart elements and the picker: `appearance-renderers.cjs`, `appearance-picker.cjs`, and `frontend/tests/appearance-contrast.test.cjs`. This route gate does **not** infer the color of glyph pixels on gradients/images or canvas pixels from CSS, test arbitrary user-authored spreadsheet colors, exercise every permission combination, or certify WCAG conformance. It includes normal application states and selected meaningful open/checked states; it is not a simulation of all possible CRUD, alerts, OS controls or hardware. Where a solid-color contrast cannot be determined, the result records an unresolved count instead of fabricating a ratio.

Desktop checks sample the active palette, MC/DC option, displayed job version and selected workspace rows. The workspace selection must stay at least 0.02 OKLab units from the header and 0.04 from the panel. These product thresholds keep selected rows distinct from the header tint and the lighter hover wash. Pointer checks also verify that a selected row retains its fill and edge marker, and disabled batch actions keep their appearance on hover.

### What the WCAG results mean

Use [WCAG 2.2 SC 1.4.3](https://www.w3.org/TR/WCAG22/#contrast-minimum) for text and [SC 1.4.11](https://www.w3.org/TR/WCAG22/#non-text-contrast) for identifying controls, their state and meaningful graphic marks. The gate compares the **unrounded** relative-luminance ratio, not the rounded number printed in a summary. It checks representative icon-only button strokes against the actual control surface, not the hidden SVG's ARIA label. Diagnostic fixtures test both sides of 4.5 and 3 with sRGB pairs separated by less than 0.001 in contrast; a white-on-white field separately verifies that a vendor class on the document does not exempt application controls. Hidden, inactive, decorative and user-agent-controlled details are not evidence of failure or success. Palette share, hue rotation and color harmony are not WCAG criteria.

Identity avatars on the project list, membership and administration screens are not silently omitted because their backgrounds are gradients. For each visible set of generated initials, the gate reproduces the browser's computed gradient on an isolated square in the same Edge process, using its composited backdrop. It reads **all physical pixels** of this paint and checks the lowest unrounded ratio to the specified text ink, including gradient interiors. This deliberately includes the extreme ends outside a clipped circular avatar. Known-bad witnesses include white initials on a bright mint gradient, and a ramp whose ends pass but middle fails. The report's `gradientAvatars` counts repeated visible samples and `gradientAvatarMin` records the minimum; unrelated images, arbitrary transparency effects and author-selected fills are not claimed as tested gradients.

The same raster check verifies visible text on the desktop login, registration and password panels across their entire background gradients, not just the color stops or the heading. Non-transparent intermediate layers do not qualify for this approximation. Reports separate `gradientAuthText` / `gradientAuthMin` from the avatar counts. These panels are absent on the small viewport by design.

The synthetic Silver and multi-book Silver task lists also require two distinct, **visible text** status labels for passed and failed rows; the colored dots are redundant (a narrow [SC 1.4.1](https://www.w3.org/TR/WCAG22/#use-of-color) witness, not a site-wide use-of-color or WCAG certification).

## Surface color is an independent acceptance condition

Passing foreground contrast on a white card does **not** establish that the theme was applied. The same live picker and routes also record the computed fills for all matching visible neutral page, nav, card/panel, field, HTML table, popover/dialog and editor-host elements in each layout where they exist. Required component witnesses must not silently disappear. The probe composites transparent layers through their actual ancestors, skips unsupported gradient/image pixels, and restricts a modal scene to its open dialog, not its obscured background. Reports include each unique measured RGB, its element count and a witness selector; a second nearly-white card may not hide behind a correctly themed first card. Painted canvas cells and application swatches are not proxies for each other; use the renderer gate for the native grid.

For the eight custom light presets, each sampled neutral surface must be at least 0.035 away from white in OKLab; this product threshold detects the previous #fefcfc leak without forbidding pale ivory. Dark surfaces must not switch to a light sheet. At a fixed scene, width and mode, eight named presets must supply at least six different fills per observed role with an OKLab span of at least 0.065. Desktop project cards and nav additionally have to match different pigments from the actual reference, and their page/card layers must not collapse into a single paint. The neutral default is not forced to become colorful. This is a palette-regression rule, **not** a WCAG criterion. The 4.5:1 / 3:1 functional contrast checks remain separate. The executable includes negative controls for both a nearly white card and one identical tint repeated across eight themes.
