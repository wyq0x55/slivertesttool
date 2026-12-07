/*
 * ut_testcsv.js — window.LMTestCsv: a TestCsv (the shared WinAMS-format CSV
 * the LLVM pipeline executes) seen as a step table.
 *
 * The step-detail drawer (steps_editor.js) edits a columnar document of input
 * signals, expected signals and steps. A TestCsv maps onto it directly:
 *   mod line, 4th / 5th field → input / output column counts
 *   #COMMENT header           → the signal columns (shown, never edited: the
 *                               generator owns the column roles)
 *   ";…" lines                → the comment of the data row that follows
 *   ",v1,v2,…" lines          → one step: input values, then expected outputs
 * Everything the table does not show (the mod / % preamble, other lines,
 * trailing comments, result columns after the outputs) is carried through
 * unchanged, and an unchanged row keeps its original text, so serialising an
 * unedited table returns the original CSV.
 */
(function (window) {
  "use strict";

  var LABEL = ";$L$,";
  // Each comment has its own full-width sheet row before the related values.
  // The canonical document still has one step per case for CSV round-tripping.
  var LAYOUT = { left: [], right: [], signalSheets: false, commentField: "purpose",
                 autoRowHeight: false, freezeLeft: false, textCells: true };
  // Cell highlight colours, resolved from the UT tokens when a sheet is
  // painted. Univer's setBackgroundColor stores the string and parses it as a
  // CSS colour; its dark mode inverts explicit colours itself, so one concrete
  // light hex serves both themes. The literals are the fallback for a page
  // without the stylesheet and for unit tests, which run without a DOM.
  var MARK_FALLBACK = { mismatch: "#f9c9c9", branch: "#fff0b3", radix: "#e7d9ff" };
  var BRANCH_MAPPING = "ut-agent.branch-input-mapping/1";

  function markColors() {
    var colors = { ...MARK_FALLBACK };
    try {
      var doc = window.document;
      if (!doc || !doc.documentElement || typeof window.getComputedStyle !== "function") return colors;
      var css = window.getComputedStyle(doc.documentElement);
      var mismatch = css.getPropertyValue("--ut-mark-mismatch").trim();
      var branch = css.getPropertyValue("--ut-mark-branch").trim();
      if (mismatch) colors.mismatch = mismatch;
      if (branch) colors.branch = branch;
    } catch (_e) { /* stylesheet unavailable → light-theme literals */ }
    return colors;
  }

  function splitLine(line) {
    var fields = [], cur = "", quoted = false;
    for (var i = 0; i < line.length; i++) {
      var ch = line[i];
      if (quoted) {
        if (ch === '"' && line[i + 1] === '"') { cur += '"'; i++; }
        else if (ch === '"') quoted = false;
        else cur += ch;
      } else if (ch === '"') quoted = true;
      else if (ch === ",") { fields.push(cur); cur = ""; }
      else cur += ch;
    }
    fields.push(cur);
    return fields;
  }
  function joinLine(fields) {
    return fields.map(function (v) {
      v = v == null ? "" : String(v);
      return /[",\r\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v;
    }).join(",");
  }

  /* Parse CSV text; null when it is not a TestCsv (no #COMMENT header). */
  function parse(text) {
    var lines = String(text || "").replace(/\r\n?/g, "\n").split("\n");
    if (lines.length && lines.at(-1) === "") lines.pop();
    var at = -1;
    for (var i = 0; i < lines.length; i++) {
      if (lines[i].indexOf("#COMMENT") === 0) { at = i; break; }
    }
    if (at < 0) return null;
    var header = splitLine(lines[at]);
    var columns = header.slice(1);
    var mod = null;
    for (var j = 0; j < at; j++) if (lines[j].indexOf("mod,") === 0) { mod = splitLine(lines[j]); break; }
    var ni = mod ? parseInt(mod[3], 10) : NaN;
    var no = mod ? parseInt(mod[4], 10) : NaN;
    var declaredLayout = !!mod && /^\d+$/.test(mod[3]) && /^\d+$/.test(mod[4]) &&
      header[0] === "#COMMENT" && ni + no === columns.length;
    // Without usable counts every column is shown as an input.
    if (!(ni >= 0 && no >= 0 && ni + no <= columns.length)) { ni = columns.length; no = 0; }
    var rows = [], pending = [];
    lines.slice(at + 1).forEach(function (line) {
      if (line.charAt(0) === ",") {
        rows.push({ lead: pending, raw: line, fields: splitLine(line).slice(1) });
        pending = [];
      } else pending.push(line);
    });
    return { preamble: lines.slice(0, at + 1), columns: columns, ni: ni, no: no, declaredLayout: declaredLayout,
             rows: rows, tail: pending };
  }

  function commentOf(lead) {
    return lead.filter(function (line) { return line.charAt(0) === ";"; }).map(function (line) {
      return line.indexOf(LABEL) === 0 ? line.slice(LABEL.length) : line;
    }).join("\n");
  }
  // A column header without its "file.c/" scope, for a narrow table header.
  function shortName(column) {
    var slash = column.indexOf("/");
    return slash >= 0 ? column.slice(slash + 1) : column;
  }

  /* The step document the drawer renders. */
  function toDoc(model, labels) {
    function signal(column) { return [shortName(column), column]; }
    return {
      input_signals: model.columns.slice(0, model.ni).map(signal),
      expected_signals: model.columns.slice(model.ni, model.ni + model.no).map(signal),
      steps: model.rows.map(function (row, i) {
        return {
          no: i + 1, purpose: [commentOf(row.lead), labels && labels[i]].filter(Boolean).join("\n"),
          operation: "", subroutine: "", args: "",
          inputs: row.fields.slice(0, model.ni),
          expecteds: row.fields.slice(model.ni, model.ni + model.no), timing: "",
        };
      }),
    };
  }

  // A sheet may hand back a typed value; TestCsv text spells booleans upper-case.
  function text(v) {
    if (v === true) return "TRUE";
    if (v === false) return "FALSE";
    return v == null ? "" : String(v);
  }
  function cells(list, n) {
    var out = [];
    for (var i = 0; i < n; i++) out.push(text(list && list[i]));
    return out;
  }

  /* CSV text for an edited document; rows follow the document order. */
  function serialize(model, doc) {
    var out = model.preamble.slice();
    (doc.steps || []).forEach(function (step, i) {
      var orig = model.rows[i];
      var comment = text(step.purpose);
      if (orig && comment === commentOf(orig.lead)) out.push.apply(out, orig.lead);
      else {
        if (orig) out.push.apply(out, orig.lead.filter(function (l) { return l.charAt(0) !== ";"; }));
        comment.split("\n").forEach(function (line) {
          if (line.trim()) out.push(line.charAt(0) === ";" ? line : LABEL + line);
        });
      }
      var values = cells(step.inputs, model.ni).concat(cells(step.expecteds, model.no));
      var before = orig ? cells(orig.fields, model.ni + model.no) : null;
      if (before && before.join("\u0000") === values.join("\u0000")) out.push(orig.raw);
      else out.push(joinLine([""].concat(values, orig ? orig.fields.slice(model.ni + model.no) : [])));
    });
    out.push.apply(out, model.tail);
    return out.join("\r\n") + "\r\n";
  }

  function branchPreview(model, mapping) {
    var preview = { marks: [], labels: [] };
    if (!mapping || !branchMappingValid(mapping, model) ||
        mapping.columns.some(function (name, index) { return name !== model.columns[index]; }) ||
        model.rows.some(function (row) { return row.fields.length < model.ni + model.no; })) return preview;

    var branchColor = markColors().branch;
    mapping.rows.forEach(function (row, step) {
      if (!row) return;
      if (row.status === "NO_INPUT") return;
      var columns = new Set();
      row.operands.forEach(function (operand) {
        if (operand.status !== "PROVEN") return;
        operand.input_columns.forEach(function (index) { columns.add(index - 1); });
      });
      columns.forEach(function (index) {
        preview.marks.push({ step: step, kind: "input", index: index, color: branchColor });
      });
    });
    return preview;
  }

  function branchMappingValid(mapping, model) {
    if (mapping.contract !== BRANCH_MAPPING || !model.declaredLayout ||
        !Array.isArray(mapping.columns) || mapping.columns.length !== model.ni ||
        !Array.isArray(mapping.rows) || mapping.rows.length !== model.rows.length) return false;
    return mapping.rows.every(function (row) {
      if (row === null) return true;
      if (!row || typeof row !== "object" || typeof row.condition !== "string" ||
          ["PROVEN", "PARTIAL", "UNKNOWN", "NO_INPUT"].indexOf(row.status) < 0 ||
          !Array.isArray(row.operands)) return false;
      return row.operands.every(function (operand) {
        return operand && typeof operand === "object" && typeof operand.name === "string" &&
          (operand.condition_index === null ||
            (typeof operand.condition_index === "number" && operand.condition_index >= 0)) &&
          ["PROVEN", "UNKNOWN", "NO_INPUT"].indexOf(operand.status) >= 0 &&
          Array.isArray(operand.input_columns) &&
          (operand.input_columns.length > 0) === (operand.status === "PROVEN") &&
          operand.input_columns.every(function (index) {
            return typeof index === "number" && index % 1 === 0 && index >= 1 && index <= model.ni;
          });
      });
    });
  }

  var REVIEW_LABELS = {
    MIXED_RADIX: "进制混用",
    MISSING_INPUT: "漏输入",
    INPUT_OUT_OF_RANGE: "输入越界",
    OUTPUT_OUT_OF_RANGE: "期望值越界",
  };

  function isCellIssue(code) {
    return code === "ORACLE_MISMATCH" || Object.prototype.hasOwnProperty.call(REVIEW_LABELS, code);
  }

  function review(model, check) {
    var outputs = model.columns.slice(model.ni, model.ni + model.no);
    var colors = markColors(), found = [], labels = [], summary = new Set();
    ((check && check.issues) || []).forEach(function (issue) {
      if (!isCellIssue(issue.code) || !Array.isArray(issue.detail)) return;
      var label = REVIEW_LABELS[issue.code];
      if (label && check.rows != null && check.rows !== model.rows.length) return;
      issue.detail.forEach(function (d) {
        if (!d || typeof d.column !== "string") return;
        if (issue.code === "MISSING_INPUT" && d.reason === "missing_column") {
          summary.add("漏输入列 " + d.column);
          return;
        }
        if (!Number.isInteger(d.row) || d.row < 0 || d.row >= model.rows.length) return;
        var input = d.side === "input";
        var columns = input ? model.columns.slice(0, model.ni) : outputs;
        var index = label && Number.isInteger(d.column_index) ? d.column_index : columns.indexOf(d.column);
        if (index < 0 || columns[index] !== d.column) return;
        if (label) {
          var cell = model.rows[d.row].fields[index + (input ? 0 : model.ni)];
          if (typeof cell !== "string" || (typeof d.actual === "string" && cell.trim() !== d.actual) ||
              (issue.code === "MISSING_INPUT" && cell.trim())) return;
          var note = label + " · " + d.column;
          (labels[d.row] ||= new Set()).add(note);
          summary.add(label);
        }
        var color = issue.code === "MIXED_RADIX" ? colors.radix : colors.mismatch;
        found.push({ step: d.row, kind: input ? "input" : "expected", index: index, color: color });
      });
    });
    found.sort(function (a, b) { return Number(a.color === colors.mismatch) - Number(b.color === colors.mismatch); });
    return { marks: found, labels: labels.map(function (notes) { return Array.from(notes).join("\n"); }),
             summary: Array.from(summary) };
  }

  function marks(model, check) {
    return review(model, check).marks;
  }

  window.LMTestCsv = { LAYOUT: LAYOUT, parse: parse, toDoc: toDoc, serialize: serialize,
                       marks: marks, branchPreview: branchPreview, shortName: shortName,
                       markColors: markColors, review: review, isCellIssue: isCellIssue };
})(window);
