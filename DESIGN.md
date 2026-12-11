---
version: alpha
name: Test Platform
description: A compact LAN testing console for tracking runs, editing matrices, and reviewing evidence.
colors:
  primary: "#5E6AD2"
  on-primary: "#FFFFFF"
  primary-hover: "#505BC0"
  primary-pressed: "#454FAD"
  light-canvas: "#F7F8FA"
  light-surface: "#FFFFFF"
  light-subdued: "#FCFCFD"
  light-border: "#E3E5E8"
  light-text: "#17181C"
  light-accent-text: "#4B57C2"
  dark-canvas: "#0B0C0E"
  dark-surface: "#141518"
  dark-subdued: "#191B1F"
  dark-border: "#26282E"
  dark-text: "#EDEDEF"
  dark-accent-text: "#8B96F0"
  dark-danger-text: "#FF929A"
  dark-running-text: "#8BC3EE"
  code-surface: "#0C0D10"
  code-text: "#D4D4D4"
typography:
  caption:
    fontSize: 12px
  compact:
    fontSize: 13px
  body:
    fontSize: 14px
    lineHeight: 1.5
  section-title:
    fontSize: 16px
  metric:
    fontSize: 20px
  page-title:
    fontSize: 24px
    fontWeight: 650
rounded:
  mark: 2px
  compact: 6px
  control: 8px
  panel: 12px
  pill: 999px
spacing:
  xxs: 4px
  xs: 8px
  sm: 12px
  md: 16px
  lg: 20px
  xl: 24px
---

# Test Platform

## Overview

The console helps engineers answer three questions quickly. What is running? What needs a decision? Where is the evidence? A layered canvas, thin borders and compact tables give status and test data room to stand out.

[design-system.css](app/static/css/design-system.css) defines the shared tokens and primitives. All application stylesheets in `app/static/css/` consume the shared color, typography, radius, elevation, and backdrop tokens, enforced by static CSS invariant tests.

## Colors

Light/dark mode (`html[data-theme]`) and color family (`html[data-color-theme]`) are independent preferences. Indigo is the default. Gofun, Yuzu, Tetsusabi, Sakura, Aotake, Ayame, Asagi and Yūnagi each have four original reference pigments and a set of contrast-tested light/dark surface and ink roles in [appearance-palettes.css](app/static/css/appearance-palettes.css). Pages consume roles, not swatch hex values. The neutral paper/white treatment belongs to default Indigo, not to all nine families.

Choose one paper family per palette. Use it for the page, cards, wells, table headers and fields; separate those layers by lightness, not by alternating unrelated fills. A primary action, the compact palette control, keyboard focus and the 3 px current-location marker can take stronger pigment. The active navigation chip keeps one of the four reference colors. In dark mode the paper becomes an ink wash and the action and focus colors lift; the rail marker stays dark on that same light chip.

| Palette | Quiet paper | Accent relationship (approximate light-mode OKLCH hue angles) |
| --- | --- | --- |
| Gofun · 胡粉 | Oyster parchment | Analogous: cedar action 135°, lichen focus 105°, bronze marker 74°. The almost-neutral reference paper is not a hue anchor. |
| Yuzu · 柚子 | Citrus pith | Complementary: olive-citron action 100°, violet focus/marker 280°. Reserve lemon yellow for the active chip. |
| Tetsusabi · 鉄錆 | Brushed blue steel | Complementary: rust action 44°, steel-blue focus/marker 224°. Keep copper off the chart and table backgrounds. |
| Sakura · 桜 | Blush paper | Analogous across 0°: rose action 355°, cool plum focus 328°, warm petal marker 21°. |
| Aotake · 青竹 | Bamboo leaf | Analogous: leaf action 161°, cool teal focus 184°, young shoot marker 138°. |
| Ayame · 菖蒲 | Lavender mist | Analogous: iris action 301°, blue-violet focus 277°, plum marker 326°. |
| Asagi · 浅葱 | Water blue | Complementary: blue-green action 202°, terracotta focus/marker 24°. |
| Yūnagi · 夕凪 | Dusk indigo | Triadic: violet-blue action 290°, sea-green focus/marker 170°, apricot active chip 50°. |

