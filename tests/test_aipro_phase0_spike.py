from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from plugins.tir_report.protocol import EXPECTED_HEADERS
from services.tdc_official_rows import variant_file_headers
from services.xlsx_preview import read_xlsx_header_row_bytes


ROOT = Path(__file__).resolve().parents[1]
SPIKES = ROOT / "tools" / "aipro" / "phase0_spike"
MANAGED = Path(r"E:\IDC AI PRO\IDC AI PRO\resources\bin\node.exe")
FILES = {
    "S1": "spike_s1_sqlite_dlp.mjs",
    "S2": "spike_s2_s3_s4_bridge.mjs",
    "S3": "spike_s2_s3_s4_bridge.mjs",
    "S4": "spike_s2_s3_s4_bridge.mjs",
    "S5": "spike_s5_ui_and_table.mjs",
    "S6": "spike_s6_scheduler.mjs",
}
MARKERS = ("SYNTH_TOKEN_9F8E7D6C", "SYNTH_COOKIE_1A2B3C4D")


@pytest.fixture(scope="session")
def node():
    candidates = (
        os.getenv("IDC_AI_MANAGED_NODE"),
        MANAGED,
        Path(r"D:\IDC AI PRO\resources\bin\node.exe"),
        Path(r"C:\Program Files\IDC AI PRO\resources\bin\node.exe"),
        shutil.which("node"),
    )
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            probe = subprocess.run(
                [candidate, "-e", "process.exit(process.versions.node."
                 "startsWith('22.') && require('node:sqlite') ? 0 : 1)"],
                capture_output=True, timeout=10, check=False,
            )
            if probe.returncode == 0:
                return candidate
    pytest.skip("Node 22 with node:sqlite is required")


def invoke(node, directory, spike, *args, env=None):
    return subprocess.run(
        [node, SPIKES / FILES[spike], "--work", directory, "--spike", spike,
         *args],
        cwd=ROOT, capture_output=True, encoding="utf-8", timeout=120,
        check=False, env=env,
    )


def assert_clean(result, directory):
    output = result.stdout + result.stderr
    for file in directory.iterdir():
        assert file.name in {"phase0-dashboard.html", "phase0-details.xlsx"}
        output += file.read_bytes().decode("utf-8", errors="ignore")
    assert all(marker not in output for marker in MARKERS)


@pytest.fixture
def output_dir(tmp_path):
    with TemporaryDirectory(dir=tmp_path) as directory:
        yield Path(directory)


@pytest.mark.parametrize("spike", FILES)
def test_spike_passes(node, output_dir, spike):
    result = invoke(node, output_dir, spike)
    assert result.returncode == 0, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["id"] == spike and report["status"] == "PASS"
    evidence = report["evidence"]
    if spike == "S1":
        assert [item["mode"] for item in evidence["modes"]] == [
            "WAL", "DELETE",
        ]
        for item in evidence["modes"]:
            assert item["commits"] == 100
            assert item["conflicts"] == item["confirmedLost"] == 0
            assert item["forcedKills"] >= 10
            assert item["integrity"] == "ok"
    elif spike == "S2":
        assert evidence["passwordSubmissions"] == 0
        assert evidence["restartWhileLatched"] is True
        assert evidence["failureStatuses"] == [401, 403, 302, 200]
        assert evidence["acceptedColumns"] == [47, 47]
        assert evidence["rejectedSummary"] == "E_MERGED_SUMMARY"
    elif spike == "S3":
        assert evidence["metadata"] == {
            "readable": True, "encryptedV1": False, "hasAccessToken": True,
        }
        assert evidence["encryptedRejected"] == "E_TOKEN_ENCRYPTED_UNREADABLE"
        assert evidence["filesUnchanged"] is True
    elif spike == "S4":
        assert evidence["columns"] == 50
        assert evidence["goodCursor"] == evidence["cursorAfterRejection"] == 1
        assert evidence["snapshotUnchanged"] is True
    elif spike == "S5":
        assert evidence["htmlBytes"] <= 409600
        assert (evidence["categories"], evidence["focusItems"]) == (6, 100)
        assert evidence["rows"] == 784 and evidence["diffRows"] == 50
        assert evidence["casConflicts"] == 2
        assert evidence["roundTripMatches"] is True
        workbook = output_dir / "phase0-details.xlsx"
        with ZipFile(workbook) as archive:
            assert archive.testzip() is None
        headers, extra = read_xlsx_header_row_bytes(workbook.read_bytes())
        assert headers == ["单号", "类别", "逾期天数", "状态"] and not extra
        assert (output_dir / "phase0-dashboard.html").exists()
    else:
        assert evidence["competingWriters"] == 2 and evidence["readers"] == 5
        assert evidence["duplicates"] == evidence["lostUpdates"] == 0
        assert evidence["partialPublications"] == evidence["markerHits"] == 0
        assert evidence["rejectedPaths"] == evidence["pathCases"] >= 3
    assert_clean(result, output_dir)


