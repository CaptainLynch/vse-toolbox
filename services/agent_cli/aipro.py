"""Embedded AI-pro runtime entry point for deterministic VSE reports and workpackages."""

from __future__ import annotations

import base64
import hashlib
import heapq
import hmac
import io
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping, Sequence

from core.time_rules import now_utc, to_beijing

from . import aipro_dual, aipro_settings
from .artifacts import FILES, Output, _rename, protect_data_root, validate_output
from .charts import (
    COLORS,
    HEX,
    WIDTH,
    _groups,
    _mail_report,
    layout,
    png_with_legend,
    sign_svg,
)
from .contract import (
    BUDGETS,
    COMMANDS,
    EXIT,
    FORM_KEYS,
    OVERDUE,
    PART_NUMBER,
    Failure,
    _date,
    _text,
    _timestamp,
    command_hint,
    display,
    encode_response,
    error_result,
    identifier,
    invalid,
    part_label,
    parse_request,
    result,
    serial_identifier,
    sign_project_display,
    sign_project_text,
    take,
)
from .db_read import FORM_TABLES, LONG_CYCLE_CONCLUSION_TABLE, db_error, json_value, read_snapshot
from .forms import execute as forms_execute
from .overview import execute as overview_execute
from .paths import (
    check_local,
    check_path,
    hold_directories,
    read_file,
    relative_parts,
    resolve_data_source,
    workspace,
)
from .sign_daily import (
    REPORTS,
    THRESHOLDS,
    _flows,
    _gate,
    build_full_owner_groups,
    txt_source_from_bytes,
    compose_offline,
    project_sign_report,
    read_report,
)
from .sign_fixture import MemoryBaseline, fixture
from .sign_modules import check_archive_producer, leaf

IDC_INPUT_ERROR = "IDC_INPUT_ERROR: "
AIPRO_SCHEMA_NAME = "agent_cli_aipro_v1.schema.json"
_DAY_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIR_STEM_RE = re.compile(r"^tir_[A-Za-z0-9-]{1,24}_\d{8}-\d{8}_[0-9a-f]{8}\.json$")
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_TIR_MAX_DAY_DIRS = 60
_TIR_MAX_RUN_FILES = 500
_TIR_MAX_SCAN_BYTES = 16 * 1024 * 1024
_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyh.ttf",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)
_EXTRA_FILES = {
    "external-png": ("external.png", "image/png"),
    "sections-png": ("sections.png", "image/png"),
    "approval-png": ("approval.png", "image/png"),
    "risk-png": ("risk.png", "image/png"),
    "section-png": ("section.png", "image/png"),
    "ncr-cost-png": ("ncr-cost.png", "image/png"),
    "summary-md": ("3D单签署进展汇总.md", "text/markdown"),
    "remind-txt": ("remind.txt", "text/plain"),
}
_AIPRO_COMMANDS = {
    **COMMANDS,
    "help": "help [sign-daily|project-overview|deliverable-forms|tir-report]",
    "sign-daily.show": (
        "sign-daily show --project MODEL --business-date DATE "
        "[--fixture | (--input-txt RELTXT | --input-file RELFILE) "
        "[(--baseline-txt RELTXT | --baseline-file RELFILE) --baseline-date DATE] "
        "[--conclusions-file RELJSON]] "
        "[--limit N] [--charts] [--eml] [--rich-png|--no-rich-png] "
        "[--summary-md] [--remind [--remind-limit N]] [--out-dir RELDIR] "
        "[--response-schema 1.0|2.0] [--tdc-input-file RELFILE [--tdc-baseline-file RELFILE] [--tdc-project MODEL]]"
    ),
    "sign-daily.inspect": (
        "sign-daily inspect --business-date DATE --input-file RELFILE "
        "[--baseline-file RELFILE --baseline-date DATE] "
        "[--project MODEL | --project-filter TEXT] "
        "[--review-offset N [--review-digest SHA256]] "
        "[--data-root DIR | --workspace-project ID] "
        "[--response-schema 1.0|2.0] [--tdc-input-file RELFILE [--tdc-baseline-file RELFILE] [--tdc-project MODEL]]"
    ),
    "tir-report.show": "tir-report show [--project MODEL] [--business-date DATE]",
}
_NON_RETRYABLE_WP_STATUSES = frozenset({"invalid_request", "no_snapshot", "not_found", "blocked"})
_SIGN_PAYLOAD_FIELDS_R6 = frozenset({
    "schemaVersion", "stage", "role", "runId", "source", "remindLimitChars",
    "thresholds", "summaryCounts", "urgentItems", "data", "meta",
})
_SIGN_PAYLOAD_FIELDS_R7 = _SIGN_PAYLOAD_FIELDS_R6 | {"fullOwnerGroups"}
_OWNER_GROUP_KEYS = frozenset({"owner", "area", "flowCount", "total", "returned", "items"})
_OWNER_ITEM_KEYS = frozenset({"serial", "stage", "days", "addSign", "returned", "external"})
_BASELINE_REJECTED_NOTE = "指定基线未覆盖本项目，本次仅展示当日数据。"
_LEGACY_PARTIAL_LEDGER_NOTE = "历史台账仅含部分责任人，请重新抽取生成完整清单。"
_SUMMARY_MD_MAX_BYTES = 2 * 1024 * 1024


def _canonical_sha256(obj: Any) -> str:
    return aipro_settings.canonical_sha256(obj)


# ── Pillow 高清中文图渲染（缺失依赖或字体时返回 None 回退点阵） ──────────


def _cjk_font_paths():
    env_font = os.environ.get("IDC_AI_CJK_FONT", "").strip()
    candidates = (env_font, *_FONT_CANDIDATES) if env_font else _FONT_CANDIDATES
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            yield candidate


def _find_cjk_font_path() -> str | None:
    return next(_cjk_font_paths(), None)


def _pil_resampling(ImageModule: Any) -> int:
    resampling = getattr(ImageModule, "Resampling", None)
    if resampling is not None and hasattr(resampling, "LANCZOS"):
        return int(resampling.LANCZOS)
    return int(getattr(ImageModule, "LANCZOS", 1))


def _load_cjk_chart_font(image_font, size):
    # A loadable Western font may return the same missing-glyph box for every
    # Chinese character. Require distinct glyphs for the empty-chart label.
    for font_path in _cjk_font_paths():
        try:
            font = image_font.truetype(font_path, size)
            missing = bytes(font.getmask("\U0010ffff"))
            glyphs = {bytes(font.getmask(char)) for char in "本阶段无未签"}
            if len(glyphs) == 6 and missing not in glyphs and all(any(mask) for mask in glyphs):
                return font
        except OSError:
            continue
    return None


def render_rich_png(title: str, model: Any) -> bytes | None:
    """使用托管 Pillow + 系统 CJK 字体按 Layout 几何绘制高清抗锯齿 PNG。"""
    if WIDTH * model.height > BUDGETS["chartPixels"]:
        raise Failure("blocked", "artifact_budget_exceeded")
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    scale = 2
    font_reg = _load_cjk_chart_font(ImageFont, 12 * scale)
    if font_reg is None:
        return None

    img = Image.new("RGB", (WIDTH * scale, model.height * scale), "#ffffff")
    draw = ImageDraw.Draw(img)

    if not model.bars:
        draw.text((32 * scale, 38 * scale), "本阶段无未签", fill="#30323a", font=font_reg, anchor="ls")
    else:
        for x, y, label, stats in model.captions:
            draw.text((x * scale, y * scale), str(label), fill="#30323a", font=font_reg, anchor="ls")
            draw.text((x * scale, (y + 15) * scale), str(stats), fill="#30323a", font=font_reg, anchor="ls")
        for value, y in model.grid:
            gy = int(round(y * scale))
            draw.line([(32 * scale, gy), ((WIDTH - 12) * scale, gy)], fill="#e5e6eb", width=scale)
            draw.text((28 * scale, (y + 3) * scale), str(value), fill="#30323a", font=font_reg, anchor="rs")
        for bar in model.bars:
            x0 = bar.x * scale
            y0 = bar.y * scale
            x1 = (bar.x + bar.width) * scale
            y1 = (bar.y + bar.height) * scale
            if x1 > x0 and y1 > y0:
                draw.rectangle([x0, y0, x1, y1], fill=bar.color)
            center = (bar.x + bar.width / 2) * scale
            draw.text((center, (bar.y - 4) * scale), str(bar.count), fill="#30323a", font=font_reg, anchor="ms")
            for idx, ch in enumerate(str(bar.label)[:14]):
                cy = (bar.y + bar.height + 13 * (idx + 1)) * scale
                draw.text((center, cy), ch, fill="#30323a", font=font_reg, anchor="ms")

    out_img = img.resize((WIDTH, model.height), resample=_pil_resampling(Image))
    buf = io.BytesIO()
    out_img.save(buf, format="PNG", optimize=True)
    raw = buf.getvalue()
    if len(raw) > BUDGETS["chartBytes"]:
        raise Failure("blocked", "artifact_budget_exceeded")
    return raw


def _render_sign_png(title, model, required):
    try:
        rich = render_rich_png(title, model)
        if required and rich is not None:
            from PIL import Image

            with Image.open(io.BytesIO(rich), formats=["PNG"]) as image:
                if image.size != (WIDTH, model.height):
                    raise ValueError("invalid chart dimensions")
                image.verify()
    except Failure as exc:
        if exc.code == "artifact_budget_exceeded" or not required:
            raise
        raise Failure("blocked", "rich_png_unavailable") from None
    except Exception:
        if not required:
            raise
        raise Failure("blocked", "rich_png_unavailable") from None
    if required and rich is None:
        raise Failure("blocked", "rich_png_unavailable")
    return rich


