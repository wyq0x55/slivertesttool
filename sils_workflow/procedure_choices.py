"""Validate Qwen-selected Japanese design cases separately from a runnable Silver schedule."""

from __future__ import annotations

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import re

from .evidence import FIELDS, digest, need, objects
from .procedures import DECIMAL, UNITS, literal, materialize, number

INPUT = {"stimuli", "preconditions", "conditions", "constraints"}
TIME = rf"(?:時刻\s*(?P<time>{DECIMAL})\s*ms\s*に\s*)?"
SIGNAL = r"(?P<signal>[A-Za-z_\u3040-\u30ff\u3400-\u9fff][A-Za-z_0-9.\[\]\-\u3040-\u30ff\u3400-\u9fff]{0,95})"
UNIT = r"(?P<unit>[^\s、。]+?)"
DESIGN_UNITS = UNITS | {"点", "個", "件", "人", "回", "フレーム", "サンプル", "℃"}
NUM = rf"(?P<value>{DECIMAL})"
INT_RANGE = (TIME + SIGNAL + r"\s*を\s*" + rf"(?P<lo>{DECIMAL})\s+" + UNIT + r"\s*(?P<lop>以上|より大きく)\s*"
             + rf"(?P<hi>{DECIMAL})\s+(?P=unit)\s*(?P<hop>以下|未満)の整数から選んで設定する。?")
INT_SPAN = (TIME + SIGNAL + r"\s*(?:は|を)\s*" + rf"(?P<lo>{DECIMAL})\s*(?P<lo_unit>[a-zA-Z%°℃点個件人回]+)?\s*"
            + r"(?:[〜～~]|から)\s*" + rf"(?P<hi>{DECIMAL})\s*" + UNIT +
            r"\s*の整数(?:値)?(?:から選んで設定する|とする|を用いる|を選択する)。?")
FIXED = TIME + SIGNAL + r"\s*を\s*" + NUM + r"\s*" + UNIT + r"\s*(?:に設定する|とする)。?"
ASSIGN = TIME + SIGNAL + r"\s*[=＝]\s*" + NUM + r"\s*" + UNIT + r"。?"
ENUM_ONE = TIME + SIGNAL + r"\s*を\s*(?P<items>ON|OFF|TRUE|FALSE|HIGH|LOW)\s*に(?:設定する|する)。?"
ENUM = TIME + SIGNAL + r"\s*を\s*(?P<items>[A-Za-z_][\w]*(?:\s*(?:、|または)\s*[A-Za-z_][\w]*){1,15})\s*から選んで設定する。?"


def domain(quote):
    """Only recognize an entire obligation. No partial matching of negations or conditional/compound clauses."""
    for kind, pattern in (("INTEGER_INTERVAL", INT_RANGE), ("INTEGER_INTERVAL", INT_SPAN),
                          ("EXPLICIT_SCALAR", FIXED), ("EXPLICIT_SCALAR", ASSIGN), ("ENUM", ENUM), ("ENUM", ENUM_ONE)):
        m = re.fullmatch(pattern, quote.strip(" \t"))
        if not m:
            continue
        rule = dict(m.groupdict(), kind=kind)
        t = rule.get("time")
        if t is not None and (not number(t) or Decimal(t) < 0):
            return None
        if kind == "ENUM":
            rule["items"] = re.split(r"\s*(?:、|または)\s*", rule["items"])
            return rule
        if rule["unit"] not in DESIGN_UNITS or rule.get("lo_unit") not in (None, rule["unit"]):
            return None
        if kind == "EXPLICIT_SCALAR":
            return rule if number(rule["value"]) else None
        if number(rule["lo"]) and number(rule["hi"]):
            lo, hi = Decimal(rule["lo"]), Decimal(rule["hi"])
            rule.setdefault("lop", "以上")
            rule.setdefault("hop", "以下")
            first, last = lo.to_integral_value(rounding=ROUND_CEILING), hi.to_integral_value(rounding=ROUND_FLOOR)
            if first + (first == lo and rule["lop"] != "以上") <= last - (last == hi and rule["hop"] != "以下"):
                return rule
    return None


def validate_value(rule, value, unit):
    if value is None:
        need(unit is None, "an unknown value cannot carry an invented unit")
        return
    need(isinstance(value, str) and rule is not None, "no checked input domain for this concrete value")
    if rule["kind"] == "ENUM":
        need(unit is None and value in rule["items"], "categorical input outside documented choices")
        return
    need(number(value) and unit == rule["unit"], "invalid input value or unit")
    n = Decimal(value)
    if rule["kind"] == "EXPLICIT_SCALAR":
        need(n == Decimal(rule["value"]), "chosen input contradicts requirement")
    else:
        lo, hi = Decimal(rule["lo"]), Decimal(rule["hi"])
        need(n == n.to_integral_value() and (n >= lo if rule["lop"] == "以上" else n > lo) and
             (n <= hi if rule["hop"] == "以下" else n < hi), "input not an integer in the documented interval")


