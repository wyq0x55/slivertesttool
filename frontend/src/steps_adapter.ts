/*
 * UniverStepsView — renders one test item's "steps" document as Univer Sheets,
 * as a drop-in replacement for the built-in step-detail tables
 * (js/lanmatrix/steps_editor.js — the "操作步骤明细" editor).
 *
 * Document shape (identical to the Test-Matrix codec):
 *   { input_signals:  [[name, path], ...],
 *     expected_signals:[[name, path], ...],
 *     steps: [{ no, purpose, operation, subroutine, args,
 *               inputs:[...], expecteds:[...], timing }, ...] }
 *
 * It exposes the tiny contract steps_editor.js needs:
 *   mount(host, opts) -> { setDoc(doc, viewOpts?), getDoc(): doc, engine }
 * steps_editor.js keeps ownership of the toolbar (add input/expected/step) and
 * of persistence: on save it pulls getDoc(), serialises and PATCHes the item's
 * `steps` cell through the normal optimistic-locked item API. Server stays
 * authoritative; this is purely an editing surface.
 *
 * Default layout (Silver test items): three worksheets in one workbook —
 *   "入力値"  : columns [名称, 路径]
 *   "期待値"  : columns [名称, 路径]
 *   "手順"    : [手順番号, 手順目的, 操作手順, サブルーチン, 引数,
 *               <one column per input signal>, <one per expected signal>,
 *               確認タイミング]
 *
 * A host may pass a different StepLayout in setDoc's view options: which step
 * fields frame the signal columns, and whether the signal names are editable
 * on their own sheets. With `signalSheets: false` only the 手順 sheet is shown
 * and getDoc() returns the signals given to the last setDoc() unchanged.
 */

import type { UniverDeps } from "./adapter";
import { toCellData, cellReadToText } from "./adapter";
import { CellTooltip } from "./cell_tooltip";
import { createConstResolver, type ConstResolver } from "./const_resolver";

export interface StepDoc {
  input_signals: any[];
  expected_signals: any[];
  steps: any[];
}

const SHEET_IN = "入力値";
const SHEET_EX = "期待値";
const SHEET_STEP = "手順";
const SCAN_ROWS = 500; // upper bound when scanning a sheet back into a doc

// [step field, column header, optional width in px]
type StepColumn = [string, string, number?];
export interface StepLayout {
  left: StepColumn[];    // step fields before the signal columns
  right: StepColumn[];   // step fields after them
  signalSheets: boolean; // signal names editable on the 入力値 / 期待値 sheets
  autoRowHeight: boolean; // grow a row to fit its multi-line step-field text
  freezeLeft: boolean;   // keep the left step fields visible while scrolling
  textCells: boolean;    // write body cells as text so "TRUE" / "00" are not reinterpreted
  commentField?: string; // display this field as separate, full-width comment rows
}
// One highlighted signal cell of the 手順 sheet (0-based step / signal index).
export interface StepMark {
  step: number;
  kind: "input" | "expected";
  index: number;
  color: string;
}
export interface StepViewOptions {
  layout?: Partial<StepLayout> | null;
  readOnly?: boolean;
  marks?: StepMark[];
}

const DEFAULT_LAYOUT: StepLayout = {
  left: [["no", "手順番号"], ["purpose", "手順目的"], ["operation", "操作手順"],
         ["subroutine", "サブルーチン"], ["args", "引数"]],
  right: [["timing", "確認タイミング"]],
  signalSheets: true,
  autoRowHeight: false,
  freezeLeft: false,
  textCells: false,
};
const STEP_FIELDS = ["no", "purpose", "operation", "subroutine", "args", "timing"];

function resolveLayout(layout?: Partial<StepLayout> | null): StepLayout {
  return Object.assign({}, DEFAULT_LAYOUT, layout || {});
}

function s(v: any): string {
  return v == null ? "" : String(v);
}

// Signals are authored in a SINGLE cell as `名称(路径)` (path never contains
// parentheses — see the io pool spec) but modelled as `[name, path]`. joinSig
// renders the cell; splitSig parses it back.
function joinSig(sig: any): string {
  const name = s(sig && sig[0]);
  const path = s(sig && sig[1]);
  return path ? name + "(" + path + ")" : name;
}
function splitSig(token: any): [string, string] {
  const t = s(token).trim();
  const m = /^(.*?)\((.*)\)$/.exec(t);
  if (m) return [m[1].trim(), m[2].trim()];
  return [t, ""];
}

export class UniverStepsView {
  engine = "univer";

  private deps: UniverDeps;
  private host: HTMLElement;
  private univer: any = null;   // Univer instance (for the tooltip projector)
  private univerAPI: any = null;
  private fWorkbook: any = null;
  private ni = 0; // current input-signal count (defines step column geometry)
  private ne = 0; // current expected-signal count
  private layout: StepLayout = DEFAULT_LAYOUT;
  private stepRows: number[] = []; // case index -> displayed worksheet row
  private commentRows: number[] = [];
  private displayedRows = 0;
  private sheetShape: [number, number] | null = null;
  private structuralListener: { dispose(): void } | null = null;
  private structureChanged = false;
  private projecting = false;
  // Signals of the last setDoc(); getDoc() returns them when the layout has no
  // signal sheets to read them back from.
  private inSig: any[] = [];
  private exSig: any[] = [];
  private hasValidation = false; // whether the data-validation preset is available
  private hasFindReplace = false;
  private hasCondFmt = false;
  private disposed = false;
  private disposables: Array<{ dispose?: () => void }> = [];
  private cellTooltip: CellTooltip | null = null; // truncated-cell full-text bubble
  private _rowHeightPx = 0; // captured uniform row height (default 24px)
  // Lib reference map (lib_func lowercased -> definition) for the サブルーチン
  // hover tooltip (feature C). Populated by setRefData() from the host.
  private _libMap: Map<string, { func: string; name: string; arg: string; note: string }> | null = null;
  // Constant-expression resolver for signal / args hover tooltips. Stays null
  // until setRefData() runs, so UT TestCsv mode never gets false math tooltips.
  private _constResolver: ConstResolver | null = null;

