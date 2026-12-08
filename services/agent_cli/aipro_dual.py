"""Read, bind and reconcile offline signing exports without host state."""

from __future__ import annotations

import codecs
import hashlib
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from services.tdc_official_rows import (
    OfficialWorkbookError,
    official_rows_from_matrix,
    read_official_tdc_matrix_from_bytes,
    variant_file_headers,
)
from services.xlsx_preview import (
    REASON_ENCRYPTED_CONTAINER,
    XLSXPreviewError,
    read_xlsx_header_row_bytes,
)

from .aipro_settings import canonical_sha256, load_config, valid_config_meta
from .contract import BUDGETS, Failure, invalid, sign_project_display
from .paths import check_local, read_file, relative_parts, workspace
from .sign_modules import leaf

ROLES = ("ibom", "tdc")
ROLES_SET = frozenset(ROLES)
NUMERIC_STATUS = re.compile(r"^[+-]?\d+(?:\.0+)?$")
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)", re.ASCII)
_DATE = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(.*)", re.ASCII)
_CENT = Decimal("0.01")
_COUNT_COLUMNS = ("应签人数", "已签人数", "未签人数")
MERGED_SUMMARY_EXTRA_COLUMN = "来源系统"
MERGED_SUMMARY_HINT = (
    "检测到 48 列合并汇总表（末列为「来源系统」）；"
    "请改选 batch-export 阶段产出的原始 47 列导出件。"
)


def is_merged_summary_header(header_row) -> bool:
    """Return True only for exact 47-col TDC/iBOM headers plus 48th column '来源系统'."""
    if not isinstance(header_row, (list, tuple)):
        return False
    trimmed = list(header_row)
    while trimmed and (trimmed[-1] is None or trimmed[-1] == ""):
        trimmed.pop()
    if len(trimmed) != 48 or not all(isinstance(cell, str) for cell in trimmed):
        return False
    if trimmed[47] != MERGED_SUMMARY_EXTRA_COLUMN:
        return False
    return trimmed[:47] in (
        variant_file_headers("data_model", "tdc"),
        variant_file_headers("data_model", "ibom"),
    )


def detect_merged_summary_workbook(raw: bytes, suffix: str) -> bool:
    """Inspect only the header row to recognize a Stage 2 48-col summary workbook."""
    text = suffix == ".txt"
    if text:
        if not raw.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            return False
        try:
            matrix, _ = read_official_tdc_matrix_from_bytes(raw, max_rows=1, text=True)
        except OfficialWorkbookError:
            return False
        return bool(matrix) and is_merged_summary_header(matrix[0])
    try:
        header, has_extra_nonblank = read_xlsx_header_row_bytes(raw, max_columns=48)
    except XLSXPreviewError:
        return False
    return (not has_extra_nonblank) and is_merged_summary_header(header)


def parse_export(raw, suffix, max_rows):
    """Return the header's variant and all parsed data rows, including discarded orders."""
    text = suffix == ".txt"
    if text and not raw.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        raise invalid("invalid_table")
    try:
        matrix, truncated = read_official_tdc_matrix_from_bytes(raw, max_rows=max_rows + 1, text=text)
        if truncated:
            if len(matrix) < max_rows + 1:
                raise invalid("invalid_table")
            raise Failure("blocked", "input_budget_exceeded")
        if not matrix or not matrix[0] or matrix[0][0] not in ("序号", "实例号"):
            raise invalid("invalid_table")
        role = "ibom" if matrix[0][0] == "序号" else "tdc"
        rows = official_rows_from_matrix(matrix, "data_model", strict=True, variant=role)
    except OfficialWorkbookError as exc:
        if exc.reason == REASON_ENCRYPTED_CONTAINER:
            raise Failure("blocked", "protected_workbook") from None
        raise invalid("invalid_table") from None
    return role, [{**row, "_sourceSystem": role} for row in rows]


def numeric_status_counts(rows):
    cell_text = leaf("rules").cell_text
    rows_with_codes = [row for row in rows if NUMERIC_STATUS.fullmatch(cell_text(row.get("状态")))]
    flows = {(cell_text(row.get("项目/车型")), cell_text(row.get("流水单号"))) for row in rows_with_codes}
    return len(rows_with_codes), sum(bool(serial) for _, serial in flows)


