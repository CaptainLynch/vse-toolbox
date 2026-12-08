import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def invoke(cwd, *args):
    run = subprocess.run(
        [sys.executable, "-B", str(ROOT / "webui.py"), "--agent-cli", *args],
        cwd=cwd, capture_output=True, timeout=15,
    )
    assert len(run.stdout.splitlines()) == 1
    assert run.stdout.endswith(b"\n")
    assert not run.stderr
    return run.returncode, json.loads(run.stdout.decode("utf-8"))


@pytest.mark.parametrize("args,code", [
    (("help",), 0),
    (("--help",), 0),
    (("capabilities",), 0),
    (("capabilitie",), 21),
    (("sign-daily", "show", "--business-date", "2026-11-24"), 21),
    (("sign-daily", "show", "--project", "DEMO-A", "--business-date", "2026-02-30"), 21),
    (("sign-daily", "show", "--project", "A", "--project", "B"), 21),
    (("deliverable-forms", "query", "--form", "tdc_sor", "--section", "Body"), 21),
])
def test_cli_envelope(tmp_path, args, code):
    actual, reply = invoke(tmp_path, *args)
    assert actual == code
    assert reply["schemaVersion"] == "1.0"
    assert reply["status"] == ("ok" if code == 0 else "invalid_request")
    assert list(tmp_path.iterdir()) == []


