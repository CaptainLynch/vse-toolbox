import hashlib
import hmac
import json
import subprocess
from datetime import datetime, timezone

import pytest

from services.agent_cli import aipro, aipro_dual
from services.tdc_official_rows import variant_file_headers

from tests.test_aipro_packaging import ROOT, _build_plain_xlsx, _isolated_env, _node_exe, _prior, _run_node
from tools.build_aipro_pkgs import build_all


DAY = "2026-11-25"
BASE = "2026-11-24"
IBOM = "IBOM-DEMO"
TDC = "TDC-DEMO"
COMMON = {
    "流水单号": "0001", "零件号": "00002", "零件名称": "普通演示支架",
    "状态": "审批中", "申请日期": "2026-11-23", "申请人": "合成甲", "部门": "车身科",
    "车身": "合成乙(未签)", "待审批人员": "合成乙",
    "应签人数": 1, "已签人数": 0, "未签人数": 1, "签署率": "0%",
}


@pytest.fixture(scope="module")
def package(tmp_path_factory):
    return build_all(tmp_path_factory.mktemp("r8-package") / "dist", repo=ROOT)


def validate(reply):
    jsonschema = pytest.importorskip("jsonschema")
    revision = reply["schemaVersion"][0]
    schema = ROOT / f"schemas/agent_cli_aipro_v{revision}.schema.json"
    jsonschema.validate(reply, json.loads(schema.read_bytes()))


def row(project, **changes):
    return {**COMMON, "项目/车型": project, **changes}


def export(path, variant, rows):
    headers = variant_file_headers("data_model", variant)
    if path.suffix == ".xlsx":
        _build_plain_xlsx(path, headers, rows)
    else:
        content = ["\t".join(headers), *["\t".join(str(r.get(col, "")) for col in headers) for r in rows]]
        path.write_text("\n".join(content), encoding="utf-16")


@pytest.fixture
def offline(tmp_path, monkeypatch, capsysbinary):
    monkeypatch.chdir(tmp_path)
    export(tmp_path / "i.xlsx", "ibom", [row(IBOM)])
    export(tmp_path / "t.txt", "tdc", [row(TDC)])
    slot_args = ["--tdc-input-file", "t.txt", "--tdc-project", TDC]

    def invoke(action="inspect", *args, slots=slot_args, schema="2.0", primary=True):
        argv = ["sign-daily", action, "--business-date", DAY, "--project", IBOM]
        if primary:
            argv.extend(["--input-file", "i.xlsx"])
        if schema is not None:
            argv.extend(["--response-schema", schema])
        code = aipro.main([*argv, *slots, *args])
        captured = capsysbinary.readouterr()
        return code, json.loads(captured.out), captured.err

    return invoke


def test_dual_manifest_and_merged_whole_orders(tmp_path, offline):
    export(tmp_path / "t.txt", "tdc", [
        row(TDC), row(TDC, 流水单号="0003"),
        row("UNRELATED", 状态="3.0", 已签人数="invalid"),
    ])
    code, reply, _ = offline()
    assert code == 0 and reply["schemaVersion"] == "2.0", reply
    validate(reply)
    data = reply["data"]
    manifest = {
        "version": 1, "day": DAY,
        "files": [
            {"role": role, "sha256": hashlib.sha256((tmp_path / file).read_bytes()).hexdigest()}
            for role, file in [("ibom", "i.xlsx"), ("tdc", "t.txt")]
        ],
    }
    assert data["inputManifest"] == manifest
    assert data["inputSha256"] == aipro._canonical_sha256(manifest)
    assert data["projectBinding"] == {"canonical": IBOM, "ibom": IBOM, "tdc": TDC}
    assert data["dateEvidence"] == {"input": {"ibom": "user_declared", "tdc": "user_declared"}, "baseline": {}}
    assert data["readyToShow"] is True
    assert data["dualSource"]["overlapFlows"] == 1
    code, reply, _ = offline("show")
    assert code == 0, reply
    validate(reply)
    assert reply["meta"]["source"] == "txt"
    assert reply["data"]["summary"]["total"]["flows"] == 2
    assert reply["data"]["provenance"]["sourceCounts"] == {"ibom": 1, "tdc": 1}


