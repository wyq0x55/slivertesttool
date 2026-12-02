"""Read optional TestCsv display metadata from a pinned generator artifact."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ..run_evidence_service import checked_path

CONTRACT = "ut-agent.branch-input-mapping/1"
MAX_MAPPING_BYTES = 16 * 1024 * 1024


def read_mapping(root: Path, location: str | None, digest: str | None) -> dict | None:
    if not isinstance(location, str) or not location or not digest:
        return None
    try:
        path = checked_path(root, Path(location), exists=True)
        if not path.is_file() or path.stat().st_size > MAX_MAPPING_BYTES:
            return None
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            return None
        document = json.loads(data)
    except (OSError, ValueError, RecursionError):
        return None
    receipt = document.get("projection_receipt") if isinstance(document, dict) else None
    if not isinstance(receipt, dict) or receipt.get("branch_input_mapping_contract") != CONTRACT:
        return None
    domains = receipt.get("input_domains")
    columns = domains.get("columns") if isinstance(domains, dict) else None
    rows = receipt.get("rows")
    if not isinstance(columns, list) or not isinstance(rows, list):
        return None
    names = []
    for index, column in enumerate(columns, 1):
        if (not isinstance(column, dict) or type(column.get("index")) is not int
                or column["index"] != index or not isinstance(column.get("column"), str)
                or not isinstance(column.get("key"), str)):
            return None
        names.append(column["column"])
    mappings = []
    for index, row in enumerate(rows):
        if (not isinstance(row, dict) or type(row.get("row_index")) is not int
                or row["row_index"] != index or not isinstance(row.get("case_id"), str)
                or "branch_id" not in row or "branch_inputs" not in row):
            return None
        mapping = row["branch_inputs"]
        if mapping is not None and (
                not isinstance(row["branch_id"], str) or not row["branch_id"]
                or not _valid_mapping(mapping, len(names))):
            return None
        mappings.append(mapping)
    return {"contract": CONTRACT, "columns": names, "rows": mappings}


def _valid_mapping(mapping: dict, input_count: int) -> bool:
    if (not isinstance(mapping, dict) or not isinstance(mapping.get("condition"), str)
            or not isinstance(mapping.get("operands"), list)):
        return False
    statuses = set()
    for operand in mapping["operands"]:
        if (not isinstance(operand, dict) or not isinstance(operand.get("name"), str)
                or "condition_index" not in operand):
            return False
        index, status, columns = operand["condition_index"], operand.get("status"), operand.get("input_columns")
        if (index is not None and (type(index) is not int or index < 0)
                or status not in ("PROVEN", "UNKNOWN", "NO_INPUT")
                or not isinstance(columns, list) or bool(columns) != (status == "PROVEN")
                or any(type(column) is not int or not 1 <= column <= input_count for column in columns)):
            return False
        statuses.add(status)
    status = mapping.get("status")
    if "PROVEN" in statuses:
        return status == ("PARTIAL" if "UNKNOWN" in statuses else "PROVEN")
    if not statuses:
        return status in ("UNKNOWN", "NO_INPUT")
    return status == ("UNKNOWN" if "UNKNOWN" in statuses else "NO_INPUT")
