"""Query saved deliverable form snapshots and project their business metrics."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime

from core.form_registry import FORMS_BY_KEY
from core.section_rollup import ROLLUP_SETTINGS_KEY, build_rollup_index, effective_section_rules, resolve_section, unassigned_label
from core.time_rules import interpret_naive, to_beijing
from services import data_model_attribution as attribution
from services import data_model_vehicle_links as links
from services.deliverable_form_analysis import (
    SECTION_ROLLUP_FORM_KEYS, _distinct_ncr_rows, _positional_value, form_definition, normalize_form_filters,
    normalize_tdc_report_status, physical_cost_metrics, project_read_rows, summarize_form_rows,
)
from services.deliverable_statistics import compute_form_statistics, row_stagnation

from .contract import FORM_KEYS, OVERDUE, Failure, display, identifier, part_label, result, serial_identifier, take
from .db_read import FORM_TABLES, db_error, form_rows, form_snapshots, json_value, read_snapshot
from .paths import resolve_data_source

LINKS = "data_model_vehicle_arch_links"
SETTINGS = "app_settings"
D5 = "tdc_data_model"
NCR_COST = "aras_ncr_detail"
ID_LABELS = {
    "VPI-T2-D3": ("EWO编号", ()),
    "aras_paa": ("PAA编号", ()),
    "aras_ncr_progress": ("NCR编号", ()),
    NCR_COST: ("NCR编号", ("零件号", "零件编号")),
    D5: ("流水单号", ("零件号",)),
    "tdc_sor": ("流水单号", ("零件号",)),
}


def _metadata(tx):
    rows = []
    for key in FORM_KEYS:
        snapshots = form_snapshots(tx, key)
        item = snapshots[0] if snapshots else None
        if item and (type(item["row_count"]) is not int or item["row_count"] < 0):
            raise db_error("evidence_incomplete")
        rows.append({
            "formKey": key, "reportType": FORMS_BY_KEY[key].report,
            "snapshotState": ("present" if item["row_count"] else "empty") if item else "absent",
            "snapshotAt": display(item["snapshot_at"]) if item else None,
            "rowCount": item["row_count"] if item else None,
        })
    return rows


def _read(tx, params):
    tx.require(FORM_TABLES[1])
    snapshots = form_snapshots(tx, params.form, schema=True)
    if not snapshots:
        raise Failure("no_snapshot", "form_snapshot_absent")
    snapshot = snapshots[0]
    rows = form_rows(tx, snapshot)
    rules = None
    if params.form in SECTION_ROLLUP_FORM_KEYS and tx.has_table(SETTINGS):
        setting = tx.select(SETTINGS, ("value_json",), where="setting_key = ?", params=(ROLLUP_SETTINGS_KEY,), limit=1)
        if setting:
            rules = json_value(setting[0]["value_json"], {})
    declared = None
    if params.form == D5 and tx.has_table(LINKS):
        declared = tx.select(LINKS, ("vehicle", "serial"), where="active = 1", order="vehicle, serial")
    return snapshot, rows, rules, declared


def _snapshot_day(at, form, reply):
    try:
        dt = datetime.fromisoformat(at)
        if dt.tzinfo is None:
            dt = interpret_naive(dt, FORMS_BY_KEY[form].source).dt
            reply["meta"]["warnings"].append("legacy_naive_time")
        return to_beijing(dt).date()
    except (ValueError, OverflowError, TypeError):
        raise db_error("invalid_snapshot_time") from None


def _declarations(rows, declared, definition):
    if declared is None:
        return None
    by_vehicle = defaultdict(list)
    for item in declared:
        vehicle = attribution.normalize_vehicle(item["vehicle"])[0] or item["vehicle"]
        by_vehicle[vehicle].append(item["serial"])
    by_serial = {item["serial"]: item for item in links.resolve_links(
        list(dict.fromkeys(item["serial"] for item in declared)), rows, definition,
    )}
    return {vehicle: [by_serial[serial] for serial in dict.fromkeys(serials)] for vehicle, serials in by_vehicle.items()}


def _vehicle(row, form):
    dimensions = row["dimensions"]
    if form == D5:
        return attribution.resolve_dimensions(dimensions).get("vehicle")
    return dimensions.get("stage" if form == "tdc_sor" else "model")


def _filter(rows, params, definition, resolved, section_index):
    filter_values = normalize_form_filters({"status": params.status, "section": params.section})
    status = filter_values.get("status")
    section = filter_values.get("section")
    vehicle = params.vehicle
    if vehicle and params.form == D5:
        vehicle = attribution.normalize_vehicle(vehicle)[0] or vehicle
    report = FORMS_BY_KEY[params.form].report
    wanted_status = normalize_tdc_report_status(report, status) if status else None
    allowed_links = {
        (item["serial"], item["instance"]) for item in (resolved or {}).get(vehicle, ())
        if item["status"] == links.LINK_MATCHED
    }
    selected = []
    for row in rows:
        dims = row["dimensions"]
        if params.form in SECTION_ROLLUP_FORM_KEYS:
            row["sectionRollupTarget"] = resolve_section(dims.get("section"), section_index) or unassigned_label()
        if vehicle and _vehicle(row, params.form) != vehicle:
            pair = (links._row_serial(row, definition), links._row_instance(row, definition)) if allowed_links else None
            if pair not in allowed_links:
                continue
        if section and row.get("sectionRollupTarget") != section:
            continue
        if status and wanted_status not in (
            dims.get("status"), dims.get("stage"), normalize_tdc_report_status(report, row.get("status_key")),
            row.get("stage_key"),
        ):
            continue
        if params.overdue and row["overdueState"] != params.overdue:
            continue
        selected.append(row)
    return selected, vehicle


def _distribution(counter):
    # Merge labels that become the same value after necessary redaction.
    public = Counter()
    for label, count in counter.items():
        public[display(label) or "未知"] += count
    return [{"label": key, "count": public[key]} for key in sorted(public, key=lambda value: (-public[value], value))]


def _d5(rows, resolved, definition, vehicle, reply, limit):
    coverage = resolved or {}
    if vehicle:
        coverage = {vehicle: coverage[vehicle]} if vehicle in coverage else {}
    declared = {key: [item["serial"] for item in items] for key, items in coverage.items()}
    totals = links.summarize(rows, declared, definition, resolved_by_vehicle=coverage)
    details = [
        {"vehicle": identifier(key), "serial": serial_identifier(item["serial"]), "status": item["status"],
         "instanceNo": identifier(item["instance"]) if item["status"] == "matched" else None,
         "projectModel": display(item["projectModel"]) if item["status"] == "matched" else None}
        for key, items in sorted(coverage.items()) for item in items
    ]
    counts = Counter(row["status"] for row in details)
    vehicles = [{
        "vehicle": identifier(item["vehicle"]), "projectOnly": item["projectOnly"],
        "linkedArchitecture": item["linkedArchitecture"] if resolved is not None else None,
        "combined": item["combined"] if resolved is not None else None,
    } for item in totals["vehicles"]]
    keys = ("linkedInstanceCount", "combinedInstanceCount", "linkedDistinctSerialCount", "combinedDistinctSerialCount")
    return {
        "linksAvailable": resolved is not None, "declarationsScope": "snapshot", "countUnit": totals["countUnit"],
        "linkCounts": {key: counts[key] for key in links.LINK_STATUS_LABELS} if resolved is not None else None,
        "vehicles": take(reply, "d5.vehicles", vehicles, limit),
        "linkDetails": take(reply, "d5.linkDetails", details, limit),
        **{key: totals[key] if resolved is not None else None for key in keys},
        "missingSerialCount": totals["missingSerialCount"],
    }, details


def _focus(form, metric, definition, day, details):
    serial_label, part_labels = ID_LABELS[form]
    items = []
    for index, row in enumerate(metric):
        values = row["values"]
        dims = row["dimensions"]

        def cell(label):
            value = _positional_value(values, definition, label)
            return str(value).strip() if value is not None else None

        record = serial_identifier(cell(serial_label))
        instance = identifier(cell("实例号")) if form == D5 else None
        part = next(filter(None, (part_label(cell(label)) for label in part_labels)), None)
        days = row_stagnation(form, row, day)
        overdue = row["overdueState"]
        status = display(dims.get("status"))
        reasons = []
        if overdue == "overdue":
            reasons.append("overdue")
        if days is not None and days > 0:
            reasons.append("stagnation")
        if not row["isCompleted"] and (not status or str(status).isdigit()):
            reasons.append("status_unknown")
        if not reasons:
            continue
        cost = physical_cost_metrics([row])[0] if form == NCR_COST else None
        item = {
            "recordNo": record, "instanceNo": instance, "partNo": part,
            "owner": display(dims.get("owner") or dims.get("applicant")),
            "vehicle": display(_vehicle(row, form)), "section": display(row.get("sectionRollupTarget")),
            "status": status, "overdueState": overdue, "stagnationDays": days,
            "cost": cost, "reasonCodes": reasons,
            "handoff": {"formKey": form, "recordNo": record, "partNo": part, "canLookup": bool(record or part)},
        }
        items.append(((overdue != "overdue", days is None, -(days or 0), record or "", index), item))
    for row in details:
        if row["status"] == links.LINK_MATCHED:
            continue
        serial = row["serial"]
        item = {
            "recordNo": serial, "instanceNo": row["instanceNo"], "partNo": None, "owner": None,
            "vehicle": row["vehicle"], "section": None, "status": None, "overdueState": "unknown",
            "stagnationDays": None, "cost": None, "reasonCodes": [row["status"]],
            "handoff": {"formKey": form, "recordNo": serial, "partNo": None, "canLookup": False},
        }
        items.append(((True, True, 0, serial or "", len(metric)), item))
    return [item for _, item in sorted(items, key=lambda pair: pair[0])]


def _costs(rows, reply, limit):
    metrics, invalid = physical_cost_metrics(rows)
    by_section = defaultdict(list)
    for row in rows:
        by_section[row["sectionRollupTarget"]].append(row)
    section_costs = []
    for section, items in sorted(by_section.items()):
        cost, bad = physical_cost_metrics(items)
        invalid |= bad
        section_costs.append({"label": display(section), "metrics": cost})
    if invalid:
        reply["meta"]["warnings"].append("invalid_cost_value")
    return metrics, take(reply, "sectionCosts", section_costs, limit)


def _project(payload, params, reply):
    snapshot, saved, rules, declarations = payload
    form = params.form
    at = snapshot["snapshot_at"]
    day = _snapshot_day(at, form, reply)
    definition = form_definition(form)
    all_rows = project_read_rows(form, saved, definition, day=day)
    resolved = _declarations(all_rows, declarations, definition) if form == D5 else None
    section_index = build_rollup_index(effective_section_rules(rules)) if form in SECTION_ROLLUP_FORM_KEYS else {}
    rows, vehicle = _filter(all_rows, params, definition, resolved, section_index)
    metric = _distinct_ncr_rows(form, rows)
    summary = summarize_form_rows(form, rows, snapshot_at=at)
    statistics = compute_form_statistics(form, rows, snapshot_at=at, today=day)
    overdue = Counter(row["overdueState"] for row in metric)
    sections = _distribution(Counter(row["sectionRollupTarget"] for row in metric)) if section_index else None
    costs, section_costs = _costs(rows, reply, params.limit) if form == NCR_COST else (None, None)
    d5, details = _d5(rows, resolved, definition, vehicle, reply, params.limit) if form == D5 else (None, [])
    focus = _focus(form, metric, definition, day, details)
    return {
        "formKey": form, "snapshot": {"at": display(at), "rowCount": snapshot["row_count"]},
        "filters": {"vehicle": display(vehicle), "section": display(params.section), "status": display(params.status),
                    "overdue": params.overdue},
        "emptyReason": ("source_empty" if not saved else "no_match") if not rows else None,
        "physicalRowCount": len(rows), "metricCount": summary["total"],
        "statistics": {
            "inFlightCount": statistics["inFlightCount"], "stagnation": statistics["stagnation"],
            "invalidActivityDateCount": statistics["invalidActivityDateCount"],
            "statusDistribution": take(reply, "statistics.statusDistribution", _distribution(
                {row["status"]: row["count"] for row in statistics["statusDistribution"]},
            ), 50),
        },
        "overdueDistribution": [{"label": key, "count": overdue[key]} for key in OVERDUE],
        "sectionDistribution": take(reply, "sectionDistribution", sections, 50) if sections is not None else None,
        "costMetrics": costs, "sectionCosts": section_costs, "d5": d5,
        "focusItems": take(reply, "focusItems", focus, params.limit),
    }, sections


def execute(request):
    source = resolve_data_source(request.root)
    reply = result(request.command, "sqlite")
    if request.command == "deliverable-forms.list":
        reply["data"] = {"forms": read_snapshot(source, (FORM_TABLES[0],), _metadata)}
        return reply, None
    params = request.params
    target = None
    if params.out_dir is not None:
        from .artifacts import protect_data_root, validate_output

        target = validate_output(params.out_dir, request.root)
        protect_data_root(target, source)
    payload = read_snapshot(source, (*FORM_TABLES, SETTINGS, LINKS), lambda tx: _read(tx, params))
    data, sections = _project(payload, params, reply)
    reply["data"] = data
    if data["emptyReason"]:
        reply["status"] = "empty"
    if target is None:
        return reply, None

    from .charts import distribution_bundle

    if params.chart == "ncr-cost":
        metrics = data["costMetrics"]
        groups = [(unit, [(key, item["amount"]) for key, item in metrics.items() if item["unit"] == unit])
                  for unit in ("万元", "元")]
    else:
        values = sections if params.chart == "section" else data["overdueDistribution"]
        groups = [("科室" if params.chart == "section" else "逾期状态", [(item["label"], item["count"]) for item in values])]
    return reply, distribution_bundle(reply, target, params.chart, groups)
