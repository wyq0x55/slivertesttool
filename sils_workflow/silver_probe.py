"""Non-destructive live Silver variable write/read probe on an isolated copy of a pinned model."""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
from pathlib import Path

from . import native_surface as surface
from .evidence import digest, dump, hash_file, load, need, objects, text
from .evidence_walk import bounded, decode
from .local_procedure import new_private
from .matrix import CAPS, MATRIX

SCHEMA = "sils-workflow.silver-probe/1"
BENCH = "sils-workflow.current-bench/1"
MODIFIED_ACCESS_REPORT = "sils-workflow.modified-access/1"
MAX_PORTS = 24


def _seal(doc):
    return {**doc, "sha256": digest(doc)}


def _sealed(doc, schema):
    need(isinstance(doc, dict) and doc.get("schema") == schema
         and doc.get("sha256") == digest({k: v for k, v in doc.items() if k != "sha256"}),
         "foreign or altered probe receipt")
    return doc


def trial_values_for(csv_type, baseline=None):
    """Deterministically pick two distinct finite numeric values compatible with csv_type."""
    kind = str(csv_type or "").strip().lower()
    if kind == "bool" or kind == "bit_uint32_1":
        candidates = [1, 0]
    elif kind.startswith("float"):
        candidates = [1.0, 2.0, 3.0]
    elif kind.startswith(("uint", "int", "enum_", "bit_")):
        candidates = [1, 2, 3]
    else:
        candidates = [1, 2, 3]

    if baseline is not None and not isinstance(baseline, bool):
        try:
            base_num = float(baseline)
            if math.isfinite(base_num):
                ordered = [v for v in candidates if abs(float(v) - base_num) > 1e-9]
                if len(ordered) >= 2:
                    return ordered[:2]
        except (TypeError, ValueError):
            pass
    return candidates[:2]