def test_schema(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((ROOT / "schemas" / "agent_cli_v1.schema.json").read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator.check_schema(schema)
    for args in [("help", "sign-daily"), ("capabilities",), ("wrong",)]:
        jsonschema.validate(invoke(tmp_path, *args)[1], schema)


@pytest.mark.parametrize("value", [
    "2026-11-25",
    "2026-11-25 VSE测试包冒烟验证",
    "2026-11-25-VSE测试包冒烟验证",
    "report-2026-11-25",
    "日报2026-11-25签署",
    "归档 2026-11-25 08:30 汇总",
    "归档-2026-11-25T08:30:07.125Z-汇总",
    "归档2026-11-25 08:30:07.125+08:00完成",
    "区间 2026-11-24T08:30-05:00 到 2026-11-25 08:30",
])
def test_display_preserves_iso_dates_in_business_text(value):
    from services.agent_cli.contract import display

    assert display(value) == value


@pytest.mark.parametrize("value", [
    "13812345678", "138-1234-5678", "+86 138 1234 5678", "0772-1234567", "021 12345678",
    "2026-11-25 13812345678", "138-1234-5678 2026-11-25T08:30Z",
    "2026-11-25+13812345678", "139-2026-11-25", "2026-02-30",
    "2026-11-25@example.invalid", "https://example.invalid/2026-11-25",
    r"C:\Reports\2026-11-25", r"\\server\reports\2026-11-25", "/reports/2026-11-25",
])
def test_display_masks_sensitive_text_with_or_without_date(value):
    from services.agent_cli.contract import display

    assert display(value) == "[已遮蔽]"


def test_display_redacts_credentials_alongside_dates():
    from services.agent_cli.contract import display

    assert display("2026-11-25 token=synthetic-token") == "2026-11-25 token=[redacted]"
    assert display("token=2026-11-25") == "token=[redacted]"


@pytest.mark.parametrize("value", ["A/B [CKD], 总成", "310S Pick up S15 PFI CKD BR", "型" * 255 + "𠀀"])
def test_sign_project_preserves_full_exact_text(value):
    from services.agent_cli.contract import parse_request, sign_project_display

    request = parse_request(["sign-daily", "show", "--project", value, "--business-date", "2026-11-24"])
    assert request.params.project == sign_project_display(value) == value


@pytest.mark.parametrize("value", [
    None, 123, "", " 型号", "型号 ", "型\n号", "型\r号", "型\t号", "型\u200b号", "型" * 257,
    "13812345678", "0772-1234567", "021 12345678", "139-2026-11-25", "2026-02-30",
    "demo@example.invalid", "https://example.invalid/path", r"C:\Reports\demo",
    r"\\server\reports\demo", "/reports/2026-11-25", "车型 token=synthetic",
])
def test_sign_project_rejects_unsafe_text(value):
    from services.agent_cli.contract import Failure, sign_project_display, sign_project_text

    assert sign_project_display(value) is None
    with pytest.raises(Failure, match="invalid_arguments"):
        sign_project_text(value)


@pytest.mark.parametrize("value", ["3D-20261201-001", "IBOM-20261119-01", "202612010001", "DEMO-01", "TDC20261201001"])
def test_serial_projection_preserves_business_identifiers(value):
    from services.agent_cli.contract import serial_identifier

    assert serial_identifier(value) == value


@pytest.mark.parametrize("value", [
    "2450123456", "2450123456 前围板", "前 /右前门内板", "前/右前门内板",
])
def test_part_projection_preserves_business_labels(value):
    from services.agent_cli.contract import part_label

    assert part_label(value) == value


@pytest.mark.parametrize("value", [
    "13812345678", "0772-1234567", "021 12345678", "0211234567", "139-2026-11-25", "2026-02-30",
    "demo@example.invalid", "https://example.invalid/path", r"C:\Reports\demo", r"\\server\reports\demo",
    "/reports/2026-11-25", "token=synthetic", "前 /右前门内板 token=synthetic", "前/右前门内板 13812345678",
    "2450123456 13812345678", "2450123456 /reports/demo", "2450123456\t前围板", "1381234567 8",
])
def test_field_projections_do_not_bypass_sensitive_checks(value):
    from services.agent_cli.contract import output_segment_safe, part_label, serial_identifier

    assert serial_identifier(value) is None
    assert part_label(value) is None
    assert output_segment_safe(value) is False


@pytest.mark.parametrize("value", ["3D-20260230-001", "202602300001", "S15-20261301-1"])
def test_serial_projection_rejects_impossible_business_dates(value):
    from services.agent_cli.contract import serial_identifier

    assert serial_identifier(value) is None


def test_byte_budget_preserves_group_totals():
    from services.agent_cli.contract import encode_response, result, take

    reply = result("sign-daily.show", "fixture", {})
    rows = [
        {"owner": f"演示{index}", "total": 50, "returned": 50, "items": [{"serial": "中" * 75}] * 50}
        for index in range(50)
    ]
    reply["data"]["ownerGroups"] = take(reply, "ownerGroups", rows, 50)
    reply["meta"]["lists"]["ownerItems"] = {"total": 2500, "returned": 2500, "truncated": False}
    raw = encode_response(reply)
    assert len(raw) <= 32768 and raw.endswith(b"\n")
    decoded = json.loads(raw)
    owner_items = decoded["meta"]["lists"]["ownerItems"]
    assert owner_items["total"] == 2500
    assert owner_items["returned"] == sum(len(group["items"]) for group in decoded["data"]["ownerGroups"])
    assert owner_items["truncated"] and decoded["meta"]["truncated"]


def test_byte_budget_never_pops_review_items():
    from services.agent_cli.contract import Failure, encode_response, result

    reply = result("sign-daily.inspect", "txt", {
        "projects": [{"project": f"项目{i}"} for i in range(10)],
        "reviewItems": [{"candidateId": f"lc_{i:016x}", "key": "长" * 200, "names": ["长" * 200]} for i in range(60)],
    })
    reply["meta"]["lists"]["projects"] = {"total": 10, "returned": 10, "truncated": False}
    reply["meta"]["lists"]["reviewItems"] = {"total": 60, "returned": 60, "truncated": False}
    with pytest.raises(Failure) as info:
        encode_response(reply)
    assert info.value.status == "blocked" and info.value.code == "output_budget_exceeded"
    assert len(reply["data"]["reviewItems"]) == 60