def _path(raw, workspace_relative):
    if not isinstance(raw, str) or not raw.strip():
        raise invalid("binding_conflict")
    path = workspace().joinpath(*relative_parts(raw)) if workspace_relative else check_local(Path(raw))
    if path.suffix.lower() not in (".txt", ".xlsx"):
        raise invalid("invalid_table")
    return path


def _read_slots(current, baseline, workspace_relative):
    raw_slots = {}
    paths = set()
    bytes_left = BUDGETS["txtBytes"]
    for day_slots in (current, baseline):
        for slot, raw_path in day_slots.items():
            path = _path(raw_path, workspace_relative)
            if path in paths:
                raise invalid("binding_conflict")
            paths.add(path)
            try:
                raw = read_file(path, bytes_left)
            except OSError:
                raise invalid("input_unavailable") from None
            raw_slots[raw_path] = (path.suffix.lower(), raw)
            bytes_left -= len(raw)

    rows_left = BUDGETS["txtRows"]
    parsed = []
    for day_slots in (current, baseline):
        by_role = {}
        for expected, raw_path in day_slots.items():
            suffix, raw = raw_slots[raw_path]
            role, rows = parse_export(raw, suffix, BUDGETS["txtRows"])
            rows_left -= len(rows)
            if rows_left < 0:
                raise Failure("blocked", "input_budget_exceeded")
            if expected is not None and expected != role:
                raise invalid("source_variant_mismatch")
            by_role[role] = (hashlib.sha256(raw).hexdigest(), rows)
        parsed.append(by_role)
    return parsed


def _manifest(day, files):
    if not files:
        return None, None
    entries = [{"role": role, "sha256": files[role][0]} for role in ROLES if role in files]
    doc = {"version": 1, "day": day.isoformat(), "files": entries}
    return doc, canonical_sha256(doc) if len(entries) == 2 else entries[0]["sha256"]


def review_digest(evidence, business_date, baseline_date, candidate_keys, config_digest=None):
    binding_keys = ("inputSha256", "baselineSha256", "projectBinding", "seedVersion", "rulesDigest", "rosterDigest")
    return canonical_sha256({
        "version": 2, **{key: evidence[key] for key in binding_keys},
        "businessDate": business_date.isoformat(), "baselineDate": baseline_date.isoformat() if baseline_date else None,
        "candidateKeys": sorted(set(candidate_keys)),
        **({"settingsDigest": config_digest} if config_digest is not None else {}),
    })


def _declared_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _scalar(value)
    if not text:
        return None
    match = _DATE.fullmatch(text)
    if match is None:
        raise ValueError
    year, month, day, tail = match.groups()
    parsed = date(int(year), int(month), int(day))
    if tail:
        datetime.fromisoformat(parsed.isoformat() + tail)
        if not re.fullmatch(r"[ T]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?", tail):
            raise ValueError
    return parsed


def _scalar(value):
    text = "" if value is None else str(value).strip()
    return "" if text.lower() in ("none", "null") else text


def _count(value):
    text = _scalar(value)
    if not NUMERIC_STATUS.fullmatch(text):
        raise ValueError
    number = Decimal(text)
    if number < 0:
        raise ValueError
    return number


def _rate(value):
    text = _scalar(value)
    if not text:
        return None
    text = text.removesuffix("%").strip()
    if not _NUMBER.fullmatch(text):
        raise ValueError
    number = Decimal(text)
    if type(value) in (int, float) and number <= 1:
        number *= 100
    if not 0 <= number <= 100:
        raise ValueError
    return number.quantize(_CENT, rounding=ROUND_HALF_UP)


def _lifecycle(rules, role, status):
    if status == rules.STATUS_DISCARDED or (role == "ibom" and status == rules.STATUS_CANCELLED):
        return "discarded"
    if status == rules.STATUS_DONE or (role == "ibom" and status == rules.STATUS_PUBLISHED):
        return "done"
    return "in_flight"