def test_tdc_flags_require_v2_before_reading(tmp_path, offline):
    (tmp_path / "i.xlsx").unlink()
    code, reply, err = offline(schema=None)
    assert code == 21
    assert reply["schemaVersion"] == "1.0"
    assert reply["error"] == {"code": "invalid_arguments", "retryable": False}
    validate(reply)
    assert err.replace(b"\r\n", b"\n") == b"IDC_INPUT_ERROR: response_schema_required\n"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"部门": "车体科"}, "identity"),
        ({"零件名称": "普通演示面板"}, "part_name"),
        ({"零件号": "2"}, "parts"),
        ({"申请日期": "2026-11-23 garbage"}, "source_rows"),
        ({"应签人数": 2, "未签人数": 2}, "counts"),
        ({"签署率": "10%"}, "rate"),
        ({"状态": "已完成"}, "lifecycle"),
        ({"待审批人员": "合成丙"}, "pending"),
        ({"车身": "", "设计工程师": "合成乙(未签)"}, "stage"),
        ({"车身": "", "底盘": "合成乙(未签)"}, "roles"),
    ],
)
def test_overlap_conflict_inspect_and_show(tmp_path, offline, changes, reason):
    export(tmp_path / "t.txt", "tdc", [row(TDC, **changes)])
    code, reply, _ = offline()
    assert code == 0, reply
    data = reply["data"]
    assert not data["readyToShow"] and data["reviewDigest"] is None
    assert data["dualSource"]["conflictCount"] == 1
    assert data["dualSource"]["reasonCounts"][reason] == 1
    code, reply, _ = offline("show")
    assert code == 13 and reply["error"]["code"] == "dual_source_conflict"
    assert reply["artifacts"] == []


def test_dual_requires_primary_and_paired_baselines(tmp_path, offline):
    code, reply, _ = offline(primary=False)
    assert code == 21 and reply["error"]["code"] == "binding_conflict"
    code, reply, _ = offline("inspect", "--baseline-file", "missing.xlsx", "--baseline-date", BASE)
    assert code == 21 and reply["error"]["code"] == "baseline_pair_required"
    export(tmp_path / "t.txt", "ibom", [])
    code, reply, _ = offline()
    assert code == 21 and reply["error"]["code"] == "source_variant_mismatch"


@pytest.mark.parametrize("flag", ["--config-dir", "--require-full-bundle", "--tdc-project", "--tdc-baseline-file"])
def test_v2_only_options_fail_closed_before_input(tmp_path, offline, flag):
    (tmp_path / "i.xlsx").unlink()
    value = [] if flag == "--require-full-bundle" else ["unavailable"]
    code, reply, err = offline("show", flag, *value, slots=[], schema="1.0")
    assert code == 21 and reply["error"]["code"] == "invalid_arguments"
    assert err.replace(b"\r\n", b"\n") == b"IDC_INPUT_ERROR: response_schema_required\n"


def test_dual_slot_collisions_and_bad_baseline_date_are_request_errors(offline):
    code, reply, _ = offline("inspect", slots=["--tdc-input-file", "i.xlsx"])
    assert code == 21 and reply["error"]["code"] == "binding_conflict"
    args = ["--baseline-file", "ibom.txt", "--tdc-baseline-file", "tdc.txt", "--baseline-date", "bad"]
    for action in ("inspect", "show"):
        code, reply, _ = offline(action, *args)
        assert code == 21 and reply["error"]["code"] == "invalid_baseline_date"


@pytest.mark.parametrize("variant", ["ibom", "tdc"])
def test_single_source_v1_and_v2_preserve_file_digest_and_rejected_baseline(tmp_path, offline, variant):
    export(tmp_path / "solo.txt", variant, [row(IBOM)])
    export(tmp_path / "wrong.txt", variant, [row("UNRELATED")])
    args = ["--input-file", "solo.txt", "--baseline-file", "wrong.txt", "--baseline-date", BASE]
    for version in ("1.0", "2.0"):
        code, reply, _ = offline("show", *args, slots=[], schema=version, primary=False)
        assert code == 0, reply
        assert reply["schemaVersion"] == version
        validate(reply)
        provenance = reply["data"]["provenance"]
        assert provenance["baselineRejected"] is True and provenance["sourceCounts"][variant] == 1
        if version == "2.0":
            assert provenance["inputSha256"] == hashlib.sha256((tmp_path / "solo.txt").read_bytes()).hexdigest()
            assert provenance["inputManifest"]["files"][0]["role"] == variant