def rule_index(claims):
    """Tell Qwen which claims support concrete values, not which particular value to choose."""
    return [{"claim": c["id"], "value_kind": (domain(c["quote"]) or {}).get("kind", "DESIGN_CLAUSE_ONLY")}
            for c in claims if c["field"] in INPUT]


def relation(pkt, cell, role):
    is_input = role == "stimulus"
    required = {"claim", "signal", *(("value", "unit") if is_input else ("expect",))}
    need(isinstance(cell, dict) and set(cell) == required, "unexpected input/expectation keys")
    ix = cell["claim"]
    if ix is None:
        need(all(v is None for v in cell.values()), "uncited cells must be explicitly unknown")
        return {**cell, "design_ref": None, "design_quote": None, "runtime_path": None, "runtime_receipt": None}
    need(type(ix) is int and 1 <= ix <= len(pkt["claims"]), "foreign design claim")
    c = pkt["claims"][ix-1]
    need(c["field"] in INPUT if is_input else c["field"] == "expected", "input or independent design oracle has wrong role")
    sig = cell["signal"]
    links = [s for s in pkt.get("known_signals", pkt["mappings"])
             if (s["field"], s["ref"], s["quote"], s["role"], s["path"]) == (c["field"], c["ref"], c["quote"], role, sig)
             and s["availability"] == "SUPPORTED" and s["evidence_kind"] == ("runtime_write" if is_input else "runtime_read")]
    if sig is not None:
        need(isinstance(sig, str) and 1 <= len(sig.strip()) <= 96 and all(ord(x) >= 32 for x in sig) and
             (links or sig in c["quote"] and re.search(r"[a-zA-Z_\u3040-\u30ff\u3400-\u9fff]", sig) and
              sig not in UNITS and (not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9.]*", sig) or
              re.search(r"(?<![A-Za-z0-9_.])" + re.escape(sig) + r"(?![A-Za-z0-9_.])", c["quote"]))),
             "signal is neither cited design text nor its current role-specific mapping")
    if is_input:
        rule = domain(c["quote"])
        full_design_condition = rule is None and cell["value"] == c["quote"] and cell["unit"] is None
        if not full_design_condition:
            validate_value(rule, cell["value"], cell["unit"])
        if rule is not None and cell["value"] is not None:
            need(sig == rule["signal"] or links, "selected input does not belong to the cited domain")
    else:
        need(cell["expect"] is None or cell["expect"] == c["quote"], "expected criterion must be the complete independent design quote")
    kind = ((rule or {}).get("kind", "DESIGN_CLAUSE_ONLY") if is_input else "INDEPENDENT_DESIGN_CLAUSE")
    return {**cell, "value_basis": kind, "design_ref": c["ref"], "design_quote": c["quote"],
            "runtime_path": sig if links else None, "runtime_receipt": links[0]["evidence_ref"] if links else None}


def scalar_schedule(pkt, inputs, checks):
    """Render Qwen's own chosen operands only if all current role/claim/timing evidence independently supports them."""
    links = pkt["mappings"]
    if not links or len(inputs) + len(checks) != len(links) or set(s["field"] for s in links) - {"stimuli", "expected"}:
        return []
    if any(not x["runtime_receipt"] or x["value"] is None for x in inputs) or any(
            not x["runtime_receipt"] or x["expect"] is None for x in checks):
        return []
    params = []
    for i, link in enumerate(links, 1):
        source = inputs if link["role"] == "stimulus" else checks
        match = [c for c in source if (c["design_ref"], c["design_quote"], c["runtime_path"]) ==
                 (link["ref"], link["quote"], link["path"])]
        if len(match) != 1:
            return []
        cell = match[0]
        if link["role"] == "observation":
            p = literal(link, i) if cell["expect"] == link["quote"] else None
        else:
            r = domain(link["quote"])
            p = ({"mapping_index": i, "at_ms": r["time"], "value": cell["value"], "unit": cell["unit"],
                  "comparison": None, "timing_evidence_ref": link["ref"], "parameter_evidence_ref": link["ref"]}
                 if r and r["kind"] != "ENUM" and r["signal"] == link["path"] and r["time"] is not None else None)
        if not p:
            return []
        params.append(p)
    params.sort(key=lambda p: Decimal(p["at_ms"]))
    try:
        checked = materialize(params, links)
    except ValueError:
        return []
    refs = [{k: v for k, v in r.items() if k != "excerpt"} for r in pkt["code"] if r["basis"] == "confirmed"]
    return [{**s, "mapping": p["mapping_index"], "code_ref_scope": "objective", "code_refs": refs}
            for p, s in zip(params, checked)] if refs else []