@dataclass
class Order:
    rows: list
    fingerprint: dict
    discarded: bool
    reasons: set


def _row_fingerprint(row, role, rules):
    status = rules.cell_text(row.get("状态"))
    lifecycle = _lifecycle(rules, role, status)
    # Build the same stage and placement model even when the production parser drops the order.
    model_row = {**row, "状态": ""} if lifecycle == "discarded" else row
    flow = rules.build_flows([model_row]).flows[0]
    flow.status = status
    if role == "tdc":
        counts = tuple(_count(row.get(column)) for column in _COUNT_COLUMNS)
        if counts[1] + counts[2] != counts[0]:
            raise ValueError
        rate = _rate(row.get("签署率"))
    else:
        counts = (flow.required, flow.signed, flow.unsigned_count)
        for column in _COUNT_COLUMNS:
            if _scalar(row.get(column)):
                _count(row[column])
        _rate(row.get("签署率"))  # Validate the display value even though the derived rate is authoritative.
        rate = (Decimal(flow.signed * 100) / flow.required).quantize(
            _CENT, rounding=ROUND_HALF_UP,
        ) if flow.required else None
    token_columns = (*rules.ROLE_COLUMNS, rules.ADD_SIGN_COLUMN)
    ordered_tokens = tuple(tuple(rules.parse_tokens(row.get(col))) for col in token_columns)
    return {
        "identity": (flow.project, flow.serial, flow.applicant, _declared_date(row.get("申请日期")), flow.tdc_department),
        "lifecycle": lifecycle,
        "counts": counts, "rate": (rate, flow.is_complete),
        "stage": flow.stage, "pending": frozenset(flow.pending),
        "roles": (
            tuple(tuple(sorted(tokens)) for tokens in ordered_tokens),
            flow.countersign_required, flow.countersign_signed,
            tuple(sorted((p.name, p.kind, p.phase, tuple(sorted(p.columns))) for p in flow.placements())),
        ),
    }, (status, ordered_tokens)


def _order(rows, role, effective, rules, use_config_aliases):
    reasons = set()
    parts = {}
    previous = None
    fingerprint = {}
    for row in rows:
        part_no = rules.cell_text(row.get("零件号"))
        name = row.get("零件名称")
        canonical_name = rules.normalize_part(name, effective.vocab)
        # An explicitly selected local vocabulary defines equivalence for dual inputs.
        part_name = canonical_name if use_config_aliases else (rules.conclusion_key(name), canonical_name)
        if part_no and parts.setdefault(part_no, part_name) != part_name:
            reasons.add("part_name")
        elif not part_no:
            parts[""] = None
        try:
            fields, raw_signature = _row_fingerprint(row, role, rules)
        except (ValueError, OverflowError):
            reasons.add("source_rows")
            continue
        if previous is None:
            previous = fields, raw_signature
            fingerprint = fields
        elif previous != (fields, raw_signature):
            reasons.add("source_rows")
    fingerprint = {**fingerprint, "parts": parts.keys(), "part_name": parts}
    discarded = _lifecycle(rules, role, rules.cell_text(rows[0].get("状态"))) == "discarded"
    return Order(rows, fingerprint, discarded, reasons)


def _scope(rows, project, canonical, rules):
    return [
        {**row, "项目/车型": canonical}
        for row in rows if rules.cell_text(row.get("项目/车型")) == project
    ]


def _group(rows, role, effective, rules, use_config_aliases):
    groups = {}
    for row in rows:
        serial = rules.cell_text(row.get("流水单号"))
        if serial:
            groups.setdefault(serial, []).append(row)
    return {serial: _order(items, role, effective, rules, use_config_aliases) for serial, items in groups.items()}


