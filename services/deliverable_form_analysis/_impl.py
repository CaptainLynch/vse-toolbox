"""Unified, redacted form snapshots and analysis for external deliverables.

The module contains pure normalization and aggregation helpers.  It does not
resolve credentials, acquire leases, or call an external service.
"""

from __future__ import annotations

from core.diagnostic_recording import emit, observed

import calendar
import hashlib
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from core.redaction import redact_sensitive_text
from core.report_contracts import (
    _TDC_DATA_MODEL_SOURCE_FIELDS,
    report_contracts,
    table_payload,
)
from core.report_cost_values import (
    COST_METRIC_LABELS,
    NCR_COST_LABELS as _NCR_COST_LABELS,
    parse_cost_value,
    sum_cost_metrics,
)
from core.section_rollup import (
    resolve_section,
    rollup_targets_in_order,
    unassigned_label,
)
from core import form_registry as _form_registry
from core.project_status_contracts import (
    find_deliverable_id_by_form_key,
    find_job_key_by_deliverable_id,
)
# 数模设计审核流程（D5）专属：项目件/架构件分组。其他交付物不引用本模块。
from services import data_model_attribution as _attribution
# D5 专属：车型 ↔ 架构件单的人工声明（方案 B）。
from services import data_model_vehicle_links as links

# 表单静态定义的唯一来源是 core/form_registry.py；以下旧变量名由它推导，
# 保持对既有调用方与测试的兼容。新增或调整表单只改 registry。
FORM_KEYS = _form_registry.FORM_KEYS

_REPORT_BY_FORM_KEY = {spec.form_key: spec.report for spec in _form_registry.FORMS}
_SOURCE_BY_FORM_KEY = {spec.form_key: spec.source for spec in _form_registry.FORMS}
_SHEET_NAMES_BY_FORM_KEY = {spec.form_key: list(spec.sheet_names) for spec in _form_registry.FORMS}
_STAGES_BY_REPORT = {spec.report: spec.stages for spec in _form_registry.FORMS}

_TEXT_LIMIT = 600
_CONTACT_INDEXES = {
    spec.report: spec.contact_indexes
    for spec in _form_registry.FORMS
    if spec.contact_indexes is not None
}
# NCR 费用标签常量已迁入 core/report_cost_values（费用解析单源），
# 顶部以旧名 `_NCR_COST_LABELS` 引用，历史消费者不受影响。
_NCR_PROGRESS_STAGE_DATE_LABELS = {
    "PE提交": ("PE填写", "PE提交"),
    "NCR管理员": ("NCR管理员",),
    "PE科室经理": ("PE科室经理",),
    "价值工程师": ("价值工程师",),
    "价值工程经理": ("价值工程经理",),
    "PE部门总监": ("PE部门总监",),
    "财务工程师": ("财务工程师",),
    "平台项目管理专家": ("平台项目管理专家",),
    "海外项目总监": ("海外项目总监",),
    "平台首席": ("平台首席",),
    "动力平台首席": ("动力平台首席",),
    "财务部总监": ("财务部总监",),
}
# 逾期判定天数（设计文档批准口径，可被 view/rows 的阈值参数覆盖）：
# - EWO：起草/编辑类阶段 stageDays=7 天；PROC=1 个自然月（lateDays=30 时
#   保持日历月语义，其余值按天差比较）；IMPL 只比较要求完成时间。
# - PAA：起草/编辑类 3 天；PROC 7 天；IMPL 只比较估计完成日期。
# - NCR 审批进度：前两个节点（NCR管理员、PE科室经理）3 天，其余节点 7 天。
# - 数模设计审核流程：审批中且申请日期滞留超过 7 天记为逾期。
# - SOR 定点流程：同口径，审批中且申请日期滞留超过 7 天记为逾期。
_TDC_OVERDUE_DWELL_DAYS = _form_registry.TDC_OVERDUE_DWELL_DAYS
_OVERDUE_RULES = {
    spec.report: dict(spec.overdue_rule)
    for spec in _form_registry.FORMS
    if spec.overdue_rule is not None
}
# 走"审批中滞留"逾期口径的 TDC 表单（不依赖阶段词表，见 classify_overdue）。
_TDC_DWELL_REPORTS = frozenset(spec.report for spec in _form_registry.FORMS if spec.dwell_overdue)
_NCR_STAGE_FIRST_TWO = frozenset({"NCR管理员", "PE科室经理"})
_OVERDUE_THRESHOLD_MIN = 0
_OVERDUE_THRESHOLD_MAX = 999
# 明细表默认展示的关键中文字段（与当前图表相关）。按表头标签解析为列
# 索引，缺失的标签自动跳过；NCR 明细必须默认可见六个成本字段与 EWO号。
_KEY_COLUMN_LABELS = {spec.report: spec.key_column_labels for spec in _form_registry.FORMS}
# 数模设计审核流程（TDC 47 列导出）的展示口径：
# - “重量（单件）”“零件合计”不在明细视图体现（列索引 12/13）；
# - 默认可见列以“最新审批记录”收尾（2026-09-29 生产反馈前为“EWO/SOR号”）；
# - 审批中滞留阈值见 _OVERDUE_RULES["tdc_data_model"]；
# - “已废弃”是终态，不计入未完成，也不参与逾期判定。
_TDC_HIDDEN_COLUMN_INDEXES = {"tdc_data_model": frozenset({12, 13})}
# 16 = 官方 47 列中去掉 12/13 后的前 16 列：默认可见列以「最新审批记录」(17) 收尾，
# 与交付物工作台（官方导出）的业务列对齐（2026-09-29 生产反馈：状态/最新审批记录不可见）。
_TDC_DEFAULT_VISIBLE_COUNT = 16
#: 双源合并的行级来源标记（保留键，不是契约列）与取值闭集。
SOURCE_SYSTEM_KEY = "_sourceSystem"
SOURCE_SYSTEMS = frozenset({"tdc", "ibom"})
_TDC_DEPRECATED_STATUS = "已废弃"
_TDC_DATA_MODEL_COMPLETED_STATUSES = frozenset(
    {"4", "已完成", "完成", "审批完成", "审批通过", "已归档", "归档", "已发布", "流程结束", "已生效"}
)
TDC_DATA_MODEL_COMPLETED_STATUSES = _TDC_DATA_MODEL_COMPLETED_STATUSES
# SOR 定点流程的审批状态口径：API 返回中英文混合（Completed/审批中），
# 统一归一化为中文；已完成/Completed 计为完成；已终止/已作废为终态，
# 不计入未完成，也不参与逾期判定。
_SOR_COMPLETED_STATUSES = frozenset({"已完成", "Completed"})
_SOR_TERMINAL_STATUSES = _form_registry.get_form("tdc_sor").terminal_statuses


def _normalize_sor_status(value: object) -> str:
    """Normalize SOR approval status (mixed EN/CN source values) to Chinese.

    兼容防御：同步行已由 ``flatten_sor_rows`` 扁平化为纯文本；这里再兜一层——
    若历史/异构行仍是嵌套对象，只取 ``name``（如「已完成」），不用数值形态
    （value/valueStr）推断完成语义。
    """
    if isinstance(value, Mapping):
        value = value.get("name")
    text = _safe_text(value, 120)
    return {"Completed": "已完成", "Terminated": "已终止", "Cancelled": "已作废"}.get(
        text, text
    )


@dataclass(frozen=True)
class FormSnapshotInput:
    """Sanitized snapshot payload passed from a collector to persistence."""

    form_key: str
    report_type: str
    source_run_id: int | None
    snapshot_at: str
    schema: Mapping[str, Any]
    rows: Sequence[Mapping[str, Any]]
    summary: Mapping[str, Any]
    charts: Mapping[str, Any]
    artifacts: Sequence[Mapping[str, Any]] = ()
    source: str = ""

    def __post_init__(self) -> None:
        if self.form_key not in FORM_KEYS:
            raise ValueError("unsupported deliverable form key")
        if self.report_type != _REPORT_BY_FORM_KEY[self.form_key]:
            raise ValueError("form key and report type do not match")
        if not isinstance(self.snapshot_at, str) or not self.snapshot_at.strip():
            raise ValueError("snapshot_at is required")
        if not isinstance(self.rows, Sequence) or isinstance(self.rows, (str, bytes)):
            raise ValueError("snapshot rows must be a sequence")

    def to_dict(self) -> dict[str, Any]:
        return {
            "formKey": self.form_key,
            "reportType": self.report_type,
            "sourceRunId": self.source_run_id,
            "snapshotAt": self.snapshot_at,
            "schema": dict(self.schema),
            "rows": [dict(row) for row in self.rows],
            "summary": dict(self.summary),
            "charts": dict(self.charts),
            "artifacts": [dict(item) for item in self.artifacts],
            "source": self.source,
        }


def _report_type(form_key: str) -> str:
    try:
        return _REPORT_BY_FORM_KEY[form_key]
    except KeyError as exc:
        raise KeyError(form_key) from exc


def _safe_text(value: object, limit: int = _TEXT_LIMIT) -> str:
    if value is None:
        return ""
    return str(redact_sensitive_text(value, limit=limit)).strip()


def _mask_contact(value: object) -> str:
    text = _safe_text(value, 80)
    digits = re.sub(r"\D", "", text)
    if len(digits) >= 8:
        return f"{digits[:3]}****{digits[-4:]}"
    return "[contact masked]" if text else ""


def _parse_date(value: object) -> date | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    match = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if match is None:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def _date_text(value: object) -> str | None:
    parsed = _parse_date(value)
    return parsed.isoformat() if parsed else None


def _parse_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        parsed_date = _parse_date(text)
        return (
            datetime.combine(parsed_date, datetime.min.time(), tzinfo=timezone.utc)
            if parsed_date
            else None
        )
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _number(value: object) -> float | None:
    """数值解析统一走 core/report_cost_values.parse_cost_value（G34 单源）。

    语义与历史实现逐位一致：None/布尔 → None；数值类型直转 float；
    字符串去千分位与首尾空白后 float()，空串/非数 → None。
    """
    return parse_cost_value(value)


def _clean_value(value: object, *, contact: bool = False) -> object | None:
    if value is None:
        return None
    if contact:
        masked = _mask_contact(value)
        return masked or None
    if isinstance(value, (int, float, bool)):
        return value
    text = _safe_text(value, 1000)
    return text or None


def _source_value(
    row: Mapping[str, object],
    *keys: str,
) -> object | None:
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return None


def _normalize_stage(value: object) -> str:
    text = re.sub(r"\s+", "", str(value or "")).upper()
    aliases = {
        "CLOZ": "CLOSE",
        "CLOSE": "CLOSE",
        "关闭": "CLOSE",
        "已关闭": "CLOSE",
        "已完成": "CLOSE",
        "完成": "CLOSE",
        "审批完成": "CLOSE",
        "DRAFT1": "DRAFT1",
        "DRAFT2": "DRAFT2",
        "EDIT": "EDIT",
        "EDIT1": "EDIT1",
        "EDIT2": "EDIT2",
        "APPRL1": "PROC",
        "APPRL2": "PROC",
        "PROC": "PROC",
        "IMPL": "IMPL",
        "PE提交": "PE提交",
        "NCR管理员": "NCR管理员",
        "NCR管理员审核": "NCR管理员",
        "PE科室经理": "PE科室经理",
        "PE科室经理审核": "PE科室经理",
        "价值工程师": "价值工程师",
        "价值工程师审核": "价值工程师",
        "价值工程经理": "价值工程经理",
        "价值工程经理审核": "价值工程经理",
        "PE部门总监": "PE部门总监",
        "PE部门总监审批": "PE部门总监",
        "PE部门总监审核": "PE部门总监",
        "财务工程师": "财务工程师",
        "财务工程师审核": "财务工程师",
        "平台项目管理专家": "平台项目管理专家",
        "平台项目管理专家审核": "平台项目管理专家",
        "海外项目总监": "海外项目总监",
        "海外项目总监批准": "海外项目总监",
        "平台首席": "平台首席",
        "平台首席批准": "平台首席",
        "动力平台首席": "动力平台首席",
        "动力平台首席批准": "动力平台首席",
        "财务部总监": "财务部总监",
        "财务总监批准": "财务部总监",
    }
    if text in aliases:
        return aliases[text]
    for alias, normalized in sorted(aliases.items(), key=lambda item: len(item[0]), reverse=True):
        if alias and text.startswith(alias):
            return normalized
    return str(value or "").strip()


def _normalize_tdc_status(value: object) -> str:
    """Normalize TDC list/status codes before deriving completion metrics.

    现场证据（2026-09-29 内网 HAR + 官方导出样本对照）：数模列表行状态为数字码，
    "2"=审批中、"4"=已完成；未入表的码原样透传（诚实渲染，禁止猜测）。
    """
    text = _safe_text(value, 120)
    return {"2": "审批中", "4": "已完成"}.get(text, text)


TDC_SYNC_EXCLUDED_STATUSES = frozenset({"已废弃", "已撤回"})
#: 数模设计审核流程额外剔除「取消」：iBOM 的终态作废（APP_FORM_STATUS，2026-11-19 实测），与 TDC 的已废弃同义。
#: 只用于数模；SOR 的状态口径不变（评审 2026-11-20）。
DATA_MODEL_SYNC_EXCLUDED_STATUSES = TDC_SYNC_EXCLUDED_STATUSES | {"取消"}


def normalize_tdc_report_status(report: str, value: object) -> str:
    """连接器同步范围判定用的状态文本归一（与表单分析同一套映射，禁止第二套口径）。

    SOR 行状态为文本（兼容防御：嵌套对象只取 name）；数模行为数字码
    （"2"=审批中、"4"=已完成，未映射码透传）。范围剔除只对已证实映射的
    文本生效——未映射码既不显示为文本也不会被误剔（2026-09-29 顾问裁决 A 案）。
    """
    if report == "sor":
        return _normalize_sor_status(value)
    if report == "data_model":
        return _normalize_tdc_status(value)
    return str(value or "").strip()


def _add_months(value: date, months: int) -> date:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, min(value.day, calendar.monthrange(year, month)[1]))


