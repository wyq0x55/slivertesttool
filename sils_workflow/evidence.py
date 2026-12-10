"""Read a checked intake and pin a local, explicitly scoped source/model snapshot."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from collections import defaultdict
from pathlib import Path, PureWindowsPath

FIELDS = ("conditions", "preconditions", "stimuli", "expected", "constraints")
CITATIONS = (*FIELDS, "interfaces", "references", "purpose_evidence")
SUFFIXES = {".c", ".h", ".cc", ".cpp", ".cxx", ".hh", ".hpp"}
MAX_JSON = 64 << 20
MAX_SOURCE = 16 << 20
MAX_SCOPE = 256 << 20
MAX_FILES = 6000
SHA = re.compile(r"[a-f0-9]{64}")
IDENT = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*")
SKIP = {"if", "for", "while", "else", "return", "int", "long", "short", "double",
        "const", "unsigned", "void", "static", "char", "float", "include", "define", "case"}
NON_CODE = re.compile(r'//[^\n]*|/\*.*?(?:\*/|\Z)|"(?:\\.|[^"\\])*"|'
                      r"'(?:\\.|[^'\\])*'", re.DOTALL)


def need(condition, message):
    if not condition:
        raise ValueError(message)


def text(value, label):
    need(isinstance(value, str) and value.strip(), f"{label}: nonempty text required")
    return value


def objects(value, label):
    need(isinstance(value, list) and all(isinstance(item, dict) for item in value),
         f"{label}: expected an array of objects")
    return value


def sha(value, label):
    need(isinstance(value, str) and SHA.fullmatch(value), f"{label}: expected a SHA-256")
    return value


def digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def unique_pairs(pairs):
    result = {}
    for key, val in pairs:
        need(key not in result, f"duplicate JSON key: {key}")
        result[key] = val
    return result


def load(path):
    with path.open("rb") as f:
        data = f.read(MAX_JSON + 1)
    need(len(data) <= MAX_JSON, "JSON file is too large")
    doc = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_pairs,
                     parse_constant=lambda _: need(False, "invalid JSON number"))
    need(isinstance(doc, dict), "expected a JSON object")
    return doc


def dump(path, doc):
    with path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        f.write("\n")


def hash_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def model_inputs(paths):
    """The model scope is the named, operator-selected artifact set, never just a label."""
    names = {}
    for path in paths:
        name = path.name
        need(name.casefold() not in names, "duplicate model artifact basename")
        names[name.casefold()] = {"name": name, "sha256": hash_file(path)}
    members = [names[k] for k in sorted(names)]
    need(members, "at least one model file is required")
    return members


def citations(row, field):
    values = objects(row.get(field), field)
    for cite in values:
        need(text(cite.get("ref"), field + ".ref") in row["source_refs"], "foreign source ref")
        text(cite.get("quote"), field + ".quote")
    return values


def intake(path):
    report = load(path)
    need(report.get("schema") == "word-test-spec.ja-objectives/1" and report.get("language") == "ja",
         "expected Japanese stage-1 objectives")
    need(isinstance(report.get("coverage"), dict) and "source_gaps" in report["coverage"],
         "run stage-1 check first: the checked coverage report is missing")
    doc = report.get("document")
    need(isinstance(doc, dict) and doc.get("part") == "word/document.xml", "invalid Word document identity")
    sha(doc.get("sha256"), "document.sha256")
    text(doc.get("filename"), "document.filename")
    seen = set()
    for row in objects(report.get("objectives"), "objectives"):
        key = text(row.get("id"), "id")
        need(key not in seen, "duplicate objective id")
        seen.add(key)
        text(row.get("purpose_ja"), "purpose_ja")
        need(row.get("review_state") in ("DRAFT", "TEXT_CHECKED", "AMBIGUOUS"), "invalid review_state")
        need(isinstance(row.get("source_refs"), list) and row["source_refs"] and
             all(isinstance(s, str) and s.strip() for s in row["source_refs"]), "invalid source_refs")
        need("requirement_id" in row and (row["requirement_id"] is None or
             isinstance(row["requirement_id"], str)), "invalid requirement_id")
        for key in ("issues", "text_findings"):
            need(isinstance(row.get(key), list) and all(isinstance(s, str) for s in row[key]),
                 f"{key}: missing checked objective annotations")
        for key in CITATIONS:
            citations(row, key)
        need(row["purpose_evidence"], "missing purpose evidence")
    return report


def safe_source(root, rel):
    text(rel, "source path")
    parts = rel.split("/")
    need(not PureWindowsPath(rel).drive and "\\" not in rel and ":" not in rel and
         all(p not in ("", ".", "..") for p in parts), "expected a source-root-relative POSIX path")
    target = (root / rel).resolve()
    need(target.is_relative_to(root.resolve()) and target.suffix.lower() in SUFFIXES,
         "source outside allowed root or unsupported suffix")
    return target


def identifiers(row):
    return {word for field in CITATIONS for c in row[field]
            for word in IDENT.findall(c["quote"]) if word not in SKIP}


class SourceIndex:
    """Lexical hits are suggestions; even a unique hit does not establish a binding."""

    def __init__(self, root, paths, wanted, *, allow_missing=False, anchor_files=()):
        self.hits = defaultdict(list)
        self.counts = defaultdict(int)
        self.lines = {}
        self.fingerprints = {}
        need(len(paths) <= MAX_FILES, "source scope too large; select a narrower directory")
        total = 0
        normalized = set()
        for name in sorted(paths):
            path = safe_source(root, name)
            need(name.casefold() not in normalized, "duplicate code file path")
            normalized.add(name.casefold())
            try:
                size = path.stat().st_size
            except FileNotFoundError:
                if allow_missing:
                    continue
                raise
            total += size
            need(size <= MAX_SOURCE and total <= MAX_SCOPE, "source scope too large; narrow selected files")
            with path.open("rb") as f:
                data = f.read(MAX_SOURCE + 1)
            need(len(data) == size, "source changed during capture; retry")
            fingerprint = hashlib.sha256(data).hexdigest()
            self.fingerprints[name] = fingerprint
            try:
                decoded = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                try:
                    decoded = data.decode("cp932")
                except UnicodeDecodeError as e:
                    raise ValueError(f"unsupported source encoding: {name}") from e
            clean = NON_CODE.sub(lambda m: " " + "\n" * m.group().count("\n") + " ", decoded.replace("\r\n", "\n").replace("\r", "\n"))
            lines = clean.split("\n")
            if name in anchor_files:
                self.lines[name] = lines
            for n, line in enumerate(lines, 1):
                for symbol in sorted(set(IDENT.findall(line)) & wanted):
                    self.counts[symbol] += 1
                    if len(self.hits[symbol]) < 8:
                        self.hits[symbol].append({"path": name, "line_start": n, "line_end": n,
                                                  "symbol": symbol, "sha256": fingerprint})

    def candidates(self, row):
        words = sorted(identifiers(row))
        hits = [hit for w in words for hit in self.hits.get(w, ())]
        return hits[:24], sum(self.counts.get(w, 0) for w in words)

    def verify_anchor(self, anchor):
        name = text(anchor.get("path"), "code_ref.path")
        start, end = anchor.get("line_start"), anchor.get("line_end")
        symbol = text(anchor.get("symbol"), "code_ref.symbol")
        expected = sha(anchor.get("sha256"), "code_ref.sha256")
        need(IDENT.fullmatch(symbol) and type(start) is int and type(end) is int and
             1 <= start <= end, "invalid code symbol/line interval")
        lines = self.lines.get(name, [])
        if self.fingerprints.get(name) != expected or end > len(lines):
            return None
        if not any(symbol in IDENT.findall(line) for line in lines[start - 1:end]):
            return None
        return {"path": name, "symbol": symbol, "line_start": start, "line_end": end,
                "sha256": expected}


def discover_sources(root, selected):
    need(root.is_dir(), "code root must be a directory")
    if selected:
        return selected
    files = []
    for base, dirs, names in os.walk(root, followlinks=False):
        # Reparse points (including Windows junctions) are not part of a snapshot's source scope.
        def include_dir(name):
            path = Path(base) / name
            return not (name.startswith(".") or path.is_symlink() or
                        getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        dirs[:] = sorted(name for name in dirs if include_dir(name))
        for name in sorted(names):
            path = Path(base) / name
            if path.suffix.lower() in SUFFIXES and not path.is_symlink():
                files.append(path.relative_to(root).as_posix())
                need(len(files) <= MAX_FILES, "source scope too large; select a narrower directory")
    return files
