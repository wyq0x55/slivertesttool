/* Graphical step-table editor for one test item's ``steps`` field.
 *
 * Edits the columnar JSON document the Test-Matrix codec produces:
 *   { input_signals:  [[name, path], ...],
 *     expected_signals:[[name, path], ...],
 *     steps: [{ no, purpose, operation, subroutine, args,
 *               inputs:[...], expecteds:[...], timing }, ...] }
 *
 * This is the storage/authoring shape. It is converted to the executable
 * ``silver_json_runner`` test-case schema server-side (see
 * ``services/lanmatrix/silver_json_export.py``) at queue time, so what the user
 * edits here stays 1:1 with the Excel 手順 table while the runner still gets the
 * exact JSON it expects.
 *
 * On save it serialises back to JSON and hands it to the caller, which PATCHes
 * the item's ``steps`` cell through the normal optimistic-locked item API.
 * Fully offline, dependency-free.
 */
(function (global) {
  "use strict";

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  }

  const EMPTY = { input_signals: [], expected_signals: [], steps: [] };
  // A branch decision comment line (TestCsv); see _bindDecisionJump.
  const DECISION_LINE = /^\s*(?:else\s+)?(?:if|switch|while|for)\s*\(/;

  // Pages where the drawer is optional only prefetch Univer (preferring the
  // code-split ESM entry via data-esm="1", with UMD fallback) through
  // <link id="lm-univer-lazy" rel="prefetch" data-css=...> and load it on the
  // first open(). Resolves true once
  // window.LMUniverSteps exists; null when the page offers no bundle at all.
  let univerLoading = null;
  // How long an open drawer waits for the bundle before using the built-in
  // tables. A prefetched bundle executes in about a second.
  const UNIVER_WAIT_MS = 15000;
  function loadUniverBundle() {
    if (global.LMUniverSteps) return Promise.resolve(true);
    if (univerLoading) return univerLoading;
    const hint = document.getElementById("lm-univer-lazy");
    if (!hint) return null;
    univerLoading = new Promise((resolve) => {
      const css = hint.getAttribute && hint.getAttribute("data-css");
      if (css) {
        const link = document.createElement("link");
        link.rel = "stylesheet";
        link.href = css;
        document.head.appendChild(link);
      }
      const isEsm = (hint.getAttribute && hint.getAttribute("data-esm") === "1") ||
        /\/esm\/univer-core\.js(?:$|[?#])/.test(hint.href || "");
      if (isEsm) {
        try {
          Promise.resolve(
            typeof global.__lmDynamicImport === "function"
              ? global.__lmDynamicImport(hint.href)
              : import(hint.href)
          ).then(() => resolve(!!global.LMUniverSteps), () => resolve(false));
        } catch (_e) {
          resolve(false);
        }
        return;
      }
      const script = document.createElement("script");
      script.src = hint.href;
      script.onload = () => resolve(!!global.LMUniverSteps);
      script.onerror = () => resolve(false);
      document.head.appendChild(script);
    });
    return univerLoading;
  }

  // Step fields around the signal columns; mirrors DEFAULT_LAYOUT in
  // frontend/src/steps_adapter.ts. A host may pass another layout to open().
  const DEFAULT_LAYOUT = {
    left: [["no", "手順番号"], ["purpose", "手順目的"], ["operation", "操作手順"],
           ["subroutine", "サブルーチン"], ["args", "引数"]],
    right: [["timing", "確認タイミング"]],
    signalSheets: true,
    autoRowHeight: false,
    freezeLeft: false,
  };

  function parseDoc(raw) {
    let doc = null;
    if (raw && typeof raw === "object") doc = raw;
    else if (typeof raw === "string" && raw.trim()) {
      try { doc = JSON.parse(raw); } catch (e) { doc = null; }
    }
    doc = doc || {};
    return {
      input_signals: normSignals(doc.input_signals),
      expected_signals: normSignals(doc.expected_signals),
      steps: (Array.isArray(doc.steps) ? doc.steps : []).map(normStep),
    };
  }

  function normSignals(list) {
    if (!Array.isArray(list)) return [];
    return list.map((s) => {
      if (Array.isArray(s)) return [s[0] == null ? "" : String(s[0]), s[1] == null ? "" : String(s[1])];
      if (s && typeof s === "object") return [s.name || "", s.path || ""];
      return [s == null ? "" : String(s), ""];
    });
  }

  // Signals are authored in a SINGLE cell as ``名称(路径)`` (path never contains
  // parentheses — see the io pool spec), but stored as ``[name, path]``. These
  // convert between the two: joinSig for display, splitSig for parsing a cell.
  function joinSig(sig) {
    const name = sig && sig[0] != null ? String(sig[0]) : "";
    const path = sig && sig[1] != null ? String(sig[1]) : "";
    return path ? name + "(" + path + ")" : name;
  }
  function splitSig(token) {
    const t = String(token == null ? "" : token).trim();
    const m = /^(.*?)\((.*)\)$/.exec(t);
    if (m) return [m[1].trim(), m[2].trim()];
    return [t, ""];
  }

  function normStep(s) {
    s = s || {};
    return {
      no: s.no == null ? "" : s.no,
      purpose: s.purpose == null ? "" : s.purpose,
      operation: s.operation == null ? "" : s.operation,
      subroutine: s.subroutine == null ? "" : s.subroutine,
      args: s.args == null ? "" : s.args,
      inputs: Array.isArray(s.inputs) ? s.inputs.slice() : [],
      expecteds: Array.isArray(s.expecteds) ? s.expecteds.slice() : [],
      timing: s.timing == null ? "" : s.timing,
    };
  }

  class StepsEditor {
    constructor(dialog) {
      this.dialog = dialog;
      this.host = dialog.querySelector("#lm-steps-body");
      this.headingEl = dialog.querySelector("#lm-steps-heading");
      this.titleEl = dialog.querySelector("#lm-steps-title");
      this.saveBtn = dialog.querySelector("#lm-steps-save");
      this.statusEl = dialog.querySelector("#lm-steps-task-status");
      this.enqueueBtn = dialog.querySelector("#lm-steps-enqueue");
      this.errEl = dialog.querySelector("#lm-steps-error");
      this.doc = Object.assign({}, EMPTY);
      this.onSave = null;
      this.onEnqueue = null;
      this.getStatus = null;
      this.testId = "";
      // Per-open presentation: column layout, read-only, highlighted cells.
      this.viewOpts = { layout: null, readOnly: false, marks: [] };
      // Save submits and closes (the host hands the result to a new workflow
      // step) instead of being a quick in-place save.
      this.closeOnSave = false;
      // Rendering engine: built-in HTML tables by default; upgraded to a Univer
      // Sheets view when the vendored bundle exposes window.LMUniverSteps.mount.
      this.view = null;
      this._viewTextCells = false;
      this.engine = "builtin";
      this.backdrop = null;
      // Lib/Const reference search panel (lazily populated on open()).
      this.refPanel = null;
      this.refEl = dialog.querySelector("#lm-steps-ref");
      this.refToggleBtn = dialog.querySelector("#lm-steps-ref-toggle");
      this.loadRef = null;
      this._refLoaded = false;
      this._constResolver = null;
      // Unified Reference Panel: a collapsible, width-draggable right-side dock
      // that hosts the 参考 lookup and the JSON editor as two tabs. Default
      // collapsed; opened via the header 📚参考 / {}JSON buttons or its own tabs.
      this.panelEl = dialog.querySelector("#lm-steps-refpanel");
      this.panelTabs = this.panelEl
        ? Array.prototype.slice.call(this.panelEl.querySelectorAll(".lm-refpanel-tab"))
        : [];
      this.panelTabList = this.panelEl
        ? this.panelEl.querySelector(".lm-refpanel-tabs")
        : null;
      this.panelCollapseBtn = dialog.querySelector("#lm-refpanel-collapse");
      this.panelResizer = dialog.querySelector("#lm-refpanel-resizer");
      this.activeTab = "ref";
      this._panelWidth = this._readPanelWidth();
      // JSON code editor, now the panel's JSON tab. Built lazily on first use.
      this.jsonToggleBtn = dialog.querySelector("#lm-steps-json-toggle");
      this.jsonDrawer = dialog.querySelector("#lm-steps-json");
      this.jsonHost = dialog.querySelector("#lm-steps-json-body");
      this.jsonErrEl = dialog.querySelector("#lm-steps-json-error");
      this.jsonEditor = null;
      this._jsonTimer = null;      // polls the sheet -> refreshes JSON text
      this._jsonApplyTimer = null; // debounces JSON text -> sheet apply
      // Live steps sub-structure binding (item 3). ``live`` is a small adapter
      // supplied by the host (editor.js) that maps to the row's nested steps
      // Y.Map when collaboration is active; null in the REST path.
      this.live = null;
      this._stepsMap = null;
      this._stepsObserver = null;
      this._suppressRemote = false;  // set while WE write, so our own edit doesn't echo
      this._applyingRemote = false;  // set while re-rendering a remote change
      this._remotePending = false;   // a remote change arrived while the user was busy
      this._flushTimer = null;
      this._liveHostHandler = null;
      this._initRefPanel();
      this._initPanel();
      this._wire();
      // The dialog is opened NON-modally (see open()). A native modal <dialog>
      // lives in the top layer, but Univer renders its cell editor / overlays in
      // a portal appended to document.body — which sits *below* the top layer and
      // is therefore inert, so cells look visible but can't be typed into. Opening
      // non-modally keeps Univer's editor in the same, interactive stacking
      // context. We supply our own backdrop and hide it whenever the dialog closes.
      this.dialog.addEventListener("close", () => {
        this._hideBackdrop();
        // Collapse the Reference Panel with the dialog (stops JSON polling and
        // resets to the default-collapsed state for the next open()).
        this._collapsePanel();
        // Flush a last pending live edit, then detach the steps CRDT observer.
        this._commitLive();
        this._unbindLive();
        // The Univer workbook is now REUSED across items instead of being torn
        // down and recreated on every open (creating a fresh Univer instance is
        // expensive and sometimes failed to display). setDoc() fully resets the
        // sheet + table geometry, so switching to an item with a different signal
        // count is correct without a rebuild. The view is kept mounted (hidden
        // with the dialog) and re-shown on the next open(). See open().
      });
      // Non-modal dialogs don't auto-close on Esc; wire it ourselves.
      this.dialog.addEventListener("keydown", (e) => {
        if (e.key === "Escape") { e.preventDefault(); this.dialog.close(); }
      });
    }

    _showBackdrop() {
      if (!this.backdrop) {
        const b = document.createElement("div");
        b.className = "lm-steps-backdrop";
        b.addEventListener("click", () => { this.dialog.close(); });
        this.backdrop = b;
      }
      if (!this.backdrop.isConnected) document.body.appendChild(this.backdrop);
    }

    _hideBackdrop() {
      if (this.backdrop && this.backdrop.isConnected) this.backdrop.remove();
    }

    // ---- Lib/Const reference panel ------------------------------------- //

    _initRefPanel() {
      // Bind the toggle button UNCONDITIONALLY and build the panel lazily on
      // first use. Constructing the panel eagerly here is fragile: if
      // window.LMStepsRefPanel isn't ready yet (script load order) or its
      // constructor throws once, the old code left refPanel permanently null
      // with the click handler never bound — a silent, unrecoverable no-op.
      if (this.refToggleBtn) {
        this.refToggleBtn.addEventListener("click", () => this._toggleRef());
      }
      this._ensureRefPanel();
    }

    // Lazily (re)build the reference panel. Returns true when a panel is ready.
    // Unlike the old eager path, the constructor error is logged (not swallowed)
    // so a genuine failure is visible in the console instead of silently dead.
    _ensureRefPanel() {
      if (this.refPanel) return true;
      if (!this.refEl || !window.LMStepsRefPanel) return false;
      try {
        this.refPanel = new window.LMStepsRefPanel(this.refEl);
      } catch (e) {
        console.error("参考面板初始化失败:", e);
        this.refPanel = null;
        return false;
      }
      // "Add new" (const / io) hook: the panel collects the field values and
      // hands them here; we delegate to the host and refresh the panel data.
      this.refPanel.onAdd = (kind, values) => this._addPoolEntry(kind, values);
      return true;
    }

    // Create a new reference-pool entry (kind: "io" | "const") via the host, then
    // reload the panel so the new row appears immediately. Rejects (surfaced by
    // the panel) when the host is unavailable or uniqueness is violated.
    async _addPoolEntry(kind, values) {
      if (typeof this.addPool !== "function") throw new Error("当前不可新增");
      const sheet = kind === "io" ? "io" : "const";
      await this.addPool(sheet, values);
      this._refLoaded = false;
      this._loadRefData();
    }

    // ---- Collapsible Reference Panel (参考 / JSON tabs) ---------------- //

    _initPanel() {
      const self = this;
      this.panelTabs.forEach((btn, index) => {
        btn.addEventListener("click", (e) => { e.preventDefault(); self._setTab(btn.dataset.tab); });
        // Arrow keys / Home / End move focus (and with it the roving tab stop)
        // without activating: showing a tab loads the ref lookup or starts the
        // JSON poll, so selection stays on click / Enter / Space.
        btn.addEventListener("keydown", (event) => {
          if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
          let nextIndex;
          switch (event.key) {
            case "ArrowLeft": nextIndex = (index + self.panelTabs.length - 1) % self.panelTabs.length; break;
            case "ArrowRight": nextIndex = (index + 1) % self.panelTabs.length; break;
            case "Home": nextIndex = 0; break;
            case "End": nextIndex = self.panelTabs.length - 1; break;
            default: return;
          }
          event.preventDefault();
          self._setTabStop(self.panelTabs[nextIndex]);
          self.panelTabs[nextIndex].focus();
        });
      });
      // Roving tabindex follows focus while arrowing, so put it back on the
      // selected tab when focus leaves the group. Otherwise the next Tab into
      // the strip lands on a tab that is not the one actually shown.
      if (this.panelTabList) {
        this.panelTabList.addEventListener("focusout", (event) => {
          if (self.panelTabList.contains(event.relatedTarget)) return;
          const selected = self.panelTabs.find((b) => b.getAttribute("aria-selected") === "true");
          self._setTabStop(selected || null);
        });
      }
      if (this.panelCollapseBtn) {
        this.panelCollapseBtn.addEventListener("click",
          (e) => { e.preventDefault(); self._collapsePanel(); });
      }
      this._initPanelResize();
      // The markup already carries the default state; syncing keeps the ARIA
      // state authoritative if the markup and activeTab ever drift apart.
      this._syncTabA11y();
      // Start collapsed (the requirement: default folded).
      if (this.panelEl) this.panelEl.hidden = true;
    }

    _readPanelWidth() {
      let w = 320;
      try {
        const v = parseInt(localStorage.getItem("lm-refpanel-w"), 10);
        if (v) w = v;
      } catch (_e) { /* storage may be unavailable */ }
      return Math.min(Math.max(w, 240), 900);
    }

    _applyPanelWidth() {
      if (this.panelEl) this.panelEl.style.flexBasis = this._panelWidth + "px";
    }

    // Drag the panel's left edge to resize it. The panel is docked on the RIGHT,
    // so dragging left widens it. Width is clamped to leave room for the grid and
    // persisted to localStorage so it survives reopen / reload.
    _initPanelResize() {
      const rz = this.panelResizer, panel = this.panelEl;
      if (!rz || !panel) return;
      const self = this;
      let startX = 0, startW = 0, main = null;
      const onMove = (e) => {
        const dx = e.clientX - startX;
        let w = startW - dx;
        const maxW = main ? Math.max(240, main.clientWidth - 200) : 900;
        w = Math.min(Math.max(w, 240), maxW);
        self._panelWidth = w;
        panel.style.flexBasis = w + "px";
        self._nudgeView();
      };
      const onUp = () => {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
        document.body.classList.remove("lm-refpanel-resizing");
        try { localStorage.setItem("lm-refpanel-w", String(self._panelWidth)); }
        catch (_e) { /* best-effort persist */ }
      };
      rz.addEventListener("mousedown", (e) => {
        e.preventDefault();
        startX = e.clientX;
        startW = panel.getBoundingClientRect().width;
        main = panel.parentElement;
        document.body.classList.add("lm-refpanel-resizing");
        document.addEventListener("mousemove", onMove);
        document.addEventListener("mouseup", onUp);
      });
    }

    _isPanelOpen() { return !!(this.panelEl && !this.panelEl.hidden); }

    // Roving tab stop: exactly one tab (the active one) is in the page tab order,
    // so Tab leaves the tablist instead of stepping through every tab.
    _setTabStop(target) {
      this.panelTabs.forEach((b) => { b.tabIndex = b === target ? 0 : -1; });
    }

    // Mirror the active tab into the ARIA tab semantics (aria-selected plus the
    // roving tab stop). Called wherever the is-on class is synced so the two
    // never drift apart.
    _syncTabA11y() {
      const selected = this.panelTabs.find((b) => b.dataset.tab === this.activeTab)
        || this.panelTabs[0] || null;
      this.panelTabs.forEach((b) => {
        b.setAttribute("aria-selected", String(b === selected));
      });
      this._setTabStop(selected);
    }

    _openPanel(tab) {
      if (!this.panelEl) return;
      this.panelEl.hidden = false;
      this._applyPanelWidth();
      this._setTab(tab || this.activeTab || "ref");
    }

    _collapsePanel() {
      this._stopJsonSync();
      if (this.panelEl) this.panelEl.hidden = true;
      this._syncPanelButtons();
      this._nudgeView();
    }

    // Switch the active tab (also used to open a given tab). Only the active tab's
    // pane is shown; the JSON poll runs solely while the JSON tab is visible.
    _setTab(tab) {
      if (!this.panelEl) return;
      if (tab !== "ref" && tab !== "json") tab = "ref";
      this.activeTab = tab;
      this.panelTabs.forEach((b) => b.classList.toggle("is-on", b.dataset.tab === tab));
      this._syncTabA11y();
      this.panelEl.querySelectorAll(".lm-refpanel-pane")
        .forEach((p) => { p.hidden = p.dataset.pane !== tab; });
      if (tab === "ref") {
        this._stopJsonSync();
        if (this._ensureRefPanel()) {
          this._loadRefData();
          if (typeof this.refPanel.focusSearch === "function") this.refPanel.focusSearch();
        }
      } else {
        this._startJsonSync();
      }
      this._syncPanelButtons();
      this._nudgeView();
    }

    // Reset to the default-collapsed state with the 参考 tab pre-selected, called
    // on each open() so a freshly opened item never inherits the prior panel state.
    _resetPanel() {
      this._stopJsonSync();
      this.activeTab = "ref";
      if (this.panelEl) {
        this.panelEl.hidden = true;
        this.panelEl.querySelectorAll(".lm-refpanel-pane")
          .forEach((p) => { p.hidden = p.dataset.pane !== "ref"; });
      }
      this.panelTabs.forEach((b) => b.classList.toggle("is-on", b.dataset.tab === "ref"));
      this._syncTabA11y();
      this._syncPanelButtons();
    }

    _syncPanelButtons() {
      const open = this._isPanelOpen();
      if (this.refToggleBtn) {
        this.refToggleBtn.classList.toggle("is-on", open && this.activeTab === "ref");
      }
      if (this.jsonToggleBtn) {
        this.jsonToggleBtn.classList.toggle("is-on", open && this.activeTab === "json");
      }
    }

    // The Univer canvas shares the flex row with the panel; nudge a relayout so it
    // reflows to the width freed/taken when the panel opens, closes, or resizes.
    _nudgeView() {
      if (this.view && typeof this.view.resize === "function") {
        requestAnimationFrame(() => { try { this.view.resize(); } catch (_e) { /* noop */ } });
      }
    }

    _toggleRef() {
      if (this._isPanelOpen() && this.activeTab === "ref") this._collapsePanel();
      else this._openPanel("ref");
    }

    // Pull the current project's Lib/Const rows via the host-provided callback
    // and hand them to BOTH the search panel (feature A) and the Univer view
    // (feature C: サブルーチン hover definitions). Cached per open() so repeated
    // toggles are free; reset on each open() so lib/const edits are reflected.
    _loadRefData() {
      if (!this.loadRef || this._refLoaded) return;
      this._refLoaded = true;
      Promise.resolve()
        .then(() => this.loadRef())
        .then((data) => {
          data = data || {};
          this._refData = data;  // a Univer view mounted later still needs it
          this._constResolver = (global.LMConstDisplay && typeof global.LMConstDisplay.createConstResolver === "function")
            ? global.LMConstDisplay.createConstResolver(Array.isArray(data.const) ? data.const : [])
            : null;
          if (this.refPanel) this.refPanel.setData(data);
          if (this.view && typeof this.view.setRefData === "function") {
            try { this.view.setRefData(data); } catch (_e) { /* best-effort */ }
          }
          if (!this.view) this._refreshBuiltinTooltips();
        })
        .catch(() => { this._refLoaded = false; });
    }

    _stepCellTooltip(value, opts) {
      if (!this._constResolver) return "";
      try { return this._constResolver.formatTooltip(value, opts) || ""; }
      catch (_e) { return ""; }
    }

    _refreshBuiltinTooltips() {
      if (!this.host) return;
      this.host.querySelectorAll(".lm-st-cell").forEach((el) => {
        if (el.dataset.arr === "inputs" || el.dataset.arr === "expecteds") {
          el.title = this._stepCellTooltip(el.value);
        } else if (el.dataset.f === "args") {
          el.title = this._stepCellTooltip(el.value, { asArgs: true });
        }
      });
    }

    // Lazily mount the Univer steps view into the dialog body. Falls back to the
    // built-in tables on any failure. The force-string display policy is a
    // mount-time preset; reuse the workbook only while that policy is unchanged.
    _ensureView() {
      const textCells = this.viewOpts?.layout?.textCells === true;
      if (this.view && this._viewTextCells === textCells) return;
      if (this.view) this._destroyView();
      const mgr = global.LMUniverSteps;
      if (mgr && typeof mgr.mount === "function") {
        try {
          this.host.replaceChildren();
          this.view = mgr.mount(this.host, { textCells });
          this._viewTextCells = textCells;
          this.engine = "univer";
          try { global.LMUniverAppearance?.attach(this.view); } catch (_e) {}
          try { this._bindDecisionJump(); } catch (_e) {}
        } catch (e) {
          console.warn("Univer steps mount failed, using built-in editor:", e);
          this.view = null;
          this.engine = "builtin";
        }
      }
    }

    // Pages that only prefetch the Univer bundle wait for it behind a short
    // placeholder and then render straight into Univer. Rendering the built-in
    // tables first and swapping them out a moment later read as the drawer
    // turning into a different editor. A bundle that fails, or takes longer
    // than UNIVER_WAIT_MS, falls back to the built-in tables. Returns true when
    // it took over the first render.
    _renderWhenLoaded(item) {
      if (this.view) return false;
      const loading = loadUniverBundle();
      if (!loading) return false;
      const token = {};
      this._awaitingUniver = token;
      this.host.innerHTML = '<div class="lm-steps-loading" role="status">正在加载表格编辑器…</div>';
      const finish = (ok) => {
        if (this._awaitingUniver !== token) return;   // already finished, or another open
        this._awaitingUniver = null;
        if (this.item !== item || !this.dialog.open) return;
        if (ok) this._ensureView();
        if (this.view && this._refData && typeof this.view.setRefData === "function") {
          try { this.view.setRefData(this._refData); } catch (_e) { /* best-effort */ }
        }
        this.render();
        if (this.view && typeof this.view.resize === "function") {
          requestAnimationFrame(() => {
            try { this.view.resize(); } catch (_e) { /* best-effort */ }
          });
        }
      };
      loading.then(finish);
      setTimeout(() => finish(false), UNIVER_WAIT_MS);
      return true;
    }

    // Clicking a branch decision comment ("if ( … )") jumps to the first input
    // cell the host marked for that step: in a TestCsv those are the values the
    // decision reads, often hundreds of columns to the right. Only decision
    // lines jump, so outcome rows (TRUE / FALSE) stay editable comments; a
    // sheet without input marks (every Silver steps table) never moves.
    _bindDecisionJump() {
      const view = this.view;
      const api = view && view.univerAPI;
      if (!api || !api.Event || !api.Event.CellClicked || typeof api.addEvent !== "function") return;
      this._jumpListener = api.addEvent(api.Event.CellClicked, (p) => {
        try { this._jumpFromDecision(p && p.row); } catch (_e) { /* best-effort */ }
      });
    }

    _jumpFromDecision(row) {
      const view = this.view;
      if (!view || typeof row !== "number") return;
      const commentRows = Array.from(view.commentRows || []);
      const stepRows = view.stepRows || [];
      if (commentRows.indexOf(row) < 0) return;
      const sheet = view.univerAPI.getActiveWorkbook().getActiveSheet();
      if (!DECISION_LINE.test(String(sheet.getRange(row, 0).getValue() || ""))) return;
      // A comment row belongs to the step whose value row follows it.
      const step = stepRows.findIndex((stepRow) => stepRow > row);
      if (step < 0) return;
      const inputs = (this.viewOpts.marks || [])
        .filter((m) => m.step === step && m.kind === "input").map((m) => m.index);
      if (!inputs.length) return;
      const left = ((view.layout && view.layout.left) || []).length;
      const col = left + Math.min.apply(null, inputs);
      sheet.getRange(stepRows[step], col).activate();
      // activate() moves the selection, not the viewport: bring the column in,
      // with a few columns of context and the decision row still on screen.
      if (typeof sheet.scrollToCell === "function") sheet.scrollToCell(Math.max(row - 1, 1), Math.max(col - 3, 0));
    }

    // Dispose the current Univer workbook (if any) and clear the dialog body so
    // the next open() mounts a clean instance. No-op for the built-in tables.
    _destroyView() {
      if (this._jumpListener) {
        try { this._jumpListener.dispose(); } catch (_e) { /* best-effort */ }
        this._jumpListener = null;
      }
      if (this.view) {
        try {
          if (typeof this.view.dispose === "function") this.view.dispose();
        } catch (e) { /* best-effort teardown */ }
      }
      this.view = null;
      this.engine = "builtin";
      if (this.host) this.host.replaceChildren();
    }

    // Pull the latest edits out of the active view into this.doc so toolbar
    // mutations (add row/column) and save never lose in-cell changes. No-op for
    // the built-in tables, which mutate this.doc live via input events.
    _pull() {
      if (this.view && typeof this.view.getDoc === "function") {
        try { this.doc = parseDoc(this.view.getDoc()); } catch (e) {
          if ((this.viewOpts.layout || {}).commentField) throw e;
        }
      }
    }

    // Commit any in-progress cell edit before we read the model. Univer keeps an
    // in-cell editor value out of the sheet model until the editor blurs, so
    // getDoc()/_pull() would otherwise drop the last, uncommitted edit — which is
    // what made "编辑后直接保存" lose the just-typed value ("不能保存"). Blurring the
    // focused editor element flushes it; we yield a frame so Univer's commit
    // mutation lands in the model before _pull() reads it.
    async _flushEdit() {
      try {
        const ae = document.activeElement;
        if (ae && typeof ae.blur === "function" && this.host && this.host.contains(ae)) {
          ae.blur();
          await new Promise((r) => setTimeout(r, 60));
        }
      } catch (e) { /* best effort */ }
    }

    // Drive Ctrl+C / Cmd+C for the steps drawer ourselves. Two coexisting Univer
    // roots (main grid + this drawer) each register a global keydown
    // ShortcutService, so Univer's own copy is ambiguous across roots and fails in
    // the drawer. We intercept at the window CAPTURE phase (runs before any
    // document-level Univer listener), and only when the drawer is open AND focus
    // is inside its host, so the main grid keeps working normally. We build TSV
    // from the current selection and write it to the clipboard directly (with an
    // execCommand fallback that works over plain-http LAN), then stop the event so
    // Univer never sees this Ctrl+C.
    _installCopyGuard() {
      if (this._copyGuard) return;
      const self = this;
      this._copyGuard = (e) => {
        const mod = e.ctrlKey || e.metaKey;
        const key = (e.key || "").toLowerCase();
        if (!mod || e.altKey) return;
        if (!self.dialog || !self.dialog.open) return;
        // Ctrl/Cmd+S saves the drawer. The two coexisting Univer roots each own a
        // global keydown ShortcutService, so an in-Univer Save is ambiguous and
        // the browser's "save page" default leaks through. Intercept at window
        // capture whenever the drawer is open (regardless of focus) and drive our
        // own save. Works even while a cell editor holds focus. Saving keeps the
        // drawer open (see _save), so Ctrl+S is a non-dismissing quick-save.
        if (key === "s" && !e.shiftKey) {
          e.preventDefault();
          e.stopImmediatePropagation();
          // A read-only view has nothing to save, and a submitting save starts
          // a workflow step, which must take an explicit button press.
          if (!self.viewOpts.readOnly && !self.closeOnSave) self._save();
          return;
        }
        if (key !== "c" || e.shiftKey) return;
        const ae = document.activeElement;
        if (!self.host || !(self.host.contains(ae) || ae === self.host)) return;
        if (!self.view || typeof self.view.getSelectionTSV !== "function") return;
        let tsv;
        try { tsv = self.view.getSelectionTSV(); } catch (_e) { tsv = null; }
        if (tsv == null) return;
        e.preventDefault();
        e.stopImmediatePropagation();
        self._writeClipboard(tsv);
      };
      window.addEventListener("keydown", this._copyGuard, true);
    }

    _writeClipboard(text) {
      try {
        if (navigator.clipboard && window.isSecureContext && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(text).catch(() => this._legacyCopy(text));
          return;
        }
      } catch (_e) { /* fall through */ }
      this._legacyCopy(text);
    }

    _legacyCopy(text) {
      try {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.setAttribute("readonly", "");
        ta.style.position = "fixed";
        ta.style.top = "-1000px";
        ta.style.opacity = "0";
        (this.dialog || document.body).appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      } catch (_e) { /* best effort */ }
    }

    _wire() {
      const self = this;
      this._installCopyGuard();
      this.dialog.querySelector("#lm-steps-save")
        .addEventListener("click", (e) => { e.preventDefault(); self._save(); });
      const fs = this.dialog.querySelector("#lm-steps-fullscreen");
      if (fs) fs.addEventListener("click", (e) => { e.preventDefault(); self._toggleFullscreen(); });
      if (this.jsonToggleBtn) {
        this.jsonToggleBtn.addEventListener("click", (e) => { e.preventDefault(); self._toggleJson(); });
      }
      if (this.enqueueBtn) {
        this.enqueueBtn.addEventListener("click", (e) => { e.preventDefault(); self._enqueue(); });
      }
    }

    // Render the current run status of this item's test task next to the title.
    // ``status`` null/empty means the test has never been queued -> "noTask".
    _setStatus(status) {
      if (!this.statusEl) return;
      const s = status ? String(status) : "";
      this.statusEl.hidden = false;
      // LMPill also supplies the zh label; this used to render the raw
      // English `passed` beside a task list rendering `通过`.
      LMPill.apply(this.statusEl, s);
    }

    async _refreshStatus() {
      // Status is only meaningful for rows that carry a test_id (the test sheet).
      if (!this.testId || typeof this.getStatus !== "function") {
        if (this.statusEl) this.statusEl.hidden = true;
        return;
      }
      this._setStatus(null);
      try {
        const status = await this.getStatus(this.testId);
        this._setStatus(status);
      } catch (e) {
        this._setStatus(null);
      }
    }

    async _enqueue() {
      if (!this.testId || typeof this.onEnqueue !== "function") return;
      const btn = this.enqueueBtn;
      if (btn) btn.disabled = true;
      this.errEl.hidden = true;
      try {
        await this._flushEdit();
        if (this._flushTimer) { clearTimeout(this._flushTimer); this._flushTimer = null; }
        this._pull();
        const serialized = this._serialize();
        if (typeof this.onPrepare === "function") {
          this._suppressRemote = true;
          try {
            await this.onPrepare(JSON.stringify(serialized));
          } finally {
            setTimeout(() => { this._suppressRemote = false; }, 0);
          }
        } else if (this.live) {
          this._commitLive();
        }
        await this.onEnqueue(this.testId);
        this._setStatus("queued");
      } catch (ex) {
        this.errEl.textContent = (ex && ex.message) || "入隊失敗";
        this.errEl.hidden = false;
      } finally {
        if (btn) btn.disabled = false;
        this._refreshStatus();
      }
    }

    // Toggle between the bottom drawer and a full-screen editor. Univer needs a
    // resize nudge after the container size changes so its canvas re-lays out.
    _toggleFullscreen() {
      const full = this.dialog.classList.toggle("lm-steps-drawer-full");
      const btn = this.dialog.querySelector("#lm-steps-fullscreen");
      if (btn) btn.textContent = full ? "🗗 退出全屏" : "⛶ 全屏";
      if (this.view && typeof this.view.resize === "function") {
        try { this.view.resize(); } catch (e) { /* ignore */ }
      } else {
        try { window.dispatchEvent(new Event("resize")); } catch (e) { /* ignore */ }
      }
    }

    // ---- JSON code-editor drawer (right half-screen) ------------------- //

    // Lazily build the CodeMirror-style editor and bind its change handler.
    _ensureJsonEditor() {
      if (this.jsonEditor || !this.jsonHost || !window.LMCodeEditor) return this.jsonEditor;
      this.jsonEditor = new window.LMCodeEditor(this.jsonHost, {
        onChange: (text) => this._onJsonInput(text),
      });
      if (typeof this.jsonEditor.onError === "function") {
        this.jsonEditor.onError((msg) => {
          if (!this.jsonErrEl) return;
          this.jsonErrEl.textContent = msg || "";
        });
      }
      return this.jsonEditor;
    }

    _toggleJson() {
      if (this._isPanelOpen() && this.activeTab === "json") this._collapsePanel();
      else this._openPanel("json");
    }

    // Start mirroring the sheet into the JSON editor while the JSON tab is active.
    // The Univer view has no change event, so we poll. Stopped on tab-switch/close.
    _startJsonSync() {
      if (!this._ensureJsonEditor()) return;
      this._jsonSyncFromView(true);
      if (this._jsonTimer) clearInterval(this._jsonTimer);
      this._jsonTimer = setInterval(() => this._jsonSyncFromView(false), 500);
    }

    _stopJsonSync() {
      if (this._jsonTimer) { clearInterval(this._jsonTimer); this._jsonTimer = null; }
      if (this._jsonApplyTimer) { clearTimeout(this._jsonApplyTimer); this._jsonApplyTimer = null; }
    }

    // Read the authoritative doc out of the sheet, pretty-print it, and refresh
    // the editor text — unless the user is typing in it (don't fight the caret).
    _jsonSyncFromView(force) {
      if (!this.jsonEditor || !this.jsonDrawer || this.jsonDrawer.hidden) return;
      if (!force && this.jsonEditor.isFocused()) return;
      let json;
      try {
        this._pull();                       // sheet -> this.doc (no-op sans view)
        json = JSON.stringify(this._serialize(), null, 2);
      } catch (_e) { return; }
      if (force || json !== this.jsonEditor.getValue()) {
        this.jsonEditor.setValue(json, true); // silent: not a user edit
        this.jsonEditor.setError("");
      }
    }

    // The user edited the JSON text: validate + push it into the sheet (debounced
    // so we don't reset the Univer canvas on every keystroke).
    _onJsonInput(_text) {
      if (this._jsonApplyTimer) clearTimeout(this._jsonApplyTimer);
      this._jsonApplyTimer = setTimeout(() => {
        this._jsonApplyTimer = null;
        this._applyJsonToView();
      }, 350);
    }

    _applyJsonToView() {
      if (!this.jsonEditor) return;
      const text = this.jsonEditor.getValue();
      let parsed;
      try {
        parsed = JSON.parse(text);
      } catch (ex) {
        this.jsonEditor.setError("JSON 解析错误：" + ((ex && ex.message) || "无效 JSON"));
        return;
      }
      this.jsonEditor.setError("");
      // Normalise into the editor's working shape and push it into the sheet so
      // the Univer view (or the built-in tables) reflect the edited JSON live.
      this.doc = parseDoc(parsed);
      this._syncStepArity();
      this._applyingRemote = true;         // this is a JSON->sheet apply, not a sheet edit
      try { this._rerenderFromDoc(); } finally { this._applyingRemote = false; }
      // Propagate to collaborators (debounced) exactly like a sheet edit would.
      if (this.live) this._scheduleLiveFlush();
    }

    open(item, opts) {
      // Detach any binding from a previously opened item before switching.
      this._unbindLive();
      this.item = item;
      this.live = (opts && opts.live) || null;
      this.onSave = (opts && opts.onSave) || null;
      this.onPrepare = (opts && opts.onPrepare) || null;
      this.onEnqueue = (opts && opts.onEnqueue) || null;
      this.getStatus = (opts && opts.getStatus) || null;
      this.loadRef = (opts && opts.loadRef) || null;
      this.addPool = (opts && opts.addPool) || null;
      if (this.refPanel) this.refPanel.canAdd = typeof this.addPool === "function";
      // Re-fetch lib/const on each open so edits elsewhere are reflected; if the
      // panel is already visible, refresh it now, otherwise it loads on toggle.
      this._refLoaded = false;
      this._refData = null;
      this._constResolver = null;
      if (!this.loadRef && this.view && typeof this.view.setRefData === "function") {
        try { this.view.setRefData(null); } catch (_e) { /* best-effort */ }
      }
      // The Reference Panel always starts collapsed for a newly opened item.
      this._resetPanel();
      this.testId = (opts && opts.testId != null) ? String(opts.testId).trim() : "";
      this.fieldKey = (opts && opts.fieldKey) || "steps";
      this.viewOpts = {
        layout: (opts && opts.layout) || null,
        readOnly: !!(opts && opts.readOnly),
        marks: (opts && opts.marks) || [],
      };
      this.closeOnSave = !!(opts && opts.closeOnSave);
      if (this.headingEl) this.headingEl.textContent = (opts && opts.heading) || "步骤明细编辑";
      if (this.saveBtn) {
        this.saveBtn.hidden = this.viewOpts.readOnly;
        this.saveBtn.textContent = (opts && opts.saveLabel) || "保存步骤";
      }
      // Hosts without Lib/Const references (and the JSON view, which edits the
      // same steps) turn both tools off.
      const tools = !(opts && opts.references === false);
      if (this.refToggleBtn) this.refToggleBtn.hidden = !tools;
      if (this.jsonToggleBtn) this.jsonToggleBtn.hidden = !tools;
      this.doc = parseDoc(item[this.fieldKey]);
      this.errEl.hidden = true;
      // The enqueue button + status badge only apply to rows with a test_id.
      const canEnqueue = !!(this.testId && this.onEnqueue);
      if (this.enqueueBtn) this.enqueueBtn.hidden = !canEnqueue;
      if (this.enqueueBtn) this.enqueueBtn.disabled = false;
      this._refreshStatus();
      // Always reopen as the bottom drawer (not full-screen).
      this.dialog.classList.remove("lm-steps-drawer-full");
      const fsBtn = this.dialog.querySelector("#lm-steps-fullscreen");
      if (fsBtn) fsBtn.textContent = "⛶ 全屏";
      // Prefer the row's test_id (the key used for enqueue/run) so the drawer
      // header reflects an edited test_id; fall back to case_id/title/#id for
      // sheets/rows without a test_id.
      this.titleEl.textContent =
        this.testId || item.case_id || item.title || `#${item.id}`;
      this._syncStepArity();
      // Show NON-modally (with our own backdrop) so Univer's cell editor stays
      // interactive — see the constructor note. Show first so the Univer canvas
      // mounts with a non-zero size, then render.
      this._showBackdrop();
      this.dialog.show();
      // Reuse the mounted Univer workbook across items (mounted once, lazily).
      // setDoc() (called by render()) resets the sheet + table geometry, so the
      // reused view renders this item correctly without a costly re-create.
      this._ensureView();
      if (!this._renderWhenLoaded(item)) this.render();
      // The dialog is display:none while closed, so a reused Univer canvas may
      // have been laid out against a zero-size host. Nudge a relayout once the
      // re-shown dialog has non-zero size so the grid paints on reopen.
      if (this.view && typeof this.view.resize === "function") {
        requestAnimationFrame(() => {
          try { this.view.resize(); } catch (e) { /* best-effort */ }
        });
      }
      // Load lib/const references for this open: feeds the サブルーチン hover
      // definitions (feature C) even when the search panel is never opened, and
      // refreshes the panel too if it happens to be visible.
      this._loadRefData();
      // Bind the step-detail editor to the row's nested steps CRDT so concurrent
      // edits merge and remote changes appear live (item 3). No-op in REST mode.
      this._bindLive();
      // If the JSON drawer is open, refresh it to this newly-opened item.
      if (this.jsonDrawer && !this.jsonDrawer.hidden) this._jsonSyncFromView(true);
    }

    _addStep() {
      this.doc.steps.push({
        no: this.doc.steps.length + 1, purpose: "", operation: "",
        subroutine: "", args: "",
        inputs: this.doc.input_signals.map(() => ""),
        expecteds: this.doc.expected_signals.map(() => ""),
        timing: "",
      });
    }

    _syncStepArity() {
      const ni = this.doc.input_signals.length;
      const ne = this.doc.expected_signals.length;
      this.doc.steps.forEach((s) => {
        while (s.inputs.length < ni) s.inputs.push("");
        s.inputs.length = ni;
        while (s.expecteds.length < ne) s.expecteds.push("");
        s.expecteds.length = ne;
      });
    }

    render() {
      this._rerenderFromDoc();
      // A structural/content change the user just made — propagate it to peers
      // (debounced). Skip when WE are re-rendering an incoming remote change.
      if (this.live && !this._applyingRemote) this._scheduleLiveFlush();
    }

    _rerenderFromDoc() {
      // Univer view owns the dialog body: hand it the doc and stop (never wipe
      // its canvas with innerHTML).
      if (this.view) { this.view.setDoc(this.doc, this.viewOpts); return; }
      // Waiting for the Univer bundle: this.doc stays current and is rendered
      // once the wait ends, so nothing flashes the built-in tables meanwhile.
      if (this._awaitingUniver) return;
      const layout = Object.assign({}, DEFAULT_LAYOUT, this.viewOpts.layout || {});
      this.host.innerHTML =
        (layout.signalSheets && !this.viewOpts.readOnly
          ? this._signalsTable("input") + this._signalsTable("expected") : "") +
        this._stepsTable(layout, this.viewOpts.readOnly);
      this._bind();
    }

    // ---- live steps CRDT binding (item 3) ------------------------------ //

    _bindLive() {
      if (!this.live || typeof this.live.getMap !== "function") return;
      let map = null;
      try { map = this.live.getMap(); } catch (_e) { map = null; }
      if (!map || typeof map.observeDeep !== "function") return;
      this._stepsMap = map;
      this._stepsObserver = () => this._onRemoteSteps();
      try { map.observeDeep(this._stepsObserver); } catch (_e) { this._stepsObserver = null; }
      // Debounced flush of local edits into the CRDT: Univer's cell editor and
      // the built-in inputs both live inside the host, so their input/keyup and
      // the toolbar clicks bubble here; focusout is the reliable commit point for
      // a Univer cell edit (its value only lands in the model on blur).
      const self = this;
      this._liveHostHandler = (e) => {
        if (e && e.type === "focusout") { self._commitLive(); self._applyPendingRemote(); }
        else self._scheduleLiveFlush();
      };
      ["input", "keyup", "change", "click", "focusout"].forEach((t) => {
        this.host.addEventListener(t, this._liveHostHandler, true);
      });
    }

    _unbindLive() {
      if (this._flushTimer) { clearTimeout(this._flushTimer); this._flushTimer = null; }
      if (this._stepsMap && this._stepsObserver) {
        try { this._stepsMap.unobserveDeep(this._stepsObserver); } catch (_e) { /* noop */ }
      }
      if (this._liveHostHandler && this.host) {
        ["input", "keyup", "change", "click", "focusout"].forEach((t) => {
          try { this.host.removeEventListener(t, this._liveHostHandler, true); } catch (_e) { /* noop */ }
        });
      }
      this._stepsMap = null;
      this._stepsObserver = null;
      this._liveHostHandler = null;
      this._remotePending = false;
    }

    _scheduleLiveFlush() {
      if (!this.live) return;
      if (this._flushTimer) clearTimeout(this._flushTimer);
      this._flushTimer = setTimeout(() => { this._flushTimer = null; this._commitLive(); }, 600);
    }

    // Pull the current doc out of the editor and diff-write it into the CRDT.
    _commitLive() {
      if (!this.live || typeof this.live.commit !== "function") return;
      if (this._applyingRemote) return;
      this._pull();
      let doc;
      try { doc = this._serialize(); } catch (_e) { return; }
      this._suppressRemote = true;
      try { this.live.commit(doc); } catch (_e) { /* row may be gone; ignore */ }
      // Release the echo-guard after the observer for our own write has fired.
      setTimeout(() => { this._suppressRemote = false; }, 0);
    }

    // A peer changed this row's steps. Re-render unless the guard is set (our own
    // write) or the user is mid-edit (then defer until they blur/flush).
    _onRemoteSteps() {
      if (this._suppressRemote || this._applyingRemote) return;
      if (this._isBusy()) { this._remotePending = true; return; }
      this._applyRemoteNow();
    }

    _applyPendingRemote() {
      if (this._remotePending && !this._isBusy()) this._applyRemoteNow();
    }

    _applyRemoteNow() {
      if (!this._stepsMap || !this.live) return;
      let plain;
      try { plain = this.live.toDoc(this._stepsMap); } catch (_e) { return; }
      this._applyingRemote = true;
      try {
        this.doc = parseDoc(JSON.stringify(plain));
        this._syncStepArity();
        this._rerenderFromDoc();
      } finally {
        this._applyingRemote = false;
        this._remotePending = false;
      }
    }

    // True while the user has an editable focused inside the drawer (a Univer
    // cell editor or a built-in input) — re-rendering then would clobber typing.
    _isBusy() {
      const ae = document.activeElement;
      if (!ae || !this.host) return false;
      if (!(this.host.contains(ae) || ae === this.host)) return false;
      const tag = (ae.tagName || "").toLowerCase();
      return tag === "input" || tag === "textarea" || ae.isContentEditable === true;
    }

    _signalsTable(kind) {
      const list = kind === "input" ? this.doc.input_signals : this.doc.expected_signals;
      const label = kind === "input" ? "入力値 (输入信号)" : "期待値 (期望信号)";
      const rows = list.map((sig, i) => `
        <tr>
          <td class="lm-se-idx">${i + 1}</td>
          <td><input class="lm-input lm-se-cell" data-kind="${kind}" data-i="${i}" value="${esc(joinSig(sig))}" placeholder="名称(路径)"></td>
          <td><button class="btn btn-sm lm-se-del" data-kind="${kind}" data-i="${i}">删除</button></td>
        </tr>`).join("");
      return `<div class="lm-se-block">
        <h4>${label}</h4>
        <table class="dt lm-se-table">
          <thead><tr><th scope="col">#</th><th scope="col">名称(路径)</th><th scope="col"><span class="lm-sr-only">操作</span></th></tr></thead>
          <tbody>${rows || `<tr><td colspan="3" class="lm-muted">无</td></tr>`}</tbody>
        </table>
        <div class="lm-se-actions">
          <button class="btn btn-sm lm-se-add" data-kind="${kind}">+ 添加信号</button>
        </div></div>`;
    }

    _stepsTable(layout, readOnly) {
      const inNames = this.doc.input_signals.map((s) => s[0] || "入力");
      const exNames = this.doc.expected_signals.map((s) => s[0] || "期待");
      const ro = readOnly ? " readonly" : "";
      const field = (s, i, f, cls) => {
        const tip = f === "args" ? this._stepCellTooltip(s[f], { asArgs: true }) : "";
        return `<td><input class="lm-input lm-st-cell${cls || ""}" data-i="${i}" data-f="${f}" value="${esc(s[f])}"${tip ? ` title="${esc(tip)}"` : ""}${ro}></td>`;
      };
      const head =
        layout.left.map((c) => `<th scope="col"${c[0] === "no" ? ' class="lm-st-no"' : ""}>${esc(c[1])}</th>`).join("") +
        inNames.map((n) => `<th scope="col" class="lm-st-sig-in" title="入力信号">${esc(n)}</th>`).join("") +
        exNames.map((n) => `<th scope="col" class="lm-st-sig-ex" title="期待信号">${esc(n)}</th>`).join("") +
        layout.right.map((c) => `<th scope="col">${esc(c[1])}</th>`).join("") +
        (readOnly ? "" : '<th scope="col"><span class="lm-sr-only">操作</span></th>');
      const rows = this.doc.steps.map((s, i) => {
        const commentRows = layout.commentField && s[layout.commentField]
          ? String(s[layout.commentField]).split(/\r\n?|\n/).map((line, index) =>
            `<tr class="lm-st-comment"><td colspan="${inNames.length + exNames.length + (readOnly ? 0 : 1)}">` +
            `<input class="lm-input lm-st-cell" data-i="${i}" data-f="${esc(layout.commentField)}" ` +
            `data-comment-line="${index}" value="${esc(line)}"${ro}></td></tr>`).join("") : "";
        const inCells = s.inputs.map((v, j) => {
          const tip = this._stepCellTooltip(v);
          return `<td${layout.commentField ? ' class="lm-st-sig-in"' : ""}><input class="lm-input lm-st-cell" data-i="${i}" data-arr="inputs" data-j="${j}" value="${esc(v)}"${tip ? ` title="${esc(tip)}"` : ""}${ro}></td>`;
        }).join("");
        const exCells = s.expecteds.map((v, j) => {
          const tip = this._stepCellTooltip(v);
          return `<td${layout.commentField ? ' class="lm-st-sig-ex"' : ""}><input class="lm-input lm-st-cell" data-i="${i}" data-arr="expecteds" data-j="${j}" value="${esc(v)}"${tip ? ` title="${esc(tip)}"` : ""}${ro}></td>`;
        }).join("");
        return commentRows + `<tr>
          ${layout.left.map((c) => field(s, i, c[0], c[0] === "no" ? " lm-st-no" : "")).join("")}
          ${inCells}${exCells}
          ${layout.right.map((c) => field(s, i, c[0])).join("")}
          ${readOnly ? "" : `<td><button class="btn btn-sm lm-st-del" data-i="${i}">删除</button></td>`}
        </tr>`;
      }).join("");
      const colspan = layout.left.length + layout.right.length + 1 + inNames.length + exNames.length;
      return `<div class="lm-st-block">
        <h4>手順 (测试步骤)</h4>
        <div class="lm-st-scroll">
        <table class="dt lm-st-table">
          <thead><tr>${head}</tr></thead>
          <tbody>${rows || `<tr><td colspan="${colspan}" class="lm-muted">暂无步骤。</td></tr>`}</tbody>
        </table></div>
        ${readOnly ? "" : `<div class="lm-st-actions">
          <button class="btn btn-sm lm-st-add">+ 添加步骤</button>
        </div>`}</div>`;
    }

    _bind() {
      const self = this;
      this.host.querySelectorAll(".lm-se-cell").forEach((el) => {
        el.addEventListener("input", () => {
          const kind = el.dataset.kind;
          const list = kind === "input" ? self.doc.input_signals : self.doc.expected_signals;
          // Single cell holds ``名称(路径)``; parse it back to [name, path].
          list[Number(el.dataset.i)] = splitSig(el.value);
        });
        // The signal name feeds the 手順 (steps) column headers, so re-render on
        // commit (blur / Enter) to keep them in sync — but not on every keystroke,
        // which would steal focus mid-typing.
        el.addEventListener("change", () => { self.render(); });
      });
      // Add an input / expected signal, then grow every step row's cell arity
      // and re-render so the new 手順 column appears immediately.
      this.host.querySelectorAll(".lm-se-add").forEach((el) => {
        el.addEventListener("click", (e) => {
          e.preventDefault();
          const kind = el.dataset.kind;
          const list = kind === "input" ? self.doc.input_signals : self.doc.expected_signals;
          list.push(["", ""]);
          self._syncStepArity();
          self.render();
        });
      });
      this.host.querySelectorAll(".lm-st-add").forEach((el) => {
        el.addEventListener("click", (e) => {
          e.preventDefault();
          self._addStep();
          self.render();
        });
      });
      this.host.querySelectorAll(".lm-se-del").forEach((el) => {
        el.addEventListener("click", (e) => {
          e.preventDefault();
          const kind = el.dataset.kind;
          const list = kind === "input" ? self.doc.input_signals : self.doc.expected_signals;
          list.splice(Number(el.dataset.i), 1);
          self._syncStepArity();
          self.render();
        });
      });
      this.host.querySelectorAll(".lm-st-cell").forEach((el) => {
        el.addEventListener("input", () => {
          const step = self.doc.steps[Number(el.dataset.i)];
          if (el.dataset.arr) step[el.dataset.arr][Number(el.dataset.j)] = el.value;
          else if (el.dataset.commentLine != null) {
            const lines = String(step[el.dataset.f] || "").split(/\r\n?|\n/);
            lines[Number(el.dataset.commentLine)] = el.value;
            step[el.dataset.f] = lines.join("\n");
          }
          else step[el.dataset.f] = el.value;
          if (el.dataset.arr === "inputs" || el.dataset.arr === "expecteds") {
            el.title = self._stepCellTooltip(el.value);
          } else if (el.dataset.f === "args") {
            el.title = self._stepCellTooltip(el.value, { asArgs: true });
          }
        });
      });
      this.host.querySelectorAll(".lm-st-del").forEach((el) => {
        el.addEventListener("click", (e) => {
          e.preventDefault();
          self.doc.steps.splice(Number(el.dataset.i), 1);
          self.render();
        });
      });
    }

    _serialize() {
      const steps = this.doc.steps.map((s) => {
        const noNum = String(s.no).trim();
        const asInt = /^-?\d+$/.test(noNum) ? Number(noNum) : (s.no === "" ? null : s.no);
        return {
          no: asInt,
          purpose: s.purpose || null,
          operation: s.operation || null,
          subroutine: s.subroutine || null,
          args: s.args || null,
          inputs: s.inputs.map((v) => (v === "" ? null : v)),
          expecteds: s.expecteds.map((v) => (v === "" ? null : v)),
          timing: s.timing || null,
        };
      });
      return {
        input_signals: this.doc.input_signals.map((s) => [s[0] || "", s[1] || ""]),
        expected_signals: this.doc.expected_signals.map((s) => [s[0] || "", s[1] || ""]),
        steps,
      };
    }

    async _save() {
      if (this.viewOpts.readOnly) return;
      this.errEl.hidden = true;
      const btn = this.dialog.querySelector("#lm-steps-save");
      btn.disabled = true;
      try {
        await this._flushEdit();
        this._pull();
        const doc = this._serialize();
        const json = JSON.stringify(doc, null, 2);
        const savedSteps = this.onSave ? await this.onSave(json, doc) : null;
        if (this.closeOnSave) { this.dialog.close(); return; }
        // Keep the bottom drawer (Univer view) open after a successful save so
        // the user can keep editing — saving via the Save button OR Ctrl/Cmd+S
        // must NOT dismiss it. The host onSave already flashes a "步骤明细已保存"
        // toast for success feedback; Esc / the backdrop still close the drawer.
        //
        // Because the drawer no longer closes, its OWN Univer view must be
        // repainted to reflect the authoritative saved value (the server/CRDT
        // may normalise step numbering, defaults, arity). Re-seed the doc from
        // the saved payload when the host returns it, else from the JSON we just
        // serialised, then re-render — mirroring the remote-apply path
        // (_applyRemoteNow) so no redundant live flush is triggered.
        this.doc = parseDoc(savedSteps != null ? savedSteps : json);
        this._syncStepArity();
        this._rerenderFromDoc();
        // Reflect the authoritative saved value in the JSON drawer too.
        if (this.jsonDrawer && !this.jsonDrawer.hidden) this._jsonSyncFromView(true);
      } catch (ex) {
        this.errEl.textContent = (ex && ex.message) || "保存失败";
        this.errEl.hidden = false;
      } finally {
        btn.disabled = false;
      }
    }
  }

  const LMStepsEditor = {
    _instance: null,
    open(item, opts) {
      const dialog = document.getElementById("lm-steps-dialog");
      if (!dialog) { console.warn("steps dialog missing"); return; }
      if (!this._instance || this._instance.dialog !== dialog) {
        this._instance = new StepsEditor(dialog);
      }
      this._instance.open(item, opts);
    },
    close() {
      if (this._instance && this._instance.dialog.open) this._instance.dialog.close();
    },
    parseDoc,
  };

  global.LMStepsEditor = LMStepsEditor;
})(window);