def _merge_day(files, projects, canonical, effective, rules, evidence, key, use_config_aliases):
    groups = {}
    numeric = 0
    for role in ROLES:
        rows = _scope(files[role][1], projects[role], canonical, rules)
        groups[role] = _group(rows, role, effective, rules, use_config_aliases)
        numeric += numeric_status_counts(rows)[0]
        evidence["inputFlowsBySource"][role] += len(groups[role])

    ibom, tdc = (groups[role] for role in ROLES)
    merged = []
    has_active = False
    for serial in dict.fromkeys([*ibom, *tdc]):
        left, right = ibom.get(serial), tdc.get(serial)
        orders = [order for order in (left, right) if order is not None]
        has_active |= any(not order.discarded for order in orders)
        reasons = set.union(*(order.reasons for order in orders))
        if left is not None and right is not None:
            evidence["overlapFlows"] += 1
            if not (left.discarded and right.discarded):
                a, b = left.fingerprint, right.fingerprint
                reasons.update(field for field in (a.keys() & b.keys()) - {"part_name"} if a[field] != b[field])
                if "" in a["parts"] or "" in b["parts"]:
                    reasons.add("parts")
                shared_parts = (a["parts"] & b["parts"]) - {""}
                if any(a["part_name"][part] != b["part_name"][part] for part in shared_parts):
                    reasons.add("part_name")
        chosen = None if reasons or all(order.discarded for order in orders) else left or right
        if reasons:
            evidence["conflictsByDay"][key] += 1
            evidence["reasonCounts"].update(reasons)
        if chosen is not None:
            merged.extend(chosen.rows)
        for role, order in (("ibom", left), ("tdc", right)):
            if order is not None and order is not chosen:
                evidence["droppedFlowsBySource"][role] += 1
    return merged, numeric, bool(ibom and tdc and has_active)


@dataclass
class OfflineInputs:
    source: object
    baseline: object
    effective: object
    evidence: dict
    blockers: list[str]


def load_inputs(input_file, baseline_file, day, baseline_day, project, *,
                tdc_input=None, tdc_baseline=None, tdc_project=None, workspace_relative=True,
                date_mismatch=False, config=None):
    is_dual = tdc_input is not None
    if not input_file or (not is_dual and (tdc_baseline is not None or tdc_project is not None)):
        raise invalid("binding_conflict")
    if is_dual and project is None:
        raise invalid("binding_conflict")
    if is_dual and (baseline_file is None) != (tdc_baseline is None):
        raise invalid("baseline_pair_required")
    if (baseline_file is None) != (baseline_day is None):
        raise invalid("baseline_pair_required")
    if baseline_day is not None and baseline_day >= day:
        raise invalid("invalid_baseline_date")
    if any(value is not None and sign_project_display(value) is None for value in (project, tdc_project)):
        raise Failure("blocked", "gate_unverified")

    current_slots = {"ibom": input_file, "tdc": tdc_input} if is_dual else {None: input_file}
    baseline_slots = {}
    if baseline_file is not None:
        baseline_slots = {"ibom": baseline_file, "tdc": tdc_baseline} if is_dual else {None: baseline_file}
    current, baseline = _read_slots(current_slots, baseline_slots, workspace_relative)
    variant = "dual" if is_dual else next(iter(current))
    if not is_dual and baseline and variant not in baseline:
        raise invalid("source_variant_mismatch")
    if date_mismatch:
        raise Failure("blocked", "dual_date_mismatch")
    projects = {role: ((tdc_project or project) if role == "tdc" else project) for role in current}

    input_manifest, input_digest = _manifest(day, current)
    baseline_manifest, baseline_digest = _manifest(baseline_day, baseline)
    service, rules = leaf("service"), leaf("rules")
    config = load_config() if config is None else config
    effective = config.effective
    evidence = {
        "sourceVariant": variant,
        "inputManifest": input_manifest, "inputSha256": input_digest,
        "baselineManifest": baseline_manifest, "baselineSha256": baseline_digest,
        "projectBinding": {"canonical": project, **{role: projects.get(role) for role in ROLES}},
        "dateEvidence": {
            "input": {role: "user_declared" for role in current},
            "baseline": {role: "user_declared" for role in baseline},
        },
        **config.config_meta,
    }
    blockers = []
    if is_dual:
        dual = {
            "inputFlowsBySource": dict.fromkeys(ROLES, 0), "overlapFlows": 0,
            "droppedFlowsBySource": dict.fromkeys(ROLES, 0), "conflictCount": 0,
            "conflictsByDay": {"current": 0, "baseline": 0}, "reasonCounts": Counter(),
        }
        use_config_aliases = evidence["settingsSource"] == "external_config"
        current_rows, numeric, in_scope = _merge_day(
            current, projects, project, effective, rules, dual, "current", use_config_aliases,
        )
        baseline_rows = []
        if baseline:
            baseline_rows, base_numeric, base_scope = _merge_day(
                baseline, projects, project, effective, rules, dual, "baseline", use_config_aliases,
            )
            numeric += base_numeric
            in_scope &= base_scope
        if not in_scope:
            raise Failure("blocked", "dual_scope_incomplete")
        dual["conflictCount"] = sum(dual["conflictsByDay"].values())
        if dual["conflictCount"]:
            blockers.append("dual_source_conflict")
        evidence["dualSource"] = dual
    else:
        current_rows = current[variant][1]
        baseline_rows = baseline[variant][1] if baseline else []
        numeric = 0
        if project is not None:
            numeric = numeric_status_counts(_scope(current_rows + baseline_rows, project, project, rules))[0]
    if numeric:
        blockers.append("status_code_unmapped")
    return OfflineInputs(
        service.SourceData(current_rows, None, day),
        service.SourceData(baseline_rows, None, baseline_day) if baseline_rows else None,
        effective, evidence, blockers,
    )


