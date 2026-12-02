"""Public request and response contract for the headless agent CLI."""

from __future__ import annotations

import argparse
import json
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from core.redaction import redact_sensitive_text

FORM_KEYS = (
    "VPI-T2-D3", "aras_paa", "aras_ncr_progress", "aras_ncr_detail", "tdc_data_model", "tdc_sor",
)
OVERDUE = ("overdue", "on_time", "unknown", "not_applicable")
EXIT = {
    "ok": 0, "empty": 10, "no_snapshot": 11, "not_found": 12,
    "blocked": 13, "db_unavailable": 20, "invalid_request": 21, "internal_error": 70,
}
COMMANDS = {
    "help": "help [sign-daily|project-overview|deliverable-forms]",
    "capabilities": "capabilities",
    "sign-daily.show": (
        "sign-daily show --project MODEL --business-date DATE "
        "[--fixture | --input-txt RELTXT [--baseline-txt RELTXT --baseline-date DATE]] "
        "[--limit N] [--charts] [--eml] [--out-dir RELDIR]"
    ),
    "project-overview.list": "project-overview list",
    "project-overview.show": (
        "project-overview show --phase ID [--as-of TIMESTAMP] [--limit N] [--charts --out-dir RELDIR]"
    ),
    "deliverable-forms.list": "deliverable-forms list",
    "deliverable-forms.query": (
        "deliverable-forms query --form FORM [--vehicle MODEL] [--section ROLLUP] "
        "[--status STATUS] [--overdue overdue|on_time|unknown|not_applicable] "
        "[--limit N] [--chart risk|section|ncr-cost --out-dir RELDIR]"
    ),
}
BUDGETS = {
    "stdoutBytes": 32 * 1024, "rows": 50_000, "inputBytes": 64 * 1024**2,
    "chartBytes": 1024**2, "emlBytes": 5 * 1024**2, "artifactBytes": 8 * 1024**2,
    "chartPixels": 2_000_000, "txtBytes": 15 * 1024**2, "txtRows": 5000,
}
SENSITIVE = re.compile(
    r"[\w.+%-]+@[\w.-]+\.[A-Za-z]{2,}|"
    r"(?i:https?://|file://)[^\s<>]+|"
    r"(?:[A-Za-z]:[\\/]|\\\\|(?<!\w)/(?!\s))[^\s<>]+",
)
PHONE = re.compile(r"(?<![A-Za-z0-9])(?:\+?\d[\d ()-]{8,}\d)(?![A-Za-z0-9])")
ISO_DATE_OR_TIMESTAMP = re.compile(
    r"(?<![\d+])(?<!\d-)[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2})?(?:\.[0-9]+)?(?:Z|[+-][0-9]{2}:[0-5][0-9])?)?"
    r"(?!\d|-\d)"
)
DATED_SERIAL = re.compile(r"(?:[a-z0-9]+-)+(?P<date>[0-9]{8})-[0-9]{1,8}", re.IGNORECASE | re.ASCII)
NUMERIC_SERIAL = re.compile(r"(?P<date>[0-9]{8})[0-9]{4}")
DATED_OUTPUT_SEGMENT = re.compile(r"[a-z][a-z0-9_-]*-(?P<date>[0-9]{8})-[0-9]{1,4}", re.IGNORECASE | re.ASCII)
PART_NUMBER = re.compile(r"^[1-9][0-9]{9}(?:$|(?=[ \t]+\S))")
PART_DIRECTION_SLASH = re.compile(r"(?<=[\u3400-\u9fff])\s*/\s*(?=[\u3400-\u9fff])")
SPLIT_MOBILE = re.compile(r"^1[3-9][0-9]{8}[ ()-]+[0-9](?![0-9])")


class Failure(Exception):
    def __init__(self, status: str, code: str, *, retryable: bool = False):
        super().__init__(code)
        self.status = status
        self.code = code
        self.retryable = retryable


