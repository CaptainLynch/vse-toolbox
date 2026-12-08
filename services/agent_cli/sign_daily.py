"""Exact sign report selection, evidence gates and business projection."""

from __future__ import annotations

import codecs
import re
from datetime import date

from core.time_rules import now_utc, to_beijing
from services.form_search import snapshot_schema
from services.tdc_text_rows import ENCODING_GBK, text_encoding_label

from .contract import BUDGETS, Failure, display, identifier, invalid, result, serial_identifier, sign_project_display, take
from .db_read import FORM_TABLES, form_rows, form_snapshots, json_value, read_snapshot
from .paths import read_txt, resolve_data_source
from .sign_fixture import MemoryBaseline, fixture
from .sign_modules import check_archive_producer, leaf

REPORTS = "p_sign_daily_scheduled_reports"
METRIC_COUNTS = ("flows", "parts", "complete", "locked", "countersignDone")
METRIC_RATES = ("countersignRate", "totalRate", "t2Rate")
INTEGER_STATUS = re.compile(r"^[+-]?\d+(?:\.0+)?$")
THRESHOLDS = {"warnDays": 7, "overdueDays": 14}


def blocked(code):
    return Failure("blocked", code)


def _txt(path, day):
    return txt_source_from_bytes(read_txt(path, BUDGETS["txtBytes"]), day)


def txt_source_from_bytes(raw, day):
    importer = leaf("importer")
    if not raw.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        raise invalid("invalid_txt")
    try:
        if text_encoding_label(raw) == ENCODING_GBK:
            raise invalid("invalid_txt")
        source = importer.source_from_bytes(raw, day, name="input.txt")
    except importer.ManualImportError as exc:
        if exc.code == "E_TOO_MANY_ROWS":
            raise blocked("input_budget_exceeded") from None
        raise invalid("invalid_txt") from None
    except (ValueError, UnicodeError):
        raise invalid("invalid_txt") from None
    if len(source.records) > BUDGETS["txtRows"]:
        raise blocked("input_budget_exceeded")
    return source


def compose_offline(params):
    service, rules = leaf("service"), leaf("rules")
    day = params.business_date
    if day > to_beijing(now_utc()).date() or day == date.min and params.fixture:
        raise invalid("invalid_date")
    if params.fixture:
        source, store, effective = fixture(day)
        region = "演示区域"
    else:
        if params.eml:
            raise blocked("manual_eml_unavailable")
        source = _txt(params.input_txt, day)
        baseline = _txt(params.baseline_txt, params.baseline_date) if params.baseline_txt else None
        if baseline and not any(rules.cell_text(row.get("项目/车型")) == params.project for row in baseline.records):
            baseline = None
        store = MemoryBaseline(params.project, baseline)
        effective = service.Effective.seeds()
        region = "人工导入"
    try:
        raw = service.compose(
            store, source, service.Scope([params.project], []), region=region, effective=effective,
            save_snapshot=False, today=day, status_gate_enabled=True, baseline_date=params.baseline_date,
        )
    except LookupError:
        raise Failure("no_snapshot", "scope_absent") from None
    if params.fixture:
        raw["seedVersion"] = None
    raw["thresholds"] = THRESHOLDS
    # Offline snapshots deliberately carry only the confirmed business day.
    raw["snapshotAt"] = None
    _gate(raw)
    return raw, {"projects": [params.project], "departments": [], "watchlistOnly": False}


def _gate(raw, row=None):
    lc = raw.get("longCycle")
    status_gate = raw.get("statusGate")
    if (
        type(raw.get("exportBlocked")) is not bool or not isinstance(status_gate, dict)
        or type(status_gate.get("blocked")) is not bool
        or not isinstance(lc, dict) or not isinstance(lc.get("review"), list)
        or not isinstance(raw.get("flows"), list)
    ):
        raise blocked("gate_unverified")
    if row is not None:
        stored = json_value(row["status_gate_json"], {})
        flag = row["export_blocked"]
        if type(flag) is not int or flag not in (0, 1) or type(stored.get("blocked")) is not bool:
            raise blocked("gate_unverified")
        if bool(flag) != raw["exportBlocked"] or stored["blocked"] != status_gate["blocked"]:
            raise blocked("gate_unverified")
    conflicts = raw.get("signerConflicts")
    if conflicts is not None:
        if not isinstance(conflicts, list) or conflicts:
            raise blocked("gate_unverified")
    if raw["exportBlocked"] or lc["review"]:
        raise blocked("long_cycle_review" if (raw["exportBlocked"] and lc["review"]) else "gate_unverified")
    if not isinstance(status_gate.get("codes", []), list):
        raise blocked("gate_unverified")
    if status_gate["blocked"] or status_gate.get("codes") or (row is not None and stored.get("codes")):
        raise blocked("status_code_unmapped")
    for entry in raw.get("flows", []):
        if isinstance(entry, dict) and INTEGER_STATUS.fullmatch(str(entry.get("status", "")).strip()):
            raise blocked("status_code_unmapped")