@pytest.mark.parametrize(("spike", "case", "code"), [
    ("S1", "dlp", "E_DLP_HEADER"),
    ("S2", "password", "E_UNSAFE_CREDENTIAL_MODE"),
    ("S2", "cookie-login", "E_UNSAFE_CREDENTIAL_MODE"),
    ("S2", "401", "E_AUTH_EXPIRED"),
    ("S2", "summary", "E_MERGED_SUMMARY"),
    ("S3", "encrypted", "E_TOKEN_ENCRYPTED_UNREADABLE"),
    ("S4", "wrong-header", "E_WORKBOOK_HEADERS"),
    ("S5", "oversize", "E_HTML_BUDGET"),
    ("S5", "storage", "E_HTML_UNSAFE"),
    ("S5", "session-storage", "E_HTML_UNSAFE"),
    ("S5", "download", "E_HTML_UNSAFE"),
    ("S5", "external", "E_HTML_UNSAFE"),
    ("S5", "stale-revision", "E_REVISION_CONFLICT"),
    ("S6", "marker-leak", "E_SENSITIVE_OUTPUT"),
    ("S6", "escape", "E_UNSAFE_PATH"),
])
def test_negative_gate(node, output_dir, spike, case, code):
    result = invoke(node, output_dir, spike, "--negative", case)
    assert result.returncode == 1, result.stderr or result.stdout
    report = json.loads(result.stdout)
    assert report["id"] == spike and report["status"] == "FAIL"
    assert report["code"] == code
    assert_clean(result, output_dir)


@pytest.fixture
def powershell():
    powershell = shutil.which("powershell")
    if not powershell:
        pytest.skip("Windows PowerShell is required")
    return powershell


def run_powershell(powershell, node, output_dir, *args):
    return subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         SPIKES / "run_phase0_spike.ps1", "-NodeExe", node,
         "-OutputDir", output_dir, *args],
        cwd=ROOT, capture_output=True, encoding="utf-8", timeout=180,
        check=False,
    )


def test_powershell_synthetic_end_to_end(powershell, node, output_dir):
    result = run_powershell(powershell, node, output_dir, "-SyntheticOnly")
    assert result.returncode == 0, result.stderr or result.stdout
    run, = output_dir.iterdir()
    report_file = run / "phase0-report.json"
    report = json.loads(report_file.read_text(encoding="utf-8"))
    statuses = {item["id"]: item["status"] for item in report["results"]}
    assert all(statuses[spike] == "PASS" for spike in FILES)
    assert all(statuses[f"{spike}-field"] == "MANUAL_PENDING" for spike in FILES)
    assert statuses["S3-live-audit"] == statuses["S6-schtasks-query"] == "SKIP"
    assert report["mode"] == "synthetic" and report["counts"]["FAIL"] == 0
    assert set(item.name for item in run.iterdir()) == {
        "phase0-report.json", "phase0-report.md", "phase0-dashboard.html",
        "phase0-details.xlsx",
    }
    contents = result.stdout + result.stderr
    contents += report_file.read_text(encoding="utf-8")
    contents += (run / "phase0-report.md").read_text(encoding="utf-8")
    assert all(marker not in contents for marker in MARKERS)


def test_powershell_only_selection(powershell, node, output_dir):
    result = run_powershell(
        powershell, node, output_dir, "-SyntheticOnly", "-Only", "S3,S4",
    )
    assert result.returncode == 0, result.stderr or result.stdout
    run, = output_dir.iterdir()
    report = json.loads((run / "phase0-report.json").read_text(encoding="utf-8"))
    passed = {row["id"] for row in report["results"] if row["status"] == "PASS"}
    assert passed == {"S3", "S4"}