def probe_script_source():
    """Return a self-contained Python 3 script executed inside Silver's Python.dll."""
    return r"""import json
import math
import os
import sys

try:
    from synopsys.silver import Variable, DLL_OK
except ImportError:
    from qtronic.silver import Variable, DLL_OK


def _num(val):
    if isinstance(val, bool):
        return int(val)
    if isinstance(val, (int, float)):
        if math.isfinite(float(val)):
            return int(val) if isinstance(val, int) else float(val)
        return None
    try:
        f = float(val)
        if math.isfinite(f):
            return int(val) if str(val).strip().lstrip("+-").isdigit() else f
    except Exception:
        pass
    return None


def _read_var(var):
    try:
        return _num(var.Value), None
    except Exception as exc:
        return None, type(exc).__name__


def _trials(csv_type, base_val):
    kind = str(csv_type or "").strip().lower()
    if kind in ("bool", "bit_uint32_1"):
        opts = [1, 0]
    elif kind.startswith("float"):
        opts = [1.0, 2.0, 3.0]
    else:
        opts = [1, 2, 3]
    if base_val is not None:
        diff = [v for v in opts if abs(float(v) - float(base_val)) > 1e-9]
        if len(diff) >= 2:
            return diff[:2]
    return opts[:2]


def _resolve_paths():
    here = os.path.dirname(os.path.abspath(__file__))
    spec = sys.argv[1] if len(sys.argv) > 1 else os.path.join(here, "probe_spec.json")
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(here, "probe-raw.json")
    return spec, out


_SPEC_PATH, _OUT_PATH = _resolve_paths()
with open(_SPEC_PATH, "r", encoding="utf-8") as _f:
    _SPEC = json.load(_f)


def pre_init(time):
    return DLL_OK


def pre_cleanup(time):
    return DLL_OK


def MainGenerator(*args):
    try:
        step_val, _ = _read_var(Variable("modelStepSize"))
        stepsize = float(step_val) if step_val and float(step_val) > 0 else 0.001
    except Exception:
        stepsize = 0.001
    step_ms = float(_SPEC.get("step_ms", 50.0))
    ticks = max(2, int(math.ceil((step_ms / 1000.0) / stepsize)))

    time_var = None
    try:
        time_var = Variable("currentTime")
    except Exception:
        pass

    write_vars = {}
    write_results = {}
    for port in _SPEC.get("write_ports", []):
        path = port["native_path"]
        try:
            write_vars[path] = Variable(path)
            write_results[path] = {"open_ok": True, "open_error": None, "trials": []}
        except Exception as exc:
            write_results[path] = {"open_ok": False, "open_error": type(exc).__name__, "trials": []}

    read_vars = {}
    read_results = {}
    for port in _SPEC.get("read_ports", []):
        path = port["native_path"]
        try:
            read_vars[path] = Variable(path)
            read_results[path] = {"open_ok": True, "open_error": None}
        except Exception as exc:
            read_results[path] = {"open_ok": False, "open_error": type(exc).__name__}

    for path, var in write_vars.items():
        val, err = _read_var(var)
        write_results[path]["baseline"] = val
        write_results[path]["baseline_error"] = err
    for path, var in read_vars.items():
        val, err = _read_var(var)
        read_results[path]["baseline"] = val
        read_results[path]["baseline_error"] = err

    for _ in range(ticks):
        yield

    for path, var in write_vars.items():
        val, err = _read_var(var)
        write_results[path]["after_baseline"] = val
        write_results[path]["after_baseline_error"] = err
    for path, var in read_vars.items():
        val, err = _read_var(var)
        read_results[path]["after_baseline"] = val
        read_results[path]["after_baseline_error"] = err

    for port in _SPEC.get("write_ports", []):
        path = port["native_path"]
        var = write_vars.get(path)
        if var is None:
            continue
        base_val = write_results[path].get("after_baseline")
        if base_val is None:
            base_val = write_results[path].get("baseline")
        trials = port.get("trial_values") or _trials(port.get("type"), base_val)
        for val in trials:
            entry = {"written": val, "write_ok": False, "write_error": None, "observed_reads": {}}
            try:
                var.Value = val
                entry["write_ok"] = True
            except Exception as exc:
                entry["write_error"] = type(exc).__name__
            yield
            v1, e1 = _read_var(var)
            entry["after_1_tick"] = v1
            entry["after_1_tick_error"] = e1
            held = (v1 is not None and abs(float(v1) - float(val)) <= 1e-4)
            for _ in range(max(0, ticks - 1)):
                yield
                vi, _ = _read_var(var)
                if vi is None or abs(float(vi) - float(val)) > 1e-4:
                    held = False
            vend, eend = _read_var(var)
            entry["after_step_ms"] = vend
            entry["after_step_ms_error"] = eend
            entry["held_all_ticks"] = held
            for rpath, rvar in read_vars.items():
                rv, _ = _read_var(rvar)
                entry["observed_reads"][rpath] = rv
            write_results[path]["trials"].append(entry)
        if base_val is not None:
            try:
                var.Value = base_val
            except Exception:
                pass
        for _ in range(ticks):
            yield

    elapsed, _ = _read_var(time_var) if time_var is not None else (None, None)
    payload = {
        "silver_stepsize": stepsize,
        "ticks": ticks,
        "elapsed_sim_s": elapsed,
        "write_results": write_results,
        "read_results": read_results,
    }
    tmp = _OUT_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as _f:
        json.dump(payload, _f, ensure_ascii=False, sort_keys=True, indent=2)
    os.replace(tmp, _OUT_PATH)
    yield
    yield
"""


def _copy_pinned_models(model_dir, model_files, temp_dir, sil_name):
    copied = {}
    for member in model_files:
        name = member["name"]
        src = model_dir / name
        need(src.is_file() and not src.is_symlink() and hash_file(src) == member["sha256"],
             f"pinned model file missing or hash mismatch: {name}")
        dst = temp_dir / name
        shutil.copy2(src, dst)
        copied[name] = src
    need(sil_name in copied, "sil_name not in pinned model_files")

    # Populate any relative subdirectory paths referenced inside the .sil XML (e.g. instance/model/...).
    import xml.etree.ElementTree as ET
    sil_bytes = (temp_dir / sil_name).read_bytes()
    root = ET.fromstring(sil_bytes)
    workdir = root.find("working-dir")
    if workdir is not None:
        workdir.text = ""
    modules = root.find("modules")
    if modules is not None:
        for mod in modules.findall("module"):
            line_node = mod.find("sil-line")
            if line_node is None or not (line_node.text or "").strip():
                continue
            tokens = line_node.text.split()
            rebuilt = []
            for tok in tokens:
                p = Path(tok)
                if p.name in copied:
                    if p.is_absolute() or ".." in p.parts:
                        rebuilt.append(p.name)
                        continue
                    rel_target = (temp_dir / tok).resolve()
                    need(rel_target.is_relative_to(temp_dir.resolve()), "unsafe relative module path")
                    rel_target.parent.mkdir(parents=True, exist_ok=True)
                    for member_name, member_src in copied.items():
                        sibling = rel_target.parent / member_name
                        if not sibling.exists():
                            shutil.copy2(member_src, sibling)
                rebuilt.append(tok)
            line_node.text = " ".join(rebuilt)
    return ET.tostring(root, encoding="utf-8")


