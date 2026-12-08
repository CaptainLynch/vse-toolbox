import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone

import pytest

from services.agent_cli import aipro, aipro_settings as config_core
from services.agent_cli.contract import Failure
from services.agent_cli.sign_modules import CONTRACT_FILES, leaf
from tests.test_aipro_dual_source import BASE, DAY, IBOM, TDC, export, offline as _offline, package as _package
from tests.test_aipro_dual_source import row, validate
from tests.test_aipro_packaging import ROOT, _isolated_env, _prior, _run_node

offline = _offline
package = _package


def settings_doc():
    return {
        "version": 1, "revision": 0,
        "roster": {"mode": "overlay", "rows": []},
        "rules": {"mode": "overlay", "rows": []},
        "vocabulary": None, "personAreas": {}, "areaNames": {},
    }


def rule(rule_id, name="演示单元", **changes):
    return {"id": rule_id, "name": name, "remark": "", "aliases": "", "enabled": True, "deleted": False, **changes}


def roster(name, department, deleted=False):
    return dict(name=name, department=department, deleted=deleted)


def write_settings(config, doc):
    config.mkdir(exist_ok=True)
    (config / "settings.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


def test_config_v2_reports_effective_modes_and_rule_order(tmp_path, offline):
    config = tmp_path / "config"
    export(tmp_path / "i.xlsx", "ibom", [row(IBOM, 零件名称="演示单元")])
    doc = settings_doc()
    doc["revision"] = 2
    doc["rules"] = {"mode": "replace", "rows": [rule("LC10"), rule("LC2"), rule("LC0", enabled=False)]}
    write_settings(config, doc)
    code, reply, _ = offline("inspect", "--config-dir", str(config), slots=[])
    assert code == 0, reply
    validate(reply)
    data = reply["data"]
    assert (data["settingsSource"], data["configVersion"], data["configRevision"]) == ("external_config", 1, 2)
    assert (data["rosterMode"], data["rulesMode"]) == ("overlay", "replace")
    assert data["reviewItems"][0]["rule"] == "LC2"
    vocab = leaf("settings").default_vocabulary()
    expected = {
        "rules": [
            {"ruleId": "LC2", "coreGroups": [["演示单元"]], "excludes": []},
            {"ruleId": "LC10", "coreGroups": [["演示单元"]], "excludes": []},
        ],
        "vocab": vocab,
    }
    canonical = json.dumps(expected, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    assert data["rulesDigest"] == hashlib.sha256(canonical).hexdigest()
    doc["rules"]["rows"] += [rule("LC1"), rule("LC01")]
    write_settings(config, doc)
    assert offline("inspect", "--config-dir", str(config), slots=[])[1]["data"]["reviewItems"][0]["rule"] == "LC01"


def test_damage_fails_closed_even_with_backup(tmp_path, offline):
    config = tmp_path / "config"
    backup = config / "backups" / "settings"
    backup.mkdir(parents=True)
    (backup / "0.json").write_text(json.dumps(settings_doc()), encoding="utf-8")
    args = ("--config-dir", str(config))
    assert offline("inspect", *args)[1]["error"]["code"] == "config_unavailable"
    for raw in (b"{", b'{"version":1,"version":1}', b" " * (2 * 1024**2 + 1)):
        (config / "settings.json").write_bytes(raw)
        code, reply, _ = offline("inspect", *args)
        expected = (13, "config_budget_exceeded") if len(raw) > 2 * 1024**2 else (21, "config_invalid")
        assert (code, reply["error"]["code"]) == expected
        validate(reply)
        assert (config / "settings.json").read_bytes() == raw


@pytest.mark.parametrize("fmt", ["utf8-csv", "gbk-csv", "utf16-tsv"])
def test_tables_preserve_tombstones_and_csv_fields(fmt):
    doc = settings_doc()
    doc["roster"]["rows"] = [roster("样例甲", "结构工程科"), roster("样例乙", "", True)]
    doc["rules"]["rows"] = [
        rule("LC9", aliases='甲,"乙"\r\n丙', enabled=False), {"id": "LC7", "deleted": True},
    ]
    validated = config_core.validate_settings(doc)
    for dataset in ("roster", "rules"):
        raw = config_core.export_table(validated, dataset, "local", fmt)
        assert config_core.parse_table(raw, dataset, "local", fmt, validated) == validated[dataset]["rows"]
        effective = config_core.export_table(validated, dataset, "effective", fmt)
        restored = config_core.parse_table(effective, dataset, "effective", fmt, validated)
        assert not any(item["deleted"] for item in restored)
        primary = "name" if dataset == "roster" else "id"
        assert next(item for item in validated[dataset]["rows"] if not item["deleted"]) in restored
        assert len({item[primary] for item in restored}) == len(restored)


def test_overlay_replace_and_normalized_mappings(tmp_path):
    config = tmp_path / "config"
    doc = settings_doc()
    seed = config_core.load_config()
    assert seed.config_meta["settingsSource"] == "release_seed"
    assert seed.config_meta["configVersion"] is seed.config_meta["configRevision"] is None
    assert seed.config_meta["rosterMode"] == seed.config_meta["rulesMode"] == "seed"
    (removed, _), (changed, original), (kept, kept_department) = leaf("service").seed_roster()[:3]
    doc["roster"]["rows"] = [roster(removed, "", True), roster(changed, f"{original}样例")]
    doc["rules"]["rows"] = [{"id": "LC01", "deleted": True}, rule("LC02", enabled=False)]
    doc["personAreas"] = {" 示例（未签） ": " 样例区 "}
    doc["areaNames"] = {"造型": "样例区"}
    write_settings(config, doc)
    overlay = config_core.load_config(str(config))
    assert not overlay.effective.roster.lookup(removed).registered
    assert overlay.effective.roster.lookup(changed).department == f"{original}样例"
    assert overlay.effective.roster.lookup(kept).department == kept_department
    assert "LC01" not in {r.rule_id for r in overlay.effective.rules}
    assert "LC02" not in {r.rule_id for r in overlay.effective.rules}
    assert overlay.effective.person_areas == {"示例": "样例区"}
    assert overlay.effective.area_names == {"造型": "样例区"}
    for dataset in ("roster", "rules"):
        doc[dataset]["mode"] = "replace"
    write_settings(config, doc)
    replaced = config_core.load_config(str(config))
    assert not replaced.effective.roster.lookup(kept).registered
    assert replaced.effective.rules == []
    assert replaced.config_meta["rosterDigest"] != overlay.config_meta["rosterDigest"]
    doc["revision"] = 10
    write_settings(config, doc)
    assert config_core.load_config(str(config)).config_meta["rosterDigest"] == replaced.config_meta["rosterDigest"]


@pytest.mark.parametrize("changes", [
    {"version": True},
    {"version": 2},
    {"revision": -1},
    {"unknown": 1},
    {"roster": {"mode": "seed", "rows": []}},
    {"roster": {"mode": "replace", "rows": [roster("样例甲", "车身科"), roster("样 例甲", "结构工程科")]}},
    {"roster": {"mode": "replace", "rows": [roster("样例甲", "科室", 1)]}},
    {"rules": {"mode": "replace", "rows": [rule("invalid id")]}},
    {"rules": {"mode": "replace", "rows": [rule("LC01", "()")]}},
    {"rules": {"mode": "replace", "rows": [rule("LC01", enabled=1)]}},
    {"personAreas": {"样例甲": "区域A", "样例甲（未签）": "区域B"}},
    {"personAreas": {"样例甲": " "}},
    {"areaNames": {"车身": "内部"}},
    {"areaNames": {"造型": " "}},
    {"vocabulary": {
        "globalExcludes": [], "orientation": "前后", "suffixes": [],
        "synonyms": {"规范甲": ["同一别名"], "规范乙": ["同一别名（样例）"]},
    }},
])
def test_invalid_settings_documents_return_typed_failure(changes):
    with pytest.raises(Failure, match="config_invalid") as error:
        config_core.validate_settings({**settings_doc(), **changes})
    assert error.value.status == "invalid_request"


def test_row_and_table_budgets_fail_before_execution(tmp_path, offline):
    config = tmp_path / "config"
    doc = settings_doc()
    doc["roster"]["rows"] = [roster(f"样例{i}", "车身科") for i in range(10_001)]
    write_settings(config, doc)
    code, reply, _ = offline("inspect", "--config-dir", str(config))
    assert (code, reply["error"]["code"]) == (13, "config_budget_exceeded")
    assert len((config / "settings.json").read_bytes()) < 2 * 1024**2
    for raw in (b" " * (2 * 1024**2 + 1), ("姓名,科室\n" + "样例甲,车身科\n" * 10_001).encode()):
        with pytest.raises(Failure, match="config_budget_exceeded") as error:
            config_core.parse_table(raw, "roster", "effective", "utf8-csv", settings_doc())
        assert error.value.status == "blocked"


def test_local_unsafe_paths_and_binding_conflicts(tmp_path, offline, capsysbinary):
    config = tmp_path / "out" / "config"
    config.parent.mkdir()
    write_settings(config, settings_doc())
    for value in ("relative", f"{config.parent}/../out/config", r"\\example.invalid\share\config",
                  str(config) + ":alternate", str(config / "settings.json")):
        code, reply, _ = offline("inspect", "--config-dir", value, slots=[])
        assert (code, reply["error"]["code"]) == (21, "unsafe_path")
    for target in ("out", "out/config/reports"):
        code, reply, _ = offline("show", "--config-dir", str(config), "--summary-md", "--out-dir", target, slots=[])
        assert (code, reply["error"]["code"]) == (21, "unsafe_path")
    code, reply, _ = offline("show", "--config-dir", str(config), "--fixture", primary=False, slots=[])
    assert (code, reply["error"]["code"]) == (21, "binding_conflict")
    code, reply, _ = offline("show", "--config-dir", str(config), primary=False, slots=[])
    assert (code, reply["error"]["code"]) == (21, "binding_conflict")
    args = ["--pyout", str(config / "settings.json"), "sign-daily", "inspect", "--config-dir", str(config)]
    before = (config / "settings.json").read_bytes()
    assert aipro.main(args) == 21
    captured = capsysbinary.readouterr()
    assert json.loads(captured.out)["error"]["code"] == "invalid_arguments"
    assert b"IDC_INPUT_ERROR: response_schema_required" in captured.err
    assert (config / "settings.json").read_bytes() == before


def test_reparse_point_config_ancestor_is_unsafe(tmp_path, offline):
    actual = tmp_path / "actual"
    actual.mkdir()
    write_settings(actual / "config", settings_doc())
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(actual, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation is unavailable")
    code, reply, _ = offline("inspect", "--config-dir", str(alias / "config"), slots=[])
    assert (code, reply["error"]["code"]) == (21, "unsafe_path")


def test_encoding_modes_and_rule_number_allocation():
    doc = settings_doc()
    raw = "零件名称,备注,规则编号,启用\n演示单元,,,停用\n演示单元,,LC44,启用\n"
    for bom in (b"", b"\xef\xbb\xbf"):
        rows = config_core.parse_table(bom + raw.encode(), "rules", "effective", "utf8-csv", doc)
        assert [(item["id"], item["enabled"]) for item in rows] == [("LC44", True), ("LC45", False)]
    utf16_be = b"\xfe\xff" + "姓名\t科室\n样例甲\t视觉工程科\n".encode("utf-16-be")
    assert config_core.parse_table(utf16_be, "roster", "effective", "utf16-tsv", doc) == [
        roster("样例甲", "视觉工程科"),
    ]
    for broken, fmt in ((b"\x81", "gbk-csv"), (utf16_be[2:], "utf16-tsv"), (b'a,b\n"bad', "utf8-csv")):
        with pytest.raises(Failure, match="invalid_table"):
            config_core.parse_table(broken, "roster", "effective", fmt, doc)
    doc["roster"]["rows"] = [roster("样例甲😀", "视觉工程科")]
    with pytest.raises(Failure, match="invalid_table") as error:
        config_core.export_table(config_core.validate_settings(doc), "roster", "local", "gbk-csv")
    assert error.value.status == "invalid_request"


def test_project_decision_is_a_prefill_only(tmp_path, offline):
    config = tmp_path / "config"
    doc = settings_doc()
    doc["rules"]["rows"] = [rule("LC100")]
    write_settings(config, doc)
    export(tmp_path / "i.xlsx", "ibom", [row(IBOM, 零件名称="演示单元")])
    args = ("--config-dir", str(config))
    code, initial, _ = offline("inspect", *args, slots=[])
    assert code == 0, initial
    data = initial["data"]
    ledger = config / "decisions" / f"{config_core.canonical_sha256(data['projectBinding'])}.json"
    ledger.parent.mkdir()
    entry = {
        "key": data["reviewItems"][0]["key"], "include": False, "rulesDigest": data["rulesDigest"],
        "confirmedAt": datetime.now(timezone.utc).isoformat(), "autoResult": "hit", "ruleId": "LC100",
    }
    doc = {"version": 1, "revision": 0, "projectBinding": data["projectBinding"], "decisions": [entry]}
    for drift in (False, True):
        if drift:
            entry["rulesDigest"] = "0" * 64
        ledger.write_text(json.dumps(doc), encoding="utf-8")
        code, reply, _ = offline("inspect", *args, slots=[])
        assert code == 0, reply
        validate(reply)
        assert reply["data"]["readyToShow"] is False
        assert reply["data"]["reviewDigest"] == data["reviewDigest"]
        item = reply["data"]["reviewItems"][0]
        assert item["configDecision"] is False and item["configDecisionDrifted"] is drift
        assert item["defaultInclude"] is data["reviewItems"][0]["defaultInclude"]
        assert offline("show", *args, slots=[])[1]["error"]["code"] == "long_cycle_review"
    doc["projectBinding"] = {**data["projectBinding"], "canonical": "MISMATCH"}
    ledger.write_text(json.dumps(doc), encoding="utf-8")
    code, reply, _ = offline("inspect", *args, slots=[])
    assert (code, reply["error"]["code"]) == (21, "config_invalid")
    ledger.write_bytes(b" " * (2 * 1024**2 + 1))
    code, reply, _ = offline("inspect", *args, slots=[])
    assert (code, reply["error"]["code"]) == (13, "config_budget_exceeded")


def test_config_changes_invalidate_v2_confirmation(tmp_path, offline, monkeypatch):
    monkeypatch.delenv(aipro.HUMAN_RECEIPT_ENV, raising=False)
    config = tmp_path / "config"
    doc = settings_doc()
    doc["rules"]["rows"] = [rule("LC100")]
    write_settings(config, doc)
    export(tmp_path / "i.xlsx", "ibom", [row(IBOM, 零件名称="演示单元")])
    export(tmp_path / "t.txt", "tdc", [row(TDC, 零件名称="演示单元")])
    export(tmp_path / "i-base.txt", "ibom", [row(IBOM, 零件名称="演示单元")])
    export(tmp_path / "t-base.txt", "tdc", [row(TDC, 零件名称="演示单元")])
    args = (
        "--config-dir", str(config), "--baseline-file", "i-base.txt", "--tdc-baseline-file", "t-base.txt",
        "--baseline-date", BASE,
    )
    code, reply, _ = offline("inspect", *args)
    assert code == 0, reply
    data = reply["data"]
    fields = (
        "inputSha256", "baselineSha256", "seedVersion", "rulesDigest", "projectBinding", "rosterDigest",
        "reviewDigest", "businessDate", "baselineDate",
    )
    receipt = {
        **{field: data[field] for field in fields}, "schemaVersion": "2.0", "project": IBOM,
        "kind": "sign_daily_long_cycle_conclusions", "source": "human_confirm", "confirmedByHuman": True,
        "confirmedAt": datetime.now(timezone.utc).isoformat(),
        "decisions": [
            {"candidateId": item["candidateId"], "key": item["key"], "include": item["defaultInclude"]}
            for item in data["reviewItems"]
        ],
    }
    (tmp_path / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    args = (*args, "--conclusions-file", "receipt.json")
    code, shown, _ = offline("show", *args)
    assert code == 0, shown
    validate(shown)
    evidence = shown["data"]["provenance"]
    assert evidence["reviewDigest"] == data["reviewDigest"]
    md = aipro.render_sign_markdown(shown["data"])
    line = md.splitlines()[2]
    assert evidence["seedVersion"] in line and "内置种子 + 本地覆盖" in line
    assert "花名册模式：overlay" in line and "规则模式：overlay" in line
    assert all(digest[:12] in line and digest not in md for digest in (data["rulesDigest"], data["rosterDigest"]))
    assert str(config) not in md

    vocab = leaf("settings").default_vocabulary()
    vocab["globalExcludes"].append("样例排除词")
    for changes in (
        {"rules": {"mode": "overlay", "rows": [rule("LC100", remark="非样例词")]}},
        {"rules": {"mode": "overlay", "rows": [rule("LC100"), rule("LC101", enabled=False)]}},
        {"vocabulary": vocab},
        {"roster": {"mode": "overlay", "rows": [roster("样例甲", "结构工程科")]}},
        {"personAreas": {"样例甲": "区域甲"}},
        {"areaNames": {"造型": "区域甲"}},
    ):
        write_settings(config, {**doc, **changes})
        code, denied, _ = offline("show", *args)
        assert (code, denied["error"]["code"]) == (13, "conclusions_unverified")
    write_settings(config, {**doc, "revision": 1})
    assert offline("show", *args)[0] == 0
    write_settings(config, doc)
    export(tmp_path / "i-base.txt", "ibom", [row(IBOM, 零件名称="演示单元", 流水单号="0003")])
    code, denied, _ = offline("show", *args)
    assert (code, denied["error"]["code"]) == (13, "conclusions_unverified")
    export(tmp_path / "i-base.txt", "ibom", [row(IBOM, 零件名称="演示单元")])
    # The same input bytes contain both TDC labels. Switch between them without changing the manifests.
    rows = [row(project, 零件名称="演示单元") for project in (TDC, "TDC-OTHER")]
    export(tmp_path / "t.txt", "tdc", rows)
    export(tmp_path / "t-base.txt", "tdc", rows)
    code, dual, _ = offline("inspect", *args[:-2])
    assert code == 0, dual
    receipt.update({key: dual["data"][key] for key in fields})
    (tmp_path / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
    assert offline("show", *args)[0] == 0
    code, denied, _ = offline("show", *args, slots=["--tdc-input-file", "t.txt", "--tdc-project", "TDC-OTHER"])
    assert (code, denied["error"]["code"]) == (13, "conclusions_unverified")


def test_dual_conflict_uses_external_vocabulary(tmp_path, offline):
    export(tmp_path / "i.xlsx", "ibom", [row(IBOM, 零件名称="左壳体样件")])
    export(tmp_path / "t.txt", "tdc", [row(TDC, 零件名称="合成护套")])
    config = tmp_path / "config"
    doc = settings_doc()
    write_settings(config, doc)
    args = ("--config-dir", str(config))
    code, conflicting, _ = offline("inspect", *args)
    assert code == 0 and conflicting["data"]["dualSource"]["reasonCounts"] == {"part_name": 1}
    doc["vocabulary"] = {
        "globalExcludes": [], "orientation": "上下前后", "suffixes": [],
        "synonyms": {"壳体样件": ["合成护套"]},
    }
    write_settings(config, doc)
    code, reply, _ = offline("inspect", *args)
    assert code == 0, reply
    validate(reply)
    data = reply["data"]
    assert data["dualSource"]["conflictCount"] == 0 and data["readyToShow"]
    assert data["rulesDigest"] != conflicting["data"]["rulesDigest"]
    code, shown, _ = offline("show", *args)
    assert code == 0, shown
    assert shown["data"]["provenance"]["rulesDigest"] == data["rulesDigest"]
    assert shown["data"]["provenance"]["reviewDigest"] == data["reviewDigest"]


def test_config_op_previews_are_read_only_and_bind_revision_mode_and_bytes(tmp_path):
    config = tmp_path / "config"

    def call(op, **params):
        request = json.dumps({"op": op, "configDir": str(config), **params}, ensure_ascii=False).encode()
        child = subprocess.run(
            [sys.executable, "-B", "-m", "services.agent_cli.aipro", "config-op"],
            cwd=ROOT, input=request, capture_output=True, timeout=30,
        )
        return child.returncode, child.stdout

    def preview(op, **params):
        code, raw = call(op, **params)
        doc = json.loads(raw)
        assert code == 0 and not doc["conflicts"] and not doc["errors"], doc
        return doc

    initialized = preview("init-doc")
    assert initialized["nextSettings"] == settings_doc()
    assert not config.exists()
    write_settings(config, initialized["nextSettings"])
    config_file = config / "settings.json"
    original = config_file.read_bytes()
    edits = {"dataset": "roster", "mode": "overlay", "changes": [roster("样例甲", "结构工程科")]}
    edited = preview("preview-edit", **edits)
    assert edited == preview("preview-edit", **edits)
    assert edited["nextSettings"]["revision"] == 1
    assert edited["diffSummary"]["roster"]["added"] == 1
    assert edited["previewDigest"] != preview("preview-edit", **{**edits, "mode": "replace"})["previewDigest"]
    code, raw = call("preview-edit", **{**edits, "changes": [roster("样例甲", "甲"), roster("样 例甲", "乙")]})
    assert code == 21 and json.loads(raw)["errors"] == [{"code": "config_invalid"}]
    assert json.loads(raw)["conflicts"] == [{"code": "duplicate_primary_key"}]
    data = "姓名,科室\n样例甲,结构工程科\n".encode()
    table = tmp_path / "table.csv"
    table.write_bytes(data)
    params = {
        "dataset": "roster", "mode": "replace", "view": "effective", "format": "utf8-csv",
        "tablePath": str(table),
    }
    imported = preview("preview-import", **params)
    table.write_bytes(b"\xef\xbb\xbf" + data)
    imported_bom = preview("preview-import", **params)
    assert imported["nextSettings"] == imported_bom["nextSettings"]
    assert imported["previewDigest"] != imported_bom["previewDigest"]
    table.write_bytes(b"\x81")
    code, raw = call("preview-import", **{**params, "format": "gbk-csv"})
    assert (code, json.loads(raw)["errors"][0]["code"]) == (21, "invalid_table")
    code, raw = call("export-table", dataset="roster", view="local", format="utf16-tsv")
    assert code == 0 and raw.startswith(b"\xff\xfe")
    assert raw.decode("utf-16") == "姓名\t科室\t删除\r\n"
    assert config_file.read_bytes() == original
    assert {item.name for item in config.iterdir()} == {"settings.json"}
    doc = {**edited["nextSettings"], "revision": 2}
    write_settings(config, doc)
    assert edited["previewDigest"] != preview("preview-edit", **edits)["previewDigest"]
    backup = config / "backups" / "settings"
    backup.mkdir(parents=True)
    prior_file = backup / "0.json"
    prior_file.write_bytes(original)
    restored = preview("preview-restore", dataset="settings", backupRevision=0)
    assert restored["nextSettings"] == {**settings_doc(), "revision": 3}
    assert restored["diffSummary"]["roster"]["removed"] == 1
    assert prior_file.read_bytes() == original
    assert json.loads(config_file.read_bytes()) == doc


def test_packaged_wrapper_validates_and_discloses_config_without_mutating_files(tmp_path, package):
    runner = package / "skills/vse-sign-daily/scripts/vse_run.mjs"
    core = runner.parent / "vse_core" / "_vse_agent_sign"
    expected = {"version": json.loads((ROOT / "plugins/sign_daily/plugin.json").read_bytes())["version"], "sha256": {}}
    for rel in CONTRACT_FILES:
        expected["sha256"][rel] = hashlib.sha256((ROOT / "plugins/sign_daily" / rel).read_bytes()).hexdigest()
    packaged = [core / "contract.json", *(core / rel for rel in CONTRACT_FILES if rel.startswith("seeds/"))]
    before = {path: path.read_bytes() for path in packaged}
    assert before[packaged[0]] == json.dumps(expected, sort_keys=True).encode()
    assert all(hashlib.sha256(before[path]).hexdigest() == expected["sha256"][path.relative_to(core).as_posix()]
               for path in packaged[1:])

    env = _isolated_env(tmp_path)
    config = tmp_path / "config"
    doc = settings_doc()
    doc["roster"] = {"mode": "replace", "rows": [roster("合成乙", "结构工程科")]}
    write_settings(config, doc)
    source = tmp_path / "i.xlsx"
    export(source, "ibom", [row(IBOM)])
    args = ["sign-daily", "show", "--business-date", DAY, "--project", IBOM, "--input-file", source.name]
    rc, stdout, stderr = _run_node(runner, [*args, "--config-dir", str(config)], tmp_path, env)
    assert rc == 21 and "response_schema_required" in stderr
    assert json.loads(stdout)["schemaVersion"] == "1.0"
    v2 = [*args, "--response-schema", "2.0"]
    for blocked in (runner.parent.parent, package, package / "samples" / "missing"):
        rc, stdout, _ = _run_node(runner, [*v2, "--config-dir", str(blocked)], tmp_path, env)
        assert (rc, json.loads(stdout)["error"]["code"]) == (21, "unsafe_path")
    show_args = [*v2, "--config-dir", str(config), "--out-dir", "published", "--summary-md"]
    rc, stdout, stderr = _run_node(runner, show_args, tmp_path, env)
    assert rc == 0, (stdout, stderr)
    reply = json.loads(stdout)
    validate(reply)
    md = (tmp_path / reply["artifacts"][0]["relativePath"]).read_text(encoding="utf-8")
    line = md.splitlines()[2]
    assert "本地全量替换" in line and "花名册模式：replace" in line
    assert str(config) not in md
    assert {path: path.read_bytes() for path in packaged} == before
    assert list(config.iterdir()) == [config / "settings.json"]


def test_workpackage_external_config_is_sealed_and_shared_with_render(tmp_path, package):
    scripts = package / "workpackages/vse-sign-daily-digest/scripts"
    manifest = json.loads((scripts.parent / "workpackage.json").read_bytes())
    field = next(field for field in manifest["inputs"] if field["id"] == "config_dir")
    assert field["type"] == "text" and field["required"] is False
    env = _isolated_env(tmp_path)
    config, candidate, rendered = (tmp_path / part for part in ("config", "candidate", "rendered"))
    candidate.mkdir()
    rendered.mkdir()
    write_settings(config, settings_doc())
    source = tmp_path / "i.xlsx"
    export(source, "ibom", [row(IBOM)])
    values = {"project": IBOM, "business_date": DAY, "config_dir": str(config)}
    req = {
        "runId": "external-config", "candidateDir": str(candidate),
        "inputSnapshots": [{"role": "report_file", "snapshotPath": str(source)}],
        "input": {"inputValues": values},
    }
    req_path = tmp_path / "req.json"
    result_path = tmp_path / "result.json"

    def stage(action, request, output=result_path):
        req_path.write_text(json.dumps(request), encoding="utf-8")
        return _run_node(
            scripts / f"{action}_sign_run.mjs",
            ["--request", str(req_path), "--result", str(output)], tmp_path, env,
        )

    for mode in ("archive", "fixture"):
        rc, _, stderr = stage("extract", {**req, "input": {"inputValues": {**values, "data_source_mode": mode}}})
        assert rc == 21 and "binding_conflict" in stderr
    rc, _, stderr = stage("extract", {**req, "candidateDir": str(config)})
    assert rc == 21 and "unsafe_path" in stderr
    rc, _, stderr = stage("extract", req, config / "new-result.json")
    assert rc == 21 and "unsafe_path" in stderr
    assert not list(candidate.iterdir())
    rc, _, stderr = stage("extract", req)
    assert rc == 0, stderr
    ledger = candidate / "sign_report.json"
    sign_doc = json.loads(ledger.read_bytes())
    assert sign_doc["schemaVersion"] == "2.0"
    evidence = sign_doc["data"]["provenance"]
    assert evidence["settingsSource"] == "external_config"
    assert evidence["configVersion"] == 1 and evidence["configRevision"] == 0
    rc, _, stderr = stage("render", {
        "runId": req["runId"], "candidateDir": str(rendered), "priorArtifacts": [_prior(ledger)],
    }, tmp_path / "render.json")
    assert rc == 0, stderr
    md = (rendered / "3D单签署进展汇总.md").read_text(encoding="utf-8")
    assert md.splitlines()[2] == aipro.render_sign_markdown(sign_doc["data"]).splitlines()[2]
    assert str(config) not in md
    assert list(config.iterdir()) == [config / "settings.json"]