def test_powershell_rejects_junction(powershell, node, output_dir):
    target = output_dir / "untouched"
    target.mkdir()
    link = output_dir / "junction"
    script = (
        f"New-Item -ItemType Junction -Path '{link}' "
        f"-Target '{target}' -ErrorAction Stop | Out-Null"
    )
    subprocess.run([powershell, "-NoProfile", "-Command", script],
                   capture_output=True, check=True, timeout=15)
    try:
        result = run_powershell(
            powershell, node, link / "blocked", "-SyntheticOnly", "-Only", "S3",
        )
        assert result.returncode != 0
        assert "E_UNSAFE_PATH" in result.stderr
        assert list(target.iterdir()) == []
        result = invoke(node, link, "S3")
        assert json.loads(result.stdout)["code"] == "E_UNSAFE_PATH"
    finally:
        link.rmdir()


def test_headers_match_production_contracts(node):
    uri = (SPIKES / FILES["S2"]).as_uri()
    script = (
        f"import {{IBOM_HEADERS,TDC_HEADERS,TIR_HEADERS}} from {json.dumps(uri)};"
        "console.log(JSON.stringify([IBOM_HEADERS,TDC_HEADERS,TIR_HEADERS]));"
    )
    result = subprocess.run(
        [node, "--input-type=module", "-e", script], cwd=ROOT,
        capture_output=True, encoding="utf-8", timeout=15, check=True,
    )
    assert json.loads(result.stdout) == [
        list(variant_file_headers("data_model", "ibom")),
        list(variant_file_headers("data_model", "tdc")),
        list(EXPECTED_HEADERS),
    ]


def test_ibom_compressed_sample_read_only(node, output_dir):
    uri = (SPIKES / "common.mjs").as_uri()
    script = (
        "import {readFileSync} from 'node:fs';"
        f"import {{makeWorkbook}} from {json.dumps(uri)};"
        "process.stdout.write(makeWorkbook([JSON.parse(readFileSync(0))]));"
    )
    header = variant_file_headers("data_model", "ibom")
    workbook = subprocess.run(
        [node, "--input-type=module", "-e", script],
        input=json.dumps(header).encode("ascii"), capture_output=True,
        timeout=15, check=True,
    )
    with TemporaryDirectory(dir=output_dir.parent) as inputs:
        sample = Path(inputs) / "ibom-original.xlsx"
        with ZipFile(BytesIO(workbook.stdout)) as source:
            with ZipFile(sample, "w", ZIP_DEFLATED) as out:
                for name in source.namelist():
                    out.writestr(name, source.read(name))
        before = sample.read_bytes()
        result = invoke(node, output_dir, "S2", "--ibom-sample", sample,
                        "--python", sys.executable)
        assert result.returncode == 0, result.stderr or result.stdout
        assert json.loads(result.stdout)["evidence"]["ibomSample"] == {
            "status": "PASS", "columns": 47, "parser": "repository",
        }
        assert sample.read_bytes() == before


def test_explicit_live_audit_reports_only_metadata(node, output_dir):
    with TemporaryDirectory(dir=output_dir.parent) as profile:
        agent = Path(profile) / ".idc-ai" / "agent"
        ecm = agent / "ecm-tokens"
        connector = agent / "connectors-user" / "synthetic-connector"
        ecm.mkdir(parents=True)
        connector.mkdir(parents=True)
        fixtures = {
            ecm / "synthetic.enc": json.dumps({"accessToken": MARKERS[0]}),
            ecm / "encrypted.enc": "v1:opaque",
            connector / "credentials.json": json.dumps({"cookie": MARKERS[1]}),
        }
        for file, value in fixtures.items():
            file.write_text(value, encoding="utf-8")
        env = dict(os.environ, USERPROFILE=profile, HOME=profile)
        result = invoke(node, output_dir, "S3", "--live-audit", env=env)
        assert result.returncode == 0, result.stderr or result.stdout
        audit = json.loads(result.stdout)["evidence"]["audit"]
        assert audit["status"] == "MANUAL_PENDING"
        assert audit["ecmTokens"] == {
            "directory": "readable", "readable": 1, "encryptedV1": 1,
            "tokenShape": 1, "rejected": 0,
        }
        assert audit["connectorsUser"]["readable"] == 1
        assert all(file.read_text(encoding="utf-8") == value
                   for file, value in fixtures.items())
        assert_clean(result, output_dir)