def evaluate_cases(pkt, reply):
    cases = objects(reply["cases"], "cases")
    if reply["testability"] == "NOT_TESTABLE":
        need(not cases, "a current objective-wide exclusion does not get operating instructions")
        return []
    need(1 <= len(cases) <= 6, "generate one to six review-only design cases")
    seen, out = set(), []
    for case in cases:
        need(set(case) == {"inputs", "checks"}, "unexpected design case keys")
        key = digest(case)
        need(key not in seen, "duplicate design cases")
        seen.add(key)
        entries = []
        for side, role in (("inputs", "stimulus"), ("checks", "observation")):
            values = objects(case[side], side)
            need(1 <= len(values) <= 64, "use an explicit unknown slot rather than dropping a side")
            ids = [(c.get("claim"),c.get("signal")) for c in values]
            need(len(set(ids)) == len(ids), "duplicate case operand")
            entries.append([relation(pkt,c,role) for c in values])
        inputs, checks = entries
        kinds = {f["kind"] for f in reply["findings"]}
        if "CONFLICTING_EVIDENCE" not in kinds:
            for x in inputs:
                if x["claim"] and domain(x["design_quote"]):
                    need(x["value"] is not None, "choose a grounded input; a missing bench does not erase a design range")
            for x in checks:
                need(not x["claim"] or x["expect"] is not None or "MISSING_ORACLE" in kinds,
                     "do not discard the independent expectation without naming its ambiguity")
        for slots, fields in ((inputs, INPUT), (checks, {"expected"})):
            need(not any(c["field"] in fields for c in pkt["claims"]) or any(x["claim"] is not None for x in slots),
                 "do not discard all available design claims")
        covered = {x["claim"] for x in inputs + checks}
        missing = [c["id"] for c in pkt["claims"] if c["field"] in FIELDS and c["id"] not in covered]
        sched = scalar_schedule(pkt, inputs, checks) if reply["testability"] == "TESTABLE" and not missing else []
        gaps = []
        if missing:
            gaps.append("UNCOVERED_DESIGN_CONDITIONS")
        for a, predicate in (("INPUT_SIGNAL", any(c["signal"] is None for c in inputs)),
                             ("TEST_INPUT_VALUE", any(c["value"] is None for c in inputs)),
                             ("INPUT_WRITE_EVIDENCE", any(not c["runtime_receipt"] for c in inputs)),
                             ("OUTPUT_SIGNAL", any(c["signal"] is None for c in checks)),
                             ("OUTPUT_READ_EVIDENCE", any(not c["runtime_receipt"] for c in checks)),
                             ("INDEPENDENT_EXPECTATION", any(c["expect"] is None for c in checks))):
            if predicate:
                gaps.append(a)
        if not sched:
            gaps.append("NO_GROUNDED_SCALAR_SCHEDULE")
        out.append({"case":len(out)+1, "inputs":inputs, "checks":checks, "uncovered_claims":missing, "gaps":gaps,
                    "steps":sched,"status":"GROUNDED_CASE_DRAFT" if sched else "PARTIAL_DESIGN_DRAFT","runnable":False})
    return out


def render_cases(cases):
    out = []
    for case in cases:
        out.append(f"\n設計根拠から提案した手順 {case['case']}（レビュー専用・実行不可）:")
        n = 1
        def time_prefix(slot, op):
            matches = [s["at_ms"] for s in case["steps"] if s["operation"] == op and s["ref"] == slot["design_ref"]
                       and s["path"] == slot["runtime_path"]]
            return f"時刻 {matches[0]} ms に " if len(matches) == 1 else ""
        for x in case["inputs"]:
            label = x["signal"] or "対応先未確定"
            if x.get("value_basis") == "DESIGN_CLAUSE_ONLY" or x["value"] is None:
                action = "仕様の入力条件を用意する：" + (x["design_quote"] or "条件未確定")
                if x["signal"]:
                    action += "（対象候補：" + label + "）"
            else:
                val = str(x["value"]) + (" " + x["unit"] if x["unit"] else "")
                action = f"{label} に {val} を与える"
            citation = f" [{x['design_ref']}]" if x["design_ref"] else ""
            out.append(f"  {n}. {time_prefix(x, 'SET')}{action}。書込：" + ("確認済み" if x["runtime_receipt"] else "未確認") + citation)
            n += 1
        for x in case["checks"]:
            out.append(f"  {n}. {time_prefix(x, 'CHECK')}{x['signal'] or '対象未確定'} を観測する。読取：" +
                       ("確認済み" if x["runtime_receipt"] else "未確認"))
            out.append(f"  {n+1}. 独立した仕様の期待結果と照合する：" + (x["expect"] or "未確定（コード・実測値を代用しない）") +
                       (f" [{x['design_ref']}]" if x["design_ref"] else ""))
            n += 2
        if case["gaps"]:
            out.append("  未確定事項: " + ", ".join(case["gaps"]))
        if case["uncovered_claims"]:
            out.append("  未網羅の条件番号: " + ", ".join(map(str,case["uncovered_claims"])))
    return out
