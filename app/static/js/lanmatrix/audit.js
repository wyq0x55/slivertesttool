/*
 * Audit-log browser (LAN Test Matrix).
 *
 * Extracted from an inline <script> in audit.html so it can be unit-tested the
 * same way home.js / crumb.js are. The previous inline version fetched
 * page_size=200 with no pagination and no truncation notice: on a busy project
 * it silently showed a slice of the log while looking complete -- the exact
 * failure Phase 6 fixed for tasks.
 *
 * Filters are mirrored into the query string via LMUrl.replace() so a filtered
 * audit view can be pasted into a ticket, which is most of the point of having
 * an audit log at all.
 */
(function (window, document) {
  "use strict";

  var FILTER_KEYS = ["action", "result", "actor_id", "date_from", "date_to", "q"];
  var PAGE_SIZE = 50;

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  function textVal(v) {
    return v == null ? "" : String(v);
  }

  function buildEl(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = textVal(text);
    return node;
  }

  function buildStatusRow(colspan, className, message) {
    var tr = document.createElement("tr");
    var td = buildEl("td", className, message);
    td.colSpan = colspan;
    tr.appendChild(td);
    return tr;
  }

  /** Truncate a JSON value for the "old -> new" column. */
  function brief(v, limit) {
    if (v == null) return "";
    var s;
    try { s = JSON.stringify(v); } catch (e) { return ""; }
    if (s === undefined) return "";
    limit = limit || 120;
    return s.length > limit ? s.slice(0, limit) + "…" : s;
  }

  var KIND_LABEL = { added: "新增", removed: "移除", changed: "修改",
                     truncated: "" };

  /**
   * Render the server-computed per-field changes.
   *
   * The diff is computed once on the server (comments_service.diff_values) and
   * rendered here, rather than derived again in JavaScript: the CSV export must
   * describe an entry in exactly the same words as the table, and two
   * implementations would drift apart the first time either was touched.
   */
  function renderChanges(changes) {
    if (!changes || !changes.length) {
      return '<span class="lm-muted">—</span>';
    }
    return '<table class="lm-diff">' + changes.map(function (c) {
      if (c.kind === "truncated") {
        return '<tr><td colspan="3" class="lm-muted">' + esc(c.new) +
          "</td></tr>";
      }
      var from = c.old === "" ? '<span class="lm-muted">（空）</span>'
        : "<del>" + esc(c.old) + "</del>";
      var to = c.new === "" ? '<span class="lm-muted">（空）</span>'
        : "<ins>" + esc(c.new) + "</ins>";
      return '<tr class="lm-diff-' + esc(c.kind) + '">' +
        '<th scope="row">' + esc(c.label) +
        (KIND_LABEL[c.kind]
          ? ' <span class="pill st-' + esc(c.kind) + '">' +
            esc(KIND_LABEL[c.kind]) + "</span>"
          : "") +
        "</th><td>" + from + "</td><td>" + to + "</td></tr>";
    }).join("") + "</table>";
  }

  function buildChangesNode(changes) {
    if (!changes || !changes.length) {
      return buildEl("span", "lm-muted", "—");
    }
    var table = buildEl("table", "lm-diff");
    changes.forEach(function (c) {
      var tr = document.createElement("tr");
      if (c.kind === "truncated") {
        var truncTd = buildEl("td", "lm-muted", textVal(c.new));
        truncTd.colSpan = 3;
        tr.appendChild(truncTd);
        table.appendChild(tr);
        return;
      }
      tr.className = "lm-diff-" + textVal(c.kind);
      var th = document.createElement("th");
      th.scope = "row";
      th.appendChild(document.createTextNode(textVal(c.label)));
      if (KIND_LABEL[c.kind]) {
        th.appendChild(document.createTextNode(" "));
        th.appendChild(buildEl("span", "pill st-" + textVal(c.kind), KIND_LABEL[c.kind]));
      }
      var fromTd = document.createElement("td");
      fromTd.appendChild(c.old === ""
        ? buildEl("span", "lm-muted", "（空）")
        : buildEl("del", null, textVal(c.old)));
      var toTd = document.createElement("td");
      toTd.appendChild(c.new === ""
        ? buildEl("span", "lm-muted", "（空）")
        : buildEl("ins", null, textVal(c.new)));
      tr.append(th, fromTd, toTd);
      table.appendChild(tr);
    });
    return table;
  }

  function buildAuditRow(a) {
    var tr = document.createElement("tr");
    var actionTd = document.createElement("td");
    actionTd.appendChild(buildEl("code", null, textVal(a.action)));
    var changesTd = document.createElement("td");
    var changes = a.changes || [];
    var diff = buildChangesNode(changes);
    if (changes.length > 1) {
      var details = document.createElement("details");
      var fields = changes.filter(function (c) { return c.kind !== "truncated"; });
      var summary = fields.length + (fields.length < changes.length ? " 项以上字段变更" : " 项字段变更");
      details.append(buildEl("summary", null, summary), diff);
      changesTd.appendChild(details);
    } else {
      changesTd.appendChild(diff);
    }
    tr.append(
      buildEl("td", "lm-muted", stamp(a.created_at)),
      actionTd,
      buildEl("td", null, textVal(a.object_type) + " " + (a.object_id || "")),
      buildEl("td", null, a.actor_name || a.actor_id || ""),
      changesTd
    );
    return tr;
  }

  /**
   * Build the CSV download URL for the *current* filters.
   *
   * Server-side by design: the table pages 50 rows at a time, so exporting what
   * the browser holds would produce a file that looks complete and covers one
   * page.
   */
  function exportUrl(projectId, filters) {
    var qs = FILTER_KEYS.filter(function (k) {
      return filters[k] != null && filters[k] !== "";
    }).map(function (k) {
      return encodeURIComponent(k) + "=" + encodeURIComponent(filters[k]);
    }).join("&");
    return "/api/v1/projects/" + encodeURIComponent(projectId) +
      "/audit-logs.csv" + (qs ? "?" + qs : "");
  }

  /** Render an ISO timestamp as local-ish "YYYY-MM-DD HH:MM:SS". */
  function stamp(iso) {
    return String(iso || "").replace("T", " ").replace("Z", "").split(".")[0];
  }

  /**
   * Collect non-empty filter values from the form.
   * Empty strings are dropped rather than sent, so the server sees an absent
   * parameter and applies its default instead of validating "".
   */
  function collect(form) {
    var out = {};
    FILTER_KEYS.forEach(function (k) {
      var el = form.querySelector('[name="' + k + '"]');
      if (!el) return;
      var v = String(el.value == null ? "" : el.value).trim();
      if (v !== "") out[k] = v;
    });
    return out;
  }

  /** Push saved filter values back into the form (deep-link restore). */
  function restore(form, state) {
    FILTER_KEYS.forEach(function (k) {
      var el = form.querySelector('[name="' + k + '"]');
      if (!el) return;
      var value = String(state[k] || "");
      // A real <select> discards values it has no option for. Keep linked
      // action/actor filters even while (or if) the options request is loading.
      if (value && (k === "action" || k === "actor_id") &&
          !Array.from(el.options).some(function (o) { return o.value === value; })) {
        el.add(new Option(value, value));
      }
      el.value = value;
    });
  }

  /** Human summary of the active filters, for the result count line. */
  function describe(filters) {
    var labels = {
      action: "操作", result: "结果", actor_id: "操作人",
      date_from: "起", date_to: "止", q: "关键字"
    };
    return Object.keys(filters).map(function (k) {
      return labels[k] + "=" + filters[k];
    }).join("，");
  }

  /**
   * Append options to a <select>, preserving any value already selected from
   * the URL -- the deep-link restore runs before this async fetch lands, so
   * clobbering the value here would silently discard the user's filter.
   */
  function fillOptions(sel, options) {
    if (!sel || !options || !options.length) return;
    var keep = sel.value;
    options.forEach(function (o) {
      var existing = Array.from(sel.options).find(function (item) { return item.value === o.value; });
      if (existing) existing.textContent = o.label;
      else sel.add(new Option(o.label, o.value));
    });
    sel.value = keep;
  }

  function init(opts) {
    var root = opts.root;
    var api = opts.api;
    var url = opts.url;
    var pid = opts.projectId;
    var form = root.querySelector("#lm-audit-filters");
    var rows = root.querySelector("#lm-audit-rows");
    var info = root.querySelector("#lm-audit-info");
    var more = root.querySelector("#lm-audit-more");
    var exportLink = root.querySelector("#lm-audit-export");
    var page = 1;
    var loaded = 0;
    var requestVersion = 0;
    var applied = {};
    var extra = root.querySelector("#lm-audit-extra");
    var extraSummary = root.querySelector("#lm-audit-extra-summary");

    function syncExtra(reveal) {
      var labels = [];
      ["action", "actor_id", "date_from", "date_to"].forEach(function (key, i) {
        var input = form.elements.namedItem(key);
        if (!input.value) return;
        var selection = input.selectedOptions && input.selectedOptions[0];
        labels.push(["操作", "操作人", "起", "止"][i] + "：" + (selection ? selection.textContent : input.value));
      });
      extraSummary.textContent = labels.length ? " · " + labels.join("，") : "：操作、操作人和日期";
      if (reveal) extra.open = labels.length > 0;
    }

    /**
     * Export the last applied query, not the in-progress edits in the form.
     * A stale href here would hand the reviewer a file that silently disagrees
     * with the screen they were looking at when they clicked it.
     */
    function syncExport() {
      if (!exportLink) return;
      var filters = applied;
      exportLink.href = exportUrl(pid, filters);
      var n = Object.keys(filters).length;
      exportLink.textContent = n ? "导出 CSV（已筛选）" : "导出 CSV";
      exportLink.title = n
        ? "按当前筛选条件导出全部匹配记录：" + describe(filters)
        : "导出本项目全部审计日志";
    }

    function setInfo(text, cls) {
      if (!info) return;
      info.textContent = text;
      info.className = cls || "lm-muted";
    }

    function render(items, append) {
      var rowNodes = items.map(buildAuditRow);
      if (append) rows.append(...rowNodes);
      else rows.replaceChildren(...rowNodes);
    }

    function load(append) {
      // Editing a filter without applying it must not append a different
      // query to the current rows or silently change their CSV export.
      if (!append) applied = collect(form);
      var filters = applied;
      var version = ++requestVersion;
      var query = { page: append ? page : 1, page_size: PAGE_SIZE };
      FILTER_KEYS.forEach(function (k) {
        if (filters[k] != null) query[k] = filters[k];
      });
      if (!append) { page = 1; loaded = 0; }
      syncExport();
      if (more) more.hidden = true;
      setInfo("加载中…");
      return api.listAudit(pid, query).then(function (data) {
        if (version !== requestVersion) return;
        var items = data.items || [];
        loaded += items.length;
        render(items, append);
        if (!loaded) {
          // Distinguish "nothing ever happened" from "your filters hid it".
          rows.replaceChildren(buildStatusRow(
            5,
            "lm-muted",
            (data.filtered
              ? "没有符合筛选条件的日志，试试放宽条件或清空筛选"
              : "暂无日志")
          ));
          setInfo(data.filtered ? "0 条（已筛选：" + describe(filters) + "）" : "0 条");
        } else {
          setInfo("已显示 " + loaded + " / 共 " + data.total + " 条" +
            (Object.keys(filters).length ? "（已筛选：" + describe(filters) + "）" : ""));
        }
        if (more) more.hidden = loaded >= (data.total || 0);
        return data;
      }).catch(function (ex) {
        if (version !== requestVersion) return;
        if (ex && ex.status === 401 && window.LM && window.LM.urls) {
          window.location = window.LM.urls.login;
          return;
        }
        rows.replaceChildren(buildStatusRow(5, "lm-err", textVal(ex && ex.message)));
        setInfo("加载失败", "lm-err");
      });
    }

    function apply(pushUrl) {
      var filters = collect(form);
      if (url && pushUrl !== false) {
        var patch = {};
        FILTER_KEYS.forEach(function (k) { patch[k] = filters[k] || null; });
        url.replace(patch);
      }
      return load(false);
    }

    if (form) {
      form.addEventListener("input", function () { syncExtra(false); });
      form.addEventListener("submit", function (e) {
        e.preventDefault();
        apply();
      });
      var reset = root.querySelector("#lm-audit-reset");
      if (reset) {
        reset.addEventListener("click", function (e) {
          e.preventDefault();
          restore(form, {});
          syncExtra(true);
          apply();
        });
      }
    }
    if (more) {
      more.addEventListener("click", function (e) {
        e.preventDefault();
        page += 1;
        load(true);
      });
    }

    if (url) {
      restore(form, url.all());
      syncExtra(true);
      url.onPop(function (state) { restore(form, state); syncExtra(true); load(false); });
    }

    // Populate the dropdowns from real data, so a newly introduced action type
    // or a new team member can never become unfilterable.
    if (api.listAuditActions) {
      api.listAuditActions(pid).then(function (d) {
        if (!d || !form) return;
        fillOptions(form.querySelector('[name="action"]'), (d.actions || []).map(
          function (a) { return { value: a, label: a }; }));
        fillOptions(form.querySelector('[name="actor_id"]'), (d.actors || []).map(
          function (a) { return { value: String(a.id), label: a.name }; }));
        syncExtra(false);
      }).catch(function () { /* dropdowns stay at 全部; not fatal */ });
    }

    load(false);
    return { load: load, apply: apply, syncExport: syncExport,
             collect: function () { return collect(form); } };
  }

  window.LMAudit = {
    init: init, esc: esc, brief: brief, stamp: stamp,
    collect: collect, restore: restore, describe: describe,
    fillOptions: fillOptions, renderChanges: renderChanges,
    exportUrl: exportUrl,
    FILTER_KEYS: FILTER_KEYS, PAGE_SIZE: PAGE_SIZE
  };
})(window, document);