  constructor(deps: UniverDeps, host: HTMLElement) {
    this.deps = Object.assign({}, deps);
    this.host = host;
  }

  init(textCells = false): void {
    const { createUniver, defaultTheme, LocaleType, mergeLocales,
            UniverSheetsCorePreset, UniverPresetSheetsCoreZhCN,
            UniverSheetsDataValidationPreset, UniverPresetSheetsDataValidationZhCN,
            UniverSheetsFilterPreset, UniverPresetSheetsFilterZhCN,
            UniverSheetsFindReplacePreset, UniverPresetSheetsFindReplaceZhCN,
            UniverSheetsSortPreset, UniverPresetSheetsSortZhCN,
            UniverSheetsConditionalFormattingPreset, UniverPresetSheetsConditionalFormattingZhCN,
            UniverSheetsTablePreset, UniverPresetSheetsTableZhCN,
            UniverSheetsCrosshairHighlightPlugin, SheetsCrosshairHighlightZhCN } = this.deps;
    if (!this.host.style.height) this.host.style.height = "60vh";
    this.host.classList.add("lm-univer-steps-host");

    // Feature parity with the main matrix: register the SAME preset set so the
    // step-detail view also gets data validation, conditional formatting, filter,
    // sort and find/replace — not just the core grid + table. All locales are
    // Simplified Chinese (zh-CN).
    // TestCSV stores numeric-looking literals as text on purpose. Suppress only
    // Univer's two force-string indicators; other cell diagnostics stay on.
    const presets: any[] = [UniverSheetsCorePreset({
      container: this.host,
      ...(textCells ? { sheets: { disableForceStringAlert: true, disableForceStringMark: true } } : {}),
    })];
    const locales: any[] = [UniverPresetSheetsCoreZhCN];
    if (typeof UniverSheetsDataValidationPreset === "function") {
      presets.push(UniverSheetsDataValidationPreset());
      if (UniverPresetSheetsDataValidationZhCN) locales.push(UniverPresetSheetsDataValidationZhCN);
      this.hasValidation = true;
    }
    if (typeof UniverSheetsFilterPreset === "function") {
      presets.push(UniverSheetsFilterPreset());
      if (UniverPresetSheetsFilterZhCN) locales.push(UniverPresetSheetsFilterZhCN);
    }
    if (typeof UniverSheetsFindReplacePreset === "function") {
      presets.push(UniverSheetsFindReplacePreset());
      if (UniverPresetSheetsFindReplaceZhCN) locales.push(UniverPresetSheetsFindReplaceZhCN);
      this.hasFindReplace = true;
    }
    if (typeof UniverSheetsSortPreset === "function") {
      presets.push(UniverSheetsSortPreset());
      if (UniverPresetSheetsSortZhCN) locales.push(UniverPresetSheetsSortZhCN);
    }
    if (typeof UniverSheetsConditionalFormattingPreset === "function") {
      presets.push(UniverSheetsConditionalFormattingPreset());
      if (UniverPresetSheetsConditionalFormattingZhCN) locales.push(UniverPresetSheetsConditionalFormattingZhCN);
      this.hasCondFmt = true;
    }
    if (typeof UniverSheetsTablePreset === "function") {
      presets.push(UniverSheetsTablePreset());
      if (UniverPresetSheetsTableZhCN) locales.push(UniverPresetSheetsTableZhCN);
    }
    if (SheetsCrosshairHighlightZhCN) locales.push(SheetsCrosshairHighlightZhCN);

    const { univer, univerAPI } = createUniver({
      locale: LocaleType.ZH_CN,
      locales: { [LocaleType.ZH_CN]: mergeLocales(...locales) },
      theme: defaultTheme,
      presets,
    });
    this.univer = univer;
    this.univerAPI = univerAPI;

    // Crosshair highlight (active row/column) — same plugin as the main grid.
    if (univer && UniverSheetsCrosshairHighlightPlugin) {
      try { univer.registerPlugin(UniverSheetsCrosshairHighlightPlugin); }
      catch (_e) { /* best-effort */ }
    }
    try {
      if (typeof univerAPI.setCrosshairHighlightEnabled === "function") {
        univerAPI.setCrosshairHighlightEnabled(true);
        if (typeof univerAPI.setCrosshairHighlightColor === "function") {
          univerAPI.setCrosshairHighlightColor("rgba(59,130,246,0.14)");
        }
      }
    } catch (_e) { /* facade absent → highlight stays off */ }

    // Mount the truncated-cell full-text bubble once the sheet canvas has
    // rendered (same feature the main grid has). Best-effort: if the lifecycle
    // event or hover service is missing, the bubble simply never shows.
    this._runAtRendered(() => {
      this._ensureCellTooltip();
    });

    this.fWorkbook = univerAPI.createWorkbook({ name: "Steps" });
  }

  private _trackDisposable(d: any): void {
    if (d && typeof d.dispose === "function") {
      if (!this.disposables) this.disposables = [];
      this.disposables.push(d);
    }
  }

  private _runAtRendered(cb: () => void): void {
    const api = this.univerAPI;
    if (!api) return;
    const stages = api.Enum && api.Enum.LifecycleStages ? api.Enum.LifecycleStages : null;
    const isAtLeastRendered = (stage: any): boolean => {
      if (stage == null) return false;
      if (stages) {
        if (stages.Rendered !== undefined && stage === stages.Rendered) return true;
        if (stages.Steady !== undefined && stage === stages.Steady) return true;
        if (typeof stage === "number" && typeof stages.Rendered === "number" && stage >= stages.Rendered) {
          return true;
        }
        return false;
      }
      return stage === "Rendered" || stage === "Steady" || (typeof stage === "number" && stage >= 2);
    };

    let invoked = false;
    const invokeOnce = () => {
      if (invoked || this.disposed) return;
      invoked = true;
      cb();
    };

    try {
      const ev = api.Event;
      if (ev && ev.LifeCycleChanged && typeof api.addEvent === "function") {
        const disp = api.addEvent(ev.LifeCycleChanged, (p: any) => {
          const stage = p && p.stage !== undefined ? p.stage : p;
          if (!stages && stage === undefined) {
            invokeOnce();
          } else if (isAtLeastRendered(stage)) {
            invokeOnce();
          }
        });
        this._trackDisposable(disp);
      }
    } catch (_e) { /* tooltip is best-effort */ }

    try {
      if (typeof api.getCurrentLifecycleStage === "function") {
        const current = api.getCurrentLifecycleStage();
        if (isAtLeastRendered(current)) {
          invokeOnce();
        }
      }
    } catch (_e) { /* synchronous lifecycle check is best-effort */ }
  }

