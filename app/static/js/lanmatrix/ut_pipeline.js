/*
 * 实施一览 of a unit-test project: the functions from the project index, their
 * latest job, and the entry point for queueing a batch. Job history, repair
 * attempts and review live on 任务与运行, exactly as Silver runs do.
 * Polls while any listed job is still active.
 */
(function (window, document) {
  "use strict";

  var root = document.querySelector(".lm-ut");
  if (!root) return;
  var pid = Number(root.dataset.project);
  var U = window.LMUt, esc = U.esc, say = U.say;
  var POLL_MS = 3000;

  var targets = [];
  var filter = (window.LMUrl && LMUrl.get("filter")) || "";
  var query = (window.LMUrl && LMUrl.get("q")) || "";
  var selected = new Set();
  var timer = null;
  var requestEpoch = 0;
  var submitting = false;
  var bound = false;
  var configEpoch = 0;

  function $(id) { return document.getElementById(id); }
  function stateOf(t) { return t.latest_job ? t.latest_job.state : null; }
  function selectable(t) { return bound && U.can("edit") && t.in_index && !U.ACTIVE[stateOf(t)]; }

  function visible(t) {
    if (!(U.FILTERS[filter] || U.FILTERS[""])(stateOf(t))) return false;
    if (!query) return true;
    var q = query.toLowerCase();
    return (t.function + " " + t.source_rel).toLowerCase().indexOf(q) >= 0;
  }

  // The job link joins the shared hover strip of the task lists: 审核 when
  // the job waits on a person, 查看 otherwise; the job number is its tooltip.
  function jobLink(j) {
    var verb = U.GATES[j.state] || j.state === "stopped" ? "审核" : "查看";
    var title = verb + "作业 #" + j.id;
    var icon = (window.LMTaskRow && LMTaskRow.ICO && LMTaskRow.ICO.view) || esc(verb);
    return '<a class="btn small btn-icon" href="/lanmatrix/projects/' + pid + "/tasks?job=" + j.id +
      '" title="' + title + '" aria-label="' + title + '">' + icon + "</a>";
  }

  function row(t) {
    var j = t.latest_job;
    var tip = j && j.state === "approved" && j.last_verdict && j.last_verdict !== "PASS"
      ? "人工审核通过（机器判定 " + j.last_verdict + "）" : "";
    return '<tr' + (t.in_index ? "" : ' class="is-stale" title="已不在当前索引中"') + ">" +
      '<td class="ut-check"><input type="checkbox" aria-label="选择函数 ' + esc(t.function) + '" data-target="' + t.id + '"' +
      (selected.has(t.id) ? " checked" : "") + (selectable(t) ? "" : " disabled") + "></td>" +
      '<td class="ut-num">' + esc(t.row_no) + "</td>" +
      '<td class="lm-cell-testid">' + (j ? '<a href="/lanmatrix/projects/' + pid + '/tasks?job=' + j.id + '">' : "") +
        "<code>" + esc(t.function) + "</code>" + (j ? "</a>" : "") +
        '<div class="ut-src submuted" title="' + esc(t.source_rel) + '">' + esc(t.source_name) + "</div></td>" +
      "<td>" + U.statePill(j && j.state, tip) + "</td>" +
      "<td>" + U.verdictPill(j && j.last_verdict) + "</td>" +
      '<td class="ut-num">' + (j ? esc(j.repair_rounds) : "—") + "</td>" +
      '<td class="lm-row-actions"><span class="row-acts">' + (j ? jobLink(j) : "") + "</span></td></tr>";
  }

  function render() {
    var rows = targets.filter(visible);
    var counts = {};
    rows.forEach(function (t) {
      var s = stateOf(t) || "none";
      counts[s] = (counts[s] || 0) + 1;
    });
    $("ut-counts").textContent = (rows.length !== targets.length ? "显示 " + rows.length + " / " : "共 ") + targets.length + " 个函数 · 待审核 " +
      (counts.awaiting_review || 0) + " · 需人工 " + (counts.needs_human || 0) +
      " · 审核通过 " + (counts.approved || 0);
    var focused = Number(document.activeElement?.dataset?.target);
    $("ut-rows").innerHTML = rows.length ? rows.map(row).join("") :
      '<tr><td colspan="7" class="muted">' + (targets.length ? "没有符合条件的函数" :
        bound && U.can("edit") ? "点击「重新读取索引」加载待测函数" : "暂无待测函数") + "</td></tr>";
    if (focused) $("ut-rows").querySelector('input[data-target="' + focused + '"]:enabled')?.focus({ preventScroll: true });
    var boxes = rows.filter(selectable);
    var checkAll = $("ut-all");
    var ticked = boxes.filter(function (t) { return selected.has(t.id); }).length;
    // Write both properties every time: .checked alone never clears a previous
    // mixed paint, so a full selection after a partial one keeps the dash.
    checkAll.checked = boxes.length > 0 && ticked === boxes.length;
    checkAll.indeterminate = ticked > 0 && ticked < boxes.length;
    checkAll.disabled = boxes.length === 0;
    $("ut-target-selection").hidden = selected.size === 0;
    var outside = selected.size - ticked;
    $("ut-target-summary").textContent = "已选 " + selected.size + " 个函数" +
      (outside ? "，其中 " + outside + " 个不在当前筛选内，也会入队" : "");
    $("ut-enqueue").disabled = !bound || submitting || selected.size === 0;
    $("ut-enqueue-label").textContent = selected.size ? "加入队列（" + selected.size + "）" : "加入队列";
  }

  // A hidden tab skips its poll and stops rescheduling; becoming visible again
  // refreshes once, which resumes polling while work is still active.
  var pausedWhileHidden = false;
  function poll() {
    if (document.hidden) { pausedWhileHidden = true; return; }
    refresh();
  }
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden && pausedWhileHidden) { pausedWhileHidden = false; refresh(); }
  });

  async function refresh() {
    clearTimeout(timer);
    var epoch = ++requestEpoch;
    try {
      var rows = await LMApi.utTargets(pid);
      if (epoch !== requestEpoch) return;
      targets = rows;
      var ok = new Set(targets.filter(selectable).map(function (t) { return t.id; }));
      selected.forEach(function (id) { if (!ok.has(id)) selected.delete(id); });
      render();
    } catch (e) { say(e.message, true); }
    if (targets.some(function (t) { return U.ACTIVE[stateOf(t)]; })) timer = setTimeout(poll, POLL_MS);
  }

  function syncUrl() {
    if (window.LMUrl) LMUrl.replace({ filter: filter || null, q: query || null });
  }

  // ---------------------------------------------------------------- events
  $("ut-filter").addEventListener("click", function (e) {
    var b = e.target.closest("button[data-filter]");
    if (!b) return;
    filter = b.dataset.filter;
    U.selectFilter(this, filter);
    syncUrl();
    render();
  });
  $("ut-q").addEventListener("input", function () {
    query = this.value.trim();
    syncUrl();
    render();
  });
  $("ut-rows").addEventListener("change", function (e) {
    var id = Number(e.target.dataset.target);
    if (!id) return;
    if (e.target.checked) selected.add(id); else selected.delete(id);
    render();
  });
  $("ut-all").addEventListener("change", function () {
    var on = this.checked;
    targets.filter(visible).filter(selectable).forEach(function (t) {
      if (on) selected.add(t.id); else selected.delete(t.id);
    });
    render();
  });
  $("ut-clear-targets").addEventListener("click", function () {
    selected.clear();
    render();
    $("ut-q").focus();
  });
  async function refreshConfig() {
    var epoch = ++configEpoch;
    var message;
    try {
      var config = await LMApi.utGetConfig(pid);
      if (epoch !== configEpoch) return;
      var gaps = U.bindingGaps(config);
      message = gaps.length ? "读取索引和入队前，请完成" + gaps.join("、") + "。" : "";
    } catch (error) {
      if (epoch !== configEpoch) return;
      message = "无法读取项目绑定，请刷新重试。" + error.message;
    }
    bound = !message;
    $("ut-binding-message").textContent = message;
    $("ut-unbound").hidden = bound;
    $("ut-import").disabled = !bound || submitting;
    if (!bound) selected.clear();
    render();
  }
  $("ut-refresh").addEventListener("click", function () {
    refreshConfig();
    refresh();
  });
  $("ut-import").addEventListener("click", async function () {
    if (submitting || !bound || !U.can("edit")) return;
    submitting = true;
    $("ut-import").disabled = true;
    render();
    try {
      say("正在读取索引…");
      var r = await LMApi.utImportTargets(pid);
      say("索引共 " + r.total + " 个函数：新增 " + r.added + "，移出 " + r.removed);
      await refresh();
    } catch (e) { say(e.message, true); }
    finally {
      submitting = false;
      $("ut-import").disabled = !bound;
      render();
    }
  });
  $("ut-enqueue").addEventListener("click", async function () {
    var ids = Array.from(selected);
    if (!ids.length || submitting || !bound || !U.can("edit")) return;
    submitting = true;
    $("ut-import").disabled = true;
    render();
    try {
      var b = await LMApi.utCreateBatch(pid, ids, "");
      selected.clear();
      say("批次 #" + b.id + " 已入队（" + ids.length + " 个函数），进度见「任务与运行」");
      await refresh();
    } catch (e) { say(e.message, true); }
    finally {
      submitting = false;
      $("ut-import").disabled = !bound;
      render();
    }
  });

  if (window.LMUrl) LMUrl.onPop(function (q) {
    filter = q.filter || "";
    query = q.q || "";
    $("ut-q").value = query;
    U.selectFilter($("ut-filter"), filter);
    render();
  });

  (window.LMReady || Promise.resolve()).then(function () {
    $("ut-q").value = query;
    U.selectFilter($("ut-filter"), filter);
    $("ut-import").disabled = true;
    refreshConfig();
    refresh();
  });
})(window, document);