def _iso_day(value):
    try:
        return date.fromisoformat(value) if len(value) == 10 else None
    except (TypeError, ValueError):
        return None


def _safe_scope(raw, project):
    scope = json_value(raw.get("scopeKey"), {})
    projects = scope.get("projects")
    label = raw.get("projectLabel")
    if isinstance(projects, list) and all(isinstance(item, str) and item for item in projects):
        if projects != [project]:
            if len(projects) != 1 or label != project:
                return None
        elif label == project:
            departments = scope.get("departments", [])
            watch = scope.get("watchlistOnly", False)
            if isinstance(departments, list) and all(isinstance(item, str) for item in departments) and type(watch) is bool:
                return scope
    raise blocked("scope_unverified")


def _legacy_snapshot(tx, project, at, expected_day, required_serials):
    if expected_day is None or not isinstance(at, str) or not all(tx.has_table(table) for table in FORM_TABLES):
        return False
    service, rules = leaf("service"), leaf("rules")
    from core.time_rules import get_beijing_tz

    if service.data_date_of(at, get_beijing_tz()) != expected_day:
        return False
    snapshots = form_snapshots(tx, service.FORM_KEY, at=at, schema=True, limit=2)
    if len(snapshots) != 1:
        return False
    schema = snapshot_schema(snapshots[0])
    if not schema:
        return False
    coverage = schema.get("coverage", {"kind": "all"})
    if not isinstance(coverage, dict) or coverage.get("kind") != "all":
        return False
    header_rows = schema.get("headerRows")
    if not isinstance(header_rows, list) or not header_rows or not isinstance(header_rows[0], list):
        return False
    headers = header_rows[0]
    if headers.count("流水单号") != 1 or headers.count("项目/车型") != 1:
        return False
    serial_index, project_index = headers.index("流水单号"), headers.index("项目/车型")
    own, other = set(), set()
    for row in form_rows(tx, snapshots[0]):
        values = row["values"]
        if len(values) <= max(serial_index, project_index):
            return False
        serial = rules.cell_text(values[serial_index])
        if serial:
            (own if rules.cell_text(values[project_index]) == project else other).add(serial)
    return bool(own) and not (own & other) and required_serials <= own


def _validate_scope(tx, raw, scope, project):
    proof = raw.get("scopeProof")
    if proof is None:
        complete = not scope.get("watchlistOnly") and raw.get("coverage") != "watchlist" and _legacy_snapshot(
            tx, project, raw.get("snapshotAt"), _iso_day(raw.get("dataDate")),
            {item["serial"] for item in raw["flows"] if isinstance(item, dict) and isinstance(item.get("serial"), str)},
        )
        if raw.get("baseDate") or raw.get("baseline") is not None or raw.get("progress") is not None:
            base_day = _iso_day(raw.get("baseDate"))
            complete = bool(
                complete and base_day and _legacy_snapshot(tx, project, raw.get("baselineSnapshotAt"), base_day, set())
            )
        if not complete:
            raise blocked("scope_unverified")
    elif (
        not isinstance(proof, dict) or type(proof.get("version")) is not int
        or proof != {"version": leaf("service").SCOPE_PROOF_VERSION, "project": project, "preGrouped": True}
        or proof.get("preGrouped") is not True
    ):
        raise blocked("scope_unverified")
    for section, keys in (("progress", ("flows",)), ("longCycle", ("review", "excluded", "misses"))):
        content = raw.get(section)
        if content is None:
            continue
        if not isinstance(content, dict):
            raise blocked("scope_unverified")
        for key in keys:
            entries = content.get(key, [])
            if not isinstance(entries, list) or any(
                not isinstance(item, dict) or item.get("project") != project for item in entries
            ):
                raise blocked("scope_unverified")
    if any(not isinstance(item, dict) or item.get("project", project) != project for item in raw.get("flows", [])):
        raise blocked("scope_unverified")