def _snapshot_date(snapshot_at: object) -> date | None:
    parsed = _parse_datetime(snapshot_at)
    return parsed.date() if parsed else _parse_date(snapshot_at)


def classify_overdue(
    form_key: str,
    row: Mapping[str, object],
    *,
    snapshot_at: object,
    stage_days: int | None = None,
    late_days: int | None = None,
) -> str:
    """Return on_time, overdue, unknown, or not_applicable.

    ``stage_days``/``late_days`` override the approved per-report defaults
    (see ``_OVERDUE_RULES``).  EWO PROC keeps the calendar-month rule when the
    effective late value is the default 30 days; any other value compares by
    plain day difference.
    """
    report = _report_type(form_key)
    rules = _OVERDUE_RULES.get(report) or {}
    effective_stage_days = (
        int(stage_days) if stage_days is not None else int(rules.get("stageDays", 7))
    )
    effective_late_days = (
        int(late_days) if late_days is not None else int(rules.get("lateDays", 7))
    )
    if report == "ncr_detail":
        return "not_applicable"
    if report in _TDC_DWELL_REPORTS:
        # TDC 表单的阶段维度不与审批阶段词表对应（数模=项目/车型，
        # SOR=车型项目），可能为空或与词表冲突；逾期只取决于状态与
        # 申请日期滞留天数，因此必须在通用 stage 守卫之前判定。
        status = (
            _normalize_sor_status(row.get("status"))
            if report == "tdc_sor"
            else _normalize_tdc_status(row.get("status"))
        )
        terminal = (
            _SOR_TERMINAL_STATUSES if report == "tdc_sor" else {_TDC_DEPRECATED_STATUS}
        )
        if (
            row.get("isCompleted")
            or status in terminal
            or _normalize_stage(status) == "CLOSE"
            or (report == "tdc_data_model" and str(status or "").strip() in _TDC_DATA_MODEL_COMPLETED_STATUSES)
        ):
            return "not_applicable"
        current = _snapshot_date(snapshot_at)
        start_date = _parse_date(row.get("stageStart"))
        if current is None or start_date is None:
            return "unknown"
        return (
            "overdue"
            if current > start_date + timedelta(days=effective_stage_days)
            else "on_time"
        )
    stage = _normalize_stage(row.get("stage"))
    if not stage or stage == "CLOSE":
        return "not_applicable"
    current = _snapshot_date(snapshot_at)
    if current is None:
        return "unknown"
    end_date = _parse_date(row.get("stageEnd")) or current
    start_date = _parse_date(row.get("stageStart"))
    planned_date = _parse_date(row.get("plannedDate"))
    if report == "ewo":
        if stage in {"DRAFT1", "DRAFT2", "EDIT1", "EDIT2"}:
            if start_date is None:
                return "unknown"
            return (
                "overdue"
                if end_date > start_date + timedelta(days=effective_stage_days)
                else "on_time"
            )
        if stage == "PROC":
            if start_date is None:
                return "unknown"
            if effective_late_days == _OVERDUE_RULES["ewo"]["lateDays"]:
                threshold = _add_months(start_date, 1)
            else:
                threshold = start_date + timedelta(days=effective_late_days)
            return "overdue" if end_date > threshold else "on_time"
        if stage == "IMPL":
            if planned_date is None:
                return "unknown"
            return "overdue" if current > planned_date else "on_time"
        return "unknown"
    if report == "paa":
        if stage in {"DRAFT1", "DRAFT2", "EDIT"}:
            if start_date is None:
                return "unknown"
            return (
                "overdue"
                if end_date > start_date + timedelta(days=effective_stage_days)
                else "on_time"
            )
        if stage == "PROC":
            if start_date is None:
                return "unknown"
            return (
                "overdue"
                if end_date > start_date + timedelta(days=effective_late_days)
                else "on_time"
            )
        if stage == "IMPL":
            if planned_date is None:
                return "unknown"
            return "overdue" if current > planned_date else "on_time"
        return "unknown"
    if report == "ncr_progress":
        if start_date is None:
            return "unknown"
        days = (
            effective_stage_days
            if stage in _NCR_STAGE_FIRST_TWO
            else effective_late_days
        )
        return "overdue" if end_date > start_date + timedelta(days=days) else "on_time"
    return "unknown"


def form_definition(form_key: str) -> dict[str, Any]:
    """Return a copy of the allowlisted form schema for one form key."""
    report = _report_type(form_key)
    contract = report_contracts()[report]
    table = table_payload(report, [])
    raw_columns = table["columns"]
    if not isinstance(raw_columns, Sequence) or isinstance(raw_columns, (str, bytes)):
        raise ValueError("form table columns are invalid")
    columns = [dict(column) for column in raw_columns if isinstance(column, Mapping)]
    hidden_indexes = _TDC_HIDDEN_COLUMN_INDEXES.get(report, frozenset())
    if hidden_indexes:
        columns = [
            column
            for column in columns
            if int(column.get("index", -1)) not in hidden_indexes
        ]
    if report == "ncr_detail":
        # NCR 明细第 5 行是车型矩阵表头；基础字段和成本字段位于第 1 行。
        # 多级表头仍完整返回，列的稳定识别名使用第 1 行字段名。
        base_headers = contract["headerRows"][0]
        for column in columns:
            index = int(column["index"])
            base_label = str(base_headers[index] or "").strip()
            if base_label:
                column["label"] = base_label
                column["baseLabel"] = base_label
    for column in columns:
        column["filterable"] = bool(
            str(column.get("label") or "").strip()
        )
        column["chartable"] = bool(
            column.get("sourceFields") or str(column.get("label") or "").strip()
        )
    key_labels = list(_KEY_COLUMN_LABELS.get(report, ()))
    label_to_index = {
        str(column.get("label") or "").strip(): int(column.get("index", -1))
        for column in columns
    }
    key_columns = [
        label_to_index[label]
        for label in key_labels
        if label in label_to_index and label_to_index[label] >= 0
    ]
    filter_fields = [
        "keyword",
        "status",
        "department",
        "section",
        "model",
        "stage",
        "dateStart",
        "dateEnd",
    ]
    if report in _RELATION_FIELD_BY_REPORT:
        filter_fields.append("relationEwo")
    rules = _OVERDUE_RULES.get(report)
    # 阶段码 → 展示名的单一来源（core.form_registry.FormSpec.stage_labels）。
    # 前端阶段列只读 schema.stageLabels，缺失时回退原码，不另写一份文案表。
    form_spec = _form_registry.FORMS_BY_KEY.get(form_key) or next(
        (item for item in _form_registry.FORMS if item.report == report), None
    )
    stage_labels = dict(form_spec.stage_labels) if form_spec is not None else {}
    definition = {
        "formKey": form_key,
        "reportType": report,
        "sheetNames": list(_SHEET_NAMES_BY_FORM_KEY[form_key]),
        "headerRows": contract["headerRows"],
        "dataHeaderRow": int(contract.get("dataHeaderRow", 0)),
        "columns": columns,
        "defaultVisibleCount": (
            _TDC_DEFAULT_VISIBLE_COUNT
            if report in _TDC_HIDDEN_COLUMN_INDEXES
            else int(contract["defaultVisibleCount"])
        ),
        "keyColumns": key_columns,
        "filterFields": filter_fields,
        "chartFields": list(_STAGES_BY_REPORT[report]),
        "stageLabels": stage_labels,
    }
    if rules:
        if report in _TDC_DWELL_REPORTS:
            definition["overdueRules"] = {
                "stageDays": int(rules["stageDays"]),
                "lateDays": int(rules["lateDays"]),
                "stageLabel": "审批中（申请日期起）",
                "lateLabel": "审批中滞留",
                "note": (
                    "已完成/已终止=完成；申请日期缺失=未判定"
                    if report == "tdc_sor"
                    else "已完成/已废弃=完成；申请日期缺失=未判定"
                ),
            }
        else:
            definition["overdueRules"] = {
                "stageDays": int(rules["stageDays"]),
                "lateDays": int(rules["lateDays"]),
                "stageLabel": (
                    "起草/编辑阶段"
                    if report in {"ewo", "paa"}
                    else "前两个节点（NCR管理员 / PE科室经理）"
                ),
                "lateLabel": (
                    "PROC 阶段"
                    if report in {"ewo", "paa"}
                    else "后续审批节点"
                ),
                "note": (
                    "IMPL 只比较要求完成时间；CLOSE=完成；日期缺失=未判定"
                    if report == "ewo"
                    else (
                        "IMPL 只比较估计完成日期；CLOSE=完成；日期缺失=未判定"
                        if report == "paa"
                        else "财务总监批准=审批完成；节点日期缺失=未判定"
                    )
                ),
            }
    return definition


# 只有以源键命名的 TDC 列表报表才谈得上"某个键上游不返回"；工作簿位置行与
# ARAS 中文标签行的键不在同一套词表里，误判会把整表标成"源端不提供"。
_SOURCE_KEY_REPORTS = frozenset({"tdc_data_model", "tdc_sor"})


def source_absent_indexes(
    form_key: str,
    rows: Sequence[Mapping[str, Any]],
) -> tuple[int, ...]:
    """位置列中「上游完全未提供」的列下标（三态降级判据的取值来源）。

    判据是**键缺失**而不是值为空：某位置的全部候选源字段在快照原始行里都不存在，
    该列才显示"源端不提供"；键存在但值为空是真实空值，不得误标。
    （生产 2026-09-28：SOR 列表接口不返回 deptName/sectionName/latestCompletedNode 等键，
    而 sorPartNo 返回但值为空——两者必须区分。）

    两道护栏：非源键报表直接返回空集；整份快照里一个候选键都没出现时也返回空集
    （说明这批行不是这套键命名，而不是"上游全不给"）。
    """
    if _report_type(form_key) not in _SOURCE_KEY_REPORTS:
        return ()
    columns = form_definition(form_key).get("columns")
    if not isinstance(columns, Sequence) or isinstance(columns, (str, bytes)):
        return ()
    candidates: dict[int, tuple[str, ...]] = {}
    for column in columns:
        if not isinstance(column, Mapping):
            continue
        index = column.get("index")
        names = column.get("sourceFields")
        if not isinstance(index, int):
            continue
        if not isinstance(names, Sequence) or isinstance(names, (str, bytes)):
            continue
        resolved = tuple(str(name) for name in names if str(name))
        if resolved:
            candidates[index] = resolved
    present = {
        str(key)
        for row in rows
        if isinstance(row, Mapping)
        for key in row
    }
    vocabulary = {name for names in candidates.values() for name in names}
    if not vocabulary or not (vocabulary & present):
        return ()
    return tuple(
        sorted(
            index
            for index, names in candidates.items()
            if not (set(names) & present)
        )
    )


def _positional_value(
    values: Sequence[object],
    definition: Mapping[str, Any],
    label: str,
) -> object | None:
    for column in definition["columns"]:
        if str(column.get("label") or "").strip() == label:
            index = int(column["index"])
            return values[index] if index < len(values) else None
    return None


def _positional_value_any(
    values: Sequence[object],
    definition: Mapping[str, Any],
    labels: Sequence[str],
) -> object | None:
    for label in labels:
        value = _positional_value(values, definition, label)
        if value not in (None, ""):
            return value
    return None


def _stage_date_from_mapping(
    row: Mapping[str, object],
    stage: str,
) -> object | None:
    normalized_stage = stage.casefold().replace("_", "")
    for key, value in row.items():
        key_text = str(key).casefold().replace("_", "")
        if normalized_stage in key_text and any(
            marker in key_text for marker in ("date", "time", "日期", "时间", "到达")
        ):
            if "days" not in key_text and "duration" not in key_text:
                parsed = _date_text(value)
                if parsed:
                    return parsed
    return None


def _dimensions_from_mapping(
    report: str,
    row: Mapping[str, object],
) -> tuple[dict[str, str], dict[str, object]]:
    department: object | None
    section: object | None
    model: object | None
    status: object | None
    stage: str
    submitted: object | None
    planned: object | None
    contact: object | None
    stage_start: object | None
    ncr_number: object | None = None
    if report == "tdc_data_model":
        # TDC UWF 列表 JSON（键名见 core.report_contracts 源字段映射）。
        department = ""
        section = _source_value(row, "department")
        model = _source_value(row, "publishProperty", "publishingProperties")
        raw_status = _source_value(row, "status", "flowStatus", "流程状态")
        status = _normalize_tdc_status(raw_status)
        stage = _normalize_stage(_source_value(row, "projectModel"))
        submitted = _source_value(row, "requestDate")
        planned = None
        contact = None
        stage_start = _date_text(submitted)
    elif report == "tdc_sor":
        # SOR 列表 JSON（键名见 core.report_contracts 源字段映射）。
        department = _source_value(row, "deptName", "department")
        section = _source_value(row, "sectionName", "section")
        model = _source_value(row, "processType", "bizName", "type")
        status = _normalize_sor_status(
            _source_value(row, "processInstanceStatus", "approvalStatus")
        )
        stage = _normalize_stage(_source_value(row, "carTypeProject"))
        submitted = _source_value(row, "startTime", "applicationStart")
        planned = None
        contact = None
        stage_start = _date_text(submitted)
    elif report == "ewo":
        department = _source_value(row, "_department", "_rsp_department")
        section = _source_value(row, "_rsp_smt", "_section")
        model = _source_value(row, "_modelinfo", "modelInfo")
        status = _source_value(row, "state", "current_state__name")
        stage = _normalize_stage(status)
        submitted = _source_value(row, "_submit_time", "submit_date")
        planned = _source_value(row, "_required_date", "required_date")
        contact = _source_value(row, "_rsp_phone", "phone")
        stage_start = _stage_date_from_mapping(row, "DRAFT1")
    else:
        department = _source_value(row, "_department", "_pe_tdc_department")
        section = _source_value(row, "_pe_tdc_smt", "_requester_smt")
        model = _source_value(row, "_vehicles", "_modelinfo")
        status = _source_value(row, "state", "current_state__name")
        stage = _normalize_stage(status)
        submitted = _source_value(row, "_submit_date", "submit_date")
        planned = _source_value(row, "_est_cmpl_date", "estimated_complete_date")
        contact = _source_value(row, "_requester_phone", "_pe_tdc_phone")
        stage_start = _stage_date_from_mapping(row, "DRAFT1")
        if report in {"ncr_progress", "ncr_detail"}:
            ncr_number = _source_value(
                row,
                "_ncr_no",
                "ncr_no",
                "ncrNumber",
                "NCR编号",
            )
    dimensions = {
        "department": _safe_text(department, 160),
        "section": _safe_text(section, 160),
        "model": _safe_text(model, 160),
        "status": _safe_text(status, 120),
        "stage": stage,
    }
    if report == "tdc_data_model":
        # 与位置行口径保持一致：JSON 快照同样带项目件/架构件归集维度。
        dimensions.update(
            _attribution.dimension_fields(_source_value(row, "projectModel"))
        )
    if report in {"ncr_progress", "ncr_detail"}:
        normalized_ncr_number = _safe_text(ncr_number, 200)
        if normalized_ncr_number:
            dimensions["ncrNumber"] = normalized_ncr_number
    dates = {
        "submittedDate": _date_text(submitted),
        "plannedDate": _date_text(planned),
        "contact": _mask_contact(contact),
        "stageStart": stage_start,
    }
    if report == "tdc_sor":
        dates["isCompleted"] = status in _SOR_COMPLETED_STATUSES
    elif report == "tdc_data_model":
        raw_str = str(raw_status or "").strip()
        norm_str = str(status or "").strip()
        dates["isCompleted"] = (
            raw_str in _TDC_DATA_MODEL_COMPLETED_STATUSES
            or norm_str in _TDC_DATA_MODEL_COMPLETED_STATUSES
        )
    return dimensions, dates


