"""Read and project one project's saved stage overview."""

from __future__ import annotations

from datetime import datetime, timezone

from core.project_status_contracts import (
    counts_toward_completion, current_stage_label, deliverable_board_counts, deliverable_display_state,
    derive_effective_progress, display_summary, find_registry_entry_by_deliverable_id, milestone_display_status,
    project_status_board_visible, project_status_source_capabilities,
)
from core.time_rules import interpret_naive, overdue_state, pure_date, to_beijing
from services.project_status_analytics import sync_freshness
from services.project_status_deliverable_analysis import (
    analysis_link_summary, is_ewo_deliverable, normalize_cached_analysis_item,
)

from .contract import Failure, display, identifier, result, take
from .db_read import COLUMNS, json_value, read_snapshot
from .paths import resolve_data_source

PHASES = "project_status_phases"
MILESTONES = "project_status_milestones"
DELIVERABLES = "project_status_deliverables"
BINDINGS = "project_status_update_bindings"
SNAPSHOTS = "deliverable_form_snapshots"
ANALYSIS = "project_status_analysis_snapshots"
ITEMS = "project_status_analysis_items"


def day_text(value):
    try:
        return pure_date(value).isoformat()
    except (TypeError, ValueError):
        return None


def utc_text(value, legacy_source, reply):
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = interpret_naive(dt, legacy_source).dt if legacy_source else dt.replace(tzinfo=timezone.utc)
            if "legacy_naive_time" not in reply["meta"]["warnings"]:
                reply["meta"]["warnings"].append("legacy_naive_time")
        return dt.astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError):
        return None


def _phase(row, reply):
    return {
        "id": identifier(row["id"]), "displayName": display(row["display_name"], 120),
        "startDate": day_text(row["start_date"]), "endDate": day_text(row["end_date"]),
        "updatedAt": utc_text(row["updated_at"], "local", reply),
    }


def _list(tx):
    return tx.select(PHASES, ("id", "display_name", "start_date", "end_date", "updated_at"), order="id")


def _one(tx, table, fields, where, params, **options):
    rows = tx.select(table, fields, where=where, params=params, limit=1, **options)
    return rows[0] if rows else None


def _read(tx, phase_id):
    phase = _one(tx, PHASES, COLUMNS[PHASES], "id = ?", (phase_id,))
    if phase is None:
        raise Failure("not_found", "phase_absent")
    milestones = tx.select(
        MILESTONES, COLUMNS[MILESTONES], where="phase_id = ?", params=(phase_id,), order="sort_order, id",
    )
    rows = tx.select(
        DELIVERABLES, COLUMNS[DELIVERABLES], where="phase_id = ?", params=(phase_id,), order="sort_order, id",
    )
    evidence = []
    for row in rows:
        key = row["id"]
        binding = _one(tx, BINDINGS, COLUMNS[BINDINGS], "deliverable_id = ?", (key,),
                       optional_columns=("match_rule_json",)) if tx.has_table(BINDINGS) else None
        analysis = _one(
            tx, ANALYSIS, ("source_run_id", "snapshot_at", "total_count", "completed_count", "incomplete_count", "overdue_count"),
            "deliverable_id = ?", (key,), order="snapshot_at DESC, id DESC",
        ) if tx.has_table(ANALYSIS) else None
        items = None
        if analysis and tx.has_table(ITEMS) and is_ewo_deliverable(key, row):
            candidates = tx.select(
                ITEMS, ("department", "is_completed", "planned_date", "actual_date", "source_status", "source_stage", "source_type"),
                where="deliverable_id = ? AND source_run_id IS ?", params=(key, analysis["source_run_id"]), order="item_key",
            )
            if candidates or analysis["total_count"] == 0:
                items = candidates
        entry = find_registry_entry_by_deliverable_id(key) if phase_id == "VPI-T2" else None
        form_key = entry.get("form_key") if entry else None
        form = None
        if form_key and tx.has_table(SNAPSHOTS):
            form = _one(
                tx, SNAPSHOTS, ("snapshot_at", "row_count", "summary_json"), "form_key = ?", (form_key,),
                order="snapshot_at DESC, id DESC", optional_columns=("summary_json",),
            )
        unavailable = (form_key and not tx.has_table(SNAPSHOTS)) or not tx.has_table(ANALYSIS)
        evidence.append((row, binding or {}, analysis, items, form, unavailable))
    return phase, milestones, evidence