def _detect_silver_version(console_bytes):
    txt = console_bytes.decode("utf-8", errors="replace") if console_bytes else ""
    m = re.search(r"Silver\s+V[-0-9.]+", txt)
    if m:
        return m.group(0)
    sh = os.environ.get("SILVER_HOME", "")
    m2 = re.search(r"Silver\s+V[-0-9.]+", sh)
    return m2.group(0) if m2 else "Silver"


def execute_real_probe(model_dir, sil_name, model_files, spec, timeout):
    """Run probe_script.py inside an isolated temporary Silver copy without mutating model_dir."""
    from app.runners.silver_runner import RunnerError, SilverRunner, compose_run_sil

    with tempfile.TemporaryDirectory(prefix="silver-probe-", ignore_cleanup_errors=True) as td:
        temp_dir = Path(td)
        sil_bytes = _copy_pinned_models(model_dir, model_files, temp_dir, sil_name)
        spec_path = temp_dir / "probe_spec.json"
        out_path = temp_dir / "probe-raw.json"
        probe_py = temp_dir / "probe_script.py"
        console_log = temp_dir / "Console.log"
        spec_path.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
        probe_py.write_text(probe_script_source(), encoding="utf-8")

        params = {
            "PROBEPY": str(probe_py),
            "SPECJSON": str(spec_path),
            "OUTJSON": str(out_path),
        }
        module_line = 'Python.dll ${PROBEPY} -a "${SPECJSON} ${OUTJSON}"'
        run_sil = temp_dir / "run.sil"
        run_sil.write_bytes(compose_run_sil(sil_bytes, [module_line], params, working_dir=temp_dir))

        runner = SilverRunner()
        try:
            silver = runner.launch(run_sil, gui=False, console_log=console_log, call_timeout=timeout)
            try:
                silver.set_silver_property("scriptingApiLogDisabled", True)
                completed = silver.run_until("isFinished != True", timeout=timeout)
            finally:
                runner._safe_dispose(silver)
        except RunnerError as exc:
            raise ValueError(f"Silver probe execution failed: {type(exc).__name__}") from exc

        console_bytes = console_log.read_bytes() if console_log.is_file() else b""
        ended_by_probe = b"Simulation ended by 'Python.dll: probe_script.py" in console_bytes
        if not out_path.is_file():
            need(completed or ended_by_probe, "Silver probe timed out before producing probe output")
            raise ValueError("Silver probe finished without probe-raw.json")
        raw = json.loads(out_path.read_text(encoding="utf-8"))
        return raw, _detect_silver_version(console_bytes)


def _match_value(observed, expected, csv_type):
    if observed is None or expected is None:
        return False
    try:
        obs_f = float(observed)
        exp_f = float(expected)
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(obs_f) and math.isfinite(exp_f)):
        return False
    if str(csv_type or "").strip().lower().startswith("float"):
        return abs(obs_f - exp_f) <= 1e-4
    return abs(obs_f - exp_f) <= 1e-9 and int(round(obs_f)) == int(round(exp_f))