def _dimensions_from_ncr(
    report: str,
    values: Sequence[object],
    definition: Mapping[str, Any],
) -> tuple[dict[str, str], dict[str, object]]:
    status = _positional_value(values, definition, "状态")
    section = _positional_value(values, definition, "区域")
    model = _positional_value(values, definition, "项目")
    current_node = _positional_value_any(
        values,
        definition,
        ("当前节点", "当前节点及通知时间"),
    )
    stage = _normalize_stage(current_node or status)
    submitted = _positional_value(values, definition, "提交日期")
    planned = (
        _positional_value(values, definition, "估计完成日期")
        if report == "ncr_detail"
        else None
    )
    completed = _safe_text(
        _positional_value(values, definition, "是否审批完成"),
        40,
    )
    is_completed = _normalize_stage(status) == "CLOSE" or completed == "是"
    if is_completed:
        # NCR 的财务部总监审批完成是流程完成标志；完成字段优先于
        # 当前节点文本，避免“已完成”记录落在未注册的自定义节点上。
        stage = "CLOSE"
    dimensions = {
        "department": "",
        "section": _safe_text(section, 160),
        "model": _safe_text(model, 160),
        "status": _safe_text(status, 120),
        "stage": stage,
    }
    ncr_number = _safe_text(
        _positional_value(values, definition, "NCR编号"),
        200,
    )
    if ncr_number:
        dimensions["ncrNumber"] = ncr_number
    return (
        dimensions,
        {
            "submittedDate": _date_text(submitted),
            "plannedDate": _date_text(planned),
            "stageStart": _date_text(
                _positional_value(values, definition, "PE填写")
            ) if report == "ncr_progress" else None,
            "isCompleted": is_completed,
        },
    )


def _dimensions_from_tdc(
    values: Sequence[object],
    definition: Mapping[str, Any],
) -> tuple[dict[str, str], dict[str, object]]:
    """数模设计审核流程 47 列位置行的维度提取。

    维度口径：项目状态页签 ← 项目/车型（stage），部门状态页签 ← 部门
    （section），发布属性仅作筛选（model）；申请日期同时作为提交日期
    与逾期判定起点。

    另追加 D5 专属的归集维度（``dataSource`` / ``vehicle`` / ``attribution``
    / ``archPlatform``）：架构件的「项目/车型」是架构平台代号，必须借
    SOR 号或流水单号才能落回车型；落不回时进平台池。``stage`` 保持原值
    不变，旧筛选与历史对照继续可用。
    """
    submitted = _positional_value(values, definition, "申请日期")
    raw_status = _positional_value_any(
        values, definition, ("状态", "流程状态", "status", "flowStatus")
    )
    status = _normalize_tdc_status(raw_status)
    raw_str = str(raw_status or "").strip()
    norm_str = str(status or "").strip()
    is_completed = (
        raw_str in _TDC_DATA_MODEL_COMPLETED_STATUSES
        or norm_str in _TDC_DATA_MODEL_COMPLETED_STATUSES
    )
    project_model = _positional_value(values, definition, "项目/车型")
    attribution = _attribution.dimension_fields(project_model)
    return (
        {
            "department": "",
            "section": _safe_text(
                _positional_value(values, definition, "部门"), 160
            ),
            "model": _safe_text(
                _positional_value(values, definition, "发布属性"), 160
            ),
            "status": status,
            "stage": _normalize_stage(project_model),
            **attribution,
        },
        {
            "submittedDate": _date_text(submitted),
            "plannedDate": None,
            "stageStart": _date_text(submitted),
            "isCompleted": is_completed,
        },
    )


def _dimensions_from_sor(
    values: Sequence[object],
    definition: Mapping[str, Any],
) -> tuple[dict[str, str], dict[str, object]]:
    """SOR 定点流程 15 列位置行的维度提取。

    维度口径：车型项目页签 ← 车型项目（stage），科室状态页签 ← 科室
    （section），部门入库不上图，类型仅作筛选（model）；申请日期同时作为
    提交日期与逾期判定起点；审批状态“已完成/Completed”计为完成。
    """
    submitted = _positional_value(values, definition, "申请日期")
    status = _normalize_sor_status(_positional_value(values, definition, "审批状态"))
    return (
        {
            "department": _safe_text(
                _positional_value(values, definition, "部门"), 160
            ),
            "section": _safe_text(
                _positional_value(values, definition, "科室"), 160
            ),
            "model": _safe_text(_positional_value(values, definition, "类型"), 160),
            "status": status,
            "stage": _normalize_stage(
                _positional_value(values, definition, "车型项目")
            ),
        },
        {
            "submittedDate": _date_text(submitted),
            "plannedDate": None,
            "stageStart": _date_text(submitted),
            "isCompleted": status in _SOR_COMPLETED_STATUSES,
        },
    )


def _workflow_dates_from_values(
    report: str,
    stage: str,
    values: Sequence[object],
    definition: Mapping[str, Any],
) -> dict[str, str | None]:
    """Resolve the current stage arrival and next-stage end dates."""
    if report == "ncr_detail" or not stage:
        return {"stageStart": None, "stageEnd": None}
    if report in _TDC_DWELL_REPORTS:
        # TDC 表单的阶段起点（申请日期）由维度提取给出；无后续阶段到达日。
        return {"stageStart": None, "stageEnd": None}
    if report == "ncr_progress":
        stage_index = (
            _STAGES_BY_REPORT[report].index(stage)
            if stage in _STAGES_BY_REPORT[report]
            else -1
        )

        def ncr_arrival(stage_name: str) -> str | None:
            labels = _NCR_PROGRESS_STAGE_DATE_LABELS.get(stage_name, ())
            return _date_text(_positional_value_any(values, definition, labels))

        stage_start = ncr_arrival(stage)
        next_stage = (
            _STAGES_BY_REPORT[report][stage_index + 1]
            if 0 <= stage_index < len(_STAGES_BY_REPORT[report]) - 1
            else ""
        )
        return {
            "stageStart": stage_start,
            "stageEnd": ncr_arrival(next_stage) if next_stage else None,
        }
    stages = _STAGES_BY_REPORT[report]
    source_stage_names = [stage]
    if report == "paa" and stage == "PROC":
        source_stage_names = ["PROC", "APPRL1", "APPRL2"]

    def arrival(names: Sequence[str]) -> str | None:
        labels = [f"到达{name}的日期" for name in names]
        if report == "ewo" and names == ["CLOSE"]:
            labels.append("CLOZ的日期")
        if report == "paa" and names == ["CLOSE"]:
            labels.append("CLOZ的日期")
        return _date_text(_positional_value_any(values, definition, labels))

    try:
        stage_index = stages.index(stage)
    except ValueError:
        stage_index = -1
    next_names = (
        [stages[stage_index + 1]]
        if 0 <= stage_index < len(stages) - 1
        else []
    )
    return {
        "stageStart": arrival(source_stage_names),
        "stageEnd": arrival(next_names) if next_names else None,
    }


def _cost_from_values(
    values: Sequence[object],
    definition: Mapping[str, Any],
) -> dict[str, Any]:
    cost: dict[str, Any] = {}
    for group, labels in _NCR_COST_LABELS.items():
        cost[group] = {
            name: _number(_positional_value(values, definition, label))
            for name, label in labels.items()
        }
    actual = cost["vehicleChange"]["actual"]
    if actual is None:
        direction = "unknown"
    elif actual > 0:
        direction = "increase"
    elif actual < 0:
        direction = "decrease"
    else:
        direction = "unchanged"
    cost["vehicleChangeDirection"] = direction
    return cost


def _safe_values(
    report: str,
    values: Sequence[object],
) -> list[object | None]:
    contact_indexes = set(_CONTACT_INDEXES.get(report, ()))
    normalized = [
        _clean_value(value, contact=index in contact_indexes)
        for index, value in enumerate(values)
    ]
    if report == "tdc_data_model" and len(normalized) > 46:
        normalized[46] = _normalize_tdc_status(normalized[46])
    return normalized


def _tdc_header_mapping_values(
    row: Mapping[str, object],
    definition: Mapping[str, Any],
) -> list[object] | None:
    """Restore positional TDC values from an official Chinese-header row."""
    headers = definition.get("headerRows", [[]])[0]
    if not isinstance(headers, Sequence) or isinstance(headers, (str, bytes)):
        return None
    header_names = [str(header or "").strip() for header in headers]
    if not any(name and name in row for name in header_names):
        return None
    return [row.get(name) if name else None for name in header_names]


def _duplicate_data_header_labels(definition: Mapping[str, Any]) -> tuple[str, ...]:
    """数据表头里重复的非空标签（按首次出现顺序，同名只列一次）。

    NCR 审批进度的数据表头有 11 个角色标签各出现两次（`办理时间` 与 `执行人`
    两个合并父表头块）。对这类"一个标签名对应多个列"的表头，仅靠标签键无法
    无损还原位置视图——历史（与旧版）命名行只带标签键，这些列的日期会被静默丢弃。
    """
    header_rows = definition.get("headerRows", [])
    header_index = int(definition.get("dataHeaderRow", 0))
    if (
        not isinstance(header_rows, Sequence)
        or isinstance(header_rows, (str, bytes))
        or not 0 <= header_index < len(header_rows)
    ):
        return ()
    headers = header_rows[header_index]
    if not isinstance(headers, Sequence) or isinstance(headers, (str, bytes)):
        return ()
    seen: set[str] = set()
    duplicates: list[str] = []
    for header in headers:
        name = str(header or "").strip()
        if not name:
            continue
        if name in seen and name not in duplicates:
            duplicates.append(name)
        seen.add(name)
    return tuple(duplicates)


def _ncr_row_identity(source: Mapping[str, object], values: Sequence[object]) -> str:
    """NCR 行身份（去重键输入）：优先 `NCR编号` 标签，缺失时回退前 10 列拼接。

    两条分支（带位置视图 / 只带标签键）必须给出同一身份，否则同一行会因为
    "现在带了位置视图"而改变 rowKey。
    """
    labeled = _source_value(source, "NCR编号", "ncr_no", "ncrNo", "_no")
    return str(labeled or "|".join(str(value or "") for value in values[:10]))


def _ncr_header_mapping_values(
    row: Mapping[str, object],
    definition: Mapping[str, Any],
    ambiguous_labels: Sequence[str] = (),
) -> list[object] | None:
    """Restore positional NCR values from an approved workbook-header row.

    命名行以已批准表头标签为键（sync 与 archive 两条写入路径现在同形）。
    这里按契约声明的列标签行还原位置视图，使 NCR 维度/成本口径与位置行
    路径完全同源，避免出现第二套归一化实现。

    **同名列不还原**：一个标签名对应多个列时（NCR 进度的 11 组「办理时间/执行人」），
    标签字典里只剩后写入的那一个值；把它复制到每一列会把执行人姓名写进办理时间列，
    而按标签解析阶段日期命中的正是第一列（办理时间）。这类列一律留空，让缺失显式
    暴露为"未判定"，而不是静默变成错误日期。带位置视图的行不走这条路径。
    """
    header_rows = definition.get("headerRows", [])
    header_index = int(definition.get("dataHeaderRow", 0))
    if (
        not isinstance(header_rows, Sequence)
        or isinstance(header_rows, (str, bytes))
        or not 0 <= header_index < len(header_rows)
    ):
        return None
    headers = header_rows[header_index]
    if not isinstance(headers, Sequence) or isinstance(headers, (str, bytes)):
        return None
    header_names = [str(header or "").strip() for header in headers]
    if not any(name and name in row for name in header_names):
        return None
    ambiguous = {str(label) for label in ambiguous_labels}
    return [
        None if not name or name in ambiguous else row.get(name)
        for name in header_names
    ]


# ── 官方 47 列合并（docs/PLAN_20261022_OFFICIAL_COLUMNS_SYNC.md 设计 v2） ──────
#
# 官方导出工作簿是唯一能提供全部 47 列的数据源（列表接口只覆盖 20 列）。合并
# 只做「补齐」，不改行集、不改单值/多单号匹配语义，也不改写归档原始行。