def test_double_discard_is_excluded_after_source_checks(tmp_path, offline):
    export(tmp_path / "i.xlsx", "ibom", [row(IBOM), row(IBOM, 流水单号="02", 状态="取消")])
    discarded = row(TDC, 流水单号="02", 状态="已废弃", 零件号="TDC-DISCARDED")
    export(tmp_path / "t.txt", "tdc", [row(TDC), discarded])
    code, reply, _ = offline("show")
    assert code == 0 and reply["data"]["summary"]["total"]["flows"] == 1, reply
    dual = reply["data"]["provenance"]["dualSource"]
    assert dual["droppedFlowsBySource"] == {"ibom": 1, "tdc": 2} and dual["overlapFlows"] == 2
    export(tmp_path / "t.txt", "tdc", [
        row(TDC), discarded,
        {**discarded, "零件号": "0003", "车身": "合成不同", "状态": "3.0"},
    ])
    code, reply, _ = offline()
    assert code == 0, reply
    assert reply["data"]["blockers"] == ["dual_source_conflict", "status_code_unmapped"]
    assert reply["data"]["dualSource"]["reasonCounts"] == {"source_rows": 1}
    code, reply, _ = offline("show")
    assert code == 13 and reply["error"]["code"] == "dual_source_conflict"


def test_numeric_status_on_nonoverlapping_order_precedes_review(tmp_path, offline):
    export(tmp_path / "t.txt", "tdc", [row(TDC), row(TDC, 流水单号="02", 状态="+3.000", 零件名称="前保险杠本体")])
    code, reply, _ = offline()
    assert code == 0, reply
    assert reply["data"]["blockers"] == ["status_code_unmapped", "long_cycle_review"]
    assert reply["data"]["readyToShow"] is False and reply["data"]["reviewDigest"] is None
    code, reply, _ = offline("show")
    assert code == 13 and reply["error"]["code"] == "status_code_unmapped"


def test_source_rows_and_baseline_only_conflict_are_counted_by_day(tmp_path, offline):
    export(tmp_path / "i-base.txt", "ibom", [row(IBOM), row(IBOM)])
    export(tmp_path / "t-base.txt", "tdc", [row(TDC), row(TDC, 部门="车体科", 零件名称="普通演示饰板")])
    args = ["--baseline-file", "i-base.txt", "--tdc-baseline-file", "t-base.txt", "--baseline-date", BASE]
    code, reply, _ = offline("inspect", *args)
    assert code == 0, reply
    data = reply["data"]
    assert data["reviewDigest"] is None and data["statusGateBlocked"] is False
    assert data["dualSource"]["conflictsByDay"] == {"current": 0, "baseline": 1}
    assert data["dualSource"]["conflictCount"] == 1
    assert data["dualSource"]["reasonCounts"] == {"source_rows": 1, "part_name": 1}
    assert data["baselineSha256"] == aipro._canonical_sha256(data["baselineManifest"])
    assert data["baselineManifest"]["day"] == BASE
    code, reply, _ = offline("show", *args)
    assert code == 13 and reply["error"]["code"] == "dual_source_conflict"


def test_selected_baseline_must_cover_both_projects(tmp_path, offline):
    export(tmp_path / "i-base.txt", "ibom", [row(IBOM)])
    export(tmp_path / "t-base.txt", "tdc", [row("UNRELATED")])
    args = ["--baseline-file", "i-base.txt", "--tdc-baseline-file", "t-base.txt", "--baseline-date", BASE]
    for action in ("inspect", "show"):
        code, reply, _ = offline(action, *args)
        assert code == 13 and reply["error"]["code"] == "dual_scope_incomplete"


