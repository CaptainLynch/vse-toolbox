import json
import csv
import io
import sqlite3
from contextlib import closing

import pytest

from tests.test_agent_cli_contract import invoke

DATE = "2026-11-24"
BASE = ("sign-daily", "show", "--project", "DEMO-A", "--business-date", DATE)


def test_fixture_uses_scoped_composition(tmp_path):
    code, reply = invoke(tmp_path, *BASE, "--fixture")
    assert code == 0
    data = reply["data"]
    assert data["provenance"]["synthetic"]
    assert data["provenance"]["scopeProofVersion"] == 1
    assert data["provenance"]["sourceCounts"] == {"tdc": 3, "ibom": 0}
    assert data["summary"]["total"]["flows"] == 3
    assert data["progress"]["regressCount"] == 1
    assert data["progress"]["newlyCompletedCount"] == 1
    assert data["progress"]["newCount"] == 1
    assert data["progress"]["removedCount"] == 1
    assert all(group["owner"].startswith("演示") for group in data["ownerGroups"])
    items = [item for group in data["ownerGroups"] for item in group["items"]]
    assert any(item["addSign"] for item in items)
    assert any(item["returned"] for item in items)


def archive(tmp_path):
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    path = data / "vse_toolbox.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            "CREATE TABLE p_sign_daily_scheduled_reports(project_id,job_id,business_date,"
            "generated_at,data_date,export_blocked,status_gate_json,result_json)"
        )
    return path


def save(path, payload, *, gate=False, flag=0, business_date=DATE):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            "INSERT INTO p_sign_daily_scheduled_reports VALUES (?,?,?,?,?,?,?,?)",
            ("sign-daily", "daily_report", business_date, DATE, DATE, flag,
             json.dumps({"blocked": gate}), json.dumps(payload)),
        )
        conn.commit()


@pytest.mark.parametrize("variant", ["column", "status", "missing", "legacy", "numeric"])
def test_archive_refuses_latest_without_publish(tmp_path, variant):
    from services.agent_cli.sign_daily import compose_offline
    from services.agent_cli.contract import parse_request

    raw, _ = compose_offline(parse_request([*BASE, "--fixture"]).params)
    raw["scopeKey"] = json.dumps({"projects": ["DEMO-A"], "departments": []})
    root = tmp_path / "root"
    root.mkdir()
    path = archive(root)
    save(path, raw)
    if variant == "missing":
        raw.pop("statusGate")
    if variant == "legacy":
        raw.pop("scopeProof")
    if variant == "numeric":
        raw["statusGate"]["codes"] = [{"code": "12", "flows": 1}]
    save(path, raw, gate=variant == "status", flag=int(variant == "column"))
    work = tmp_path / "work"
    work.mkdir()
    code, result = invoke(
        work, "--data-root", str(root), *BASE, "--charts", "--eml", "--out-dir", "blocked",
    )
    assert code == 13
    assert result["data"] is None
    assert result["artifacts"] == []
    assert not (work / "blocked").exists()


def configured_report():
    from services.agent_cli.sign_daily import compose_offline
    from services.agent_cli.contract import parse_request

    raw, _ = compose_offline(parse_request([*BASE, "--fixture"]).params)
    raw["scopeKey"] = json.dumps({"projects": ["DEMO-A"], "departments": ["车身科"]})
    return raw