def evaluate_probe(pins, spec, raw, observed_at, *, mode, silver_version, scope_complete=False):
    """Evaluate raw Silver variable observations into sealed probe receipt, capabilities and bench template."""
    need(mode in {"real_silver", "mock"}, "invalid probe mode")
    stamp = dt.datetime.fromisoformat(text(observed_at, "observed_at").replace("Z", "+00:00"))
    need(stamp.utcoffset() is not None, "observed_at needs timezone")
    write_raw = raw.get("write_results") or {}
    read_raw = raw.get("read_results") or {}

    evaluated_writes = []
    for port in spec["write_ports"]:
        path = port["native_path"]
        w = write_raw.get(path) or {}
        open_ok = bool(w.get("open_ok"))
        trials = w.get("trials") or []
        distinct = len({json.dumps(t.get("written")) for t in trials}) >= 2
        all_write_ok = bool(trials) and all(bool(t.get("write_ok")) for t in trials)
        matched_all = (
            all_write_ok
            and distinct
            and all(
                _match_value(t.get("after_1_tick"), t.get("written"), port["type"])
                and _match_value(t.get("after_step_ms"), t.get("written"), port["type"])
                for t in trials
            )
        )
        overwritten = (
            open_ok
            and all_write_ok
            and any(
                not _match_value(t.get("after_1_tick"), t.get("written"), port["type"])
                or not _match_value(t.get("after_step_ms"), t.get("written"), port["type"])
                for t in trials
            )
        )
        downstream_deltas = []
        if open_ok and len(trials) >= 2:
            for rport in spec["read_ports"]:
                rpath = rport["native_path"]
                vals = [t.get("observed_reads", {}).get(rpath) for t in trials]
                finite = [float(v) for v in vals if v is not None and math.isfinite(float(v))]
                if len(finite) >= 2 and max(finite) - min(finite) > 1e-9:
                    downstream_deltas.append(rpath)

        evaluated_writes.append({
            "line": port["line"],
            "module": port["module"],
            "scope": port["scope"],
            "source_symbol": port["source_symbol"],
            "native_path": path,
            "type": port["type"],
            "direction": port["direction"],
            "registry_unique": port["registry_unique"],
            "open_ok": open_ok,
            "open_error": w.get("open_error"),
            "baseline": w.get("baseline"),
            "after_baseline": w.get("after_baseline"),
            "trials": [
                {
                    "written": t.get("written"),
                    "write_ok": bool(t.get("write_ok")),
                    "write_error": t.get("write_error"),
                    "after_1_tick": t.get("after_1_tick"),
                    "after_step_ms": t.get("after_step_ms"),
                    "held_all_ticks": bool(t.get("held_all_ticks")),
                }
                for t in trials
            ],
            "write_effective": bool(open_ok and matched_all),
            "overwritten_by_dut": bool(overwritten),
            "downstream_deltas": downstream_deltas,
        })

    evaluated_reads = []
    for port in spec["read_ports"]:
        path = port["native_path"]
        r = read_raw.get(path) or {}
        open_ok = bool(r.get("open_ok"))
        base = r.get("baseline")
        after = r.get("after_baseline")
        read_ok = (
            open_ok
            and base is not None and after is not None
            and not isinstance(base, bool) and not isinstance(after, bool)
            and math.isfinite(float(base)) and math.isfinite(float(after))
        )
        evaluated_reads.append({
            "line": port["line"],
            "module": port["module"],
            "scope": port["scope"],
            "source_symbol": port["source_symbol"],
            "native_path": path,
            "type": port["type"],
            "direction": port["direction"],
            "registry_unique": port["registry_unique"],
            "open_ok": open_ok,
            "open_error": r.get("open_error"),
            "baseline": base,
            "after_baseline": after,
            "read_effective": bool(read_ok),
        })

    receipt_body = {
        "schema": SCHEMA,
        "project_id": pins["project_id"],
        "matrix_sha256": pins["matrix_sha256"],
        "document_sha256": pins["document_sha256"],
        "code_revision": pins["code_revision"],
        "source_scope_sha256": pins["source_scope_sha256"],
        "model": pins["model"],
        "registry_sha256": pins["registry_sha256"],
        "sil_name": pins["sil_name"],
        "silver_version": text(silver_version, "silver_version"),
        "observed_at": observed_at,
        "step_ms": spec["step_ms"],
        "silver_stepsize": raw.get("silver_stepsize"),
        "ticks": raw.get("ticks"),
        "elapsed_sim_s": raw.get("elapsed_sim_s"),
        "mode": mode,
        "write_ports": evaluated_writes,
        "read_ports": evaluated_reads,
        "platform_writes": 0,
        "sbs_writes": 0,
    }
    receipt = _seal(receipt_body)
    ref_prefix = f"silver-probe:{receipt['sha256'][:16]}#"

    signals = []
    seen_signals = set()
    for wp in evaluated_writes:
        path = wp["native_path"]
        if (path, "stimulus") in seen_signals:
            continue
        seen_signals.add((path, "stimulus"))
        if wp["write_effective"]:
            signals.append({
                "path": path,
                "role": "stimulus",
                "availability": "SUPPORTED",
                "evidence_kind": "runtime_write",
                "evidence_ref": ref_prefix + path,
            })
        else:
            signals.append({
                "path": path,
                "role": "stimulus",
                "availability": "UNSUPPORTED",
                "evidence_kind": "documented_limitation",
                "evidence_ref": ref_prefix + path,
            })
    for rp in evaluated_reads:
        path = rp["native_path"]
        if not rp["read_effective"] or (path, "observation") in seen_signals:
            continue
        seen_signals.add((path, "observation"))
        signals.append({
            "path": path,
            "role": "observation",
            "availability": "SUPPORTED",
            "evidence_kind": "runtime_read",
            "evidence_ref": ref_prefix + path,
        })

    caps = {
        "schema": CAPS,
        "project_id": pins["project_id"],
        "model": pins["model"],
        "scope_complete": bool(scope_complete),
        "signals": signals,
        "exclusions": [],
    }
    bench = {
        "schema": BENCH,
        "project_id": pins["project_id"],
        "matrix_sha256": pins["matrix_sha256"],
        "code_revision": pins["code_revision"],
        "source_scope_sha256": pins["source_scope_sha256"],
        "model": pins["model"],
        "capabilities_sha256": digest(caps),
        "observed_at": observed_at,
        "project_binding_ref": ref_prefix + "model",
        "runtime_scope_ref": ref_prefix + "run",
    }
    return receipt, caps, bench