  attachSecondaryPresets(extraDeps: Partial<UniverDeps>): void {
    if (!extraDeps || this.disposed) return;
    const hadValidation = this.hasValidation || typeof this.deps.UniverSheetsDataValidationPreset === "function";
    const hadFindReplace = this.hasFindReplace || typeof this.deps.UniverSheetsFindReplacePreset === "function";
    const hadCondFmt = this.hasCondFmt || typeof this.deps.UniverSheetsConditionalFormattingPreset === "function";
    Object.assign(this.deps, extraDeps);
    if (!this.univer) return;

    const extraLocales: any[] = [];
    if (!hadValidation && extraDeps.UniverPresetSheetsDataValidationZhCN) {
      extraLocales.push(extraDeps.UniverPresetSheetsDataValidationZhCN);
    }
    if (!hadFindReplace && extraDeps.UniverPresetSheetsFindReplaceZhCN) {
      extraLocales.push(extraDeps.UniverPresetSheetsFindReplaceZhCN);
    }
    if (!hadCondFmt && extraDeps.UniverPresetSheetsConditionalFormattingZhCN) {
      extraLocales.push(extraDeps.UniverPresetSheetsConditionalFormattingZhCN);
    }
    if (extraLocales.length) {
      try {
        const merged = typeof this.deps.mergeLocales === "function"
          ? this.deps.mergeLocales(...extraLocales)
          : Object.assign({}, ...extraLocales);
        const zhKey = (this.deps.LocaleType && this.deps.LocaleType.ZH_CN) || "zhCN";
        if (this.deps.LocaleService && typeof this.univer.__getInjector === "function") {
          const localeService = this.univer.__getInjector().get(this.deps.LocaleService);
          if (localeService && typeof localeService.load === "function") {
            localeService.load({ [zhKey]: merged });
          }
        } else if (this.univerAPI && typeof this.univerAPI.loadLocales === "function") {
          this.univerAPI.loadLocales(zhKey, merged);
        }
      } catch (_e) { /* locale merge is best-effort */ }
    }

    const presetEntries: Array<{
      wasLoaded: boolean;
      fn: any;
      isValidation?: boolean;
      isFindReplace?: boolean;
      isCondFmt?: boolean;
    }> = [
      { wasLoaded: hadFindReplace, fn: extraDeps.UniverSheetsFindReplacePreset, isFindReplace: true },
      { wasLoaded: hadCondFmt, fn: extraDeps.UniverSheetsConditionalFormattingPreset, isCondFmt: true },
      { wasLoaded: hadValidation, fn: extraDeps.UniverSheetsDataValidationPreset, isValidation: true },
    ];
    for (const entry of presetEntries) {
      if (entry.wasLoaded || typeof entry.fn !== "function") continue;
      try {
        const preset = entry.fn();
        for (const p of (preset && preset.plugins) || []) {
          if (Array.isArray(p)) {
            this.univer.registerPlugin(p[0], p[1]);
          } else if (p) {
            this.univer.registerPlugin(p);
          }
        }
        if (entry.isValidation) this.hasValidation = true;
        if (entry.isFindReplace) this.hasFindReplace = true;
        if (entry.isCondFmt) this.hasCondFmt = true;
      } catch (_e) { /* plugin registration is best-effort */ }
    }
  }

  // Lazily create the truncated-cell full-text bubble (needs the Univer canvas +
  // hover service). Mirrors the main grid's _ensureCellTooltip: the DI
  // identifiers are injected because a UMD bundle exposes none on a global.
  private _ensureCellTooltip(): void {
    if (this.cellTooltip || !this.univer) return;
    try {
      this.cellTooltip = new CellTooltip(this.host, {
        getUniver: () => this.univer,
        getUnitId: () => {
          try { return this.fWorkbook?.getId?.() || this.fWorkbook?.id || null; }
          catch (_e) { return null; }
        },
        getFSheet: () => {
          try { return this.fWorkbook ? this.fWorkbook.getActiveSheet() : null; }
          catch (_e) { return null; }
        },
        lookupRef: (row: number, col: number) => this._lookupRef(row, col),
        identifiers: {
          IRenderManagerService: this.deps.IRenderManagerService,
          SheetSkeletonManagerService: this.deps.SheetSkeletonManagerService,
          HoverManagerService: this.deps.HoverManagerService,
        },
      });
      this.cellTooltip.init();
    } catch (_e) { this.cellTooltip = null; }
  }

  // Receive the current project's Lib + Const rows: hovering a サブルーチン cell
  // whose text matches a lib_func reveals that function's definition, and an
  // args/signal cell whose text is a constant expression reveals the resolved
  // value. Called by steps_editor.js after it loads the reference data.
  setRefData(data: any): void {
    if (data == null) {
      this._libMap = null;
      this._constResolver = null;
      try { this.cellTooltip?.invalidate?.(); } catch (_e) { /* best-effort */ }
      return;
    }
    const lib = (data && data.lib) || [];
    const m = new Map<string, { func: string; name: string; arg: string; note: string }>();
    for (const row of lib) {
      const func = s(row && row.lib_func).trim();
      if (!func) continue;
      m.set(func.toLowerCase(), {
        func,
        name: s(row && row.lib_name).trim(),
        arg: s(row && row.lib_arg).trim(),
        note: s(row && row.lib_note).trim(),
      });
    }
    this._libMap = m;
    this._constResolver = typeof createConstResolver === "function"
      ? createConstResolver(Array.isArray(data.const) ? data.const : [])
      : null;
    try { this.cellTooltip?.invalidate?.(); } catch (_e) { /* best-effort */ }
  }