def test_archive_exact_scope_and_dual_source_counts(tmp_path):
    raw = configured_report()
    raw["sourceCounts"] = {"tdc": 2, "ibom": 1}
    path = archive(tmp_path)
    save(path, {**raw, "sourceCounts": {"tdc": 3, "ibom": 0}})
    save(path, raw)
    save(path, {**raw, "projectLabel": "DEMO-B", "scopeKey": '{"projects":["DEMO-B"]}'}, gate=True)
    save(path, {**raw, "scopeKey": '{"projects":["DEMO-A","DEMO-B"]}'}, gate=True)
    save(path, {**raw, "scopeKey": '{"projects":[]}'}, gate=True)
    save(path, raw, flag=1, business_date="2026-11-23")
    code, reply = invoke(tmp_path, "--data-root", str(tmp_path), *BASE)
    assert code == 0, reply
    assert reply["data"]["scope"]["departments"] == ["车身科"]
    assert reply["data"]["provenance"]["sourceCounts"] == {"tdc": 2, "ibom": 1}
    assert "DEMO-B" not in json.dumps(reply)
    jsonschema = pytest.importorskip("jsonschema")
    from tests.test_agent_cli_contract import ROOT

    jsonschema.validate(reply, json.loads((ROOT / "schemas" / "agent_cli_v1.schema.json").read_text(encoding="utf-8")))


@pytest.mark.parametrize("collision,correct_timestamp", [(False, True), (True, True), (False, False)])
def test_legacy_archive_requires_exact_full_snapshot(tmp_path, collision, correct_timestamp):
    from tests.test_agent_cli_forms import form_database

    at = f"{DATE}T08:00:00+08:00"
    raw = configured_report()
    raw.update(snapshotAt=at, baseline=None, baseDate=None, progress=None, delta=None)
    raw.pop("scopeProof")
    root = form_database(tmp_path, "tdc_data_model", [
        (["DEMO-01", "DEMO-A"], {}, {}), (["DEMO-02", "DEMO-A"], {}, {}), (["DEMO-03", "DEMO-A"], {}, {}),
        (["DEMO-01" if collision else "OTHER", "DEMO-B"], {}, {}),
    ])
    path = archive(root)
    with closing(sqlite3.connect(path)) as db:
        exact = at if correct_timestamp else f"{DATE}T08:00:01+08:00"
        schema = json.dumps({"headerRows": [["流水单号", "项目/车型"]], "coverage": {"kind": "all"}})
        db.execute("UPDATE deliverable_form_snapshots SET snapshot_at=?, schema_json=?", (exact, schema))
        db.execute("CREATE TABLE p_sign_daily_snapshot_rows(serial, project)")
        db.execute("INSERT INTO p_sign_daily_snapshot_rows VALUES ('SAME','DEMO-A')")
        db.commit()
    save(path, raw)
    code, reply = invoke(tmp_path, "--data-root", str(root), *BASE)
    if collision or not correct_timestamp:
        assert code == 13 and reply["error"]["code"] == "scope_unverified"
    else:
        assert code == 0 and reply["data"]["provenance"]["scopeProofVersion"] is None
        assert reply["data"]["progress"] is None


def write_txt(path, records, encoding="utf-16", *, headers=None):
    from services.tdc_official_rows import official_contract_headers

    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter="\t")
    if headers is None:
        headers = official_contract_headers("data_model")
    writer.writerow(headers)
    writer.writerows([record.get(name, "") for name in headers] for record in records)
    path.write_bytes(output.getvalue().encode(encoding))


def test_ibom_txt_provenance(tmp_path):
    from datetime import date
    from services.agent_cli.sign_fixture import fixture
    from services.tdc_official_rows import variant_file_headers

    source, _, _ = fixture(date.fromisoformat(DATE))
    write_txt(tmp_path / "ibom.txt", source.records, headers=variant_file_headers("data_model", "ibom"))
    code, reply = invoke(tmp_path, *BASE, "--input-txt", "ibom.txt")
    assert code == 0
    assert reply["data"]["provenance"]["sourceCounts"] == {"tdc": 0, "ibom": 3}