def verify_probe_receipt(path, matrix, registry_sha, *, allow_capability_upgrade=False):
    """Fail-closed validation of a sealed sils-workflow.silver-probe/1 receipt."""
    doc = _sealed(load(path), SCHEMA)
    same_matrix = doc.get("matrix_sha256") == matrix["integrity_sha256"]
    same_scope = (
        doc.get("document_sha256") == matrix["document"]["sha256"]
        and doc.get("code_revision") == matrix["code_revision"]
        and doc.get("source_scope_sha256") == matrix["source_scope_sha256"]
    )
    need(doc.get("project_id") == matrix["project_id"]
         and doc.get("model") == matrix["model"]
         and doc.get("registry_sha256") == registry_sha
         and (same_matrix or (allow_capability_upgrade and same_scope and matrix.get("capabilities_sha256") is not None)),
         "probe receipt does not match pinned matrix or registry")
    stamp = dt.datetime.fromisoformat(text(doc.get("observed_at"), "observed_at").replace("Z", "+00:00"))
    need(stamp.utcoffset() is not None, "probe observed_at requires timezone")
    need(doc.get("mode") in {"real_silver", "mock"}
         and doc.get("platform_writes") == 0 and doc.get("sbs_writes") == 0,
         "invalid probe mode or side-effect flags")
    writes = objects(doc.get("write_ports"), "write_ports")
    reads = objects(doc.get("read_ports"), "read_ports")
    need(writes or reads, "probe receipt must contain at least one probed port")
    return doc


def _load_registry(args, matrix):
    reg_bytes = bounded(args.registry, 16 << 20)
    reg_sha = hashlib.sha256(reg_bytes).hexdigest()
    manifest = load(args.registry_manifest)
    need(manifest == {
        "schema": "sils-workflow.walk-registry/1",
        "sha256": reg_sha,
        "project_id": matrix["project_id"],
        "matrix_sha256": matrix["integrity_sha256"],
        "model": matrix["model"],
    }, "missing or stale registry manifest")
    raw_csv = decode(reg_bytes)
    return surface.Registry(args.registry, raw_csv, reg_sha), reg_sha


