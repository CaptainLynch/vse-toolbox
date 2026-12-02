import json
import sqlite3
from contextlib import closing

import pytest

from tests.test_agent_cli_contract import invoke


def form_database(tmp_path, key, rows, *, count=None):
    root = tmp_path / "root"
    (root / "data").mkdir(parents=True)
    path = root / "data" / "vse_toolbox.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE deliverable_form_snapshots(id,form_key,report_type,snapshot_at,row_count,schema_json);
            CREATE TABLE deliverable_form_rows(id,snapshot_id,row_key,row_number,sheet_name,values_json,dimensions_json,
                cost_json,is_completed,submitted_date,planned_date,overdue_state,status_key,department_key,section_key,
                model_key,stage_key);
            CREATE TABLE app_settings(setting_key,value_json);
        """)
        db.execute("INSERT INTO deliverable_form_snapshots VALUES (1,?,?,?,?,'{}')",
                   (key, key, "2026-11-23T17:00:00Z", len(rows) if count is None else count))
        for index, (values, dims, cost) in enumerate(rows, 1):
            db.execute(
                "INSERT INTO deliverable_form_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (index, 1, str(index), index, "", json.dumps(values), json.dumps(dims), json.dumps(cost), 0,
                 "2026-11-23", None, "unknown", dims.get("status", ""), "", dims.get("section", ""),
                 dims.get("model", ""), dims.get("stage", "")),
            )
        db.commit()
    return root


def query(tmp_path, root, key, *flags):
    return invoke(tmp_path, "--data-root", str(root), "deliverable-forms", "query", "--form", key, *flags)


def test_missing_evidence_and_real_empty(tmp_path):
    root = form_database(tmp_path, "tdc_sor", [], count=2)
    code, reply = query(tmp_path, root, "tdc_sor")
    assert code == 20
    assert reply["error"] == {"code": "evidence_incomplete", "retryable": False}
    with closing(sqlite3.connect(root / "data" / "vse_toolbox.db")) as db:
        db.execute("UPDATE deliverable_form_snapshots SET row_count=0")
        db.commit()
    code, reply = query(tmp_path, root, "tdc_sor")
    assert code == 10
    assert reply["data"]["emptyReason"] == "source_empty"


def test_cost_uses_physical_rows(tmp_path):
    from services.deliverable_form_analysis import form_definition

    definition = form_definition("aras_ncr_detail")
    labels = [item["label"] for item in definition["columns"]]
    values = [None] * len(labels)
    values[labels.index("NCR编号")] = "TEST-1"
    dims = {"model": "DEMO-A", "section": "", "status": "进行中"}
    root = form_database(tmp_path, "aras_ncr_detail", [
        (values, dims, {"investment": {"estimate": "1,234"}}),
        (values, dims, {"investment": {"estimate": "-1234", "approved": 0}}),
    ])
    code, reply = query(tmp_path, root, "aras_ncr_detail", "--vehicle", "DEMO-A")
    assert code == 0, reply
    data = reply["data"]
    assert data["physicalRowCount"] == 2 and data["metricCount"] == 1
    assert data["costMetrics"]["investmentEstimate"] == {"amount": 0, "count": 2, "unit": "万元"}
    assert data["costMetrics"]["investmentApproved"]["count"] == 1
    assert data["costMetrics"]["vehicleChangeApproved"]["amount"] is None


def values_for(form, **by_label):
    from services.deliverable_form_analysis import form_definition

    columns = form_definition(form)["columns"]
    values = [""] * (1 + max(column["index"] for column in columns))
    for label, value in by_label.items():
        index = next(column["index"] for column in columns if column["label"] == label)
        values[index] = value
    return values


def test_d5_declarations_before_filters_and_independent_grains(tmp_path):
    key = "tdc_data_model"

    def row(model, serial, instance, status):
        values = values_for(key, **{"项目/车型": model, "流水单号": serial, "实例号": instance, "状态": status})
        return values, {"stage": model, "status": status, "model": "发布属性非车型"}, {}

    root = form_database(tmp_path, key, [
        row("620S", "PROJECT-1", "PI-1", "4"),
        row("F625M", "PROJECT-2", "PI-2", "2"),
        row("Ar-Demo", "ARCH-A", "", "4"),
        row("Ar-Demo", "ARCH-B", "", "2"),
        row("Ar-Demo", "ARCH-C", "SHARED", "2"),
        row("Ar-Demo", "ARCH-D", "SHARED", "2"),
        row("Ar-Demo", "ARCH-X", "CONFLICT-1", "2"),
        row("Ar-Demo", "ARCH-X", "CONFLICT-2", "2"),
        row("F620S产品项目", "", "PI-NOSERIAL", "2"),
        row("Ar-Demo", "UNDECLARED", "UA-1", "2"),
    ])
    path = root / "data" / "vse_toolbox.db"
    _, absent = query(tmp_path, root, key, "--vehicle", "F620S")
    assert absent["data"]["d5"]["linksAvailable"] is False
    assert absent["data"]["d5"]["linkedInstanceCount"] is None
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE data_model_vehicle_arch_links(vehicle,serial,active)")
        db.commit()
        assert query(tmp_path, root, key)[1]["data"]["d5"]["linkedInstanceCount"] == 0
        db.executemany("INSERT INTO data_model_vehicle_arch_links VALUES(?,?,1)", [
            ("F620S", serial) for serial in ("ARCH-A", "ARCH-B", "ARCH-C", "ARCH-D", "ARCH-X", "MISSING", "PROJECT-1")
        ] + [("F625M", "ARCH-A")])
        db.commit()
    code, reply = query(tmp_path, root, key)
    assert code == 0, reply
    totals = reply["data"]["d5"]
    assert totals["linkedInstanceCount"] == 3
    assert totals["linkedDistinctSerialCount"] == 4
    assert totals["combinedDistinctSerialCount"] == 6
    assert totals["missingSerialCount"] == 1
    assert totals["linkCounts"] == {"matched": 5, "source_mismatch": 1, "missing": 1, "conflict": 1}
    code, reply = query(tmp_path, root, key, "--vehicle", "620S", "--status", "已完成")
    assert code == 0, reply
    assert reply["data"]["physicalRowCount"] == 2
    assert reply["data"]["statistics"]["inFlightCount"] == 0
    filtered = reply["data"]["d5"]
    assert filtered["linkCounts"]["matched"] == 4
    assert filtered["linkedInstanceCount"] == 1
    assert {item["vehicle"] for item in filtered["linkDetails"]} == {"F620S"}
    assert all(not item["handoff"]["canLookup"] for item in reply["data"]["focusItems"])


def test_sor_vehicle_and_beijing_snapshot_day(tmp_path):
    key = "tdc_sor"
    values = values_for(key, **{"流水单号": "SOR-123", "车型项目": "DEMO-A"})
    root = form_database(tmp_path, key, [(values, {"stage": "DEMO-A", "model": "PROCESS", "status": "审批中"}, {})])
    code, reply = query(tmp_path, root, key, "--vehicle", "DEMO-A")
    assert code == 0, reply
    data = reply["data"]
    assert data["sectionDistribution"] is None
    assert data["statistics"]["stagnation"]["max"] == 1
    item, = data["focusItems"]
    assert item["handoff"] == {"formKey": key, "recordNo": "SOR-123", "partNo": None, "canLookup": True}
    assert query(tmp_path, root, key, "--vehicle", "PROCESS")[1]["data"]["emptyReason"] == "no_match"


def test_section_rollup_and_unknown_value(tmp_path):
    from core.section_rollup import ROLLUP_SETTINGS_KEY, unassigned_label

    key = "aras_paa"
    root = form_database(tmp_path, key, [
        ([], {"section": "A", "status": "PROC"}, {}),
        ([], {"section": "B", "status": "PROC"}, {}),
        ([], {"section": "", "status": "PROC"}, {}),
    ])
    rules = {"version": 1, "targets": [{"target": "合并科室", "aliases": ["A", "B"]}]}
    with closing(sqlite3.connect(root / "data" / "vse_toolbox.db")) as db:
        db.execute("INSERT INTO app_settings VALUES (?,?)", (ROLLUP_SETTINGS_KEY, json.dumps(rules)))
        db.commit()
    code, reply = query(tmp_path, root, key, "--section", unassigned_label())
    assert code == 0, reply
    assert reply["data"]["physicalRowCount"] == 1
    assert reply["data"]["sectionDistribution"] == [
        {"label": unassigned_label(), "count": reply["data"]["metricCount"]}
    ]
    assert query(tmp_path, root, key, "--section", "合并科室")[1]["data"]["physicalRowCount"] == 2


@pytest.mark.parametrize("row_count,expected", [(20001, 0), (50001, 13)])
def test_full_metric_grain_without_web_default_limit(tmp_path, row_count, expected):
    key = "tdc_sor"
    root = form_database(tmp_path, key, [], count=row_count)
    with closing(sqlite3.connect(root / "data" / "vse_toolbox.db")) as db:
        db.executemany(
            "INSERT INTO deliverable_form_rows VALUES (?,?,?,?,'','[]','{}','{}',0,"
            "'2026-11-23',NULL,'unknown','','','','','')",
            ((index, 1, str(index), index) for index in range(1, row_count + 1)),
        )
        if expected == 0:
            db.execute(
                "INSERT INTO deliverable_form_snapshots VALUES(0,?,?,?,0,'{}')",
                (key, key, "2026-11-23T17:00:00Z"),
            )
        db.commit()
    code, reply = query(tmp_path, root, key)
    assert code == expected, reply
    if code == 0:
        assert reply["data"]["metricCount"] == row_count
        assert reply["meta"]["lists"]["focusItems"]["returned"] == 10
    else:
        assert reply["error"]["code"] == "input_budget_exceeded"