def _deliverable(entry, as_of, today, reply):
    row, binding, analysis, items, form, unavailable = entry
    key = row["id"]
    last_success = binding.get("last_success_at")
    aggregate = json_value(binding.get("match_rule_json"), {}).get("aggregate") is True
    items = [normalize_cached_analysis_item(item, historical_ewo=True) for item in items] if items is not None else None
    analysis_link = analysis_link_summary(analysis, items=items, today=today) if analysis else None
    form_link = {
        "snapshotAt": form["snapshot_at"], "summary": json_value(form.get("summary_json"), {}) or None,
    } if form else None
    state, _, status = deliverable_display_state(
        binding.get("mode", "manual"), bool(binding.get("enabled")), binding.get("sync_state", "idle"), last_success,
        analysis_link["summary"] if analysis_link else None, form_link["summary"] if form_link else None,
        aggregate, row["status"],
        form_snapshot_driven=bool(project_status_source_capabilities(key).get("formSnapshotDriven")),
    )
    summary = display_summary(state, analysis_link, form_link, aggregate)
    progress, progress_source = derive_effective_progress(state, summary, row["progress"])
    snapshot = analysis or (form if not aggregate else None)
    snapshot_state = "unavailable" if unavailable else "absent"
    snapshot_at = None
    if snapshot is not None:
        snapshot_state = "empty" if snapshot.get("total_count", snapshot.get("row_count")) == 0 else "present"
        snapshot_at = utc_text(snapshot["snapshot_at"], "local", reply)
    planned = day_text(row["planned_date"])
    schedule = overdue_state(pure_date(planned), row["status"] == "已完成", today=today).state if planned else None
    completed, _, risk = deliverable_board_counts(state, status, schedule)
    visible = project_status_board_visible(key)
    counts = counts_toward_completion(key)
    return {
        "id": identifier(key), "name": display(row["name"]), "source": display(row["source"]),
        "displayState": state, "effectiveStatus": display(status), "effectiveProgress": progress,
        "progressSource": progress_source, "boardVisible": visible, "snapshotState": snapshot_state,
        "snapshotAt": snapshot_at, "lastSuccessAt": utc_text(last_success, None, reply),
        "freshness": sync_freshness(last_success, as_of),
    }, (visible, counts and completed, counts and risk)


def _show(payload, request, source, reply):
    raw_phase, raw_milestones, evidence = payload
    params = request.params
    today = to_beijing(params.as_of).date()
    milestones = [{
        "id": row["id"], "name": display(row["name"]), "date": day_text(row["milestone_date"]),
        "status": milestone_display_status(row["status"], row["milestone_date"], today), "type": display(row["type"]),
    } for row in raw_milestones]
    phase = _phase(raw_phase, reply)
    phase.update({
        "status": display(raw_phase["status"]), "overallProgress": raw_phase["overall_progress"],
        "plannedProgress": raw_phase["planned_progress"], "currentStage": display(current_stage_label(milestones, today)),
    })
    projected = [_deliverable(entry, params.as_of, today, reply) for entry in evidence]
    counts = {key: sum(flags[index] for _, flags in projected)
              for index, key in enumerate(("visible", "completed", "risk"))}
    return {
        "workspaceProjectId": source.project_id, "asOf": params.as_of.isoformat(), "phase": phase,
        "milestones": take(reply, "milestones", milestones, params.limit),
        "deliverables": take(reply, "deliverables", [record for record, _ in projected], params.limit),
        "counts": counts,
    }


def execute(request):
    source = resolve_data_source(request.root)
    reply = result(request.command, "sqlite")
    if request.command == "project-overview.list":
        phases = read_snapshot(source, (PHASES,), _list)
        reply["data"] = {
            "workspaceProjectId": source.project_id,
            "projects": take(reply, "projects", source.projects, 10),
            "phases": take(reply, "phases", [
                {"phaseId": phase["id"], **{key: value for key, value in phase.items() if key != "id"}}
                for phase in (_phase(row, reply) for row in phases)
            ], 10),
        }
        return reply, None
    params = request.params
    target = None
    if params.out_dir is not None:
        from .artifacts import protect_data_root, validate_output

        target = validate_output(params.out_dir, request.root)
        protect_data_root(target, source)
    payload = read_snapshot(
        source, (PHASES, MILESTONES, DELIVERABLES, BINDINGS, SNAPSHOTS, ANALYSIS, ITEMS),
        lambda tx: _read(tx, params.phase),
    )
    data = reply["data"] = _show(payload, request, source, reply)
    if target is None:
        return reply, None
    from .charts import distribution_bundle

    return reply, distribution_bundle(reply, target, "risk", [("项目状态", list(data["counts"].items()))])