def _select_lines(args, matrix, reg_sha, registry):
    write_lines = list(args.write_line or [])
    read_lines = list(args.read_line or [])
    access = None
    if args.modified_access is not None:
        access = load(args.modified_access)
        need(access.get("schema") == MODIFIED_ACCESS_REPORT
             and access["project"]["project_id"] == matrix["project_id"]
             and access["project"]["matrix_sha256"] == matrix["integrity_sha256"]
             and access["project"]["model"] == matrix["model"]
             and access["project"]["registry_sha256"] == reg_sha,
             "modified-access report does not match matrix or registry")
        if not write_lines:
            cand = [p["line"] for p in access["ports"] if p["relation"] == "CANDIDATE" or p["reads"]]
            write_lines = cand or [p["line"] for p in access["ports"]]
        if not read_lines:
            read_lines = [p["line"] for p in access["ports"]]

    need(len(set(write_lines)) == len(write_lines) and len(set(read_lines)) == len(read_lines),
         "duplicate probe port line")
    need(1 <= len(write_lines) + len(read_lines) and len(write_lines) <= MAX_PORTS and len(read_lines) <= MAX_PORTS,
         "select 1-24 write/read ports to probe")

    def to_spec(lines):
        out = []
        for n in lines:
            need(type(n) is int and n in registry.by_line, "unknown port CSV line")
            row = registry.by_line[n]
            f = row["fields"]
            out.append({
                "line": n,
                "module": f["module"],
                "scope": f["scope"],
                "source_symbol": f["source_symbol"],
                "native_path": f["native_path"],
                "type": f["type"],
                "direction": f["direction"],
                "registry_unique": registry.unique(f),
                "trial_values": trial_values_for(f["type"]),
            })
        return out

    return to_spec(write_lines), to_spec(read_lines)


def _summary(receipt, caps):
    writes = receipt["write_ports"]
    reads = receipt["read_ports"]
    return {
        "mode": receipt["mode"],
        "write_probed": len(writes),
        "write_effective": sum(1 for w in writes if w["write_effective"]),
        "overwritten_by_dut": sum(1 for w in writes if w["overwritten_by_dut"]),
        "read_probed": len(reads),
        "read_effective": sum(1 for r in reads if r["read_effective"]),
        "downstream_delta_count": sum(len(w["downstream_deltas"]) for w in writes),
        "probe_sha256": receipt["sha256"],
        "capabilities_sha256": digest(caps),
        "platform_writes": 0,
        "sbs_writes": 0,
    }


def run_probe(args):
    matrix = load(args.matrix)
    need(matrix.get("schema") == MATRIX
         and matrix.get("integrity_sha256") == digest({k: v for k, v in matrix.items() if k != "integrity_sha256"})
         and matrix.get("model_files_verified") is True
         and matrix.get("changed_source_files") == [],
         "stale or unverified matrix")
    need(not math.isnan(args.step_ms) and args.step_ms > 0, "step_ms must be positive")
    need(args.timeout > 0, "timeout must be positive")

    registry, reg_sha = _load_registry(args, matrix)
    write_specs, read_specs = _select_lines(args, matrix, reg_sha, registry)
    spec = {
        "step_ms": float(args.step_ms),
        "write_ports": write_specs,
        "read_ports": read_specs,
    }

    if args.mock_results is not None:
        raw = load(args.mock_results)
        mode = "mock"
        silver_version = raw.get("silver_version", "MockSilver")
    else:
        need(args.model_dir.is_dir(), "model_dir must exist")
        raw, silver_version = execute_real_probe(
            args.model_dir, args.sil_name, matrix["model_files"], spec, args.timeout,
        )
        mode = "real_silver"

    observed_at = dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    pins = {
        "project_id": matrix["project_id"],
        "matrix_sha256": matrix["integrity_sha256"],
        "document_sha256": matrix["document"]["sha256"],
        "code_revision": matrix["code_revision"],
        "source_scope_sha256": matrix["source_scope_sha256"],
        "model": matrix["model"],
        "registry_sha256": reg_sha,
        "sil_name": args.sil_name,
    }
    receipt, caps, bench = evaluate_probe(
        pins, spec, raw, observed_at,
        mode=mode, silver_version=silver_version, scope_complete=args.scope_complete,
    )
    new_private(args.out, None if args.mock_results is not None else args.model_dir)
    dump(args.out / "probe-receipt.json", receipt)
    dump(args.out / "capabilities.json", caps)
    dump(args.out / "bench.template.json", bench)
    return _summary(receipt, caps)


def run_verify(args):
    matrix = load(args.matrix)
    need(matrix.get("schema") == MATRIX
         and matrix.get("integrity_sha256") == digest({k: v for k, v in matrix.items() if k != "integrity_sha256"}),
         "invalid matrix")
    _, reg_sha = _load_registry(args, matrix)
    receipt = verify_probe_receipt(args.report, matrix, reg_sha)
    writes = receipt["write_ports"]
    reads = receipt["read_ports"]
    return {
        "verified": True,
        "mode": receipt["mode"],
        "write_probed": len(writes),
        "write_effective": sum(1 for w in writes if w["write_effective"]),
        "overwritten_by_dut": sum(1 for w in writes if w["overwritten_by_dut"]),
        "read_probed": len(reads),
        "read_effective": sum(1 for r in reads if r["read_effective"]),
        "downstream_delta_count": sum(len(w["downstream_deltas"]) for w in writes),
        "probe_sha256": receipt["sha256"],
        "platform_writes": 0,
        "sbs_writes": 0,
    }