@pytest.mark.parametrize("kind", ["bytes", "rows"])
def test_four_slot_combined_budget(tmp_path, offline, kind):
    slots = [
        ("i.txt", "ibom", IBOM), ("t.txt", "tdc", TDC),
        ("i-base.txt", "ibom", IBOM), ("t-base.txt", "tdc", TDC),
    ]
    for index, (name, role, project) in enumerate(slots):
        if kind == "rows":
            amount = 1251 if index == 3 else 1250
            export(tmp_path / name, role, [row("UNRELATED")] * (amount - 1) + [row(project)])
        else:
            export(tmp_path / name, role, [row(project, 零件名称="支" * 3500)] * 570)
        assert (tmp_path / name).stat().st_size < 15 * 1024 * 1024
    code, reply, _ = offline(
        "inspect", "--input-file", "i.txt", "--baseline-file", "i-base.txt",
        "--tdc-baseline-file", "t-base.txt", "--baseline-date", BASE, primary=False,
    )
    assert code == 13 and reply["error"]["code"] == "input_budget_exceeded"


def test_v2_confirmation_digest_signature_and_v1_isolation(tmp_path, offline, monkeypatch):
    export(tmp_path / "t.txt", "tdc", [row(TDC, 流水单号="0099", 零件名称="前保险杠本体")])
    code, reply, _ = offline()
    assert code == 0 and not reply["data"]["readyToShow"], reply
    data = reply["data"]
    assert data["blockers"] == ["long_cycle_review"] and data["reviewItems"]
    names = ("inputSha256", "baselineSha256", "seedVersion", "rulesDigest", "projectBinding", "rosterDigest")
    fields = {key: data[key] for key in names}
    dates = {"businessDate": DAY, "baselineDate": None}
    assert data["reviewDigest"] == aipro._canonical_sha256({
        "version": 2, **fields, **dates,
        "candidateKeys": sorted({item["key"] for item in data["reviewItems"]}),
    })
    doc = {
        **fields, **dates,
        "schemaVersion": "2.0", "kind": "sign_daily_long_cycle_conclusions",
        "confirmedByHuman": True, "confirmedAt": datetime.now(timezone.utc).isoformat(),
        "source": "human_confirm", "project": IBOM, "reviewDigest": data["reviewDigest"],
        "decisions": [
            {"candidateId": item["candidateId"], "key": item["key"], "include": item["defaultInclude"]}
            for item in data["reviewItems"]
        ],
    }
    key = "synthetic-receipt-key"
    monkeypatch.setenv(aipro.HUMAN_RECEIPT_ENV, key)
    confirmation = tmp_path / "conclusions.json"

    def sign_and_show(payload, expected):
        content = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        signature = hmac.new(key.encode(), content.encode(), hashlib.sha256).hexdigest()
        confirmation.write_text(json.dumps({**payload, "receiptSignature": signature}), encoding="utf-8")
        rc, result, _ = offline("show", "--conclusions-file", confirmation.name)
        assert rc == expected, result
        return result

    legacy_doc = {k: v for k, v in doc.items() if k not in ("projectBinding", "rosterDigest")}
    for bad in (
        {**legacy_doc, "schemaVersion": "1.0"}, {**doc, "decisions": []},
        {**doc, "projectBinding": {"canonical": IBOM, "ibom": IBOM, "tdc": IBOM}},
        {**doc, "confirmedAt": "2020-01-01T00:00:00Z"}, {**doc, "rosterDigest": "0" * 64},
    ):
        assert sign_and_show(bad, 13)["error"]["code"] == "conclusions_unverified"
    verified = sign_and_show(doc, 0)
    assert verified["data"]["provenance"]["reviewDigest"] == data["reviewDigest"]
    signed = json.loads(confirmation.read_bytes())
    confirmation.write_text(json.dumps({**signed, "receiptSignature": "0" * 64}), encoding="utf-8")
    assert offline("show", "--conclusions-file", confirmation.name)[1]["error"]["code"] == "conclusions_unverified"