def invalid(code: str = "invalid_arguments") -> Failure:
    return Failure("invalid_request", code)


def result(command, source, data=None, *, status="ok", error=None):
    return {
        "schemaVersion": "1.0", "command": command, "status": status, "data": data,
        "error": error, "meta": {
            "source": source, "redaction": "business-minimal-v1",
            "truncated": False, "lists": {}, "warnings": [],
        },
        "artifacts": [],
    }


def error_result(command, source, failure):
    return result(command, source, status=failure.status, error={
        "code": failure.code, "retryable": failure.retryable,
    })


def _ignore_iso_date(match):
    value = match.group()
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return value
    # A separator keeps phone candidates on either side of the date distinct.
    return "\0"


def display(value, limit=80):
    if not isinstance(value, str):
        return None
    clean = "".join(" " if unicodedata.category(ch).startswith("C") else ch for ch in value)
    if SENSITIVE.search(clean) or PHONE.search(ISO_DATE_OR_TIMESTAMP.sub(_ignore_iso_date, clean)):
        return "[已遮蔽]"
    clean = redact_sensitive_text(clean)
    return clean.strip()[:limit] or None


def identifier(value):
    clean = display(value)
    return clean if clean == value and clean else None


def _field_text(value: Any, limit: int) -> bool:
    return (
        isinstance(value, str) and 0 < len(value) <= limit and value == value.strip()
        and not any(unicodedata.category(ch).startswith("C") for ch in value)
        and redact_sensitive_text(value) == value
    )


def sign_project_display(value: Any, *, max_len: int = 256) -> str | None:
    if not _field_text(value, max_len):
        return None
    if SENSITIVE.search(value) or PHONE.search(ISO_DATE_OR_TIMESTAMP.sub(_ignore_iso_date, value)):
        return None
    return value


def sign_project_text(value: str, *, max_len: int = 256) -> str:
    project = sign_project_display(value, max_len=max_len)
    if project is None:
        raise invalid()
    return project


def _valid_business_date(match: re.Match[str]) -> bool:
    digits = match["date"]
    try:
        date(int(digits[:4]), int(digits[4:6]), int(digits[6:]))
    except ValueError:
        return False
    return True


def serial_identifier(value: Any, limit: int = 80) -> str | None:
    if not _field_text(value, limit):
        return None
    dated = DATED_SERIAL.fullmatch(value) or NUMERIC_SERIAL.fullmatch(value)
    if dated:
        return value if _valid_business_date(dated) and not SENSITIVE.search(value) else None
    return value if display(value, limit) == value else None


def part_label(value: Any, limit: int = 80) -> str | None:
    if not _field_text(value, limit):
        return None
    if SPLIT_MOBILE.match(value) or SENSITIVE.search(PART_DIRECTION_SLASH.sub(" ", value)):
        return None
    phone_check = PART_NUMBER.sub("\0", value)
    if PHONE.search(ISO_DATE_OR_TIMESTAMP.sub(_ignore_iso_date, phone_check)):
        return None
    return value


def output_segment_safe(segment: str, limit: int = 120) -> bool:
    if not _field_text(segment, limit):
        return False
    dated = DATED_OUTPUT_SEGMENT.fullmatch(segment)
    if dated:
        return _valid_business_date(dated) and not SENSITIVE.search(segment)
    return display(segment, limit) == segment


def take(reply, name, rows, limit):
    selected = list(rows[:limit])
    reply["meta"]["lists"][name] = {"total": len(rows), "returned": len(selected), "truncated": len(selected) < len(rows)}
    reply["meta"]["truncated"] |= len(selected) < len(rows)
    return selected


_NON_TRUNCATABLE_LISTS = frozenset({"reviewItems"})