def valid_evidence(data, day):
    """Validate the input bindings of an r8 ledger before artifact rendering."""
    if not isinstance(data, dict) or data.get("sourceVariant") not in (*ROLES, "dual"):
        return False
    variant = data["sourceVariant"]
    roles = ROLES if variant == "dual" else (variant,)
    bindings, date_evidence = data.get("projectBinding"), data.get("dateEvidence")
    if (not isinstance(bindings, dict) or set(bindings) != {"canonical", *ROLES}
            or sign_project_display(bindings["canonical"]) is None
            or not isinstance(date_evidence, dict) or set(date_evidence) != {"input", "baseline"}):
        return False
    for role in ROLES:
        project = bindings[role]
        if role not in roles:
            if project is not None:
                return False
        elif role == "tdc" and variant == "dual":
            if sign_project_display(project) is None:
                return False
        elif project != bindings["canonical"]:
            return False
    if not valid_config_meta(data):
        return False
    if not isinstance(data.get("reviewDigest"), str) or not re.fullmatch(r"[0-9a-f]{64}", data["reviewDigest"]):
        return False
    for prefix in ("input", "baseline"):
        if not {prefix + "Manifest", prefix + "Sha256"} <= data.keys():
            return False
        manifest, digest = data.get(prefix + "Manifest"), data.get(prefix + "Sha256")
        declarations = date_evidence[prefix]
        if not isinstance(declarations, dict):
            return False
        if prefix == "baseline" and manifest is None and digest is None:
            if declarations:
                return False
            continue
        if set(declarations) != set(roles) or any(
            item not in ("user_declared", "host_attested") for item in declarations.values()
        ):
            return False
        if not isinstance(manifest, dict) or set(manifest) != {"version", "day", "files"}:
            return False
        if type(manifest["version"]) is not int or manifest["version"] != 1:
            return False
        try:
            stamp = date.fromisoformat(manifest["day"])
        except (TypeError, ValueError):
            return False
        if stamp.isoformat() != manifest["day"] or (stamp != day if prefix == "input" else stamp >= day):
            return False
        entries = manifest["files"]
        if not isinstance(entries, list) or len(entries) != len(roles):
            return False
        for role, entry in zip(roles, entries):
            if not isinstance(entry, dict) or set(entry) != {"role", "sha256"} or entry["role"] != role:
                return False
            if not isinstance(entry["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]):
                return False
        if digest != (canonical_sha256(manifest) if len(roles) == 2 else entries[0]["sha256"]):
            return False
    dual = data.get("dualSource")
    if variant == "dual":
        if not isinstance(dual, dict) or type(dual.get("conflictCount")) is not int or dual["conflictCount"] != 0:
            return False
        if dual.get("conflictsByDay") != {"current": 0, "baseline": 0} or dual.get("reasonCounts") != {}:
            return False
    elif dual is not None:
        return False
    return True
