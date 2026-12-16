# -*- coding: utf-8 -*-
"""G1 automated gate suite for P0' single-directory IDC AI Pro runtime (M1-M5, Q1-Q6, Astra R3 closure)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from services.xlsx_preview import read_xlsx_workbook_preview
from tools.build_aipro_pkgs import _write_plain_xlsx
from tools.build_aipro_p0_runtime import (
    IBOM_47_HEADERS,
    _target_publish_lock,
    _write_p0_synthetic_samples,
    build_p0_zip,
    stage_p0_runtime_dir,
)

ROOT = Path(__file__).resolve().parent.parent
RUNTIME_DIR = ROOT / "tools" / "aipro" / "runtime"
CLI_SCRIPT = RUNTIME_DIR / "vse_cli.mjs"

DLP_HEAD = bytes.fromhex("17da5fa01633cd9abc5b6cbf14aa1e33")
SQLITE_HEAD = b"SQLite format 3\x00"
ZIP_HEAD = b"PK\x03\x04"


def _find_node22() -> str:
    candidates = [
        Path(r"E:\IDC AI PRO\IDC AI PRO\resources\bin\node.exe"),
        Path(r"D:\IDC AI PRO\resources\bin\node.exe"),
    ]
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    found = shutil.which("node")
    if not found:
        raise RuntimeError("node executable not available")
    return found


NODE_EXE = _find_node22()


def _base_env(*, with_pillow: bool = True, allow_custom_bridge: bool = False) -> dict[str, str]:
    env = dict(os.environ)
    env["VSE_AIPRO_ALLOW_SYSTEM_PYTHON"] = "1"
    if allow_custom_bridge:
        env["VSE_AIPRO_ALLOW_CUSTOM_BRIDGE_ROOTS"] = "1"
    else:
        env.pop("VSE_AIPRO_ALLOW_CUSTOM_BRIDGE_ROOTS", None)
    if with_pillow:
        try:
            import PIL  # noqa: F401

            env["IDC_AI_EXTRA_SITE_PACKAGES"] = str(Path(PIL.__file__).resolve().parents[1])
        except Exception:
            pass
    else:
        env.pop("IDC_AI_EXTRA_SITE_PACKAGES", None)
    return env


def _run_cli(
    args: list[str],
    *,
    check: bool = True,
    with_pillow: bool = True,
    allow_custom_bridge: bool = False,
) -> tuple[int, dict, str]:
    proc = subprocess.run(
        [NODE_EXE, "--no-warnings", str(CLI_SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_base_env(with_pillow=with_pillow, allow_custom_bridge=allow_custom_bridge),
        timeout=90,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"CLI failed (rc={proc.returncode}): {proc.stdout}\n{proc.stderr}")
    payload = json.loads(proc.stdout.strip())
    return proc.returncode, payload, proc.stderr


def _run_node_file(script_path: Path, args: list[str] | None = None, *, env: dict[str, str] | None = None) -> dict:
    proc = subprocess.run(
        [NODE_EXE, "--no-warnings", str(script_path), *(args or [])],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env or _base_env(),
        timeout=120,
    )
    assert proc.returncode == 0, f"Node script failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    return json.loads(proc.stdout.strip())


def _build_large_ibom_sample(
    path: Path,
    *,
    overdue_count: int = 24,
    fresh_pending_count: int = 12,
    complete_count: int = 6,
) -> None:
    """Create 47-col iBOM workbook exceeding pagination (limit=20) where pending != overdue."""
    rows: list[dict[str, str]] = []
    idx = 0
    for i in range(1, overdue_count + fresh_pending_count + 1):
        idx += 1
        is_overdue = i <= overdue_count
        owner = f"测试责任人{i:02d}"
        row = {h: "" for h in IBOM_47_HEADERS}
        row.update({
            "序号": str(idx),
            "流程名": "数模设计审核流程",
            "流水单号": f"20261120{i:04d}",
            "发布属性": "正式发布",
            "申请人": f"申请人{i:02d}",
            "部门": "车身科",
            "申请日期": "2026-11-20" if is_overdue else "2026-12-06",
            "项目/车型": "LARGE-DEMO",
            "零件号": f"P-L{i:04d}",
            "数模号": f"M-L{i:04d}",
            "零件名称": "普通支架",
            "数量": "1",
            "版本号": "A",
            "车身": f"{owner}(未签)",
            "设计工程师": f"申请人{i:02d}",
            "应签人数": "2",
            "已签人数": "1",
            "未签人数": "1",
            "签署率": "50%",
            "待审批人员": owner,
            "状态": "审批中",
        })
        rows.append(row)
    for j in range(1, complete_count + 1):
        idx += 1
        row = {h: "" for h in IBOM_47_HEADERS}
        row.update({
            "序号": str(idx),
            "流程名": "数模设计审核流程",
            "流水单号": f"20261205{j:04d}",
            "发布属性": "正式发布",
            "申请人": f"完结人{j:02d}",
            "部门": "车身科",
            "申请日期": "2026-12-05",
            "项目/车型": "LARGE-DEMO",
            "零件号": f"P-C{j:04d}",
            "数模号": f"M-C{j:04d}",
            "零件名称": "普通支架",
            "数量": "1",
            "版本号": "A",
            "车身": f"完结人{j:02d}",
            "设计工程师": f"完结人{j:02d}",
            "应签人数": "2",
            "已签人数": "2",
            "未签人数": "0",
            "签署率": "100%",
            "待审批人员": "",
            "状态": "已发布",
        })
        rows.append(row)
    _write_plain_xlsx(path, IBOM_47_HEADERS, rows)


# ── M1: VACUUM INTO backup, exclusive restore (P0-1), DLP on DB+WAL (P1-5) ──

def test_m1_init_vacuum_backup_exclusive_restore_and_dlp_rejection(tmp_path: Path):
    rt = tmp_path / "rt"
    rt.mkdir()
    _, init1, _ = _run_cli(["init", "--runtime-root", str(rt)])
    assert init1["ok"] is True
    assert init1["data"]["integrity"]["ok"] is True
    assert init1["data"]["integrity"]["journalMode"] == "WAL"
    assert init1["data"]["roster"]["seeded"] is True
    assert init1["data"]["roster"]["rowCount"] == 784

    db_file = rt / "data" / "vse_state.sqlite"
    assert db_file.read_bytes()[:16] == SQLITE_HEAD

    # Repeat init is idempotent
    _, init2, _ = _run_cli(["init", "--runtime-root", str(rt)])
    assert init2["data"]["roster"]["seeded"] is False
    assert init2["data"]["roster"]["revision"] == 1

    # VACUUM INTO backup preserves latest WAL-committed data
    _, bk, _ = _run_cli(["backup", "create", "--runtime-root", str(rt), "--label", "v1"])
    bk_path = Path(bk["data"]["path"])
    assert bk_path.is_file()
    assert bk_path.read_bytes()[:16] == SQLITE_HEAD

    # P0-1: Restore MUST refuse with E_DB_BUSY while another process holds an active DB transaction
    holder = tmp_path / "hold_tx.mjs"
    holder.write_text(
        "\n".join([
            f"import {{ openStateDb }} from {json.dumps((RUNTIME_DIR / 'db.mjs').as_uri())};",
            f"const db = openStateDb({json.dumps(str(db_file))}, {{ journalMode: 'WAL' }});",
            "db.exec('BEGIN IMMEDIATE');",
            "db.prepare(\"INSERT INTO audit_log(ts, action, actor, target, status, code, detail_json) "
            "VALUES (?, 'live-tx', 'holder', 'db', 'ok', '', '{}')\").run(new Date().toISOString());",
            "process.stdout.write('LOCK_HELD\\n');",
            "process.stdin.resume();",
            "process.stdin.on('data', () => { db.exec('COMMIT'); db.close(); process.exit(0); });",
        ]),
        encoding="utf-8",
    )
    proc = subprocess.Popen(
        [NODE_EXE, "--no-warnings", str(holder)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        line = proc.stdout.readline().strip()
        assert line == "LOCK_HELD"
        rc_busy, err_busy, _ = _run_cli(
            ["backup", "restore", "--runtime-root", str(rt), "--file", str(bk_path)],
            check=False,
        )
        assert rc_busy == 1
        assert err_busy["code"] == "E_DB_BUSY"
        proc.stdin.write("release\n")
        proc.stdin.flush()
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    # Original DB kept the committed live-tx row intact after rejected restore
    with closing(sqlite3.connect(str(db_file))) as conn:
        live_cnt = conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'live-tx'").fetchone()[0]
    assert live_cnt == 1

    # Corrupt backup rejected while leaving original DB untouched
    corrupt_bk = tmp_path / "corrupt.sqlite"
    corrupt_bk.write_bytes(SQLITE_HEAD + b"\xff" * 4096)
    rc_bad, err_bad, _ = _run_cli(
        ["backup", "restore", "--runtime-root", str(rt), "--file", str(corrupt_bk)],
        check=False,
    )
    assert rc_bad == 1
    assert err_bad["code"] in {"E_DB_CORRUPT", "E_BACKUP_INVALID"}

    # Clean restore succeeds once idle and rolls DB state back to backup snapshot
    _, rst, _ = _run_cli(["backup", "restore", "--runtime-root", str(rt), "--file", str(bk_path)])
    assert rst["ok"] is True
    with closing(sqlite3.connect(str(db_file))) as conn:
        live_after = conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'live-tx'").fetchone()[0]
    assert live_after == 0

    # Carbon R4-P1-4: Disaster recovery MUST succeed even if target DB is DLP-wrapped or corrupted
    db_file.write_bytes(DLP_HEAD + b"\x00" * 1024)
    rc_dlp_chk, err_dlp_chk, _ = _run_cli(["health", "--runtime-root", str(rt)], check=False)
    assert rc_dlp_chk == 1 and err_dlp_chk["code"] == "E_DLP_CONTAINER"
    _, rst_dlp, _ = _run_cli(["backup", "restore", "--runtime-root", str(rt), "--file", str(bk_path)])
    assert rst_dlp["ok"] is True
    _, health_after_dlp, _ = _run_cli(["health", "--runtime-root", str(rt)])
    assert health_after_dlp["data"]["integrity"]["ok"] is True

    db_file.write_bytes(SQLITE_HEAD + b"\xee" * 4096)
    _, rst_corrupt, _ = _run_cli(["backup", "restore", "--runtime-root", str(rt), "--file", str(bk_path)])
    assert rst_corrupt["ok"] is True
    _, health_after_corrupt, _ = _run_cli(["health", "--runtime-root", str(rt)])
    assert health_after_corrupt["data"]["integrity"]["ok"] is True

    # Astra R4 P0-1: Active READ-ONLY managed connection also blocks restore with E_DB_BUSY
    ro_holder = tmp_path / "hold_ro.mjs"
    ro_holder.write_text(
        "\n".join([
            f"import {{ openStateDb }} from {json.dumps((RUNTIME_DIR / 'db.mjs').as_uri())};",
            f"const db = openStateDb({json.dumps(str(db_file))}, {{ readOnly: true }});",
            "db.prepare('SELECT COUNT(*) FROM roster_entries').get();",
            "process.stdout.write('RO_HELD\\n');",
            "process.stdin.resume();",
            "process.stdin.on('data', () => { db.close(); process.exit(0); });",
        ]),
        encoding="utf-8",
    )
    ro_proc = subprocess.Popen(
        [NODE_EXE, "--no-warnings", str(ro_holder)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
    )
    try:
        assert ro_proc.stdout.readline().strip() == "RO_HELD"
        rc_ro, err_ro, _ = _run_cli(["backup", "restore", "--runtime-root", str(rt), "--file", str(bk_path)], check=False)
        assert rc_ro == 1 and err_ro["code"] == "E_DB_BUSY"
        ro_proc.stdin.write("done\n")
        ro_proc.stdin.flush()
        assert ro_proc.wait(timeout=15) == 0
    finally:
        if ro_proc.poll() is None:
            ro_proc.kill()
            ro_proc.wait(timeout=5)

    # P1-5: DLP header on main SQLite file AND on -wal sidecar both fail closed
    dlp_rt = tmp_path / "dlp_rt"
    (dlp_rt / "data").mkdir(parents=True)
    (dlp_rt / "data" / "vse_state.sqlite").write_bytes(DLP_HEAD + b"\x00" * 1024)
    rc, err, _ = _run_cli(["health", "--runtime-root", str(dlp_rt)], check=False)
    assert rc == 1 and err["code"] == "E_DLP_CONTAINER"

    wal_dlp_rt = tmp_path / "wal_dlp_rt"
    wal_dlp_rt.mkdir()
    _run_cli(["init", "--runtime-root", str(wal_dlp_rt)])
    (wal_dlp_rt / "data" / "vse_state.sqlite-wal").write_bytes(DLP_HEAD + b"\x00" * 256)
    rc2, err2, _ = _run_cli(["health", "--runtime-root", str(wal_dlp_rt)], check=False)
    assert rc2 == 1 and err2["code"] == "E_DLP_CONTAINER"


# ── M1: Real multi-process concurrency, monotonic fence (P1-2), 3-phase SIGKILL (§4.2) ──

def test_m1_real_multiprocess_concurrency_monotonic_fence_and_3phase_sigkill(tmp_path: Path):
    db_path = tmp_path / "mp_stress.sqlite"
    db_uri = (RUNTIME_DIR / "db.mjs").as_uri()

    writer_worker = tmp_path / "writer_worker.mjs"
    writer_worker.write_text(
        "\n".join([
            f"import {{ openStateDb, acquireLease, publishIdempotent, releaseLease, makeUniqueLeaseOwner }} from {json.dumps(db_uri)};",
            "const [dbFile, workerId, totalJobsStr] = process.argv.slice(2);",
            "const totalJobs = Number(totalJobsStr);",
            "const db = openStateDb(dbFile, { journalMode: 'WAL' });",
            "let published = 0, replayed = 0, busy = 0;",
            "const sleepSync = (ms) => Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);",
            "for (let j = 1; j <= totalJobs; j++) {",
            "  let lease = null;",
            "  const deadline = Date.now() + 15000;",
            "  while (!lease) {",
            "    try {",
            "      lease = acquireLease(db, { name: 'mp-job', owner: makeUniqueLeaseOwner(workerId), ttlMs: 5000 });",
            "    } catch (e) {",
            "      if (e.code === 'E_LEASE_BUSY' && Date.now() < deadline) { busy++; sleepSync(10); continue; }",
            "      throw e;",
            "    }",
            "  }",
            "  try {",
            "    const key = `shared-job-${j}`;",
            "    const res = publishIdempotent(db, { lease, idempotencyKey: key, requestFingerprint: `fp-${j}`, resultObj: { j, by: workerId } });",
            "    if (res.replay) replayed++; else published++;",
            "  } finally {",
            "    releaseLease(db, lease);",
            "  }",
            "}",
            "db.close();",
            "console.log(JSON.stringify({ workerId, published, replayed, busy }));",
        ]),
        encoding="utf-8",
    )

    reader_worker = tmp_path / "reader_worker.mjs"
    reader_worker.write_text(
        "\n".join([
            f"import {{ openStateDb, withReadSnapshotTx }} from {json.dumps(db_uri)};",
            "const [dbFile] = process.argv.slice(2);",
            "const db = openStateDb(dbFile, { journalMode: 'WAL' });",
            "let reads = 0;",
            "for (let i = 0; i < 40; i++) {",
            "  withReadSnapshotTx(db, () => {",
            "    db.prepare('SELECT COUNT(*) AS n FROM published_jobs').get();",
            "    db.prepare('SELECT MAX(fence) AS f FROM sync_leases').get();",
            "  });",
            "  reads++;",
            "}",
            "db.close();",
            "console.log(JSON.stringify({ reads }));",
        ]),
        encoding="utf-8",
    )

    kill_worker = tmp_path / "sigkill_worker.mjs"
    kill_worker.write_text(
        "\n".join([
            f"import {{ openStateDb, withImmediateTx }} from {json.dumps(db_uri)};",
            "const [dbFile, cycle] = process.argv.slice(2);",
            "const db = openStateDb(dbFile, { journalMode: 'WAL' });",
            "withImmediateTx(db, () => {",
            "  db.prepare(\"INSERT INTO audit_log(ts, action, actor, target, status, code, detail_json) "
            "VALUES (?, 'kill-commit', 'worker', ?, 'ok', '', '{}')\").run(new Date().toISOString(), `k-${cycle}`);",
            "});",
            "process.stdout.write('PHASE1_COMMITTED\\n');",
            "db.exec('BEGIN IMMEDIATE');",
            "db.prepare(\"INSERT INTO audit_log(ts, action, actor, target, status, code, detail_json) "
            "VALUES (?, 'kill-uncommitted', 'worker', ?, 'ok', '', '{}')\").run(new Date().toISOString(), `u-${cycle}`);",
            "process.stdout.write('PHASE2_UNCOMMITTED_READY\\n');",
            "setInterval(() => {}, 1000);",
        ]),
        encoding="utf-8",
    )

    driver = tmp_path / "mp_driver.mjs"
    driver.write_text(
        "\n".join([
            "import assert from 'node:assert/strict';",
            "import { spawn } from 'node:child_process';",
            f"import {{ openStateDb, acquireLease, releaseLease, publishIdempotent, checkDbIntegrity }} from {json.dumps(db_uri)};",
            f"const dbFile = {json.dumps(str(db_path))};",
            "const initDb = openStateDb(dbFile, { journalMode: 'WAL' });",
            "const fences = [];",
            "let prevLease = null;",
            "for (let i = 0; i < 6; i++) {",
            "  const l = acquireLease(initDb, { name: 'mono', owner: `o-${i}`, ttlMs: 5000 });",
            "  fences.push(l.fence);",
            "  if (prevLease) {",
            "    let fenced = false;",
            "    try { publishIdempotent(initDb, { lease: prevLease, idempotencyKey: `stale-${i}`, resultObj: {} }); }",
            "    catch (e) { fenced = e.code === 'E_STALE_LEASE'; }",
            "    assert.equal(fenced, true);",
            "  }",
            "  releaseLease(initDb, l);",
            "  prevLease = l;",
            "}",
            "for (let i = 1; i < fences.length; i++) assert.ok(fences[i] > fences[i - 1], 'fence must strictly increase');",
            "initDb.close();",
            "",
            "const runChild = (script, args) => new Promise((resolve, reject) => {",
            "  const p = spawn(process.execPath, ['--no-warnings', script, ...args], { stdio: ['ignore', 'pipe', 'pipe'] });",
            "  let out = '', err = '';",
            "  p.stdout.on('data', (d) => { out += d.toString('utf8'); });",
            "  p.stderr.on('data', (d) => { err += d.toString('utf8'); });",
            "  const t = setTimeout(() => { p.kill('SIGKILL'); reject(new Error('child timeout')); }, 30000);",
            "  p.on('exit', (code) => { clearTimeout(t); code === 0 ? resolve(JSON.parse(out.trim())) : reject(new Error(`rc=${code} ${err}`)); });",
            "});",
            "const jobs = 25;",
            "const [w1, w2, ...readers] = await Promise.all([",
            f"  runChild({json.dumps(str(writer_worker))}, [dbFile, 'W1', String(jobs)]),",
            f"  runChild({json.dumps(str(writer_worker))}, [dbFile, 'W2', String(jobs)]),",
            f"  ...[1,2,3,4,5].map(() => runChild({json.dumps(str(reader_worker))}, [dbFile])),",
            "]);",
            "",
            "let phase1Seen = 0, phase2Seen = 0;",
            "for (let c = 1; c <= 10; c++) {",
            "  await new Promise((resolve, reject) => {",
            f"    const child = spawn(process.execPath, ['--no-warnings', {json.dumps(str(kill_worker))}, dbFile, String(c)], {{ stdio: ['ignore', 'pipe', 'pipe'] }});",
            "    let buf = '', p1 = false, p2 = false;",
            "    const timer = setTimeout(() => { child.kill('SIGKILL'); reject(new Error(`kill cycle ${c} timeout`)); }, 15000);",
            "    child.stdout.on('data', (chunk) => {",
            "      buf += chunk.toString('utf8');",
            "      if (!p1 && buf.includes('PHASE1_COMMITTED')) { p1 = true; phase1Seen++; }",
            "      if (!p2 && buf.includes('PHASE2_UNCOMMITTED_READY')) { p2 = true; phase2Seen++; child.kill('SIGKILL'); }",
            "    });",
            "    child.on('exit', () => { clearTimeout(timer); resolve(); });",
            "  });",
            "}",
            "const chk = openStateDb(dbFile, { journalMode: 'WAL' });",
            "const integrity = checkDbIntegrity(chk, dbFile);",
            "const pubCount = chk.prepare(\"SELECT COUNT(*) AS n FROM published_jobs WHERE idempotency_key LIKE 'shared-job-%'\").get().n;",
            "const committed = chk.prepare(\"SELECT COUNT(*) AS n FROM audit_log WHERE action = 'kill-commit'\").get().n;",
            "const uncommitted = chk.prepare(\"SELECT COUNT(*) AS n FROM audit_log WHERE action = 'kill-uncommitted'\").get().n;",
            "chk.close();",
            "console.log(JSON.stringify({",
            "  fences, w1, w2, readerCount: readers.length, pubCount,",
            "  phase1Seen, phase2Seen, committed, uncommitted, integrityOk: integrity.ok",
            "}));",
        ]),
        encoding="utf-8",
    )

    res = _run_node_file(driver)
    assert res["fences"] == [1, 2, 3, 4, 5, 6]
    assert res["w1"]["published"] + res["w2"]["published"] == 25
    assert res["w1"]["replayed"] + res["w2"]["replayed"] == 25
    assert res["pubCount"] == 25
    assert res["readerCount"] == 5
    assert res["phase1Seen"] == 10
    assert res["phase2Seen"] == 10
    assert res["committed"] == 10
    assert res["uncommitted"] == 0
    assert res["integrityOk"] is True


# ── M2: Large-sample cross-carrier reconciliation (P1-4, P1-13, §4.3) ──

def test_m2_large_sample_cross_carrier_reconciliation_and_full_8_bundle(tmp_path: Path):
    big_xlsx = tmp_path / "large_ibom_47.xlsx"
    _build_large_ibom_sample(big_xlsx, overdue_count=24, fresh_pending_count=12, complete_count=6)
    rt = tmp_path / "rt"
    rt.mkdir()
    _run_cli(["init", "--runtime-root", str(rt)])

    _, run_out, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "LARGE-DEMO", "--business-date", "2026-12-07",
        "--input-file", str(big_xlsx),
    ])
    data = run_out["data"]
    assert data["sourceSystem"] == "ibom"
    assert data["allowDegraded"] is False
    assert data["degraded"] is False
    assert data["dashboardBytes"] <= 409_600
    m = data["metrics"]
    assert m["totalFlows"] == 42
    assert m["totalParts"] == 42
    assert m["totalComplete"] == 6
    assert m["totalPending"] == 36
    assert m["overdueCount"] == 24  # Strictly distinct from totalPending (36)
    assert str(m["totalRate"]) == "57.1"
    assert m["countersignRate"] is not None

    out_dir = Path(data["outputDir"])
    for fname in (
        "external.svg", "sections.svg", "approval.svg",
        "external.png", "sections.png", "approval.png",
        "3D单签署进展汇总.md", "remind.txt",
        "dashboard.html", "details.xlsx", "report_envelope.json",
    ):
        assert (out_dir / fname).is_file(), f"Missing artifact {fname}"

    # Verify BOTH _rels/.rels and xl/_rels/workbook.xml.rels use strict OPC package relationship namespace
    with zipfile.ZipFile(out_dir / "details.xlsx", "r") as zf:
        root_rels = zf.read("_rels/.rels").decode("utf-8")
        wb_rels = zf.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    assert 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"' in root_rels
    assert 'xmlns="http://schemas.openxmlformats.org/package/2006/relationships"' in wb_rels

    # Carrier 1: dashboard.html
    html = (out_dir / "dashboard.html").read_text(encoding="utf-8")
    assert not re.search(r'https?://', html)
    assert '<div class="n">42</div>' in html
    assert '<div class="n">6</div>' in html
    assert '<div class="n">36</div>' in html
    assert '<div class="n">24</div>' in html
    assert '<div class="n">57.1%</div>' in html
    assert "全量 36" in html
    assert len(re.findall(r'<tr data-area=', html)) == 36

    # Carrier 2: details.xlsx (Summary + FULL unpaginated PendingDetails)
    previews = {p.sheet_name: p for p in read_xlsx_workbook_preview(out_dir / "details.xlsx", max_rows=500)}
    assert "Summary" in previews and "PendingDetails" in previews
    summary_map = {str(r[0]): str(r[1]) for r in previews["Summary"].rows[1:] if len(r) >= 2}
    assert summary_map["总流程单"] == "42"
    assert summary_map["零件总数"] == "42"
    assert summary_map["已完成单"] == "6"
    assert summary_map["待签单数"] == "36"
    assert summary_map["逾期单数"] == "24"
    assert summary_map["总完成率(%)"] == str(m["totalRate"])
    assert summary_map["会签完成率(%)"] == str(m["countersignRate"])
    detail_rows = previews["PendingDetails"].rows[1:]
    assert len(detail_rows) == 36
    assert {str(r[0]) for r in detail_rows} == {f"20261120{i:04d}" for i in range(1, 37)}

    # Carrier 3 & 4: Mail & Feishu collab drafts
    for channel, recip in (("mail", "vse-lead@example.local"), ("feishu", "VSE大样本群")):
        _, draft, _ = _run_cli([
            "collab", "draft", "--runtime-root", str(rt),
            "--channel", channel, "--snapshot-id", data["snapshotId"],
            "--recipients", recip,
        ])
        payload = draft["data"]["payload"]
        body = payload["bodyText"] if channel == "mail" else payload["markdownText"]
        assert "总单 42（零件 42）" in body
        assert "已完成 6" in body
        assert "待签 36" in body
        assert "逾期 24" in body
        assert f"{m['totalRate']}%" in body
        assert f"{m['countersignRate']}%" in body

    # P1-13: Missing rich PNG without --allow-degraded fails closed; explicit --allow-degraded marks degraded=True
    rt_deg = tmp_path / "rt_deg"
    rt_deg.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_deg)])
    rc_deg_fail, err_deg_fail, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt_deg),
        "--project", "LARGE-DEMO", "--business-date", "2026-12-07",
        "--input-file", str(big_xlsx),
    ], check=False, with_pillow=False)
    assert rc_deg_fail == 1
    assert err_deg_fail["code"] in {"E_CORE_RICH_PNG_UNAVAILABLE", "E_INCOMPLETE_BUNDLE"}

    _, deg_ok, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt_deg),
        "--project", "LARGE-DEMO", "--business-date", "2026-12-07",
        "--input-file", str(big_xlsx), "--allow-degraded", "--no-rich-png",
    ], with_pillow=False)
    assert deg_ok["data"]["degraded"] is True
    with sqlite3.connect(str(rt_deg / "data" / "vse_state.sqlite")) as conn:
        deg_flag = conn.execute("SELECT degraded FROM snapshots WHERE id = ?", (deg_ok["data"]["snapshotId"],)).fetchone()[0]
    assert deg_flag == 1


# ── M2: 48-col/cross-source gates, P1-1 reconcile, P1-3 idempotency conflict & auto-baseline SHA ──

def test_m2_gates_two_phase_publish_idempotency_conflict_and_baseline_sha(tmp_path: Path):
    samples = tmp_path / "samples"
    _write_p0_synthetic_samples(samples)
    rt = tmp_path / "rt"
    rt.mkdir()
    _run_cli(["init", "--runtime-root", str(rt)])

    rc48, err48, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(samples / "sample_merged_48.xlsx"),
    ], check=False)
    assert rc48 == 1 and err48["code"] == "E_MERGED_SUMMARY"

    rc_cs, err_cs, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(samples / "sample_ibom_47.xlsx"),
        "--baseline-file", str(samples / "sample_tdc_47.xlsx"),
        "--baseline-date", "2026-12-06",
    ], check=False)
    assert rc_cs == 1 and err_cs["code"] == "E_CROSS_SOURCE_BASELINE"

    _, day1, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-06",
        "--input-file", str(samples / "sample_ibom_47_prev.xlsx"),
        "--idempotency-key", "fixed-key-day1",
    ])
    out_parent = rt / "data" / "outputs"
    dirs_after_day1 = sorted(p.name for p in out_parent.iterdir())
    assert len(dirs_after_day1) == 1

    _, replay1, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-06",
        "--input-file", str(samples / "sample_ibom_47_prev.xlsx"),
        "--idempotency-key", "fixed-key-day1",
    ])
    assert replay1["data"]["replay"] is True
    assert sorted(p.name for p in out_parent.iterdir()) == dirs_after_day1

    rc_conf, err_conf, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-06",
        "--input-file", str(samples / "sample_ibom_47.xlsx"),
        "--idempotency-key", "fixed-key-day1",
    ], check=False)
    assert rc_conf == 1 and err_conf["code"] == "E_IDEMPOTENCY_CONFLICT"
    assert sorted(p.name for p in out_parent.iterdir()) == dirs_after_day1

    # P1-1, Carbon R4-P1-1 & Astra R6 P0-2: Owned interrupted stage is cleaned; unowned stage & OTHER project's live stage stay UNTOUCHED!
    orphan_stage = out_parent / ".stage-interrupted-test"
    orphan_stage.mkdir()
    (orphan_stage / ".vse_snapshot_owner.json").write_text(json.dumps({"snapshotId": "snap_orphan"}), encoding="utf-8")
    (orphan_stage / "partial.txt").write_text("partial", encoding="utf-8")
    foreign_stage = out_parent / ".stage-foreign-unowned"
    foreign_stage.mkdir()
    (foreign_stage / "keep.txt").write_text("unowned", encoding="utf-8")
    other_live_stage = out_parent / ".stage-other-live-proj"
    other_live_stage.mkdir()
    (other_live_stage / ".vse_snapshot_owner.json").write_text(json.dumps({"snapshotId": "snap_other_live"}), encoding="utf-8")
    (other_live_stage / "alive.txt").write_text("alive", encoding="utf-8")
    with closing(sqlite3.connect(str(rt / "data" / "vse_state.sqlite"))) as conn:
        conn.execute(
            """INSERT INTO snapshots(
                 id, source_system, project, business_date, input_sha256,
                 source_file_name, row_count, summary_json, artifacts_json,
                 output_dir, stage_dir, idempotency_key, request_fingerprint, degraded,
                 lease_name, lease_owner, lease_fence, status, created_at
               ) VALUES ('snap_orphan', 'ibom', 'DEMO-A', '2026-12-05', '00', 'x.xlsx',
                         0, '{}', '[]', ?, '.stage-interrupted-test', 'k_orphan', 'fp', 0,
                         'sign-daily:ibom:DEMO-A', 'dead-owner', 0, 'publishing', '2026-12-05T00:00:00Z')""",
            (str(out_parent / "never_promoted"),),
        )
        conn.execute(
            """INSERT INTO snapshots(
                 id, source_system, project, business_date, input_sha256,
                 source_file_name, row_count, summary_json, artifacts_json,
                 output_dir, stage_dir, idempotency_key, request_fingerprint, degraded,
                 lease_name, lease_owner, lease_fence, status, created_at
               ) VALUES ('snap_foreign', 'ibom', 'DEMO-A', '2026-12-05', '00', 'x.xlsx',
                         0, '{}', '[]', ?, '.stage-foreign-unowned', 'k_foreign', 'fp_f', 0,
                         'sign-daily:ibom:DEMO-A', 'dead-owner', 0, 'publishing', '2026-12-05T00:00:00Z')""",
            (str(out_parent / "never_promoted_f"),),
        )
        conn.execute(
            """INSERT INTO sync_leases(name, owner, fence, acquired_at, expires_at)
               VALUES ('sign-daily:ibom:OTHER-PROJ', 'live-other', 1, '2026-12-07T00:00:00Z', 9999999999999)"""
        )
        conn.execute(
            """INSERT INTO snapshots(
                 id, source_system, project, business_date, input_sha256,
                 source_file_name, row_count, summary_json, artifacts_json,
                 output_dir, stage_dir, idempotency_key, request_fingerprint, degraded,
                 lease_name, lease_owner, lease_fence, status, created_at
               ) VALUES ('snap_other_live', 'ibom', 'OTHER-PROJ', '2026-12-07', '11', 'y.xlsx',
                         0, '{}', '[]', ?, '.stage-other-live-proj', 'k_other', 'fp2', 0,
                         'sign-daily:ibom:OTHER-PROJ', 'live-other', 1, 'publishing', '2026-12-07T00:00:00Z')""",
            (str(out_parent / "other_target"),),
        )
        conn.commit()

    _, day2, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(samples / "sample_ibom_47.xlsx"),
        "--auto-baseline",
    ])
    assert day2["data"]["baselineDate"] == "2026-12-06"
    assert not orphan_stage.exists()
    assert foreign_stage.is_dir() and (foreign_stage / "keep.txt").read_text(encoding="utf-8") == "unowned"
    assert other_live_stage.is_dir()  # Cross-project live stage MUST NOT be touched!
    with closing(sqlite3.connect(str(rt / "data" / "vse_state.sqlite"))) as conn:
        st_orphan = conn.execute("SELECT status FROM snapshots WHERE id = 'snap_orphan'").fetchone()[0]
        st_other = conn.execute("SELECT status FROM snapshots WHERE id = 'snap_other_live'").fetchone()[0]
    assert st_orphan == "failed"
    assert st_other == "publishing"

    # Carbon R4-P1-3: sign-daily inspect injects authoritative DB settings & produces IDENTICAL reviewDigest to sign-daily run
    _, insp, _ = _run_cli([
        "sign-daily", "inspect", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(samples / "sample_ibom_47.xlsx"),
        "--baseline-file", str(samples / "sample_ibom_47_prev.xlsx"),
        "--baseline-date", "2026-12-06",
    ])
    assert insp["ok"] is True
    assert insp["data"]["envelope"]["status"] == "ok"
    insp_data = insp["data"]["envelope"]["data"]
    assert insp_data["settingsSource"] == "external_config"
    assert insp_data["rosterMode"] == "replace"
    day2_env = json.loads((Path(day2["data"]["outputDir"]) / "report_envelope.json").read_text(encoding="utf-8"))
    assert insp_data["reviewDigest"] == day2_env["data"]["provenance"]["reviewDigest"]

    # P1-3: Tampering archived baseline source_input.xlsx triggers E_BASELINE_INTEGRITY
    day1_archived = Path(day1["data"]["outputDir"]) / "source_input.xlsx"
    day1_archived.write_bytes(day1_archived.read_bytes() + b"TAMPER")
    rc_tamper, err_tamper, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(samples / "sample_ibom_47.xlsx"),
        "--auto-baseline", "--idempotency-key", "day2-after-tamper",
    ], check=False)
    assert rc_tamper == 1 and err_tamper["code"] == "E_BASELINE_INTEGRITY"


# ── M2: Roster 784-row XLSX 50-row edit, BOM CSV formula guard, P1-10/11/12 ──

def test_m2_roster_784_xlsx_50row_edit_bom_csv_formula_guard_and_cas_rules(tmp_path: Path):
    rt = tmp_path / "rt"
    rt.mkdir()
    _run_cli(["init", "--runtime-root", str(rt)])

    _, exp_xlsx, _ = _run_cli(["roster", "export", "--runtime-root", str(rt), "--format", "xlsx"])
    xlsx_path = Path(exp_xlsx["data"]["file"]["path"])
    assert xlsx_path.read_bytes()[:4] == ZIP_HEAD
    sheets = {p.sheet_name: p.rows for p in read_xlsx_workbook_preview(xlsx_path, max_rows=2000)}
    assert "Roster" in sheets and "_vse_meta" in sheets
    orig_rows = [list(r) for r in sheets["Roster"][1:]]
    assert len(orig_rows) == 784

    edited_rows = [list(r) for r in orig_rows[10:]]
    for i in range(30):
        edited_rows[i][1] = "新编辑测试科"
    for j in range(1, 11):
        edited_rows.append([f"新增成员{j:02d}", "车身科", f"班组{j}", "主责"])

    edited_xlsx = tmp_path / "roster_50_edits.xlsx"
    build_driver = tmp_path / "make_edited_xlsx.mjs"
    build_driver.write_text(
        "\n".join([
            "import { writeFileSync } from 'node:fs';",
            f"import {{ buildPlainXlsx }} from {json.dumps((RUNTIME_DIR / 'io_safe.mjs').as_uri())};",
            f"const rows = {json.dumps([sheets['Roster'][0], *edited_rows], ensure_ascii=False)};",
            f"const meta = {json.dumps([list(r) for r in sheets['_vse_meta']], ensure_ascii=False)};",
            f"writeFileSync({json.dumps(str(edited_xlsx))}, buildPlainXlsx([{{ name: 'Roster', rows }}, {{ name: '_vse_meta', rows: meta }}]));",
            "console.log(JSON.stringify({ ok: true }));",
        ]),
        encoding="utf-8",
    )
    _run_node_file(build_driver)

    _, diff_res, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt), "--input", str(edited_xlsx)])
    d = diff_res["data"]
    assert d["baseRevision"] == 1
    assert d["diff"]["addedCount"] == 10
    assert d["diff"]["updatedCount"] == 30
    assert d["diff"]["removedCount"] == 10
    assert d["previewToken"]

    rc_dis, err_dis, _ = _run_cli([
        "roster", "commit", "--runtime-root", str(rt),
        "--input", str(edited_xlsx), "--base-revision", "99",
        "--preview-token", d["previewToken"],
    ], check=False)
    assert rc_dis == 1 and err_dis["code"] == "E_CAS_CONFLICT"

    rc_np, err_np, _ = _run_cli([
        "roster", "commit", "--runtime-root", str(rt),
        "--input", str(edited_xlsx), "--base-revision", "1",
    ], check=False)
    assert rc_np == 1 and err_np["code"] == "E_PREVIEW_TOKEN_REQUIRED"

    _, cmt, _ = _run_cli([
        "roster", "commit", "--runtime-root", str(rt),
        "--input", str(edited_xlsx), "--base-revision", "1",
        "--preview-token", d["previewToken"], "--note", "50-row-xlsx-edit",
    ])
    assert cmt["data"]["revision"] == 2
    assert cmt["data"]["rowCount"] == 784

    rc_st, err_st, _ = _run_cli([
        "roster", "commit", "--runtime-root", str(rt),
        "--input", str(edited_xlsx), "--base-revision", "1",
        "--preview-token", d["previewToken"],
    ], check=False)
    assert rc_st == 1 and err_st["code"] == "E_CAS_CONFLICT"

    _, rb, _ = _run_cli([
        "roster", "rollback", "--runtime-root", str(rt),
        "--target-revision", "1", "--base-revision", "2",
    ])
    assert rb["data"]["revision"] == 3

    # BOM CSV reversible Excel formula guard + quotes/commas/newlines
    _, exp_csv, _ = _run_cli(["roster", "export", "--runtime-root", str(rt), "--format", "csv"])
    csv_path = Path(exp_csv["data"]["file"]["path"])
    csv_bytes = csv_path.read_bytes()
    assert csv_bytes.startswith(b"\xef\xbb\xbf")
    formula_csv = tmp_path / "roster_formula_csv.csv"
    formula_text = csv_bytes.decode("utf-8-sig") + '"公式测试人","车身科","=SUM(1,2)","+安全, ""A""\n值班"\r\n'
    formula_csv.write_bytes(b"\xef\xbb\xbf" + formula_text.encode("utf-8"))
    _, diff_csv, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt), "--input", str(formula_csv), "--base-revision", "3"])
    _, cmt_csv, _ = _run_cli([
        "roster", "commit", "--runtime-root", str(rt),
        "--input", str(formula_csv), "--base-revision", "3",
        "--preview-token", diff_csv["data"]["previewToken"],
    ])
    assert cmt_csv["data"]["revision"] == 4
    _, exp_csv2, _ = _run_cli(["roster", "export", "--runtime-root", str(rt), "--format", "csv"])
    csv2_text = Path(exp_csv2["data"]["file"]["path"]).read_bytes().decode("utf-8-sig")
    assert "'=SUM(1,2)" in csv2_text
    _, diff_rt, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt), "--input", exp_csv2["data"]["file"]["path"]])
    assert diff_rt["data"]["diff"]["hasChanges"] is False

    # P1-10: Normalized duplicate name rejected by authoritative aipro_settings
    dup_csv = tmp_path / "dup_norm.csv"
    dup_csv.write_bytes(b"\xef\xbb\xbf" + "姓名,科室,班组,职责\r\n演示甲,车身科,,\r\n演 示 甲,底盘科,,\r\n".encode("utf-8"))
    rc_dup, err_dup, _ = _run_cli([
        "roster", "diff", "--runtime-root", str(rt), "--input", str(dup_csv), "--base-revision", "4",
    ], check=False)
    assert rc_dup == 1 and err_dup["code"] == "E_ROSTER_INVALID"

    # P1-10: Empty roster requires --allow-empty AND emits mode='replace'
    empty_csv = tmp_path / "empty_roster.csv"
    empty_csv.write_bytes(b"\xef\xbb\xbf" + "姓名,科室,班组,职责\r\n".encode("utf-8"))
    _, diff_empty, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt), "--input", str(empty_csv), "--base-revision", "4"])
    rc_emp, err_emp, _ = _run_cli([
        "roster", "commit", "--runtime-root", str(rt), "--input", str(empty_csv),
        "--base-revision", "4", "--preview-token", diff_empty["data"]["previewToken"],
    ], check=False)
    assert rc_emp == 1 and err_emp["code"] == "E_EMPTY_ROSTER_CONFIRM_REQUIRED"

    _, cmt_empty, _ = _run_cli([
        "roster", "commit", "--runtime-root", str(rt), "--input", str(empty_csv),
        "--base-revision", "4", "--preview-token", diff_empty["data"]["previewToken"], "--allow-empty",
    ])
    assert cmt_empty["data"]["rowCount"] == 0
    cfg_check = tmp_path / "check_empty_cfg.mjs"
    cfg_check.write_text(
        "\n".join([
            f"import {{ openStateDb }} from {json.dumps((RUNTIME_DIR / 'db.mjs').as_uri())};",
            f"import {{ buildExternalConfigPayloadFromDb }} from {json.dumps((RUNTIME_DIR / 'roster_cas.mjs').as_uri())};",
            f"const db = openStateDb({json.dumps(str(rt / 'data' / 'vse_state.sqlite'))});",
            "const payload = buildExternalConfigPayloadFromDb(db);",
            "db.close();",
            "console.log(JSON.stringify(payload));",
        ]),
        encoding="utf-8",
    )
    cfg_payload = _run_node_file(cfg_check)
    assert cfg_payload["roster"]["mode"] == "replace"
    assert cfg_payload["roster"]["rows"] == []

    # 5) P1-12: XLSX formula rejected, missing Roster sheet rejected, sparse blank row rejected, bad --base-revision rejected, duplicate name un-echoed
    formula_xlsx = tmp_path / "with_formula.xlsx"
    with zipfile.ZipFile(xlsx_path, "r") as zin, zipfile.ZipFile(formula_xlsx, "w") as zout:
        for item in zin.infolist():
            raw = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                xml_txt = raw.decode("utf-8").replace(
                    "</row></sheetData>",
                    '</row><row r="999"><c r="A999"><f>1+1</f><v>2</v></c>'
                    '<c r="B999" t="inlineStr"><is><t>车身科</t></is></c></row></sheetData>',
                )
                raw = xml_txt.encode("utf-8")
            zout.writestr(item, raw)
    rc_fm, err_fm, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt), "--input", str(formula_xlsx)], check=False)
    assert rc_fm == 1 and err_fm["code"] == "E_ROSTER_FORMULA_FORBIDDEN"

    # Missing Roster sheet rejected with E_ROSTER_MISSING_SHEET
    wrong_sheet_xlsx = tmp_path / "wrong_sheet.xlsx"
    ws_driver = tmp_path / "make_wrong_sheet.mjs"
    ws_driver.write_text(
        "\n".join([
            "import { writeFileSync } from 'node:fs';",
            f"import {{ buildPlainXlsx }} from {json.dumps((RUNTIME_DIR / 'io_safe.mjs').as_uri())};",
            f"writeFileSync({json.dumps(str(wrong_sheet_xlsx))}, buildPlainXlsx([{{ name: 'NotRoster', rows: [['姓名', '科室'], ['甲', '车身科']] }}]));",
            "console.log(JSON.stringify({ ok: true }));",
        ]),
        encoding="utf-8",
    )
    _run_node_file(ws_driver)
    rc_ms, err_ms, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt), "--input", str(wrong_sheet_xlsx)], check=False)
    assert rc_ms == 1 and err_ms["code"] == "E_ROSTER_MISSING_SHEET"

    # Sparse blank row (row 1, 2, 4 with row 3 omitted from XML) rejected with E_ROSTER_BLANK_ROW
    sparse_xlsx = tmp_path / "sparse_blank.xlsx"
    with zipfile.ZipFile(xlsx_path, "r") as zin, zipfile.ZipFile(sparse_xlsx, "w") as zout:
        for item in zin.infolist():
            raw = zin.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                raw = (
                    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                    '<row r="1"><c r="A1" t="inlineStr"><is><t>姓名</t></is></c><c r="B1" t="inlineStr"><is><t>科室</t></is></c></row>'
                    '<row r="2"><c r="A2" t="inlineStr"><is><t>甲</t></is></c><c r="B2" t="inlineStr"><is><t>车身科</t></is></c></row>'
                    '<row r="4"><c r="A4" t="inlineStr"><is><t>乙</t></is></c><c r="B4" t="inlineStr"><is><t>底盘科</t></is></c></row>'
                    '</sheetData></worksheet>'
                ).encode("utf-8")
            zout.writestr(item, raw)
    rc_sp, err_sp, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt), "--input", str(sparse_xlsx)], check=False)
    assert rc_sp == 1 and err_sp["code"] == "E_ROSTER_BLANK_ROW"

    # Non-integer / missing-value --base-revision rejected (never coerced to NaN or 1)
    rc_nan, err_nan, _ = _run_cli(
        ["roster", "diff", "--runtime-root", str(rt), "--input", str(edited_xlsx), "--base-revision", "notanumber"],
        check=False,
    )
    assert rc_nan == 1 and err_nan["code"] == "E_CAS_CONFLICT"
    rc_bool_rev, err_bool_rev, _ = _run_cli(
        ["roster", "rollback", "--runtime-root", str(rt), "--target-revision", "--base-revision", "5"],
        check=False,
    )
    assert rc_bool_rev == 1 and err_bool_rev["code"] == "E_CAS_CONFLICT"

    # P1-9: Duplicate roster name error must NOT leak employee name text
    dup_exact = tmp_path / "dup_exact.csv"
    dup_exact.write_bytes(b"\xef\xbb\xbf" + "姓名,科室,班组,职责\r\n隐秘测试员,车身科,,\r\n隐秘测试员,底盘科,,\r\n".encode("utf-8"))
    rc_de, err_de, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt), "--input", str(dup_exact), "--base-revision", "5"], check=False)
    assert rc_de == 1 and err_de["code"] == "E_ROSTER_INVALID"
    assert "隐秘测试员" not in json.dumps(err_de, ensure_ascii=False)


# ── M3: Breaker (P1-6), PowerShell literal automation (P0-3), one-shot collab (P1-8) & redaction (P1-9) ──

def test_m3_auth_breaker_ps_literal_automation_and_oneshot_collab_redaction(tmp_path: Path):
    samples = tmp_path / "samples"
    _write_p0_synthetic_samples(samples)
    rt = tmp_path / "rt"
    rt.mkdir()
    _run_cli(["init", "--runtime-root", str(rt)])

    rc_site, err_site, _ = _run_cli(["breaker", "status", "--runtime-root", str(rt), "--site", "unknown_site"], check=False)
    assert rc_site == 1 and err_site["code"] == "E_INVALID_SITE"

    bad_cfg = tmp_path / "bad_cfg.json"
    bad_cfg.write_text(json.dumps({"authMode": "password", "steps": ["cookie-login", {"token": "abc"}]}), encoding="utf-8")
    rc_cfg, err_cfg, _ = _run_cli(["breaker", "check-config", "--runtime-root", str(rt), "--config-file", str(bad_cfg)], check=False)
    assert rc_cfg == 1 and err_cfg["code"] == "E_UNSAFE_CREDENTIAL_MODE"

    _, trip, _ = _run_cli(["breaker", "probe", "--runtime-root", str(rt), "--site", "ibom", "--http-status", "401"])
    assert trip["data"]["state"] == "needs_reauth"
    assert trip["data"]["passwordSubmissions"] == 0
    rc_blk, err_blk, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(samples / "sample_ibom_47.xlsx"),
    ], check=False)
    assert rc_blk == 1 and err_blk["code"] == "E_AUTH_EXPIRED"

    rc_wu, err_wu, _ = _run_cli(["breaker", "unlock", "--runtime-root", str(rt), "--site", "ibom", "--http-status", "200"], check=False)
    assert rc_wu == 1 and err_wu["code"] == "E_UNLOCK_EVIDENCE_REQUIRED"
    _, unlk, _ = _run_cli([
        "breaker", "unlock", "--runtime-root", str(rt), "--site", "ibom",
        "--http-status", "200", "--manual-relogin-confirmed", "--probe-id", "relogin-probe-01",
    ])
    assert unlk["data"]["state"] == "ok"

    # P0-3: PowerShell single-quoted literal with spaces & apostrophes verified by real PowerShell parser
    weird_root = r"D:\Team's VSE\runtime root"
    _, spec, _ = _run_cli([
        "automation", "render-spec",
        "--runtime-root", weird_root,
        "--node-exe", r"E:\IDC AI PRO\IDC AI PRO\resources\bin\node.exe",
        "--args-json", '["health"]',
    ])
    cmd = spec["data"]["target"]["command"]
    assert spec["data"]["target"]["kind"] == "script"
    assert spec["data"]["target"]["summarizeWithAi"] is False
    assert '"' not in cmd
    assert "D:\\Team''s VSE\\runtime root" in cmd

    ps_check_cmd = "& { param([Parameter(ValueFromRemainingArguments=$true)]$a) $a | ConvertTo-Json -Compress } " + cmd[2:]
    ps_res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", ps_check_cmd],
        capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert ps_res.returncode == 0, ps_res.stderr
    ps_argv = json.loads(ps_res.stdout.strip())
    assert ps_argv[0] == r"E:\IDC AI PRO\IDC AI PRO\resources\bin\node.exe"
    assert ps_argv[1] == "--no-warnings"
    assert ps_argv[2].endswith(r"Team's VSE\runtime root\runtime\vse_cli.mjs")
    assert ps_argv[3] == "--runtime-root"
    assert ps_argv[4] == weird_root
    assert ps_argv[5] == "health"

    rc_env, err_env, _ = _run_cli(["automation", "render-spec", "--runtime-root", r"$env:TEMP\rt", "--args-json", '["health"]'], check=False)
    assert rc_env == 1 and err_env["code"] == "E_UNEXPANDED_PATH"
    rc_ws, err_ws, _ = _run_cli(["automation", "render-spec", "--runtime-root", r"D:\vse", "--subcommand", "health --extra"], check=False)
    assert rc_ws == 1 and err_ws["code"] == "E_UNSAFE_ARGUMENT"
    # Astra R4 P0-3: Unicode smart apostrophe and --flag=relative_path rejected
    rc_curly, err_curly, _ = _run_cli(
        ["automation", "render-spec", "--runtime-root", "D:\\Team\u2019s\\rt", "--args-json", '["health"]'],
        check=False,
    )
    assert rc_curly == 1 and err_curly["code"] == "E_UNSAFE_ARGUMENT"
    rc_eqrel, err_eqrel, _ = _run_cli(
        [
            "automation", "render-spec", "--runtime-root", r"D:\vse",
            "--args-json", json.dumps(["sign-daily", "run", r"--input-file=rel\a.xlsx"]),
        ],
        check=False,
    )
    assert rc_eqrel == 1 and err_eqrel["code"] == "E_UNEXPANDED_PATH"
    # Astra R4 P1-6: Passing --site tdc for an iBOM workbook fails E_SITE_MISMATCH
    rc_sm, err_sm, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt), "--site", "tdc",
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(samples / "sample_ibom_47.xlsx"),
    ], check=False)
    assert rc_sm == 1 and err_sm["code"] == "E_SITE_MISMATCH"
    # Astra R4 P1-9: Unknown positional arg is NEVER echoed back in error JSON command field
    rc_unk, err_unk, _ = _run_cli(["SYNTH_SECRET_998877"], check=False)
    assert rc_unk == 1 and err_unk["code"] == "E_UNKNOWN_COMMAND" and err_unk["command"] == "unknown"
    assert "SYNTH_SECRET_998877" not in json.dumps(err_unk)

    _, snap, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(samples / "sample_ibom_47.xlsx"),
    ])
    snap_id = snap["data"]["snapshotId"]

    secret_marker = "SYNTH_SECRET_998877"
    rc_sec, err_sec, stderr_sec = _run_cli([
        "collab", "draft", "--runtime-root", str(rt), "--channel", "feishu",
        "--snapshot-id", snap_id, "--recipients", f"Bearer {secret_marker}",
    ], check=False)
    assert rc_sec == 1 and err_sec["code"] == "E_SENSITIVE_INPUT"
    assert secret_marker not in json.dumps(err_sec)
    assert secret_marker not in stderr_sec

    _, draft, _ = _run_cli([
        "collab", "draft", "--runtime-root", str(rt), "--channel", "feishu",
        "--snapshot-id", snap_id, "--recipients", "VSE评审群",
    ])
    draft_id = draft["data"]["draftId"]
    digest = draft["data"]["confirmationDigest"]

    rc_bad_d, err_bad_d, _ = _run_cli([
        "collab", "confirm", "--runtime-root", str(rt), "--draft-id", draft_id,
        "--digest", "0" * 64, "--human-confirmed", "--confirmed-by", f"actor_{secret_marker}",
    ], check=False)
    assert rc_bad_d == 1 and err_bad_d["code"] == "E_CONFIRM_DIGEST_MISMATCH"
    db_bytes = (rt / "data" / "vse_state.sqlite").read_bytes()
    assert secret_marker.encode("utf-8") not in db_bytes
    with sqlite3.connect(str(rt / "data" / "vse_state.sqlite")) as conn:
        rej_cnt = conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'collab.confirm_rejected'").fetchone()[0]
    assert rej_cnt >= 1

    # P1-8: Tampering payload_json directly in SQLite invalidates original confirmationDigest
    _, draft_tamper, _ = _run_cli([
        "collab", "draft", "--runtime-root", str(rt), "--channel", "mail",
        "--snapshot-id", snap_id, "--recipients", "lead@example.local",
    ])
    t_id = draft_tamper["data"]["draftId"]
    t_digest = draft_tamper["data"]["confirmationDigest"]
    with closing(sqlite3.connect(str(rt / "data" / "vse_state.sqlite"))) as conn:
        conn.execute("UPDATE collab_drafts SET payload_json = '{\"tampered\":true}' WHERE draft_id = ?", (t_id,))
        conn.commit()
    rc_tamper_c, err_tamper_c, _ = _run_cli([
        "collab", "confirm", "--runtime-root", str(rt), "--draft-id", t_id,
        "--digest", t_digest, "--human-confirmed", "--confirmed-by", "lead_reviewer",
    ], check=False)
    assert rc_tamper_c == 1 and err_tamper_c["code"] == "E_CONFIRM_DIGEST_MISMATCH"

    _, ok_c, _ = _run_cli([
        "collab", "confirm", "--runtime-root", str(rt), "--draft-id", draft_id,
        "--digest", digest, "--human-confirmed", "--confirmed-by", "lead_reviewer",
    ])
    assert ok_c["data"]["status"] == "confirmed_ready"
    rc_dup_c, err_dup_c, _ = _run_cli([
        "collab", "confirm", "--runtime-root", str(rt), "--draft-id", draft_id,
        "--digest", digest, "--human-confirmed", "--confirmed-by", "lead_reviewer",
    ], check=False)
    assert rc_dup_c == 1 and err_dup_c["code"] == "E_DRAFT_ALREADY_FINALIZED"


# ── M4: B-1' read-only bridge isolation + plain/v1/mixed/corrupt fixtures (P1-7) ──

def test_m4_bridge_probe_static_isolation_and_runtime_fixtures(tmp_path: Path):
    src = (RUNTIME_DIR / "session_bridge.mjs").read_text(encoding="utf-8")
    for forbidden in ("writeFile", "appendFile", "unlinkSync", "fetch(", "http.request", "https.request", "User Data", "Chrome"):
        assert forbidden not in src, f"Forbidden symbol in session_bridge.mjs: {forbidden}"

    plain_dir = tmp_path / "plain_ecm"
    v1_dir = tmp_path / "v1_ecm"
    mixed_dir = tmp_path / "mixed_ecm"
    bad_dir = tmp_path / "bad_ecm"
    conn_dir = tmp_path / "empty_conn"
    for d in (plain_dir, v1_dir, mixed_dir, bad_dir, conn_dir):
        d.mkdir()

    tok_val = "tok_secret_never_print_445566"
    plain_f = plain_dir / "site.enc"
    plain_f.write_text(json.dumps({"accessToken": tok_val, "expiresAt": 9999999999}), encoding="utf-8")
    sha_before = hashlib.sha256(plain_f.read_bytes()).hexdigest()
    mtime_before = plain_f.stat().st_mtime_ns

    v1_f = v1_dir / "enc.enc"
    v1_f.write_text("v1:ciphertext_payload_block", encoding="utf-8")
    shutil.copyfile(plain_f, mixed_dir / "ok.enc")
    shutil.copyfile(v1_f, mixed_dir / "enc.enc")
    (bad_dir / "corrupt.json").write_text("{bad-json", encoding="utf-8")

    rc_deny, err_deny, _ = _run_cli(["bridge-probe", "--ecm-dir", str(plain_dir)], check=False, allow_custom_bridge=False)
    assert rc_deny == 1 and err_deny["code"] == "E_UNSAFE_BRIDGE_ROOT"

    _, p_ok, p_err = _run_cli(
        ["bridge-probe", "--ecm-dir", str(plain_dir), "--connectors-dir", str(conn_dir)],
        allow_custom_bridge=True,
    )
    assert p_ok["data"]["bridgeReady"] is True
    assert p_ok["data"]["recommendedMode"] == "B-1-prime"
    assert p_ok["data"]["tokenValuesExposed"] == 0
    assert tok_val not in json.dumps(p_ok) and tok_val not in p_err
    assert hashlib.sha256(plain_f.read_bytes()).hexdigest() == sha_before
    assert plain_f.stat().st_mtime_ns == mtime_before

    _, p_v1, _ = _run_cli(
        ["bridge-probe", "--ecm-dir", str(v1_dir), "--connectors-dir", str(conn_dir)],
        allow_custom_bridge=True,
    )
    assert p_v1["data"]["bridgeReady"] is False
    assert p_v1["data"]["recommendedMode"] == "B-2"
    assert p_v1["data"]["blockingCode"] == "E_TOKEN_ENCRYPTED_UNREADABLE"

    _, p_mix, _ = _run_cli(
        ["bridge-probe", "--ecm-dir", str(mixed_dir), "--connectors-dir", str(conn_dir)],
        allow_custom_bridge=True,
    )
    assert p_mix["data"]["bridgeReady"] is False
    assert p_mix["data"]["recommendedMode"] == "B-2"
    assert p_mix["data"]["ecmTokens"]["encryptedV1"] == 1

    # Corrupt JSON -> rejected, blocked
    _, p_bad, _ = _run_cli(
        ["bridge-probe", "--ecm-dir", str(bad_dir), "--connectors-dir", str(conn_dir)],
        allow_custom_bridge=True,
    )
    assert p_bad["data"]["bridgeReady"] is False
    assert p_bad["data"]["ecmTokens"]["rejected"] == 1

    # Astra R4 P1-7: Mixed valid + valid-JSON-without-accessToken MUST reject & block bridgeReady; default roots match Phase 0
    shape_mix = tmp_path / "shape_mix_ecm"
    shape_mix.mkdir()
    shutil.copyfile(plain_f, shape_mix / "good.enc")
    (shape_mix / "empty_obj.json").write_text("{}", encoding="utf-8")
    _, p_smix, _ = _run_cli(
        ["bridge-probe", "--ecm-dir", str(shape_mix), "--connectors-dir", str(conn_dir)],
        allow_custom_bridge=True,
    )
    assert p_smix["data"]["bridgeReady"] is False
    assert p_smix["data"]["recommendedMode"] == "B-2"
    assert p_smix["data"]["ecmTokens"]["rejected"] == 1

    root_chk = tmp_path / "check_bridge_roots.mjs"
    root_chk.write_text(
        "\n".join([
            f"import {{ defaultAiProTokenRoots }} from {json.dumps((RUNTIME_DIR / 'session_bridge.mjs').as_uri())};",
            "console.log(JSON.stringify(defaultAiProTokenRoots()));",
        ]),
        encoding="utf-8",
    )
    roots = _run_node_file(root_chk)
    assert roots["ecmTokens"].replace("\\", "/").endswith("/.idc-ai/agent/ecm-tokens")
    assert roots["connectorsUser"].replace("\\", "/").endswith("/.idc-ai/agent/connectors-user")


# ── P2-1: XLSX generator rejects XML control chars & deduplicates sheet names ──

def test_p2_1_xlsx_generator_xml_control_chars_and_sheet_dedupe(tmp_path: Path):
    out_xlsx = tmp_path / "dedupe.xlsx"
    script = tmp_path / "p2_1_check.mjs"
    script.write_text(
        "\n".join([
            "import { writeFileSync } from 'node:fs';",
            f"import {{ buildPlainXlsx }} from {json.dumps((RUNTIME_DIR / 'io_safe.mjs').as_uri())};",
            "let badCode = '';",
            "try { buildPlainXlsx([{ name: 'S1', rows: [['ok\\x00bad']] }]); } catch (e) { badCode = e.code; }",
            "const buf = buildPlainXlsx([",
            "  { name: 'Summary', rows: [['a', 1]] },",
            "  { name: 'summary', rows: [['b', 2]] },",
            "  { name: 'SUMMARY', rows: [['c', 3]] },",
            "]);",
            f"writeFileSync({json.dumps(str(out_xlsx))}, buf);",
            "console.log(JSON.stringify({ badCode, bytes: buf.length }));",
        ]),
        encoding="utf-8",
    )
    res = _run_node_file(script)
    assert res["badCode"] == "E_XLSX_INVALID_XML"
    previews = read_xlsx_workbook_preview(out_xlsx)
    names = [p.sheet_name for p in previews]
    assert len(names) == 3
    assert len({n.lower() for n in names}) == 3


# ── M5: Non-destructive staging (P0-2), BOTH zips, real WorkPackage protocol (P0-4), standalone smoke ──

def test_m5_packager_nondestructive_both_zips_real_workpackage_and_smoke(tmp_path: Path):
    live_dir = tmp_path / "live_runtime"
    (live_dir / "data").mkdir(parents=True)
    sentinel_db = live_dir / "data" / "vse_state.sqlite"
    sentinel_bytes = SQLITE_HEAD + b"LIVE_STATE_MUST_SURVIVE"
    sentinel_db.write_bytes(sentinel_bytes)
    with pytest.raises(RuntimeError, match="E_TARGET_CONTAINS_STATE"):
        stage_p0_runtime_dir(live_dir, repo=ROOT, sanitized=True)
    assert sentinel_db.read_bytes() == sentinel_bytes

    non_empty = tmp_path / "non_empty"
    non_empty.mkdir()
    keep_file = non_empty / "keep.txt"
    keep_file.write_text("keep", encoding="utf-8")
    with pytest.raises(RuntimeError, match="E_TARGET_NOT_EMPTY"):
        stage_p0_runtime_dir(non_empty, repo=ROOT, sanitized=True)
    assert keep_file.read_text(encoding="utf-8") == "keep"

    for label, is_sanitized in (("prod", False), ("sanitized", True)):
        zip_out = tmp_path / f"vse-aipro-p0-{label}.zip"
        zpath, digest = build_p0_zip(zip_out, repo=ROOT, sanitized=is_sanitized)
        sha_file = zpath.with_suffix(".zip.sha256")
        assert sha_file.is_file()
        assert sha_file.read_text(encoding="utf-8").startswith(digest)

        unpacked = tmp_path / f"unpacked_{label}"
        with zipfile.ZipFile(zpath, "r") as zf:
            zf.extractall(unpacked)

        assert len([p for p in unpacked.rglob("vse_core") if p.is_dir()]) == 1
        assert not (unpacked / "data").exists()
        wp_manifest = json.loads((unpacked / "workpackages" / "vse-sign-daily-p0" / "workpackage.json").read_text(encoding="utf-8"))
        assert len(wp_manifest["inputs"]) >= 6
        assert len(wp_manifest["stages"][0]["outputs"]) == 11
        assert len(wp_manifest["deliverables"]) == 11

        wp_work = tmp_path / f"wp_work_{label}"
        wp_rt = wp_work / "rt"
        shutil.copytree(unpacked, wp_rt)
        cand_dir = wp_work / "candidate"
        cand_dir.mkdir(parents=True)
        req_file = wp_work / "request.json"
        res_file = wp_work / "result.json"
        # Canonical IDC AI Pro host request shape: runId + input.inputValues + inputSnapshots[].role/(snapshotPath|path)
        req_file.write_text(json.dumps({
            "runId": f"host-run-{label}-001",
            "candidateDir": str(cand_dir),
            "inputSnapshots": [
                {"role": "report_file", "snapshotPath": str(wp_rt / "samples" / "sample_ibom_47.xlsx")},
                {"role": "baseline_file", "path": str(wp_rt / "samples" / "sample_ibom_47_prev.xlsx")},
            ],
            "input": {
                "inputValues": {
                    "project": "DEMO-A",
                    "business_date": "2026-12-07",
                    "baseline_date": "2026-12-06",
                },
            },
        }), encoding="utf-8")
        stage_script = wp_rt / "workpackages" / "vse-sign-daily-p0" / "scripts" / "run_p0_stage.mjs"
        # Astra R5 P1-6: Explicit invalid --runtime-root MUST fail closed (exit 70, no split-brain fallback, zero data/ created).
        bogus_rt = wp_work / "bogus_empty_rt"
        bogus_rt.mkdir()
        bogus_proc = subprocess.run(
            [NODE_EXE, "--no-warnings", str(stage_script), "--request", str(req_file), "--result", str(wp_work / "bogus_res.json"), f"--runtime-root={bogus_rt}"],
            cwd=str(wp_work), capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=30,
        )
        assert bogus_proc.returncode == 70 and "E_RUNTIME_ROOT_NOT_FOUND" in bogus_proc.stderr
        assert not (bogus_rt / "data").exists()

        wp_proc = subprocess.run(
            [NODE_EXE, "--no-warnings", str(stage_script), "--request", str(req_file), "--result", str(res_file), f"--runtime-root={wp_rt}"],
            cwd=str(wp_work),
            capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=90,
        )
        assert wp_proc.returncode == 0, f"WP failed ({label}): {wp_proc.stdout}\n{wp_proc.stderr}"
        wp_res = json.loads(res_file.read_text(encoding="utf-8"))
        assert wp_res["summary"]
        assert len(wp_res["artifacts"]) == 11
        for art in wp_res["artifacts"]:
            fpath = cand_dir / art["fileName"]
            assert fpath.is_file()
            raw = fpath.read_bytes()
            assert len(raw) == art["bytes"]
            assert hashlib.sha256(raw).hexdigest() == art["sha256"]

        # Astra R5 P1-5: Tampering persisted output_dir artifact causes WP replay to FAIL CLOSED with E_ARTIFACT_TAMPERED.
        out_dirs = [p for p in (wp_rt / "data" / "outputs").iterdir() if p.is_dir()]
        assert len(out_dirs) == 1
        tampered_dash = out_dirs[0] / "dashboard.html"
        tampered_dash.write_text(tampered_dash.read_text(encoding="utf-8") + "<!-- tampered -->", encoding="utf-8")
        replay_cand = wp_work / "replay_candidate"
        replay_cand.mkdir()
        replay_req = wp_work / "replay_req.json"
        replay_req.write_text(json.dumps({
            "runId": f"host-run-{label}-replay",
            "candidateDir": str(replay_cand),
            "inputSnapshots": [
                {"role": "report_file", "snapshotPath": str(wp_rt / "samples" / "sample_ibom_47.xlsx")},
                {"role": "baseline_file", "path": str(wp_rt / "samples" / "sample_ibom_47_prev.xlsx")},
            ],
            "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-12-07", "baseline_date": "2026-12-06"}},
        }), encoding="utf-8")
        tamper_proc = subprocess.run(
            [NODE_EXE, "--no-warnings", str(stage_script), "--request", str(replay_req), "--result", str(wp_work / "replay_res.json"), "--runtime-root", str(wp_rt)],
            cwd=str(wp_work), capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=60,
        )
        assert tamper_proc.returncode == 70 and "E_ARTIFACT_TAMPERED" in tamper_proc.stderr

        # Astra R5 P2-5 & P2-6: baseline_date without baseline_file -> exit 21 E_BASELINE_PAIR_REQUIRED; C1 control in runId -> exit 21.
        pair_req = wp_work / "pair_req.json"
        pair_req.write_text(json.dumps({
            "runId": "pair-check-001",
            "candidateDir": str(replay_cand),
            "inputSnapshots": [{"role": "report_file", "snapshotPath": str(wp_rt / "samples" / "sample_ibom_47.xlsx")}],
            "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-12-07", "baseline_date": "2026-12-06"}},
        }), encoding="utf-8")
        pair_proc = subprocess.run(
            [NODE_EXE, "--no-warnings", str(stage_script), "--request", str(pair_req), "--result", str(wp_work / "pair_res.json"), "--runtime-root", str(wp_rt)],
            cwd=str(wp_work), capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=30,
        )
        assert pair_proc.returncode == 21 and "E_BASELINE_PAIR_REQUIRED" in pair_proc.stderr

        ctrl_req = wp_work / "ctrl_req.json"
        ctrl_req.write_text(json.dumps({
            "runId": "bad\u0085runid",
            "candidateDir": str(replay_cand),
            "inputSnapshots": [{"role": "report_file", "snapshotPath": str(wp_rt / "samples" / "sample_ibom_47.xlsx")}],
            "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-12-07"}},
        }), encoding="utf-8")
        ctrl_proc = subprocess.run(
            [NODE_EXE, "--no-warnings", str(stage_script), "--request", str(ctrl_req), "--result", str(wp_work / "ctrl_res.json"), "--runtime-root", str(wp_rt)],
            cwd=str(wp_work), capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=30,
        )
        assert ctrl_proc.returncode == 21 and "E_INVALID_WP_REQUEST" in ctrl_proc.stderr

        # Carbon R4-P0-1: Copy workpackages/vse-sign-daily-p0 standalone into external workpackages-dev dir (no sibling runtime/)
        ext_wp_dir = tmp_path / f"ext_wp_dev_{label}" / "vse-sign-daily-p0"
        shutil.copytree(unpacked / "workpackages" / "vse-sign-daily-p0", ext_wp_dir)
        ext_rt = wp_work / "ext_rt"
        shutil.copytree(unpacked, ext_rt)
        ext_cand = wp_work / "ext_candidate"
        ext_cand.mkdir(parents=True)
        ext_req = wp_work / "ext_request.json"
        ext_res = wp_work / "ext_result.json"
        ext_req.write_text(json.dumps({
            "runId": f"ext-dev-{label}-001",
            "candidateDir": str(ext_cand),
            "inputSnapshots": [{"role": "report_file", "snapshotPath": str(ext_rt / "samples" / "sample_ibom_47.xlsx")}],
            "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-12-07"}},
        }), encoding="utf-8")
        ext_env = _base_env()
        ext_env["VSE_AIPRO_RUNTIME_ROOT"] = str(ext_rt)
        ext_proc = subprocess.run(
            [NODE_EXE, "--no-warnings", str(ext_wp_dir / "scripts" / "run_p0_stage.mjs"), "--request", str(ext_req), "--result", str(ext_res)],
            cwd=str(wp_work), capture_output=True, text=True, encoding="utf-8", env=ext_env, timeout=90,
        )
        assert ext_proc.returncode == 0, f"Standalone workpackages-dev WP failed ({label}): {ext_proc.stdout}\n{ext_proc.stderr}"
        assert len(json.loads(ext_res.read_text(encoding="utf-8"))["artifacts"]) == 11

        # Negative WP checks: duplicate role snapshot -> exit 21 with closed-set code only
        dup_req = wp_work / "dup_req.json"
        dup_req.write_text(json.dumps({
            "runId": "dup-001",
            "candidateDir": str(cand_dir),
            "inputSnapshots": [
                {"role": "report_file", "snapshotPath": str(unpacked / "samples" / "sample_ibom_47.xlsx")},
                {"role": "report_file", "snapshotPath": str(unpacked / "samples" / "sample_ibom_47.xlsx")},
            ],
            "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-12-07"}},
        }), encoding="utf-8")
        dup_proc = subprocess.run(
            [NODE_EXE, "--no-warnings", str(stage_script), "--request", str(dup_req), "--result", str(wp_work / "dup_res.json")],
            capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=30,
        )
        assert dup_proc.returncode == 21 and "E_DUPLICATE_WP_SNAPSHOT" in dup_proc.stderr

        bad_req = wp_work / "bad_req.json"
        bad_req.write_text(json.dumps({"candidateDir": str(cand_dir), "input": {"inputValues": {}}}), encoding="utf-8")
        bad_proc = subprocess.run(
            [NODE_EXE, "--no-warnings", str(stage_script), "--request", str(bad_req), "--result", str(wp_work / "bad_res.json")],
            capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=30,
        )
        assert bad_proc.returncode == 21

        cli_bad = subprocess.run(
            [NODE_EXE, "--no-warnings", str(unpacked / "runtime" / "vse_cli.mjs"), "--request", str(req_file), "--result", str(res_file)],
            capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=30,
        )
        assert cli_bad.returncode == 1
        assert json.loads(cli_bad.stdout.strip())["code"] == "E_UNKNOWN_COMMAND"

    is_managed_node = bool(re.search(r"(?:^|[\\/])IDC AI PRO[\\/]resources[\\/]bin[\\/]node\.exe$", NODE_EXE, re.I))
    for label in ("prod", "sanitized"):
        unpacked_dir = tmp_path / f"unpacked_{label}"
        zip_file = tmp_path / f"vse-aipro-p0-{label}.zip"
        # Astra R5 P1-9: Passing existing populated -WorkDir creates isolated child dir and leaves existing files untouched.
        smoke_parent = tmp_path / f"smoke_parent_{label}"
        smoke_parent.mkdir()
        sentinel = smoke_parent / "keep_me.txt"
        sentinel.write_text("precious", encoding="utf-8")
        smoke_cmd = [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(unpacked_dir / "scripts" / "run_p0_smoke.ps1"),
            "-RuntimeRoot", str(unpacked_dir),
            "-NodeExe", NODE_EXE,
            "-WorkDir", str(smoke_parent),
            "-ZipPath", str(zip_file),
            "-AllowSystemPython",
        ]
        if not is_managed_node:
            smoke_cmd.append("-AllowPathFallback")
        smoke_proc = subprocess.run(
            smoke_cmd,
            capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=180,
        )
        assert smoke_proc.returncode == 0, f"Smoke failed ({label}):\nSTDOUT:\n{smoke_proc.stdout}\nSTDERR:\n{smoke_proc.stderr}"
        assert "P0_SMOKE_ALL_PASS" in smoke_proc.stdout
        assert sentinel.read_text(encoding="utf-8") == "precious"
        assert not (unpacked_dir / "data").exists()

    # Carbon R5-P2-4: Deterministic reproducible ZIP rebuild produces identical SHA-256.
    z_det_1 = tmp_path / "det1.zip"
    z_det_2 = tmp_path / "det2.zip"
    _, d_det_1 = build_p0_zip(z_det_1, repo=ROOT, sanitized=True)
    _, d_det_2 = build_p0_zip(z_det_2, repo=ROOT, sanitized=True)
    assert d_det_1 == d_det_2

    git_diff = subprocess.run(
        ["git", "diff", "--", "schemas/agent_cli_aipro_v1.schema.json"],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=20,
    )
    assert git_diff.returncode == 0
    assert git_diff.stdout.strip() == ""


# ── R6 Closure: DB Restore State Machine, Schema/WAL Guards & Dir Ownership ──

def test_r6_db_restore_state_machine_schema_wal_and_ownership_guards(tmp_path: Path):
    rt = tmp_path / "rt"
    rt.mkdir()
    _run_cli(["init", "--runtime-root", str(rt)])
    data_dir = rt / "data"
    db_path = data_dir / "vse_state.sqlite"

    _, bk = _run_cli(["backup", "create", "--runtime-root", str(rt), "--label", "good"])[:2]
    good_backup = Path(bk["data"]["path"])

    # Astra R5 P1-1: 0-byte live-PID connection marker MUST block restore and MUST NOT be deleted.
    empty_marker = data_dir / f".vse_db_conn_{os.getpid()}_deadbeef1234.lock"
    empty_marker.write_bytes(b"")
    try:
        rc_em, err_em, _ = _run_cli(["backup", "restore", "--runtime-root", str(rt), "--file", str(good_backup)], check=False)
        assert rc_em == 1 and err_em["code"] == "E_DB_BUSY"
        assert empty_marker.exists()
    finally:
        empty_marker.unlink(missing_ok=True)

    # Astra R5 P0-1 & Carbon R5-P1-1: Maintenance lock held + active restore stash -> openStateDb returns E_DB_BUSY without touching stash!
    maint_lock = data_dir / ".vse_db_maint.lock"
    stash_live = data_dir / f".restore-prev-{os.getpid()}-abcd1234"
    stash_live.mkdir()
    (stash_live / ".restore_state.json").write_text(json.dumps({
        "phase": "installing", "pid": os.getpid(), "targetName": "vse_state.sqlite", "movedFiles": ["vse_state.sqlite"],
    }), encoding="utf-8")
    (stash_live / "vse_state.sqlite").write_bytes(b"SQLite format 3\x00dummy")
    maint_lock.write_text(f"{os.getpid()}:9999999999\n", encoding="utf-8")
    try:
        rc_m, err_m, _ = _run_cli(["health", "--runtime-root", str(rt)], check=False)
        assert rc_m == 1 and err_m["code"] == "E_DB_BUSY"
        assert stash_live.is_dir() and (stash_live / "vse_state.sqlite").is_file()
    finally:
        maint_lock.unlink(missing_ok=True)
        shutil.rmtree(stash_live, ignore_errors=True)

    # Astra R5 P0-1: Post-commit stash (phase='committed') is cleaned on next open WITHOUT clobbering live DB.
    stash_committed = data_dir / ".restore-prev-99999999-cc001122"
    stash_committed.mkdir()
    (stash_committed / ".restore_state.json").write_text(json.dumps({
        "phase": "committed", "pid": 99999999, "targetName": "vse_state.sqlite", "movedFiles": ["vse_state.sqlite"],
    }), encoding="utf-8")
    (stash_committed / "vse_state.sqlite").write_bytes(b"OLD_GEN_BYTES_MUST_NOT_OVERWRITE")
    live_sha_before = hashlib.sha256(db_path.read_bytes()).hexdigest()
    _, h_after_committed, _ = _run_cli(["health", "--runtime-root", str(rt)])
    assert h_after_committed["ok"] is True
    assert not stash_committed.exists()
    assert db_path.read_bytes()[:16] == SQLITE_HEAD
    assert live_sha_before  # live DB intact & readable

    # Astra R5 P0-1: Interrupted rollback (phase='rolling_back', main already moved back, -wal stranded in stash) recovers -wal!
    stash_rb = data_dir / ".restore-prev-99999999-dd334455"
    stash_rb.mkdir()
    (stash_rb / ".restore_state.json").write_text(json.dumps({
        "phase": "rolling_back", "pid": 99999999, "targetName": "vse_state.sqlite",
        "movedFiles": ["vse_state.sqlite", "vse_state.sqlite-wal"],
    }), encoding="utf-8")
    (stash_rb / "vse_state.sqlite-wal").write_bytes(b"")  # empty valid WAL placeholder
    for sc in ("vse_state.sqlite-wal", "vse_state.sqlite-shm"):
        (data_dir / sc).unlink(missing_ok=True)
    _, h_after_rb, _ = _run_cli(["health", "--runtime-root", str(rt)])
    assert h_after_rb["ok"] is True
    assert not stash_rb.exists()

    # Astra R5 P1-3: Backup source with sibling -wal sidecar is rejected with E_DB_CORRUPT.
    wal_backup = tmp_path / "with_wal.sqlite"
    shutil.copyfile(good_backup, wal_backup)
    (tmp_path / "with_wal.sqlite-wal").write_bytes(b"WAL_DATA")
    rc_wal, err_wal, _ = _run_cli(["backup", "restore", "--runtime-root", str(rt), "--file", str(wal_backup)], check=False)
    assert rc_wal == 1 and err_wal["code"] == "E_DB_CORRUPT"

    # Astra R5 P1-2: Future schema version (user_version=99) rejected on BOTH openStateDb (without overwriting user_version) & restore!
    fut_rt = tmp_path / "fut_rt"
    fut_rt.mkdir()
    _run_cli(["init", "--runtime-root", str(fut_rt)])
    fut_db = fut_rt / "data" / "vse_state.sqlite"
    with closing(sqlite3.connect(str(fut_db))) as conn:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("INSERT INTO schema_migrations(version, applied_at) VALUES (99, '2099-01-01T00:00:00Z')")
        conn.execute("PRAGMA user_version = 99")
        conn.commit()
    rc_fut_open, err_fut_open, _ = _run_cli(["health", "--runtime-root", str(fut_rt)], check=False)
    assert rc_fut_open == 1 and err_fut_open["code"] == "E_DB_CORRUPT"
    with closing(sqlite3.connect(str(fut_db))) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 99
    rc_fut_res, err_fut_res, _ = _run_cli(["backup", "restore", "--runtime-root", str(rt), "--file", str(fut_db)], check=False)
    assert rc_fut_res == 1 and err_fut_res["code"] == "E_DB_CORRUPT"

    # Astra R5 P1-2: v3 backup missing a required column (allow_degraded) rejected with E_DB_CORRUPT.
    missing_col_db = tmp_path / "missing_col.sqlite"
    shutil.copyfile(good_backup, missing_col_db)
    with closing(sqlite3.connect(str(missing_col_db))) as conn:
        conn.execute("ALTER TABLE snapshots DROP COLUMN allow_degraded")
        conn.commit()
    rc_mc, err_mc, _ = _run_cli(["backup", "restore", "--runtime-root", str(rt), "--file", str(missing_col_db)], check=False)
    assert rc_mc == 1 and err_mc["code"] == "E_DB_CORRUPT"

    # Astra R5 P0-2: Reconciliation NEVER deletes a pre-existing unowned directory at output_dir!
    samples = tmp_path / "samples"
    _write_p0_synthetic_samples(samples)
    out_parent = data_dir / "outputs"
    out_parent.mkdir(parents=True, exist_ok=True)
    precious_dir = out_parent / "user_existing_dir"
    precious_dir.mkdir()
    (precious_dir / "important.txt").write_text("do-not-delete", encoding="utf-8")
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute(
            """INSERT INTO snapshots(
                 id, source_system, project, business_date, input_sha256,
                 source_file_name, row_count, summary_json, artifacts_json,
                 output_dir, stage_dir, idempotency_key, request_fingerprint, allow_degraded, degraded,
                 lease_name, lease_owner, lease_fence, status, created_at
               ) VALUES ('snap_unowned_dir', 'ibom', 'DEMO-A', '2026-12-05', '00', 'x.xlsx',
                         0, '{}', '[]', ?, '.stage-missing', 'k_unowned', 'fp_u', 0, 0,
                         'sign-daily:ibom:DEMO-A', 'dead-owner', 0, 'publishing', '2026-12-05T00:00:00Z')""",
            (str(precious_dir),),
        )
        conn.commit()
    _, run_ok, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(samples / "sample_ibom_47.xlsx"),
    ])
    assert run_ok["ok"] is True
    assert precious_dir.is_dir() and (precious_dir / "important.txt").read_text(encoding="utf-8") == "do-not-delete"


# ── R6 Closure: inspect --auto-baseline, Roster Budget/ZipBomb, Bridge, CLI & Junctions ──

def test_r6_inspect_auto_baseline_roster_zipbomb_rollback_bridge_cli_and_packager(tmp_path: Path):
    rt = tmp_path / "rt"
    rt.mkdir()
    _run_cli(["init", "--runtime-root", str(rt)])
    samples = tmp_path / "samples"
    _write_p0_synthetic_samples(samples)

    # Astra R5 P1-4 & Carbon R5-P1-2: Day 1 published -> inspect --auto-baseline produces IDENTICAL reviewDigest to run --auto-baseline!
    _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-06",
        "--input-file", str(samples / "sample_ibom_47_prev.xlsx"),
    ])
    _, insp_auto, _ = _run_cli([
        "sign-daily", "inspect", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(samples / "sample_ibom_47.xlsx"),
        "--auto-baseline",
    ])
    _, run_auto, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(samples / "sample_ibom_47.xlsx"),
        "--auto-baseline",
    ])
    assert insp_auto["data"]["baselineMode"] == "snapshot"
    assert insp_auto["data"]["baselineDate"] == "2026-12-06"
    day2_env = json.loads((Path(run_auto["data"]["outputDir"]) / "report_envelope.json").read_text(encoding="utf-8"))
    assert insp_auto["data"]["envelope"]["data"]["reviewDigest"] == day2_env["data"]["provenance"]["reviewDigest"]
    assert insp_auto["data"]["envelope"]["data"]["reviewDigest"]

    # Astra R5 P1-8: XLSX zip bomb (huge decompressed worksheet > 16 MiB compressed to tiny file) rejected with E_ROSTER_BUDGET.
    bomb_xlsx = tmp_path / "bomb_roster.xlsx"
    huge_pad = "A" * (17 * 1024 * 1024)
    with zipfile.ZipFile(bomb_xlsx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="Roster" sheetId="1" r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", f"<worksheet><!-- {huge_pad} --></worksheet>")
    assert bomb_xlsx.stat().st_size < 1024 * 1024  # tiny compressed file, huge decompressed payload!
    rc_bomb, err_bomb, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt), "--input", str(bomb_xlsx)], check=False)
    assert rc_bomb == 1 and err_bomb["code"] == "E_ROSTER_BUDGET"

    # Astra R5 P1-7: Roster rollback enforces 2 MiB compact settings.json budget.
    with closing(sqlite3.connect(str(rt / "data" / "vse_state.sqlite"))) as conn:
        oversized_rows = [
            {"name": f"合成超限{i:05d}" + "名" * 50, "department": "车身科" + "甲" * 100, "team": "", "responsibility": ""}
            for i in range(5000)
        ]
        cur_payload = conn.execute("SELECT payload_json, sha256, row_count FROM config_revisions WHERE dataset='roster' AND revision=1").fetchone()
        conn.execute(
            "UPDATE config_revisions SET payload_json = ?, row_count = 5000 WHERE dataset = 'roster' AND revision = 1",
            (json.dumps(oversized_rows, ensure_ascii=False),),
        )
        conn.execute(
            """INSERT INTO config_revisions(dataset, revision, sha256, row_count, payload_json, diff_json, actor, note, created_at)
               VALUES ('roster', 2, ?, ?, ?, '{}', 'test', 'current_small', '2026-12-07T00:00:00Z')""",
            (cur_payload[1], cur_payload[2], cur_payload[0]),
        )
        conn.commit()
    rc_rb_big, err_rb_big, _ = _run_cli([
        "roster", "rollback", "--runtime-root", str(rt),
        "--target-revision", "1", "--base-revision", "2",
    ], check=False)
    assert rc_rb_big == 1 and err_rb_big["code"] == "E_ROSTER_BUDGET"

    # Astra R5 P1-10: Connector JSON with empty headers or non-auth headers counts as rejected & blocks bridgeReady!
    ecm_ok = tmp_path / "ecm_ok"
    ecm_ok.mkdir()
    (ecm_ok / "ok.enc").write_text('{"accessToken":"tok_ok_001","expiresAt":9999999999}', encoding="utf-8")
    conn_empty_hdr = tmp_path / "conn_empty_hdr"
    (conn_empty_hdr / "svc1").mkdir(parents=True)
    (conn_empty_hdr / "svc1" / "credentials.json").write_text('{"headers":{}}', encoding="utf-8")
    _, br_empty, _ = _run_cli(
        ["bridge-probe", "--ecm-dir", str(ecm_ok), "--connectors-dir", str(conn_empty_hdr)],
        allow_custom_bridge=True,
    )
    assert br_empty["data"]["bridgeReady"] is False
    assert br_empty["data"]["connectorsUser"]["rejected"] == 1

    (conn_empty_hdr / "svc1" / "credentials.json").write_text('{"headers":{"User-Agent":"demo"}}', encoding="utf-8")
    _, br_nonauth, _ = _run_cli(
        ["bridge-probe", "--ecm-dir", str(ecm_ok), "--connectors-dir", str(conn_empty_hdr)],
        allow_custom_bridge=True,
    )
    assert br_nonauth["data"]["bridgeReady"] is False
    assert br_nonauth["data"]["connectorsUser"]["rejected"] == 1

    # Astra R5 P2-1: Automation rejects relative --ecm-dir / --connectors-dir and accepts Windows forward-slash absolute paths!
    rc_rel_ecm, err_rel_ecm, _ = _run_cli([
        "automation", "render-spec", "--runtime-root", str(rt), "--node-exe", NODE_EXE,
        "--args-json", json.dumps(["bridge-probe", "--ecm-dir", "rel/ecm"]),
    ], check=False)
    assert rc_rel_ecm == 1 and err_rel_ecm["code"] == "E_UNEXPANDED_PATH"

    fwd_input = str(samples / "sample_ibom_47.xlsx").replace("\\", "/")
    _, fwd_spec, _ = _run_cli([
        "automation", "render-spec", "--runtime-root", str(rt).replace("\\", "/"),
        "--node-exe", NODE_EXE.replace("\\", "/"),
        "--args-json", json.dumps(["sign-daily", "run", f"--input-file={fwd_input}"]),
    ])
    assert fwd_spec["ok"] is True

    # Astra R5 P2-2 & P2-3: Unknown command does NOT echo raw token in message; invalid confirm digest -> E_INVALID_CONFIRM_DIGEST; missing file -> E_FILE_NOT_FOUND.
    rc_unk, err_unk, _ = _run_cli(["secret_unknown_token_xyz"], check=False)
    assert rc_unk == 1 and err_unk["code"] == "E_UNKNOWN_COMMAND" and err_unk["command"] == "unknown"
    assert "secret_unknown_token_xyz" not in err_unk["message"]

    rc_nf, err_nf, _ = _run_cli([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(tmp_path / "does_not_exist.xlsx"),
    ], check=False)
    assert rc_nf == 1 and err_nf["code"] == "E_FILE_NOT_FOUND"

    _, draft, _ = _run_cli([
        "collab", "draft", "--runtime-root", str(rt),
        "--channel", "feishu", "--snapshot-id", run_auto["data"]["snapshotId"],
        "--recipients", "测试群",
    ])
    rc_bad_dig, err_bad_dig, _ = _run_cli([
        "collab", "confirm", "--runtime-root", str(rt),
        "--draft-id", draft["data"]["draftId"],
        "--digest", "not-64-hex",
        "--human-confirmed", "--confirmed-by", "lead",
    ], check=False)
    assert rc_bad_dig == 1 and err_bad_dig["code"] == "E_INVALID_CONFIRM_DIGEST"

    # Astra R5 P0-3 & Carbon R5-P1-3: Packager CLI rejects Windows NTFS Junction, '..' traversal, and arbitrary non-P0 file overwrite!
    real_target = tmp_path / "real_target"
    real_target.mkdir()
    junc_dir = tmp_path / "junc_dir"
    mk_junc = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(junc_dir), str(real_target)],
        capture_output=True, text=True, encoding="utf-8", timeout=15,
    )
    assert mk_junc.returncode == 0, f"mklink /J failed: {mk_junc.stdout} {mk_junc.stderr}"
    cli_junc_out = subprocess.run(
        [os.sys.executable, str(ROOT / "tools" / "build_aipro_p0_runtime.py"), "--out-dir", str(junc_dir), "--sanitized"],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert cli_junc_out.returncode != 0 and "E_TARGET_INVALID" in (cli_junc_out.stdout + cli_junc_out.stderr)

    cli_junc_zip = subprocess.run(
        [os.sys.executable, str(ROOT / "tools" / "build_aipro_p0_runtime.py"), "--zip", str(junc_dir / "out.zip"), "--sanitized"],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert cli_junc_zip.returncode != 0 and "E_TARGET_INVALID" in (cli_junc_zip.stdout + cli_junc_zip.stderr)

    non_p0_file = tmp_path / "precious.zip"
    non_p0_file.write_text("not a release zip", encoding="utf-8")
    with pytest.raises(RuntimeError, match="E_TARGET_INVALID"):
        build_p0_zip(non_p0_file, repo=ROOT, sanitized=True)
    assert non_p0_file.read_text(encoding="utf-8") == "not a release zip"

    trav_path = tmp_path / "sub" / ".." / "escaped_dir"
    with pytest.raises(RuntimeError, match="E_TARGET_INVALID"):
        stage_p0_runtime_dir(trav_path, repo=ROOT, sanitized=True)


# ── R7 Closure: Real WAL-Only Row Recovery, Stage Dir EEXIST, Version Corrupt, XML >4KiB, WP/Smoke/CLI Edge Cases ──

def test_r7_astra_r6_full_closure_wal_recovery_stage_eexist_versions_xml_wp_smoke_cli(tmp_path: Path):
    # 1. Astra R6 P0-1: Real WAL-only committed row survives BOTH 'staging' crash (WAL still in data/) AND 'rolling_back' crash (WAL in stash)!
    for case in ("staging_unmoved_wal", "rolling_back_stashed_wal"):
        rt = tmp_path / f"rt_{case}"
        rt.mkdir()
        _run_cli(["init", "--runtime-root", str(rt)])
        data_dir = rt / "data"
        db_path = data_dir / "vse_state.sqlite"
        wal_path = data_dir / "vse_state.sqlite-wal"
        # Write a committed row in WAL mode with autocheckpoint disabled and capture raw main + wal BEFORE close checkpoints it!
        snap_main = tmp_path / f"snap_main_{case}.sqlite"
        snap_wal = tmp_path / f"snap_wal_{case}.sqlite-wal"
        with closing(sqlite3.connect(str(db_path))) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA wal_autocheckpoint = 0")
            conn.execute(
                "INSERT INTO audit_log(ts, action, actor, target, status, code, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                ("2026-12-08T00:00:00Z", f"wal_only_{case}", "test", "sentinel", "ok", "", "{}"),
            )
            conn.commit()
            assert wal_path.is_file() and wal_path.stat().st_size > 0
            shutil.copyfile(db_path, snap_main)
            shutil.copyfile(wal_path, snap_wal)
        # Prove the committed row is genuinely ONLY in the WAL file (not inside snap_main alone!).
        with closing(sqlite3.connect(str(snap_main))) as check_main:
            assert check_main.execute("SELECT COUNT(*) FROM audit_log WHERE action = ?", (f"wal_only_{case}",)).fetchone()[0] == 0

        for fn in ("vse_state.sqlite", "vse_state.sqlite-wal", "vse_state.sqlite-shm"):
            (data_dir / fn).unlink(missing_ok=True)
        stash = data_dir / ".restore-prev-99999999-aabbccdd"
        stash.mkdir()
        if case == "staging_unmoved_wal":
            # Main moved to stash; same-generation WAL still sitting in dataDir!
            shutil.copyfile(snap_main, stash / "vse_state.sqlite")
            shutil.copyfile(snap_wal, wal_path)
            (stash / ".restore_state.json").write_text(json.dumps({
                "phase": "staging", "installStarted": False, "pid": 99999999,
                "targetName": "vse_state.sqlite", "movedFiles": ["vse_state.sqlite"],
            }), encoding="utf-8")
        else:
            # Main already moved back to dataDir; same-generation WAL stranded in stash!
            shutil.copyfile(snap_main, db_path)
            shutil.copyfile(snap_wal, stash / "vse_state.sqlite-wal")
            (stash / ".restore_state.json").write_text(json.dumps({
                "phase": "rolling_back", "installStarted": True, "pid": 99999999,
                "targetName": "vse_state.sqlite", "movedFiles": ["vse_state.sqlite", "vse_state.sqlite-wal"],
            }), encoding="utf-8")

        _, h_ok, _ = _run_cli(["health", "--runtime-root", str(rt)])
        assert h_ok["ok"] is True
        assert not stash.exists()
        with closing(sqlite3.connect(str(db_path))) as verify_conn:
            cnt = verify_conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = ?", (f"wal_only_{case}",)).fetchone()[0]
        assert cnt == 1, f"WAL-only committed row was LOST in {case}!"

    # 2. Astra R6 P0-2: stagePlainDir EEXIST MUST NOT delete pre-existing directory!
    stage_parent = tmp_path / "stage_parent"
    stage_parent.mkdir()
    existing_stage = stage_parent / ".stage-preexisting"
    existing_stage.mkdir()
    (existing_stage / "precious.txt").write_text("survive", encoding="utf-8")
    stage_driver = tmp_path / "test_stage_eexist.mjs"
    stage_driver.write_text("\n".join([
        f"import {{ stagePlainDir }} from {json.dumps((RUNTIME_DIR / 'io_safe.mjs').as_uri())};",
        "let threw = false;",
        f"try {{ stagePlainDir({json.dumps(str(stage_parent))}, '.stage-preexisting', {{ 'a.txt': 'hello' }}); }} catch {{ threw = true; }}",
        "console.log(JSON.stringify({ threw }));",
    ]), encoding="utf-8")
    assert _run_node_file(stage_driver)["threw"] is True
    assert existing_stage.is_dir() and (existing_stage / "precious.txt").read_text(encoding="utf-8") == "survive"

    # 3. Astra R6 P1-2: Existing v3 DB with user_version=0, empty schema_migrations, or dropped schema_migrations MUST fail E_DB_CORRUPT!
    for corrupt_kind in ("zero_uv", "empty_mig", "drop_mig"):
        rt_c = tmp_path / f"rt_{corrupt_kind}"
        rt_c.mkdir()
        _run_cli(["init", "--runtime-root", str(rt_c)])
        db_c = rt_c / "data" / "vse_state.sqlite"
        with closing(sqlite3.connect(str(db_c))) as conn:
            if corrupt_kind == "zero_uv":
                conn.execute("PRAGMA user_version = 0")
            elif corrupt_kind == "empty_mig":
                conn.execute("DELETE FROM schema_migrations")
            else:
                conn.execute("DROP TABLE schema_migrations")
            conn.commit()
        rc_c, err_c, _ = _run_cli(["health", "--runtime-root", str(rt_c)], check=False)
        assert rc_c == 1 and err_c["code"] == "E_DB_CORRUPT", f"Failed to reject {corrupt_kind}: {err_c}"

    # 4. Astra R6 P1-5 & Carbon R6 P2-2: DOCTYPE after 5 KiB comments & formula inside custom worksheet path xl/custom/sheet1.xml rejected!
    rt_x = tmp_path / "rt_xlsx"
    rt_x.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_x)])

    late_dtd = tmp_path / "late_dtd.xlsx"
    pad_5k = "x" * 5200
    with zipfile.ZipFile(late_dtd, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="Roster" sheetId="1" r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", f'<?xml version="1.0"?><!-- {pad_5k} --><!DOCTYPE x><worksheet/>')
    rc_dtd, err_dtd, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt_x), "--input", str(late_dtd)], check=False)
    assert rc_dtd == 1 and err_dtd["code"] == "E_ROSTER_INVALID"

    custom_formula = tmp_path / "custom_formula.xlsx"
    with zipfile.ZipFile(custom_formula, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="Roster" sheetId="1" r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="custom/sheet1.xml"/></Relationships>')
        zf.writestr("xl/custom/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1"><f>1+1</f><v>2</v></c></row></sheetData></worksheet>')
    rc_cf, err_cf, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt_x), "--input", str(custom_formula)], check=False)
    assert rc_cf == 1 and err_cf["code"] == "E_ROSTER_FORMULA_FORBIDDEN"

    # 5. Astra R6 P1-4 & P2-1: Unrelated ZIP with dummy MANIFEST.sha256.txt & mismatched .sha256 rejected; deterministic manifest header has no date!
    fake_zip = tmp_path / "fake_release.zip"
    with zipfile.ZipFile(fake_zip, "w") as zf:
        zf.writestr("MANIFEST.sha256.txt", "# unrelated manifest\n")
    with pytest.raises(RuntimeError, match="E_TARGET_INVALID"):
        build_p0_zip(fake_zip, repo=ROOT, sanitized=True)

    real_zip = tmp_path / "real_release.zip"
    z_ok, dig_ok = build_p0_zip(real_zip, repo=ROOT, sanitized=True)
    with zipfile.ZipFile(z_ok, "r") as zf:
        first_line = zf.read("MANIFEST.sha256.txt").decode("utf-8").splitlines()[0]
    assert "(v1)" in first_line and not re.search(r"20\d{2}-\d{2}-\d{2}", first_line)
    # Tamper sidecar hash -> build_p0_zip must refuse overwrite!
    sha_sidecar = z_ok.with_suffix(".zip.sha256")
    sha_sidecar.write_text(f"{'0' * 64}  {z_ok.name}\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="E_TARGET_INVALID"):
        build_p0_zip(real_zip, repo=ROOT, sanitized=True)

    # 6. Astra R6 P1-6, P2-2, P2-3 & Carbon P2-1: Whitespace --runtime-root & VSE_AIPRO_RUNTIME_ROOT fail closed; WP runId required + codepoint len + DLP->E_ARTIFACT_TAMPERED!
    unpacked = tmp_path / "unpacked_r7"
    with zipfile.ZipFile(z_ok, "r") as zf:
        zf.extractall(unpacked)
    stage_script = unpacked / "workpackages" / "vse-sign-daily-p0" / "scripts" / "run_p0_stage.mjs"
    wp_work = tmp_path / "wp_r7"
    cand = wp_work / "cand"
    cand.mkdir(parents=True)
    req_p = wp_work / "req.json"
    req_p.write_text(json.dumps({
        "runId": "😀" * 128,  # 128 Unicode code points (256 UTF-16 code units) -> valid per host!
        "candidateDir": str(cand),
        "inputSnapshots": [{"role": "report_file", "snapshotPath": str(unpacked / "samples" / "sample_ibom_47.xlsx")}],
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-12-07"}},
    }), encoding="utf-8")

    ws_arg = subprocess.run(
        [NODE_EXE, "--no-warnings", str(stage_script), "--request", str(req_p), "--result", str(wp_work / "r1.json"), "--runtime-root", "   "],
        capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=30,
    )
    assert ws_arg.returncode == 21 and "E_INVALID_WP_ARGS" in ws_arg.stderr

    ws_env = _base_env()
    ws_env["VSE_AIPRO_RUNTIME_ROOT"] = "   "
    ws_env_proc = subprocess.run(
        [NODE_EXE, "--no-warnings", str(stage_script), "--request", str(req_p), "--result", str(wp_work / "r2.json")],
        capture_output=True, text=True, encoding="utf-8", env=ws_env, timeout=30,
    )
    assert ws_env_proc.returncode == 70 and "E_RUNTIME_ROOT_NOT_FOUND" in ws_env_proc.stderr

    # Valid 128-code-point emoji runId succeeds!
    wp_rt = wp_work / "rt_copy"
    shutil.copytree(unpacked, wp_rt)
    ok_emoji = subprocess.run(
        [NODE_EXE, "--no-warnings", str(wp_rt / "workpackages" / "vse-sign-daily-p0" / "scripts" / "run_p0_stage.mjs"),
         "--request", str(req_p), "--result", str(wp_work / "r_ok.json"), "--runtime-root", str(wp_rt)],
        capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=90,
    )
    assert ok_emoji.returncode == 0, f"128-codepoint runId failed: {ok_emoji.stderr}"

    # Missing runId rejected with exit 21!
    no_runid_req = wp_work / "no_runid.json"
    no_runid_req.write_text(json.dumps({
        "candidateDir": str(cand),
        "inputSnapshots": [{"role": "report_file", "snapshotPath": str(wp_rt / "samples" / "sample_ibom_47.xlsx")}],
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-12-07"}},
    }), encoding="utf-8")
    no_rid_proc = subprocess.run(
        [NODE_EXE, "--no-warnings", str(wp_rt / "workpackages" / "vse-sign-daily-p0" / "scripts" / "run_p0_stage.mjs"),
         "--request", str(no_runid_req), "--result", str(wp_work / "r_norid.json"), "--runtime-root", str(wp_rt)],
        capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=30,
    )
    assert no_rid_proc.returncode == 21 and "E_INVALID_WP_REQUEST" in no_rid_proc.stderr

    # DLP-wrapped persisted artifact -> uniform E_ARTIFACT_TAMPERED!
    out_dirs = [p for p in (wp_rt / "data" / "outputs").iterdir() if p.is_dir()]
    (out_dirs[0] / "dashboard.html").write_bytes(DLP_HEAD + b"wrapped")
    dlp_replay = subprocess.run(
        [NODE_EXE, "--no-warnings", str(wp_rt / "workpackages" / "vse-sign-daily-p0" / "scripts" / "run_p0_stage.mjs"),
         "--request", str(req_p), "--result", str(wp_work / "r_dlp.json"), "--runtime-root", str(wp_rt)],
        capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=60,
    )
    assert dlp_replay.returncode == 70 and "E_ARTIFACT_TAMPERED" in dlp_replay.stderr

    # 7. Astra R6 P1-7: run_p0_smoke.ps1 -WorkDir pointing to nonexistent subdir inside -RuntimeRoot fails WITHOUT creating it!
    bad_work_inside = unpacked / "must_not_be_created"
    is_managed_node = bool(re.search(r"(?:^|[\\/])IDC AI PRO[\\/]resources[\\/]bin[\\/]node\.exe$", NODE_EXE, re.I))
    smoke_overlap_cmd = [
        "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", str(unpacked / "scripts" / "run_p0_smoke.ps1"),
        "-RuntimeRoot", str(unpacked),
        "-NodeExe", NODE_EXE,
        "-WorkDir", str(bad_work_inside),
        "-AllowSystemPython",
    ]
    if not is_managed_node:
        smoke_overlap_cmd.append("-AllowPathFallback")
    ov_proc = subprocess.run(smoke_overlap_cmd, capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=60)
    assert ov_proc.returncode != 0
    assert not bad_work_inside.exists()

    # 8. Astra R6 P2-6: CLI prototype-colliding flags (--toString / --constructor) stay inside closed-set JSON envelope!
    rc_proto, out_proto, _ = _run_cli(["health", "--runtime-root", str(rt_x), "--toString", "x", "--constructor", "y"])
    assert rc_proto == 0 and out_proto["ok"] is True


# ── R8 Closure: Lagging WAL movedFiles, sqlitex Table, UTF-16 DTD, Duplicate Sheet, Backup Preserve, Orphan SHA, PS Provider CWD, WP Source Tamper & BOM runId ──

def test_r8_astra_r7_closure_lagging_wal_sqlitex_utf16_dtd_dupsheet_orphan_sha_and_wp_parity(tmp_path: Path):
    # 1. Astra R7 P0-1: rolling_back with live main DB + stashed WAL + LAGGING movedFiles (omitting -wal) MUST still restore WAL & keep committed row!
    rt_wal = tmp_path / "rt_lagging_wal"
    rt_wal.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_wal)])
    data_dir = rt_wal / "data"
    db_path = data_dir / "vse_state.sqlite"
    wal_path = data_dir / "vse_state.sqlite-wal"
    snap_main = tmp_path / "snap_main_r8.sqlite"
    snap_wal = tmp_path / "snap_wal_r8.sqlite-wal"
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        conn.execute(
            "INSERT INTO audit_log(ts, action, actor, target, status, code, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("2026-12-08T01:00:00Z", "wal_only_lagging_r8", "test", "sentinel", "ok", "", "{}"),
        )
        conn.commit()
        assert wal_path.is_file() and wal_path.stat().st_size > 0
        shutil.copyfile(db_path, snap_main)
        shutil.copyfile(wal_path, snap_wal)
    with closing(sqlite3.connect(str(snap_main))) as check_main:
        assert check_main.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'wal_only_lagging_r8'").fetchone()[0] == 0

    for fn in ("vse_state.sqlite", "vse_state.sqlite-wal", "vse_state.sqlite-shm"):
        (data_dir / fn).unlink(missing_ok=True)
    stash = data_dir / ".restore-prev-99999999-a81a6ba1"
    stash.mkdir()
    shutil.copyfile(snap_main, db_path)
    shutil.copyfile(snap_wal, stash / "vse_state.sqlite-wal")
    (stash / ".restore_state.json").write_text(json.dumps({
        "phase": "rolling_back", "installStarted": True, "pid": 99999999,
        "targetName": "vse_state.sqlite", "movedFiles": ["vse_state.sqlite"],  # lagging: -wal omitted!
    }), encoding="utf-8")

    _, h_ok, _ = _run_cli(["health", "--runtime-root", str(rt_wal)])
    assert h_ok["ok"] is True
    assert not stash.exists()
    with closing(sqlite3.connect(str(db_path))) as verify_conn:
        assert verify_conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'wal_only_lagging_r8'").fetchone()[0] == 1

    # 2. Astra R7 P1-2: Foreign SQLite DB containing ONLY user table `sqlitex` (user_version=0) MUST fail closed E_DB_CORRUPT (never migrated to v3)!
    rt_sqx = tmp_path / "rt_sqlitex"
    (rt_sqx / "data").mkdir(parents=True)
    db_sqx = rt_sqx / "data" / "vse_state.sqlite"
    with closing(sqlite3.connect(str(db_sqx))) as conn:
        conn.execute("CREATE TABLE sqlitex (id INTEGER PRIMARY KEY)")
        conn.commit()
    rc_sqx, err_sqx, _ = _run_cli(["health", "--runtime-root", str(rt_sqx)], check=False)
    assert rc_sqx == 1 and err_sqx["code"] == "E_DB_CORRUPT"
    with closing(sqlite3.connect(str(db_sqx))) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0

    # 3. Astra R7 P2-1: cleanupChildDirByStatSafe refuses removal if directory was replaced by a different inode!
    stat_parent = tmp_path / "stat_parent"
    stat_parent.mkdir()
    stat_driver = tmp_path / "test_cleanup_stat.mjs"
    stat_driver.write_text("\n".join([
        "import { lstatSync, mkdirSync, renameSync, rmSync, writeFileSync } from 'node:fs';",
        "import path from 'node:path';",
        f"import {{ assertSafeDirChain }} from {json.dumps((ROOT / 'tools' / 'aipro' / 'vse_runtime.mjs').as_uri())};",
        f"import {{ cleanupChildDirByStatSafe }} from {json.dumps((RUNTIME_DIR / 'io_safe.mjs').as_uri())};",
        f"const parent = {json.dumps(str(stat_parent))};",
        "const parentInfo = assertSafeDirChain(parent);",
        "const dirA = path.join(parent, 'dirA');",
        "const dirB = path.join(parent, 'dirB');",
        "mkdirSync(dirA); mkdirSync(dirB);",
        "writeFileSync(path.join(dirB, 'precious.txt'), 'keep');",
        "const statA = lstatSync(dirA, { bigint: true });",
        "rmSync(dirA, { recursive: true, force: true });",
        "renameSync(dirB, dirA);",
        "const removed = cleanupChildDirByStatSafe(parentInfo, 'dirA', statA);",
        "console.log(JSON.stringify({ removed }));",
    ]), encoding="utf-8")
    assert _run_node_file(stat_driver)["removed"] is False
    assert (stat_parent / "dirA" / "precious.txt").read_text(encoding="utf-8") == "keep"

    # 4. Astra R7 P1-4 & P2-3: UTF-16LE DTD/ENTITY rejected by Expat; duplicate sheet display names rejected!
    rt_xml = tmp_path / "rt_xml_r8"
    rt_xml.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_xml)])

    utf16_dtd = tmp_path / "utf16_dtd.xlsx"
    with zipfile.ZipFile(utf16_dtd, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="Roster" sheetId="1" r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE x><worksheet/>'.encode("utf-16"))
    rc_u16, err_u16, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt_xml), "--input", str(utf16_dtd)], check=False)
    assert rc_u16 == 1 and err_u16["code"] == "E_ROSTER_INVALID"

    dup_sheet = tmp_path / "dup_sheet.xlsx"
    with zipfile.ZipFile(dup_sheet, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets>'
            '<sheet name="Roster" sheetId="1" r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/>'
            '<sheet name="Roster" sheetId="2" r:id="rId2" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/>'
            '</sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
            '</Relationships>',
        )
        zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1"><f>1+1</f><v>2</v></c></row></sheetData></worksheet>')
        zf.writestr("xl/worksheets/sheet2.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>')
    rc_dup, err_dup, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt_xml), "--input", str(dup_sheet)], check=False)
    assert rc_dup == 1 and err_dup["code"] == "E_ROSTER_INVALID"

    # 5. Astra R7 P2-2 & P1-3: Orphaned .zip.sha256 refused; rollback os.replace failure preserves .prev backup copy!
    orphan_zip = tmp_path / "orphan_release.zip"
    orphan_sha = tmp_path / "orphan_release.zip.sha256"
    orphan_sha.write_text(f"{'a' * 64}  {orphan_zip.name}\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="E_TARGET_INVALID"):
        build_p0_zip(orphan_zip, repo=ROOT, sanitized=True)

    rb_dir = tmp_path / "rb_preserve"
    rb_dir.mkdir()
    rb_zip = rb_dir / "release.zip"
    z_orig, orig_digest = build_p0_zip(rb_zip, repo=ROOT, sanitized=True)
    orig_bytes = z_orig.read_bytes()
    real_replace = os.replace

    def _fail_sha_and_rollback(src, dst):
        dst_path = Path(dst)
        if dst_path == rb_zip.with_suffix(".zip.sha256"):
            raise PermissionError("simulated lock on sha replace")
        if dst_path == rb_zip and ".prev." in Path(src).name:
            raise PermissionError("simulated lock on rollback replace")
        return real_replace(src, dst)

    with patch("tools.build_aipro_p0_runtime.os.replace", side_effect=_fail_sha_and_rollback):
        with pytest.raises(PermissionError, match="simulated lock"):
            build_p0_zip(rb_zip, repo=ROOT, sanitized=True)
    prev_backups = list(rb_dir.glob("*.prev.*.tmp"))
    assert len(prev_backups) == 1, f"Expected preserved .prev backup on rollback failure, found {prev_backups}"
    assert hashlib.sha256(prev_backups[0].read_bytes()).hexdigest() == orig_digest
    assert prev_backups[0].read_bytes() == orig_bytes

    # 6. Astra R7 P1-5: run_p0_smoke.ps1 resolves relative -WorkDir via PowerShell FileSystem provider CWD (not .NET process CWD)!
    unpacked = tmp_path / "unpacked_r8"
    with zipfile.ZipFile(z_orig, "r") as zf:
        zf.extractall(unpacked)
    is_managed_node = bool(re.search(r"(?:^|[\\/])IDC AI PRO[\\/]resources[\\/]bin[\\/]node\.exe$", NODE_EXE, re.I))
    extra_flag = "" if is_managed_node else " -AllowPathFallback"
    ps_cmd = (
        f"Set-Location -LiteralPath '{str(unpacked)}'; "
        f"& '{str(unpacked / 'scripts' / 'run_p0_smoke.ps1')}' "
        f"-RuntimeRoot '{str(unpacked)}' -NodeExe '{NODE_EXE}' "
        f"-WorkDir 'rel_inside_ps_cwd' -AllowSystemPython{extra_flag}"
    )
    ps_proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
        cwd=str(tmp_path),
        capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=60,
    )
    assert ps_proc.returncode != 0
    assert not (unpacked / "rel_inside_ps_cwd").exists()

    # 7. Astra R7 P2-5 & P2-4: WP runId='\ufeff' matches Python str.strip() parity; tampering source_input.xlsx fails replay closed with E_ARTIFACT_TAMPERED!
    wp_work = tmp_path / "wp_r8"
    wp_rt = wp_work / "rt_copy"
    shutil.copytree(unpacked, wp_rt)
    cand = wp_work / "cand"
    cand.mkdir(parents=True)
    bom_req = wp_work / "bom_req.json"
    bom_req.write_text(json.dumps({
        "runId": "\ufeff",
        "candidateDir": str(cand),
        "inputSnapshots": [{"role": "report_file", "snapshotPath": str(wp_rt / "samples" / "sample_ibom_47.xlsx")}],
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-12-07"}},
    }), encoding="utf-8")
    stage_script = wp_rt / "workpackages" / "vse-sign-daily-p0" / "scripts" / "run_p0_stage.mjs"
    bom_proc = subprocess.run(
        [NODE_EXE, "--no-warnings", str(stage_script), "--request", str(bom_req), "--result", str(wp_work / "r_bom.json"), "--runtime-root", str(wp_rt)],
        capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=90,
    )
    assert bom_proc.returncode == 0, f"BOM runId should match Python str.strip(): {bom_proc.stderr}"

    out_dirs = [p for p in (wp_rt / "data" / "outputs").iterdir() if p.is_dir()]
    assert len(out_dirs) == 1
    src_arch = out_dirs[0] / "source_input.xlsx"
    assert src_arch.is_file()
    src_arch.write_bytes(src_arch.read_bytes() + b"tampered")
    tamper_proc = subprocess.run(
        [NODE_EXE, "--no-warnings", str(stage_script), "--request", str(bom_req), "--result", str(wp_work / "r_tamper.json"), "--runtime-root", str(wp_rt)],
        capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=60,
    )
    assert tamper_proc.returncode == 70 and "E_ARTIFACT_TAMPERED" in tamper_proc.stderr


# ── R9 Closure: Astra R8 (P0=3, P1=8, P2=1) & Carbon R8 (P1=3, P2=2) Full Regression Coverage ──

def test_r9_astra_and_carbon_r8_closure(tmp_path: Path):
    # 1. Astra R8 P1-1 & Carbon R8 P1-2: Empty / temp-only dead-PID init stash cleans up without E_DB_BUSY deadlock; orphan WAL fails E_DB_CORRUPT!
    rt_init_stash = tmp_path / "rt_empty_init_stash"
    rt_init_stash.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_init_stash)])
    empty_stash = rt_init_stash / "data" / ".restore-prev-99999999-e0010001"
    empty_stash.mkdir()
    temp_only_stash = rt_init_stash / "data" / ".restore-prev-99999999-e0010002"
    temp_only_stash.mkdir()
    (temp_only_stash / ".restore_state.tmp-99999999-abcd1234").write_text("{partial", encoding="utf-8")
    _, h_clean, _ = _run_cli(["health", "--runtime-root", str(rt_init_stash)])
    assert h_clean["ok"] is True
    assert not empty_stash.exists() and not temp_only_stash.exists()

    orphan_wal_stash = rt_init_stash / "data" / ".restore-prev-99999999-e0010003"
    orphan_wal_stash.mkdir()
    (orphan_wal_stash / "vse_state.sqlite-wal").write_bytes(b"orphan-wal-bytes")
    rc_ow, err_ow, _ = _run_cli(["health", "--runtime-root", str(rt_init_stash)], check=False)
    assert rc_ow == 1 and err_ow["code"] == "E_DB_CORRUPT"

    # 2. Astra R8 P1-3 & Carbon R8 P1-3: First-time restore to empty data/ (hadOriginalMain=false) rolling_back MUST purge uncommitted candidate DB!
    rt_first = tmp_path / "rt_first_restore_rb"
    (rt_first / "data").mkdir(parents=True)
    # Seed a valid-looking candidate DB with a rogue sentinel row and place it as uncommitted live main with hadOriginalMain=false
    rt_donor = tmp_path / "rt_donor"
    rt_donor.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_donor)])
    with closing(sqlite3.connect(str(rt_donor / "data" / "vse_state.sqlite"))) as conn:
        conn.execute(
            "INSERT INTO audit_log(ts, action, actor, target, status, code, detail_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("2026-12-08T02:00:00Z", "rogue_uncommitted_r9", "test", "sentinel", "ok", "", "{}"),
        )
        conn.commit()
    shutil.copyfile(rt_donor / "data" / "vse_state.sqlite", rt_first / "data" / "vse_state.sqlite")
    first_stash = rt_first / "data" / ".restore-prev-99999999-f100ca01"
    first_stash.mkdir()
    (first_stash / ".restore_state.json").write_text(json.dumps({
        "phase": "rolling_back", "installStarted": True, "hadOriginalMain": False,
        "pid": 99999999, "targetName": "vse_state.sqlite", "movedFiles": [],
    }), encoding="utf-8")
    _, h_first, _ = _run_cli(["health", "--runtime-root", str(rt_first)])
    assert h_first["ok"] is True
    assert not first_stash.exists()
    with closing(sqlite3.connect(str(rt_first / "data" / "vse_state.sqlite"))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'rogue_uncommitted_r9'").fetchone()[0] == 0

    # 3. Astra R8 P1-4 & P1-5: View-only foreign DB AND sqlitex DB fail E_DB_CORRUPT WITHOUT mutating journal_mode or file bytes!
    for foreign_name, ddl in (
        ("view_only", "CREATE VIEW foreign_view AS SELECT 1 AS v"),
        ("sqlitex_nomut", "CREATE TABLE sqlitex (id INTEGER PRIMARY KEY)"),
    ):
        rt_f = tmp_path / f"rt_{foreign_name}"
        (rt_f / "data").mkdir(parents=True)
        db_f = rt_f / "data" / "vse_state.sqlite"
        with closing(sqlite3.connect(str(db_f))) as conn:
            conn.execute("PRAGMA journal_mode = DELETE")
            conn.execute(ddl)
            conn.commit()
            assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
        sha_before = hashlib.sha256(db_f.read_bytes()).hexdigest()
        rc_f, err_f, _ = _run_cli(["health", "--runtime-root", str(rt_f)], check=False)
        assert rc_f == 1 and err_f["code"] == "E_DB_CORRUPT"
        assert hashlib.sha256(db_f.read_bytes()).hexdigest() == sha_before
        with closing(sqlite3.connect(str(db_f))) as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 0

    # 4. Astra R8 P0-2: promoteStagedDir rejects swapped stage dir identity; cleanupOwnedSnapshotDirSafe refuses mismatched owner & preserves dir!
    io_parent = tmp_path / "io_p02_parent"
    io_parent.mkdir()
    io_driver = tmp_path / "test_r9_io_p02.mjs"
    io_driver.write_text("\n".join([
        "import { mkdirSync, renameSync, rmSync, writeFileSync } from 'node:fs';",
        "import path from 'node:path';",
        f"import {{ assertSafeDirChain }} from {json.dumps((ROOT / 'tools' / 'aipro' / 'vse_runtime.mjs').as_uri())};",
        f"import {{ SNAPSHOT_OWNER_MARKER, cleanupOwnedSnapshotDirSafe, promoteStagedDir, stagePlainDir }} from {json.dumps((RUNTIME_DIR / 'io_safe.mjs').as_uri())};",
        f"const parent = {json.dumps(str(io_parent))};",
        "const parentInfo = assertSafeDirChain(parent);",
        "const staged = stagePlainDir(parent, '.stage-r9-swap', { 'ok.txt': 'hello' });",
        "const foreign = path.join(parent, 'foreign_src');",
        "mkdirSync(foreign);",
        "writeFileSync(path.join(foreign, 'precious.txt'), 'untouched');",
        "rmSync(staged.stagePath, { recursive: true, force: true });",
        "renameSync(foreign, staged.stagePath);",
        "let promoteCode = null;",
        "try { promoteStagedDir(staged, 'final_out'); } catch (e) { promoteCode = e.code; }",
        "const ownedDir = path.join(parent, 'owned_other');",
        "mkdirSync(ownedDir);",
        "writeFileSync(path.join(ownedDir, SNAPSHOT_OWNER_MARKER), JSON.stringify({ snapshotId: 'snap_other' }) + '\\n');",
        "writeFileSync(path.join(ownedDir, 'keep.txt'), 'safe');",
        "const removedWrong = cleanupOwnedSnapshotDirSafe(parentInfo, 'owned_other', 'snap_expected');",
        "const removedRight = cleanupOwnedSnapshotDirSafe(parentInfo, 'owned_other', 'snap_other');",
        "console.log(JSON.stringify({ promoteCode, removedWrong, removedRight }));",
    ]), encoding="utf-8")
    io_res = _run_node_file(io_driver)
    assert io_res["promoteCode"] == "E_UNSAFE_PATH"
    assert (io_parent / ".stage-r9-swap" / "precious.txt").read_text(encoding="utf-8") == "untouched"
    assert not (io_parent / "final_out").exists()
    assert io_res["removedWrong"] is False
    assert io_res["removedRight"] is True
    assert not (io_parent / "owned_other").exists()

    # 5. Astra R8 P0-3, P2-1 & Carbon R8 P1-1, P2-2: Non-.xml sheet target UTF-16 DTD, duplicate ZIP member, uppercase .XML formula, case-insensitive dup sheet!
    rt_rx = tmp_path / "rt_roster_r9"
    rt_rx.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_rx)])

    bin_dtd = tmp_path / "sheet_bin_utf16_dtd.xlsx"
    with zipfile.ZipFile(bin_dtd, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="Roster" sheetId="1" r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.bin"/></Relationships>')
        zf.writestr(
            "xl/worksheets/sheet1.bin",
            '<?xml version="1.0" encoding="UTF-16"?><!DOCTYPE worksheet [<!ENTITY inj "车身科">]><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>'.encode("utf-16"),
        )
    rc_bin, err_bin, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt_rx), "--input", str(bin_dtd)], check=False)
    assert rc_bin == 1 and err_bin["code"] == "E_ROSTER_INVALID"

    dup_mem = tmp_path / "dup_zip_member.xlsx"
    with zipfile.ZipFile(dup_mem, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="Roster" sheetId="1" r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1"><f>1+1</f><v>2</v></c></row></sheetData></worksheet>')
        zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>')
    rc_dm, err_dm, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt_rx), "--input", str(dup_mem)], check=False)
    assert rc_dm == 1 and err_dm["code"] == "E_ROSTER_INVALID"

    upper_xml = tmp_path / "upper_xml_formula.xlsx"
    with zipfile.ZipFile(upper_xml, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="Roster" sheetId="1" r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>')
        zf.writestr("xl/worksheets/EXTRA.XML", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1"><f>1+1</f><v>2</v></c></row></sheetData></worksheet>')
    rc_ux, err_ux, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt_rx), "--input", str(upper_xml)], check=False)
    assert rc_ux == 1 and err_ux["code"] == "E_ROSTER_FORMULA_FORBIDDEN"

    ci_dup = tmp_path / "casefold_dup_sheet.xlsx"
    with zipfile.ZipFile(ci_dup, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets>'
            '<sheet name="Roster" sheetId="1" r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/>'
            '<sheet name="roster" sheetId="2" r:id="rId2" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/>'
            '</sheets></workbook>',
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
            '</Relationships>',
        )
        zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>')
        zf.writestr("xl/worksheets/sheet2.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>')
    rc_ci, err_ci, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt_rx), "--input", str(ci_dup)], check=False)
    assert rc_ci == 1 and err_ci["code"] == "E_ROSTER_INVALID"
    assert "duplicate worksheet name" in err_ci["message"].lower()

    # 6. Astra R8 P1-7 & Carbon R8 P2-1: Cross-process publish lock serializes same target; post-commit .prev unlink OSError NEVER rolls back ZIP!
    pub_dir = tmp_path / "pub_r9"
    pub_dir.mkdir()
    pub_zip = pub_dir / "release_r9.zip"
    z_first, dig_first = build_p0_zip(pub_zip, repo=ROOT, sanitized=True)
    with _target_publish_lock(pub_zip):
        lock_probe = subprocess.run(
            [
                "python", "-B", "-c",
                "import hashlib, os, sqlite3, sys; from pathlib import Path; "
                "zp = Path(sys.argv[1]).resolve(); "
                "k = hashlib.sha256(os.path.normcase(os.path.realpath(str(zp))).encode()).hexdigest()[:24]; "
                "c = sqlite3.connect(str(zp.parent / f'.vse-p0-publish-{k}.lock.sqlite'), timeout=0.1, isolation_level=None); "
                "c.execute('PRAGMA busy_timeout = 100'); c.execute('BEGIN EXCLUSIVE')",
                str(pub_zip),
            ],
            capture_output=True, text=True, timeout=15,
        )
        assert lock_probe.returncode != 0

    real_unlink = Path.unlink

    def _av_lock_prev_unlink(self, *args, **kwargs):
        if ".prev." in self.name:
            raise PermissionError("simulated AV lock on post-commit prev backup")
        return real_unlink(self, *args, **kwargs)

    with patch.object(Path, "unlink", _av_lock_prev_unlink):
        z_second, dig_second = build_p0_zip(pub_zip, repo=ROOT, sanitized=True)
    assert dig_second == dig_first
    assert hashlib.sha256(z_second.read_bytes()).hexdigest() == dig_second
    assert dig_second in (z_second.with_suffix(".zip.sha256")).read_text(encoding="utf-8")

    # 7. Astra R8 P1-8: run_p0_smoke.ps1 resolves NTFS junction target via realpathSync.native BEFORE New-Item and blocks overlap!
    unpacked = tmp_path / "unpacked_r9"
    with zipfile.ZipFile(z_first, "r") as zf:
        zf.extractall(unpacked)
    junc_rt = tmp_path / "junc_to_unpacked"
    mk_res = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(junc_rt), str(unpacked)],
        capture_output=True, text=True, encoding="utf-8", timeout=15,
    )
    assert mk_res.returncode == 0, f"mklink /J failed: {mk_res.stderr}"
    try:
        is_managed_node = bool(re.search(r"(?:^|[\\/])IDC AI PRO[\\/]resources[\\/]bin[\\/]node\.exe$", NODE_EXE, re.I))
        cmd = [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(unpacked / "scripts" / "run_p0_smoke.ps1"),
            "-RuntimeRoot", str(unpacked),
            "-NodeExe", NODE_EXE,
            "-WorkDir", str(junc_rt / "must_not_create_via_junction"),
            "-AllowSystemPython",
        ]
        if not is_managed_node:
            cmd.append("-AllowPathFallback")
        junc_proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=60)
        assert junc_proc.returncode != 0
        assert not (unpacked / "must_not_create_via_junction").exists()
    finally:
        if junc_rt.exists():
            os.rmdir(junc_rt)


# ── R10 Closure: Carbon R9 (P1-1, P2-1, P2-2) & Astra R9 Partial (Non-Recursive Stash Cleanup + Post-Marker Leak Guard) ──

def test_r10_carbon_and_astra_r9_closure(tmp_path: Path):
    # 1. Carbon R9 P1-1: Corrupt/DLP owner marker & subdir-containing target MUST NOT lose original name or leave .vse-trash-*!
    p11_parent = tmp_path / "r10_p11_parent"
    p11_parent.mkdir()
    p11_driver = tmp_path / "test_r10_p11.mjs"
    p11_driver.write_text("\n".join([
        "import { lstatSync, mkdirSync, writeFileSync } from 'node:fs';",
        "import path from 'node:path';",
        f"import {{ assertSafeDirChain }} from {json.dumps((ROOT / 'tools' / 'aipro' / 'vse_runtime.mjs').as_uri())};",
        f"import {{ DLP_HEADER, SNAPSHOT_OWNER_MARKER, cleanupChildDirByStatSafe, cleanupOwnedSnapshotDirSafe }} from {json.dumps((RUNTIME_DIR / 'io_safe.mjs').as_uri())};",
        f"const parent = {json.dumps(str(p11_parent))};",
        "const parentInfo = assertSafeDirChain(parent);",
        "const dCorrupt = path.join(parent, 'dir_corrupt_owner');",
        "mkdirSync(dCorrupt);",
        "writeFileSync(path.join(dCorrupt, SNAPSHOT_OWNER_MARKER), '{broken_json');",
        "writeFileSync(path.join(dCorrupt, 'keep.txt'), 'corrupt_ok');",
        "const dDlp = path.join(parent, 'dir_dlp_owner');",
        "mkdirSync(dDlp);",
        "writeFileSync(path.join(dDlp, SNAPSHOT_OWNER_MARKER), Buffer.concat([DLP_HEADER, Buffer.from('wrapped')]));",
        "writeFileSync(path.join(dDlp, 'keep.txt'), 'dlp_ok');",
        "const dSub = path.join(parent, 'dir_with_subdir');",
        "mkdirSync(path.join(dSub, 'nested'), { recursive: true });",
        "writeFileSync(path.join(dSub, 'nested', 'precious.txt'), 'nested_ok');",
        "const subStat = lstatSync(dSub, { bigint: true });",
        "const rCorrupt = cleanupOwnedSnapshotDirSafe(parentInfo, 'dir_corrupt_owner', 'snap_any');",
        "const rDlp = cleanupOwnedSnapshotDirSafe(parentInfo, 'dir_dlp_owner', 'snap_any');",
        "const rSub = cleanupChildDirByStatSafe(parentInfo, 'dir_with_subdir', subStat);",
        "console.log(JSON.stringify({ rCorrupt, rDlp, rSub }));",
    ]), encoding="utf-8")
    p11_res = _run_node_file(p11_driver)
    assert p11_res == {"rCorrupt": False, "rDlp": False, "rSub": False}
    assert (p11_parent / "dir_corrupt_owner" / "keep.txt").read_text(encoding="utf-8") == "corrupt_ok"
    assert (p11_parent / "dir_dlp_owner" / "keep.txt").read_text(encoding="utf-8") == "dlp_ok"
    assert (p11_parent / "dir_with_subdir" / "nested" / "precious.txt").read_text(encoding="utf-8") == "nested_ok"
    assert list(p11_parent.glob(".vse-trash-*")) == []

    # 2. Astra R9 Partial-1: Committed & rolling_back stashes containing unrecognized file/subdir MUST NOT be recursively deleted!
    for phase in ("committed", "rolling_back"):
        rt_u = tmp_path / f"rt_unrec_{phase}"
        rt_u.mkdir()
        _run_cli(["init", "--runtime-root", str(rt_u)])
        stash = rt_u / "data" / ".restore-prev-99999999-a01ec001"
        (stash / "extra_sub").mkdir(parents=True)
        (stash / "extra_sub" / "user_keep.txt").write_text("do-not-delete", encoding="utf-8")
        (stash / ".restore_state.json").write_text(json.dumps({
            "phase": phase, "installStarted": True, "hadOriginalMain": True,
            "pid": 99999999, "targetName": "vse_state.sqlite", "movedFiles": [],
        }), encoding="utf-8")
        rc_u, err_u, _ = _run_cli(["health", "--runtime-root", str(rt_u)], check=False)
        assert rc_u == 1 and err_u["code"] == "E_DB_CORRUPT"
        assert (stash / "extra_sub" / "user_keep.txt").read_text(encoding="utf-8") == "do-not-delete"

    # 3. Carbon R9 P2-1: Corrupt .restore_state.json with stashed main DB & missing live main MUST fail E_DB_CORRUPT (never legacy auto-restore)!
    rt_cstate = tmp_path / "rt_corrupt_state"
    rt_cstate.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_cstate)])
    cs_data = rt_cstate / "data"
    cs_stash = cs_data / ".restore-prev-99999999-c57a7e01"
    cs_stash.mkdir()
    shutil.move(str(cs_data / "vse_state.sqlite"), str(cs_stash / "vse_state.sqlite"))
    (cs_stash / ".restore_state.json").write_text("{corrupt_json", encoding="utf-8")
    rc_cs, err_cs, _ = _run_cli(["health", "--runtime-root", str(rt_cstate)], check=False)
    assert rc_cs == 1 and err_cs["code"] == "E_DB_CORRUPT"
    assert not (cs_data / "vse_state.sqlite").exists()
    assert (cs_stash / "vse_state.sqlite").is_file()

    # 4. Carbon R9 P2-2: Dead-PID non-committed stash targeting unexpected DB filename fails E_DB_CORRUPT (never E_DB_BUSY retry loop)!
    rt_other = tmp_path / "rt_other_target"
    rt_other.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_other)])
    other_stash = rt_other / "data" / ".restore-prev-99999999-07be0db1"
    other_stash.mkdir()
    (other_stash / ".restore_state.json").write_text(json.dumps({
        "phase": "staging", "installStarted": False, "hadOriginalMain": True,
        "pid": 99999999, "targetName": "foreign_other.sqlite", "movedFiles": [],
    }), encoding="utf-8")
    rc_ot, err_ot, _ = _run_cli(["health", "--runtime-root", str(rt_other)], check=False)
    assert rc_ot == 1 and err_ot["code"] == "E_DB_CORRUPT"

    # 5. Astra R9 Partial-2: Non-directory .restore-prev-* fails E_UNSAFE_PATH and leaves ZERO .vse_db_conn_*.lock markers!
    rt_badentry = tmp_path / "rt_bad_stash_entry"
    rt_badentry.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_badentry)])
    (rt_badentry / "data" / ".restore-prev-99999999-notadir").write_text("file", encoding="utf-8")
    rc_be, err_be, _ = _run_cli(["health", "--runtime-root", str(rt_badentry)], check=False)
    assert rc_be == 1 and err_be["code"] == "E_UNSAFE_PATH"
    assert list((rt_badentry / "data").glob(".vse_db_conn_*.lock")) == []


# ── R11 Closure: Astra R9 (P0-1, P0-2, P1-1, P1-2, P1-5/6/7, P1-8, P2-1) Full Regression Coverage ──

def test_r11_astra_r9_full_closure(tmp_path: Path):
    # 1. Astra R9 P0-1: Legacy stash containing stashed main DB + unrecognized extra file MUST fail E_DB_CORRUPT BEFORE moving main DB!
    rt_leg = tmp_path / "rt_legacy_extra"
    rt_leg.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_leg)])
    leg_data = rt_leg / "data"
    leg_stash = leg_data / ".restore-prev-99999999-deadbeef"
    leg_stash.mkdir()
    shutil.move(str(leg_data / "vse_state.sqlite"), str(leg_stash / "vse_state.sqlite"))
    (leg_stash / "extra_keep.txt").write_text("must-survive", encoding="utf-8")
    rc_leg, err_leg, _ = _run_cli(["health", "--runtime-root", str(rt_leg)], check=False)
    assert rc_leg == 1 and err_leg["code"] == "E_DB_CORRUPT"
    assert not (leg_data / "vse_state.sqlite").exists()
    assert (leg_stash / "vse_state.sqlite").is_file()
    assert (leg_stash / "extra_keep.txt").read_text(encoding="utf-8") == "must-survive"

    # Malformed non-hex stash directory name rejected with E_DB_CORRUPT!
    rt_badname = tmp_path / "rt_malformed_stash_name"
    rt_badname.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_badname)])
    (rt_badname / "data" / ".restore-prev-99999999-nothexzz").mkdir()
    rc_bn, err_bn, _ = _run_cli(["health", "--runtime-root", str(rt_badname)], check=False)
    assert rc_bn == 1 and err_bn["code"] == "E_DB_CORRUPT"

    # 2. Astra R9 P0-2: Restore over target missing main DB with orphan sidecar fails E_DB_CORRUPT; candidateCleaned=true rollback re-entry preserves restored sidecars!
    rt_bk_src = tmp_path / "rt_bk_src"
    rt_bk_src.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_bk_src)])
    _, bk_out, _ = _run_cli(["backup", "create", "--runtime-root", str(rt_bk_src), "--label", "r11"])
    bk_file = bk_out["data"]["path"]

    rt_orphan_target = tmp_path / "rt_orphan_target"
    (rt_orphan_target / "data").mkdir(parents=True)
    orphan_wal = rt_orphan_target / "data" / "vse_state.sqlite-wal"
    orphan_wal.write_bytes(b"original-sidecar-bytes")
    rc_or, err_or, _ = _run_cli(["backup", "restore", "--runtime-root", str(rt_orphan_target), "--file", bk_file], check=False)
    assert rc_or == 1 and err_or["code"] == "E_DB_CORRUPT"
    assert orphan_wal.read_bytes() == b"original-sidecar-bytes"

    # Re-entry with candidateCleaned=true MUST NOT delete already-restored live sidecar!
    rt_reentry = tmp_path / "rt_reentry_rb"
    (rt_reentry / "data").mkdir(parents=True)
    reentry_wal = rt_reentry / "data" / "vse_state.sqlite-wal"
    reentry_wal.write_bytes(b"already-restored-wal")
    reentry_stash = rt_reentry / "data" / ".restore-prev-99999999-cafebabe"
    reentry_stash.mkdir()
    (reentry_stash / ".restore_state.json").write_text(json.dumps({
        "phase": "rolling_back", "installStarted": True, "hadOriginalMain": False,
        "candidateCleaned": True, "pid": 99999999, "targetName": "vse_state.sqlite", "movedFiles": [],
    }), encoding="utf-8")
    reentry_driver = tmp_path / "test_r11_reentry.mjs"
    reentry_driver.write_text("\n".join([
        f"import {{ openStateDb }} from {json.dumps((RUNTIME_DIR / 'db.mjs').as_uri())};",
        f"let err = null; try {{ openStateDb({json.dumps(str(rt_reentry / 'data' / 'vse_state.sqlite'))}, {{ readOnly: true }}); }} catch (e) {{ err = e.code || e.message; }}",
        "console.log(JSON.stringify({ err }));",
    ]), encoding="utf-8")
    _run_node_file(reentry_driver)
    assert not reentry_stash.exists()
    assert reentry_wal.read_bytes() == b"already-restored-wal"

    # 3. Astra R9 P1-1 & P1-2: Foreign DB with schema_migrations(version=1)+user_version=1 rejected; foreign DB with uncheckpointed WAL or hot -journal rejected with ZERO byte mutations!
    rt_rails = tmp_path / "rt_foreign_migrations"
    (rt_rails / "data").mkdir(parents=True)
    db_rails = rt_rails / "data" / "vse_state.sqlite"
    with closing(sqlite3.connect(str(db_rails))) as conn:
        conn.execute("CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT)")
        conn.execute("INSERT INTO schema_migrations VALUES (1, '2026-01-01')")
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    rails_sha = hashlib.sha256(db_rails.read_bytes()).hexdigest()
    rc_rl, err_rl, _ = _run_cli(["health", "--runtime-root", str(rt_rails)], check=False)
    assert rc_rl == 1 and err_rl["code"] == "E_DB_CORRUPT"
    assert hashlib.sha256(db_rails.read_bytes()).hexdigest() == rails_sha

    # Foreign DB with uncheckpointed WAL (no -shm): ZERO bytes modified on BOTH main DB and -wal!
    rt_fwal = tmp_path / "rt_foreign_wal"
    (rt_fwal / "data").mkdir(parents=True)
    db_fwal = rt_fwal / "data" / "vse_state.sqlite"
    wal_fwal = rt_fwal / "data" / "vse_state.sqlite-wal"
    snap_fw_main = tmp_path / "fw_main.sqlite"
    snap_fw_wal = tmp_path / "fw_wal.sqlite-wal"
    with closing(sqlite3.connect(str(db_fwal))) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA wal_autocheckpoint = 0")
        conn.execute("CREATE TABLE foreign_app (id INTEGER PRIMARY KEY, val TEXT)")
        conn.execute("INSERT INTO foreign_app VALUES (1, 'stay-in-wal')")
        conn.commit()
        shutil.copyfile(db_fwal, snap_fw_main)
        shutil.copyfile(wal_fwal, snap_fw_wal)
    for fn in ("vse_state.sqlite", "vse_state.sqlite-wal", "vse_state.sqlite-shm"):
        (rt_fwal / "data" / fn).unlink(missing_ok=True)
    shutil.copyfile(snap_fw_main, db_fwal)
    shutil.copyfile(snap_fw_wal, wal_fwal)
    fw_main_sha = hashlib.sha256(db_fwal.read_bytes()).hexdigest()
    fw_wal_sha = hashlib.sha256(wal_fwal.read_bytes()).hexdigest()
    rc_fw, err_fw, _ = _run_cli(["health", "--runtime-root", str(rt_fwal)], check=False)
    assert rc_fw == 1 and err_fw["code"] == "E_DB_CORRUPT"
    assert hashlib.sha256(db_fwal.read_bytes()).hexdigest() == fw_main_sha
    assert hashlib.sha256(wal_fwal.read_bytes()).hexdigest() == fw_wal_sha

    # 4. Astra R9 P1-6 & P1-7: Interrupted publish (new ZIP + old .sha256 + recovery state) heals cleanly; post-commit lstat OSError on .prev never fails or rolls back DIFFERENT-digest build!
    pub_dir = tmp_path / "pub_r11"
    pub_dir.mkdir()
    pub_zip = pub_dir / "release_r11.zip"
    pub_sha = pub_dir / "release_r11.zip.sha256"
    _, dig_san = build_p0_zip(pub_zip, repo=ROOT, sanitized=True)
    # Build non-sanitized to a sibling path to obtain a genuinely DIFFERENT release ZIP digest
    donor_prod = tmp_path / "donor_prod.zip"
    _, dig_prod = build_p0_zip(donor_prod, repo=ROOT, sanitized=False)
    assert dig_prod != dig_san

    # Simulate SIGKILL between os.replace(tmp_zip, pub_zip) and os.replace(tmp_sha, pub_sha)!
    shutil.copyfile(donor_prod, pub_zip)
    assert dig_san in pub_sha.read_text(encoding="utf-8")
    with _target_publish_lock(pub_zip) as pub_state_path:
        pub_state_path.write_text(json.dumps({
            "phase": "replacing", "newSha256": dig_prod, "zipName": pub_zip.name,
            "backupPath": None, "hadPriorZip": True,
        }), encoding="utf-8")
    z_healed, dig_healed = build_p0_zip(pub_zip, repo=ROOT, sanitized=False)
    assert dig_healed == dig_prod
    assert hashlib.sha256(z_healed.read_bytes()).hexdigest() == dig_prod
    assert dig_prod in pub_sha.read_text(encoding="utf-8")

    # Now rebuild back to sanitized (DIFFERENT digest) while os.lstat fails on .prev. cleanup (Astra R9 P1-7)!
    real_lstat = os.lstat

    def _fail_prev_lstat(p, *args, **kwargs):
        if ".prev." in str(p):
            raise PermissionError("simulated AV lstat lock on .prev")
        return real_lstat(p, *args, **kwargs)

    with patch("tools.build_aipro_p0_runtime.os.lstat", side_effect=_fail_prev_lstat):
        z_diff, dig_diff = build_p0_zip(pub_zip, repo=ROOT, sanitized=True)
    assert dig_diff == dig_san
    assert hashlib.sha256(z_diff.read_bytes()).hexdigest() == dig_san
    assert dig_san in pub_sha.read_text(encoding="utf-8")

    # 5. Astra R9 P1-8: run_p0_smoke.ps1 official mode REJECTS spoofed <tmp>\IDC AI PRO\resources\bin\node.exe without -AllowPathFallback!
    unpacked = tmp_path / "unpacked_r11"
    with zipfile.ZipFile(z_diff, "r") as zf:
        zf.extractall(unpacked)
    spoof_node = tmp_path / "spoof" / "IDC AI PRO" / "resources" / "bin" / "node.exe"
    spoof_node.parent.mkdir(parents=True)
    shutil.copyfile(NODE_EXE, spoof_node)
    spoof_work = tmp_path / "spoof_work"
    spoof_proc = subprocess.run(
        [
            "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
            "-File", str(unpacked / "scripts" / "run_p0_smoke.ps1"),
            "-RuntimeRoot", str(unpacked),
            "-NodeExe", str(spoof_node),
            "-WorkDir", str(spoof_work),
            "-AllowSystemPython",
        ],
        capture_output=True, text=True, encoding="utf-8", env=_base_env(), timeout=60,
    )
    assert spoof_proc.returncode != 0
    assert "Refusing non-managed node.exe" in (spoof_proc.stderr + spoof_proc.stdout)

    # 6. Astra R9 P2-1: Truncated/malformed XML reports accurate malformed diagnostic (NOT DOCTYPE/ENTITY)!
    rt_xml11 = tmp_path / "rt_xml_r11"
    rt_xml11.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_xml11)])
    trunc_xlsx = tmp_path / "truncated_xml.xlsx"
    with zipfile.ZipFile(trunc_xlsx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="Roster" sheetId="1" r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row')
    rc_tr, err_tr, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt_xml11), "--input", str(trunc_xlsx)], check=False)
    assert rc_tr == 1 and err_tr["code"] == "E_ROSTER_INVALID"
    assert "malformed" in err_tr["message"].lower() and "truncated xml" in err_tr["message"].lower()
    assert "doctype" not in err_tr["message"].lower()


# ── R12 Closure: Carbon R11 (P1-1 Short-Lived Concurrent Open/Close) & Astra R11 (P0=5, P1=8, P2=2) Full Regression ──

def test_r12_astra_and_carbon_r11_full_closure(tmp_path: Path):
    # 1. Carbon R11 P1-1: 4 concurrent processes x 40 short-lived openStateDb -> INSERT/SELECT -> db.close() loops MUST hit ZERO E_DB_CORRUPT / ENOENT!
    rt_conc = tmp_path / "rt_short_lived_conc"
    rt_conc.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_conc)])
    conc_db = rt_conc / "data" / "vse_state.sqlite"
    worker_js = tmp_path / "r12_short_lived_worker.mjs"
    worker_js.write_text("\n".join([
        f"import {{ appendAudit, openStateDb, withImmediateTx }} from {json.dumps((RUNTIME_DIR / 'db.mjs').as_uri())};",
        "const [dbPath, wid, roundsStr] = process.argv.slice(2);",
        "const rounds = Number(roundsStr);",
        "for (let i = 0; i < rounds; i++) {",
        "  const db = openStateDb(dbPath, { journalMode: 'WAL', busyTimeoutMs: 10000 });",
        "  try {",
        "    withImmediateTx(db, () => {",
        "      appendAudit(db, { action: 'r12_conc', actor: wid, target: String(i), status: 'ok' });",
        "    });",
        "    const cnt = db.prepare(\"SELECT COUNT(*) AS c FROM audit_log WHERE action = 'r12_conc'\").get();",
        "    if (!cnt || cnt.c < 1) throw new Error('missing row');",
        "  } finally {",
        "    db.close();",
        "  }",
        "}",
        "process.stdout.write(JSON.stringify({ ok: true, wid, rounds }) + '\\n');",
    ]), encoding="utf-8")
    procs = [
        subprocess.Popen(
            [NODE_EXE, "--no-warnings", str(worker_js), str(conc_db), f"w{idx}", "40"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", env=_base_env(),
        )
        for idx in range(4)
    ]
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, f"Concurrent short-lived open/close failed: stdout={out} stderr={err}"
    with closing(sqlite3.connect(str(conc_db))) as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'r12_conc'").fetchone()[0] == 160

    # 2. Astra R11 #1: Strict temp-state filename regex rejects loose '.restore_state.tmp-not-valid' & preserves it!
    rt_tmp = tmp_path / "rt_bad_tmp_name"
    rt_tmp.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_tmp)])
    bad_tmp_stash = rt_tmp / "data" / ".restore-prev-99999999-aabb0011"
    bad_tmp_stash.mkdir()
    bad_tmp_file = bad_tmp_stash / ".restore_state.tmp-not-valid"
    bad_tmp_file.write_text("keep-me", encoding="utf-8")
    rc_bt, err_bt, _ = _run_cli(["health", "--runtime-root", str(rt_tmp)], check=False)
    assert rc_bt == 1 and err_bt["code"] == "E_DB_CORRUPT"
    assert bad_tmp_file.read_text(encoding="utf-8") == "keep-me"

    # 3. Astra R11 #2 & #6: Legacy rolling_back without candidateCleaned + ambiguous live sidecar AND partial installing manifest without hadOriginalMain BOTH fail E_DB_CORRUPT preserving live files!
    rt_amb = tmp_path / "rt_ambig_legacy_rb"
    (rt_amb / "data").mkdir(parents=True)
    live_wal_amb = rt_amb / "data" / "vse_state.sqlite-wal"
    live_wal_amb.write_bytes(b"already-returned-original-wal")
    amb_stash = rt_amb / "data" / ".restore-prev-99999999-aabb0022"
    amb_stash.mkdir()
    (amb_stash / ".restore_state.json").write_text(json.dumps({
        "phase": "rolling_back", "installStarted": True, "hadOriginalMain": False,
        "pid": 99999999, "targetName": "vse_state.sqlite", "movedFiles": ["vse_state.sqlite-wal"],
    }), encoding="utf-8")
    rc_amb, err_amb, _ = _run_cli(["health", "--runtime-root", str(rt_amb)], check=False)
    assert rc_amb == 1 and err_amb["code"] == "E_DB_CORRUPT"
    assert live_wal_amb.read_bytes() == b"already-returned-original-wal"

    rt_part = tmp_path / "rt_partial_installing"
    rt_part.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_part)])
    live_part_sha = hashlib.sha256((rt_part / "data" / "vse_state.sqlite").read_bytes()).hexdigest()
    part_stash = rt_part / "data" / ".restore-prev-99999999-aabb0033"
    part_stash.mkdir()
    (part_stash / ".restore_state.json").write_text(json.dumps({
        "phase": "installing", "installStarted": True,
        "pid": 99999999, "targetName": "vse_state.sqlite", "movedFiles": [],
    }), encoding="utf-8")
    rc_pt, err_pt, _ = _run_cli(["health", "--runtime-root", str(rt_part)], check=False)
    assert rc_pt == 1 and err_pt["code"] == "E_DB_CORRUPT"
    assert hashlib.sha256((rt_part / "data" / "vse_state.sqlite").read_bytes()).hexdigest() == live_part_sha

    # 4. Astra R11 #4: Cleanly-closed foreign WAL-mode DB (format bytes 18/19 == 2, zero sidecars) fails E_DB_CORRUPT WITHOUT creating -wal or -shm!
    rt_cwal = tmp_path / "rt_clean_foreign_wal"
    (rt_cwal / "data").mkdir(parents=True)
    db_cwal = rt_cwal / "data" / "vse_state.sqlite"
    with closing(sqlite3.connect(str(db_cwal))) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE clean_foreign_wal (id INTEGER PRIMARY KEY)")
        conn.commit()
    assert not (rt_cwal / "data" / "vse_state.sqlite-wal").exists()
    assert not (rt_cwal / "data" / "vse_state.sqlite-shm").exists()
    hdr20 = db_cwal.read_bytes()[:20]
    assert hdr20[18] == 2 and hdr20[19] == 2
    cwal_sha = hashlib.sha256(db_cwal.read_bytes()).hexdigest()
    rc_cw, err_cw, _ = _run_cli(["health", "--runtime-root", str(rt_cwal)], check=False)
    assert rc_cw == 1 and err_cw["code"] == "E_DB_CORRUPT"
    assert hashlib.sha256(db_cwal.read_bytes()).hexdigest() == cwal_sha
    assert not (rt_cwal / "data" / "vse_state.sqlite-wal").exists()
    assert not (rt_cwal / "data" / "vse_state.sqlite-shm").exists()

    # 5. Astra R11 #7: First unlinkSync failure inside quarantineAndRemoveFlatDir MUST restore original dir name (zero .vse-trash-* left)!
    lk_parent = tmp_path / "r12_lock_unlink_parent"
    lk_parent.mkdir()
    lk_dir = lk_parent / "locked_stage"
    lk_dir.mkdir()
    lk_file = lk_dir / "held.txt"
    lk_file.write_text("locked-by-reader", encoding="utf-8")
    lk_driver = tmp_path / "test_r12_first_unlink_fail.mjs"
    lk_driver.write_text("\n".join([
        "import { lstatSync } from 'node:fs';",
        "import path from 'node:path';",
        f"import {{ assertSafeDirChain }} from {json.dumps((ROOT / 'tools' / 'aipro' / 'vse_runtime.mjs').as_uri())};",
        f"import {{ cleanupChildDirByStatSafe }} from {json.dumps((RUNTIME_DIR / 'io_safe.mjs').as_uri())};",
        f"const parent = {json.dumps(str(lk_parent))};",
        "const parentInfo = assertSafeDirChain(parent);",
        "const st = lstatSync(path.join(parent, 'locked_stage'), { bigint: true });",
        "const removed = cleanupChildDirByStatSafe(parentInfo, 'locked_stage', st);",
        "console.log(JSON.stringify({ removed }));",
    ]), encoding="utf-8")
    # On Windows, holding a regular Python file handle without FILE_SHARE_DELETE causes unlinkSync to fail EBUSY/EPERM on the first file!
    with open(lk_file, "rb"):
        lk_res = _run_node_file(lk_driver)
    assert lk_res["removed"] is False
    assert lk_dir.is_dir() and lk_file.read_text(encoding="utf-8") == "locked-by-reader"
    assert list(lk_parent.glob(".vse-trash-*")) == []

    # 6. Astra R11 #8 & #9: Lock shared across DIFFERENT TEMP env dirs; spoofed backupName ignored; failed recovery write preserves state for retry; pre-replace crash cleans verified backup!
    pub_dir = tmp_path / "pub_r12"
    pub_dir.mkdir()
    pub_zip = pub_dir / "release_r12.zip"
    pub_sha = pub_dir / "release_r12.zip.sha256"
    _, dig_san = build_p0_zip(pub_zip, repo=ROOT, sanitized=True)
    donor_prod = tmp_path / "donor_r12_prod.zip"
    _, dig_prod = build_p0_zip(donor_prod, repo=ROOT, sanitized=False)
    assert dig_prod != dig_san

    other_temp = tmp_path / "other_temp_env"
    other_temp.mkdir()
    diff_temp_env = os.environ.copy()
    diff_temp_env["TEMP"] = str(other_temp)
    diff_temp_env["TMP"] = str(other_temp)
    with _target_publish_lock(pub_zip):
        child_lock = subprocess.run(
            [
                "python", "-B", "-c",
                "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
                "import sqlite3, hashlib, os; zp = Path(sys.argv[2]).resolve(); "
                "k = hashlib.sha256(os.path.normcase(os.path.realpath(str(zp))).encode()).hexdigest()[:24]; "
                "c = sqlite3.connect(str(zp.parent / f'.vse-p0-publish-{k}.lock.sqlite'), timeout=0.1, isolation_level=None); "
                "c.execute('PRAGMA busy_timeout=100'); c.execute('BEGIN EXCLUSIVE')",
                str(ROOT), str(pub_zip),
            ],
            env=diff_temp_env, capture_output=True, text=True, timeout=15,
        )
        assert child_lock.returncode != 0

    # Recovery forward error preserves prior publisher's state for retry AND spoofed unrelated backup file is untouched!
    unrelated_prev = pub_dir / "unrelated.prev.txt"
    unrelated_prev.write_text("do-not-delete", encoding="utf-8")
    shutil.copyfile(donor_prod, pub_zip)
    with _target_publish_lock(pub_zip) as st_path:
        st_path.write_text(json.dumps({
            "phase": "replacing", "newSha256": dig_prod, "priorSha256": dig_san,
            "zipName": pub_zip.name, "backupName": unrelated_prev.name,
            "backupDev": os.lstat(unrelated_prev).st_dev, "backupIno": os.lstat(unrelated_prev).st_ino,
            "hadPriorZip": True,
        }), encoding="utf-8")
    real_replace = os.replace
    fail_once = {"hit": False}

    def _fail_first_sha_recovery(src, dst):
        if Path(dst) == pub_sha and not fail_once["hit"]:
            fail_once["hit"] = True
            raise PermissionError("transient sha lock during recovery")
        return real_replace(src, dst)

    with patch("tools.build_aipro_p0_runtime.os.replace", side_effect=_fail_first_sha_recovery):
        with pytest.raises(PermissionError, match="transient sha lock"):
            build_p0_zip(pub_zip, repo=ROOT, sanitized=False)
    # State MUST still exist for next retry!
    assert st_path.is_file()
    z_ok2, dig_ok2 = build_p0_zip(pub_zip, repo=ROOT, sanitized=False)
    assert dig_ok2 == dig_prod and dig_prod in pub_sha.read_text(encoding="utf-8")
    assert unrelated_prev.read_text(encoding="utf-8") == "do-not-delete"

    # Pre-replace crash with verified backup: next build reclaims stale verified .prev backup!
    fake_bk = pub_dir / f".{pub_zip.name}.prev.999999.abcdef123456.tmp"
    shutil.copyfile(pub_zip, fake_bk)
    bk_st = os.lstat(fake_bk)
    with _target_publish_lock(pub_zip) as st_path2:
        st_path2.write_text(json.dumps({
            "phase": "replacing", "newSha256": dig_san, "priorSha256": dig_prod,
            "zipName": pub_zip.name, "backupName": fake_bk.name,
            "backupDev": bk_st.st_dev, "backupIno": bk_st.st_ino, "hadPriorZip": True,
        }), encoding="utf-8")
    _, dig_ok3 = build_p0_zip(pub_zip, repo=ROOT, sanitized=True)
    assert dig_ok3 == dig_san and not fake_bk.exists()

    # 7. Astra R11 #11: GBK-encoded XML without DTD/ENTITY reports malformed/encoding diagnostic (NOT DOCTYPE/ENTITY)!
    rt_gbk = tmp_path / "rt_gbk_xml"
    rt_gbk.mkdir()
    _run_cli(["init", "--runtime-root", str(rt_gbk)])
    gbk_xlsx = tmp_path / "gbk_xml.xlsx"
    with zipfile.ZipFile(gbk_xlsx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/workbook.xml", '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheets><sheet name="Roster" sheetId="1" r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"/></sheets></workbook>')
        zf.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
        zf.writestr("xl/worksheets/sheet1.xml", '<?xml version="1.0" encoding="GBK"?><worksheet/>'.encode("gbk"))
    rc_gbk, err_gbk, _ = _run_cli(["roster", "diff", "--runtime-root", str(rt_gbk), "--input", str(gbk_xlsx)], check=False)
    assert rc_gbk == 1 and err_gbk["code"] == "E_ROSTER_INVALID"
    assert "doctype" not in err_gbk["message"].lower()
    assert "encoding" in err_gbk["message"].lower() or "malformed" in err_gbk["message"].lower()


# ── G3 terminal fixes: managed-Node smoke copy, 8.3 short TEMP, cookies object bridge ──

def test_g3_smoke_script_uses_managed_node_only_and_passes(tmp_path: Path):
    smoke_src = (ROOT / "tools" / "aipro" / "p0_templates" / "run_p0_smoke.ps1").read_text(encoding="utf-8")
    assert "Copy-Item" not in smoke_src, "run_p0_smoke.ps1 must not use PowerShell Copy-Item (triggers enterprise DLP)"
    assert "WriteAllBytes" not in smoke_src and "WriteAllText" not in smoke_src
    assert "[System.IO.File]::Copy(" not in smoke_src
    assert "Set-Content" not in smoke_src and "Out-File" not in smoke_src
    assert "Copy-RuntimeTreeManagedNode" in smoke_src and "Write-Utf8ManagedNode" in smoke_src

    smoke_path = str(ROOT / "tools" / "aipro" / "p0_templates" / "run_p0_smoke.ps1").replace("'", "''")
    ps_ast = subprocess.run(
        [
            "powershell", "-NoProfile", "-Command",
            f"$e=$null; [System.Management.Automation.Language.Parser]::ParseFile('{smoke_path}',[ref]$null,[ref]$e)|Out-Null; "
            "if ($e -and $e.Count -gt 0) { $e | ForEach-Object { Write-Error $_.Message }; exit 1 }",
        ],
        capture_output=True, text=True, timeout=30,
    )
    assert ps_ast.returncode == 0, ps_ast.stderr

    staged = stage_p0_runtime_dir(tmp_path / "g3_smoke_rt", repo=ROOT, sanitized=True)
    smoke_work = tmp_path / "g3_smoke_work"
    smoke_proc = subprocess.run(
        [
            "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            str(staged / "scripts" / "run_p0_smoke.ps1"),
            "-RuntimeRoot", str(staged),
            "-WorkDir", str(smoke_work),
            "-AllowPathFallback", "-AllowSystemPython", "-AllowDegraded",
        ],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    assert smoke_proc.returncode == 0, f"smoke failed:\n{smoke_proc.stdout}\n{smoke_proc.stderr}"
    assert "P0_SMOKE_ALL_PASS" in smoke_proc.stdout


def test_g3_windows_83_short_temp_path_supported(tmp_path: Path):
    db_src = (RUNTIME_DIR / "db.mjs").read_text(encoding="utf-8")
    sd_src = (RUNTIME_DIR / "sign_daily_service.mjs").read_text(encoding="utf-8")
    assert "tmpHandle.dir" not in db_src
    assert "workTmp.dir" not in sd_src and "cfgTmp.dir" not in sd_src

    long_temp = tmp_path / "long_username_temp_dir_123456"
    long_temp.mkdir()
    short_temp = str(long_temp)
    if os.name == "nt":
        import ctypes

        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(long_temp), buf, len(buf))
        if n > 0 and buf.value:
            short_temp = buf.value

    rt = tmp_path / "rt_short_temp"
    rt.mkdir()
    samples_dir = tmp_path / "samples_short_temp"
    samples_dir.mkdir()
    _write_p0_synthetic_samples(samples_dir)
    ibom_file = samples_dir / "sample_ibom_47.xlsx"

    env = _base_env(with_pillow=False)
    env["TEMP"] = short_temp
    env["TMP"] = short_temp

    def _run_short(args: list[str]) -> dict:
        proc = subprocess.run(
            [NODE_EXE, "--no-warnings", str(CLI_SCRIPT), *args],
            capture_output=True, text=True, encoding="utf-8", env=env, timeout=90,
        )
        assert proc.returncode == 0, f"short-TEMP CLI failed ({args}): {proc.stdout}\n{proc.stderr}"
        return json.loads(proc.stdout.strip())

    init_res = _run_short(["init", "--runtime-root", str(rt)])
    assert init_res["ok"] is True

    bk_res = _run_short(["backup", "create", "--runtime-root", str(rt), "--label", "shorttmp"])
    assert bk_res["ok"] is True
    rst_res = _run_short(["backup", "restore", "--runtime-root", str(rt), "--file", bk_res["data"]["path"]])
    assert rst_res["ok"] is True

    insp_res = _run_short([
        "sign-daily", "inspect", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(ibom_file), "--auto-baseline",
    ])
    assert insp_res["ok"] is True

    run_res = _run_short([
        "sign-daily", "run", "--runtime-root", str(rt),
        "--project", "DEMO-A", "--business-date", "2026-12-07",
        "--input-file", str(ibom_file), "--auto-baseline", "--allow-degraded",
    ])
    assert run_res["ok"] is True and run_res["data"]["sourceSystem"] == "ibom"


def test_g3_session_bridge_cookies_object_missing_sites_and_password_warning(tmp_path: Path):
    ecm_dir = tmp_path / "ecm_ok"
    ecm_dir.mkdir()
    (ecm_dir / "aras.enc").write_text(
        json.dumps({"accessToken": "SYNTH_TOKEN_ARAS_G3", "expiresAt": 9999999999}),
        encoding="utf-8",
    )

    conn_dir = tmp_path / "connectors_g3"
    conn_dir.mkdir()
    ibom_dir = conn_dir / "ibom-demo"
    ibom_dir.mkdir()
    cookie_val = "SYNTH_COOKIE_OBJ_SECRET_7788"
    pwd_val = "SYNTH_PWD_SECRET_9900"
    (ibom_dir / "credentials.json").write_text(
        json.dumps({
            "connectorId": "ibom-demo",
            "cookies": {"JSESSIONID": cookie_val},
            "ssoCredentialSource": "manual",
            "lastRefreshedAt": "2026-12-08T01:00:00Z",
            "authExpired": False,
            "loginId": "demo_user",
            "password": pwd_val,
        }),
        encoding="utf-8",
    )
    arr_dir = conn_dir / "arr-demo"
    arr_dir.mkdir()
    (arr_dir / "credentials.json").write_text(
        json.dumps({"cookies": [{"name": "sid", "value": "SYNTH_COOKIE_ARR_1122"}], "authExpired": False}),
        encoding="utf-8",
    )
    tdc_dir = conn_dir / "tdc-demo"
    tdc_dir.mkdir()
    (tdc_dir / "connector.json").write_text(json.dumps({"id": "tdc-demo"}), encoding="utf-8")

    _, res, stderr = _run_cli(
        ["bridge-probe", "--ecm-dir", str(ecm_dir), "--connectors-dir", str(conn_dir)],
        allow_custom_bridge=True,
    )
    data = res["data"]
    assert data["bridgeReady"] is True
    assert data["tokenValuesExposed"] == 0
    cu = data["connectorsUser"]
    assert cu["readable"] == 2 and cu["tokenShape"] == 2 and cu["rejected"] == 0
    assert cu["missingCredentials"] == 1 and cu["missingCredentialSites"] == ["tdc-demo"]
    assert cu["unsafePasswordSites"] == ["ibom-demo"]
    dumped = json.dumps(res)
    assert cookie_val not in dumped and pwd_val not in dumped
    assert cookie_val not in stderr and pwd_val not in stderr

    # Expired authExpired=true MUST reject & block bridgeReady
    conn_exp = tmp_path / "connectors_expired"
    (conn_exp / "ibom-exp").mkdir(parents=True)
    (conn_exp / "ibom-exp" / "credentials.json").write_text(
        json.dumps({"cookies": {"JSESSIONID": "SYNTH_EXPIRED_COOKIE"}, "authExpired": True}),
        encoding="utf-8",
    )
    _, res_exp, _ = _run_cli(
        ["bridge-probe", "--ecm-dir", str(ecm_dir), "--connectors-dir", str(conn_exp)],
        allow_custom_bridge=True,
    )
    assert res_exp["data"]["bridgeReady"] is False
    assert res_exp["data"]["blockingCode"] == "E_TOKEN_METADATA"
    assert res_exp["data"]["connectorsUser"]["rejected"] == 1

    # Password-only credentials without valid session token/cookie MUST reject AND still warn unsafePasswordSites
    conn_pwd_only = tmp_path / "connectors_pwd_only"
    (conn_pwd_only / "pwd-only").mkdir(parents=True)
    (conn_pwd_only / "pwd-only" / "credentials.json").write_text(
        json.dumps({"loginId": "u", "password": "SYNTH_ONLY_PWD_5566", "cookies": {}}),
        encoding="utf-8",
    )
    _, res_po, _ = _run_cli(
        ["bridge-probe", "--ecm-dir", str(ecm_dir), "--connectors-dir", str(conn_pwd_only)],
        allow_custom_bridge=True,
    )
    assert res_po["data"]["bridgeReady"] is False
    assert res_po["data"]["connectorsUser"]["rejected"] == 1
    assert res_po["data"]["connectorsUser"]["unsafePasswordSites"] == ["pwd-only"]
    assert "SYNTH_ONLY_PWD_5566" not in json.dumps(res_po)