#: 逐行官方列取得状态（快照行 officialJoin 的闭集）。
_OFFICIAL_JOIN_STATUSES = ("joined", "ambiguous", "unmatched", "unavailable")
_OFFICIAL_JOIN_UNAVAILABLE = "unavailable"
_OFFICIAL_STATUS_OK = "ok"
#: 本次根本没有申请官方列（归档快照、旧调用方）：等价「旧快照」，不标注、不写 schema。
_OFFICIAL_STATUS_NOT_REQUESTED = "not_requested"
#: 诊断录制（core/diagnostic_recording）的 report_type 值词表用连接器口径
#: ``data_model``；表单报表键 ``tdc_data_model`` 不在白名单内，写进去会被指纹化。
_TDC_DATA_MODEL_DIAGNOSTIC_TYPE = "data_model"
#: 复合键的两种命名：官方工作簿用中文表头标签，列表接口用 API 键。
_OFFICIAL_SERIAL_KEYS = ("流水单号", "documentNo")
_OFFICIAL_PART_KEYS = ("零件号", "partNumber")


def _official_join_key(row: Mapping[str, Any]) -> tuple[str, str] | None:
    """非空 `(流水单号, 零件号)` 复合键；任一侧为空即视为无有效键。

    只认复合键：单号回退会把「同单号不同零件号」的行互相覆盖（顾问评审
    2026-10-22 结论，本期不做回退）；incident 跨源口径未证实，不参与对齐。
    """
    serial = _source_value(row, *_OFFICIAL_SERIAL_KEYS)
    part = _source_value(row, *_OFFICIAL_PART_KEYS)
    serial_text = "" if serial is None else str(serial).strip()
    part_text = "" if part is None else str(part).strip()
    if not serial_text or not part_text:
        return None
    return serial_text, part_text


def _tdc_data_model_missing_indexes() -> tuple[int, ...]:
    """契约 47 列中列表接口不返回、只能由官方工作簿补齐的列下标。

    由契约表头与 `core/report_contracts._TDC_DATA_MODEL_SOURCE_FIELDS` 现场
    计算（本期 27 列），绝不硬编码：任一列映射变化时这里自动跟随。
    """
    contract = report_contracts()["tdc_data_model"]
    headers = contract["headerRows"][int(contract.get("dataHeaderRow", 0))]
    return tuple(
        index
        for index in range(len(headers))
        if index not in _TDC_DATA_MODEL_SOURCE_FIELDS
    )


def _official_join_marker(source: Mapping[str, Any]) -> str:
    """逐行官方列取得状态；缺失或未知取值（旧快照、其他报表）返回 ``""``（未知）。

    ``""`` 是「未知」而不是「未取得」：与 DB/读取侧 ``official_join = ''`` 的口径
    一致，前端 ``formOfficialMissingRow`` 只把闭集里的三个值当作未取得。
    """
    text = str(source.get("officialJoin") or "").strip()
    return text if text in _OFFICIAL_JOIN_STATUSES else ""


def _official_merged_value(
    list_row: Mapping[str, Any],
    official_row: Mapping[str, Any],
    index: int,
    label: str,
) -> object | None:
    """合并行逐列取值：已映射列优先列表侧，未映射列取官方值。

    官方工作簿会把**已映射**的列写成空值或 Excel 日期序列号（实测「申请日期」
    = 46296），若一律以官方标签键为准，就会抹掉列表侧的真实值：部门/发布属性/
    项目车型/状态变空 → ``dimensions`` 全空、``submittedDate`` 丢失、逾期统计漂移。

    因此已映射列（``_TDC_DATA_MODEL_SOURCE_FIELDS``）只在列表侧为 ``None``/``""``
    时才回退官方值——用 ``_source_value`` 判定而非 ``or``，0 / False 是真实值。
    """
    candidates = _TDC_DATA_MODEL_SOURCE_FIELDS.get(index)
    if candidates:
        list_value = _source_value(list_row, *candidates)
        if list_value is not None:
            return list_value
    return official_row.get(label)


def _merge_official_columns(
    report: str,
    rows: Sequence[Mapping[str, Any]],
    official_rows: Sequence[Mapping[str, Any]],
    official_status: str,
) -> tuple[list[dict[str, Any]], dict[str, int], int]:
    """把官方 47 列合并进列表行；保守 join，绝不猜测。

    - ``not_requested``（本次没有申请官方列：归档快照、旧调用方）→ **完全不合并**：
      行不加 ``officialJoin`` 标记、不加任何标签键，调用方也不写
      ``schema["officialColumns"]``。归档行本身就是官方 47 列，标成 ``unavailable``
      会把真实值遮成「本次未取得官方列」。
    - 官方状态非 ``ok``（unavailable/truncated/contract_mismatch/export_failed）
      → 所有行标 ``unavailable``，不添加任何标签键；
    - 复合键缺失/任一侧不唯一 → 不合并，标 ``unmatched``（键缺失或官方无此行）
      或 ``ambiguous``（重复键）；
    - 合并成功 → ``dict(列表行)`` 按列取值（已映射列优先列表侧、未映射列取官方值，
      见 ``_official_merged_value``），标记 ``officialJoin="joined"``。

    **硬约束**：``_tdc_header_mapping_values`` 只要行里出现任一中文表头标签就
    整行走标签映射、忽略 API 键。因此合并行必须 47 个标签键齐全（官方缺列补
    None），未合并行一个标签键都不能加——半套标签会把列表 20 列一起塌成空值。

    -> (行列表, 逐行状态计数, 官方侧未参与合并的行数)
    """
    merged_rows = [dict(row) for row in rows if isinstance(row, Mapping)]
    row_status = {"joined": 0, "ambiguous": 0, "unmatched": 0, "unavailable": 0}
    if report != "tdc_data_model":
        for row in merged_rows:
            row["officialJoin"] = _OFFICIAL_JOIN_UNAVAILABLE
        row_status[_OFFICIAL_JOIN_UNAVAILABLE] = len(merged_rows)
        return merged_rows, row_status, 0
    if official_status == _OFFICIAL_STATUS_NOT_REQUESTED:
        # 旧快照口径：行原样返回（不加标记、不加标签键），零 UI 差异。
        return merged_rows, row_status, 0
    if official_status != _OFFICIAL_STATUS_OK:
        for row in merged_rows:
            row["officialJoin"] = _OFFICIAL_JOIN_UNAVAILABLE
        row_status[_OFFICIAL_JOIN_UNAVAILABLE] = len(merged_rows)
        return merged_rows, row_status, 0
    # 标签行与 _tdc_header_mapping_values 同源（契约表头第 0 行），保证合并行
    # 恰好覆盖标签映射需要的每一个键。
    labels = [
        str(label or "").strip()
        for label in report_contracts()[report]["headerRows"][0]
    ]
    official_by_key: dict[tuple[str, str], Mapping[str, Any]] = {}
    duplicated_official_keys: set[tuple[str, str]] = set()
    for official_row in official_rows:
        if not isinstance(official_row, Mapping):
            continue
        key = _official_join_key(official_row)
        if key is None:
            continue
        if key in official_by_key:
            duplicated_official_keys.add(key)
        else:
            official_by_key[key] = official_row
    list_keys = [_official_join_key(row) for row in merged_rows]
    key_counts: dict[tuple[str, str], int] = {}
    for key in list_keys:
        if key is not None:
            key_counts[key] = key_counts.get(key, 0) + 1
    merged: list[dict[str, Any]] = []
    for row, key in zip(merged_rows, list_keys):
        if key is None or key not in official_by_key:
            row["officialJoin"] = "unmatched"
        elif key_counts[key] > 1 or key in duplicated_official_keys:
            row["officialJoin"] = "ambiguous"
        else:
            source = official_by_key[key]
            joined = dict(row)
            for index, label in enumerate(labels):
                if not label:
                    continue
                joined[label] = _official_merged_value(row, source, index, label)
            joined["officialJoin"] = "joined"
            row = joined
        row_status[row["officialJoin"]] += 1
        merged.append(row)
    unjoined_official_rows = sum(
        1 for key in official_by_key if key not in key_counts
    )
    emit(
        "forms.official_columns_merge",
        {
            "report_type": _TDC_DATA_MODEL_DIAGNOSTIC_TYPE,
            "count": row_status["joined"],
            "failed_count": row_status["ambiguous"] + row_status["unmatched"],
            "dropped_count": unjoined_official_rows,
        },
        name="forms.build_form_snapshot",
    )
    return merged, row_status, unjoined_official_rows


@observed("forms.normalize_form_rows")
def normalize_form_rows(
    form_key: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    snapshot_at: str,
    sheet_name: str | None = None,
) -> list[dict[str, Any]]:
    """Normalize source dictionaries or positional workbook rows safely."""
    report = _report_type(form_key)
    definition = form_definition(form_key)
    # 数据表头存在同名标签时，只带标签键的历史行无法无损还原位置视图
    # （NCR 进度的 11 组「办理时间/执行人」即为此类），需要披露而不是静默降级。
    ambiguous_labels = _duplicate_data_header_labels(definition)
    legacy_ambiguous_rows = 0
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(rows, 1):
        if not isinstance(raw, Mapping):
            continue
        positional = raw.get("values")
        row_sheet = _safe_text(raw.get("sheetName") or raw.get("sheet_name") or sheet_name or "")
        source = {str(key): value for key, value in raw.items()}
        header_mapping_values = (
            _tdc_header_mapping_values(source, definition)
            if report in {"tdc_data_model", "tdc_sor"}
            else (
                _ncr_header_mapping_values(source, definition, ambiguous_labels)
                if report in {"ncr_progress", "ncr_detail"}
                else None
            )
        )
        if isinstance(positional, Sequence) and not isinstance(positional, (str, bytes)):
            values = _safe_values(report, list(positional))
            if report == "tdc_data_model":
                dimensions, dates = _dimensions_from_tdc(values, definition)
            elif report == "tdc_sor":
                dimensions, dates = _dimensions_from_sor(values, definition)
            else:
                dimensions, dates = _dimensions_from_ncr(report, values, definition)
            cost = _cost_from_values(values, definition) if report == "ncr_detail" else {}
            identity = (
                _ncr_row_identity(source, values)
                if report in {"ncr_progress", "ncr_detail"}
                else "|".join(str(value or "") for value in values[:10])
            )
        elif header_mapping_values is not None:
            values = _safe_values(report, header_mapping_values)
            if report in {"ncr_progress", "ncr_detail"}:
                # 官方 NCR 工作簿的命名行（sync 与 archive 同形）：按已批准
                # 表头标签还原位置视图，复用同一套 NCR 维度/成本口径。
                dimensions, dates = _dimensions_from_ncr(report, values, definition)
                cost = _cost_from_values(values, definition) if report == "ncr_detail" else {}
                # 只带标签键的历史行：同名标签的列全部取到同一个值，无法无损还原。
                if ambiguous_labels:
                    legacy_ambiguous_rows += 1
                identity = _ncr_row_identity(source, values)
            else:
                dimensions, dates = (
                    _dimensions_from_sor(values, definition)
                    if report == "tdc_sor"
                    else _dimensions_from_tdc(values, definition)
                )
                cost = {}
                identity = str(
                    _source_value(
                        source,
                        "流水单号" if report == "tdc_sor" else "实例号",
                        "processNo",
                        "incident",
                        "formId",
                        "documentNo",
                    )
                    or "|".join(str(value or "") for value in values[:5])
                )
        else:
            table = table_payload(report, [source])
            raw_rows = table["rows"]
            if not isinstance(raw_rows, Sequence) or isinstance(raw_rows, (str, bytes)):
                raise ValueError("form table rows are invalid")
            raw_values = raw_rows[0] if raw_rows else []
            if not isinstance(raw_values, Sequence) or isinstance(raw_values, (str, bytes)):
                raise ValueError("form table row values are invalid")
            values = _safe_values(report, raw_values)
            dimensions, dates = _dimensions_from_mapping(report, source)
            cost = {}
            identity_keys = (
                ("incident", "formId", "documentNo")
                if report == "tdc_data_model"
                else (
                    ("processNo", "sorNo")
                    if report == "tdc_sor"
                    else ("_no", "id", "keyed_name", "ncr_no")
                )
            )
            identity = str(
                _source_value(source, *identity_keys)
                or "|".join(str(value or "") for value in values[:5])
            )
        stage = dimensions["stage"]
        status = dimensions["status"]
        workflow_dates = _workflow_dates_from_values(
            report,
            stage,
            values,
            definition,
        )
        if workflow_dates["stageStart"] is None:
            workflow_dates["stageStart"] = _date_text(dates.get("stageStart"))
        dates.update(workflow_dates)
        is_completed = bool(
            dates.get("isCompleted")
            or stage == "CLOSE"
            or _normalize_stage(status) == "CLOSE"
        )
        row_for_due = {
            "stage": stage,
            "status": status,
            "stageStart": dates.get("stageStart"),
            "stageEnd": dates.get("stageEnd"),
            "plannedDate": dates.get("plannedDate"),
            "isCompleted": is_completed,
        }
        overdue_state = classify_overdue(
            form_key,
            row_for_due,
            snapshot_at=snapshot_at,
        )
        row_key = hashlib.sha256(
            f"{form_key}|{row_sheet}|{index}|{identity}".encode("utf-8")
        ).hexdigest()
        search_text = _safe_text(
            " ".join(str(value or "") for value in values),
            2000,
        )
        # TDC + iBOM 双源合并（services/data_model_dual_source）在行上留下保留键
        # ``_sourceSystem``；只在数模报表且命中白名单时写入维度，单源与历史快照的维度保持不变。
        source_system = source.get(SOURCE_SYSTEM_KEY)
        if report == "tdc_data_model" and source_system in SOURCE_SYSTEMS:
            dimensions = {**dimensions, "sourceSystem": source_system}
        normalized.append(
            {
                "rowKey": row_key,
                "rowNumber": index,
                "sheetName": row_sheet,
                "values": values,
                "dimensions": dimensions,
                "submittedDate": dates.get("submittedDate"),
                "plannedDate": dates.get("plannedDate"),
                "stageStart": dates.get("stageStart"),
                "stageEnd": dates.get("stageEnd"),
                "overdueState": overdue_state,
                "isCompleted": is_completed,
                "searchText": search_text,
                "cost": cost,
                "contact": dates.get("contact", ""),
                # 逐行官方列取得状态（joined/ambiguous/unmatched/unavailable）：
                # 由官方 47 列合并器写入，随快照行持久化供读取侧判定。
                "officialJoin": _official_join_marker(source),
            }
        )
    if legacy_ambiguous_rows:
        # 只带标签键的历史命名行：同名标签对应列的值已不可逆合并，无法在此还原，
        # 只能有界披露并提示从归档官方工作簿重新投影——不得被当成修复后的正确数据。
        emit(
            "forms.ambiguous_header_labels",
            {
                # 键必须落在 core/diagnostic_recording 的白名单内、文本值必须落在
                # 闭集词表内，否则录制产物里的 data 会变成 {}（披露等于没披露）。
                "report_type": report,
                "row_count": legacy_ambiguous_rows,
                "remedy": "reproject_from_archived_workbook",
            },
            name="forms.normalize_form_rows",
        )
    return normalized


