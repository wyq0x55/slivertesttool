"""Manage uploaded/form-authored manifests without owning their semantics.

The external ut-agent validates schema and versioned references. Each accepted
document receives a content-addressed file; a subsequent save never rewrites a
manifest referenced by a queued batch.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import tempfile
from pathlib import Path, PureWindowsPath

from ..lanmatrix.errors import ServiceError
from ..run_evidence_service import checked_path
from .bridge import BridgeError

MAX_MANIFEST_BYTES = 256 * 1024


def _copy_witness_ledger(document: dict, original_dir: Path, snapshot: Path) -> Path:
    """Keep an existing manifest-relative ledger beside the validation snapshot."""
    ledger = document.get("witness_ledger")
    value = ledger.get("path") if isinstance(ledger, dict) else None
    if not isinstance(value, str):
        return snapshot
    reference = PureWindowsPath(value.strip())
    if (reference.anchor or ".." in reference.parts or not reference.parts
            or any(":" in part for part in reference.parts)):
        return snapshot
    relative = Path(*reference.parts)
    original = checked_path(original_dir, original_dir / relative)
    if original.is_file():
        target = snapshot.parent / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, target)
        if Path(relative.parts[0]) == Path(snapshot.name):
            return snapshot.with_name(".project-manifest.json")
    return snapshot


def _encoded(document: object) -> bytes:
    if not isinstance(document, dict):
        raise ServiceError("ProjectManifest 必须是 JSON 对象", code="VALIDATION_ERROR")
    try:
        data = (json.dumps(document, ensure_ascii=False, sort_keys=True, indent=2,
                           allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
        raise ServiceError("ProjectManifest 包含无效的 JSON 值", code="VALIDATION_ERROR") from exc
    if len(data) > MAX_MANIFEST_BYTES:
        raise ServiceError("ProjectManifest 不能超过 256 KiB", code="VALIDATION_ERROR")
    return data


def prepare_manifest(project_id: int, document: object, *, bridge, workspace: Path,
                     persist: bool) -> dict:
    data = _encoded(document)
    digest = hashlib.sha256(data).hexdigest()
    directory = workspace / f"p{project_id}" / "manifests"
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".validate-", dir=directory) as staging:
        try:
            candidate = _copy_witness_ledger(document, directory, Path(staging) / "manifest.json")
            candidate.write_bytes(data)
            constraints = bridge.constraints(str(candidate))
        except (OSError, ValueError, BridgeError) as exc:
            raise ServiceError(f"项目清单校验失败：{exc}", code="UT_MANIFEST_INVALID") from exc
        result = {"sha256": digest,
                  "provenance": constraints.get("provenance"),
                  "test_policy": constraints.get("test_policy"),
                  "effective_test_policy": constraints.get("effective_test_policy"),
                  "test_policy_sha256": constraints.get("test_policy_sha256"),
                  "test_rules_ref": constraints.get("test_rules_ref"),
                  "test_rules": constraints.get("test_rules")}
        if persist:
            destination = directory / f"{digest}.json"
            try:
                # Publish a complete validated file without replacing a prior revision.
                os.link(candidate, destination)
            except FileExistsError:
                if destination.is_symlink() or destination.read_bytes() != data:
                    raise ServiceError("已保存的项目清单内容与其版本标识不符，请检查存储", code="UT_MANIFEST_INTEGRITY")
            result["path"] = str(destination.resolve())
    return result


def read_manifest(path: str, *, bridge) -> dict:
    """Read only a bound document that the authoritative validator accepts."""
    file = Path(path)
    if file.stat().st_size > MAX_MANIFEST_BYTES:
        raise ValueError("ProjectManifest 不能超过 256 KiB")
    with file.open("rb") as stream:
        data = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(data) > MAX_MANIFEST_BYTES:
        raise ValueError("ProjectManifest 不能超过 256 KiB")
    document = json.loads(data.decode("utf-8-sig"))
    if not isinstance(document, dict):
        raise TypeError("ProjectManifest 必须是 JSON 对象")
    # Validate the exact bounded snapshot, including mutable legacy bindings.
    # Nothing is exposed until authoritative validation accepts these bytes.
    with tempfile.TemporaryDirectory(prefix="ut-manifest-read-") as staging:
        snapshot = _copy_witness_ledger(document, file.parent, Path(staging) / "manifest.json")
        snapshot.write_bytes(data)
        constraints = bridge.constraints(str(snapshot))
    def check_numbers(value):
        if isinstance(value, dict):
            for child in value.values():
                check_numbers(child)
        elif isinstance(value, list):
            for child in value:
                check_numbers(child)
        elif ((type(value) is int and abs(value) > 2**53 - 1)
              or (type(value) is float and (not math.isfinite(value)
                  or (value.is_integer() and abs(value) > 2**53 - 1)))):
            raise ValueError("ProjectManifest 包含无法在浏览器中精确保留的数值")
    check_numbers(document)
    return {"manifest_document": document, "manifest_sha256": hashlib.sha256(data).hexdigest(),
            "test_policy": constraints.get("test_policy"),
            "effective_test_policy": constraints.get("effective_test_policy"),
            "test_policy_sha256": constraints.get("test_policy_sha256"),
            "test_rules_ref": constraints.get("test_rules_ref"),
            "test_rules": constraints.get("test_rules")}