These angles describe sRGB pigments after gamut mapping, not a conformance formula or a score for taste. Do not count a near-grey as an accent because its conversion happens to return a hue. Palette surface and ink tokens use concrete sRGB values usable by native CSS and canvas. Check [WCAG text contrast](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html) on the final sRGB pair (4.5:1 normal, 3:1 large), and [non-text contrast](https://www.w3.org/WAI/WCAG22/Understanding/non-text-contrast.html) for necessary control boundaries, focus and graphical marks (3:1). Verify real pages and states in addition to token arithmetic.

Use `--bg` for the page, `--surface` for panels and `--surface-2` for quieter containers and table headers. Use `--surface-field` for text-entry faces; use `--surface-nav` with its paired rail ink inside navigation. Use the subtle `--border` for decorative dividers and `--border-strong` for meaningful boundaries such as text inputs. Keep `--backdrop` for modal and drawer scrims, and the `--shadow-*` tokens for elevation.

Use `--brand` for primary actions, `--brand-text` / `--brand-text-hover` for links, and `--brand-ring` for focus. Use `--text-on-brand` for type/icons on filled brand controls; a pale dark-mode accent needs dark ink. Use `--text-on-solid` only over verified semantic fills such as `--danger-solid`.

Keep status fills, text colors and chart series independent. Pair the `--ok-*`, `--warn-*`, `--danger-*` and `--run-*` text and soft-fill tokens and include a status label. Use `--danger-solid` with white text for destructive confirmations. Charts read concrete `--chart-*` values so JavaScript can use the same palette.

Logs, raw output and the JSON editor intentionally stay dark in both themes by setting `color-scheme: dark` alongside an explicit `--surface-code` background, `--surface-code-gutter`, `--text-code` / `--text-code-muted`, and the fixed `--code-*` syntax/log palette (`--code-key`, `--code-string`, `--code-number`, `--code-keyword`, `--code-warn`, `--code-error`, `--code-fail`, `--code-pass`). Univer transforms CSV evidence tints for its own dark mode, so pass the fixed non-themed `--ut-mark-mismatch` and `--ut-mark-branch` values defined in [lanmatrix-ut.css](app/static/css/lanmatrix-ut.css).

## Typography

Inter and JetBrains Mono are served as local, variable Latin WOFF2 subsets from [the fonts directory](app/static/fonts). CJK uses the system stack, including PingFang SC and Microsoft YaHei. Use `--font` for interface copy and `--mono` for code, test IDs, SQL/table views, keyboard caps and logs (do not repeat raw `ui-monospace` stacks in component rules). Align comparable numbers with `tabular-nums`.

Use `--font-xs` for labels and metadata, `--font-sm` for dense tables, `--font-base` for body and normal controls, `--font-lg` for section titles, `--font-xl` for card metrics and `--font-page` for page headings and headline KPIs.

## Layout and Shape

Prefer the shared 4px spacing scale. Use `--radius-xs` (6px) on small tags, badges and segments, `--radius-sm` (8px) on controls, `--radius` (12px) on panels and dialogs, and `--radius-pill` (999px) on state labels and switches. Reserve `--radius-mark` (2px) strictly for compact data bars, remote-collaboration selection frames and cursor tags, and use `50%` circles for avatars and status dots. Keep the page heading, controls and main data in reading order. Give wide tables a local scroll region.

## Components

| Component | Existing pattern | Design rule |
| --- | --- | --- |
| Navigation | `.side`, `.topbar`, `.nav` | Identify the current destination with a soft accent fill and readable accent text. |
| Actions | `.btn`, `.btn.primary`, `.btn.small` | Use one primary action per action group. Use a labeled secondary button for related actions. |
| Test data | `.dt`, `.dt--compact`, `.table-scroll` | Use compact rows only where additional density helps comparison. Keep headings and status labels visible. |
| Status | `.pill`, `.st-*`, `.tag` | Use labeled pills for execution states and tags for metadata. Keep execution and review verdicts distinct. |
| Panels and dialogs | `.tablecard`, `.panel`, `.lm-dialog`, `.lmui` | Use the shared surface and panel radius. Pair destructive actions with an explicit label. |

## Accessibility and Offline Use

Check normal text at 4.5:1 and large text (24px, or 18.66px bold), informative marks, control boundaries and keyboard focus at 3:1 against their actual backgrounds. Run `node --test frontend/tests/appearance-contrast.test.cjs` for the 18 palette/mode combinations, including statuses on their own fills, chart marks on selected lanes, dark logs and the original indigo. The same test rejects near-white named surfaces and collapsed role layers using perceptual color distance. This is a numeric token gate, not a substitute for checking actual pages with data, mounted sheets and responsive layouts. Respect the saved theme and the operating-system preference used for initial display. Keep runtime fonts and other assets local.

## Implementation

Reuse existing primitives before adding page-specific CSS. Prefer shared tokens for new interface text, surfaces, corners and status colors. Check changes in the workspace, projects and task tables at desktop and narrow widths. Confirm that the matrix editor and CSV evidence sheet retain their own sizing and theme behavior.

## Prompt for UI Changes

Build for the Test Platform LAN testing console. Consume the shared light/dark surface and brand roles (indigo is the default), and pair every test status with a text label. Reuse the 8px controls, 12px panels and compact tables. Make the test evidence and the next available action easy to find.