def encode_response(reply):
    def encode():
        return (json.dumps(reply, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")

    data = reply["data"] or {}

    def recount_owners():
        owner_meta = reply["meta"]["lists"].get("ownerItems")
        if owner_meta is not None:
            owner_meta["returned"] = sum(group["returned"] for group in data["ownerGroups"])
            owner_meta["truncated"] = owner_meta["returned"] < owner_meta["total"]

    raw = encode()
    while len(raw) > BUDGETS["stdoutBytes"]:
        candidates = []
        for name, meta in reply["meta"]["lists"].items():
            if name in _NON_TRUNCATABLE_LISTS:
                continue
            target = data
            for key in name.split("."):
                target = target.get(key, {}) if isinstance(target, dict) else {}
            if isinstance(target, list) and target:
                if name == "ownerGroups" and target[-1]["items"]:
                    group = target[-1]
                    items = group["items"]
                    candidates.append((len(json.dumps(items[-1], ensure_ascii=False)), items, group))
                else:
                    candidates.append((len(json.dumps(target[-1], ensure_ascii=False)), target, meta))
        if not candidates:
            raise Failure("blocked", "output_budget_exceeded")
        _, target, meta = max(candidates, key=lambda item: item[0])
        target.pop()
        meta["returned"] = len(target)
        if "truncated" in meta:
            meta["truncated"] = True
        recount_owners()
        reply["meta"]["truncated"] = True
        raw = encode()
    return raw


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise invalid()

    def exit(self, status=0, message=None):
        raise invalid()


def _text(value):
    if (
        not value or value != value.strip() or len(value) > 80
        or any(ch in "*?[];,/\\|" or unicodedata.category(ch).startswith("C") for ch in value)
    ):
        raise invalid()
    return value


def _date(value):
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise invalid("invalid_date") from None
    if parsed.isoformat() != value:
        raise invalid("invalid_date")
    return parsed


def _timestamp(value):
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None and "T" in value:
            return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        pass
    raise invalid("invalid_timestamp")


def _limit(value):
    if re.fullmatch(r"[0-9]{1,2}", value) and 1 <= int(value) <= 50:
        return int(value)
    raise invalid("invalid_limit")


@dataclass(frozen=True)
class Root:
    data_root: str | None
    workspace_project: str | None


@dataclass(frozen=True)
class Report:
    project: str
    business_date: date
    fixture: bool
    input_txt: str | None
    baseline_txt: str | None
    baseline_date: date | None
    limit: int
    charts: bool
    eml: bool
    out_dir: str | None


@dataclass(frozen=True)
class Overview:
    phase: str
    as_of: datetime
    limit: int
    charts: bool
    out_dir: str | None


@dataclass(frozen=True)
class Forms:
    form: str
    vehicle: str | None
    section: str | None
    status: str | None
    overdue: str | None
    limit: int
    chart: str | None
    out_dir: str | None


@dataclass(frozen=True)
class Request:
    command: str
    root: Root
    params: Report | Overview | Forms | str | None

    @property
    def source(self):
        if isinstance(self.params, Report):
            if self.params.fixture:
                return "fixture"
            return "txt" if self.params.input_txt else "archive"
        return "static" if self.command in ("help", "capabilities") else "sqlite"


def _parser():
    parser = Parser(add_help=False, allow_abbrev=False)
    roots = parser.add_mutually_exclusive_group()
    roots.add_argument("--data-root")
    roots.add_argument("--workspace-project")
    branches = parser.add_subparsers(dest="domain", required=True)
    help_cmd = branches.add_parser("help", add_help=False)
    help_cmd.add_argument("topic", nargs="?", choices=("sign-daily", "project-overview", "deliverable-forms"))
    branches.add_parser("capabilities", add_help=False)
    groups = {}
    for domain in ("sign-daily", "project-overview", "deliverable-forms"):
        group = branches.add_parser(domain, add_help=False, allow_abbrev=False)
        groups[domain] = group.add_subparsers(dest="action", required=True)

    report = groups["sign-daily"].add_parser("show", add_help=False, allow_abbrev=False)
    report.add_argument("--project", required=True, type=sign_project_text)
    report.add_argument("--business-date", required=True, type=_date)
    mode = report.add_mutually_exclusive_group()
    mode.add_argument("--fixture", action="store_true")
    mode.add_argument("--input-txt")
    report.add_argument("--baseline-txt")
    report.add_argument("--baseline-date", type=_date)
    report.add_argument("--charts", action="store_true")
    report.add_argument("--eml", action="store_true")

    goals = groups["project-overview"]
    goals.add_parser("list", add_help=False)
    overview = goals.add_parser("show", add_help=False, allow_abbrev=False)
    overview.add_argument("--phase", required=True, type=_text)
    overview.add_argument("--as-of", type=_timestamp)
    overview.add_argument("--charts", action="store_true")

    forms_group = groups["deliverable-forms"]
    forms_group.add_parser("list", add_help=False)
    forms = forms_group.add_parser("query", add_help=False, allow_abbrev=False)
    forms.add_argument("--form", required=True, choices=FORM_KEYS)
    for arg in ("vehicle", "section", "status"):
        forms.add_argument(f"--{arg}", type=_text)
    forms.add_argument("--overdue", choices=OVERDUE)
    forms.add_argument("--chart", choices=("risk", "section", "ncr-cost"))
    for branch in (report, overview, forms):
        branch.add_argument("--limit", default=10, type=_limit)
        branch.add_argument("--out-dir")
    return parser


def command_hint(argv):
    for index, item in enumerate(argv):
        if item in ("help", "--help", "capabilities"):
            return "help" if item == "--help" else item
        if index + 1 < len(argv):
            name = f"{item}.{argv[index + 1]}"
            if name in COMMANDS:
                return name
    return None


def parse_request(argv):
    argv = ["help"] if argv == ["--help"] else argv
    seen = set()
    for item in argv:
        if item.startswith("--"):
            if item in seen or "=" in item:
                raise invalid()
            seen.add(item)
    args = vars(_parser().parse_args(argv))
    domain = args.pop("domain")
    action = args.pop("action", None)
    command = f"{domain}.{action}" if action else domain
    root = Root(args.pop("data_root"), args.pop("workspace_project"))
    if root.workspace_project is not None and not re.fullmatch(r"(?:main|p[0-9]{1,4})", root.workspace_project):
        raise invalid("invalid_workspace_project")
    if command in ("help", "capabilities"):
        if root.data_root is not None or root.workspace_project is not None:
            raise invalid("binding_conflict")
        return Request(command, root, args.get("topic"))

    params = None
    if command == "sign-daily.show":
        params = Report(**args)
        if (params.fixture or params.input_txt is not None) and (root.data_root is not None or root.workspace_project is not None):
            raise invalid("binding_conflict")
        if params.fixture and params.project != "DEMO-A":
            raise invalid("fixture_project")
        if params.input_txt == "":
            raise invalid("invalid_txt")
        if params.baseline_txt is not None or params.baseline_date is not None:
            if not (params.input_txt and params.baseline_txt and params.baseline_date):
                raise invalid("baseline_pair_required")
            if params.baseline_date >= params.business_date:
                raise invalid("invalid_baseline_date")
        _artifact_args(params.out_dir, params.charts or params.eml)
    elif command == "project-overview.show":
        args["as_of"] = args["as_of"] or datetime.now(timezone.utc)
        params = Overview(**args)
        _artifact_args(params.out_dir, params.charts)
    elif command == "deliverable-forms.query":
        params = Forms(**args)
        if params.form == "tdc_sor" and (params.section or params.chart == "section"):
            raise invalid("unsupported_filter")
        if params.chart == "ncr-cost" and params.form != "aras_ncr_detail":
            raise invalid("unsupported_filter")
        _artifact_args(params.out_dir, params.chart is not None)
    return Request(command, root, params)


def _artifact_args(out_dir, requested):
    if (out_dir is not None) != requested:
        raise invalid("artifact_options")