def read_report(tx, project, business_date):
    service = leaf("service")
    candidates = tx.select(
        REPORTS, ("rowid",),
        where="project_id = ? AND job_id = ? AND business_date = ?",
        params=(service.SCHEDULED_PROJECT_ID, service.SCHEDULED_JOB_ID, business_date.isoformat()),
        order="generated_at DESC, rowid DESC",
    )
    for candidate in candidates:
        row = tx.select(
            REPORTS, ("data_date", "export_blocked", "status_gate_json", "result_json"),
            where="rowid = ?", params=(candidate["rowid"],), limit=1,
        )[0]
        raw = json_value(row["result_json"], {})
        scope = _safe_scope(raw, project)
        if scope is None:
            continue
        _gate(raw, row)
        if not _iso_day(raw.get("dataDate")) or raw["dataDate"] != row["data_date"]:
            raise blocked("scope_unverified")
        _validate_scope(tx, raw, scope, project)
        return raw, scope
    raise Failure("no_snapshot", "report_absent")


def _metrics(raw):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise blocked("scope_unverified")
    projected = {}
    for name in ("total", "longCycle"):
        group = raw.get(name)
        if not isinstance(group, dict) or any(type(group.get(key)) is not int for key in METRIC_COUNTS):
            raise blocked("scope_unverified")
        projected[name] = {key: group[key] for key in METRIC_COUNTS}
        for key in METRIC_RATES:
            value = group.get(key)
            if value is not None and (not isinstance(value, str) or not re.fullmatch(r"[-+]?\d+(?:\.\d)?", value)):
                raise blocked("scope_unverified")
            projected[name][key] = value
    return projected


def _progress(raw, reply, limit):
    if raw is None:
        return None, []
    totals = raw["totals"]
    fields = ("remainingBefore", "remainingNow", "remainingChange")
    if any(type(totals.get(key)) is not int for key in (*fields, "regress")):
        raise blocked("scope_unverified")
    if any(not isinstance(totals.get(key), list) for key in ("newlyCompleted", "newFlows", "removedFlows")):
        raise blocked("scope_unverified")
    summary = {key: totals[key] for key in fields}
    summary.update({
        "baseDate": display(raw["baseDate"]), "newlyCompletedCount": len(totals["newlyCompleted"]),
        "newCount": len(totals["newFlows"]), "removedCount": len(totals["removedFlows"]),
        "regressCount": totals["regress"],
    })
    items = []
    for entry in raw["flows"]:
        kind = entry["kind"]
        if kind not in ("new", "completed", "progress", "regress", "unchanged"):
            raise blocked("scope_unverified")
        if any(entry.get(key) is not None and type(entry[key]) is not int for key in ("remainingBefore", "change")):
            raise blocked("scope_unverified")
        if type(entry.get("remainingNow")) is not int or not _iso_day(raw.get("baseDate")):
            raise blocked("scope_unverified")
        items.append({"serial": serial_identifier(entry["serial"]), "kind": kind, **{key: entry[key] for key in fields[:2]},
                      "change": entry["change"]})
    items.sort(key=lambda item: (item["kind"] == "unchanged", -abs(item["change"] or 0), item["serial"] or ""))
    regress = [
        {key: item[key] for key in ("serial", "remainingBefore", "remainingNow", "change")}
        for item in items if item["kind"] == "regress"
    ]
    regress.sort(key=lambda item: (-item["change"], item["serial"] or ""))
    summary["items"] = take(reply, "progress.items", items, limit)
    return summary, regress


def _flows(raw, thresholds):
    mail = leaf("mail")
    groups, overdue = {}, []
    for row in raw:
        serial, stage = serial_identifier(row.get("serial")), display(row.get("stage"))
        days = row.get("days")
        if type(days) is not int:
            days = None
        if mail.day_level(days, thresholds) == "overdue":
            overdue.append({"serial": serial, "stage": stage, "days": days})
        for person in row.get("todo", []):
            owner, area = identifier(person.get("name")), display(person.get("area"))
            if not owner:
                continue
            items = groups.setdefault((owner, area), {})
            items.setdefault(row["serial"], {
                "serial": serial, "stage": stage, "days": days,
                **{key: person.get(key) is True for key in ("addSign", "returned", "external")},
            })
    overdue.sort(key=lambda row: (-row["days"], row["serial"] or ""))
    return sorted(groups.items(), key=lambda pair: (-len(pair[1]), pair[0][0], pair[0][1] or "")), overdue


def _source_counts(raw, expected_total=None):
    counts = raw.get("sourceCounts")
    if isinstance(counts, dict) and all(type(counts.get(key)) is int and counts[key] >= 0 for key in ("tdc", "ibom")):
        projected = {key: counts[key] for key in ("tdc", "ibom")}
        if expected_total is not None and projected["tdc"] + projected["ibom"] != expected_total:
            return None
        return projected
    return None