  // Serialise the current selection to TSV so the host can drive Ctrl+C itself.
  // Two coexisting Univer roots (main grid + this drawer) both register a global
  // keydown ShortcutService, so Univer's own Ctrl+C is ambiguous across roots and
  // unreliable in the drawer. The host intercepts Ctrl+C and copies this string
  // instead. Cells containing tab/newline/quote are Excel-quoted so multi-line
  // step text round-trips into Excel and back. Returns null when nothing usable.
  getSelectionTSV(): string | null {
    try {
      const wb = this.fWorkbook;
      if (!wb) return null;
      const rng = typeof wb.getActiveRange === "function" ? wb.getActiveRange() : null;
      if (!rng || typeof rng.getValues !== "function") return null;
      const vals = rng.getValues();
      if (!vals || !vals.length) return null;
      const quote = (raw: any): string => {
        const t = s(raw);
        if (/[\t\n\r"]/.test(t)) return '"' + t.replace(/"/g, '""') + '"';
        return t;
      };
      return vals.map((r: any[]) => (r || []).map(quote).join("\t")).join("\n");
    } catch (_e) {
      return null;
    }
  }

  // Return a formatted Lib definition when (row,col) is a サブルーチン cell on the
  // 手順 sheet whose text matches a known lib_func; else null (tooltip then falls
  // back to its normal truncated-text behaviour).
  private _lookupLib(row: number, col: number): string | null {
    if (!this._libMap || !this._libMap.size) return null;
    if (row < 1) return null; // header row
    if (col !== this.layout.left.findIndex((c) => c[0] === "subroutine")) return null;
    try {
      const active = this.fWorkbook && this.fWorkbook.getActiveSheet
        ? this.fWorkbook.getActiveSheet() : null;
      if (!active) return null;
      const name = typeof active.getSheetName === "function" ? active.getSheetName() : null;
      if (name !== SHEET_STEP) return null;
      const rng = active.getRange(row, col);
      let raw = rng && rng.getValue ? rng.getValue() : "";
      raw = s(raw).trim();
      if (!raw) return null;
      // Tolerate an author-typed call suffix, e.g. "SetSignal(a, b)".
      const paren = raw.indexOf("(");
      const key = (paren > 0 ? raw.slice(0, paren) : raw).trim().toLowerCase();
      const def = this._libMap.get(key) || this._libMap.get(raw.toLowerCase());
      if (!def) return null;
      const lines: string[] = [def.func];
      if (def.name) lines.push("名称: " + def.name);
      if (def.arg) lines.push("引数: " + def.arg);
      if (def.note) lines.push(def.note);
      return lines.join("\n");
    } catch (_e) { return null; }
  }

  // Rich-text-aware read of one cell's plain text (same getValue(true) →
  // toPlainText path the hover bubble uses), so multi-line args parse cleanly.
  private _readCellText(sheet: any, row: number, col: number): string {
    let v: any = null;
    try {
      const rng = sheet.getRange(row, col);
      try { v = rng.getValue(true); } catch (_e) { v = null; }
      if (v == null) v = rng.getValue();
    } catch (_e) { v = null; }
    if (v != null && typeof v.toPlainText === "function") {
      return String(v.toPlainText()).replace(/\r\n/g, "\n").replace(/\r/g, "\n").replace(/\n$/, "");
    }
    return typeof cellReadToText === "function" ? cellReadToText(v) : s(v);
  }

  // Hover lookup for the 手順 sheet: サブルーチン → Lib definition, 引数 → const
  // expression with { asArgs: true }, signal columns → const expression. Non-手順
  // sheets (入力値 / 期待値), header rows and comment rows return null.
  private _lookupRef(row: number, col: number): string | null {
    if (row < 1) return null;
    if (this.commentRows && this.commentRows.includes(row)) return null;
    const active = this.fWorkbook && this.fWorkbook.getActiveSheet
      ? this.fWorkbook.getActiveSheet() : null;
    if (!active || typeof active.getSheetName !== "function"
        || active.getSheetName() !== SHEET_STEP) {
      return null;
    }
    const subCol = this.layout.left.findIndex((c) => c[0] === "subroutine");
    if (subCol >= 0 && col === subCol) return this._lookupLib(row, col);
    if (!this._constResolver) return null;
    const argsCol = this.layout.left.findIndex((c) => c[0] === "args");
    if (argsCol >= 0 && col === argsCol) {
      const raw = this._readCellText(active, row, col);
      return this._constResolver.formatTooltip(raw, { asArgs: true });
    }
    const sigStart = this.layout.left.length;
    const sigEnd = sigStart + this.ni + this.ne;
    if (col >= sigStart && col < sigEnd) {
      const raw = this._readCellText(active, row, col);
      return this._constResolver.formatTooltip(raw);
    }
    return null;
  }

  // Style a written region like a table WITHOUT using a Univer "table" object:
  // bold header, light header background, and freeze the header row. This is all
  // synchronous cell/worksheet formatting (unlike createTable/removeTable, which
  // are async and — because a table's baked-in range + filter state survive a
  // rewrite — were the root cause of the step detail not refreshing when the
  // reused view switched to another item). Filter/sort are still available from
  // the toolbar via their presets.
  private _styleHeader(sheet: any, cols: number, frozenCols = 0): void {
    if (!sheet || cols < 1) return;
    try {
      const hdr = sheet.getRange(0, 0, 1, cols);
      try { hdr.setFontWeight && hdr.setFontWeight("bold"); } catch (_e) { /* optional */ }
      try { hdr.setBackgroundColor && hdr.setBackgroundColor("#eef1f8"); } catch (_e) { /* optional */ }
    } catch (_e) { /* best-effort */ }
    try {
      if (typeof sheet.setFreeze === "function") {
        sheet.setFreeze({ xSplit: frozenCols, ySplit: 1, startRow: 1, startColumn: frozenCols });
      } else if (typeof sheet.setFrozenRows === "function") {
        sheet.setFrozenRows(1);
      }
    } catch (_e) { /* freeze is best-effort */ }
  }

  // Colour-code the 入力 (input) and 期待 (expected) signal columns so their type
  // is obvious from the header colour alone — no "入力:"/"期待:" text prefix, which
  // wasted horizontal space. Header cells get a strong tint; the data cells a
  // faint one. Runs after _styleHeader (which paints the whole header row a
  // neutral colour), so these per-column colours win for the signal columns while
  // the left/right meta columns keep the neutral header colour.
  private _colorSignalColumns(sheet: any, ni: number, ne: number, dataRows: number): void {
    if (!sheet) return;
    const left = this.layout.left.length; // first signal column index
    const IN_HDR = "#cfe3fb", IN_BODY = "#eef6ff";   // blue  = 入力
    const EX_HDR = "#fce0c4", EX_BODY = "#fff6ec";    // amber = 期待
    const paint = (startCol: number, count: number, hdr: string, body: string) => {
      if (count <= 0) return;
      try { sheet.getRange(0, startCol, 1, count).setBackgroundColor(hdr); } catch (_e) { /* optional */ }
      if (dataRows > 0) {
        try { sheet.getRange(1, startCol, dataRows, count).setBackgroundColor(body); } catch (_e) { /* optional */ }
      }
    };
    paint(left, ni, IN_HDR, IN_BODY);
    paint(left + ni, ne, EX_HDR, EX_BODY);
  }

  // Highlight individual signal cells (e.g. an expected value the checker
  // disputes). Runs after _colorSignalColumns so a mark wins over the tint.
  private _paintMarks(sheet: any, marks: StepMark[] | undefined): void {
    if (!sheet || !marks || !marks.length) return;
    const left = this.layout.left.length;
    for (const m of marks) {
      const count = m.kind === "input" ? this.ni : this.ne;
      if (!(m.index >= 0 && m.index < count && m.step >= 0)) continue;
      const col = left + (m.kind === "input" ? 0 : this.ni) + m.index;
      const row = this.stepRows[m.step];
      if (row == null) continue;
      try { sheet.getRange(row, col).setBackgroundColor(m.color); } catch (_e) { /* optional */ }
    }
  }

  private _styleCommentRows(sheet: any, cols: number): void {
    for (const row of this.commentRows) {
      const range = sheet.getRange(row, 0, 1, cols);
      if (cols > 1) range.merge();
      range.setBackgroundColor("#e7f5ec");
      range.setHorizontalAlignment("left");
      // CLIP keeps long comments on one line. The formula bar / cell tooltip
      // still exposes the complete text.
      range.setWrapStrategy(this.univerAPI.Enum.WrapStrategy.CLIP);
    }
  }

  private _bindStructureGuard(): void {
    if (this.structuralListener) return;
    // merge() emits its completion asynchronously, after projection ends.
    // Classify commands when they start so our own comment merges are ignored.
    this.structuralListener = this.univerAPI.onBeforeCommandExecute((command: any) => {
      if (this.projecting || !this.layout.commentField) return;
      const unitId = command.params && command.params.unitId;
      if (unitId && unitId !== this.fWorkbook.getId()) return;
      // Counts alone cannot detect sorting, moving rows or balanced
      // insert/delete operations. Reject saving these projections after any
      // structural command; values and individual comments remain editable.
      const name = String(command.id || "").replace(/^sheet\.(?:command|mutation)\./, "");
      if (/^(?:(?:insert|append|remove|delete|move)-(?:rows?|cols?|columns?|range|sheet|worksheet-merge)|add-worksheet-merge|sort-range|reorder-range|set-worksheet-(?:row|column)-count|split-text-to-columns|cut$)/.test(name)) {
        this.structureChanged = true;
      }
    });
  }

  // Size the step-field columns and grow rows whose step-field text spans
  // several lines. Row heights are otherwise locked (see _lockRowHeights), so
  // the extra height is forced explicitly and deterministically.
  private _fitStepFields(sheet: any, matrix: any[][]): void {
    if (!sheet) return;
    const layout = this.layout;
    const right0 = layout.left.length + this.ni + this.ne;
    const fields: Array<[number, StepColumn]> = layout.left.map((c, i) => [i, c] as [number, StepColumn])
      .concat(layout.right.map((c, i) => [right0 + i, c] as [number, StepColumn]));
    for (const [col, c] of fields) {
      if (c[2]) { try { sheet.setColumnWidth(col, c[2]); } catch (_e) { /* optional */ } }
    }
    if (!layout.autoRowHeight || typeof sheet.setRowHeightsForced !== "function") return;
    const base = this._rowHeightPx > 0 ? this._rowHeightPx : 24;
    for (let r = 1; r < matrix.length; r++) {
      const lines = Math.max(1, ...fields.map(([col]) => s(matrix[r][col]).split("\n").length));
      if (lines > 1) {
        try { sheet.setRowHeightsForced(r, 1, Math.round(base * 0.85 * lines) + 4); } catch (_e) { /* optional */ }
      }
    }
  }

  // --------------------------------------------------------------- worksheets -
  private _sheet(name: string, rows: number, cols: number): any {
    let sh: any = null;
    try { sh = this.fWorkbook.getSheetByName(name); } catch (_e) { /* ignore */ }
    if (sh) return sh;
    // Reuse the default sheet for the first requested one, then create more.
    try {
      const active = this.fWorkbook.getActiveSheet();
      if (active && typeof active.setName === "function" &&
          !this._named(SHEET_IN) && !this._named(SHEET_EX) && !this._named(SHEET_STEP)) {
        active.setName(name);
        return active;
      }
    } catch (_e) { /* ignore */ }
    try { return this.fWorkbook.create(name, rows, cols); } catch (_e) { /* try next */ }
    try { return this.fWorkbook.insertSheet(name); } catch (_e) { /* give up */ }
    return null;
  }

  private _named(name: string): any {
    try { return this.fWorkbook.getSheetByName(name); } catch (_e) { return null; }
  }

  private _write(sheet: any, matrix: any[][], asText = false): void {
    if (!sheet || !matrix.length) return;
    const rows = matrix.length;
    const cols = Math.max(...matrix.map((r) => r.length), 1);
    const wide = Math.max(cols + 4, 40);
    const tall = Math.max(SCAN_ROWS, rows + 50);
    // Grow the (possibly reused) sheet so neither the clear band nor the write
    // exceeds its bounds. When the view is reused and the next item has more
    // signal columns than the sheet was created with, getRange() throws
    // "Range is out of bounds" and the whole write aborts — leaving the view
    // showing the previous item. Widen synchronously first.
    const previous = sheet.getDataRange().getRange();
    const clearRows = Math.max(tall, previous.endRow + 1);
    const clearCols = Math.max(wide, previous.endColumn + 1);
    this._ensureSize(sheet, clearRows, clearCols);
    // Clear a generously wide band so a narrower doc never leaves the previous
    // (wider) doc's trailing columns behind when the view is reused.
    sheet.getRange(0, 0, clearRows, clearCols).clearContent();
    sheet.getRange(0, 0, clearRows, clearCols).setBackgroundColor(null);
    // Multi-line values must be written as rich text (cell.p) or the cell editor
    // opens blank on a value with an embedded newline — same conversion the main
    // grid uses (toCellData). setValues accepts ICellData[][], so this inlines.
    // CellValueType.FORCE_STRING (4) prevents numeric / boolean inference.
    const cellMatrix = matrix.map((r, ri) => r.map((v) => {
      const cell = toCellData(v);
      return asText && ri > 0 && cell === v && s(v) !== "" ? { v: s(v), t: 4 } : cell;
    }));
    try { sheet.getRange(0, 0, rows, cols).setValues(cellMatrix); } catch (e) {
      console.warn("[LMUniverSteps] write failed:", e);
    }
    try { sheet.getRange(0, 0, 1, cols).setFontWeight("bold"); } catch (_e) { /* optional */ }
    // Keep uniform row height: rich-text cells otherwise auto-grow their row.
    this._lockRowHeights(sheet, rows);
  }

  // Ensure the sheet is at least `rows` x `cols` big, growing a reused sheet
  // synchronously via setRowCount / setColumnCount (both run through
  // syncExecuteCommand) so subsequent getRange() calls never go out of bounds.
  private _ensureSize(sheet: any, rows: number, cols: number): void {
    if (!sheet) return;
    try {
      const maxC = sheet.getMaxColumns && sheet.getMaxColumns();
      if (typeof maxC === "number" && cols > maxC &&
          typeof sheet.setColumnCount === "function") {
        sheet.setColumnCount(cols);
      }
    } catch (_e) { /* best-effort */ }
    try {
      const maxR = sheet.getMaxRows && sheet.getMaxRows();
      if (typeof maxR === "number" && rows > maxR &&
          typeof sheet.setRowCount === "function") {
        sheet.setRowCount(rows);
      }
    } catch (_e) { /* best-effort */ }
  }

  // Force every used row to a single fixed height and disable per-row
  // auto-height, so multi-line rich-text cells never stretch their row. Forcing
  // the height via SetRowHeightCommand also flips each row's `ia` (isAutoHeight)
  // flag to FALSE, permanently excluding it from auto-height recalculation.
  private _lockRowHeights(sheet: any, rows: number): void {
    if (!sheet || typeof sheet.setRowHeightsForced !== "function") return;
    if (this._rowHeightPx <= 0) {
      let h = 24;
      try {
        const v = sheet.getRowHeight && sheet.getRowHeight(0);
        if (typeof v === "number" && v > 0) h = v;
      } catch (_e) { /* fall back to 24 */ }
      this._rowHeightPx = h;
    }
    let n = Math.max(rows, 1) + 50;
    try {
      const max = sheet.getMaxRows && sheet.getMaxRows();
      if (typeof max === "number" && max > 0) n = Math.min(n, max);
    } catch (_e) { /* ignore */ }
    try { sheet.setRowHeightsForced(0, n, this._rowHeightPx); }
    catch (_e) { /* best-effort */ }
  }

  private _readMatrix(sheet: any): any[][] {
    if (!sheet) return [];
    // Prefer a rich-text-aware read so a multi-line cell round-trips with its
    // newlines intact (a plain getValues() flattens rich text and loses them).
    const flatten = (vals: any[][]): any[][] =>
      vals.map((row) => (row || []).map((c) => cellReadToText(c)));
    try {
      const dr = sheet.getDataRange();
      if (dr && typeof dr.getValueAndRichTextValues === "function") {
        const rv = dr.getValueAndRichTextValues();
        if (rv) return flatten(rv);
      }
      const vals = dr && typeof dr.getValues === "function" ? dr.getValues() : null;
      if (vals) return vals;
    } catch (_e) { /* fall through to fixed scan */ }
    try {
      const rng = sheet.getRange(0, 0, SCAN_ROWS, 40);
      if (typeof rng.getValueAndRichTextValues === "function") {
        return flatten(rng.getValueAndRichTextValues() || []);
      }
      return rng.getValues() || [];
    } catch (_e) { return []; }
  }

  // ------------------------------------------------------------------ setDoc --
  setDoc(doc: StepDoc, opts?: StepViewOptions): void {
    this.projecting = true;
    try {
      // A reused workbook may still be read-only from the previous document.
      // Projection writes and formatting must finish before locking this one.
      this._setEditable(true);
      this._setDoc(doc, opts);
      try { this.cellTooltip?.invalidate?.(); } catch (_e) { /* best-effort */ }
      this.structureChanged = false;
      this._bindStructureGuard();
    } finally {
      this._setEditable(!(opts && opts.readOnly));
      this.projecting = false;
    }
  }

  private _setEditable(editable: boolean): void {
    try {
      if (this.fWorkbook && typeof this.fWorkbook.setEditable === "function") {
        this.fWorkbook.setEditable(editable);
      }
    } catch (_e) { /* older bundle: the host still withholds save */ }
  }

  private _setDoc(doc: StepDoc, opts?: StepViewOptions): void {
    const inSig = Array.isArray(doc.input_signals) ? doc.input_signals : [];
    const exSig = Array.isArray(doc.expected_signals) ? doc.expected_signals : [];
    const steps = Array.isArray(doc.steps) ? doc.steps : [];
    const layout = resolveLayout(opts && opts.layout);
    this.layout = layout;
    this.inSig = inSig;
    this.exSig = exSig;
    this.ni = inSig.length;
    this.ne = exSig.length;
    try {
      if ((globalThis as any).LM_DEBUG_STEPS) {
        // eslint-disable-next-line no-console
        console.log("[steps] setDoc", { ni: this.ni, ne: this.ne, steps: steps.length });
      }
    } catch (_e) { /* noop */ }

    // 入力値 / 期待値 sheets: header + a SINGLE `名称(路径)` cell per signal.
    const inMatrix = [["名称(路径)"]].concat(
      inSig.map((sig: any) => [joinSig(sig)]));
    const exMatrix = [["名称(路径)"]].concat(
      exSig.map((sig: any) => [joinSig(sig)]));

    // 手順 sheet: dynamic signal columns labelled by signal name ONLY — the
    // 入力 / 期待 distinction is shown by header COLOR (see _colorSignalColumns),
    // not by a text prefix, so the columns stay narrow.
    const inHead = inSig.map((sig: any, i: number) => s(sig && sig[0]) || "入力" + (i + 1));
    const exHead = exSig.map((sig: any, i: number) => s(sig && sig[0]) || "期待" + (i + 1));
    const header = layout.left.map((c) => c[1]).concat(
      inHead, exHead, layout.right.map((c) => c[1]));
    if (!header.length) header.push("注释");
    const stepMatrix: any[][] = [header];
    this.stepRows = [];
    this.commentRows = [];
    steps.forEach((st: any) => {
      if (layout.commentField) {
        const comment = s(st[layout.commentField]);
        if (comment) {
          for (const line of comment.split(/\r\n?|\n/)) {
            this.commentRows.push(stepMatrix.length);
            stepMatrix.push([line].concat(header.slice(1).map(() => "")));
          }
        }
      }
      const inputs = Array.isArray(st.inputs) ? st.inputs : [];
      const exps = Array.isArray(st.expecteds) ? st.expecteds : [];
      const row = layout.left.map((c) => s(st[c[0]]));
      for (let i = 0; i < this.ni; i++) row.push(s(inputs[i]));
      for (let i = 0; i < this.ne; i++) row.push(s(exps[i]));
      layout.right.forEach((c) => row.push(s(st[c[0]])));
      this.stepRows.push(stepMatrix.length);
      stepMatrix.push(row);
    });
    this.displayedRows = stepMatrix.length;

    // The view is REUSED across items (not disposed/recreated per open — that was
    // slow and sometimes failed to display). A Univer "table" object baked in by
    // a previous item keeps its own range + filter state across a rewrite, which
    // hid/misplaced the new item's rows (the "content not refreshing" bug). Drop
    // every table so each item is rendered as plain, fully-rewritten ranges.
    this._resetTables();

    let shIn: any = null;
    let shEx: any = null;
    if (layout.signalSheets) {
      shIn = this._sheet(SHEET_IN, SCAN_ROWS, 2);
      shEx = this._sheet(SHEET_EX, SCAN_ROWS, 2);
      this._write(shIn, inMatrix);
      this._write(shEx, exMatrix);
    }
    const shStep = this._sheet(SHEET_STEP, SCAN_ROWS, header.length + 2);
    // A reused view must drop the previous projection's merges and colours:
    // this candidate can have comments at entirely different row positions.
    for (const range of shStep.getMergedRanges()) range.breakApart();
    this._write(shStep, stepMatrix, layout.textCells);
    this._fitStepFields(shStep, stepMatrix);

    // Table-like styling without a Univer table object (synchronous; see
    // _styleHeader): bold + shaded header, frozen header row.
    if (shIn) this._styleHeader(shIn, 1);
    if (shEx) this._styleHeader(shEx, 1);
    this._styleHeader(shStep, header.length, layout.freezeLeft ? layout.left.length : 0);
    // Distinguish 入力 vs 期待 signal columns by colour instead of a text prefix.
    this._colorSignalColumns(shStep, this.ni, this.ne, stepMatrix.length - 1);
    if (layout.commentField) this._styleCommentRows(shStep, header.length);
    this._paintMarks(shStep, opts && opts.marks);
    this.sheetShape = [shStep.getMaxRows(), shStep.getMaxColumns()];

    // Land on the 手順 sheet so a reused view never shows the previous item's
    // active sheet.
    try {
      const st = this._named(SHEET_STEP);
      if (st && typeof st.activate === "function") st.activate();
    } catch (_e) { /* best-effort */ }
    // A reused view may carry signal sheets from an earlier layout; hide them
    // only after 手順 is active, since the active sheet cannot be hidden.
    [SHEET_IN, SHEET_EX].forEach((name) => {
      const sh = this._named(name);
      if (!sh) return;
      try {
        const hidden = typeof sh.isSheetHidden === "function" && sh.isSheetHidden();
        if (layout.signalSheets && hidden) sh.showSheet();
        else if (!layout.signalSheets && !hidden) sh.hideSheet();
      } catch (_e) { /* best-effort */ }
    });
  }

  // Remove every table in the workbook. The step view no longer auto-creates
  // tables (see _styleHeader), but a reused instance from before this change — or
  // one where a user manually inserted a table — could still carry one whose
  // stale range/filter hides the freshly written rows. Best-effort.
  private _resetTables(): void {
    if (!this.fWorkbook || typeof this.fWorkbook.getTableList !== "function") return;
    try {
      const list = this.fWorkbook.getTableList();
      if (Array.isArray(list)) {
        list.forEach((t: any) => {
          const id = t && (t.id || t.tableId);
          if (id && typeof this.fWorkbook.removeTable === "function") {
            try { this.fWorkbook.removeTable(id); } catch (_e) { /* ignore */ }
          }
        });
      }
    } catch (_e) { /* best-effort */ }
  }

  // Nudge Univer to re-lay its canvas after the dialog container resizes
  // (fullscreen toggle). steps_editor.js calls this if present.
  resize(): void {
    try {
      if (this.univerAPI && typeof this.univerAPI.getActiveWorkbook === "function") {
        // A no-op scroll/refresh is enough to force a relayout in most builds;
        // fall back to a window resize event which Univer also listens to.
      }
    } catch (_e) { /* ignore */ }
    try { window.dispatchEvent(new Event("resize")); } catch (_e) { /* ignore */ }
  }

  // ------------------------------------------------------------------ getDoc --
  private _readCommentSteps(sheet: any, rows: any[][]): any[] {
    const width = Math.max(this.ni + this.ne, 1);
    let comments: Set<number>;
    if (width > 1) {
      comments = new Set(sheet.getMergedRanges().map((range: any) => {
        const area = range.getRange();
        if (area.startRow < 1 || area.startRow !== area.endRow ||
            area.startColumn !== 0 || area.endColumn !== width - 1) {
          throw new Error("注释须独占一行，请勿合并数值单元格");
        }
        return area.startRow;
      }));
    } else {
      // A single-column sheet has no merge that can identify a comment after
      // inserting rows. Keep that projection fixed and reject structural edits.
      if (!this.sheetShape || sheet.getMaxRows() !== this.sheetShape[0] ||
          sheet.getMaxColumns() !== this.sheetShape[1]) {
        throw new Error("单列用例请直接编辑原有单元格，增删行请使用 CSV 导入");
      }
      comments = new Set(this.commentRows);
    }
    const steps: any[] = [];
    let pending: string[] = [];
    const last = Math.max(rows.length, this.displayedRows);
    for (let rowIndex = 1; rowIndex < last; rowIndex++) {
      const row = rows[rowIndex] || [];
      if (comments.has(rowIndex)) {
        const line = s(row[0]);
        if (/[\r\n]/.test(line)) throw new Error("每条注释只占一行，请勿在注释单元格内换行");
        pending.push(line);
        continue;
      }
      if (row.every((value) => !s(value)) && !this.stepRows.includes(rowIndex)) continue;
      const step: any = {};
      STEP_FIELDS.forEach((field) => { step[field] = ""; });
      step.no = steps.length + 1;
      step[this.layout.commentField!] = pending.join("\n");
      pending = [];
      step.inputs = Array.from({ length: this.ni }, (_, i) => s(row[i]));
      step.expecteds = Array.from({ length: this.ne }, (_, i) => s(row[this.ni + i]));
      steps.push(step);
    }
    if (pending.length) throw new Error("注释行后需要对应的数值行，请保留用例行");
    return steps;
  }

  getDoc(): StepDoc {
    const layout = this.layout;
    if (layout.commentField && this.structureChanged) {
      throw new Error("表格行列结构已改变，请关闭后重新打开并直接编辑单元格；增删用例请使用 CSV 导入");
    }
    const inSig = layout.signalSheets ? this._readSignals(this._named(SHEET_IN)) : this.inSig;
    const exSig = layout.signalSheets ? this._readSignals(this._named(SHEET_EX)) : this.exSig;
    this.ni = inSig.length;
    this.ne = exSig.length;

    const sheet = this._named(SHEET_STEP);
    const rows = this._readMatrix(sheet);
    if (layout.commentField) {
      return { input_signals: inSig, expected_signals: exSig,
        steps: this._readCommentSteps(sheet, rows) };
    }
    const steps: any[] = [];
    for (let r = 1; r < rows.length; r++) {
      const row = rows[r] || [];
      const step: any = {};
      STEP_FIELDS.forEach((f) => { step[f] = ""; });
      layout.left.forEach((c, i) => { step[c[0]] = s(row[i]); });
      const inputs: string[] = [];
      const expecteds: string[] = [];
      let base = layout.left.length;
      for (let i = 0; i < this.ni; i++) inputs.push(s(row[base + i]));
      base += this.ni;
      for (let i = 0; i < this.ne; i++) expecteds.push(s(row[base + i]));
      base += this.ne;
      layout.right.forEach((c, i) => { step[c[0]] = s(row[base + i]); });
      // Skip fully-empty trailing rows.
      if (STEP_FIELDS.every((f) => !step[f]) &&
          inputs.every((v) => !v) && expecteds.every((v) => !v)) continue;
      step.inputs = inputs;
      step.expecteds = expecteds;
      steps.push(step);
    }
    return { input_signals: inSig, expected_signals: exSig, steps };
  }

  // Release the Univer instance backing this view. The view is now REUSED across
  // items (setDoc fully resets geometry), so this is only called on a genuine
  // teardown — not on every dialog close — but kept correct for that case.
  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.structuralListener?.dispose();
    this.structuralListener = null;
    if (Array.isArray(this.disposables)) {
      while (this.disposables.length) {
        const d = this.disposables.pop();
        try { d?.dispose?.(); } catch (_e) { /* best-effort */ }
      }
    }
    try { this.cellTooltip?.dispose?.(); } catch (_e) { /* best-effort */ }
    this.cellTooltip = null;
    try {
      if (this.univerAPI && typeof this.univerAPI.dispose === "function") {
        this.univerAPI.dispose();
      }
    } catch (_e) { /* best-effort teardown */ }
    this.fWorkbook = null;
    this.univerAPI = null;
    this.univer = null;
    this._rowHeightPx = 0;
    try { (this as any)._onDisposed?.(); } catch (_e) { /* best-effort */ }
  }

  private _readSignals(sheet: any): any[][] {
    const rows = this._readMatrix(sheet);
    const out: any[][] = [];
    for (let r = 1; r < rows.length; r++) {
      const row = rows[r] || [];
      const [name, path] = splitSig(row[0]);
      if (!name && !path) continue; // drop blank rows
      out.push([name, path]);
    }
    return out;
  }
}

export function createStepsMount(deps: UniverDeps) {
  return function mount(host: HTMLElement, opts?: { textCells?: boolean }): UniverStepsView {
    const view = new UniverStepsView(deps, host);
    view.init(opts?.textCells === true);
    return view;
  };
}
