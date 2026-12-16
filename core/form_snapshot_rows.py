"""Decode persisted form rows without database or runtime path dependencies."""

from __future__ import annotations

import json


def decode_form_snapshot_row(row, *, keep_filter_keys=False):
    result = dict(row)
    for key, default in (("values", []), ("dimensions", {}), ("cost", {})):
        raw = result.pop(f"{key}_json", "")
        try:
            decoded = json.loads(raw) if isinstance(raw, str) and raw else None
        except (TypeError, ValueError, RecursionError):
            decoded = None
        result[key] = default if decoded is None else decoded
    result["isCompleted"] = bool(result.pop("is_completed", 0))
    for public, stored, default in (
        ("rowKey", "row_key", ""), ("rowNumber", "row_number", 0), ("sheetName", "sheet_name", ""),
        ("submittedDate", "submitted_date", None), ("plannedDate", "planned_date", None),
        ("overdueState", "overdue_state", "unknown"),
    ):
        result[public] = result.pop(stored, default)
    # An empty join marker is the legacy "unknown" value.
    result["officialJoin"] = str(result.pop("official_join", "") or "")
    for key in ("id", "snapshot_id", "search_text"):
        result.pop(key, None)
    if not keep_filter_keys:
        for key in ("status_key", "department_key", "section_key", "model_key", "stage_key"):
            result.pop(key, None)
    return result