def build_full_owner_groups(raw_flows, thresholds):
    """Build complete deterministic (owner, area) -> items projection before stdout slicing."""
    groups, overdue = _flows(raw_flows, thresholds)
    owner_groups = []
    for (owner, area), entries in groups:
        items = sorted(entries.values(), key=lambda item: (-(item["days"] or 0), item["serial"] or ""))
        owner_groups.append({
            "owner": owner, "area": area, "flowCount": len(items), "total": len(items),
            "returned": len(items), "items": items,
        })
    return owner_groups, overdue


def project_sign_report(raw, scope, request):
    params, source = request.params, request.source
    reply = result(request.command, source)
    project = sign_project_display(params.project)
    scope = {
        "projects": [project],
        "departments": [display(item) for item in scope.get("departments", []) if display(item)],
        "watchlistOnly": scope.get("watchlistOnly", False),
        "coverage": raw.get("coverage") if raw.get("coverage") in ("all", "watchlist") else None,
    }
    thresholds = {
        key: raw.get("thresholds", {}).get(key, default)
        for key, default in THRESHOLDS.items()
    }
    if any(type(value) is not int or not 1 <= value <= 365 for value in thresholds.values()):
        raise blocked("scope_unverified")
    summary = _metrics(raw.get("summary"))
    if summary is None:
        raise blocked("scope_unverified")
    progress, regress = _progress(raw.get("progress"), reply, params.limit)
    if "progress" not in raw:
        reply["meta"]["warnings"].append("progress_unavailable")
    full_owner_groups, overdue = build_full_owner_groups(raw.get("flows", []), thresholds)
    owner_groups = [
        {
            "owner": group["owner"], "area": group["area"],
            "flowCount": group["flowCount"], "total": group["total"],
            "returned": min(len(group["items"]), params.limit),
            "items": list(group["items"][:params.limit]),
        }
        for group in full_owner_groups
    ]
    data = {
        "project": project, "businessDate": params.business_date.isoformat(),
        "dataDate": raw["dataDate"], "snapshotAt": display(raw.get("snapshotAt")),
        "stale": raw.get("stale") is True, "scope": scope,
        "summary": summary, "baseline": _metrics(raw.get("baseline")), "delta": _metrics(raw.get("delta")),
        "progress": progress, "overdueItems": take(reply, "overdueItems", overdue, params.limit),
        "regressItems": take(reply, "regressItems", regress, params.limit),
        "ownerGroups": take(reply, "ownerGroups", owner_groups, params.limit),
        "longCycle": {public: len(raw["longCycle"].get(key, [])) for public, key in (
            ("reviewCount", "review"), ("excludedCount", "excluded"), ("missCount", "misses"),
        )},
        "gates": {"exportBlocked": False, "statusBlocked": False},
        "provenance": {
            "synthetic": source == "fixture",
            "settingsSource": {"fixture": "synthetic", "txt": "release_seed", "archive": "stored_report"}[source],
            "baselineDate": display(raw.get("baseDate")),
            "baselineRejected": raw.get("baselineRejected") if type(raw.get("baselineRejected")) is bool else None,
            "scopeProofVersion": (raw.get("scopeProof") or {}).get("version"), "seedVersion": display(raw.get("seedVersion")),
            "sourceCounts": _source_counts(raw, expected_total=summary["total"]["flows"]),
        },
    }
    reply["data"] = data
    reply["meta"]["lists"]["ownerItems"] = {
        "total": sum(group["total"] for group in owner_groups),
        "returned": sum(group["returned"] for group in data["ownerGroups"]),
        "truncated": sum(group["total"] for group in owner_groups) > sum(group["returned"] for group in data["ownerGroups"]),
    }
    reply["meta"]["truncated"] |= reply["meta"]["lists"]["ownerItems"]["truncated"]
    return reply, thresholds


def execute(request):
    params = request.params
    if params.business_date > to_beijing(now_utc()).date():
        raise invalid("invalid_date")
    if params.out_dir is not None:
        from .artifacts import protect_data_root, validate_output

        target = validate_output(params.out_dir, request.root)
    if request.source == "archive":
        source = resolve_data_source(request.root)
        if params.out_dir is not None:
            protect_data_root(target, source)
        check_archive_producer(source)
        raw, scope = read_snapshot(
            source, (REPORTS, *FORM_TABLES), lambda tx: read_report(tx, params.project, params.business_date),
        )
    else:
        raw, scope = compose_offline(params)
    try:
        reply, thresholds = project_sign_report(raw, scope, request)
        if not (params.charts or params.eml):
            return reply, None
        from .charts import prepare_sign_bundle

        return reply, prepare_sign_bundle(reply, raw, thresholds, target, request)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        if request.source == "archive":
            raise blocked("scope_unverified") from None
        raise
