"""Fail-closed parsing and verification of C #define and enum numeric constants."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from .evidence import NON_CODE

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_CAST_RE = re.compile(
    r"^\(\s*(?:const\s+|volatile\s+)?(?:unsigned\s+|signed\s+)?"
    r"[A-Za-z_][A-Za-z0-9_]*(?:\s+[A-Za-z_][A-Za-z0-9_]*)*\s*\)\s*"
    r"(?=[0-9A-Za-z_.]|-(?=[0-9.(]))(.+)$",
    re.DOTALL,
)
_DEFINE_RE = re.compile(r"^\s*#\s*define\s+([A-Za-z_][A-Za-z0-9_]*)(?!\()(?:\s+(.+))?$")
_ENUM_HEAD_RE = re.compile(r"\benum\b(?:\s+[A-Za-z_][A-Za-z0-9_]*)?\s*\{")
_ENUM_ITEM_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\s*=\s*(.+))?$", re.DOTALL)
_HEX_RE = re.compile(r"^([+-]?)\s*0[xX]([0-9a-fA-F]+)[uUlL]{0,3}$")
_ZERO_RE = re.compile(r"^([+-]?)\s*0+[uUlL]{0,3}$")
_DEC_RE = re.compile(r"^([+-]?)\s*([1-9][0-9]*)[uUlL]{0,3}$")
_FLOAT_RE = re.compile(
    r"^([+-]?)\s*((?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|[0-9]+[eE][+-]?[0-9]+)[fFlL]?$"
)


def _strip_outer_parens(text: str) -> str:
    s = text.strip()
    while len(s) >= 2 and s[0] == "(" and s[-1] == ")":
        depth = 0
        closes_end = True
        for i, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and i != len(s) - 1:
                    closes_end = False
                    break
        if not closes_end or depth != 0:
            break
        s = s[1:-1].strip()
    return s


def _strip_casts_and_parens(text: str) -> str:
    s = text.strip()
    for _ in range(8):
        prev = s
        s = _strip_outer_parens(s)
        m = _CAST_RE.match(s)
        if m:
            s = m.group(1).strip()
            s = _strip_outer_parens(s)
        if s == prev:
            break
    return s


def parse_c_numeric(raw: str, *, _depth: int = 0) -> Decimal | None:
    """Parse a single C scalar numeric literal (decimal, hex, float, casts, outer parens, or simple shift)."""
    if not isinstance(raw, str) or _depth > 6:
        return None
    s = _strip_casts_and_parens(raw)
    if not s:
        return None

    if s[0] in ("+", "-") and len(s) > 1 and s[1:].lstrip().startswith("("):
        tail = s[1:].lstrip()
        if _strip_outer_parens(tail) != tail:
            inner = parse_c_numeric(tail, _depth=_depth + 1)
            if inner is not None:
                return -inner if s[0] == "-" else inner

    if "<<" in s:
        parts = s.split("<<")
        if len(parts) == 2:
            left = parse_c_numeric(parts[0], _depth=_depth + 1)
            right = parse_c_numeric(parts[1], _depth=_depth + 1)
            if (
                left is not None
                and right is not None
                and left == left.to_integral_value()
                and right == right.to_integral_value()
                and 0 <= int(right) <= 63
            ):
                return Decimal(int(left) << int(right))
        return None

    m = _HEX_RE.fullmatch(s)
    if m:
        sign = -1 if m.group(1) == "-" else 1
        return Decimal(sign * int(m.group(2), 16))

    m = _ZERO_RE.fullmatch(s)
    if m:
        return Decimal(0)

    m = _DEC_RE.fullmatch(s)
    if m:
        prefix = "-" if m.group(1) == "-" else ""
        return Decimal(prefix + m.group(2))

    m = _FLOAT_RE.fullmatch(s)
    if m:
        prefix = "-" if m.group(1) == "-" else ""
        try:
            return Decimal(prefix + m.group(2))
        except InvalidOperation:
            return None

    return None


def _logical_lines(stripped_text: str) -> list[tuple[int, str]]:
    """Join trailing backslash continuations while preserving 1-based starting line numbers."""
    phys = stripped_text.split("\n")
    out: list[tuple[int, str]] = []
    i = 0
    while i < len(phys):
        start_line = i + 1
        buf = phys[i]
        while buf.rstrip(" \t").endswith("\\") and i + 1 < len(phys):
            i += 1
            buf = buf.rstrip(" \t")[:-1] + " " + phys[i]
        out.append((start_line, buf))
        i += 1
    return out


def _unique_scalar_map(entries: dict[str, list[dict]], *, integral_only: bool = False) -> dict[str, Decimal]:
    out: dict[str, Decimal] = {}
    for name, items in entries.items():
        vals = {it["value"] for it in items}
        if len(vals) != 1:
            continue
        val = next(iter(vals))
        if integral_only and val != val.to_integral_value():
            continue
        out[name] = val
    return out


def _eval_int_expr(expr: str, known_ints: dict[str, Decimal]) -> int | None:
    lit = parse_c_numeric(expr)
    if lit is not None and lit == lit.to_integral_value():
        return int(lit)
    ident = _strip_casts_and_parens(expr)
    if _IDENT_RE.fullmatch(ident) and ident in known_ints:
        return int(known_ints[ident])
    return None


def extract_code_constants(source_text: str) -> dict[str, list[dict]]:
    """Extract object-like #define numeric macros and enum constants from C source text."""
    if not isinstance(source_text, str) or not source_text:
        return {}
    normalized = source_text.replace("\r\n", "\n").replace("\r", "\n")
    stripped = NON_CODE.sub(lambda m: " " + "\n" * m.group().count("\n"), normalized)

    constants: dict[str, list[dict]] = {}
    aliases: list[tuple[str, str, int]] = []

    for line_no, line in _logical_lines(stripped):
        m = _DEFINE_RE.match(line)
        if not m:
            continue
        name = m.group(1)
        rhs = (m.group(2) or "").strip()
        if not rhs:
            continue
        val = parse_c_numeric(rhs)
        if val is not None:
            constants.setdefault(name, []).append(
                {"name": name, "value": val, "kind": "CODE_MACRO", "line": line_no}
            )
        else:
            target = _strip_casts_and_parens(rhs)
            if _IDENT_RE.fullmatch(target) and target != name:
                aliases.append((name, target, line_no))

    # Extract enum blocks using current constant map so enum = MACRO expressions can resolve safely.
    known_ints = _unique_scalar_map(constants, integral_only=True)
    for m_head in _ENUM_HEAD_RE.finditer(stripped):
        open_idx = m_head.end() - 1
        close_idx = stripped.find("}", open_idx + 1)
        if close_idx == -1:
            continue
        body = stripped[open_idx + 1 : close_idx]
        if "{" in body:
            continue
        body_start_line = stripped.count("\n", 0, open_idx + 1) + 1
        cur: int | None = 0
        pos = 0
        while pos <= len(body):
            comma = body.find(",", pos)
            raw_part = body[pos:] if comma == -1 else body[pos:comma]
            part = raw_part.strip()
            if part:
                if any(ln.lstrip().startswith("#") for ln in part.splitlines()):
                    cur = None
                else:
                    lead_ws = len(raw_part) - len(raw_part.lstrip())
                    item_line = body_start_line + body.count("\n", 0, pos + lead_ws)
                    im = _ENUM_ITEM_RE.match(part)
                    if not im:
                        cur = None
                    else:
                        ename, expr = im.group(1), im.group(2)
                        if expr is not None:
                            cur = _eval_int_expr(expr, known_ints)
                        if cur is not None:
                            dec = Decimal(cur)
                            constants.setdefault(ename, []).append(
                                {"name": ename, "value": dec, "kind": "CODE_ENUM", "line": item_line}
                            )
                            known_ints = _unique_scalar_map(constants, integral_only=True)
                            cur += 1
            if comma == -1:
                break
            pos = comma + 1

    # Resolve single-identifier #define aliases conservatively up to depth 4 (fail-closed on conflict/cycle).
    for _ in range(4):
        progressed = False
        scalar_map = _unique_scalar_map(constants)
        remaining: list[tuple[str, str, int]] = []
        for name, target, line_no in aliases:
            if target in scalar_map:
                constants.setdefault(name, []).append(
                    {"name": name, "value": scalar_map[target], "kind": "CODE_MACRO", "line": line_no}
                )
                progressed = True
            else:
                remaining.append((name, target, line_no))
        aliases = remaining
        if not progressed or not aliases:
            break

    return constants


def verify_code_constant(
    excerpts,
    macro_name: str,
    expected_value,
    *,
    kind: str | None = None,
    source_doc: str | None = None,
    source_doc_sha256: str | None = None,
) -> bool:
    """Verify that macro_name is declared as a constant with expected_value in matching source excerpts."""
    if not isinstance(macro_name, str) or not _IDENT_RE.fullmatch(macro_name):
        return False
    expected_dec = parse_c_numeric(str(expected_value))
    if expected_dec is None:
        return False

    matched_entries: list[dict] = []
    for ev in excerpts or ():
        if not isinstance(ev, dict) or ev.get("kind", "source") != "source":
            continue
        if source_doc_sha256 is not None and ev.get("sha256") != source_doc_sha256:
            continue
        if source_doc is not None and ev.get("path") != source_doc:
            continue
        text = ev.get("excerpt") or ""
        if macro_name not in text:
            continue
        extracted = extract_code_constants(text).get(macro_name, [])
        for item in extracted:
            if kind is not None and item["kind"] != kind:
                continue
            matched_entries.append(item)

    if not matched_entries:
        return False
    return all(item["value"] == expected_dec for item in matched_entries)