def _official_columns_payload(stored_schema: object) -> dict[str, Any] | None:
    """读取侧的官方列状态（快照 schema 里的 ``officialColumns``）。

    旧快照没有该键 → 返回 None（读取行为不变，调用方不下发该键，等价
    ``not_requested``）。逐行计数固定四个键，缺失按 0，保证前端口径稳定。
    """
    if not isinstance(stored_schema, Mapping):
        return None
    raw = stored_schema.get("officialColumns")
    if not isinstance(raw, Mapping):
        return None
    status = str(raw.get("status") or "").strip() or "not_requested"
    raw_row_status = raw.get("rowStatus")
    row_status: dict[str, int] = {}
    for key in _OFFICIAL_JOIN_STATUSES:
        value = raw_row_status.get(key) if isinstance(raw_row_status, Mapping) else None
        row_status[key] = (
            int(value)
            if isinstance(value, int) and not isinstance(value, bool)
            else 0
        )
    raw_missing = raw.get("missingIndexes")
    missing_indexes = (
        [
            int(index)
            for index in raw_missing
            if isinstance(index, int) and not isinstance(index, bool)
        ]
        if isinstance(raw_missing, Sequence) and not isinstance(raw_missing, (str, bytes))
        else []
    )
    return {
        "status": status,
        "rowStatus": row_status,
        "missingIndexes": missing_indexes,
    }


def _status_bucket(row: Mapping[str, Any]) -> str:
    if row.get("overdueState") == "overdue":
        return "overdue"
    if row.get("overdueState") == "on_time":
        return "on_time"
    if row.get("isCompleted"):
        return "on_time"
    return "unknown"