def test_sign_progress_preserves_business_serials(tmp_path):
    from datetime import date

    from services.agent_cli.sign_fixture import fixture

    source, store, _ = fixture(date.fromisoformat(DATE))
    serials = {"DEMO-01": "3D-20261201-001", "DEMO-02": "IBOM-20261119-01", "DEMO-03": "202612010001"}
    for name, rows in (("source.txt", source.records), ("base.txt", store.baseline.records)):
        write_txt(tmp_path / name, [
            {**row, "流水单号": serials.get(row["流水单号"], row["流水单号"])} for row in rows
        ])

    code, reply = invoke(
        tmp_path, *BASE, "--input-txt", "source.txt", "--baseline-txt", "base.txt", "--baseline-date", "2026-11-23",
    )

    assert code == 0, reply
    data = reply["data"]
    assert {item["serial"] for item in data["progress"]["items"]} == set(serials.values())
    assert [item["serial"] for item in data["regressItems"]] == [serials["DEMO-01"]]


@pytest.mark.parametrize("encoding,expected", [("utf-16", 0), ("utf-8-sig", 0), ("gbk", 21), ("utf-8", 21)])
def test_unicode_txt_only(tmp_path, encoding, expected):
    from datetime import date
    from services.agent_cli.sign_fixture import fixture

    source, baseline, _ = fixture(date.fromisoformat(DATE))
    for name, rows in (("source.txt", source.records), ("base.txt", baseline.baseline.records)):
        write_txt(tmp_path / name, rows, encoding)
    opts = (*BASE, "--input-txt", "source.txt", "--baseline-txt", "base.txt", "--baseline-date", "2026-11-23")
    code, reply = invoke(tmp_path, *opts)
    assert code == expected, reply
    assert sorted(x.name for x in tmp_path.iterdir()) == ["base.txt", "source.txt"]
    if code == 0:
        assert reply["data"]["provenance"]["settingsSource"] == "release_seed"
        assert reply["data"]["summary"]["total"]["flows"] == 3
        assert reply["data"]["snapshotAt"] is None
        assert reply["data"]["progress"]["regressCount"] == 1
    code, reply = invoke(tmp_path, *opts, "--eml", "--out-dir", "blocked")
    assert code == 13 and reply["error"]["code"] == "manual_eml_unavailable"


def test_independent_upgrade_sha256(tmp_path):
    import shutil

    from services.agent_cli.sign_modules import CORE_FILES
    from tests.test_agent_cli_contract import ROOT

    path = archive(tmp_path)
    save(path, configured_report())
    updates = path.parent / "plugin-updates"
    installed = updates / "installed" / "sign-daily" / "1.0.0"
    (installed / "seeds").mkdir(parents=True)
    (updates / "active.json").write_text(json.dumps({
        "plugins": {"sign-daily": {"version": "1.0.0"}}
    }), encoding="utf-8")
    for name in CORE_FILES:
        shutil.copyfile(ROOT / "plugins" / "sign_daily" / name, installed / name)
    opts = ("--data-root", str(tmp_path), *BASE)
    assert invoke(tmp_path, *opts)[0] == 0
    (installed / "scheduled.py").write_bytes(b"DIFFERENT_SOURCE")
    code, reply = invoke(tmp_path, *opts)
    assert code == 13 and reply["error"]["code"] == "sign_version_mismatch"
    assert invoke(tmp_path, *BASE, "--fixture")[0] == 0


def test_historical_v1_payload_without_source_counts_validates_both_schemas(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    from tests.test_agent_cli_contract import ROOT

    code, reply = invoke(tmp_path, *BASE, "--fixture")
    assert code == 0
    legacy = json.loads(json.dumps(reply))
    legacy["data"]["provenance"].pop("sourceCounts", None)
    for schema_name in ("agent_cli_v1.schema.json", "agent_cli_aipro_v1.schema.json"):
        schema = json.loads((ROOT / "schemas" / schema_name).read_text(encoding="utf-8"))
        jsonschema.validate(legacy, schema)


def test_inconsistent_source_counts_projected_as_none(tmp_path):
    raw = configured_report()
    raw["sourceCounts"] = {"tdc": 99, "ibom": 0}
    path = archive(tmp_path)
    save(path, raw)
    code, reply = invoke(tmp_path, "--data-root", str(tmp_path), *BASE)
    assert code == 0
    assert reply["data"]["provenance"]["sourceCounts"] is None