def test_node_checks_v2_manifest_and_payload_before_publish(tmp_path, package):
    runner = package / "skills/vse-sign-daily/scripts/vse_run.mjs"
    env = _isolated_env(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    for name, role, project in (("i.xlsx", "ibom", IBOM), ("t.txt", "tdc", TDC)):
        export(work / name, role, [row(project)])
    args = [
        "sign-daily", "show", "--response-schema", "2.0", "--project", IBOM, "--business-date", DAY,
        "--input-file", "i.xlsx", "--tdc-input-file", "t.txt", "--tdc-project", TDC, "--summary-md",
    ]
    rc, stdout, stderr = _run_node(runner, [*args, "--out-dir", "good"], work, env)
    assert rc == 0 and not stderr, (stdout, stderr)
    reply = json.loads(stdout)
    validate(reply)
    proof = reply["data"]["provenance"]
    canonical = json.dumps(proof["inputManifest"], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    assert proof["inputSha256"] == hashlib.sha256(canonical.encode()).hexdigest()
    assert (work / reply["artifacts"][0]["relativePath"]).is_file()

    preload = tmp_path / "tamper.mjs"
    preload.write_text(
        "import {readFileSync, writeFileSync} from 'node:fs';\n"
        "import cp from 'node:child_process';\n"
        "import {syncBuiltinESMExports} from 'node:module';\n"
        "const spawn = cp.spawnSync;\n"
        "cp.spawnSync = (cmd, args, options) => {\n"
        "  const child = spawn(cmd, args, options);\n"
        "  const out = args[args.indexOf('--pyout') + 1];\n"
        "  const pyout = JSON.parse(readFileSync(out, 'utf8'));\n"
        "  const doc = JSON.parse(pyout.stdoutLine);\n"
        "  switch (process.env.TEST_TAMPER) {\n"
        "    case 'version': doc.schemaVersion = '1.0'; break;\n"
        "    case 'digest': doc.data.provenance.inputSha256 = '0'.repeat(64); break;\n"
        "    case 'config-revision': doc.data.provenance.configRevision = 1; break;\n"
        "    case 'config-mode': doc.data.provenance.rulesMode = 'replace'; break;\n"
        "    case 'roster-digest': doc.data.provenance.rosterDigest = 'bad-digest'; break;\n"
        "    case 'file-set': pyout.files = []; break;\n"
        "    case 'file-bytes': pyout.files[0].content += 'X'; break;\n"
        "    case 'coherent-file-set': {\n"
        "      const [file] = pyout.files; const [artifact] = doc.artifacts;\n"
        "      file.fileName = 'remind.txt'; file.role = artifact.kind = 'remind-txt';\n"
        "      file.mimeType = artifact.mime = 'text/plain';\n"
        "      artifact.relativePath = pyout.targetDir + '/remind.txt'; break;\n"
        "    }\n"
        "    case 'order': doc.data.provenance.inputManifest.files.reverse(); break;\n"
        "    case 'command': doc.command = pyout.command = 'sign-daily.inspect'; break;\n"
        "    case 'error':\n"
        "      doc.status = pyout.status = 'blocked'; child.status = pyout.exitCode = 13;\n"
        "      doc.data = pyout.targetDir = null; doc.artifacts = pyout.files = [];\n"
        "      doc.error = {code: 'forged_error', retryable: false}; break;\n"
        "  }\n"
        "  pyout.stdoutLine = JSON.stringify(doc) + '\\n';\n"
        "  writeFileSync(out, JSON.stringify(pyout));\n"
        "  return child;\n"
        "};\n"
        "syncBuiltinESMExports();\n",
        encoding="utf-8",
    )
    for tamper in (
        "version", "digest", "config-revision", "config-mode", "roster-digest",
        "file-set", "file-bytes", "coherent-file-set", "order", "command", "error",
    ):
        child = subprocess.run(
            [_node_exe(), "--import", preload.as_uri(), str(runner), *args, "--out-dir", tamper],
            cwd=work, env={**env, "TEST_TAMPER": tamper}, capture_output=True, timeout=30,
        )
        error = json.loads(child.stdout)
        assert child.returncode == 70 and error["error"]["code"] == "empty_pyout", child
        assert error["schemaVersion"] == "2.0" and error["artifacts"] == []
        assert not (work / tamper).exists()


def test_independent_verifier_checks_tdc_and_raw_numeric_states(tmp_path):
    verifier = ROOT / "tools/aipro/verify_ibom_connector_xlsx.mjs"
    env = _isolated_env(tmp_path)
    path = tmp_path / "tdc.xlsx"
    export(path, "tdc", [row(TDC)])
    args = ["--file", str(path), "--smart-query-total", "1"]
    rc, stdout, _ = _run_node(verifier, args, tmp_path, env)
    assert rc == 21 and json.loads(stdout)["error"] == "not_ibom_variant"
    rc, stdout, _ = _run_node(verifier, [*args, "--expected-variant", "tdc"], tmp_path, env)
    assert rc == 0 and json.loads(stdout)["reconciledWithUpstream"] is True
    export(path, "tdc", [row(TDC, 状态="+3.0"), row(TDC, 状态="0"), row(IBOM, 状态="-1")])
    rc, stdout, _ = _run_node(verifier, [*args, "--expected-variant", "tdc"], tmp_path, env)
    blocked = json.loads(stdout)
    assert rc == 13 and blocked["error"] == "status_code_unmapped"
    assert blocked["ok"] is False and blocked["reconciledWithUpstream"] is False
    assert (blocked["numericStatusRows"], blocked["numericStatusFlows"]) == (3, 2)
    export(path, "ibom", [row(IBOM)])
    rc, stdout, _ = _run_node(verifier, [*args, "--expected-variant", "tdc"], tmp_path, env)
    assert rc == 21 and json.loads(stdout)["error"] == "not_tdc_variant"
    rc, stdout, _ = _run_node(verifier, args, tmp_path, env)
    assert rc == 0 and json.loads(stdout)["numericStatusRows"] == 0


def test_workpackage_dual_extract_and_r6_r7_r8_render(tmp_path, package):
    wp = package / "workpackages/vse-sign-daily-digest"
    env = _isolated_env(tmp_path)
    manifest = json.loads((wp / "workpackage.json").read_bytes())
    inputs = {entry["id"]: entry for entry in manifest["inputs"]}
    assert all(inputs[key]["required"] is False for key in ("tdc_report_file", "tdc_baseline_file", "tdc_project"))
    snapshots = []
    variants = [
        ("report_file", "i.xlsx", "ibom", IBOM), ("tdc_report_file", "t.txt", "tdc", TDC),
        ("baseline_file", "i-base.txt", "ibom", IBOM), ("tdc_baseline_file", "t-base.xlsx", "tdc", TDC),
    ]
    for role, name, variant, project in variants:
        path = tmp_path / name
        export(path, variant, [row(project)])
        snapshots.append({"role": role, "snapshotPath": str(path)})
    extraction = tmp_path / "extraction"
    extraction.mkdir()
    request = {
        "runId": "r8-dual", "candidateDir": str(extraction), "inputSnapshots": snapshots,
        "input": {"inputValues": {"project": IBOM, "tdc_project": TDC, "business_date": DAY, "baseline_date": BASE}},
    }

    def stage(action, req, label):
        incoming, result = (tmp_path / f"{label}.{suffix}.json" for suffix in ("request", "result"))
        incoming.write_text(json.dumps(req), encoding="utf-8")
        code, _, err = _run_node(
            wp / "scripts" / f"{action}_sign_run.mjs", ["--request", str(incoming), "--result", str(result)], wp, env,
        )
        return code, result, err

    code, result, err = stage("extract", {**request, "inputSnapshots": snapshots[1:]}, "missing-primary")
    assert code == 21 and "binding_conflict" in err and not result.exists()
    conflicting = [*snapshots[:-1], {**snapshots[-1], "dataDate": "2026-11-23"}]
    code, result, err = stage("extract", {**request, "inputSnapshots": conflicting}, "date-mismatch")
    assert code == 13 and "dual_date_mismatch" in err and not result.exists() and not list(extraction.iterdir())
    code, result, err = stage("extract", request, "r8")
    assert code == 0, err
    extract_doc = json.loads(result.read_bytes())
    assert set(extract_doc) == {"summary", "artifacts", "outputs", "metrics"}
    assert extract_doc["outputs"] == {
        "sign_report": str(extraction / "sign_report.json"),
        "chart_external": str(extraction / "external.svg"),
        "chart_sections": str(extraction / "sections.svg"),
        "chart_approval": str(extraction / "approval.svg"),
    }
    assert extract_doc["metrics"]["flows"] == 1
    ledger = extraction / "sign_report.json"
    r8 = json.loads(ledger.read_bytes())
    assert r8["schemaVersion"] == "2.0"
    assert r8["data"]["provenance"]["baselineManifest"]["day"] == BASE
    assert r8["data"]["baseline"]["total"]["flows"] == 1
    for revision in ("r8", "r7", "r6"):
        shown = tmp_path / f"render-{revision}"
        shown.mkdir()
        prior_path = ledger
        if revision != "r8":
            doc = json.loads(ledger.read_bytes())
            doc["schemaVersion"] = "1.0"
            provenance = doc["data"]["provenance"]
            legacy_keys = (
                "synthetic", "settingsSource", "baselineDate", "baselineRejected", "scopeProofVersion",
                "seedVersion", "sourceCounts",
            )
            doc["data"]["provenance"] = {name: provenance[name] for name in legacy_keys}
            if revision == "r6":
                doc.pop("fullOwnerGroups")
            doc.pop("integrity")
            doc["integrity"] = {"payloadSha256": aipro._canonical_sha256(doc)}
            prior_path = tmp_path / f"{revision}-sign_report.json"
            prior_path.write_text(json.dumps(doc), encoding="utf-8")
        code, result, err = stage("render", {
            "runId": request["runId"], "candidateDir": str(shown), "priorArtifacts": [_prior(prior_path)],
        }, f"render-{revision}")
        assert code == 0, (revision, err)
        render_doc = json.loads(result.read_bytes())
        assert set(render_doc) == {"summary", "artifacts", "outputs", "metrics"}
        assert len(render_doc["artifacts"]) == 3
        assert render_doc["outputs"] == {
            "summary_md": str(shown / "3D单签署进展汇总.md"),
            "remind_txt": str(shown / "remind.txt"),
            "nudge_plan_verified": str(shown / "nudge_plan_verified.json"),
        }


def test_merged_summary_header_detection_exact_only_and_parse_still_rejects(tmp_path):
    tdc_headers = variant_file_headers("data_model", "tdc")
    ibom_headers = variant_file_headers("data_model", "ibom")
    assert aipro_dual.is_merged_summary_header([*tdc_headers, "来源系统"])
    assert aipro_dual.is_merged_summary_header([*ibom_headers, "来源系统", None, ""])
    assert not aipro_dual.is_merged_summary_header(tdc_headers)
    assert not aipro_dual.is_merged_summary_header([*tdc_headers, "备注"])
    assert not aipro_dual.is_merged_summary_header(["错列", *tdc_headers[1:], "来源系统"])

    summary_xlsx = tmp_path / "summary.xlsx"
    _build_plain_xlsx(summary_xlsx, [*tdc_headers, "来源系统"], [{**row(TDC), "来源系统": "研发平台TDC"}])
    raw = summary_xlsx.read_bytes()
    assert aipro_dual.detect_merged_summary_workbook(raw, ".xlsx")
    with pytest.raises(aipro_dual.Failure) as exc:
        aipro_dual.parse_export(raw, ".xlsx", 5000)
    assert exc.value.status == "invalid_request" and exc.value.code == "invalid_table"

    wrong_extra = tmp_path / "wrong.xlsx"
    _build_plain_xlsx(wrong_extra, [*tdc_headers, "备注"], [{**row(TDC), "备注": "x"}])
    assert not aipro_dual.detect_merged_summary_workbook(wrong_extra.read_bytes(), ".xlsx")

    # P2: non-blank header beyond column 64 (e.g. col 65) MUST NOT false-positive as 48-col summary
    wide_headers = [*tdc_headers, "来源系统", *([""] * 16), "第65列非空"]
    wide_xlsx = tmp_path / "wide65.xlsx"
    _build_plain_xlsx(wide_xlsx, wide_headers, [{**row(TDC), "来源系统": "研发平台TDC", "第65列非空": "val"}])
    assert not aipro_dual.detect_merged_summary_workbook(wide_xlsx.read_bytes(), ".xlsx")
    with pytest.raises(aipro_dual.Failure) as wide_exc:
        aipro_dual.parse_export(wide_xlsx.read_bytes(), ".xlsx", 5000)
    assert wide_exc.value.status == "invalid_request" and wide_exc.value.code == "invalid_table"

    # Trailing blank cells past column 48 still match exact 48-col summary header
    blank_tail_xlsx = tmp_path / "blank_tail.xlsx"
    _build_plain_xlsx(blank_tail_xlsx, [*tdc_headers, "来源系统", "", ""], [{**row(TDC), "来源系统": "iBOM"}])
    assert aipro_dual.detect_merged_summary_workbook(blank_tail_xlsx.read_bytes(), ".xlsx")

    # P2: uncached formula cell past column 48 (e.g. col 65 BM1 with <f> and no <v>) MUST NOT false-positive
    import io as _io
    import zipfile as _zf

    base_sum = summary_xlsx.read_bytes()
    formula_buf = _io.BytesIO()
    with _zf.ZipFile(_io.BytesIO(base_sum), "r") as zin, _zf.ZipFile(formula_buf, "w", _zf.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            payload = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                payload = payload.replace(b"</row>", b'<c r="BM1"><f>A1</f></c></row>', 1)
            zout.writestr(item, payload)
    formula_raw = formula_buf.getvalue()
    assert not aipro_dual.detect_merged_summary_workbook(formula_raw, ".xlsx")
    with pytest.raises(aipro_dual.Failure) as formula_exc:
        aipro_dual.parse_export(formula_raw, ".xlsx", 5000)
    assert formula_exc.value.status == "invalid_request" and formula_exc.value.code == "invalid_table"


def test_ooxml_root_relative_xl_relationship_targets_for_47_and_48_col_workbooks(tmp_path):
    import zipfile

    from services.xlsx_preview import REASON_CORRUPT_ZIP, XLSXPreviewError, read_xlsx_preview_bytes

    def rewrite_rel(src_bytes: bytes, new_target: str) -> bytes:
        import io as _io

        out = _io.BytesIO()
        with zipfile.ZipFile(_io.BytesIO(src_bytes), "r") as zin, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                payload = zin.read(item.filename)
                if item.filename == "xl/_rels/workbook.xml.rels":
                    payload = payload.replace(b'Target="worksheets/sheet1.xml"', f'Target="{new_target}"'.encode("utf-8"))
                zout.writestr(item, payload)
        return out.getvalue()

    for variant, project in (("tdc", TDC), ("ibom", IBOM)):
        base_path = tmp_path / f"{variant}_rel.xlsx"
        export(base_path, variant, [row(project)])
        root_rel_bytes = rewrite_rel(base_path.read_bytes(), "/xl/worksheets/sheet1.xml")
        got_variant, rows = aipro_dual.parse_export(root_rel_bytes, ".xlsx", 5000)
        assert got_variant == variant and len(rows) == 1 and rows[0]["项目/车型"] == project

    tdc_headers = variant_file_headers("data_model", "tdc")
    sum_path = tmp_path / "sum_rel.xlsx"
    _build_plain_xlsx(sum_path, [*tdc_headers, "来源系统"], [{**row(TDC), "来源系统": "研发平台TDC"}])
    root_sum_bytes = rewrite_rel(sum_path.read_bytes(), "/xl/worksheets/sheet1.xml")
    assert aipro_dual.detect_merged_summary_workbook(root_sum_bytes, ".xlsx")
    with pytest.raises(aipro_dual.Failure) as exc:
        aipro_dual.parse_export(root_sum_bytes, ".xlsx", 5000)
    assert exc.value.code == "invalid_table"

    # Real openpyxl workbook (which writes Target="/xl/worksheets/sheet1.xml") if openpyxl is installed
    openpyxl = pytest.importorskip("openpyxl")
    import io as _io

    for variant, project in (("tdc", TDC), ("ibom", IBOM)):
        wb = openpyxl.Workbook()
        ws = wb.active
        hdrs = variant_file_headers("data_model", variant)
        ws.append(hdrs)
        sample_row = row(project)
        ws.append([sample_row.get(col, "") for col in hdrs])
        buf = _io.BytesIO()
        wb.save(buf)
        wb.close()
        got_variant, rows = aipro_dual.parse_export(buf.getvalue(), ".xlsx", 5000)
        assert got_variant == variant and len(rows) == 1

    # Escaping relationship targets MUST still be rejected
    base_bytes = (tmp_path / "tdc_rel.xlsx").read_bytes()
    for bad_target in (
        "/etc/passwd",
        "/xl/../docProps/core.xml",
        "../secret.xml",
        "//evil/xl/worksheets/sheet1.xml",
        "http://evil.invalid/xl/worksheets/sheet1.xml",
    ):
        with pytest.raises(XLSXPreviewError) as bad_exc:
            read_xlsx_preview_bytes(rewrite_rel(base_bytes, bad_target))
        assert bad_exc.value.reason == REASON_CORRUPT_ZIP