def render_distribution_png(kind: str, groups: Sequence[tuple[str, Sequence[tuple[str, Any]]]]) -> bytes | None:
    """为风险/科室/NCR费用分布图渲染高清中文 PNG；缺失 Pillow/字体返回 None。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    font_path = _find_cjk_font_path()
    if not font_path:
        return None
    y = 25
    for _unit, rows in groups:
        y += 8 + 22 * len(rows) + 20
    if WIDTH * y > BUDGETS["chartPixels"]:
        raise Failure("blocked", "artifact_budget_exceeded")
    scale = 2
    try:
        font_reg = ImageFont.truetype(font_path, 12 * scale)
        font_bold = ImageFont.truetype(font_path, 12 * scale)
    except OSError:
        return None
    img = Image.new("RGB", (WIDTH * scale, y * scale), "#ffffff")
    draw = ImageDraw.Draw(img)
    cy = 25
    for unit, rows in groups:
        maximum = max((abs(v) for _, v in rows if v is not None), default=1) or 1
        signed = any(v is not None and v < 0 for _, v in rows)
        origin, width = (475, 190) if signed else (285, 380)
        draw.text((18 * scale, cy * scale), str(unit), fill="#30323a", font=font_bold, anchor="ls")
        cy += 8
        draw.line([(origin * scale, cy * scale), (origin * scale, (cy + 22 * len(rows)) * scale)],
                  fill="#646a73", width=scale)
        for label, value in rows:
            cy += 22
            draw.text((18 * scale, (cy - 5) * scale), display(label, 30) or "—",
                      fill="#30323a", font=font_reg, anchor="ls")
            val_text = "无值" if value is None else f"{value:g}"
            draw.text((670 * scale, (cy - 5) * scale), val_text, fill="#30323a", font=font_reg, anchor="ls")
            if value is not None:
                extent = value / maximum * width
                rx0 = (origin + min(extent, 0)) * scale
                rx1 = (origin + min(extent, 0) + abs(extent)) * scale
                if rx1 > rx0:
                    draw.rectangle([rx0, (cy - 16) * scale, rx1, (cy - 2) * scale], fill="#3370ff")
        cy += 20
    out_img = img.resize((WIDTH, y), resample=_pil_resampling(Image))
    buf = io.BytesIO()
    out_img.save(buf, format="PNG", optimize=True)
    raw = buf.getvalue()
    if len(raw) > BUDGETS["chartBytes"]:
        raise Failure("blocked", "artifact_budget_exceeded")
    return raw


# ── 离线文件（.txt / 明文 .xlsx）加载 ────────────────────────


def _verify_input_path(raw_path: str, *, workspace_relative: bool) -> tuple[Path, bytes]:
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise invalid("input_unavailable")
    if workspace_relative:
        parts = relative_parts(raw_path)
        suffix = Path(parts[-1]).suffix.lower()
        if suffix not in (".txt", ".xlsx"):
            raise invalid("invalid_input")
        path = workspace().joinpath(*parts)
    else:
        path = check_local(Path(raw_path))
        suffix = path.suffix.lower()
        if suffix not in (".txt", ".xlsx"):
            raise invalid("invalid_input")
    try:
        raw = read_file(path, BUDGETS["txtBytes"])
    except OSError:
        raise invalid("input_unavailable") from None
    return path, raw


def load_offline_source_with_digest(
    raw_path: str,
    day: date,
    *,
    workspace_relative: bool = True,
) -> tuple[Any, str, str]:
    path, raw = _verify_input_path(raw_path, workspace_relative=workspace_relative)
    digest = hashlib.sha256(raw).hexdigest()
    suffix = path.suffix.lower()
    if suffix == ".txt":
        source = txt_source_from_bytes(raw, day)
    else:
        importer = leaf("importer")
        try:
            source = importer.source_from_bytes(raw, day, name="input.xlsx")
        except importer.ManualImportError as exc:
            if exc.code == "E_TOO_MANY_ROWS":
                raise Failure("blocked", "input_budget_exceeded") from None
            if exc.code == "E_ENCRYPTED_WORKBOOK":
                raise Failure("blocked", "protected_workbook") from None
            raise Failure("invalid_request", "invalid_workbook") from None
        if len(source.records) > BUDGETS["txtRows"]:
            raise Failure("blocked", "input_budget_exceeded")
    rules = leaf("rules")
    is_ibom = any(row.get(rules.SOURCE_KEY) == rules.SOURCE_IBOM for row in source.records)
    variant = rules.SOURCE_IBOM if is_ibom else rules.SOURCE_TDC
    return source, digest, variant


def load_offline_source(
    raw_path: str,
    day: date,
    *,
    workspace_relative: bool = True,
):
    return load_offline_source_with_digest(raw_path, day, workspace_relative=workspace_relative)[0]


# ── Phase 2：离线只读预检（sign-daily inspect）与长周期人工确认闭环 ──────

HUMAN_RECEIPT_ENV = "IDC_AI_HUMAN_RECEIPT_KEY"
_CONCLUSIONS_MAX_BYTES = 512 * 1024
_CONCLUSIONS_MAX_AGE_DAYS = 30
_CONCLUSIONS_MAX_FUTURE_SECONDS = 300
_CONCLUSIONS_ALLOWED_FIELDS = frozenset({
    "schemaVersion", "kind", "confirmedByHuman", "confirmedAt", "source",
    "project", "businessDate", "baselineDate", "inputSha256", "baselineSha256",
    "seedVersion", "rulesDigest", "reviewDigest", "decisions", "receiptSignature",
})
_CONCLUSIONS_REQUIRED_FIELDS = _CONCLUSIONS_ALLOWED_FIELDS - {"receiptSignature"}


def _rules_digest(effective: Any) -> str:
    rules_payload = [
        {
            "ruleId": rule.rule_id,
            "coreGroups": [list(group) for group in rule.core_groups],
            "excludes": list(rule.excludes),
        }
        for rule in sorted(effective.rules, key=lambda item: item.rule_id)
    ]
    vocab = effective.vocab
    vocab_payload = {
        "orientation": vocab.orientation,
        "suffixes": list(vocab.suffixes),
        "globalExcludes": list(vocab.global_excludes),
        "synonyms": {k: list(v) for k, v in sorted(vocab.synonyms.items())},
    }
    return _canonical_sha256({"rules": rules_payload, "vocab": vocab_payload})


def _candidate_id(project: str, key: str) -> str:
    digest = hashlib.sha256(f"{project}\0{key}".encode("utf-8")).hexdigest()[:16]
    return f"lc_{digest}"


def _selection_id(input_sha256: str, project: str) -> str:
    digest = hashlib.sha256(f"{input_sha256}\0{project}".encode("utf-8")).hexdigest()[:16]
    return f"proj_{digest}"


def _review_digest(
    *,
    input_sha256: str,
    baseline_sha256: str | None,
    project: str,
    business_date: date,
    baseline_date: date | None,
    seed_version: str | None,
    rules_digest: str,
    candidate_keys: Sequence[str],
    evidence: Mapping[str, Any] | None = None,
    config_digest: str | None = None,
) -> str:
    if evidence is not None:
        return aipro_dual.review_digest(evidence, business_date, baseline_date, candidate_keys, config_digest)
    return _canonical_sha256({
        "inputSha256": input_sha256,
        "baselineSha256": baseline_sha256,
        "project": project,
        "businessDate": business_date.isoformat(),
        "baselineDate": baseline_date.isoformat() if baseline_date else None,
        "seedVersion": seed_version,
        "rulesDigest": rules_digest,
        "candidateKeys": sorted(set(candidate_keys)),
    })


def _read_desktop_conclusions_readonly(root: Any, project: str) -> dict[str, bool]:
    source = resolve_data_source(root)
    table = LONG_CYCLE_CONCLUSION_TABLE

    def _query(tx):
        conclusions: dict[str, bool] = {}
        if not tx.has_table(table):
            return conclusions
        for row in tx.select(table, ("part_key", "include"), where="project = ?", params=(project,)):
            include = row["include"]
            if type(include) is not int or include not in (0, 1):
                raise db_error("evidence_incomplete")
            if row.get("part_key"):
                conclusions[str(row["part_key"])] = include == 1
        return conclusions

    return read_snapshot(source, (table,), _query)


def _inspect_project_gates(
    source: Any,
    baseline: Any,
    project: str,
    day: date,
    baseline_date: date | None,
    effective: Any,
) -> tuple[list[dict[str, Any]], bool, int, dict[str, Any]]:
    service, rules = leaf("service"), leaf("rules")
    matching_base = baseline
    if matching_base is not None and not any(
        rules.cell_text(row.get("项目/车型")) == project for row in matching_base.records
    ):
        matching_base = None
    store = MemoryBaseline(project, matching_base)
    try:
        raw = service.compose(
            store, source, service.Scope([project], []), region="人工导入",
            effective=effective, save_snapshot=False, today=day,
            status_gate_enabled=True, baseline_date=baseline_date,
        )
    except LookupError:
        raise Failure("no_snapshot", "scope_absent") from None

    review_raw = list((raw.get("longCycle") or {}).get("review") or [])
    status_blocked = bool((raw.get("statusGate") or {}).get("blocked"))
    signer_conflicts = len(raw.get("signerConflicts") or [])
    total = (raw.get("summary") or {}).get("total") or {}
    counts = raw.get("sourceCounts") or {rules.SOURCE_TDC: 0, rules.SOURCE_IBOM: 0}
    preview = {
        "flows": int(total.get("flows") or 0),
        "parts": int(total.get("parts") or 0),
        "sourceCounts": {
            "tdc": int(counts.get("tdc") or 0),
            "ibom": int(counts.get("ibom") or 0),
        },
    }
    return review_raw, status_blocked, signer_conflicts, preview


def _verify_conclusions_file(
    raw_path: str,
    *,
    workspace_relative: bool,
    project: str,
    business_date: date,
    baseline_date: date | None,
    input_sha256: str,
    baseline_sha256: str | None,
    seed_version: str | None,
    rules_digest: str,
    pending_review: Sequence[Mapping[str, Any]],
    evidence: Mapping[str, Any] | None = None,
    config_digest: str | None = None,
) -> dict[str, bool]:
    """严格校验人工长周期确认文件：绑定文件、基线、项目、日期、规则与候选集；缺项/多出/重复/篡改一律阻断。"""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise Failure("blocked", "conclusions_unverified")
    try:
        if workspace_relative:
            parts = relative_parts(raw_path)
            if Path(parts[-1]).suffix.lower() != ".json":
                raise Failure("blocked", "conclusions_unverified")
            path = workspace().joinpath(*parts)
        else:
            path = check_local(Path(raw_path))
            if path.suffix.lower() != ".json":
                raise Failure("blocked", "conclusions_unverified")
        raw_bytes = read_file(path, _CONCLUSIONS_MAX_BYTES)
        doc = json.loads(
            raw_bytes.decode("utf-8-sig"), object_pairs_hook=_unique_json_object, parse_constant=_reject_json_constant,
        )
    except (OSError, UnicodeError, ValueError, Failure):
        raise Failure("blocked", "conclusions_unverified") from None

    if not isinstance(doc, dict):
        raise Failure("blocked", "conclusions_unverified")
    keys = set(doc.keys())
    fields_v2 = {"projectBinding", "rosterDigest"} if evidence is not None else set()
    if not (_CONCLUSIONS_REQUIRED_FIELDS | fields_v2) <= keys <= (_CONCLUSIONS_ALLOWED_FIELDS | fields_v2):
        raise Failure("blocked", "conclusions_unverified")
    version = "2.0" if evidence is not None else "1.0"
    if doc.get("schemaVersion") != version or doc.get("kind") != "sign_daily_long_cycle_conclusions":
        raise Failure("blocked", "conclusions_unverified")
    if evidence is not None and any(doc[key] != evidence[key] for key in fields_v2):
        raise Failure("blocked", "conclusions_unverified")
    if doc.get("confirmedByHuman") is not True:
        raise Failure("blocked", "conclusions_unverified")
    if doc.get("source") not in ("human_confirm", "desktop_vse_reused"):
        raise Failure("blocked", "conclusions_unverified")

    confirmed_raw = doc.get("confirmedAt")
    if not isinstance(confirmed_raw, str):
        raise Failure("blocked", "conclusions_unverified")
    try:
        confirmed_at = _timestamp(confirmed_raw)
    except Failure:
        raise Failure("blocked", "conclusions_unverified") from None
    now = now_utc()
    if confirmed_at > now + timedelta(seconds=_CONCLUSIONS_MAX_FUTURE_SECONDS):
        raise Failure("blocked", "conclusions_unverified")
    if confirmed_at < now - timedelta(days=_CONCLUSIONS_MAX_AGE_DAYS):
        raise Failure("blocked", "conclusions_unverified")

    expected_bdate = business_date.isoformat()
    expected_base_date = baseline_date.isoformat() if baseline_date else None
    pending_keys = [str(item.get("normalized") or "") for item in pending_review]
    expected_review_digest = _review_digest(
        input_sha256=input_sha256,
        baseline_sha256=baseline_sha256,
        project=project,
        business_date=business_date,
        baseline_date=baseline_date,
        seed_version=seed_version,
        rules_digest=rules_digest,
        candidate_keys=pending_keys,
        evidence=evidence,
        config_digest=config_digest,
    )
    if (
        doc.get("project") != project
        or doc.get("businessDate") != expected_bdate
        or doc.get("baselineDate") != expected_base_date
        or doc.get("inputSha256") != input_sha256
        or doc.get("baselineSha256") != baseline_sha256
        or doc.get("seedVersion") != seed_version
        or doc.get("rulesDigest") != rules_digest
        or doc.get("reviewDigest") != expected_review_digest
    ):
        raise Failure("blocked", "conclusions_unverified")

    receipt_key = os.environ.get(HUMAN_RECEIPT_ENV, "").strip()
    sig = doc.get("receiptSignature")
    if sig is not None and (not isinstance(sig, str) or not _SHA256_RE.fullmatch(sig)):
        raise Failure("blocked", "conclusions_unverified")
    if receipt_key:
        if not isinstance(sig, str):
            raise Failure("blocked", "conclusions_unverified")
        payload_without_sig = {k: v for k, v in doc.items() if k != "receiptSignature"}
        try:
            canonical = json.dumps(
                payload_without_sig, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")
        except (UnicodeError, ValueError):
            raise Failure("blocked", "conclusions_unverified") from None
        expected_sig = hmac.new(receipt_key.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig.lower(), expected_sig):
            raise Failure("blocked", "conclusions_unverified")

    raw_decisions = doc.get("decisions")
    if not isinstance(raw_decisions, list):
        raise Failure("blocked", "conclusions_unverified")
    expected_key_set = set(pending_keys)
    verified_map: dict[str, bool] = {}
    for entry in raw_decisions:
        if not isinstance(entry, dict) or set(entry.keys()) != {"candidateId", "key", "include"}:
            raise Failure("blocked", "conclusions_unverified")
        key = entry["key"]
        cid = entry["candidateId"]
        inc = entry["include"]
        if not isinstance(key, str) or not key or key in verified_map:
            raise Failure("blocked", "conclusions_unverified")
        if type(inc) is not bool:
            raise Failure("blocked", "conclusions_unverified")
        if key not in expected_key_set or cid != _candidate_id(project, key):
            raise Failure("blocked", "conclusions_unverified")
        verified_map[key] = inc
    if set(verified_map.keys()) != expected_key_set:
        raise Failure("blocked", "conclusions_unverified")
    return verified_map


def _unique_json_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON member")
    return obj


def _reject_json_constant(_value):
    raise ValueError("nonfinite JSON number")


# ── Markdown 汇总与弹窗提醒文本（去重人数、紧急优先、AI 严格清洗） ───────


def _one_line(text: Any, limit: int = 80) -> str:
    cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(1, limit - 1)].rstrip() + "…"


def _clean_ai_text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    flat = re.sub(r"\s+", " ", value).strip()
    if not flat:
        return None
    redacted = display(flat, limit)
    if not redacted or "[已遮蔽]" in redacted or "[REDACTED" in redacted.upper():
        return None
    return _one_line(redacted, limit)


def _sanitize_nudge_plan(
    raw_plan: Any,
    data: Mapping[str, Any],
    *,
    owner_groups: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """严格白名单清洗 AI 催办口径：只保留匹配确定性台账且无敏感信息的字段。"""
    if not isinstance(raw_plan, Mapping):
        return None, False

    owners_data = list(owner_groups) if owner_groups is not None else (data.get("ownerGroups") or [])
    valid_owners = {str(g.get("owner") or "") for g in owners_data if g.get("owner")}
    valid_pairs = {
        (str(g.get("owner") or ""), str(it.get("serial") or ""))
        for g in owners_data
        for it in (g.get("items") or [])
        if g.get("owner") and it.get("serial")
    }

    overall = _clean_ai_text(raw_plan.get("overall"), 80)
    clean_owners: list[dict[str, Any]] = []
    seen_owners: set[str] = set()
    raw_owners = raw_plan.get("owners")
    if isinstance(raw_owners, list):
        for entry in raw_owners[:100]:
            if not isinstance(entry, Mapping):
                continue
            owner = str(entry.get("owner") or "").strip()
            if not owner or owner not in valid_owners or owner in seen_owners:
                continue
            seen_owners.add(owner)
            pri = entry.get("priority")
            pri_clean = pri if pri in ("P0", "P1", "P2") else None
            o_nudge = _clean_ai_text(entry.get("nudge"), 60)
            clean_items: list[dict[str, str]] = []
            seen_serials: set[str] = set()
            raw_items = entry.get("items")
            if isinstance(raw_items, list):
                for item in raw_items[:50]:
                    if not isinstance(item, Mapping):
                        continue
                    serial = serial_identifier(item.get("serial"))
                    if serial is None:
                        continue
                    if (owner, serial) not in valid_pairs or serial in seen_serials:
                        continue
                    i_nudge = _clean_ai_text(item.get("nudge"), 45)
                    if i_nudge:
                        seen_serials.add(serial)
                        clean_items.append({"serial": serial, "nudge": i_nudge})
            if pri_clean or o_nudge or clean_items:
                clean_owners.append({
                    "owner": owner,
                    "priority": pri_clean,
                    "nudge": o_nudge,
                    "items": clean_items,
                })

    def _clean_list(key: str, max_items: int, max_len: int) -> list[str]:
        raw_list = raw_plan.get(key)
        if not isinstance(raw_list, list):
            return []
        out: list[str] = []
        for elem in raw_list[: max_items * 2]:
            txt = _clean_ai_text(elem, max_len)
            if txt:
                out.append(txt)
                if len(out) >= max_items:
                    break
        return out

    today_focus = _clean_list("today_focus", 6, 100)
    risks = _clean_list("risks", 6, 100)
    if not (overall or clean_owners or today_focus or risks):
        return None, False
    return {
        "overall": overall,
        "owners": clean_owners,
        "today_focus": today_focus,
        "risks": risks,
    }, True


def _compute_summary_counts(
    data: Mapping[str, Any],
    meta: Mapping[str, Any] | None = None,
    raw: Mapping[str, Any] | None = None,
) -> dict[str, int]:
    owners = data.get("ownerGroups") or []
    overdue = data.get("overdueItems") or []
    lists = (meta or {}).get("lists") if isinstance(meta, Mapping) else {}
    if not isinstance(lists, Mapping):
        lists = {}
    og_meta = lists.get("ownerGroups") if isinstance(lists.get("ownerGroups"), Mapping) else {}
    oi_meta = lists.get("ownerItems") if isinstance(lists.get("ownerItems"), Mapping) else {}
    ov_meta = lists.get("overdueItems") if isinstance(lists.get("overdueItems"), Mapping) else {}

    distinct_returned = len({str(g.get("owner") or "") for g in owners if g.get("owner")})
    if isinstance(raw, Mapping) and isinstance(raw.get("flows"), list):
        distinct_total = len({
            identifier(person.get("name"))
            for row in raw["flows"]
            if isinstance(row, Mapping)
            for person in (row.get("todo") or [])
            if isinstance(person, Mapping) and identifier(person.get("name"))
        })
    else:
        distinct_total = distinct_returned

    groups_returned = len(owners)
    groups_total = int(og_meta.get("total")) if isinstance(og_meta.get("total"), int) else groups_returned
    items_returned = sum(int(g.get("returned") or len(g.get("items") or [])) for g in owners)
    items_total = (
        int(oi_meta.get("total"))
        if isinstance(oi_meta.get("total"), int)
        else sum(int(g.get("total") or len(g.get("items") or [])) for g in owners)
    )
    overdue_returned = len(overdue)
    overdue_total = int(ov_meta.get("total")) if isinstance(ov_meta.get("total"), int) else overdue_returned

    return {
        "ownerGroupsTotal": max(groups_total, groups_returned),
        "ownerGroupsReturned": groups_returned,
        "distinctOwnersTotal": max(distinct_total, distinct_returned),
        "distinctOwnersReturned": distinct_returned,
        "ownerItemsTotal": max(items_total, items_returned),
        "ownerItemsReturned": items_returned,
        "overdueTotal": max(overdue_total, overdue_returned),
        "overdueReturned": overdue_returned,
    }


def _nudge_lookup(
    nudge_plan: Mapping[str, Any] | None,
) -> tuple[dict[tuple[str, str], Mapping[str, Any]], dict[str, Mapping[str, Any]]]:
    by_pair: dict[tuple[str, str], Mapping[str, Any]] = {}
    by_owner: dict[str, Mapping[str, Any]] = {}
    if not isinstance(nudge_plan, Mapping):
        return by_pair, by_owner
    for entry in nudge_plan.get("owners") or []:
        if not isinstance(entry, Mapping):
            continue
        owner = str(entry.get("owner") or "").strip()
        if owner and owner not in by_owner:
            by_owner[owner] = entry
        for item in entry.get("items") or []:
            if not isinstance(item, Mapping):
                continue
            serial = str(item.get("serial") or "").strip()
            if owner and serial:
                by_pair[(owner, serial)] = item
    return by_pair, by_owner


def _format_rate(value: Any) -> str:
    return f"{value}%" if value is not None else "—"


def _markdown_config_line(provenance):
    if not aipro_settings.valid_config_meta(provenance):
        return None
    mode_label = {"seed": "内置种子", "overlay": "内置种子 + 本地覆盖", "replace": "本地全量替换"}
    roster, rules = provenance["rosterMode"], provenance["rulesMode"]
    labels = " / ".join(dict.fromkeys((mode_label[roster], mode_label[rules])))
    version = provenance["seedVersion"] or ""
    seed = version if re.fullmatch(r"[A-Za-z0-9._-]{1,80}", version) else "—"
    return (
        f"- 配置来源：{labels}｜种子版本：{seed}｜花名册模式：{roster}｜规则模式：{rules}"
        f"｜规则摘要：{provenance['rulesDigest'][:12]}｜花名册摘要：{provenance['rosterDigest'][:12]}"
    )


def render_sign_markdown(
    data: Mapping[str, Any],
    nudge_plan: Mapping[str, Any] | None = None,
    *,
    meta: Mapping[str, Any] | None = None,
    counts: Mapping[str, int] | None = None,
    full_owner_groups: Sequence[Mapping[str, Any]] | None = None,
    partial_ledger_note: bool = False,
) -> str:
    owners = list(full_owner_groups) if full_owner_groups is not None else list(data.get("ownerGroups") or [])
    clean_plan, _ = _sanitize_nudge_plan(nudge_plan, data, owner_groups=owners)
    stats = dict(counts) if isinstance(counts, Mapping) else _compute_summary_counts(data, meta)
    project = sign_project_display(data.get("project")) or "—"
    project = re.sub(r"([\\`*_{}\[\]<>~!&|#$])", r"\\\1", project)
    project = project.replace("\u2028", " ").replace("\u2029", " ")
    bdate = data.get("businessDate") or "—"
    ddate = data.get("dataDate") or "—"
    prov = data.get("provenance") or {}
    scope = data.get("scope") or {}
    depts = "、".join(scope.get("departments") or []) or "全科室"
    if scope.get("watchlistOnly"):
        depts += "（关注清单）"
    src_label = {
        "synthetic": "合成演示", "release_seed": "离线导入", "external_config": "离线导入", "stored_report": "定时归档",
    }.get(
        str(prov.get("settingsSource") or ""), "未知",
    )
    total = (data.get("summary") or {}).get("total") or {}
    long_c = (data.get("summary") or {}).get("longCycle") or {}
    total_flows = total.get("flows") if type(total.get("flows")) is int else None
    source_counts = prov.get("sourceCounts")
    source_detail = "来源未记录"
    if isinstance(source_counts, Mapping):
        tdc_cnt = source_counts.get("tdc")
        ibom_cnt = source_counts.get("ibom")
        if type(tdc_cnt) is int and type(ibom_cnt) is int and tdc_cnt >= 0 and ibom_cnt >= 0:
            if total_flows is not None and tdc_cnt + ibom_cnt != total_flows:
                source_detail = "来源未核实"
            elif ibom_cnt > 0 and tdc_cnt == 0:
                source_detail = f"单源 iBOM（{ibom_cnt} 份，签署人数按角色列及加签人次统计）"
            elif tdc_cnt > 0 and ibom_cnt == 0:
                source_detail = f"单源 TDC（{tdc_cnt} 份）"
            elif tdc_cnt > 0 and ibom_cnt > 0:
                source_detail = f"TDC {tdc_cnt} 份 + iBOM {ibom_cnt} 份（iBOM 按角色列及加签人次统计）"
            else:
                source_detail = "无有效单据"
        else:
            source_detail = "来源未核实"

    scope_line = f"- 来源与范围：{src_label}｜数据日期：{ddate}｜范围：{depts}｜数据来源：{source_detail}"
    lines = [
        f"# 3D单签署进展汇总（{project} · {bdate}）",
        "",
    ]
    config_line = _markdown_config_line(prov)
    if config_line is not None:
        lines.append(config_line)
    lines.append(scope_line)
    if prov.get("baselineRejected") is True:
        lines.append(f"- 注意：{_BASELINE_REJECTED_NOTE}")
    lines.extend([
        f"- 全部流程：**{total.get('flows', 0)}** 份 / **{total.get('parts', 0)}** 件，"
        f"已完成 {total.get('complete', 0)} 份，总签署率 {_format_rate(total.get('totalRate'))}，"
        f"会签签单率 {_format_rate(total.get('countersignRate'))}，T2 发布率 {_format_rate(total.get('t2Rate'))}",
        f"- 长周期件：**{long_c.get('flows', 0)}** 份 / **{long_c.get('parts', 0)}** 件，"
        f"已完成 {long_c.get('complete', 0)} 份，总签署率 {_format_rate(long_c.get('totalRate'))}，"
        f"LLP T2 发布率 {_format_rate(long_c.get('t2Rate'))}",
    ])
    if data.get("stale"):
        lines.append("- 注意：本次归档数据已标记陈旧（stale=true），请先确认最新同步。")
    if clean_plan and clean_plan.get("overall"):
        lines.append(f"- 总体结论：{clean_plan['overall']}")

    prog = data.get("progress")
    if isinstance(prog, Mapping):
        lines.extend([
            "",
            f"## 每日进展（较 {prog.get('baseDate') or '—'}）",
            "",
            f"- 待签人次变化：{prog.get('remainingBefore', 0)} → {prog.get('remainingNow', 0)}"
            f"（变化 {prog.get('remainingChange', 0):+d}）；新签完 {prog.get('newlyCompletedCount', 0)} 份，"
            f"新增 {prog.get('newCount', 0)} 份，消失 {prog.get('removedCount', 0)} 份，倒退 {prog.get('regressCount', 0)} 份",
        ])

    overdue = data.get("overdueItems") or []
    ov_total = stats["overdueTotal"]
    if overdue:
        ov_head = (
            f"## 逾期在途（共 {ov_total} 份，展示前 {len(overdue)} 份）"
            if ov_total > len(overdue) else f"## 逾期在途（{len(overdue)} 份）"
        )
        lines.extend(["", ov_head, ""])
        for item in overdue:
            lines.append(f"- `{item.get('serial') or '—'}` ｜ 阶段：{item.get('stage') or '—'} ｜ 已申请 {item.get('days')} 天")

    regress = data.get("regressItems") or []
    if regress:
        lines.extend(["", f"## 签署倒退（{len(regress)} 份）", ""])
        for item in regress:
            lines.append(
                f"- `{item.get('serial') or '—'}` ｜ 待签 {item.get('remainingBefore')} → "
                f"{item.get('remainingNow')}（+{item.get('change')}）"
            )

    by_pair, by_owner = _nudge_lookup(clean_plan)
    if full_owner_groups is not None:
        d_total = len({str(g.get("owner") or "") for g in owners if g.get("owner")})
        g_total = len(owners)
    else:
        d_total = stats["distinctOwnersTotal"]
        g_total = stats["ownerGroupsTotal"]
    g_ret = len(owners)
    if g_total > g_ret:
        owner_head = f"## 待签责任人催办清单（共 {d_total} 人 / {g_total} 组，当前展示前 {g_ret} 组）"
    elif d_total != g_ret:
        owner_head = f"## 待签责任人催办清单（共 {d_total} 人 / {g_ret} 组）"
    else:
        owner_head = f"## 待签责任人催办清单（共 {d_total} 人）"
    lines.extend(["", owner_head, ""])
    if partial_ledger_note:
        lines.extend([f"- 注意：{_LEGACY_PARTIAL_LEDGER_NOTE}", ""])
    if not owners:
        lines.append("当前无在途待签责任人。")
    for group in owners:
        owner = str(group.get("owner") or "—")
        area = str(group.get("area") or "—")
        o_plan = by_owner.get(owner) or {}
        pri = f"[{o_plan['priority']}] " if o_plan.get("priority") in ("P0", "P1", "P2") else ""
        total_in_group = int(group.get("total") or 0)
        shown_in_group = len(group.get("items") or [])
        trunc_note = f"（展示前 {shown_in_group} 份）" if total_in_group > shown_in_group else ""
        lines.append(f"### {pri}{owner}（{area} · 待签 {total_in_group} 份{trunc_note}）")
        if o_plan.get("nudge"):
            lines.append(f"- 建议催办口径：{o_plan['nudge']}")
        for item in group.get("items") or []:
            serial = str(item.get("serial") or "—")
            tags = []
            if item.get("returned"):
                tags.append("退回")
            if item.get("addSign"):
                tags.append("加签")
            if item.get("external"):
                tags.append("外区")
            tag_text = f"（{'/'.join(tags)}）" if tags else ""
            days_txt = f"{item['days']}天" if item.get("days") is not None else "—"
            p_item = by_pair.get((owner, serial)) or {}
            nudge_txt = f" ｜ 口径：{p_item['nudge']}" if p_item.get("nudge") else ""
            lines.append(f"- `{serial}`{tag_text} ｜ {item.get('stage') or '—'} ｜ {days_txt}{nudge_txt}")
        lines.append("")

    if clean_plan:
        for title_sec, key in (("今天聚焦", "today_focus"), ("跨科室风险", "risks")):
            vals = clean_plan.get(key) or []
            if vals:
                lines.extend([f"## {title_sec}", ""])
                for val in vals[:6]:
                    lines.append(f"- {val}")
                lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _pending_sort_key(item: Mapping[str, Any], overdue_days: int, is_p0: bool = False) -> tuple:
    days = item.get("days")
    is_overdue = type(days) is int and days >= overdue_days
    is_returned = item.get("returned") is True
    is_add = item.get("addSign") is True
    return (
        not (is_overdue or is_returned or is_add or is_p0), not is_returned,
        not is_overdue, not (is_add or is_p0), -(days if type(days) is int else -1),
        str(item.get("owner") or "—"), str(item.get("serial") or "—"),
    )


def _compute_urgent_items(raw: Mapping[str, Any], thresholds: Mapping[str, int]) -> list[dict[str, Any]]:
    groups, _ = _flows(raw.get("flows", []), thresholds)
    items = (
        {**item, "owner": owner, "area": area}
        for (owner, area), entries in groups
        for item in entries.values()
    )
    return heapq.nsmallest(32, items, key=lambda item: _pending_sort_key(item, thresholds["overdueDays"]))


def render_sign_remind(
    data: Mapping[str, Any],
    nudge_plan: Mapping[str, Any] | None = None,
    *,
    limit: int = 700,
    meta: Mapping[str, Any] | None = None,
    counts: Mapping[str, int] | None = None,
    thresholds: Mapping[str, int] = THRESHOLDS,
    urgent_items: Sequence[Mapping[str, Any]] = (),
    full_owner_groups: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    limit = max(120, min(4000, int(limit)))
    owners = list(full_owner_groups) if full_owner_groups is not None else list(data.get("ownerGroups") or [])
    clean_plan, _ = _sanitize_nudge_plan(nudge_plan, data, owner_groups=owners)
    stats = dict(counts) if isinstance(counts, Mapping) else _compute_summary_counts(data, meta)
    project = str(data.get("project") or "—")
    bdate = data.get("businessDate") or "—"
    prov = data.get("provenance") or {}
    baseline_rejected = prov.get("baselineRejected") is True
    total = (data.get("summary") or {}).get("total") or {}
    rate_text = _format_rate(total.get("totalRate"))
    overdue = data.get("overdueItems") or []
    by_pair, by_owner = _nudge_lookup(clean_plan)

    # Include the displayed page so AI priorities can still affect its items.
    pending: dict[tuple, Mapping[str, Any]] = {
        (item.get("owner"), item.get("area"), item.get("serial")): item for item in urgent_items
    }
    for group in owners:
        owner, area = group.get("owner"), group.get("area")
        for item in group.get("items") or []:
            pending.setdefault((owner, area, item.get("serial")), {**item, "owner": owner})

    ranked_entries: list[tuple[tuple, str]] = []
    for item in pending.values():
        owner = str(item.get("owner") or "—")
        o_plan = by_owner.get(owner) or {}
        serial = str(item.get("serial") or "—")
        days = item.get("days")
        sort_key = _pending_sort_key(item, thresholds["overdueDays"], o_plan.get("priority") == "P0")
        mark = "●" if sort_key[0] else "⚠"
        p_item = by_pair.get((owner, serial)) or {}
        nudge = _one_line(p_item.get("nudge") or o_plan.get("nudge") or "", 24)
        days_s = f"{days}天" if type(days) is int else "在途"
        tag = "退回" if item.get("returned") is True else ("加签" if item.get("addSign") is True else days_s)
        seg = f"{mark} {owner}｜{serial}｜{tag}"
        if nudge:
            seg += f"｜{nudge}"
        ranked_entries.append((sort_key, seg))

    ranked_entries.sort(key=lambda pair: pair[0])
    entries = [seg for _, seg in ranked_entries]
    if not entries and overdue:
        for item in overdue:
            entries.append(f"⚠ {item.get('serial') or '—'}｜{item.get('stage') or '—'}｜{item.get('days')}天")

    d_total = stats["distinctOwnersTotal"]
    ov_total = stats["overdueTotal"]
    g_truncated = stats["ownerGroupsTotal"] > stats["ownerGroupsReturned"]
    warn_line = f"⚠ {_BASELINE_REJECTED_NOTE}" if baseline_rejected else None
    header_prefix = f"【3D签署提醒】{bdate} "
    header_suffix = f"（总签单率{rate_text}｜待签{d_total}人/逾期{ov_total}单）"
    header = f"{header_prefix}{project}{header_suffix}"
    fixed_reserve = (len(warn_line) + 1) if warn_line else 0
    if len(header) + fixed_reserve > limit:
        proj_budget = max(4, limit - fixed_reserve - len(header_prefix) - len(header_suffix))
        header = f"{header_prefix}{_one_line(project, proj_budget)}{header_suffix}"
        if len(header) + fixed_reserve > limit:
            header = _one_line(header, max(12, limit - fixed_reserve))

    prefix_lines = [header, warn_line] if warn_line else [header]
    if not entries:
        cand = [*prefix_lines, "暂无待签或逾期在途流程。"]
        text = "\n".join(cand)
        if len(text) <= limit:
            return text + "\n"
        out = "\n".join(prefix_lines)
        return out[:limit].rstrip() + "\n"

    total_items = max(stats["ownerItemsTotal"], len(entries))
    best: list[str] | None = None
    for max_rows, max_seg in ((16, 72), (10, 56), (6, 48), (3, 40), (1, 36), (0, 0)):
        cand = list(prefix_lines)
        shown = 0
        for raw_entry in entries[:max_rows]:
            cand.append(_one_line(raw_entry, max_seg))
            shown += 1
        left = max(0, total_items - shown)
        if left > 0 or g_truncated:
            suffix = f"… 另有 {left} 项待签未列" if left > 0 else "… 部分分组已截断"
            cand.append(f"{suffix}，详见签署进展汇总")
        text = "\n".join(cand)
        if len(text) <= limit and len(cand) <= 32:
            best = cand
            break
        if max_rows == 0 and len("\n".join(prefix_lines)) <= limit:
            best = list(prefix_lines)
            break
        best = best or cand
    out = "\n".join(best).rstrip()
    if len(out) > limit:
        out = out[: max(1, limit - 1)].rstrip() + "…"
    return out + "\n"


# ── TIR 数据简表只读定位（严格投影白名单 + 关联完整性核验 + 扫描预算） ──


def _sha256_bounded(path: Path, max_bytes: int) -> tuple[int, str]:
    info = check_path(path)
    if info.st_size > max_bytes:
        raise Failure("blocked", "input_budget_exceeded")
    raw = read_file(path, max_bytes)
    return len(raw), hashlib.sha256(raw).hexdigest()


def _tir_archive_root(source) -> Path:
    setting = read_snapshot(source, ("app_settings",), lambda tx: (
        tx.select("app_settings", ("value_json",), where="setting_key = ?", params=("archiveDirectory",), limit=1)
        if tx.has_table("app_settings") else []
    ))
    if setting:
        custom = json_value(setting[0]["value_json"], "")
        if isinstance(custom, str) and custom.strip():
            return check_local(Path(custom.strip()))
    return source.root / "data" / "output" / "exports"


def _project_tir_header_check(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    ok = raw.get("ok") if isinstance(raw.get("ok"), bool) else None
    cols = raw.get("columns") if type(raw.get("columns")) is int and raw["columns"] >= 0 else None
    missing = [
        d for item in (raw.get("missing") if isinstance(raw.get("missing"), list) else [])[:20]
        if (d := display(item, 60)) is not None
    ]
    extra = [
        d for item in (raw.get("extra") if isinstance(raw.get("extra"), list) else [])[:20]
        if (d := display(item, 60)) is not None
    ]
    return {"ok": ok, "columns": cols, "missing": missing, "extra": extra}


def _project_tir_bookkeeping(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    cols = raw.get("headerColumns") if type(raw.get("headerColumns")) is int and raw["headerColumns"] >= 0 else None
    matches = raw.get("headerMatchesContract") if isinstance(raw.get("headerMatchesContract"), bool) else None
    wb_bytes = raw.get("workbookBytes") if type(raw.get("workbookBytes")) is int and raw["workbookBytes"] >= 0 else None
    wb_sha_raw = raw.get("workbookSha256")
    wb_sha = wb_sha_raw.lower() if isinstance(wb_sha_raw, str) and _SHA256_RE.fullmatch(wb_sha_raw) else None
    return {
        "headerColumns": cols,
        "headerMatchesContract": matches,
        "workbookBytes": wb_bytes,
        "workbookSha256": wb_sha,
    }


_TIR_FILTER_KEYS = frozenset({"project", "department", "section", "startDate", "endDate"})


def _tir_filters_match(left: Mapping[str, Any], right: Any) -> bool:
    if not isinstance(right, Mapping):
        return False
    if left.keys() != _TIR_FILTER_KEYS or right.keys() != _TIR_FILTER_KEYS:
        return False
    return all(
        isinstance(left[key], str) and isinstance(right[key], str) and left[key] == right[key]
        for key in _TIR_FILTER_KEYS
    )


def _bounded_dir_entries(directory: Path, limit: int) -> list[str]:
    names = []
    with os.scandir(directory) as entries:
        for entry in entries:
            if len(names) >= limit:
                raise Failure("blocked", "input_budget_exceeded")
            names.append(entry.name)
    return names


def _tir_show(root, project: str | None, business_date: date | None) -> dict[str, Any]:
    source = resolve_data_source(root)
    archive_root = _tir_archive_root(source)
    runs_dir = source.root / "data" / "plugins" / "tir-report" / "runs"
    try:
        check_path(runs_dir, directory=True)
    except (FileNotFoundError, OSError, Failure):
        raise Failure("no_snapshot", "tir_report_absent") from None

    if business_date is not None:
        day_dirs = [runs_dir / business_date.isoformat()]
    else:
        day_dirs = [
            runs_dir / name for name in _bounded_dir_entries(runs_dir, _TIR_MAX_DAY_DIRS)
            if _DAY_DIR_RE.fullmatch(name)
        ]

    best_key: tuple[str, str, int] | None = None
    best_record: dict[str, Any] | None = None
    scanned_files = 0
    scanned_bytes = 0

    for day_dir in day_dirs:
        try:
            check_path(day_dir, directory=True)
        except (FileNotFoundError, OSError, Failure):
            continue
        entry_names = _bounded_dir_entries(day_dir, _TIR_MAX_RUN_FILES - scanned_files)
        scanned_files += len(entry_names)
        for name in sorted(entry_names):
            if not _TIR_STEM_RE.fullmatch(name):
                continue
            try:
                raw_entry = read_file(day_dir / name, min(256 * 1024, _TIR_MAX_SCAN_BYTES - scanned_bytes))
                scanned_bytes += len(raw_entry)
                record = json.loads(raw_entry.decode("utf-8-sig"))
            except Failure as failure:
                if failure.code == "input_budget_exceeded":
                    raise
                continue
            except (OSError, ValueError):
                continue
            if not isinstance(record, dict) or record.get("ok") is not True:
                continue
            filters = record.get("filters") if isinstance(record.get("filters"), dict) else {}
            if project and str(filters.get("project") or "") != project:
                continue
            day_str = str(record.get("day") or day_dir.name)
            if not _DAY_DIR_RE.fullmatch(day_str) or day_str != day_dir.name:
                continue
            run_id_val = record.get("runId") if type(record.get("runId")) is int else 0
            cand_key = (day_str, str(record.get("finishedAt") or ""), run_id_val)
            if best_key is None or cand_key > best_key:
                best_key = cand_key
                best_record = {**record, "day": day_str}

    if best_record is None:
        raise Failure("no_snapshot", "tir_report_absent")

    record = best_record
    filters = record.get("filters") if isinstance(record.get("filters"), dict) else {}
    rec_bytes = record.get("bytes") if type(record.get("bytes")) is int and record["bytes"] >= 0 else None
    rec_rows = record.get("rows") if type(record.get("rows")) is int and record["rows"] >= 0 else None
    rec_sha_raw = record.get("sha256")
    rec_sha = rec_sha_raw.lower() if isinstance(rec_sha_raw, str) and _SHA256_RE.fullmatch(rec_sha_raw) else None

    rel = str(record.get("relativePath") or "")
    artifact_intact = False
    try:
        parts = relative_parts(rel)
        target = archive_root.joinpath(*parts)
        if target.resolve().is_relative_to(archive_root.resolve()):
            size, digest = _sha256_bounded(target, BUDGETS["inputBytes"])
            artifact_intact = (
                rec_bytes is not None and size == rec_bytes
                and rec_sha is not None and digest == rec_sha
            )
    except (OSError, Failure):
        artifact_intact = False

    manifest_rel = str(record.get("manifestPath") or "")
    manifest_parsed = False
    manifest_intact = False
    bookkeeping: dict[str, Any] | None = None
    if manifest_rel:
        try:
            mtarget = archive_root.joinpath(*relative_parts(manifest_rel))
            if mtarget.resolve().is_relative_to(archive_root.resolve()):
                mdata = json.loads(read_file(mtarget, 512 * 1024).decode("utf-8-sig"))
                if isinstance(mdata, dict):
                    manifest_parsed = True
                    bookkeeping = _project_tir_bookkeeping(mdata.get("bookkeeping"))
                    m_rows = mdata.get("recordCount")
                    m_filters = mdata.get("filters")
                    filters_ok = isinstance(record.get("filters"), Mapping) and isinstance(
                        m_filters, Mapping,
                    ) and _tir_filters_match(filters, m_filters)
                    manifest_intact = bool(
                        bookkeeping is not None
                        and rec_bytes is not None and bookkeeping["workbookBytes"] == rec_bytes
                        and rec_sha is not None and bookkeeping["workbookSha256"] == rec_sha
                        and rec_rows is not None and type(m_rows) is int and m_rows == rec_rows
                        and filters_ok
                    )
        except (OSError, ValueError, Failure):
            pass

    return {
        "day": display(record.get("day")),
        "project": display(filters.get("project")),
        "department": display(filters.get("department")),
        "section": display(filters.get("section")),
        "startDate": display(filters.get("startDate")),
        "endDate": display(filters.get("endDate")),
        "runId": record.get("runId") if type(record.get("runId")) is int else None,
        "fileName": display(record.get("fileName")),
        "relativePath": "/".join(relative_parts(rel)) if artifact_intact else None,
        "manifestPath": "/".join(relative_parts(manifest_rel)) if manifest_intact else None,
        "rows": rec_rows,
        "bytes": rec_bytes,
        "sha256": rec_sha,
        "headerCheck": _project_tir_header_check(record.get("headerCheck")),
        "artifactIntact": artifact_intact,
        "manifestParsed": manifest_parsed,
        "manifestIntact": manifest_intact,
        "finishedAt": display(record.get("finishedAt")),
        "bookkeeping": bookkeeping,
    }


# ── AI-pro 产物打包（内存构造字节 + SHA-256，交由 Node 落明文） ──────────


def _file_record(role: str, file_name: str, mime: str, raw: bytes) -> dict[str, Any]:
    is_text = mime.startswith(("text/", "image/svg", "application/json"))
    return {
        "role": role,
        "fileName": file_name,
        "mimeType": mime,
        "encoding": "utf-8" if is_text else "base64",
        "content": raw.decode("utf-8") if is_text else base64.b64encode(raw).decode("ascii"),
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def _collect_sign_artifacts(
    reply: dict[str, Any],
    raw: Mapping[str, Any],
    thresholds: Mapping[str, Any],
    target: Output,
    *,
    want_charts: bool,
    want_eml: bool,
    want_rich_png: bool,
    want_summary_md: bool,
    want_remind: bool,
    remind_limit: int,
    summary_counts: Mapping[str, int] | None = None,
    require_rich_png: bool = False,
) -> list[dict[str, Any]]:
    mail = leaf("mail")
    charts: dict[str, Any] = {}
    images: dict[str, bytes] = {}
    legends: dict[str, list[str]] = {}
    files_map: dict[str, tuple[str, str, bytes]] = {}
    custom = False
    used_rich = False

    for key, title in mail.CHARTS:
        groups = _groups((raw.get("charts") or {}).get(key, []))
        overrides = (raw.get("chartColors") or {}).get(key) or {}
        palette = list(COLORS[key])
        for idx, slot in enumerate(("bar", "special")):
            color = overrides.get(slot)
            if isinstance(color, str) and HEX.fullmatch(color):
                palette[idx] = color.lower()
                custom = True
        model = layout(groups, palette)
        charts[key] = groups if model.bars else []
        if want_charts:
            files_map[key] = (FILES[key], "image/svg+xml", sign_svg(title, model))
            if want_rich_png:
                rich = _render_sign_png(title, model, require_rich_png)
                if rich is not None:
                    used_rich = True
                    fname, mime = _EXTRA_FILES[f"{key}-png"]
                    files_map[f"{key}-png"] = (fname, mime, rich)
        if want_eml and model.bars:
            rich_img = render_rich_png(title, model) if want_rich_png else None
            if rich_img is not None:
                used_rich = True
                images[key] = rich_img
            else:
                images[key], legends[key] = png_with_legend(model)

    reply["meta"]["paletteSource"] = "stored_report" if custom else "default"
    if want_eml:
        report = _mail_report(reply["data"], charts, raw)
        texts = {"greeting": "各位同事："}
        chart_legends = {} if (used_rich and not legends) else legends
        draft = mail.render_html(report, texts, thresholds, chart_legends=chart_legends)
        if set(re.findall(r' src="cid:(sd-[a-z]+)"', draft)) != {mail.chart_cid(key) for key in images}:
            raise Failure("internal_error", "chart_cid_mismatch")
        eml_bytes = mail.build_eml(
            subject=report["subject"], to=[], cc=[],
            text_body=mail.render_text(report, texts) + mail.progress_text(report.get("progress"), report.get("baseDate")),
            html_body=draft, images=images,
        )
        files_map["report"] = (FILES["report"], "message/rfc822", eml_bytes)

    counts = summary_counts or _compute_summary_counts(reply["data"], reply["meta"], raw)
    full_owners = None
    if want_summary_md or want_remind:
        full_owners, _ = build_full_owner_groups(raw.get("flows", []), thresholds)
    if want_summary_md:
        md_bytes = render_sign_markdown(
            reply["data"], meta=reply["meta"], counts=counts, full_owner_groups=full_owners,
        ).encode("utf-8")
        fname, mime = _EXTRA_FILES["summary-md"]
        files_map["summary-md"] = (fname, mime, md_bytes)
    if want_remind:
        rem_bytes = render_sign_remind(
            reply["data"], limit=remind_limit, meta=reply["meta"], counts=counts,
            thresholds=thresholds, urgent_items=_compute_urgent_items(raw, thresholds),
            full_owner_groups=full_owners,
        ).encode("utf-8")
        fname, mime = _EXTRA_FILES["remind-txt"]
        files_map["remind-txt"] = (fname, mime, rem_bytes)

    return _finalize_artifacts(reply, target, files_map)


def _finalize_artifacts(
    reply: dict[str, Any],
    target: Output,
    files_map: Mapping[str, tuple[str, str, bytes]],
) -> list[dict[str, Any]]:
    manifest = []
    records = []
    total = 0
    for role, (fname, mime, raw_bytes) in files_map.items():
        if role == "report":
            cap = BUDGETS["emlBytes"]
        elif role == "summary-md":
            cap = _SUMMARY_MD_MAX_BYTES
        else:
            cap = BUDGETS["chartBytes"]
        total += len(raw_bytes)
        if len(raw_bytes) > cap or total > BUDGETS["artifactBytes"]:
            raise Failure("blocked", "artifact_budget_exceeded")
        rec = _file_record(role, fname, mime, raw_bytes)
        records.append(rec)
        manifest.append({
            "kind": role,
            "relativePath": f"{target.relative}/{fname}",
            "mime": mime,
            "bytes": rec["bytes"],
            "sha256": rec["sha256"],
        })
    reply["artifacts"] = manifest
    return records


# ── AI-pro 扩展 capabilities / help 与 CLI 子模式（--pyout） ──────────────


def _aipro_static(command: str, topic: str | None = None) -> dict[str, Any]:
    from core.version import get_app_version_info

    if command == "help":
        commands = [
            usage for name, usage in _AIPRO_COMMANDS.items()
            if not topic or name.startswith(topic + ".")
        ]
        return result("help", "static", {"commands": commands, "schema": AIPRO_SCHEMA_NAME})

    version = get_app_version_info(probe_writable_root=False)
    data = {
        "commands": _AIPRO_COMMANDS,
        "schema": AIPRO_SCHEMA_NAME,
        "formKeys": list(FORM_KEYS),
        "signContractVersion": 1,
        "hostVersion": display(version["rawVersion"]),
        "frozen": version["isFrozen"],
        "pythonVersion": ".".join(map(str, sys.version_info[:3])),
        "sqliteVersion": sqlite3.sqlite_version,
        "statuses": EXIT,
        "overdueStates": list(OVERDUE),
        "budgets": BUDGETS,
        "limit": {"min": 1, "max": 50, "default": 10},
        "rootOptions": ["--data-root", "--workspace-project"],
        "signModes": ["archive", "fixture", "txt", "xlsx"],
        "artifactKinds": [
            "external", "sections", "approval", "report", "risk", "section", "ncr-cost",
            "external-png", "sections-png", "approval-png", "risk-png", "section-png", "ncr-cost-png",
            "summary-md", "remind-txt",
        ],
        "costUnits": {"investment": "万元", "vehicleChange": "元"},
        "legacySignScope": "requires_exact_source_evidence",
    }
    return result("capabilities", "static", data)


def _peel_pyout(argv: list[str]) -> tuple[str | None, list[str], bool]:
    """Extract only --pyout before entering the CLI error boundary."""
    pyout: str | None = None
    rest: list[str] = []
    bad = False
    i = 0
    while i < len(argv):
        token = argv[i]
        if token == "--pyout":
            if pyout is not None or i + 1 >= len(argv):
                bad = True
                i += 1
                continue
            pyout = argv[i + 1]
            i += 2
            continue
        if token.startswith("--pyout="):
            bad = True
            i += 1
            continue
        rest.append(token)
        i += 1
    return pyout, rest, bad


_V2_FLAGS = {
    "--tdc-input-file": "tdc_input", "--tdc-baseline-file": "tdc_baseline",
    "--tdc-project": "tdc_project", "--config-dir": "config_dir", "--require-full-bundle": "require_full_bundle",
}


def _response_version(argv):
    positions = [i for i, token in enumerate(argv) if token == "--response-schema"]
    if len(positions) == 1 and argv[positions[0] + 1:positions[0] + 2] == ["2.0"]:
        return "2.0"
    return "1.0"


def _peel_response_flags(argv, version):
    options = {}
    seen = set()
    rest = []
    tokens = iter(argv)
    for token in tokens:
        flag = token.split("=", 1)[0]
        if flag != "--response-schema" and flag not in _V2_FLAGS:
            rest.append(token)
            continue
        if token != flag or flag in seen:
            raise invalid()
        seen.add(flag)
        if flag == "--require-full-bundle":
            options["require_full_bundle"] = True
            continue
        value = next(tokens, None)
        if not value or value.startswith("--"):
            raise invalid()
        if flag == "--response-schema":
            if value != version:
                raise invalid()
        else:
            options[_V2_FLAGS[flag]] = value
    if "tdc_project" in options:
        options["tdc_project"] = sign_project_text(options["tdc_project"])
    return rest, options


def _baseline_day(value, version):
    try:
        return _date(value)
    except Failure:
        if version == "2.0":
            raise invalid("invalid_baseline_date") from None
        raise


def _extract_aipro_flags(argv: list[str]) -> tuple[dict[str, Any], list[str]]:
    opts: dict[str, Any] = {
        "rich_png": False,
        "no_rich_png": False,
        "remind": False,
        "remind_limit": None,
        "summary_md": False,
        "input_file": None,
        "baseline_file": None,
        "conclusions_file": None,
        "extra_out_dir": None,
    }
    value_flags = {
        "--remind-limit": "remind_limit",
        "--input-file": "input_file",
        "--baseline-file": "baseline_file",
        "--conclusions-file": "conclusions_file",
    }
    bool_flags = {
        "--rich-png": "rich_png",
        "--no-rich-png": "no_rich_png",
        "--remind": "remind",
        "--summary-md": "summary_md",
    }
    seen: set[str] = set()
    rest: list[str] = []
    i = 0
    while i < len(argv):
        token = argv[i]
        if token.startswith("--") and "=" in token:
            raise invalid()
        if token in value_flags:
            if token in seen or i + 1 >= len(argv):
                raise invalid()
            seen.add(token)
            opts[value_flags[token]] = argv[i + 1]
            i += 2
            continue
        if token in bool_flags:
            if token in seen:
                raise invalid()
            seen.add(token)
            opts[bool_flags[token]] = True
            i += 1
            continue
        rest.append(token)
        i += 1

    if opts["rich_png"] and opts["no_rich_png"]:
        raise invalid("artifact_options")
    if opts["remind_limit"] is not None:
        if not opts["remind"]:
            raise invalid("artifact_options")
        raw_lim = str(opts["remind_limit"])
        if not re.fullmatch(r"\d{1,4}", raw_lim) or not 120 <= int(raw_lim) <= 4000:
            raise invalid("invalid_limit")
        opts["remind_limit"] = int(raw_lim)
    else:
        opts["remind_limit"] = 700
    return opts, rest


def _parse_tir_command(argv: list[str]):
    from .contract import Root

    data_root = None
    workspace_project = None
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--data-root" and data_root is None and workspace_project is None and i + 1 < len(argv):
            data_root = argv[i + 1]
            i += 2
        elif tok == "--workspace-project" and workspace_project is None and data_root is None and i + 1 < len(argv):
            workspace_project = argv[i + 1]
            i += 2
        else:
            break
    if workspace_project is not None and not re.fullmatch(r"(?:main|p[0-9]{1,4})", workspace_project):
        raise invalid("invalid_workspace_project")
    if argv[i:i + 2] != ["tir-report", "show"]:
        raise invalid()
    i += 2
    project = None
    bdate = None
    seen = set()
    while i < len(argv):
        tok = argv[i]
        if tok in seen or i + 1 >= len(argv):
            raise invalid()
        seen.add(tok)
        if tok == "--project":
            project = _text(argv[i + 1])
        elif tok == "--business-date":
            bdate = _date(argv[i + 1])
        else:
            raise invalid()
        i += 2
    return Root(data_root, workspace_project), project, bdate


def _compose_from_files(
    params,
    input_file: str,
    baseline_file: str | None,
    *,
    conclusions_file: str | None = None,
    workspace_relative: bool = True,
    offline_options: Mapping[str, Any] | None = None,
    config: aipro_settings.LoadedConfig | None = None,
):
    service, rules = leaf("service"), leaf("rules")
    day = params.business_date
    if day > to_beijing(now_utc()).date():
        raise invalid("invalid_date")
    if params.eml:
        raise Failure("blocked", "manual_eml_unavailable")
    evidence = None
    config_digest = config.content_digest if config is not None else None
    if offline_options is not None:
        inputs = aipro_dual.load_inputs(
            input_file, baseline_file, day, params.baseline_date, params.project,
            workspace_relative=workspace_relative, config=config, **offline_options,
        )
        if inputs.blockers:
            raise Failure("blocked", inputs.blockers[0])
        source, baseline, effective, evidence = inputs.source, inputs.baseline, inputs.effective, inputs.evidence
        input_sha256, baseline_sha256 = evidence["inputSha256"], evidence["baselineSha256"]
    else:
        source, input_sha256, _ = load_offline_source_with_digest(
            input_file, day, workspace_relative=workspace_relative,
        )
        baseline, baseline_sha256 = None, None
        if baseline_file:
            baseline, baseline_sha256, _ = load_offline_source_with_digest(
                baseline_file, params.baseline_date, workspace_relative=workspace_relative,
            )
        effective = service.Effective.seeds()
    if baseline and not any(rules.cell_text(row.get("项目/车型")) == params.project for row in baseline.records):
        baseline = None
    verified_conclusions: dict[str, bool] | None = None
    pending_review = []
    if conclusions_file is not None:
        pending_review, _, _, _ = _inspect_project_gates(
            source, baseline, params.project, day, params.baseline_date, effective,
        )
        verified_conclusions = _verify_conclusions_file(
            conclusions_file,
            workspace_relative=workspace_relative,
            project=params.project,
            business_date=day,
            baseline_date=params.baseline_date,
            input_sha256=input_sha256,
            baseline_sha256=baseline_sha256,
            seed_version=service.seed_version(),
            rules_digest=evidence["rulesDigest"] if evidence is not None else _rules_digest(effective),
            pending_review=pending_review,
            evidence=evidence,
            config_digest=config_digest,
        )
    store = MemoryBaseline(params.project, baseline, conclusions=verified_conclusions)
    try:
        raw = service.compose(
            store, source, service.Scope([params.project], []), region="人工导入",
            effective=effective, save_snapshot=False, today=day,
            status_gate_enabled=True, baseline_date=params.baseline_date,
        )
    except LookupError:
        raise Failure("no_snapshot", "scope_absent") from None
    raw["thresholds"] = THRESHOLDS
    raw["snapshotAt"] = None
    _gate(raw)
    if evidence is not None:
        evidence["reviewDigest"] = aipro_dual.review_digest(
            evidence, day, params.baseline_date, [item["normalized"] for item in pending_review], config_digest,
        )
        raw["offlineEvidence"] = evidence
    return raw, {"projects": [params.project], "departments": [], "watchlistOnly": False}


def _project_aipro_sign_report(raw, scope, request):
    reply, thresholds = project_sign_report(raw, scope, request)
    if "offlineEvidence" in raw:
        reply["data"]["provenance"].update(raw["offlineEvidence"])
        reply["schemaVersion"] = "2.0"
    return reply, thresholds


def _is_tir_command(argv: list[str]) -> bool:
    index = 0
    while index + 1 < len(argv) and argv[index] in ("--data-root", "--workspace-project"):
        index += 2
    return argv[index:index + 1] == ["tir-report"]


def _is_sign_inspect_command(argv: list[str]) -> bool:
    index = 0
    while index + 1 < len(argv) and argv[index] in ("--data-root", "--workspace-project"):
        index += 2
    return argv[index:index + 2] == ["sign-daily", "inspect"]


def _parse_sign_inspect_command(argv: list[str], version="1.0", offline_options=None) -> dict[str, Any]:
    from .contract import Root

    if "--fixture" in argv and offline_options and "config_dir" in offline_options:
        raise invalid("binding_conflict")
    data_root = None
    workspace_project = None
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok.startswith("--") and "=" in tok:
            raise invalid()
        if tok == "--data-root" and data_root is None and workspace_project is None and i + 1 < len(argv):
            data_root = argv[i + 1]
            i += 2
        elif tok == "--workspace-project" and workspace_project is None and data_root is None and i + 1 < len(argv):
            workspace_project = argv[i + 1]
            i += 2
        else:
            break
    if workspace_project is not None and not re.fullmatch(r"(?:main|p[0-9]{1,4})", workspace_project):
        raise invalid("invalid_workspace_project")
    if argv[i:i + 2] != ["sign-daily", "inspect"]:
        raise invalid()
    i += 2

    vals: dict[str, Any] = {
        "business_date": None,
        "input_file": None,
        "baseline_file": None,
        "baseline_date": None,
        "project": None,
        "project_filter": None,
        "review_offset": None,
        "review_digest": None,
    }
    seen: set[str] = set()
    while i < len(argv):
        tok = argv[i]
        if tok.startswith("--") and "=" in tok:
            raise invalid()
        if tok in seen or i + 1 >= len(argv):
            raise invalid()
        seen.add(tok)
        val = argv[i + 1]
        if tok == "--business-date":
            vals["business_date"] = _date(val)
        elif tok == "--input-file":
            vals["input_file"] = val
        elif tok == "--baseline-file":
            vals["baseline_file"] = val
        elif tok == "--baseline-date":
            vals["baseline_date"] = _baseline_day(val, version)
        elif tok == "--project":
            vals["project"] = sign_project_text(val)
        elif tok == "--project-filter":
            vals["project_filter"] = sign_project_text(val)
        elif tok == "--review-offset":
            if not re.fullmatch(r"\d{1,6}", val) or int(val) > 100000:
                raise invalid("invalid_review_offset")
            vals["review_offset"] = int(val)
        elif tok == "--review-digest":
            if not _SHA256_RE.fullmatch(val):
                raise invalid()
            vals["review_digest"] = val.lower()
        else:
            raise invalid()
        i += 2

    if not vals["input_file"] and offline_options:
        raise invalid("binding_conflict")
    if vals["business_date"] is None or not vals["input_file"]:
        raise invalid()
    if vals["business_date"] > to_beijing(now_utc()).date():
        raise invalid("invalid_date")
    if vals["project"] is not None and vals["project_filter"] is not None:
        raise invalid("artifact_options")
    if (vals["baseline_file"] is not None) != (vals["baseline_date"] is not None):
        raise invalid("baseline_pair_required")
    if vals["baseline_date"] is not None and vals["baseline_date"] >= vals["business_date"]:
        raise invalid("invalid_baseline_date")
    if version == "2.0" and (data_root is not None or workspace_project is not None):
        raise invalid("binding_conflict")
    if (data_root is not None or workspace_project is not None) and vals["project"] is None:
        raise invalid("artifact_options")
    if vals["review_offset"] is not None and vals["project"] is None:
        raise invalid("artifact_options")
    if vals["review_digest"] is not None and vals["review_offset"] is None:
        raise invalid("artifact_options")
    if vals["review_offset"] is not None and vals["review_offset"] > 0 and vals["review_digest"] is None:
        raise invalid("review_digest_required")
    return {"root": Root(data_root, workspace_project), "offline_options": offline_options, **vals}


def _encoded_reply_bytes(reply: Mapping[str, Any]) -> int:
    return len(
        (json.dumps(reply, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    )


def _check_conclusions_budget(
    *,
    project: str,
    business_date: date,
    baseline_date: date | None,
    input_sha256: str,
    baseline_sha256: str | None,
    seed_version: str | None,
    rules_digest: str,
    review_digest: str,
    all_review_items: Sequence[Mapping[str, Any]],
    evidence: Mapping[str, Any] | None = None,
) -> None:
    if not all_review_items:
        return
    minimal_doc = {
        "schemaVersion": "1.0",
        "kind": "sign_daily_long_cycle_conclusions",
        "confirmedByHuman": True,
        "confirmedAt": "2026-12-02T00:00:00+00:00",
        "source": "human_confirm",
        "project": project,
        "businessDate": business_date.isoformat(),
        "baselineDate": baseline_date.isoformat() if baseline_date else None,
        "inputSha256": input_sha256,
        "baselineSha256": baseline_sha256,
        "seedVersion": seed_version,
        "rulesDigest": rules_digest,
        "reviewDigest": review_digest,
        "receiptSignature": "0" * 64,
        "decisions": [
            {"candidateId": item["candidateId"], "key": item["key"], "include": True}
            for item in all_review_items
        ],
    }
    if evidence is not None:
        minimal_doc.update(
            schemaVersion="2.0", projectBinding=evidence["projectBinding"], rosterDigest=evidence["rosterDigest"],
        )
    raw = json.dumps(minimal_doc, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(raw) > _CONCLUSIONS_MAX_BYTES:
        raise Failure("blocked", "conclusions_budget_exceeded")


def _set_inspect_review_page(
    reply: dict[str, Any],
    *,
    offset: int,
    total: int,
    page_items: Sequence[dict[str, Any]],
) -> None:
    returned = len(page_items)
    next_offset = offset + returned if offset + returned < total else None
    reply["data"]["reviewItems"] = list(page_items)
    reply["data"]["reviewPage"] = {
        "offset": offset,
        "returned": returned,
        "total": total,
        "nextOffset": next_offset,
    }
    proj_meta = reply["meta"]["lists"].get("projects") or {}
    proj_truncated = bool(proj_meta.get("truncated"))
    items_truncated = returned < total
    reply["meta"]["lists"]["reviewItems"] = {
        "total": total,
        "returned": returned,
        "truncated": items_truncated,
    }
    reply["meta"]["truncated"] = proj_truncated or items_truncated


def _shrink_inspect_projects_for_item(reply: dict[str, Any], selected: str) -> None:
    projects = reply["data"]["projects"]
    if not projects:
        return
    proj_meta = reply["meta"]["lists"]["projects"]
    # Keep selected project first if present; drop other nav entries before clearing all.
    kept = [row for row in projects if row.get("project") == selected]
    if len(kept) < len(projects):
        reply["data"]["projects"] = kept
        proj_meta["returned"] = len(kept)
        proj_meta["truncated"] = len(kept) < proj_meta["total"]
        return
    reply["data"]["projects"] = []
    proj_meta["returned"] = 0
    proj_meta["truncated"] = proj_meta["total"] > 0


def _sign_inspect(parsed: Mapping[str, Any]) -> dict[str, Any]:
    service, rules = leaf("service"), leaf("rules")
    bdate = parsed["business_date"]
    baseline_date = parsed["baseline_date"]
    selected = parsed["project"]
    review_offset = parsed["review_offset"]
    expected_review_digest = parsed["review_digest"]
    evidence = None
    blockers = []
    config = None
    if parsed["offline_options"] is not None:
        options = dict(parsed["offline_options"])
        config = aipro_settings.load_config(options.pop("config_dir", None))
        inputs = aipro_dual.load_inputs(
            parsed["input_file"], parsed["baseline_file"], bdate, baseline_date, selected,
            config=config, **options,
        )
        source, baseline, effective, evidence = inputs.source, inputs.baseline, inputs.effective, inputs.evidence
        input_sha256, baseline_sha256 = evidence["inputSha256"], evidence["baselineSha256"]
        variant = evidence["sourceVariant"]
        blockers = inputs.blockers
    else:
        source, input_sha256, variant = load_offline_source_with_digest(
            parsed["input_file"], bdate, workspace_relative=True,
        )
        baseline, baseline_sha256 = None, None
        if parsed["baseline_file"]:
            baseline, baseline_sha256, _ = load_offline_source_with_digest(
                parsed["baseline_file"], baseline_date, workspace_relative=True,
            )
        effective = service.Effective.seeds()

    by_proj: dict[str, list[Any]] = {}
    for row in source.records:
        project = rules.cell_text(row.get("项目/车型"))
        if project:
            by_proj.setdefault(project, []).append(row)

    pfilter = (parsed["project_filter"] or "").casefold()
    project_rows: list[dict[str, Any]] = []
    for proj in sorted(by_proj):
        if pfilter and pfilter not in proj.casefold():
            continue
        pflows = rules.build_flows(by_proj[proj]).flows
        if not pflows:
            continue
        project = sign_project_display(proj)
        if project is None:
            if selected is None or proj == selected:
                raise Failure("blocked", "gate_unverified")
            continue
        project_rows.append({
            "project": project,
            "flows": len(pflows),
            "sourceCounts": {
                "tdc": sum(f.source == rules.SOURCE_TDC for f in pflows),
                "ibom": sum(f.source == rules.SOURCE_IBOM for f in pflows),
            },
            "selectionId": _selection_id(input_sha256, proj),
        })

    seed_ver = display(service.seed_version())
    r_digest = evidence["rulesDigest"] if evidence is not None else _rules_digest(effective)
    reply = result("sign-daily.inspect", "txt")
    returned_projects = take(reply, "projects", project_rows, 50)

    all_review_items: list[dict[str, Any]] = []
    review_digest = None
    status_blocked = False
    signer_conflicts = 0
    ready_to_show = False
    desktop_src = None
    summary_preview = None

    if selected is not None:
        history = (
            aipro_settings.load_decisions(config.directory, evidence["projectBinding"])
            if config is not None and config.directory is not None else {}
        )
        try:
            review_raw, status_blocked, signer_conflicts, summary_preview = _inspect_project_gates(
                source, baseline, selected, bdate, baseline_date, effective,
            )
        except Failure as exc:
            if exc.code != "scope_absent" or not blockers:
                raise
            review_raw = []
        status_blocked |= "status_code_unmapped" in blockers
        desktop_map: dict[str, bool] | None = None
        root = parsed["root"]
        if root.data_root is not None or root.workspace_project is not None:
            desktop_map = _read_desktop_conclusions_readonly(root, selected)
            desktop_src = "sqlite"
        sorted_raw = sorted(review_raw, key=lambda it: str(it.get("normalized") or ""))
        candidate_keys: list[str] = []
        for item in sorted_raw:
            key = item.get("normalized")
            names = [
                d for n in (item.get("names") or [])[:20]
                if isinstance(n, str) and (d := part_label(n.strip(), limit=256)) is not None
            ]
            # Desktop key normalization removes the separator after a business part number.
            if part_label(key, limit=256) is None and not any(
                PART_NUMBER.match(name) and rules.conclusion_key(name) == key
                and part_label(f"{key[:10]} {key[10:]}", limit=257) is not None
                for name in names
            ):
                raise Failure("blocked", "gate_unverified")
            candidate_keys.append(key)
            review_item = {
                "candidateId": _candidate_id(selected, key),
                "key": key,
                "names": names,
                "autoResult": "hit" if item.get("result") == rules.RESULT_HIT else "suspect",
                "defaultInclude": bool(item.get("checked")),
                "rule": display(item.get("rule")) if item.get("rule") else None,
                "reason": display(item.get("reason")) if item.get("reason") else None,
                "todayFlows": int(item.get("flows") or 0),
                "baselineFlows": int(item.get("baselineFlows") or 0),
                "desktopConclusion": (desktop_map.get(key) if desktop_map is not None else None),
            }
            if key in history:
                entry = history[key]
                review_item["configDecision"] = entry["include"]
                review_item["configDecisionDrifted"] = entry["rulesDigest"] != r_digest
            all_review_items.append(review_item)
        if not blockers:
            review_digest = _review_digest(
                input_sha256=input_sha256,
                baseline_sha256=baseline_sha256,
                project=selected,
                business_date=bdate,
                baseline_date=baseline_date,
                seed_version=seed_ver,
                rules_digest=r_digest,
                candidate_keys=candidate_keys,
                evidence=evidence,
                config_digest=config.content_digest if config is not None else None,
            )
        if not blockers and expected_review_digest is not None and expected_review_digest != review_digest:
            raise Failure("blocked", "review_digest_mismatch")
        if review_digest is not None:
            _check_conclusions_budget(
                project=selected,
                business_date=bdate,
                baseline_date=baseline_date,
                input_sha256=input_sha256,
                baseline_sha256=baseline_sha256,
                seed_version=seed_ver,
                rules_digest=r_digest,
                review_digest=review_digest,
                all_review_items=all_review_items,
                evidence=evidence,
            )
        ready_to_show = not (blockers or all_review_items or status_blocked or signer_conflicts)

    reply["data"] = {
        "businessDate": bdate.isoformat(),
        "baselineDate": baseline_date.isoformat() if baseline_date else None,
        "sourceVariant": variant,
        "inputSha256": input_sha256,
        "baselineSha256": baseline_sha256,
        "seedVersion": seed_ver,
        "rulesDigest": r_digest,
        "projects": returned_projects,
        "selectedProject": selected,
        "readyToShow": ready_to_show,
        "statusGateBlocked": status_blocked,
        "signerConflictCount": signer_conflicts,
        "reviewDigest": review_digest,
        "reviewItems": [],
        "desktopConclusionsSource": desktop_src,
        "summaryPreview": summary_preview,
    }
    if evidence is not None:
        reply["schemaVersion"] = "2.0"
        reply["data"].update(evidence)
        counts = dict.fromkeys(aipro_dual.ROLES, 0) if selected is not None else None
        reply["data"]["sourceCounts"] = summary_preview["sourceCounts"] if summary_preview is not None else counts
        reply["data"]["blockers"] = [
            *blockers, *(["gate_unverified"] if signer_conflicts else []),
            *(["long_cycle_review"] if all_review_items else []),
        ]

    if selected is not None:
        total = len(all_review_items)
        if review_offset is None:
            if total > 100:
                raise Failure("blocked", "output_budget_exceeded")
            reply["data"]["reviewItems"] = all_review_items
            reply["meta"]["lists"]["reviewItems"] = {
                "total": total,
                "returned": total,
                "truncated": False,
            }
        else:
            if total == 0:
                if review_offset > 0:
                    raise invalid("invalid_review_offset")
                _set_inspect_review_page(reply, offset=0, total=0, page_items=[])
            else:
                if review_offset >= total:
                    raise invalid("invalid_review_offset")
                page_items: list[dict[str, Any]] = []
                for item in all_review_items[review_offset:review_offset + 100]:
                    candidate = dict(item)
                    trial = [*page_items, candidate]
                    _set_inspect_review_page(reply, offset=review_offset, total=total, page_items=trial)
                    if _encoded_reply_bytes(reply) <= BUDGETS["stdoutBytes"]:
                        page_items = trial
                        continue
                    if page_items:
                        _set_inspect_review_page(reply, offset=review_offset, total=total, page_items=page_items)
                        break
                    # First item did not fit: shrink nav projects first, then trim redundant aliases.
                    while reply["data"]["projects"] and _encoded_reply_bytes(reply) > BUDGETS["stdoutBytes"]:
                        _shrink_inspect_projects_for_item(reply, selected)
                        _set_inspect_review_page(reply, offset=review_offset, total=total, page_items=trial)
                    if _encoded_reply_bytes(reply) > BUDGETS["stdoutBytes"] and len(candidate["names"]) > 1:
                        orig_names = list(candidate["names"])
                        while len(orig_names) > 1 and _encoded_reply_bytes(reply) > BUDGETS["stdoutBytes"]:
                            orig_names.pop()
                            candidate = {**candidate, "names": list(orig_names)}
                            trial = [candidate]
                            _set_inspect_review_page(reply, offset=review_offset, total=total, page_items=trial)
                    if _encoded_reply_bytes(reply) > BUDGETS["stdoutBytes"]:
                        raise Failure("blocked", "review_item_unrenderable")
                    page_items = trial
                    break
                _set_inspect_review_page(reply, offset=review_offset, total=total, page_items=page_items)
    return reply


def _aipro_command_hint(argv):
    for index in range(len(argv) - 1):
        if argv[index:index + 2] == ["sign-daily", "inspect"]:
            return "sign-daily.inspect"
    if _is_tir_command(argv):
        return "tir-report.show"
    return command_hint(argv)


def _run_cli_submode(argv: list[str]) -> int:
    pyout_path, raw_rest, pyout_bad = _peel_pyout(argv)
    command = _aipro_command_hint(raw_rest)
    response_version = _response_version(raw_rest)
    requires_v2 = response_version == "1.0" and any(token.split("=", 1)[0] in _V2_FLAGS for token in raw_rest)
    source_tag: str | None = None
    files_payload: list[dict[str, Any]] = []
    target_rel: str | None = None
    config_flag = next(
        (raw_rest[i + 1] for i, flag in enumerate(raw_rest[:-1]) if flag == "--config-dir"), None,
    )

    try:
        try:
            aipro_settings.protect_write_path(config_flag, pyout_path)
        except Failure:
            pyout_path = None
            if not requires_v2:
                raise
        if requires_v2:
            raise invalid()
        if pyout_bad:
            raise invalid()
        raw_rest, offline_options = _peel_response_flags(raw_rest, response_version)
        require_full_bundle = offline_options.pop("require_full_bundle", False)
        if require_full_bundle and command != "sign-daily.show":
            raise invalid("artifact_options")
        if response_version == "2.0" and command not in ("sign-daily.inspect", "sign-daily.show"):
            raise invalid()
        if _is_sign_inspect_command(raw_rest):
            command, source_tag = "sign-daily.inspect", "txt"
            parsed_inspect = _parse_sign_inspect_command(
                raw_rest, response_version, offline_options if response_version == "2.0" else None,
            )
            reply = _sign_inspect(parsed_inspect)
        else:
            opts, rest = _extract_aipro_flags(raw_rest)
            if require_full_bundle and (
                "--charts" not in rest or "--out-dir" not in rest or "--eml" in rest
                or not opts["summary_md"] or not opts["remind"] or opts["no_rich_png"]
                or opts["remind_limit"] > 700
            ):
                raise invalid("artifact_options")
            is_tir = _is_tir_command(rest)
            command = "tir-report.show" if is_tir else command_hint(rest)
            disallowed_on_non_sign = (
                "input_file", "baseline_file", "conclusions_file",
                "remind", "summary_md", "rich_png", "no_rich_png",
            )

            if rest == ["help", "tir-report"]:
                if any(opts[k] for k in disallowed_on_non_sign):
                    raise invalid("artifact_options")
                command, source_tag = "help", "static"
                reply = _aipro_static("help", "tir-report")
            elif is_tir:
                if any(opts[k] for k in disallowed_on_non_sign):
                    raise invalid("artifact_options")
                root, project, bdate = _parse_tir_command(rest)
                command, source_tag = "tir-report.show", "sqlite"
                data = _tir_show(root, project, bdate)
                reply = result(command, source_tag, data)
            else:
                parse_argv = list(rest)
                if response_version == "2.0":
                    if "--fixture" in parse_argv or not (opts["input_file"] or "--input-txt" in parse_argv):
                        raise invalid("binding_conflict")
                    if "--baseline-date" in parse_argv:
                        idx = parse_argv.index("--baseline-date")
                        if idx + 1 < len(parse_argv):
                            _baseline_day(parse_argv[idx + 1], response_version)
                if opts["input_file"] is not None:
                    if any(flag in parse_argv for flag in ("--fixture", "--input-txt", "--data-root", "--workspace-project")):
                        raise invalid("binding_conflict")
                    parse_argv.extend(["--input-txt", "__aipro_input__.txt"])
                    if opts["baseline_file"] is not None:
                        if "--baseline-txt" in parse_argv:
                            raise invalid()
                        parse_argv.extend(["--baseline-txt", "__aipro_base__.txt"])
                elif opts["baseline_file"] is not None:
                    raise invalid("baseline_pair_required")
                elif opts["conclusions_file"] is not None and response_version == "1.0":
                    raise invalid("artifact_options")

                if (opts["remind"] or opts["summary_md"]) and "--charts" not in parse_argv and "--eml" not in parse_argv:
                    if "--out-dir" not in parse_argv:
                        raise invalid("artifact_options")
                    idx = parse_argv.index("--out-dir")
                    if idx + 1 >= len(parse_argv):
                        raise invalid("artifact_options")
                    opts["extra_out_dir"] = parse_argv[idx + 1]
                    del parse_argv[idx:idx + 2]

                request = parse_request(parse_argv)
                command, source_tag = request.command, request.source

                if request.source == "static":
                    if any(opts[k] for k in disallowed_on_non_sign):
                        raise invalid("artifact_options")
                    reply = _aipro_static(request.command, request.params)
                elif request.command == "sign-daily.show":
                    params = request.params
                    if params.business_date > to_beijing(now_utc()).date():
                        raise invalid("invalid_date")
                    effective_out = params.out_dir or opts["extra_out_dir"]
                    config_dir = offline_options.pop("config_dir", None)
                    config = None
                    if config_dir is not None:
                        if request.source != "txt":
                            raise invalid("binding_conflict")
                        out_path = workspace().joinpath(*relative_parts(effective_out)) if effective_out else None
                        config = aipro_settings.load_config(config_dir, out_dir=out_path)
                    target = None
                    if effective_out is not None:
                        target = validate_output(effective_out, request.root)
                        target_rel = target.relative
                    producer_state = "verified"
                    if opts["input_file"] is not None or response_version == "2.0":
                        if response_version == "2.0" and request.source != "txt":
                            raise invalid("binding_conflict")
                        effective_baseline = opts["baseline_file"] or params.baseline_txt
                        raw, scope = _compose_from_files(
                            params, opts["input_file"] or params.input_txt, effective_baseline,
                            conclusions_file=opts["conclusions_file"],
                            offline_options=offline_options if response_version == "2.0" else None,
                            config=config,
                        )
                    elif request.source == "archive":
                        data_source = resolve_data_source(request.root)
                        if target is not None:
                            protect_data_root(target, data_source)
                        producer_state = check_archive_producer(data_source, match_host_manifest=True)
                        raw, scope = read_snapshot(
                            data_source, (REPORTS, *FORM_TABLES),
                            lambda tx: read_report(tx, params.project, params.business_date),
                        )
                    else:
                        raw, scope = compose_offline(params)

                    reply, thresholds = _project_aipro_sign_report(raw, scope, request)
                    if producer_state == "unverified_portable":
                        reply["meta"]["warnings"].append("producer_unverified")
                    want_any = params.charts or params.eml or opts["remind"] or opts["summary_md"]
                    if want_any and target is not None:
                        counts = _compute_summary_counts(reply["data"], reply["meta"], raw)
                        files_payload = _collect_sign_artifacts(
                            reply, raw, thresholds, target,
                            want_charts=params.charts, want_eml=params.eml,
                            want_rich_png=require_full_bundle or (opts["rich_png"] and not opts["no_rich_png"]),
                            want_summary_md=opts["summary_md"], want_remind=opts["remind"],
                            remind_limit=opts["remind_limit"],
                            summary_counts=counts,
                            require_rich_png=require_full_bundle or (response_version == "2.0" and opts["rich_png"]),
                        )
                else:
                    if opts["remind"] or opts["summary_md"] or opts["input_file"] or opts["conclusions_file"]:
                        raise invalid("artifact_options")
                    fn = overview_execute if request.command.startswith("project-overview.") else forms_execute
                    reply, bundle = fn(request)
                    if bundle is not None:
                        target_rel = bundle.target.relative
                        files_map = {}
                        for item in bundle.manifest:
                            kind = item["kind"]
                            files_map[kind] = (FILES[kind], item["mime"], bundle.files[kind])
                            if opts["rich_png"] and not opts["no_rich_png"] and item["mime"] == "image/svg+xml":
                                groups = bundle.groups or _distribution_groups_for_png(request, reply["data"])
                                rich = render_distribution_png(kind, groups) if groups else None
                                if rich is not None:
                                    fname, mime = _EXTRA_FILES[f"{kind}-png"]
                                    files_map[f"{kind}-png"] = (fname, mime, rich)
                        files_payload = _finalize_artifacts(reply, bundle.target, files_map)

        reply["schemaVersion"] = response_version
        raw_line = encode_response(reply)
    except Failure as failure:
        reply = error_result(command, source_tag, failure)
        reply["schemaVersion"] = response_version
        raw_line = encode_response(reply)
        files_payload = []
        target_rel = None
        if failure.status == "invalid_request":
            diagnostic = "response_schema_required" if requires_v2 else failure.code
            sys.stderr.write(f"{IDC_INPUT_ERROR}{diagnostic}\n")
    except Exception:
        reply = error_result(command, source_tag, Failure("internal_error", "unexpected_error"))
        reply["schemaVersion"] = response_version
        raw_line = encode_response(reply)
        files_payload = []
        target_rel = None

    exit_code = EXIT[reply["status"]]
    if pyout_path:
        pyout_doc = {
            "exitCode": exit_code,
            "status": reply["status"],
            "command": reply["command"],
            "source": reply["meta"]["source"],
            "stdoutLine": raw_line.decode("utf-8"),
            "targetDir": target_rel,
            "files": files_payload,
        }
        try:
            with Path(pyout_path).open("x" if config_flag is not None else "w", encoding="utf-8") as stream:
                json.dump(pyout_doc, stream, ensure_ascii=False)
        except FileExistsError:
            rejected = error_result(command, source_tag, invalid("output_exists"))
            rejected["schemaVersion"] = response_version
            sys.stdout.buffer.write(encode_response(rejected))
            return EXIT["invalid_request"]
    else:
        if files_payload and target_rel is not None:
            _publish_direct(target_rel, files_payload)
        sys.stdout.buffer.write(raw_line)
        sys.stdout.buffer.flush()
    return exit_code


def _distribution_groups_for_png(request, data: Mapping[str, Any]):
    if request.command == "project-overview.show":
        return [("项目状态", list((data.get("counts") or {}).items()))]
    params = request.params
    if params.chart == "ncr-cost":
        metrics = data.get("costMetrics") or {}
        return [(unit, [(k, item["amount"]) for k, item in metrics.items() if item["unit"] == unit])
                for unit in ("万元", "元")]
    values = data.get("sectionDistribution") if params.chart == "section" else data.get("overdueDistribution")
    if not values:
        return None
    return [("科室" if params.chart == "section" else "逾期状态", [(item["label"], item["count"]) for item in values])]


def _publish_direct(target_rel: str, files_payload: Sequence[Mapping[str, Any]]) -> None:
    target = Output(workspace().joinpath(*relative_parts(target_rel)), target_rel)
    out_dir = target.path
    with hold_directories(out_dir.parent):
        if os.path.lexists(out_dir):
            raise invalid("output_exists")
        staging = Path(tempfile.mkdtemp(prefix=".vse-agent-", dir=out_dir.parent))
        try:
            for item in files_payload:
                content = item["content"]
                raw = content.encode("utf-8") if item["encoding"] == "utf-8" else base64.b64decode(content)
                fpath = staging / item["fileName"]
                with fpath.open("xb") as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
            _rename(staging, out_dir)
            staging = None
        finally:
            if staging is not None and staging.exists():
                shutil.rmtree(staging, ignore_errors=True)


# ── WorkPackage 子模式：wp-extract & wp-render（严格跨阶段门禁与脱敏） ───


def _parse_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in ("1", "true", "yes", "on")


def _require_run_id(request: Mapping[str, Any]) -> str:
    run_id = request.get("runId")
    if run_id is None or run_id == "":
        raise invalid("missing_run_id")
    if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 128 or any(
        unicodedata.category(char) in {"Cc", "Cs"} for char in run_id
    ):
        raise invalid("invalid_run_id")
    return run_id


def _snapshot_for_role(request: Mapping[str, Any], role: str) -> str | None:
    snapshot = _snapshot_binding(request, role)
    if snapshot is None:
        return None
    path = snapshot.get("snapshotPath") or snapshot.get("path")
    if not isinstance(path, str) or not path.strip():
        raise invalid("invalid_input_snapshot")
    return path


def _snapshot_binding(request: Mapping[str, Any], role: str) -> Mapping[str, Any] | None:
    snapshots = request.get("inputSnapshots")
    if snapshots is None:
        return None
    if not isinstance(snapshots, list):
        raise invalid("invalid_input_snapshots")
    matches = [sn for sn in snapshots if isinstance(sn, Mapping) and sn.get("role") == role]
    if len(matches) > 1:
        raise invalid("duplicate_input_snapshot")
    return matches[0] if matches else None


def _wp_slot_date_mismatch(request, values, business_date, baseline_date):
    for roles, expected, extra_key, date_key in (
        (("report_file", "tdc_report_file"), business_date, "tdc_business_date", "businessDate"),
        (("baseline_file", "tdc_baseline_file"), baseline_date, "tdc_baseline_date", "baselineDate"),
    ):
        declarations = [values.get(extra_key)]
        for role in roles:
            entry = _snapshot_binding(request, role) or {}
            declarations.extend(entry.get(key) for key in (date_key, "dataDate", "declaredDate", extra_key.removeprefix("tdc_")))
        for declared in declarations:
            if declared is None or declared == "":
                continue
            if expected is None or declared != expected.isoformat():
                return True
    return False


def _read_wp_request(req_path: str) -> dict[str, Any]:
    """Read a bounded workpackage request JSON from stdin ('-') or a verified local file."""
    limit = 2 * 1024 * 1024
    if req_path == "-":
        raw = sys.stdin.buffer.read(limit + 1)
        if not raw or len(raw) > limit:
            raise ValueError
    else:
        raw = read_file(check_local(Path(req_path)), limit)
    request = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(request, dict):
        raise ValueError
    return request


def _run_wp_extract(argv: list[str]) -> int:
    if "--request" not in argv or "--result" not in argv:
        sys.stderr.write("usage: wp-extract --request <req.json> --result <res.json>\n")
        return 2
    req_idx = argv.index("--request")
    res_idx = argv.index("--result")
    if req_idx + 1 >= len(argv) or res_idx + 1 >= len(argv):
        sys.stderr.write(f"{IDC_INPUT_ERROR}invalid_arguments\n")
        return 21
    req_path = argv[req_idx + 1]
    res_path = argv[res_idx + 1]
    try:
        request = _read_wp_request(req_path)
    except (OSError, UnicodeError, ValueError, Failure):
        sys.stderr.write(f"{IDC_INPUT_ERROR}invalid_request_json\n")
        return 21

    candidate_dir = request.get("candidateDir")
    try:
        if not isinstance(candidate_dir, str) or not candidate_dir.strip():
            raise ValueError
        check_path(Path(candidate_dir), directory=True)
    except (OSError, ValueError, Failure):
        sys.stderr.write(f"{IDC_INPUT_ERROR}invalid_candidate_dir\n")
        return 21

    vals = ((request.get("input") or {}).get("inputValues") or {}) if isinstance(request.get("input"), dict) else {}
    if not isinstance(vals, dict):
        sys.stderr.write(f"{IDC_INPUT_ERROR}invalid_input_values\n")
        return 21
    mode = str(vals.get("data_source_mode") or "auto").strip().lower() or "auto"
    project_raw = vals.get("project")
    bdate_raw = str(vals.get("business_date") or "").strip()
    base_date_raw = str(vals.get("baseline_date") or "").strip()
    data_root = str(vals.get("data_root") or "").strip() or None
    ws_project = str(vals.get("workspace_project") or "").strip() or None
    try:
        remind_limit = max(120, min(4000, int(str(vals.get("remind_limit_chars") or "700").strip() or "700")))
    except ValueError:
        remind_limit = 700

    try:
        if _parse_bool(vals.get("allow_excel_com")):
            raise invalid()
        run_id = _require_run_id(request)
        report_snap = _snapshot_for_role(request, "report_file")
        base_snap = _snapshot_for_role(request, "baseline_file")
        tdc_snap = _snapshot_for_role(request, "tdc_report_file")
        tdc_base_snap = _snapshot_for_role(request, "tdc_baseline_file")
        tdc_project_raw = vals.get("tdc_project")
        has_tdc_project = tdc_project_raw not in (None, "")
        has_tdc_slots = bool(tdc_snap or tdc_base_snap or has_tdc_project)
        config_dir = vals.get("config_dir")
        has_config = config_dir not in (None, "")
        if has_tdc_slots and (not report_snap or not tdc_snap or mode not in ("auto", "file")):
            raise invalid("binding_conflict")
        if has_tdc_slots and (bool(base_snap) != bool(tdc_base_snap)):
            raise invalid("baseline_pair_required")
        offline_options = None
        if has_tdc_slots:
            offline_options = {
                "tdc_input": tdc_snap,
                "tdc_baseline": tdc_base_snap,
                "tdc_project": sign_project_text(tdc_project_raw) if has_tdc_project else None,
            }
        conclusions_snap = _snapshot_for_role(request, "conclusions_file")
        if mode == "auto":
            mode = "file" if report_snap else "archive"
        if mode not in ("fixture", "file", "archive"):
            raise invalid("invalid_data_source_mode")
        if has_config and (mode != "file" or data_root or ws_project):
            raise invalid("binding_conflict")
        if conclusions_snap and mode != "file":
            raise invalid("artifact_options")
        if (base_snap or base_date_raw) and mode != "file":
            raise invalid("binding_conflict")
        if has_tdc_slots and (data_root or ws_project or not bdate_raw):
            raise invalid("binding_conflict")

        if mode == "fixture" and project_raw in (None, ""):
            project_raw = "DEMO-A"
        if project_raw is None or (isinstance(project_raw, str) and not project_raw.strip()):
            raise invalid("missing_project")
        project = sign_project_text(project_raw)
        if mode == "fixture" and project != "DEMO-A":
            raise invalid("fixture_project")

        today_bj = to_beijing(now_utc()).date()
        bdate = _date(bdate_raw) if bdate_raw else today_bj
        if bdate > today_bj:
            raise invalid("invalid_date")

        b_date = None
        if base_snap:
            if not base_date_raw:
                raise invalid("baseline_pair_required")
            b_date = _baseline_day(base_date_raw, "2.0" if has_tdc_slots or has_config else "1.0")
            if b_date >= bdate:
                raise invalid("invalid_baseline_date")
        elif base_date_raw:
            raise invalid("baseline_pair_required")
        if has_tdc_slots:
            offline_options["date_mismatch"] = _wp_slot_date_mismatch(request, vals, bdate, b_date)

        from .contract import Report, Request, Root

        root = Root(data_root, ws_project)
        params = Report(
            project=project, business_date=bdate, fixture=(mode == "fixture"),
            input_txt="__wp__.txt" if mode == "file" else None,
            baseline_txt="__wp_base__.txt" if base_snap else None,
            baseline_date=b_date, limit=50, charts=True, eml=False, out_dir="wp",
        )
        req_obj = Request("sign-daily.show", root, params)

        producer_state = "verified"
        if mode == "fixture":
            source, store, effective = fixture(bdate)
            raw = leaf("service").compose(
                store, source, leaf("service").Scope([project], []), region="演示区域",
                effective=effective, save_snapshot=False, today=bdate, status_gate_enabled=True,
            )
            raw["seedVersion"] = None
            raw["thresholds"] = THRESHOLDS
            raw["snapshotAt"] = None
            _gate(raw)
            scope = {"projects": [project], "departments": [], "watchlistOnly": False}
        elif mode == "file":
            if not report_snap:
                raise invalid("input_unavailable")
            config = None
            if has_config:
                aipro_settings.protect_write_path(config_dir, res_path)
                if "--host-result" in argv:
                    index = argv.index("--host-result") + 1
                    if index >= len(argv):
                        raise invalid()
                    aipro_settings.protect_write_path(config_dir, argv[index])
                config = aipro_settings.load_config(config_dir, out_dir=Path(candidate_dir))
                if offline_options is None:
                    offline_options = {}
            raw, scope = _compose_from_files(
                params, report_snap, base_snap,
                conclusions_file=conclusions_snap,
                workspace_relative=False,
                offline_options=offline_options,
                config=config,
            )
        else:
            data_source = resolve_data_source(root)
            producer_state = check_archive_producer(data_source, match_host_manifest=True)
            raw, scope = read_snapshot(
                data_source, (REPORTS, *FORM_TABLES),
                lambda tx: read_report(tx, project, bdate),
            )

        reply, thresholds = _project_aipro_sign_report(raw, scope, req_obj)
        if producer_state == "unverified_portable":
            reply["meta"]["warnings"].append("producer_unverified")
        summary_counts = _compute_summary_counts(reply["data"], reply["meta"], raw)
        chart_files = _collect_sign_artifacts(
            reply, raw, thresholds, Output(Path(candidate_dir), "wp"),
            want_charts=True, want_eml=False, want_rich_png=False,
            want_summary_md=False, want_remind=False, remind_limit=remind_limit,
            summary_counts=summary_counts,
        )
        full_owner_groups, _ = build_full_owner_groups(raw.get("flows", []), thresholds)
        sign_doc = {
            "schemaVersion": reply["schemaVersion"],
            "stage": "extract-sign",
            "role": "sign_report",
            "runId": run_id,
            "source": req_obj.source,
            "remindLimitChars": remind_limit,
            "thresholds": thresholds,
            "summaryCounts": summary_counts,
            "urgentItems": _compute_urgent_items(raw, thresholds),
            "fullOwnerGroups": full_owner_groups,
            "data": reply["data"],
            "meta": reply["meta"],
        }
        sign_doc["integrity"] = {"payloadSha256": _canonical_sha256(sign_doc)}
        sign_bytes = (json.dumps(sign_doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if len(sign_bytes) > BUDGETS["artifactBytes"]:
            raise Failure("blocked", "artifact_budget_exceeded")
        sign_rec = _file_record("sign_report", "sign_report.json", "application/json", sign_bytes)
        all_files = [sign_rec, *chart_files]
        if sum(f["bytes"] for f in all_files) > BUDGETS["artifactBytes"]:
            raise Failure("blocked", "artifact_budget_exceeded")
        by_name = {f["fileName"]: f for f in all_files}

        total = (reply["data"].get("summary") or {}).get("total") or {}
        summary_msg = (
            f"抽取完成：{project}（{bdate.isoformat()}）共 {total.get('flows', 0)} 份 / "
            f"{total.get('parts', 0)} 件，总签署率 {_format_rate(total.get('totalRate'))}，"
            f"待签责任人 {summary_counts['distinctOwnersTotal']} 人"
        )
        wp_result = {
            "summary": summary_msg,
            "artifacts": [
                {
                    "role": "sign_report", "label": "确定性签署日报台账", "path": "sign_report.json",
                    "mimeType": "application/json",
                    "bytes": by_name["sign_report.json"]["bytes"],
                    "sha256": by_name["sign_report.json"]["sha256"],
                },
                {
                    "role": "chart_external", "label": "图1 外区域会签未签单情况", "path": "external.svg",
                    "mimeType": "image/svg+xml",
                    "bytes": by_name["external.svg"]["bytes"],
                    "sha256": by_name["external.svg"]["sha256"],
                },
                {
                    "role": "chart_sections", "label": "图2 内部科室会签未签单情况", "path": "sections.svg",
                    "mimeType": "image/svg+xml",
                    "bytes": by_name["sections.svg"]["bytes"],
                    "sha256": by_name["sections.svg"]["sha256"],
                },
                {
                    "role": "chart_approval", "label": "图3 审批未签单情况", "path": "approval.svg",
                    "mimeType": "image/svg+xml",
                    "bytes": by_name["approval.svg"]["bytes"],
                    "sha256": by_name["approval.svg"]["sha256"],
                },
            ],
            "outputs": {
                "files": all_files,
                "project": project,
                "business_date": bdate.isoformat(),
                "flows": total.get("flows", 0),
                "owners": summary_counts["distinctOwnersTotal"],
                "owner_groups": summary_counts["ownerGroupsTotal"],
            },
        }
        try:
            with Path(res_path).open("x" if has_config else "w", encoding="utf-8") as stream:
                json.dump(wp_result, stream, ensure_ascii=False)
        except FileExistsError:
            raise invalid("output_exists") from None
        return 0
    except LookupError:
        sys.stderr.write(f"{IDC_INPUT_ERROR}scope_absent\n")
        return 11
    except Failure as failure:
        prefix = IDC_INPUT_ERROR if failure.status in _NON_RETRYABLE_WP_STATUSES else "runtime_error: "
        sys.stderr.write(f"{prefix}{failure.status}/{failure.code}\n")
        return EXIT.get(failure.status, 11)
    except Exception:
        sys.stderr.write("runtime_error: internal_error/unexpected_error\n")
        return 70


def _resolve_prior_path(raw_path: str, request: Mapping[str, Any]) -> Path:
    """Resolve an absolute or candidateDir-rooted relative priorArtifact path fail-closed."""
    if not isinstance(raw_path, str) or not raw_path.strip() or raw_path != raw_path.strip():
        raise invalid("unsafe_path")
    candidate = Path(raw_path)
    if candidate.is_absolute():
        return check_local(candidate)
    if candidate.drive or raw_path.startswith(("/", "\\")):
        raise invalid("unsafe_path")
    base_raw = request.get("candidateDir")
    if not isinstance(base_raw, str) or not base_raw.strip():
        raise invalid("unsafe_path")
    base_dir = check_local(Path(base_raw))
    check_path(base_dir, directory=True)
    parts = relative_parts(raw_path)
    target = check_local(base_dir.joinpath(*parts))
    base_prefix = os.path.normcase(str(base_dir).rstrip("\\/")) + os.sep
    if not os.path.normcase(str(target)).startswith(base_prefix):
        raise invalid("unsafe_path")
    check_path(target, directory=False)
    return target


def _read_prior_artifact(
    request: Mapping[str, Any],
    role: str,
    *,
    required: bool,
    expected_stage: str | None = None,
) -> tuple[bytes | None, Mapping[str, Any] | None]:
    """Read a strictly unique host-verified priorArtifact without candidateDir scanning fallback."""
    priors = request.get("priorArtifacts")
    if priors is None:
        matches: list[Mapping[str, Any]] = []
    elif not isinstance(priors, list):
        raise invalid("invalid_prior_artifacts")
    else:
        matches = [item for item in priors if isinstance(item, Mapping) and item.get("role") == role]

    if len(matches) > 1:
        raise invalid(f"duplicate_prior_{role}")
    if not matches:
        if required:
            raise invalid(f"missing_prior_{role}")
        return None, None

    entry = matches[0]
    if expected_stage is not None:
        if required:
            if entry.get("stageId") != expected_stage:
                raise Failure("blocked", "prior_stage_mismatch")
            if "stage" in entry and entry["stage"] != expected_stage:
                raise Failure("blocked", "prior_stage_mismatch")
        else:
            for key in ("stageId", "stage"):
                if key in entry and entry[key] != expected_stage:
                    raise Failure("blocked", "prior_stage_mismatch")

    raw_path = entry.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip() or raw_path != raw_path.strip():
        raise invalid(f"invalid_prior_{role}")
    try:
        resolved_path = _resolve_prior_path(raw_path, request)
        raw_bytes = read_file(resolved_path, BUDGETS["artifactBytes"])
    except (OSError, Failure):
        raise invalid(f"unreadable_prior_{role}") from None

    expected_bytes = entry.get("bytes")
    if expected_bytes is not None:
        if type(expected_bytes) is not int or len(raw_bytes) != expected_bytes:
            raise Failure("blocked", f"prior_integrity_mismatch_{role}")
    expected_sha = entry.get("sha256")
    if required or expected_sha is not None:
        if not isinstance(expected_sha, str) or not _SHA256_RE.fullmatch(expected_sha):
            raise Failure("blocked", f"prior_integrity_mismatch_{role}")
        if hashlib.sha256(raw_bytes).hexdigest() != expected_sha.lower():
            raise Failure("blocked", f"prior_integrity_mismatch_{role}")

    return raw_bytes, entry


def _validate_full_owner_groups(
    raw_groups: Any,
    counts: Mapping[str, int],
) -> list[dict[str, Any]]:
    if not isinstance(raw_groups, list) or len(raw_groups) > BUDGETS["rows"]:
        raise Failure("blocked", "sign_report_unverified")
    seen_groups: set[tuple[str, str | None]] = set()
    distinct_owners: set[str] = set()
    total_items = 0
    verified: list[dict[str, Any]] = []
    for group in raw_groups:
        if not isinstance(group, dict) or group.keys() != _OWNER_GROUP_KEYS:
            raise Failure("blocked", "sign_report_unverified")
        owner = group["owner"]
        area = group["area"]
        if not isinstance(owner, str) or identifier(owner) != owner:
            raise Failure("blocked", "sign_report_unverified")
        if area is not None and (not isinstance(area, str) or display(area) != area):
            raise Failure("blocked", "sign_report_unverified")
        gkey = (owner, area)
        if gkey in seen_groups:
            raise Failure("blocked", "sign_report_unverified")
        seen_groups.add(gkey)
        distinct_owners.add(owner)
        items = group["items"]
        if not isinstance(items, list):
            raise Failure("blocked", "sign_report_unverified")
        for count_key in ("flowCount", "total", "returned"):
            val = group[count_key]
            if type(val) is not int or val != len(items):
                raise Failure("blocked", "sign_report_unverified")
        total_items += len(items)
        if total_items > BUDGETS["rows"]:
            raise Failure("blocked", "sign_report_unverified")
        seen_serials: set[str] = set()
        for item in items:
            if not isinstance(item, dict) or item.keys() != _OWNER_ITEM_KEYS:
                raise Failure("blocked", "sign_report_unverified")
            serial = item["serial"]
            if serial is not None:
                if not isinstance(serial, str) or serial_identifier(serial) != serial or serial in seen_serials:
                    raise Failure("blocked", "sign_report_unverified")
                seen_serials.add(serial)
            stage = item["stage"]
            if stage is not None and (not isinstance(stage, str) or display(stage) != stage):
                raise Failure("blocked", "sign_report_unverified")
            days = item["days"]
            if days is not None and type(days) is not int:
                raise Failure("blocked", "sign_report_unverified")
            if any(type(item[flag]) is not bool for flag in ("addSign", "returned", "external")):
                raise Failure("blocked", "sign_report_unverified")
        verified.append(group)
    if (
        len(verified) != counts["ownerGroupsTotal"]
        or total_items != counts["ownerItemsTotal"]
        or len(distinct_owners) != counts["distinctOwnersTotal"]
    ):
        raise Failure("blocked", "sign_report_unverified")
    return verified


def _verify_sign_report_doc(
    sign_doc: Any, request: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, int], list[dict[str, Any]] | None]:
    req_run_id = _require_run_id(request)
    if not isinstance(sign_doc, dict):
        raise Failure("blocked", "sign_report_unverified")
    version = sign_doc.get("schemaVersion")
    if version not in ("1.0", "2.0"):
        raise Failure("blocked", "sign_report_unverified")
    if sign_doc.get("stage") != "extract-sign" or sign_doc.get("role") != "sign_report":
        raise Failure("blocked", "sign_report_unverified")

    if sign_doc.get("runId") != req_run_id:
        raise Failure("blocked", "sign_report_run_mismatch")

    data = sign_doc.get("data")
    meta = sign_doc.get("meta")
    if not isinstance(data, dict) or not isinstance(meta, dict):
        raise Failure("blocked", "sign_report_unverified")

    integrity = sign_doc.get("integrity")
    if not isinstance(integrity, dict):
        raise Failure("blocked", "sign_report_unverified")
    expected_digest = integrity.get("payloadSha256")
    if not isinstance(expected_digest, str) or not _SHA256_RE.fullmatch(expected_digest):
        raise Failure("blocked", "sign_report_unverified")
    payload = {key: val for key, val in sign_doc.items() if key != "integrity"}
    allowed_fields = (_SIGN_PAYLOAD_FIELDS_R7,) if version == "2.0" else (
        _SIGN_PAYLOAD_FIELDS_R6, _SIGN_PAYLOAD_FIELDS_R7,
    )
    if payload.keys() not in allowed_fields:
        raise Failure("blocked", "sign_report_unverified")
    try:
        digest = _canonical_sha256(payload)
    except (ValueError, UnicodeError):
        raise Failure("blocked", "sign_report_unverified") from None
    if digest != expected_digest.lower():
        raise Failure("blocked", "sign_report_integrity_mismatch")

    gates = data.get("gates")
    if (
        not isinstance(gates, dict)
        or gates.keys() != {"exportBlocked", "statusBlocked"}
        or any(value is not False for value in gates.values())
    ):
        raise Failure("blocked", "gate_unverified")

    summary = data.get("summary")
    if not isinstance(summary, dict) or not isinstance(summary.get("total"), dict):
        raise Failure("blocked", "sign_report_unverified")
    if version == "2.0":
        provenance = data.get("provenance")
        counts = provenance.get("sourceCounts") if isinstance(provenance, dict) else None
        if (
            not isinstance(counts, dict) or counts.keys() != aipro_dual.ROLES_SET
            or any(type(count) is not int or count < 0 for count in counts.values())
            or sum(counts.values()) != summary["total"].get("flows")
        ):
            raise Failure("blocked", "sign_report_unverified")
    if not isinstance(data.get("ownerGroups"), list):
        raise Failure("blocked", "sign_report_unverified")
    thresholds, urgent_items = sign_doc["thresholds"], sign_doc["urgentItems"]
    if (
        not isinstance(thresholds, dict) or thresholds.keys() != THRESHOLDS.keys()
        or any(type(value) is not int or not 1 <= value <= 365 for value in thresholds.values())
        or not isinstance(urgent_items, list) or len(urgent_items) > 32
        or any(not isinstance(item, dict) for item in urgent_items)
    ):
        raise Failure("blocked", "sign_report_unverified")
    try:
        business_day = _date(str(data.get("businessDate") or ""))
    except Failure:
        if version == "2.0":
            raise Failure("blocked", "sign_report_unverified") from None
        raise
    if version == "2.0" and (
        sign_doc["source"] != "txt" or meta.get("source") != "txt"
        or not aipro_dual.valid_evidence(data.get("provenance"), business_day)
        or data["provenance"]["projectBinding"]["canonical"] != data.get("project")
    ):
        raise Failure("blocked", "sign_report_unverified")

    raw_counts = sign_doc.get("summaryCounts")
    computed = _compute_summary_counts(data, meta)
    if isinstance(raw_counts, dict):
        for key in (
            "ownerGroupsTotal", "ownerGroupsReturned", "distinctOwnersTotal",
            "distinctOwnersReturned", "ownerItemsTotal", "ownerItemsReturned",
            "overdueTotal", "overdueReturned",
        ):
            if type(raw_counts.get(key)) is int and raw_counts[key] >= computed[key]:
                computed[key] = raw_counts[key]

    full_owner_groups: list[dict[str, Any]] | None = None
    if "fullOwnerGroups" in sign_doc:
        full_owner_groups = _validate_full_owner_groups(sign_doc["fullOwnerGroups"], computed)
    return data, meta, computed, full_owner_groups


def _run_wp_render(argv: list[str]) -> int:
    if "--request" not in argv or "--result" not in argv:
        sys.stderr.write("usage: wp-render --request <req.json> --result <res.json>\n")
        return 2
    req_idx = argv.index("--request")
    res_idx = argv.index("--result")
    if req_idx + 1 >= len(argv) or res_idx + 1 >= len(argv):
        sys.stderr.write(f"{IDC_INPUT_ERROR}invalid_arguments\n")
        return 21
    req_path = argv[req_idx + 1]
    res_path = argv[res_idx + 1]
    try:
        request = _read_wp_request(req_path)
    except (OSError, UnicodeError, ValueError, Failure):
        sys.stderr.write(f"{IDC_INPUT_ERROR}invalid_request_json\n")
        return 21

    candidate_dir = request.get("candidateDir")
    try:
        if not isinstance(candidate_dir, str) or not candidate_dir.strip():
            raise ValueError
        check_path(Path(candidate_dir), directory=True)
    except (OSError, ValueError, Failure):
        sys.stderr.write(f"{IDC_INPUT_ERROR}invalid_candidate_dir\n")
        return 21

    try:
        _require_run_id(request)
        sign_raw, _ = _read_prior_artifact(request, "sign_report", required=True, expected_stage="extract-sign")
        try:
            sign_doc = json.loads(sign_raw.decode("utf-8-sig"))
        except (UnicodeError, ValueError):
            raise Failure("blocked", "sign_report_unverified") from None
        data, meta, counts, full_owner_groups = _verify_sign_report_doc(sign_doc, request)

        nudge_plan = None
        src_mode = "规则兜底"
        try:
            nudge_raw, _ = _read_prior_artifact(request, "nudge_plan", required=False, expected_stage="draft-nudges")
            if nudge_raw is not None:
                loaded = json.loads(nudge_raw.decode("utf-8-sig"))
                clean_plan, ai_used = _sanitize_nudge_plan(loaded, data, owner_groups=full_owner_groups)
                if ai_used and clean_plan is not None:
                    nudge_plan = clean_plan
                    src_mode = "AI 催办口径"
        except (UnicodeError, ValueError, Failure):
            # 可选 AI 文案损坏或被拒时安全回退规则兜底；确定性台账已在上方严格门禁。
            nudge_plan = None
            src_mode = "规则兜底"

        vals = ((request.get("input") or {}).get("inputValues") or {}) if isinstance(request.get("input"), dict) else {}
        if not isinstance(vals, dict):
            vals = {}
        raw_limit = vals.get("remind_limit_chars") or sign_doc.get("remindLimitChars") or 700
        try:
            limit = max(120, min(4000, int(str(raw_limit).strip() or "700")))
        except ValueError:
            limit = 700

        partial_legacy = False
        if full_owner_groups is None:
            shown_groups = data.get("ownerGroups") or []
            shown_items = sum(len(g.get("items") or []) for g in shown_groups if isinstance(g, Mapping))
            partial_legacy = (
                len(shown_groups) < counts["ownerGroupsTotal"]
                or shown_items < counts["ownerItemsTotal"]
            )
        summary_md = render_sign_markdown(
            data, nudge_plan, meta=meta, counts=counts,
            full_owner_groups=full_owner_groups, partial_ledger_note=partial_legacy,
        )
        remind_txt = render_sign_remind(
            data, nudge_plan, limit=limit, meta=meta, counts=counts,
            thresholds=sign_doc["thresholds"], urgent_items=sign_doc["urgentItems"],
            full_owner_groups=full_owner_groups,
        )
        md_bytes = summary_md.encode("utf-8")
        rem_bytes = remind_txt.encode("utf-8")
        plan_bytes = (json.dumps({"source": src_mode, "plan": nudge_plan}, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if (
            len(md_bytes) > _SUMMARY_MD_MAX_BYTES
            or len(rem_bytes) > BUDGETS["chartBytes"]
            or len(plan_bytes) > BUDGETS["chartBytes"]
            or len(md_bytes) + len(rem_bytes) + len(plan_bytes) > BUDGETS["artifactBytes"]
        ):
            raise Failure("blocked", "artifact_budget_exceeded")
        md_rec = _file_record("summary_md", "3D单签署进展汇总.md", "text/markdown", md_bytes)
        rem_rec = _file_record("remind_txt", "remind.txt", "text/plain", rem_bytes)
        plan_rec = _file_record("nudge_plan_verified", "nudge_plan_verified.json", "application/json", plan_bytes)

        remind_stripped = remind_txt.rstrip("\n")
        summary_msg = (
            f"汇总完成：{data.get('project') or '—'}（{data.get('businessDate') or '—'}）"
            f"待签 {counts['distinctOwnersTotal']} 人 / 逾期 {counts['overdueTotal']} 单，"
            f"提醒文本 {len(remind_stripped)} 字符/{remind_stripped.count(chr(10)) + 1} 行（口径：{src_mode}）"
        )
        wp_result = {
            "summary": summary_msg,
            "artifacts": [
                {
                    "role": "summary_md", "label": "3D单签署进展汇总(Markdown)",
                    "path": "3D单签署进展汇总.md", "mimeType": "text/markdown",
                    "bytes": md_rec["bytes"], "sha256": md_rec["sha256"],
                },
                {
                    "role": "remind_txt", "label": "弹窗提醒文本",
                    "path": "remind.txt", "mimeType": "text/plain",
                    "bytes": rem_rec["bytes"], "sha256": rem_rec["sha256"],
                },
                {
                    "role": "nudge_plan_verified", "label": "已核验催办口径",
                    "path": "nudge_plan_verified.json", "mimeType": "application/json",
                    "bytes": plan_rec["bytes"], "sha256": plan_rec["sha256"],
                },
            ],
            "outputs": {
                "files": [md_rec, rem_rec, plan_rec],
                "owners": counts["distinctOwnersTotal"],
                "owner_groups": counts["ownerGroupsTotal"],
                "overdue": counts["overdueTotal"],
                "nudge_source": src_mode,
            },
        }
        Path(res_path).write_text(json.dumps(wp_result, ensure_ascii=False), encoding="utf-8")
        return 0
    except Failure as failure:
        prefix = IDC_INPUT_ERROR if failure.status in _NON_RETRYABLE_WP_STATUSES else "runtime_error: "
        sys.stderr.write(f"{prefix}{failure.status}/{failure.code}\n")
        return EXIT.get(failure.status, 13)
    except Exception:
        sys.stderr.write("runtime_error: internal_error/unexpected_error\n")
        return 70


def _run_config_op(argv: list[str]) -> int:
    if argv:
        return EXIT["invalid_request"]
    try:
        request = aipro_settings.decode_json(sys.stdin.buffer.read(aipro_settings.MAX_BYTES + 1))
        result_doc = aipro_settings.config_operation(request)
        code = 0
    except Failure as failure:
        result_doc = _config_op_error(failure.code, isinstance(failure, aipro_settings.ConfigConflict))
        code = EXIT[failure.status]
    except (ValueError, RecursionError):
        result_doc = _config_op_error("config_invalid")
        code = EXIT["invalid_request"]
    if isinstance(result_doc, bytes):
        sys.stdout.buffer.write(result_doc)
    else:
        sys.stdout.buffer.write(json.dumps(result_doc, ensure_ascii=False).encode("utf-8") + b"\n")
    return code


def _config_op_error(code, conflict=False):
    return {
        "previewDigest": None, "nextSettings": None, "diffSummary": {},
        "conflicts": [{"code": "duplicate_primary_key"}] if conflict else [], "errors": [{"code": code}],
    }


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "wp-extract":
        return _run_wp_extract(args[1:])
    if args and args[0] == "wp-render":
        return _run_wp_render(args[1:])
    if args and args[0] == "config-op":
        return _run_config_op(args[1:])
    return _run_cli_submode(args)


if __name__ == "__main__":
    raise SystemExit(main())