def _metric_rows(
    report: str,
    rows: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Apply read-side completion compatibility to metric rows."""
    result: list[Mapping[str, Any]] = []
    for row in rows:
        updated = dict(row)
        raw_dimensions = row.get("dimensions")
        dimensions = (
            dict(raw_dimensions) if isinstance(raw_dimensions, Mapping) else {}
        )
        status = (
            _normalize_sor_status(dimensions.get("status"))
            if report == "tdc_sor"
            else (
                _normalize_tdc_status(dimensions.get("status"))
                if report == "tdc_data_model"
                else dimensions.get("status")
            )
        )
        terminal_statuses = (
            _SOR_TERMINAL_STATUSES
            if report == "tdc_sor"
            else (
                {_TDC_DEPRECATED_STATUS}
                if report == "tdc_data_model"
                else frozenset()
            )
        )
        completed = bool(row.get("isCompleted"))
        if status in terminal_statuses:
            completed = False
        elif (
            completed
            or (report == "tdc_data_model" and str(status or "").strip() in _TDC_DATA_MODEL_COMPLETED_STATUSES)
            or _normalize_stage(status) == "CLOSE"
        ):
            completed = True
        if report == "ncr_progress" and completed:
            dimensions["stage"] = "CLOSE"
        if report in {"tdc_data_model", "tdc_sor"}:
            dimensions["status"] = str(status or "")
        updated["dimensions"] = dimensions
        updated["isCompleted"] = completed
        if completed or status in terminal_statuses:
            updated["overdueState"] = "not_applicable"
        result.append(updated)
    return result


def _distinct_ncr_rows(
    form_key: str,
    rows: Sequence[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """Return one stable representative row per NCR for status metrics.

    NCR progress may contain duplicate exported records and NCR detail has a
    deliberate one-to-many relationship with detail rows. Blank identifiers
    are kept as separate rows because collapsing unrelated unknown records
    would undercount them. The original physical rows remain available to
    detail paging and cost aggregation.
    """
    if _report_type(form_key) not in {"ncr_progress", "ncr_detail"}:
        return list(rows)
    definition = form_definition(form_key)
    representatives: dict[str, Mapping[str, Any]] = {}
    for index, row in enumerate(rows):
        dimensions = row.get("dimensions")
        ncr_number = ""
        if isinstance(dimensions, Mapping):
            ncr_number = _safe_text(dimensions.get("ncrNumber"), 200)
        # Snapshots written before NCR identity was added have no usable
        # dimension value. Recover the identifier from the preserved
        # positional row so historical trend metrics use entity grain too.
        if ncr_number.casefold() in {"none", "null"}:
            ncr_number = ""
        if not ncr_number:
            values = row.get("values")
            if isinstance(values, Sequence) and not isinstance(values, (str, bytes)):
                ncr_number = _safe_text(
                    _positional_value(list(values), definition, "NCR编号"),
                    200,
                )
        if ncr_number.casefold() in {"none", "null"}:
            ncr_number = ""
        identity = f"ncr:{ncr_number}" if ncr_number else f"row:{index}"
        representatives.setdefault(identity, row)
    return list(representatives.values())


def _data_model_link_payload(
    db: Any,
    form_key: str,
    rows: list[dict[str, Any]],
    definition: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """应用 D5 的「车型 ↔ 架构件单」人工声明（方案 B）。

    * 给已匹配的架构件行打 ``linkedVehicle`` 标记，阶段图据此把它们归到车型下；
    * 返回方案 B 的汇总载荷（项目件 / 关联架构件 / 合计三层数字）。

    即使一条声明都没有，也照常产出"仅项目件"的按单数字——否则页面上的
    「关联架构件」面板会空着，用户看不到按单口径的完成率。
    """
    empty = {"scope": "combined", "vehicles": [], "linkedInstanceCount": 0, "note": ""}
    if _report_type(form_key) != "tdc_data_model":
        return rows, empty
    try:
        stored = db.list_data_model_vehicle_links()
    except AttributeError:  # 旧库/替身对象没有该 repo 时退化为无声明
        return rows, empty
    links_by_vehicle: dict[str, list[str]] = {}
    for item in stored:
        vehicle = str(item.get("vehicle") or "").strip()
        serial = str(item.get("serial") or "").strip()
        if vehicle and serial:
            links_by_vehicle.setdefault(vehicle, []).append(serial)
    if not rows:
        return rows, dict(empty)

    for vehicle, serials in links_by_vehicle.items():
        resolved = links.resolve_links(serials, rows, definition)
        matched = {
            links.instance_key(item["instance"], item["serial"])
            for item in resolved if item["status"] == links.LINK_MATCHED
        }
        links.relabel_linked_rows(rows, vehicle, matched, definition)

    summary = links.summarize(
        rows,
        links_by_vehicle,
        definition,
        instance_of=lambda row: _safe_text(
            _positional_value(list(row.get("values") or ()), definition, "实例号"),
            80,
        ),
    )
    return rows, summary


def _data_model_group_status(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """D5 专属分组：同一车型下并列项目件与架构件。

    分组标签形如 ``F620S · 项目件`` / ``F620S · 架构件``；无车型证据的
    架构件聚合为 ``待归属 Ar-L · 架构件``，排在车型分组之后。载荷结构与
    通用阶段行一致（label/onTime/overdue/unknown），前端无需改渲染。
    """
    buckets: dict[str, dict[str, int]] = {}
    for row in rows:
        dimensions = row.get("dimensions")
        if not isinstance(dimensions, Mapping):
            dimensions = {}
        linked = str(dimensions.get("linkedVehicle") or "").strip()
        if linked:
            # 用户显式声明并入该车型：来源仍是架构件，但这里要归到车型下展示，
            # 否则"车型兼顾架构件"在图上不可见。
            label = f"{linked} · 关联架构件"
        else:
            label = _attribution.group_label(dimensions)
        counts = buckets.setdefault(label, {"onTime": 0, "overdue": 0, "unknown": 0})
        bucket = _status_bucket(row)
        counts[{"on_time": "onTime", "overdue": "overdue", "unknown": "unknown"}[bucket]] += 1
    labels = sorted(buckets, key=_attribution.group_sort_key)
    return {
        "stages": [
            {"label": label, **buckets[label], "total": sum(buckets[label].values())}
            for label in labels
        ],
        "unrecognizedStageCount": 0,
    }


def _stage_status_summary(
    report: str,
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """部门/项目状态阶段行 + 未注册阶段计数（summarize 的 ``departmentStatus``）。

    返回 ``{"stages": [...], "unrecognizedStageCount": int}``；``stages`` 即
    历史载荷（label/onTime/overdue/unknown 行列表），新增键对消费者兼容。
    ``unrecognizedStageCount`` = stage 非空但不在官方阶段词表的行数（全报表
    统一口径）：PAA 不再产出「其他状态」桶（G34），这些行只经本计数披露；
    EWO/NCR进度 仍聚合为「其他状态」行，本计数与其行数一致（等价披露）。

    数模设计审核流程（D5）走专属分组（``_data_model_group_status``）：
    该项目/车型列既可能是车型代号也可能是架构平台代号，按原值分组会把
    架构件与项目件割裂。``tdc_sor`` 等其余报表的既有分支不受影响。
    """
    if report == "tdc_data_model":
        return _data_model_group_status(rows)
    result_rows: list[dict[str, Any]] = []
    stages = _STAGES_BY_REPORT[report]
    if report in {"tdc_data_model", "tdc_sor"}:
        observed: set[str] = set()
        for row in rows:
            dimensions = row.get("dimensions")
            if isinstance(dimensions, Mapping):
                value = str(dimensions.get("stage") or "").strip()
                if value:
                    observed.add(value)
        stages = tuple(sorted(observed))
    official = set(stages)
    unrecognized = 0
    for stage in stages:
        selected = [
            row for row in rows
            if str(row.get("dimensions", {}).get("stage") or "") == stage
        ]
        result_rows.append(
            {
                "label": stage,
                "onTime": sum(_status_bucket(row) == "on_time" for row in selected),
                "overdue": sum(_status_bucket(row) == "overdue" for row in selected),
                "unknown": sum(_status_bucket(row) == "unknown" for row in selected),
            }
        )
    if report in {"ewo", "paa", "ncr_progress"}:
        # OPEN、CANCEL、起草、挂起以及未注册的自定义节点：EWO/NCR进度聚合为
        # “其他状态”单独展示（用户 2026-09-02 确认）；PAA 自 G34 起不再产出
        # 该桶，只进 unrecognizedStageCount。
        others = [
            row for row in rows
            if str(row.get("dimensions", {}).get("stage") or "")
            and str(row.get("dimensions", {}).get("stage") or "") not in official
        ]
        unrecognized = len(others)
        if report != "paa" and others:
            result_rows.append(
                {
                    "label": "其他状态",
                    "onTime": sum(_status_bucket(row) == "on_time" for row in others),
                    "overdue": sum(_status_bucket(row) == "overdue" for row in others),
                    "unknown": sum(_status_bucket(row) == "unknown" for row in others),
                }
            )
    return {"stages": result_rows, "unrecognizedStageCount": unrecognized}


def _section_status_summary(
    rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, int]] = {}
    for row in rows:
        section = str(row.get("dimensions", {}).get("section") or "未分配")
        counts = buckets.setdefault(
            section,
            {"onTime": 0, "overdue": 0, "unknown": 0},
        )
        bucket = _status_bucket(row)
        counts[{"on_time": "onTime", "overdue": "overdue", "unknown": "unknown"}[bucket]] += 1
    return [
        {
            "label": label,
            **counts,
            "total": sum(counts.values()),
        }
        for label, counts in sorted(buckets.items())
    ]


# 科室归集适用的报表。tdc_sor 的 section 取自 sectionName（车型项目语义），
# 不参与；tdc_data_model 的 section 取自「部门」列（现场值即科级，如
# “内饰科”），用户已确认需要归集（TASK-20260930-R7-G34）。
_ROLLUP_REPORTS = frozenset(
    {"ewo", "paa", "ncr_progress", "ncr_detail", "tdc_data_model"}
)

# 归集规则编辑器与「未归集」口径适用的表单键（web 层据此下发规则与传参）。
SECTION_ROLLUP_FORM_KEYS = frozenset(
    form_key
    for form_key, report in _REPORT_BY_FORM_KEY.items()
    if report in _ROLLUP_REPORTS
)


def _section_stage_matrix(
    report: str,
    rows: Sequence[Mapping[str, Any]],
    rollup: Mapping[str, str | None],
) -> dict[str, Any]:
    """科室 × 节点（状态）计数矩阵；「按科室」「按状态」两个分页共用。

    覆盖口径与既有阶段看板一致：只统计 stage 非空的行。官方节点按
    ``_STAGES_BY_REPORT`` 顺序全量保留（含零计数）；EWO/NCR进度 的非正式
    节点并入「其他状态」收尾列，PAA 自 G34 起不再产出该桶——不在词表的
    行只计入返回载荷的 ``unrecognizedStageCount``（整数，全报表统一口径）；
    科室行 = 规则目标顺序 + 固定兜底「未归集」。
    cells 与对侧维度数组的顺序严格对齐，前端可直接渲染两种透视。
    """
    stage_labels = list(_STAGES_BY_REPORT[report])
    keeps_other_bucket = report in {"ewo", "ncr_progress"}
    if keeps_other_bucket:
        stage_labels.append("其他状态")
    section_labels = rollup_targets_in_order(rollup) + [unassigned_label()]
    counts: dict[tuple[str, str], int] = {}
    unrecognized = 0
    for row in rows:
        dimensions = row.get("dimensions")
        if not isinstance(dimensions, Mapping):
            continue
        stage = str(dimensions.get("stage") or "").strip()
        if not stage:
            continue
        if stage not in stage_labels:
            unrecognized += 1
            if not keeps_other_bucket:
                continue
            stage = "其他状态"
        section = resolve_section(dimensions.get("section"), rollup) or unassigned_label()
        counts[(section, stage)] = counts.get((section, stage), 0) + 1
    sections = []
    for section in section_labels:
        cells = [
            {"label": stage, "count": counts.get((section, stage), 0)}
            for stage in stage_labels
        ]
        sections.append(
            {"label": section, "total": sum(cell["count"] for cell in cells), "cells": cells}
        )
    stages = []
    for stage in stage_labels:
        cells = [
            {"label": section, "count": counts.get((section, stage), 0)}
            for section in section_labels
        ]
        stages.append(
            {"label": stage, "total": sum(cell["count"] for cell in cells), "cells": cells}
        )
    return {
        "sections": sections,
        "stages": stages,
        "unrecognizedStageCount": unrecognized,
    }


def _section_counts(
    rows: Sequence[Mapping[str, Any]],
    rollup: Mapping[str, str | None],
) -> list[dict[str, Any]]:
    """NCR明细（无状态维度）与数模（阶段词表为空）的归集后科室计数。"""
    counts: dict[str, int] = {}
    for row in rows:
        dimensions = row.get("dimensions")
        raw = dimensions.get("section") if isinstance(dimensions, Mapping) else None
        section = resolve_section(raw, rollup) or unassigned_label()
        counts[section] = counts.get(section, 0) + 1
    labels = rollup_targets_in_order(rollup) + [unassigned_label()]
    return [{"label": label, "total": counts.get(label, 0)} for label in labels]


def _section_costs(
    rows: Sequence[Mapping[str, Any]],
    rollup: Mapping[str, str | None],
) -> list[dict[str, Any]]:
    """NCR 明细按**归集后科室**的成本聚合（2026-09-29 生产反馈 F8）。

    用户要求的四项指标：测算/批准 工程工装费用（万元）、测算/批准 单件成本
    变化（元）。成本值在 ``row["cost"]`` 已解析为带符号 float（方向由符号
    派生），直接求和即"累计"；每个指标单列"有值件数"，把「无批准值」与
    「0」区分开（顾问要求）。科室口径与 ``_section_counts`` 完全一致
    （共用 ``resolve_section``），点击行筛选不会对不上。
    """
    metric_names = (
        ("investmentEstimate", "investment", "estimate"),
        ("investmentApproved", "investment", "approved"),
        ("vehicleChangeEstimate", "vehicleChange", "estimate"),
        ("vehicleChangeApproved", "vehicleChange", "approved"),
    )
    sums: dict[str, dict[str, float]] = {}
    counts: dict[str, dict[str, int]] = {}
    totals: dict[str, int] = {}
    for row in rows:
        dimensions = row.get("dimensions")
        raw = dimensions.get("section") if isinstance(dimensions, Mapping) else None
        section = resolve_section(raw, rollup) or unassigned_label()
        totals[section] = totals.get(section, 0) + 1
        cost = row.get("cost")
        if not isinstance(cost, Mapping):
            continue
        for metric, group, name in metric_names:
            source = cost.get(group)
            value = _number(source.get(name)) if isinstance(source, Mapping) else None
            if value is None:
                continue
            sums.setdefault(section, {}).setdefault(metric, 0.0)
            counts.setdefault(section, {}).setdefault(metric, 0)
            sums[section][metric] += value
            counts[section][metric] += 1
    labels = rollup_targets_in_order(rollup) + [unassigned_label()]
    result: list[dict[str, Any]] = []
    for label in labels:
        costs: dict[str, dict[str, Any]] = {}
        for metric, _group, _name in metric_names:
            metric_sums = sums.get(label, {})
            metric_counts = counts.get(label, {})
            costs[metric] = {
                "sum": metric_sums.get(metric, 0.0),
                "count": metric_counts.get(metric, 0),
            }
        result.append({"label": label, "total": totals.get(label, 0), "costs": costs})
    return result


def _selected_sections(section_filter: object) -> frozenset[str] | None:
    """normalize 后的 section 筛选值集合；``None`` 表示未启用该筛选。"""
    if section_filter in (None, "", ()):
        return None
    values = section_filter if isinstance(section_filter, list) else [section_filter]
    return frozenset(str(value) for value in values)


# ── D5（数模设计审核流程）归集：读取侧补齐与复合分组筛选 ──────────────────
# 阶段图把「项目件/架构件」并列后，柱条 label 是 ``F620S · 项目件`` 这类复合
# 标签，不能直接当 ``stage`` 值查库（库里 ``stage_key`` 存的是原始
# ``项目/车型``）。因此复合标签在 SQL 层剔除，改为读取侧按同一套归集原语
# 精确过滤；与 ``_filter_rows_by_section_rollup`` 是同一模式。
_DATA_MODEL_ATTRIBUTION_KEYS = ("dataSource", "vehicle", "attribution", "archPlatform")
_GROUP_LABEL_SEPARATOR = " · "


def _enrich_data_model_dimensions(
    form_key: str,
    rows: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """旧快照缺归集键时，用保留的原始 47 列值重算（只补缺失键，不覆盖已存值）。

    本分支之前的快照没有 ``dataSource``/``vehicle`` 等键，但 ``values`` 里
    仍保留 ``EWO/SOR号`` 与 ``流水单号``。不补这一步，历史架构件行会被读成
    平台池，与新快照口径不一致。
    """
    if _report_type(form_key) != "tdc_data_model" or not rows:
        return list(rows)
    definition = form_definition(form_key)
    # 现行口径的归属方式取值；早期版本的「SOR号证据 / 平台池」等必须重算。
    current_attributions = {
        _attribution.ATTRIBUTION_SELF,
        _attribution.ATTRIBUTION_PLATFORM,
    }
    for row in rows:
        dimensions = row.get("dimensions")
        if not isinstance(dimensions, dict):
            continue
        if (
            all(key in dimensions for key in ("dataSource", "vehicle", "attribution"))
            and dimensions.get("attribution") in current_attributions
        ):
            continue
        values = row.get("values")
        if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
            continue
        positional = list(values)
        computed = _attribution.dimension_fields(
            _positional_value(positional, definition, "项目/车型")
        )
        dimensions.update(computed)
    return list(rows)


def _split_data_model_group_filters(
    report: str,
    filters: Mapping[str, object] | None,
) -> tuple[dict[str, object], tuple[str, ...]]:
    """把 D5 的复合分组标签从 ``stage`` 筛选里拆出来，返回 (SQL 筛选, 标签集)。

    只有 ``tdc_data_model`` 生效：原始 ``项目/车型`` 值（``F620S``、``Ar-L``）
    不含 `` · ``，因此用分隔符判定不会误伤。
    """
    if report != "tdc_data_model" or not filters:
        return dict(filters or {}), ()
    raw = filters.get("stage")
    if raw in (None, "", ()):
        return dict(filters), ()
    values = raw if isinstance(raw, (list, tuple, set)) else [raw]
    cleaned = [str(value).strip() for value in values]
    cleaned = [value for value in cleaned if value]
    labels = tuple(value for value in cleaned if _GROUP_LABEL_SEPARATOR in value)
    plain = [value for value in cleaned if _GROUP_LABEL_SEPARATOR not in value]
    if not labels:
        return dict(filters), ()
    updated = dict(filters)
    if plain:
        updated["stage"] = plain
    else:
        updated.pop("stage", None)
    return updated, labels


def _filter_rows_by_group_label(
    rows: Sequence[Mapping[str, Any]],
    labels: Sequence[str],
) -> list[Mapping[str, Any]]:
    """按 D5 复合分组标签逐行过滤（与阶段图同一套 ``group_label`` 原语）。"""
    wanted = frozenset(labels)
    if not wanted:
        return list(rows)
    return [
        row
        for row in rows
        if _attribution.group_label(row.get("dimensions") or {}) in wanted
    ]


def _filter_rows_by_section_rollup(
    rows: Sequence[Mapping[str, Any]],
    section_filter: object,
    rollup: Mapping[str, str | None],
) -> list[Mapping[str, Any]]:
    """行级归集筛选：筛选值与行值经**同一个**归集原语判定后再匹配。

    筛选值先按匹配口径（空白归一/前缀剥离）解析到目标科室（未登记值解析为
    「未归集」），再与逐行归集结果比较——保证筛选与看板同口径，且旧深链携带
    的历史科室值在登记为别名后可以直接命中。「未归集」是逐行分类（未命中
    任何规则的行），不存在值列表展开，因此没有任何截断上限或静默漏数路径。
    """
    selected_values = _selected_sections(section_filter)
    if selected_values is None:
        return list(rows)
    unassigned = unassigned_label()
    selected = frozenset(
        resolve_section(value, rollup) or unassigned for value in selected_values
    )
    filtered = []
    for row in rows:
        dimensions = row.get("dimensions")
        raw = dimensions.get("section") if isinstance(dimensions, Mapping) else None
        if (resolve_section(raw, rollup) or unassigned) in selected:
            filtered.append(row)
    return filtered


def _attach_section_rollup_target(
    row: Mapping[str, Any],
    rollup: Mapping[str, str | None],
) -> dict[str, Any]:
    """为明细行附加归集后科室派生字段（不改 ``values[]`` 位置语义）。"""
    updated = dict(row)
    dimensions = updated.get("dimensions")
    raw = dimensions.get("section") if isinstance(dimensions, Mapping) else None
    updated["sectionRollupTarget"] = resolve_section(raw, rollup) or unassigned_label()
    return updated


def physical_cost_metrics(rows: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any], bool]:
    """Adapt physical NCR detail rows to the shared four-metric cost calculation."""
    sources = (("investment", "estimate"), ("investment", "approved"),
               ("vehicleChange", "estimate"), ("vehicleChange", "approved"))
    amounts = []
    invalid = False
    for row in rows:
        original = row.get("cost") or {}
        values = {}
        for (_, label, _), (group, field) in zip(COST_METRIC_LABELS, sources):
            values_by_group = original.get(group) if isinstance(original, Mapping) else None
            try:
                value = parse_cost_value(values_by_group.get(field)) if isinstance(values_by_group, Mapping) else None
            except OverflowError:
                value, invalid = None, True
            if value is not None and not math.isfinite(value):
                value, invalid = None, True
            values[label] = value
        amounts.append(values)
    metrics = sum_cost_metrics(amounts)
    result = {}
    for key, _, unit in COST_METRIC_LABELS:
        amount = metrics[key]["sum"]
        if amount is not None and not math.isfinite(amount):
            amount, invalid = None, True
        result[key] = {"amount": amount, "count": metrics[key]["count"], "unit": unit}
    return result, invalid


def project_read_rows(form_key, rows, definition, *, day):
    """Rebuild saved-row metric dimensions and apply the snapshot business day."""
    copies = [{**row, "dimensions": dict(row["dimensions"])} for row in rows]
    for row in copies:
        dimensions = row["dimensions"]
        for key in ("status", "department", "section", "model", "stage"):
            if key not in dimensions and row.get(f"{key}_key"):
                dimensions[key] = row[f"{key}_key"]
        label = {"tdc_data_model": "项目/车型", "tdc_sor": "车型项目"}.get(form_key)
        if label and not dimensions.get("stage"):
            dimensions["stage"] = _positional_value(row["values"], definition, label)
        if form_key == "tdc_data_model" and not dimensions.get("status"):
            dimensions["status"] = _positional_value(row["values"], definition, "状态")
    enriched = _enrich_data_model_dimensions(form_key, copies)
    report = _report_type(form_key)
    normalized = _metric_rows(report, enriched)
    result = []
    for row in normalized:
        projected = dict(row)
        if report == "tdc_sor" and not projected.get("stageStart"):
            projected["stageStart"] = row.get("submittedDate")
        if row["overdueState"] != "not_applicable":
            state = _recomputed_overdue_state(
                form_key, projected, definition, snapshot_at=day.isoformat(), stage_days=None, late_days=None,
            )
            projected["overdueState"] = state if state != "not_applicable" or form_key == "aras_ncr_detail" else "unknown"
        result.append(projected)
    return result


def _cost_summary(
    rows: Sequence[Mapping[str, Any]],
    *,
    dimension: str,
) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for row in rows:
        label = str(row.get("dimensions", {}).get(dimension) or "部门总计")
        target = groups.setdefault(
            label,
            {
                "dimension": dimension,
                "label": label,
                "investment": {"estimate": None, "approved": None, "actual": None},
                "vehicleChange": {"estimate": None, "approved": None, "actual": None},
            },
        )
        cost = row.get("cost")
        if not isinstance(cost, Mapping):
            continue
        for group in ("investment", "vehicleChange"):
            source = cost.get(group)
            if not isinstance(source, Mapping):
                continue
            for name in ("estimate", "approved", "actual"):
                value = _number(source.get(name))
                if value is not None:
                    target[group][name] = (target[group][name] or 0.0) + value
    return sorted(groups.values(), key=lambda item: str(item["label"]))


@observed("forms.summarize_form_rows")
def summarize_form_rows(
    form_key: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    snapshot_at: str,
    section_rollup: Mapping[str, str | None] | None = None,
) -> dict[str, Any]:
    report = _report_type(form_key)
    metric_rows = _metric_rows(
        report,
        _distinct_ncr_rows(form_key, rows),
    )
    total = len(metric_rows)
    completed = sum(bool(row.get("isCompleted")) for row in metric_rows)
    if report in {"tdc_data_model", "tdc_sor"}:
        terminal_statuses = (
            _SOR_TERMINAL_STATUSES
            if report == "tdc_sor"
            else {_TDC_DEPRECATED_STATUS}
        )
        incomplete = 0
        for row in metric_rows:
            if bool(row.get("isCompleted")):
                continue
            dimensions = row.get("dimensions")
            status = (
                str(dimensions.get("status") or "")
                if isinstance(dimensions, Mapping)
                else ""
            )
            if status not in terminal_statuses:
                incomplete += 1
    else:
        incomplete = total - completed
    overdue = sum(row.get("overdueState") == "overdue" for row in metric_rows)
    unknown = sum(row.get("overdueState") == "unknown" for row in metric_rows)
    result: dict[str, Any] = {
        "total": total,
        "completed": completed,
        "incomplete": incomplete,
        "overdue": overdue,
        "unknown": unknown,
        "snapshotAt": snapshot_at,
        "departmentStatus": _stage_status_summary(report, metric_rows),
        "sectionStatus": _section_status_summary(metric_rows),
    }
    if section_rollup is not None and report in _ROLLUP_REPORTS:
        if report in {"ncr_detail", "tdc_data_model"}:
            # ncr_detail 无状态维度；数模阶段词表为空（阶段图走观察值口径，
            # 出矩阵会退化）——两者都不产出 sectionStageMatrix，只给归集后
            # 的科室计数条；费用合计仍为 ncr_detail 独有。
            result["sectionCounts"] = _section_counts(metric_rows, section_rollup)
            if report == "ncr_detail":
                result["sectionCosts"] = _section_costs(metric_rows, section_rollup)
        else:
            result["sectionStageMatrix"] = _section_stage_matrix(
                report,
                metric_rows,
                section_rollup,
            )
    if report == "ncr_detail":
        result["departmentCost"] = _cost_summary(rows, dimension="department")
        result["sectionCost"] = _cost_summary(rows, dimension="section")
    return result


def aggregate_daily_trend(
    snapshots: Sequence[Mapping[str, Any]],
    *,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Select the latest snapshot for each natural day, oldest first."""
    latest: dict[str, tuple[datetime, Mapping[str, Any]]] = {}
    for snapshot in snapshots:
        parsed = _parse_datetime(snapshot.get("snapshotAt") or snapshot.get("snapshot_at"))
        if parsed is None:
            continue
        day = parsed.date().isoformat()
        current = latest.get(day)
        if current is None or parsed >= current[0]:
            latest[day] = (parsed, snapshot)
    selected = sorted(latest.items())[-max(1, min(int(limit), 365)):]
    result: list[dict[str, Any]] = []
    for day, (_, snapshot) in selected:
        summary = snapshot.get("summary", {})
        if not isinstance(summary, Mapping):
            summary = {}
        result.append(
            {
                "day": day,
                "snapshotAt": str(
                    snapshot.get("snapshotAt") or snapshot.get("snapshot_at") or ""
                ),
                "total": int(summary.get("total") or 0),
                "incomplete": int(summary.get("incomplete") or 0),
                "overdue": int(summary.get("overdue") or 0),
            }
        )
    return result


@observed("forms.build_form_snapshot")
def build_form_snapshot(
    form_key: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    snapshot_at: str,
    source_run_id: int | None,
    source: str,
    artifacts: Sequence[Mapping[str, Any]] = (),
    sheet_name: str | None = None,
    coverage: Mapping[str, Any] | None = None,
    official_rows: Sequence[Mapping[str, Any]] = (),
    official_status: str = "not_requested",
) -> FormSnapshotInput:
    report = _report_type(form_key)
    # 官方 47 列先合并、再规范化：合并行必须 47 个中文标签键齐全，未合并行
    # 一个标签键都不能加（见 _merge_official_columns 的硬约束说明）。
    merged_rows, official_row_status, unjoined_official_rows = _merge_official_columns(
        report,
        rows,
        official_rows,
        official_status,
    )
    normalized = normalize_form_rows(
        form_key,
        merged_rows,
        snapshot_at=snapshot_at,
        sheet_name=sheet_name,
    )
    summary = summarize_form_rows(
        form_key,
        normalized,
        snapshot_at=snapshot_at,
    )
    # 「上游完全未提供」的列必须在**建快照时**从原始行判定并随快照持久化：
    # 规范化行只保留位置 values，源键名在入库前就被丢弃，取数时已无从判断。
    # 判据仍按**原始列表行**（合并只补齐官方列，不改变列表来源能力口径）。
    schema = form_definition(form_key)
    absent_indexes = source_absent_indexes(form_key, rows)
    if absent_indexes:
        schema["sourceAbsentIndexes"] = list(absent_indexes)
    # 覆盖范围随快照持久化（全部 / 关注清单）；没写的旧快照按全部处理。
    if coverage and coverage.get("kind") == "watchlist":
        schema["coverage"] = dict(coverage)
    if report == "tdc_data_model" and official_status != _OFFICIAL_STATUS_NOT_REQUESTED:
        # 官方列取得状态（快照级事实）：旧快照 / 未申请官方列没有该键 → 读取侧视为
        # not_requested。未申请时整块不写，避免前端把归档快照的官方列判成「未取得」。
        schema["officialColumns"] = {
            "status": official_status,
            "rowStatus": official_row_status,
            "missingIndexes": list(_tdc_data_model_missing_indexes()),
        }
        if unjoined_official_rows:
            emit(
                "forms.official_columns_unjoined",
                {
                    "report_type": _TDC_DATA_MODEL_DIAGNOSTIC_TYPE,
                    "row_count": unjoined_official_rows,
                },
                name="forms.build_form_snapshot",
            )
    charts = {
        "departmentStatus": summary["departmentStatus"],
        "sectionStatus": summary["sectionStatus"],
    }
    if report == "ncr_detail":
        charts["departmentCost"] = summary["departmentCost"]
        charts["sectionCost"] = summary["sectionCost"]
    return FormSnapshotInput(
        form_key=form_key,
        report_type=report,
        source_run_id=source_run_id,
        snapshot_at=snapshot_at,
        schema=schema,
        rows=tuple(normalized),
        summary=summary,
        charts=charts,
        artifacts=tuple(dict(item) for item in artifacts),
        source=source,
    )


_VIEW_FILTER_KEYS = frozenset(
    {
        "keyword",
        "status",
        "department",
        "section",
        "model",
        "stage",
        "dateStart",
        "dateEnd",
        "overdueState",
        "isCompleted",
        "relationEwo",
        # 多值搜索检索词（services/form_search.py），词与词之间为 OR。
        "terms",
    }
)
# 同一字段内多选为 OR；这些键接受标量（向后兼容）或字符串列表。
_MULTI_FILTER_KEYS = frozenset(
    {"status", "department", "section", "model", "stage", "overdueState"}
)
_MULTI_FILTER_MAX_VALUES = 20
_VIEW_FILTER_TEXT_LIMIT = 200
_RELATION_FIELD_BY_REPORT = {
    "paa": ("EWO编号",),
    "ncr_progress": ("EWO号",),
    "ncr_detail": ("EWO号",),
}


def normalize_overdue_thresholds(
    thresholds: Mapping[str, object] | None,
) -> dict[str, int] | None:
    """Validate optional overdue-day overrides for one read request."""
    if thresholds is None:
        return None
    if not isinstance(thresholds, Mapping):
        raise ValueError("overdue thresholds must be a mapping")
    unknown = set(thresholds) - {"overdueDaysStage", "overdueDaysLate"}
    if unknown:
        raise ValueError("unsupported overdue threshold")
    normalized: dict[str, int] = {}
    for key, value in thresholds.items():
        if value in (None, ""):
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError(f"invalid overdue threshold: {key}")
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid overdue threshold: {key}") from exc
        if not _OVERDUE_THRESHOLD_MIN <= parsed <= _OVERDUE_THRESHOLD_MAX:
            raise ValueError(
                f"{key} must be between "
                f"{_OVERDUE_THRESHOLD_MIN} and {_OVERDUE_THRESHOLD_MAX}"
            )
        normalized[key] = parsed
    return normalized or None


def _normalize_filter_text(key: str, value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(f"invalid form view filter: {key}")
    text = str(value).strip()
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise ValueError(f"form view filter contains control characters: {key}")
    if len(text) > _VIEW_FILTER_TEXT_LIMIT:
        raise ValueError(f"form view filter is too long: {key}")
    return text


def normalize_form_filters(
    filters: Mapping[str, object] | None,
) -> dict[str, object]:
    """Validate and normalize the public form-view filter contract."""
    values = dict(filters or {})
    unknown = set(values) - _VIEW_FILTER_KEYS
    if unknown:
        raise ValueError("unsupported form view filter")
    normalized: dict[str, object] = {}
    for key, value in values.items():
        if value in (None, "", ()):
            continue
        if key == "isCompleted" and isinstance(value, bool):
            normalized[key] = value
            continue
        if key == "terms":
            raw_terms = value if isinstance(value, (list, tuple)) else [value]
            terms: list[str] = []
            for item in raw_terms[:100]:
                text = str(item or "").strip()[:200]
                if text and text not in terms:
                    terms.append(text)
            if terms:
                normalized[key] = terms
            continue
        if key in _MULTI_FILTER_KEYS:
            raw_items = value if isinstance(value, (list, tuple)) else [value]
            if not isinstance(raw_items, (list, tuple)):
                raise ValueError(f"invalid form view filter: {key}")
            cleaned: list[str] = []
            for item in raw_items[:_MULTI_FILTER_MAX_VALUES * 2]:
                text = _normalize_filter_text(key, item)
                if text and text not in cleaned:
                    cleaned.append(text)
            if len(cleaned) > _MULTI_FILTER_MAX_VALUES:
                raise ValueError(f"too many values for form view filter: {key}")
            if cleaned:
                normalized[key] = cleaned[0] if len(cleaned) == 1 else cleaned
            continue
        text = _normalize_filter_text(key, value)
        if key in {"dateStart", "dateEnd"}:
            parsed = _parse_date(text)
            if parsed is None or parsed.isoformat() != text:
                raise ValueError(f"invalid form view date filter: {key}")
            text = parsed.isoformat()
        if key == "isCompleted":
            folded = text.casefold()
            if folded not in {"0", "1", "true", "false", "yes", "no", "completed", "incomplete"}:
                raise ValueError("invalid form view completion filter")
            normalized[key] = folded in {"1", "true", "yes", "completed"}
        else:
            normalized[key] = text
    if (
        normalized.get("dateStart")
        and normalized.get("dateEnd")
        and str(normalized["dateStart"]) > str(normalized["dateEnd"])
    ):
        raise ValueError("dateStart must not be later than dateEnd")
    return normalized


def _chart_payload(
    form_key: str,
    summary: Mapping[str, Any],
    trend: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    report = _report_type(form_key)
    charts: dict[str, Any] = {
        "departmentStatus": summary.get("departmentStatus", {"stages": []}),
        "sectionStatus": summary.get("sectionStatus", []),
        "quantityTrend": [dict(item) for item in trend],
    }
    if report in _ROLLUP_REPORTS:
        matrix = summary.get("sectionStageMatrix")
        if isinstance(matrix, Mapping):
            charts["sectionStageMatrix"] = matrix
        counts = summary.get("sectionCounts")
        if isinstance(counts, list):
            charts["sectionCounts"] = counts
        costs = summary.get("sectionCosts")
        if isinstance(costs, list):
            charts["sectionCosts"] = costs
    if report == "ncr_detail":
        charts["departmentCost"] = list(summary.get("departmentCost", []))
        charts["sectionCost"] = list(summary.get("sectionCost", []))
    return charts


def _filter_options(
    rows: Sequence[Mapping[str, Any]],
    section_rollup: Mapping[str, str | None] | None = None,
) -> dict[str, list[str]]:
    options: dict[str, set[str]] = {
        "status": set(),
        "department": set(),
        "section": set(),
        "model": set(),
        "stage": set(),
        "overdueState": set(),
    }
    for row in rows:
        dimensions = row.get("dimensions")
        if isinstance(dimensions, Mapping):
            for key in ("status", "department", "model", "stage"):
                value = str(dimensions.get(key) or "").strip()
                if value:
                    options[key].add(value)
            if section_rollup is None:
                section_value = str(dimensions.get("section") or "").strip()
                if section_value:
                    options["section"].add(section_value)
            else:
                options["section"].add(
                    resolve_section(dimensions.get("section"), section_rollup)
                    or unassigned_label()
                )
        overdue = str(row.get("overdueState") or "").strip()
        if overdue:
            options["overdueState"].add(overdue)
    result: dict[str, list[str]] = {}
    for key, values in options.items():
        if key == "section" and section_rollup is not None:
            # 归集口径：目标按规则顺序，未归集固定最后。
            ordered = [
                target for target in rollup_targets_in_order(section_rollup) if target in values
            ]
            unassigned = unassigned_label()
            if unassigned in values:
                ordered.append(unassigned)
            result[key] = ordered
        else:
            result[key] = sorted(values)[:500]
    return result


def _recomputed_overdue_state(
    form_key: str,
    row: Mapping[str, Any],
    definition: Mapping[str, Any],
    *,
    snapshot_at: str,
    stage_days: int | None,
    late_days: int | None,
) -> str:
    """Re-derive one stored row's overdue state under custom thresholds."""
    report = _report_type(form_key)
    if report == "ncr_detail":
        return "not_applicable"
    values = row.get("values")
    values_list = (
        list(values)
        if isinstance(values, Sequence) and not isinstance(values, (str, bytes))
        else []
    )
    raw_dimensions = row.get("dimensions")
    dimensions: Mapping[str, Any] = (
        raw_dimensions if isinstance(raw_dimensions, Mapping) else {}
    )
    stage = str(dimensions.get("stage") or "")
    status = str(dimensions.get("status") or "")
    workflow = _workflow_dates_from_values(report, stage, values_list, definition)
    if report == "ncr_progress" and not workflow.get("stageStart"):
        # 与发布路径一致：流程起点回退到 PE填写 列（如“起草”等未注册节点）。
        workflow["stageStart"] = _date_text(
            _positional_value(values_list, definition, "PE填写")
        )
    stage_start = workflow.get("stageStart") or row.get("stageStart")
    if report == "tdc_data_model" and not stage_start:
        # 快照行将申请日期持久化为 submittedDate；TDC 没有审批阶段日期列，
        # 因此读取侧阈值重算必须复用该字段作为滞留起点。
        stage_start = row.get("submittedDate") or _date_text(
            _positional_value(values_list, definition, "申请日期")
        )
    row_for_due = {
        "stage": stage,
        "status": status,
        "stageStart": stage_start,
        "stageEnd": workflow.get("stageEnd"),
        "plannedDate": row.get("plannedDate"),
        "isCompleted": bool(row.get("isCompleted")),
    }
    return classify_overdue(
        form_key,
        row_for_due,
        snapshot_at=snapshot_at,
        stage_days=stage_days,
        late_days=late_days,
    )


class DeliverableFormAnalysisService:
    """Read and publish the unified form snapshot contract for the Web UI.

    The service only reads already-collected snapshots.  It never resolves
    credentials, reuses a browser session, acquires a sync lease, or calls an
    external connector.
    """

    def __init__(self, db: Any) -> None:
        self.db = db

    @staticmethod
    def _validate_key(form_key: str) -> str:
        if form_key not in FORM_KEYS:
            raise KeyError(form_key)
        return form_key

    @staticmethod
    def _apply_overdue_thresholds(
        form_key: str,
        rows: list[dict[str, Any]],
        *,
        snapshot_at: str,
        thresholds: Mapping[str, int],
    ) -> list[dict[str, Any]]:
        definition = form_definition(form_key)
        stage_days = thresholds.get("overdueDaysStage")
        late_days = thresholds.get("overdueDaysLate")
        recomputed: list[dict[str, Any]] = []
        for row in rows:
            updated = dict(row)
            updated["overdueState"] = _recomputed_overdue_state(
                form_key,
                row,
                definition,
                snapshot_at=snapshot_at,
                stage_days=stage_days,
                late_days=late_days,
            )
            recomputed.append(updated)
        return recomputed

    @staticmethod
    def _filter_overdue_states(
        rows: list[dict[str, Any]],
        wanted: object,
    ) -> list[dict[str, Any]]:
        if not wanted:
            return rows
        values = wanted if isinstance(wanted, list) else [wanted]
        states = {str(item) for item in values}
        return [row for row in rows if str(row.get("overdueState")) in states]

    def rows(
        self,
        form_key: str,
        filters: Mapping[str, object] | None = None,
        *,
        offset: int = 0,
        limit: int = 200,
        overdue_thresholds: Mapping[str, object] | None = None,
        section_rollup: Mapping[str, str | None] | None = None,
    ) -> dict[str, Any]:
        key = self._validate_key(form_key)
        rollup = section_rollup if _report_type(key) in _ROLLUP_REPORTS else None
        normalized = normalize_form_filters(filters)
        thresholds = normalize_overdue_thresholds(overdue_thresholds)
        section_selected = (
            _selected_sections(normalized.get("section")) if rollup is not None else None
        )
        # D5 复合分组标签（``F620S · 项目件``）不是 stage 值：必须退出 SQL 分页
        # 快路径，改在读取侧按同一套归集原语过滤。
        sql_filters, group_labels = _split_data_model_group_filters(
            _report_type(key), normalized
        )
        if thresholds is None and section_selected is None and not group_labels:
            result = self.db.list_deliverable_form_rows(
                key,
                normalized,
                offset=offset,
                limit=limit,
            )
            if rollup is not None:
                result["items"] = [
                    _attach_section_rollup_target(item, rollup) for item in result["items"]
                ]
            return dict(result)
        latest = self.db.get_latest_deliverable_form_snapshot(key)
        bounded_offset = max(0, int(offset))
        bounded_limit = max(1, min(int(limit), 500))
        if latest is None:
            return {
                "items": [],
                "total": 0,
                "offset": bounded_offset,
                "limit": bounded_limit,
            }
        # 归集筛选（或阈值重算）要求分页发生在 Python 层过滤之后。
        if thresholds:
            sql_filters.pop("overdueState", None)
        if rollup is not None:
            sql_filters.pop("section", None)
        snapshot_at = str(latest.get("snapshot_at") or "")
        all_rows = self.db.list_deliverable_form_snapshot_rows(
            int(latest["id"]),
            sql_filters,
        )
        all_rows = _enrich_data_model_dimensions(key, all_rows)
        if group_labels:
            all_rows = _filter_rows_by_group_label(all_rows, group_labels)
        if thresholds:
            all_rows = self._apply_overdue_thresholds(
                key,
                all_rows,
                snapshot_at=snapshot_at,
                thresholds=thresholds,
            )
            all_rows = self._filter_overdue_states(
                all_rows,
                normalized.get("overdueState"),
            )
        if section_selected is not None:
            all_rows = _filter_rows_by_section_rollup(
                all_rows,
                normalized.get("section"),
                rollup,
            )
        page = all_rows[bounded_offset:bounded_offset + bounded_limit]
        if rollup is not None:
            page = [_attach_section_rollup_target(row, rollup) for row in page]
        return {
            "items": page,
            "total": len(all_rows),
            "offset": bounded_offset,
            "limit": bounded_limit,
        }

    def _sync_status(self, form_key: str) -> dict[str, Any]:
        # form_key → 归档任务 job_key 由单一关联注册表派生（取代
        # `"aras_ewo" if form_key == "VPI-T2-D3"` 的硬编码）。
        deliverable_id = find_deliverable_id_by_form_key(form_key)
        job_key = (
            find_job_key_by_deliverable_id(deliverable_id)
            if deliverable_id
            else None
        ) or form_key
        jobs = self.db.list_archive_jobs()
        job = next(
            (item for item in jobs if str(item.get("job_key") or "") == job_key),
            None,
        )
        if job is None:
            return {
                "jobKey": job_key,
                "state": "idle",
                "enabled": False,
                "credentialConfigured": False,
                "lastAttemptAt": None,
                "lastSuccessAt": None,
                "lastErrorType": None,
                "lastErrorMessage": None,
            }
        return {
            "jobKey": job_key,
            "state": str(job.get("sync_state") or "idle"),
            "enabled": bool(job.get("enabled")),
            "credentialConfigured": bool(job.get("credential_configured")),
            "lastAttemptAt": job.get("last_attempt_at"),
            "lastSuccessAt": job.get("last_success_at"),
            "lastErrorType": job.get("last_error_type"),
            "lastErrorMessage": job.get("last_error_message"),
        }

    def view(
        self,
        form_key: str,
        *,
        filters: Mapping[str, object] | None = None,
        trend_limit: int = 30,
        overdue_thresholds: Mapping[str, object] | None = None,
        section_rollup: Mapping[str, str | None] | None = None,
    ) -> dict[str, Any]:
        key = self._validate_key(form_key)
        rollup = section_rollup if _report_type(key) in _ROLLUP_REPORTS else None
        normalized_filters = normalize_form_filters(filters)
        thresholds = normalize_overdue_thresholds(overdue_thresholds)
        if isinstance(trend_limit, bool) or not 1 <= int(trend_limit) <= 365:
            raise ValueError("trendLimit must be between 1 and 365")
        trend_count = int(trend_limit)
        definition = form_definition(key)
        latest = self.db.get_latest_deliverable_form_snapshot(key)
        # A job may run more than once per day. Read the full bounded history
        # so the 30-natural-day aggregation can select the last snapshot per
        # day instead of the last 30 runs.
        snapshots = self.db.list_deliverable_form_snapshots(key, limit=365)
        latest_rows: list[dict[str, Any]] = []
        link_payload: dict[str, Any] = {
            "scope": "combined",
            "vehicles": [],
            "linkedInstanceCount": 0,
            "note": "",
        }
        # 归集激活时 section 不下推 SQL：读取行后按归集口径在 Python 层逐行过滤，
        # 「未归集」因此是逐行分类而不是值列表展开，不存在截断漏数路径。
        sql_filters = {
            name: value
            for name, value in normalized_filters.items()
            if not (rollup is not None and name == "section")
        }
        # D5 复合分组标签不是 stage 值：SQL 层剔除，读取侧按归集原语过滤。
        sql_filters, group_labels = _split_data_model_group_filters(
            _report_type(key), sql_filters
        )
        effective_filters = dict(sql_filters)
        if thresholds:
            # 阈值覆盖时逾期状态在读取侧重算，SQL 层不再按存储口径过滤。
            effective_filters.pop("overdueState", None)
        if latest is not None:
            latest_rows = self.db.list_deliverable_form_snapshot_rows(
                int(latest["id"]),
                effective_filters,
            )
            latest_rows = _enrich_data_model_dimensions(key, latest_rows)
            if group_labels:
                latest_rows = _filter_rows_by_group_label(latest_rows, group_labels)
            snapshot_at = str(latest.get("snapshot_at") or "")
            if thresholds:
                latest_rows = self._apply_overdue_thresholds(
                    key,
                    latest_rows,
                    snapshot_at=snapshot_at,
                    thresholds=thresholds,
                )
                latest_rows = self._filter_overdue_states(
                    latest_rows,
                    normalized_filters.get("overdueState"),
                )
            if rollup is not None:
                latest_rows = _filter_rows_by_section_rollup(
                    latest_rows,
                    normalized_filters.get("section"),
                    rollup,
                )
            # D5：用户显式声明的「车型 ↔ 架构件单」在读取侧打标（方案 B），
            # 不改落库维度；声明变更后无需重新同步即可生效。
            latest_rows, link_payload = _data_model_link_payload(
                self.db, key, latest_rows, definition
            )
            summary = summarize_form_rows(
                key,
                latest_rows,
                snapshot_at=snapshot_at,
                section_rollup=rollup,
            )
            # Stored schema metadata is historical. The view endpoint must
            # expose the current allowlisted contract after additive schema
            # changes, even when the newest database snapshot predates them.
            schema = definition
            artifacts = latest.get("artifacts") or []
            snapshot = {
                "id": int(latest["id"]),
                "snapshotKey": str(latest.get("snapshot_key") or ""),
                "snapshotAt": snapshot_at,
                "rowCount": int(latest.get("row_count") or 0),
                "sourceRunId": latest.get("source_run_id"),
            }
        else:
            snapshot_at = ""
            latest_rows = []
            summary = summarize_form_rows(
                key,
                [],
                snapshot_at=snapshot_at,
                section_rollup=rollup,
            )
            schema = definition
            artifacts = []
            snapshot = None

        if normalized_filters:
            trend_inputs: list[dict[str, Any]] = []
            for item in snapshots:
                item_rows = self.db.list_deliverable_form_snapshot_rows(
                    int(item["id"]),
                    sql_filters,
                )
                item_rows = _enrich_data_model_dimensions(key, item_rows)
                if group_labels:
                    item_rows = _filter_rows_by_group_label(item_rows, group_labels)
                if rollup is not None:
                    item_rows = _filter_rows_by_section_rollup(
                        item_rows,
                        normalized_filters.get("section"),
                        rollup,
                    )
                item_summary = summarize_form_rows(
                    key,
                    item_rows,
                    snapshot_at=str(item.get("snapshot_at") or ""),
                )
                trend_inputs.append(
                    {
                        "snapshotAt": item.get("snapshot_at"),
                        "summary": item_summary,
                    }
                )
        else:
            trend_inputs = []
            report = _report_type(key)
            for item in snapshots:
                stored_schema = item.get("schema")
                needs_compatibility_recompute = (
                    report in {"ncr_progress", "ncr_detail"}
                    and (
                        not isinstance(stored_schema, Mapping)
                        or "keyColumns" not in stored_schema
                    )
                )
                if needs_compatibility_recompute:
                    item_rows = self.db.list_deliverable_form_snapshot_rows(
                        int(item["id"]),
                    )
                    trend_inputs.append(
                        {
                            "snapshotAt": item.get("snapshot_at"),
                            "summary": summarize_form_rows(
                                key,
                                item_rows,
                                snapshot_at=str(item.get("snapshot_at") or ""),
                            ),
                        }
                    )
                else:
                    trend_inputs.append(item)
        trend = aggregate_daily_trend(trend_inputs, limit=trend_count)
        option_rows = latest_rows
        if latest is not None and normalized_filters:
            # Option discovery is independent from the active selection so a
            # user can add a second value without losing it from the menu.
            option_rows = self.db.list_deliverable_form_snapshot_rows(
                int(latest["id"]),
            )
            if thresholds:
                option_rows = self._apply_overdue_thresholds(
                    key,
                    option_rows,
                    snapshot_at=str(latest.get("snapshot_at") or ""),
                    thresholds=thresholds,
                )
        # 列「上游完全未提供」的快照级事实（建快照时判定并持久化，见
        # source_absent_indexes）。schema 仍按现行契约下发，该字段只作展示口径，
        # 不改变列数与列序；无快照或旧快照没有该字段时为空列表 → 不做降级。
        stored_schema = latest.get("schema") if isinstance(latest, Mapping) else None
        raw_absent = stored_schema.get("sourceAbsentIndexes") if isinstance(stored_schema, Mapping) else None
        source_absent_indexes_payload = [
            int(index)
            for index in (raw_absent if isinstance(raw_absent, Sequence) and not isinstance(raw_absent, (str, bytes)) else [])
            if isinstance(index, int)
        ]
        # 官方列取得状态（快照级 + 逐行计数 + 缺失列）一并透出；旧快照没有该键
        # 时不下发该键（读取行为与升级前完全一致，视为 not_requested）。
        official_columns_payload = _official_columns_payload(stored_schema)
        payload = {
            "formKey": key,
            "reportType": _report_type(key),
            "snapshot": snapshot,
            "snapshotAt": snapshot_at or None,
            "rowCount": int(latest.get("row_count") or 0) if latest else 0,
            "matchedRowCount": int(summary.get("total") or 0),
            "schema": schema,
            "sourceAbsentIndexes": source_absent_indexes_payload,
            "summary": summary,
            "charts": _chart_payload(key, summary, trend),
            "trend": trend,
            "artifacts": artifacts,
            "overdueThresholds": thresholds,
            "sync": self._sync_status(key),
            "filters": {
                "fields": list(definition["filterFields"]) + [
                    "overdueState",
                    "isCompleted",
                ],
                "applied": normalized_filters,
                "options": _filter_options(option_rows, rollup),
            },
        }
        if official_columns_payload is not None:
            payload["officialColumns"] = official_columns_payload
        if _report_type(key) == "tdc_data_model":
            payload["vehicleArchLinks"] = link_payload
        return payload


__all__ = [
    "FORM_KEYS",
    "DeliverableFormAnalysisService",
    "FormSnapshotInput",
    "aggregate_daily_trend",
    "build_form_snapshot",
    "classify_overdue",
    "form_definition",
    "normalize_form_filters",
    "normalize_form_rows",
    "summarize_form_rows",
]