def run_bind_bench(args):
    matrix = load(args.matrix)
    need(matrix.get("schema") == MATRIX
         and matrix.get("integrity_sha256") == digest({k: v for k, v in matrix.items() if k != "integrity_sha256"})
         and matrix.get("model_files_verified") is True
         and matrix.get("changed_source_files") == [],
         "stale or unverified matrix")
    caps = load(args.capabilities)
    need(caps.get("schema") == CAPS
         and caps.get("project_id") == matrix["project_id"]
         and caps.get("model") == matrix["model"]
         and matrix.get("capabilities_sha256") == digest(caps),
         "capabilities do not match built matrix")
    probe = _sealed(load(args.probe_receipt), SCHEMA)
    need(probe.get("project_id") == matrix["project_id"]
         and probe.get("model") == matrix["model"]
         and probe.get("document_sha256") == matrix["document"]["sha256"]
         and probe.get("code_revision") == matrix["code_revision"]
         and probe.get("source_scope_sha256") == matrix["source_scope_sha256"],
         "probe receipt scope does not match matrix")
    prefix = f"silver-probe:{probe['sha256'][:16]}#"
    need(any(s.get("evidence_ref", "").startswith(prefix) for s in caps.get("signals", [])),
         "capabilities were not produced from this probe receipt")
    bench = {
        "schema": BENCH,
        "project_id": matrix["project_id"],
        "matrix_sha256": matrix["integrity_sha256"],
        "code_revision": matrix["code_revision"],
        "source_scope_sha256": matrix["source_scope_sha256"],
        "model": matrix["model"],
        "capabilities_sha256": matrix["capabilities_sha256"],
        "observed_at": probe["observed_at"],
        "project_binding_ref": prefix + "model",
        "runtime_scope_ref": prefix + "run",
    }
    need(not args.out.exists() and not args.out.is_symlink(), "choose a new output bench file")
    dump(args.out, bench)
    return {
        "bound": True,
        "matrix_sha256": matrix["integrity_sha256"],
        "capabilities_sha256": matrix["capabilities_sha256"],
        "probe_sha256": probe["sha256"],
        "platform_writes": 0,
        "sbs_writes": 0,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    pr = sub.add_parser("probe", help="Run a non-destructive write/read probe on an isolated model copy")
    for key in ("matrix", "model-dir", "registry", "registry-manifest", "out"):
        pr.add_argument("--" + key, type=Path, required=True)
    pr.add_argument("--sil-name", required=True)
    pr.add_argument("--modified-access", type=Path)
    pr.add_argument("--write-line", type=int, action="append", default=[])
    pr.add_argument("--read-line", type=int, action="append", default=[])
    pr.add_argument("--step-ms", type=float, default=50.0)
    pr.add_argument("--timeout", type=int, default=120)
    pr.add_argument("--scope-complete", action="store_true")
    pr.add_argument("--mock-results", type=Path)

    vr = sub.add_parser("verify", help="Verify a sealed silver-probe receipt against pinned matrix and registry")
    for key in ("matrix", "registry", "registry-manifest", "report"):
        vr.add_argument("--" + key, type=Path, required=True)

    bb = sub.add_parser("bind-bench", help="Bind a probed capabilities file and rebuilt matrix into current-bench JSON")
    for key in ("matrix", "capabilities", "probe-receipt", "out"):
        bb.add_argument("--" + key, type=Path, required=True)

    args = parser.parse_args(argv)
    try:
        fn = {"probe": run_probe, "verify": run_verify, "bind-bench": run_bind_bench}[args.command]
        print(json.dumps(fn(args), sort_keys=True))
    except (ValueError, OSError, TypeError, KeyError, AttributeError, IndexError, csv.Error, ImportError) as exc:
        parser.exit(1, f"sils-silver-probe: invalid input or probe ({type(exc).__name__})\n")


if __name__ == "__main__":
    main()
