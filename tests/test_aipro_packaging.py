from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import zipfile
import zlib
from contextlib import closing
from datetime import date
from email import policy
from email.parser import BytesParser
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape

import pytest

from services.agent_cli.sign_modules import CORE_FILES, LEAVES
from services.tdc_official_rows import official_contract_headers
from services.xlsx_preview import ENCRYPTED_CONTAINER_SIGNATURES
from tests.test_agent_cli_forms import form_database
from tests.test_agent_cli_sign_daily import BASE, DATE, archive, configured_report, save, write_txt
from tools.build_aipro_pkgs import build_all, verify_vse_core_isolation

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("statement", [
    "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    pass\nelse:\n    import core.nonexistent\n",
    "from core.time_rules import nonexistent_symbol\n",
])
def test_aipro_ast_rejects_missing_runtime_import(tmp_path, statement):
    (tmp_path / "core").mkdir()
    (tmp_path / "core/__init__.py").touch()
    (tmp_path / "core/time_rules.py").write_text("def present(): pass\n", encoding="utf-8")
    (tmp_path / "core/probe.py").write_text(statement, encoding="utf-8")
    with pytest.raises(RuntimeError, match="unresolved internal"):
        verify_vse_core_isolation(tmp_path)


def test_aipro_ast_recognizes_top_level_module_bindings(tmp_path):
    core = tmp_path / "core"
    core.mkdir()
    (core / "__init__.py").touch()
    (core / "time_rules.py").write_text("""
from datetime import date as a_date
import math as maths
plain, (nested, *more) = 1, (2, 3)
annotated: int = 4
async def fetch(): pass
class Clock: pass
if True:
    conditional = 5
try:
    pass
except Exception:
    def fallback(): pass
__all__ = ["exported"]
""", encoding="utf-8")
    (core / "probe.py").write_text(
        "from core.time_rules import a_date, maths, plain, nested, more, annotated, fetch, Clock, conditional\n",
        encoding="utf-8",
    )
    verify_vse_core_isolation(tmp_path)

    for fake_sym in ("exported", "fallback"):
        (core / "probe.py").write_text(f"from core.time_rules import {fake_sym}\n", encoding="utf-8")
        with pytest.raises(RuntimeError, match="unresolved internal"):
            verify_vse_core_isolation(tmp_path)


def test_aipro_snapshot_duplicate_counts_invalid_path():
    from services.agent_cli.aipro import _snapshot_for_role
    from services.agent_cli.contract import Failure

    with pytest.raises(Failure, match="duplicate_input_snapshot"):
        _snapshot_for_role({"inputSnapshots": [
            {"role": "report_file", "path": "some.xlsx"}, {"role": "report_file", "path": ""},
        ]}, "report_file")


def _prior(path: Path, role="sign_report", stage="extract-sign") -> dict:
    raw = path.read_bytes()
    return {
        "role": role, "stageId": stage, "path": str(path),
        "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
    }


def _node_exe() -> str:
    found = shutil.which("node")
    if found:
        return found
    pytest.skip("node executable not available")


def _col_letters(idx: int) -> str:
    out = ""
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def _build_plain_xlsx(path: Path, headers: list[str], records: list[dict]) -> None:
    rows = [headers] + [[record.get(col, "") for col in headers] for record in records]
    row_xml = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            if val is None or val == "":
                continue
            ref = f"{_col_letters(c_idx)}{r_idx}"
            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(val))}</t></is></c>')
        row_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml)}</sheetData></worksheet>'
    )
    workbook = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("xl/workbook.xml", workbook.encode("utf-8"))
        zf.writestr("xl/_rels/workbook.xml.rels", rels.encode("utf-8"))
        zf.writestr("xl/worksheets/sheet1.xml", sheet.encode("utf-8"))
    path.write_bytes(buf.getvalue())


def _isolated_env(tmp_path: Path, extra_site: Path | None = None) -> dict[str, str]:
    iso = tmp_path / "_iso_env"
    local_app = iso / "local"
    roaming = iso / "roaming"
    home = iso / "home"
    temp = iso / "temp"
    for d in (local_app, roaming, home, temp):
        d.mkdir(parents=True, exist_ok=True)
    env = {
        key: val for key, val in os.environ.items()
        if key.upper() not in (
            "PYTHONPATH", "VSE_DATA_ROOT", "IDC_AI_MANAGED_PYTHON",
            "IDC_AI_EXTRA_SITE_PACKAGES", "VSE_AIPRO_ALLOW_SYSTEM_PYTHON",
        )
    }
    env.update({
        "IDC_AI_MANAGED_PYTHON": str(Path(sys.executable).resolve()),
        "LOCALAPPDATA": str(local_app),
        "APPDATA": str(roaming),
        "USERPROFILE": str(home),
        "HOME": str(home),
        "TEMP": str(temp),
        "TMP": str(temp),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    if extra_site is not None:
        env["IDC_AI_EXTRA_SITE_PACKAGES"] = str(extra_site)
    return env


def _run_node(script: Path, args: list[str], cwd: Path, env: dict[str, str]) -> tuple[int, str, str]:
    proc = subprocess.run(
        [_node_exe(), str(script), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        timeout=30,
    )
    return proc.returncode, proc.stdout.decode("utf-8"), proc.stderr.decode("utf-8", errors="replace")


def _png_dimensions(raw: bytes) -> tuple[int, int]:
    assert raw.startswith(b"\x89PNG\r\n\x1a\n")
    pos = 8
    chunks = {}
    while pos < len(raw):
        length, kind = struct.unpack_from(">I4s", raw, pos)
        payload = raw[pos + 8:pos + 8 + length]
        assert zlib.crc32(kind + payload) == struct.unpack_from(">I", raw, pos + 8 + length)[0]
        chunks[kind] = payload
        pos += 12 + length
    assert pos == len(raw)
    width, height, *_ = struct.unpack(">IIBBBBB", chunks[b"IHDR"])
    assert width == 720 and width * height <= 2_000_000
    return width, height


def _assert_no_temp_leaks(env: dict[str, str]) -> None:
    leaked = list(Path(env["TEMP"]).glob("vse-*"))
    assert leaked == [], f"Leaked temp dirs/files: {leaked}"


def _aipro_schema() -> dict:
    return json.loads((ROOT / "schemas/agent_cli_aipro_v1.schema.json").read_text(encoding="utf-8"))


def _v1_schema() -> dict:
    return json.loads((ROOT / "schemas/agent_cli_v1.schema.json").read_text(encoding="utf-8"))


# ── 1. 打包器隔离、防误删、原子回滚与 AST 闭包检查（P1-12 / P2-13） ─────────


def test_build_aipro_pkgs_isolation_guard_and_strict_ast(tmp_path, monkeypatch):
    # P1-12: 拒绝指向仓库根或源码子树，确保零误删
    with pytest.raises(ValueError, match="overlaps"):
        build_all(ROOT, repo=ROOT)
    with pytest.raises(ValueError, match="overlaps"):
        build_all(ROOT / "skills", repo=ROOT)
    with pytest.raises(ValueError, match="overlaps"):
        build_all(ROOT / "skills" / "vse-sign-daily", repo=ROOT)
    assert (ROOT / "skills/vse-sign-daily/SKILL.md").is_file()

    # 正常构建并验证文件、清单、SHA256 与 spec 叶模块一致
    dist_dir = build_all(tmp_path / "aipro_dist", repo=ROOT)
    for rel in (
        "skills/vse-sign-daily/SKILL.md",
        "skills/vse-sign-daily/scripts/vse_runtime.mjs",
        "skills/vse-sign-daily/scripts/vse_run.mjs",
        "skills/vse-sign-daily/BUNDLE_MANIFEST.json",
        "skills/vse-project-deliverables/SKILL.md",
        "skills/vse-project-deliverables/scripts/vse_runtime.mjs",
        "skills/vse-project-deliverables/scripts/vse_run.mjs",
        "skills/vse-project-deliverables/BUNDLE_MANIFEST.json",
        "workpackages/vse-sign-daily-digest/workpackage.json",
        "workpackages/vse-sign-daily-digest/scripts/vse_runtime.mjs",
        "workpackages/vse-sign-daily-digest/scripts/validate.mjs",
        "workpackages/vse-sign-daily-digest/scripts/selftest.mjs",
        "workpackages/vse-sign-daily-digest/BUNDLE_MANIFEST.json",
        "SHA256SUMS.txt",
    ):
        assert (dist_dir / rel).is_file(), rel

    spec_text = (ROOT / "VSE-WebUI.spec").read_text(encoding="utf-8")
    for leaf_name in LEAVES:
        assert f"_vse_agent_sign.{leaf_name}" in spec_text

    for core_dir in (
        dist_dir / "skills/vse-sign-daily/scripts/vse_core",
        dist_dir / "skills/vse-project-deliverables/scripts/vse_core",
        dist_dir / "workpackages/vse-sign-daily-digest/scripts/vse_core",
    ):
        verify_vse_core_isolation(core_dir)

    sums = (dist_dir / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
    assert len(sums) > 100
    for line in sums[:10]:
        digest, rel = line.split("  ", 1)
        assert hashlib.sha256((dist_dir / rel).read_bytes()).hexdigest() == digest

    # P2-13: 父包 __init__.py 存在时，仍必须拦截缺失子模块
    broken_core = tmp_path / "broken_core"
    shutil.copytree(dist_dir / "skills/vse-sign-daily/scripts/vse_core", broken_core)
    (broken_core / "services/probe_bad.py").write_text("import services.nonexistent_mod\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="unresolved internal module"):
        verify_vse_core_isolation(broken_core)
    (broken_core / "services/probe_bad.py").write_text("from services import nonexistent_sym\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="unresolved internal import"):
        verify_vse_core_isolation(broken_core)

    # P1-12: 构建中途失败不得破坏已有 dist_dir
    marker = dist_dir / "skills/vse-sign-daily/SKILL.md"
    before_bytes = marker.read_bytes()
    bad_repo = tmp_path / "bad_repo"
    bad_repo.mkdir()
    with pytest.raises(FileNotFoundError):
        build_all(dist_dir, repo=bad_repo)
    assert marker.read_bytes() == before_bytes

    # Distinct original bytes reveal partial publication even for identical build inputs.
    targets = [
        marker, dist_dir / "skills/vse-project-deliverables/SKILL.md",
        dist_dir / "workpackages/vse-sign-daily-digest/workpackage.json", dist_dir / "SHA256SUMS.txt",
    ]
    original = {p: f"original-{i}".encode() for i, p in enumerate(targets)}
    for p, body in original.items():
        p.write_bytes(body)
    replace = os.replace
    for failed_target in (targets[1].parent, targets[2].parent, targets[3]):
        def fail_one_swap(src, dst):
            if Path(dst) == failed_target and any(part.startswith(".aipro-build-") for part in Path(src).parts):
                raise OSError("injected bundle installation failure")
            return replace(src, dst)

        with monkeypatch.context() as patch:
            patch.setattr(os, "replace", fail_one_swap)
            with pytest.raises(OSError, match="injected bundle installation failure"):
                build_all(dist_dir, repo=ROOT)
        assert {p: p.read_bytes() for p in original} == original

    junction = tmp_path / "linked output"
    try:
        junction.symlink_to(dist_dir, target_is_directory=True)
    except OSError:
        return  # Windows hosts without symlink privileges still exercise rollback above.
    with pytest.raises(ValueError, match="unsafe bundle output path"):
        build_all(junction, repo=ROOT)


# ── 2. Skill 全量 Schema 校验、临时文件零残留、输出边界与运行时隔离（P0-1/2, P1-4/5/9） ─


def test_skill_runner_schema_cleanup_isolation_and_boundaries(tmp_path):
    pil = pytest.importorskip("PIL")
    jsonschema = pytest.importorskip("jsonschema")
    aipro_schema = _aipro_schema()
    v1_schema = _v1_schema()

    dist_dir = build_all(tmp_path / "aipro_dist", repo=ROOT)
    runner = dist_dir / "skills/vse-sign-daily/scripts/vse_run.mjs"
    work = tmp_path / "workspace"
    work.mkdir()
    env = _isolated_env(tmp_path, extra_site=Path(pil.__file__).resolve().parents[1])

    # P1-4: 在 cwd 与外部 PYTHONPATH 植入同名劫持包，验证被 -P 与环境剥离彻底忽略
    (work / "services" / "agent_cli").mkdir(parents=True)
    (work / "services" / "__init__.py").write_text("", encoding="utf-8")
    (work / "services" / "agent_cli" / "__init__.py").write_text("", encoding="utf-8")
    (work / "services" / "agent_cli" / "aipro.py").write_text("raise RuntimeError('HIJACKED_CWD')\n", encoding="utf-8")
    ext_hijack = tmp_path / "ext_hijack"
    (ext_hijack / "services" / "agent_cli").mkdir(parents=True)
    (ext_hijack / "services" / "__init__.py").write_text("", encoding="utf-8")
    (ext_hijack / "services" / "agent_cli" / "__init__.py").write_text("", encoding="utf-8")
    (ext_hijack / "services" / "agent_cli" / "aipro.py").write_text("raise RuntimeError('HIJACKED_PYPATH')\n", encoding="utf-8")
    env["PYTHONPATH"] = str(ext_hijack)

    # capabilities / help / help tir-report 均通过 AI-pro schema 且无 .pyout 残留
    for cmd in (["capabilities"], ["help"], ["help", "tir-report"]):
        code, out, err = _run_node(runner, cmd, work, env)
        assert code == 0 and not err, (cmd, out, err)
        assert len(out.splitlines()) == 1
        parsed = json.loads(out)
        jsonschema.validate(parsed, aipro_schema)
        assert parsed["data"]["schema"] == "agent_cli_aipro_v1.schema.json"
        _assert_no_temp_leaks(env)

    # 纯 v1 命令同时满足原 agent_cli_v1.schema.json
    c_v1, o_v1, e_v1 = _run_node(runner, [*BASE, "--fixture"], work, env)
    assert c_v1 == 0 and not e_v1
    jsonschema.validate(json.loads(o_v1), v1_schema)
    jsonschema.validate(json.loads(o_v1), aipro_schema)
    _assert_no_temp_leaks(env)

    # 9 件完整产物通过 AI-pro schema、SHA-256 及高清中文 PNG 校验
    code, out, err = _run_node(
        runner,
        [*BASE, "--fixture", "--charts", "--eml", "--remind", "--summary-md", "--out-dir", "out1"],
        work,
        env,
    )
    assert code == 0 and not err, (out, err)
    assert len(out.splitlines()) == 1
    reply = json.loads(out)
    jsonschema.validate(reply, aipro_schema)
    _assert_no_temp_leaks(env)

    out1 = work / "out1"
    expected_names = {
        "external.svg", "sections.svg", "approval.svg",
        "external.png", "sections.png", "approval.png",
        "report.eml", "3D单签署进展汇总.md", "remind.txt",
    }
    assert {p.name for p in out1.iterdir()} == expected_names
    for item in reply["artifacts"]:
        raw = (work / item["relativePath"]).read_bytes()
        assert len(raw) == item["bytes"]
        assert hashlib.sha256(raw).hexdigest() == item["sha256"]
        if item["mime"] == "image/svg+xml":
            assert ElementTree.fromstring(raw).tag.endswith("}svg")
        elif item["mime"] == "image/png":
            _png_dimensions(raw)

    msg = BytesParser(policy=policy.default).parsebytes((out1 / "report.eml").read_bytes())
    assert msg["X-Unsent"] == "1"
    html = msg.get_body(("html",)).get_content()
    cids = set(re.findall(r"cid:(sd-[\w-]+)", html))
    pngs = {
        part["Content-ID"].strip("<>"): part.get_payload(decode=True)
        for part in msg.walk() if part.get_content_type() == "image/png"
    }
    assert cids and cids == pngs.keys()
    for img_bytes in pngs.values():
        _png_dimensions(img_bytes)

    # 仅 MD + remind 也通过 schema
    c_md, o_md, e_md = _run_node(
        runner, [*BASE, "--fixture", "--summary-md", "--remind", "--out-dir", "out_md"], work, env,
    )
    assert c_md == 0 and not e_md
    jsonschema.validate(json.loads(o_md), aipro_schema)
    assert {p.name for p in (work / "out_md").iterdir()} == {"3D单签署进展汇总.md", "remind.txt"}
    _assert_no_temp_leaks(env)

    # P0-2: 已有目标目录不得被覆盖且保留原字节
    sentinel = out1 / "remind.txt"
    before_remind = sentinel.read_bytes()
    c_dup, o_dup, _ = _run_node(
        runner, [*BASE, "--fixture", "--remind", "--out-dir", "out1"], work, env,
    )
    assert c_dup == 21
    parsed_dup = json.loads(o_dup)
    assert parsed_dup["error"]["code"] == "output_exists"
    jsonschema.validate(parsed_dup, aipro_schema)
    assert sentinel.read_bytes() == before_remind
    _assert_no_temp_leaks(env)

    # P0-2: 受保护路径（skills/）与越界（../escape）拒绝
    for bad_out in ("../escape", "skills/bad"):
        c_bad, o_bad, _ = _run_node(
            runner, [*BASE, "--fixture", "--remind", "--out-dir", bad_out], work, env,
        )
        assert c_bad == 21
        parsed_bad = json.loads(o_bad)
        assert parsed_bad["error"]["code"] == "unsafe_path"
        jsonschema.validate(parsed_bad, aipro_schema)
        _assert_no_temp_leaks(env)

    # P1-9: 扩展参数冲突/越界必须走标准 invalid_request(21) 而非 python_exec_failed(70)
    for bad_args, exp_code in (
        ([*BASE, "--fixture", "--rich-png", "--no-rich-png"], "artifact_options"),
        ([*BASE, "--fixture", "--remind", "--remind-limit", "99999", "--out-dir", "x"], "invalid_limit"),
    ):
        c_flag, o_flag, e_flag = _run_node(runner, bad_args, work, env)
        assert c_flag == 21, (bad_args, o_flag, e_flag)
        parsed_flag = json.loads(o_flag)
        assert parsed_flag["error"]["code"] == exp_code
        jsonschema.validate(parsed_flag, aipro_schema)
        assert e_flag.startswith("IDC_INPUT_ERROR:")
        assert "Traceback" not in e_flag
        _assert_no_temp_leaks(env)

    # P1-4: 托管 Python 路径不存在时 fail-closed，不静默回退系统 python
    bad_py_env = dict(env)
    bad_py_env["IDC_AI_MANAGED_PYTHON"] = str(tmp_path / "no_such_python.exe")
    c_py, o_py, _ = _run_node(runner, ["capabilities"], work, bad_py_env)
    assert c_py == 70
    parsed_py = json.loads(o_py)
    assert parsed_py["error"]["code"] == "managed_python_missing"
    jsonschema.validate(parsed_py, aipro_schema)

    # 2026-11-26 C1 实机回归：未设 IDC_AI_MANAGED_PYTHON 时须自动探测 components/python-core/<ver>/python.exe
    if os.name == "nt":
        auto_env = {k: v for k, v in env.items() if k != "IDC_AI_MANAGED_PYTHON"}
        py_core_dir = Path(auto_env["LOCALAPPDATA"]) / "idc_ai_pro" / "runtime" / "components" / "python-core" / "3.12.14-test"
        py_core_dir.mkdir(parents=True, exist_ok=True)
        # 在本地用指向当前解释器的硬链接或 cmd 包装不可跨卷，直接验证不存在时才报错、存在有效目录时命中
        (py_core_dir / "python.exe").write_bytes(b"")
        c_hit, o_hit, _ = _run_node(runner, ["capabilities"], work, auto_env)
        assert c_hit == 70 and json.loads(o_hit)["error"]["code"] == "python_exec_failed"

    # 2026-11-26 C1 图表视觉回归：相邻单柱分组标题不得横向重叠
    from services.agent_cli.charts import _caption_width, _groups, layout
    two_narrow = _groups([
        {"group": "总体工程", "special": False, "personTimes": 1, "flows": 1, "people": 1, "bars": [{"label": "演示丙", "count": 1}]},
        {"group": "加签（区域未知）", "special": True, "personTimes": 1, "flows": 1, "people": 1, "bars": [{"label": "演示戊", "count": 1}]},
    ])
    narrow_model = layout(two_narrow, ("#3370ff", "#3370ff"))
    assert len(narrow_model.captions) == 2
    x1, y1, *_ = narrow_model.captions[0]
    x2, y2, *_ = narrow_model.captions[1]
    assert y1 == y2 and x2 >= x1 + _caption_width(two_narrow[0], False)


# ── 3. 离线 .txt/.xlsx 与受保护输入边界（明文离线版） ─────────────────────────


def test_offline_workbooks_and_protected_input_boundary(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    aipro_schema = _aipro_schema()

    dist_dir = build_all(tmp_path / "aipro_dist", repo=ROOT)
    runner = dist_dir / "skills/vse-sign-daily/scripts/vse_run.mjs"
    work = tmp_path / "workspace"
    work.mkdir()

    from services.agent_cli.sign_fixture import fixture

    source, _, _ = fixture(date.fromisoformat(DATE))
    headers = official_contract_headers("data_model")
    write_txt(work / "report.txt", source.records, "utf-16")
    _build_plain_xlsx(work / "report.xlsx", headers, source.records)

    env = _isolated_env(tmp_path)
    c_txt, o_txt, e_txt = _run_node(runner, [*BASE, "--input-file", "report.txt"], work, env)
    c_xls, o_xls, e_xls = _run_node(runner, [*BASE, "--input-file", "report.xlsx"], work, env)
    assert c_txt == 0 and c_xls == 0, (e_txt, e_xls)
    d_txt = json.loads(o_txt)["data"]
    d_xls = json.loads(o_xls)["data"]
    jsonschema.validate(json.loads(o_xls), aipro_schema)
    assert d_xls["summary"] == d_txt["summary"]
    assert d_xls["ownerGroups"] == d_txt["ownerGroups"]
    _, baseline, _ = fixture(date.fromisoformat(DATE))
    write_txt(work / "baseline data.txt", baseline.baseline.records, "utf-16")
    opts = ["--baseline-txt", "baseline data.txt", "--baseline-date", "2026-11-23"]
    rc_xls, progress_xls, _ = _run_node(runner, [*BASE, "--input-file", "report.xlsx", *opts], work, env)
    rc_txt, progress_txt, _ = _run_node(runner, [*BASE, "--input-txt", "report.txt", *opts], work, env)
    assert rc_xls == rc_txt == 0
    progress = json.loads(progress_xls)["data"]["progress"]
    assert progress == json.loads(progress_txt)["data"]["progress"]
    assert progress["baseDate"] == "2026-11-23" and progress["regressCount"] == 1

    routing_args = ["sign-daily", "show", "--project", "tir-report", "--business-date", DATE, "--fixture"]
    rc_routing, routing, _ = _run_node(runner, routing_args, work, env)
    route = json.loads(routing)
    assert rc_routing == 21 and route["command"] == "sign-daily.show"
    assert route["error"]["code"] == "fixture_project"
    invalid_temp = tmp_path / "temp is a file"
    invalid_temp.touch()
    temp_env = {**env, "TMP": str(invalid_temp), "TEMP": str(invalid_temp), "TMPDIR": str(invalid_temp)}
    rc_temp, failure, err_temp = _run_node(runner, ["capabilities"], work, temp_env)
    error_envelope = json.loads(failure)
    jsonschema.validate(error_envelope, aipro_schema)
    assert rc_temp == 70 and error_envelope["error"]["code"] == "unexpected_error" and not err_temp
    _assert_no_temp_leaks(env)

    # 加密容器：默认阻断（protected_workbook），同时不再接受旧 --allow-excel-com 开关
    encrypted = work / "encrypted.xlsx"
    encrypted.write_bytes(ENCRYPTED_CONTAINER_SIGNATURES[0] + b"\x00" * 1024)
    c_enc, o_enc, _ = _run_node(runner, [*BASE, "--input-file", "encrypted.xlsx"], work, env)
    assert c_enc == 13
    parsed_enc = json.loads(o_enc)
    assert parsed_enc["error"]["code"] == "protected_workbook"
    jsonschema.validate(parsed_enc, aipro_schema)

    for args in (
        [*BASE, "--input-file", "report.xlsx", "--baseline-file", "encrypted.xlsx", "--baseline-date", "2026-11-23"],
        [*BASE, "--input-file", "encrypted.xlsx", "--allow-excel-com"],
    ):
        code, output, _ = _run_node(runner, args + ["--charts", "--out-dir", "blocked-output"], work, env)
        assert code in (13, 21)
        jsonschema.validate(json.loads(output), aipro_schema)
        assert not (work / "blocked-output").exists()


def test_embedded_ibom_current_and_baseline_workbooks(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    pil = pytest.importorskip("PIL")

    dist = build_all(tmp_path / "dist", repo=ROOT)
    runner = dist / "skills/vse-sign-daily/scripts/vse_run.mjs"
    env = _isolated_env(tmp_path, extra_site=Path(pil.__file__).resolve().parents[1])
    header = ["序号", *official_contract_headers("data_model")[1:]]
    rows = [
        {"流水单号": f"DEMO-{i}", "零件号": f"P-{i}", "项目/车型": "DEMO-A", "序号": i,
         "状态": status, "申请日期": DATE, "造型": "合成甲", "车身": "合成甲" if status == "已发布" else "合成甲(未签)",
         "加签人员": "合成乙", "待审批人员": "合成甲" if status == "审批中" else "", "应签人数": 99, "已签人数": 0}
        for i, status in enumerate(("草稿", "退回", "审批中", "已发布", "取消"), 1)
    ]
    rows.append({**rows[0], "零件号": "P-extra", "应签人数": 98})
    baseline = [{**row, "车身": "合成甲"} for row in rows]
    for suffix, other in (("xlsx", "txt"), ("txt", "xlsx")):
        for label, records, ext in (("current", rows, suffix), ("base", baseline, other)):
            path = tmp_path / f"{label}.{ext}"
            if ext == "xlsx":
                _build_plain_xlsx(path, header, records)
            else:
                write_txt(path, records, headers=header)
        flags = [*BASE, "--input-file", f"current.{suffix}", "--baseline-file", f"base.{other}",
                 "--baseline-date", "2026-11-23", "--charts", "--summary-md", "--remind", "--out-dir", suffix]
        rc, stdout, stderr = _run_node(runner, flags, tmp_path, env)
        reply = json.loads(stdout)
        assert rc == 0 and not stderr, reply.get("error")
        jsonschema.validate(reply, _aipro_schema())
        data = reply["data"]
        assert reply["schemaVersion"] == "1.0"
        assert data["provenance"]["sourceCounts"] == {"tdc": 0, "ibom": 4}
        assert data["summary"]["total"]["flows"] == 4
        assert float(data["summary"]["total"]["totalRate"]) == 75
        assert float(data["baseline"]["total"]["totalRate"]) == 100
        assert data["gates"]["statusBlocked"] is False
        outputs = tmp_path / suffix
        assert {p.name for p in outputs.iterdir()} == {
            "external.svg", "sections.svg", "approval.svg", "external.png", "sections.png", "approval.png",
            "3D单签署进展汇总.md", "remind.txt",
        }
        assert "单源 iBOM（4 份" in (outputs / "3D单签署进展汇总.md").read_text(encoding="utf-8")
        for png in outputs.glob("*.png"):
            _png_dimensions(png.read_bytes())

    # WorkPackage 阶段①③ 端到端兼容 iBOM 47 列明文 .xlsx
    wp_dir = dist / "workpackages/vse-sign-daily-digest"
    wp_out = tmp_path / "wp_ibom"
    wp_out.mkdir()
    wp_req = tmp_path / "wp_ibom_extract.request.json"
    wp_res = tmp_path / "wp_ibom_extract.result.json"
    wp_req.write_text(json.dumps({
        "runId": "run-ibom-1",
        "candidateDir": str(wp_out),
        "input": {"inputValues": {"data_source_mode": "file", "project": "DEMO-A", "business_date": DATE}},
        "inputSnapshots": [{"role": "report_file", "snapshotPath": str(tmp_path / "current.xlsx")}],
    }), encoding="utf-8")
    rc_w1, _, err_w1 = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs", ["--request", str(wp_req), "--result", str(wp_res)], wp_dir, env,
    )
    assert rc_w1 == 0, err_w1
    sign_doc = json.loads((wp_out / "sign_report.json").read_text(encoding="utf-8"))
    assert sign_doc["data"]["provenance"]["sourceCounts"] == {"tdc": 0, "ibom": 4}
    wp_rreq = tmp_path / "wp_ibom_render.request.json"
    wp_rres = tmp_path / "wp_ibom_render.result.json"
    wp_rreq.write_text(json.dumps({
        "runId": "run-ibom-1",
        "candidateDir": str(wp_out),
        "priorArtifacts": [_prior(wp_out / "sign_report.json")],
    }), encoding="utf-8")
    rc_w3, _, err_w3 = _run_node(
        wp_dir / "scripts/render_sign_run.mjs", ["--request", str(wp_rreq), "--result", str(wp_rres)], wp_dir, env,
    )
    assert rc_w3 == 0, err_w3
    assert "单源 iBOM（4 份" in (wp_out / "3D单签署进展汇总.md").read_text(encoding="utf-8")

    # verify_ibom_connector_xlsx.mjs 在打包目录中脱敏核验
    verifier = dist / "verify_ibom_connector_xlsx.mjs"
    shutil.copyfile(ROOT / "tools/aipro/verify_ibom_connector_xlsx.mjs", verifier)
    rc_v, out_v, err_v = _run_node(
        verifier, ["--file", str(tmp_path / "current.xlsx"), "--smart-query-total", "5", "--json"], dist, env,
    )
    assert rc_v == 0 and not err_v, (out_v, err_v)
    ver_json = json.loads(out_v)
    assert ver_json["ok"] is True and ver_json["sourceVariant"] == "ibom"
    assert ver_json["columns"] == 47 and ver_json["rows"] == 6 and ver_json["distinctNonEmptySerialCount"] == 5
    assert ver_json["reconciledWithUpstream"] is True
    # 不传上游总数时明确标记未对账，但仍校验 variant==ibom 且去重单数>0
    rc_unrec, out_unrec, _ = _run_node(verifier, ["--file", str(tmp_path / "current.xlsx")], dist, env)
    assert rc_unrec == 0 and json.loads(out_unrec)["reconciledWithUpstream"] is False
    # P1 假阳性修复：合法 TDC 文件与 0 单号 iBOM 文件一律拒绝
    tdc_xlsx = tmp_path / "valid_tdc.xlsx"
    _build_plain_xlsx(tdc_xlsx, official_contract_headers("data_model"), rows)
    rc_tdc_v, out_tdc_v, _ = _run_node(verifier, ["--file", str(tdc_xlsx)], dist, env)
    assert rc_tdc_v == 21 and json.loads(out_tdc_v)["error"] == "not_ibom_variant"
    empty_serial_xlsx = tmp_path / "empty_serial_ibom.xlsx"
    _build_plain_xlsx(empty_serial_xlsx, header, [{**rows[0], "流水单号": ""}])
    rc_zero_v, out_zero_v, _ = _run_node(verifier, ["--file", str(empty_serial_xlsx)], dist, env)
    assert rc_zero_v == 21 and json.loads(out_zero_v)["error"] == "no_serial_rows"

    rc_bad_tot, out_bad_tot, _ = _run_node(
        verifier, ["--file", str(tmp_path / "current.xlsx"), "--smart-query-total", "999"], dist, env,
    )
    assert rc_bad_tot == 21 and json.loads(out_bad_tot)["ok"] is False
    enc_xlsx = tmp_path / "enc.xlsx"
    enc_xlsx.write_bytes(ENCRYPTED_CONTAINER_SIGNATURES[0] + b"\x00" * 1024)
    rc_enc, out_enc, _ = _run_node(verifier, ["--file", str(enc_xlsx)], dist, env)
    assert rc_enc == 21 and json.loads(out_enc)["error"] == "invalid_or_protected_workbook"

    # P1: iBOM 同单多行签署状态冲突（交换行序一致阻断）
    conflict_r1 = {**rows[2], "零件号": "P-C1", "车身": "合成甲", "待审批人员": ""}
    conflict_r2 = {**rows[2], "零件号": "P-C2", "车身": "合成甲(未签)", "待审批人员": "合成甲"}
    for idx, ordered in enumerate(([conflict_r1, conflict_r2], [conflict_r2, conflict_r1])):
        cpath = tmp_path / f"conflict_{idx}.xlsx"
        _build_plain_xlsx(cpath, header, ordered)
        rc_cf, out_cf, _ = _run_node(
            runner, [*BASE, "--input-file", cpath.name, "--summary-md", "--out-dir", f"cf_{idx}"], tmp_path, env,
        )
        rep_cf = json.loads(out_cf)
        assert rc_cf == 13 and rep_cf["error"]["code"] == "gate_unverified"
        assert not (tmp_path / f"cf_{idx}").exists()
        jsonschema.validate(rep_cf, _aipro_schema())

    for target, malformed in (("current.xlsx", header[:-1]), ("base.txt", [*header[:4], header[5], header[4], *header[6:]])):
        path = tmp_path / target
        if path.suffix == ".xlsx":
            _build_plain_xlsx(path, malformed, rows)
            args = [*BASE, "--input-file", target]
        else:
            write_txt(path, rows, headers=malformed)
            args = [*BASE, "--input-file", "current.txt", "--baseline-file", target, "--baseline-date", "2026-11-23"]
        code, output, _ = _run_node(runner, [*args, "--summary-md", "--out-dir", "invalid"], tmp_path, env)
        assert code == 21 and not (tmp_path / "invalid").exists()
        jsonschema.validate(json.loads(output), _aipro_schema())


def _install_sign_plugin_tree(target_dir: Path, version: str | None = None) -> None:
    src = ROOT / "plugins" / "sign_daily"
    (target_dir / "seeds").mkdir(parents=True, exist_ok=True)
    for rel in (*CORE_FILES, "plugin.json"):
        shutil.copyfile(src / rel, target_dir / rel)
    if version is not None:
        meta = json.loads((target_dir / "plugin.json").read_text(encoding="utf-8"))
        meta["version"] = version
        (target_dir / "plugin.json").write_text(json.dumps(meta), encoding="utf-8")


def _write_deploy_manifest(program_root: Path) -> None:
    entries = []
    for rel in CORE_FILES:
        raw = (program_root / "plugins" / "sign_daily" / rel).read_bytes()
        entries.append({"path": f"plugins/sign_daily/{rel}", "sha256": hashlib.sha256(raw).hexdigest()})
    (program_root / "MANIFEST.json").write_text(json.dumps({"files": entries}), encoding="utf-8")


def test_v2_producer_matrix_empty_charts_55_sections_and_tir_security(tmp_path, monkeypatch):
    pil = pytest.importorskip("PIL")
    jsonschema = pytest.importorskip("jsonschema")
    aipro_schema = _aipro_schema()

    dist_dir = build_all(tmp_path / "aipro_dist", repo=ROOT)
    sign_runner = dist_dir / "skills/vse-sign-daily/scripts/vse_run.mjs"
    deliv_runner = dist_dir / "skills/vse-project-deliverables/scripts/vse_run.mjs"
    work = tmp_path / "workspace"
    work.mkdir()
    env = _isolated_env(tmp_path, extra_site=Path(pil.__file__).resolve().parents[1])

    # ── (A) 便携纯数据目录：允许读取但带 producer_unverified 告警，同时测 empty+chart(P1-6) 与 TIR(P1-8)
    portable_root = Path(env["LOCALAPPDATA"]) / "VSE-Toolbox"
    form_database(portable_root.parent, "tdc_sor", [])
    shutil.move(str(portable_root.parent / "root"), str(portable_root))
    db_path = archive(portable_root)
    save(db_path, configured_report())
    with closing(sqlite3.connect(db_path)) as db:
        db.executescript("""
            CREATE TABLE project_status_phases(id,display_name,status,start_date,end_date,
                overall_progress,planned_progress,updated_at);
            INSERT INTO project_status_phases VALUES ('VPI-T2','DEMO-A','进行中','2026-11-01','2026-12-30',40,50,'2026-11-24T01:00:00Z');
            CREATE TABLE project_status_milestones(id,phase_id,name,milestone_date,status,type,sort_order);
            CREATE TABLE project_status_deliverables(id,phase_id,name,source,status,progress,planned_date,actual_date,sort_order);
            INSERT INTO project_status_deliverables VALUES ('VPI-T2-D2','VPI-T2','SOR','TDC','进行中',20,'2026-12-01',NULL,0);
        """)
        db.commit()

    before_db = db_path.read_bytes()
    c1, o1, e1 = _run_node(sign_runner, [*BASE], work, env)
    assert c1 == 0 and not e1, (o1, e1)
    r1 = json.loads(o1)
    jsonschema.validate(r1, aipro_schema)
    assert "producer_unverified" in r1["meta"]["warnings"]

    # P1-6: empty 响应带 --chart --out-dir 必须实际发布工件并验证 SHA-256
    c_emp, o_emp, e_emp = _run_node(
        deliv_runner,
        ["deliverable-forms", "query", "--form", "tdc_sor", "--chart", "risk", "--out-dir", "empty_chart"],
        work,
        env,
    )
    assert c_emp == 10 and not e_emp, (o_emp, e_emp)
    r_emp = json.loads(o_emp)
    assert r_emp["status"] == "empty"
    jsonschema.validate(r_emp, aipro_schema)
    assert len(r_emp["artifacts"]) == 2
    for art in r_emp["artifacts"]:
        raw = (work / art["relativePath"]).read_bytes()
        assert len(raw) == art["bytes"] and hashlib.sha256(raw).hexdigest() == art["sha256"]
    _assert_no_temp_leaks(env)

    # P1-8: TIR 完整性核验 + 嵌套元数据白名单脱敏
    exports_dir = portable_root / "data" / "output" / "exports"
    tir_rel = "finereport/tir_brief/2026-11-24/1/TIR数据简表.xlsx"
    man_rel = "finereport/tir_brief/2026-11-24/1/tir_brief-manifest.json"
    xlsx_path = exports_dir / tir_rel
    man_path = exports_dir / man_rel
    xlsx_path.parent.mkdir(parents=True, exist_ok=True)
    xlsx_bytes = b"PK\x03\x04dummy-tir-xlsx"
    xlsx_sha = hashlib.sha256(xlsx_bytes).hexdigest()
    xlsx_path.write_bytes(xlsx_bytes)
    runs_dir = portable_root / "data" / "plugins" / "tir-report" / "runs" / "2026-11-24"
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_file = runs_dir / "tir_DEMO-A_20261101-20261124_1234abcd.json"
    run_payload = {
        "ok": True,
        "day": "2026-11-24",
        "runId": 1,
        "filters": {"project": "DEMO-A", "department": "车体工程", "section": "", "startDate": "2026-11-01", "endDate": "2026-11-24"},
        "relativePath": tir_rel,
        "manifestPath": man_rel,
        "fileName": "TIR数据简表.xlsx",
        "rows": 18,
        "bytes": len(xlsx_bytes),
        "sha256": xlsx_sha,
        "headerCheck": {
            "ok": True, "columns": 50,
            "missing": [r"C:\secret\leak.txt", "13800138000"],
            "extra": ["正常列"],
            "rawDump": "SHOULD_BE_STRIPPED",
        },
        "finishedAt": "2026-11-24T08:15:00",
    }
    run_file.write_text(json.dumps(run_payload), encoding="utf-8")

    # 缺关键字段的 manifest -> manifestParsed=True 但 manifestIntact=False
    man_path.write_text(json.dumps({"bookkeeping": {"headerColumns": 50, "extraSecret": "NOPE"}}), encoding="utf-8")
    c_t1, o_t1, _ = _run_node(deliv_runner, ["tir-report", "show", "--project", "DEMO-A"], work, env)
    assert c_t1 == 0
    r_t1 = json.loads(o_t1)
    jsonschema.validate(r_t1, aipro_schema)
    assert r_t1["data"]["manifestParsed"] is True and r_t1["data"]["manifestIntact"] is False
    assert "SHOULD_BE_STRIPPED" not in o_t1 and "NOPE" not in o_t1
    assert r"C:\secret\leak.txt" not in o_t1 and "13800138000" not in o_t1

    # 完整一致的 manifest -> manifestIntact=True & artifactIntact=True
    man_path.write_text(json.dumps({
        "recordCount": 18,
        "filters": run_payload["filters"],
        "bookkeeping": {
            "headerColumns": 50,
            "headerMatchesContract": True,
            "workbookBytes": len(xlsx_bytes),
            "workbookSha256": xlsx_sha,
            "leakField": "MUST_NOT_PASS",
        },
    }), encoding="utf-8")
    c_t2, o_t2, _ = _run_node(deliv_runner, ["tir-report", "show", "--project", "DEMO-A"], work, env)
    assert c_t2 == 0
    r_t2 = json.loads(o_t2)
    jsonschema.validate(r_t2, aipro_schema)
    assert r_t2["data"]["artifactIntact"] is True and r_t2["data"]["manifestIntact"] is True
    assert "MUST_NOT_PASS" not in o_t2
    assert db_path.read_bytes() == before_db
    base_man = json.loads(man_path.read_text(encoding="utf-8"))
    for bad_filters in (
        None,
        {k: v for k, v in run_payload["filters"].items() if k != "section"},
        {**run_payload["filters"], "section": None},
        {**run_payload["filters"], "extra": ""},
    ):
        mutated = json.loads(json.dumps(base_man))
        if bad_filters is None:
            del mutated["filters"]
        else:
            mutated["filters"] = bad_filters
        man_path.write_text(json.dumps(mutated), encoding="utf-8")
        rc_missing, missing, _ = _run_node(deliv_runner, ["tir-report", "show", "--project", "DEMO-A"], work, env)
        assert rc_missing == 0 and json.loads(missing)["data"]["manifestIntact"] is False

    from services.agent_cli import aipro
    from services.agent_cli.contract import Failure, Root as CliRoot

    (runs_dir / "tir_DEMO-A_20261101-20261124_00000001.json").write_bytes(run_file.read_bytes())
    for limit, value in (("_TIR_MAX_RUN_FILES", 1), ("_TIR_MAX_SCAN_BYTES", run_file.stat().st_size)):
        with monkeypatch.context() as patch:
            patch.setattr(aipro, limit, value)
            with pytest.raises(Failure, match="input_budget_exceeded") as exc:
                aipro._tir_show(CliRoot(str(portable_root), None), "DEMO-A", None)
            assert exc.value.status == "blocked"
    (runs_dir.parent / "2026-11-23").mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(aipro, "_TIR_MAX_DAY_DIRS", 1)
        with pytest.raises(Failure, match="input_budget_exceeded"):
            aipro._tir_show(CliRoot(str(portable_root), None), "DEMO-A", None)

    # ── (B) P1-7: v2 安装布局（main + p1 子项目、boot.json、MANIFEST、补丁版本比较）
    v2_root = tmp_path / "v2_install"
    (v2_root / "state").mkdir(parents=True)
    (v2_root / "state" / "projects.json").write_text(json.dumps({
        "active": "main",
        "projects": [{"id": "main", "name": "主项目"}, {"id": "p1", "name": "子项目1"}],
    }), encoding="utf-8")
    (v2_root / "state" / "boot.json").write_text(json.dumps({"app": {"current": "2.0.0", "trial": None}}), encoding="utf-8")
    save(archive(v2_root), configured_report())
    (v2_root / "projects" / "p1").mkdir(parents=True, exist_ok=True)
    save(archive(v2_root / "projects" / "p1"), configured_report())
    prog_root = v2_root / "app" / "2.0.0"
    _install_sign_plugin_tree(prog_root / "plugins" / "sign_daily")
    _write_deploy_manifest(prog_root)

    # 通过 --data-root 指向子项目 p1，自动反推 install_root 并校验 app/2.0.0 生产者
    c_p1, o_p1, e_p1 = _run_node(
        sign_runner, ["--data-root", str(v2_root / "projects" / "p1"), *BASE], work, env,
    )
    assert c_p1 == 0 and not e_p1, (o_p1, e_p1)
    assert "producer_unverified" not in json.loads(o_p1)["meta"]["warnings"]

    # 篡改 app/2.0.0 下插件源码 -> 必须拦断 sign_version_mismatch
    (prog_root / "plugins" / "sign_daily" / "rules.py").write_bytes(b"TAMPERED")
    c_tamper, o_tamper, _ = _run_node(
        sign_runner, ["--data-root", str(v2_root / "projects" / "p1"), *BASE], work, env,
    )
    assert c_tamper == 13 and json.loads(o_tamper)["error"]["code"] == "sign_version_mismatch"

    # 恢复随包为旧版本 0.1.0，但安装一个 0.2.0 的坏补丁（低于消费者版本但高于随包版本）：宿主实际运行 0.2.0 补丁 -> 必须拦断！
    _install_sign_plugin_tree(prog_root / "plugins" / "sign_daily", version="0.1.0")
    _write_deploy_manifest(prog_root)
    p1_updates = v2_root / "projects" / "p1" / "data" / "plugin-updates"
    patch_dir = p1_updates / "installed" / "sign-daily" / "0.2.0"
    _install_sign_plugin_tree(patch_dir, version="0.2.0")
    (patch_dir / "scheduled.py").write_bytes(b"DIFFERENT_PATCH_PRODUCER")
    (p1_updates / "active.json").write_text(json.dumps({"plugins": {"sign-daily": {"version": "0.2.0"}}}), encoding="utf-8")
    c_patch, o_patch, _ = _run_node(
        sign_runner, ["--data-root", str(v2_root / "projects" / "p1"), *BASE], work, env,
    )
    assert c_patch == 13 and json.loads(o_patch)["error"]["code"] == "sign_version_mismatch"

    patch_manifest = patch_dir / "plugin.json"
    patch_metadata = json.loads(patch_manifest.read_text(encoding="utf-8"))
    patch_manifest.unlink()
    p1_args = ["--data-root", str(v2_root / "projects" / "p1"), *BASE]
    rc_fallback, fallback, _ = _run_node(sign_runner, p1_args, work, env)
    assert rc_fallback == 0 and "producer_unverified" not in json.loads(fallback)["meta"]["warnings"]
    patch_metadata["version"] = "0.1.0"
    patch_manifest.write_text(json.dumps(patch_metadata), encoding="utf-8")
    rc_disagree, disagree, _ = _run_node(sign_runner, p1_args, work, env)
    assert rc_disagree == 13 and json.loads(disagree)["error"]["code"] == "sign_version_mismatch"

    # v2 缺少 app/ 且无有效补丁 -> 不可无证据放行
    shutil.rmtree(v2_root / "app")
    shutil.rmtree(p1_updates)
    c_noapp, o_noapp, _ = _run_node(
        sign_runner, ["--data-root", str(v2_root / "projects" / "p1"), *BASE], work, env,
    )
    assert c_noapp == 13 and json.loads(o_noapp)["error"]["code"] == "sign_version_mismatch"

    # ── (C) P2-14: SVG 与 PNG 共用 bundle.groups（即使超过 50 科也不受 sectionDistribution 截断影响）
    sec_rows = [
        ([], {"section": "车身科", "model": "DEMO-A"}, {"overdueState": "on_time"}),
        ([], {"section": "车体科", "model": "DEMO-A"}, {"overdueState": "on_time"}),
        ([], {"section": "内饰科", "model": "DEMO-A"}, {"overdueState": "overdue"}),
    ]
    sec_root = form_database(tmp_path / "sec_chart", "aras_paa", sec_rows)
    c_s, o_s, e_s = _run_node(
        deliv_runner,
        ["--data-root", str(sec_root), "deliverable-forms", "query", "--form", "aras_paa", "--chart", "section", "--out-dir", "sec_out"],
        work,
        env,
    )
    assert c_s == 0 and not e_s, (o_s, e_s)
    svg_root = ElementTree.fromstring((work / "sec_out" / "section.svg").read_bytes())
    _, png_h = _png_dimensions((work / "sec_out" / "section.png").read_bytes())
    assert png_h == int(svg_root.attrib["height"])

    # 验证超过 50 项时 distribution_bundle.groups 与 render_distribution_png 保持同源高度一致
    from services.agent_cli.artifacts import Output
    from services.agent_cli.charts import distribution_bundle
    from services.agent_cli.contract import result as cli_result
    from services.agent_cli.aipro import render_distribution_png

    full_55 = [("科室", [(f"科室{i:02d}", i + 1) for i in range(55)])]
    rep_55 = cli_result("deliverable-forms.query", "sqlite", {})
    bundle_55 = distribution_bundle(rep_55, Output(work / "s55", "s55"), "section", full_55)
    assert bundle_55.groups is not None and len(bundle_55.groups[0][1]) == 55
    svg_55_h = int(ElementTree.fromstring(bundle_55.files["section"]).attrib["height"])
    png_55_bytes = render_distribution_png("section", bundle_55.groups)
    assert png_55_bytes is not None
    _, png_55_h = _png_dimensions(png_55_bytes)
    assert png_55_h == svg_55_h


# ── 5. WorkPackage 跨阶段门禁、非覆盖回滚、去重人数/紧急优先/AI 清洗与严格 validate（P0-2/3, P1-11, P2-15） ─


def test_workpackage_gates_sanitization_rollback_and_strict_validate(tmp_path):
    from services.agent_cli.aipro import _canonical_sha256, render_sign_markdown, render_sign_remind

    dist_dir = build_all(tmp_path / "aipro_dist", repo=ROOT)
    wp_dir = dist_dir / "workpackages/vse-sign-daily-digest"
    env = _isolated_env(tmp_path)

    # 正常 validate + selftest（规则兜底与 AI 口径）
    c_val, o_val, e_val = _run_node(wp_dir / "scripts/validate.mjs", [], wp_dir, env)
    assert c_val == 0 and "结构自检通过" in o_val, (o_val, e_val)

    out_a = tmp_path / "wp_out_a"
    c_a, o_a, e_a = _run_node(wp_dir / "scripts/selftest.mjs", ["--fixture", "--out", str(out_a)], wp_dir, env)
    assert c_a == 0 and "全部产物校验通过" in o_a, (o_a, e_a)
    assert "规则兜底" in (out_a / "render.result.json").read_text(encoding="utf-8")
    assert json.loads((out_a / "nudge_plan_verified.json").read_text(encoding="utf-8")) == {
        "source": "规则兜底", "plan": None,
    }
    _assert_no_temp_leaks(env)
    unmanaged_env = {**env, "VSE_AIPRO_ALLOW_SYSTEM_PYTHON": "1"}
    del unmanaged_env["IDC_AI_MANAGED_PYTHON"]
    rc_unmanaged, stdout_unmanaged, stderr_unmanaged = _run_node(
        wp_dir / "scripts/selftest.mjs", ["--fixture", "--out", str(tmp_path / "unmanaged")], wp_dir, unmanaged_env,
    )
    assert rc_unmanaged == 1 and "managed_python_missing" in stdout_unmanaged + stderr_unmanaged

    out_b = tmp_path / "wp_out_b"
    out_b.mkdir()
    sentinel = out_b / "sign_report.json"
    sentinel.write_bytes(b"existing file")
    dirty_sample = tmp_path / "dirty-nudge.json"
    sample = json.loads((wp_dir / "examples/nudge_plan.sample.json").read_text(encoding="utf-8"))
    sample["overall"] = r"联系 C:\private\notes.txt 或 test@example.com"
    sample["owners"].append({"owner": "伪造责任人", "priority": "P0", "nudge": "伪造催办"})
    sample["owners"][0]["items"].append({"serial": "FAKE-123", "nudge": "伪造流水单号"})
    dirty_sample.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
    c_b, o_b, e_b = _run_node(
        wp_dir / "scripts/selftest.mjs",
        ["--fixture", "--nudge", str(dirty_sample), "--out", str(out_b)],
        wp_dir,
        env,
    )
    assert c_b == 0 and sentinel.read_bytes() == b"existing file", (o_b, e_b)
    (run_b,) = list(out_b.glob("run-*"))
    assert "AI 催办口径" in (run_b / "render.result.json").read_text(encoding="utf-8")
    assert not (run_b / "nudge_plan.json").exists()
    verified_text = (run_b / "nudge_plan_verified.json").read_text(encoding="utf-8")
    verified = json.loads(verified_text)
    assert verified["source"] == "AI 催办口径" and verified["plan"]["owners"]
    for unsafe in ("test@example.com", "private", "伪造责任人", "FAKE-123"):
        assert unsafe not in verified_text
    package = json.loads((wp_dir / "workpackage.json").read_text(encoding="utf-8"))
    assert "nudge_plan" not in {item["role"] for item in package["deliverables"]}
    assert "nudge_plan_verified" in {item["role"] for item in package["deliverables"]}
    _assert_no_temp_leaks(env)

    # P0-2: 阶段①在已有同名文件目录中不得覆盖，且第二件失败时必须回滚第一件
    collision_dir = tmp_path / "wp_collision"
    collision_dir.mkdir()
    (collision_dir / "external.svg").write_bytes(b"KEEP_EXISTING_SVG")
    req_col = tmp_path / "col.req.json"
    res_col = tmp_path / "col.res.json"
    req_col.write_text(json.dumps({
        "runId": "r-col", "candidateDir": str(collision_dir),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": DATE, "data_source_mode": "fixture"}},
    }), encoding="utf-8")
    c_col, _, e_col = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs", ["--request", str(req_col), "--result", str(res_col)], wp_dir, env,
    )
    assert c_col == 21 and "output_exists" in e_col
    assert (collision_dir / "external.svg").read_bytes() == b"KEEP_EXISTING_SVG"
    assert not (collision_dir / "sign_report.json").exists()  # 第一件已被回滚
    assert not res_col.exists()
    _assert_no_temp_leaks(env)

    # An existing result file must survive, even though all candidate files were staged.
    result_collision_dir = tmp_path / "result collision"
    result_collision_dir.mkdir()
    extract_body = json.loads(req_col.read_text(encoding="utf-8"))
    extract_body.update(candidateDir=str(result_collision_dir), runId="r" * 128)
    req_col.write_text(json.dumps(extract_body), encoding="utf-8")
    res_col.write_bytes(b"existing result")
    wrapper = wp_dir / "scripts/extract_sign_run.mjs"
    args = ["--request", str(req_col), "--result"]
    rc, _, err = _run_node(wrapper, [*args, str(res_col)], wp_dir, env)
    assert rc == 21 and "output_exists" in err
    assert not list(result_collision_dir.iterdir()) and res_col.read_bytes() == b"existing result"
    rc, _, err = _run_node(wrapper, [*args, str(tmp_path / "new result.json")], wp_dir, env)
    assert rc == 0, err
    assert len(list(result_collision_dir.iterdir())) == 4
    retried_sign = json.loads((result_collision_dir / "sign_report.json").read_text(encoding="utf-8"))
    assert retried_sign["runId"] == "r" * 128

    for fields, expected in (
        ({"runId": None}, "missing_run_id"),
        ({"runId": "contains\ncontrol"}, "invalid_run_id"),
        ({"runId": "r" * 129}, "invalid_run_id"),
        ({"inputSnapshots": [{"role": "report_file", "path": ""}]}, "invalid_input_snapshot"),
        ({"inputSnapshots": [{"role": "report_file", "path": "/file"}, {"role": "report_file", "path": ""}]},
         "duplicate_input_snapshot"),
    ):
        req_col.write_text(json.dumps({**extract_body, **fields}), encoding="utf-8")
        rc, _, err = _run_node(wrapper, [*args, str(tmp_path / "unused.json")], wp_dir, env)
        assert rc == 21 and expected in err

    # P0-3: 阶段③跨阶段门禁测试矩阵（无 prior、错 runId、篡改 data、门禁为真、摘要不符、重复 role）
    valid_sign = json.loads((out_a / "sign_report.json").read_text(encoding="utf-8"))
    valid_run_id = valid_sign["runId"]
    valid_prior = _prior(out_a / "sign_report.json")

    def _try_render(case_name: str, req_body: dict) -> tuple[int, str, Path]:
        cdir = tmp_path / f"ren_{case_name}"
        cdir.mkdir()
        req_body["candidateDir"] = str(cdir)
        rp = tmp_path / f"ren_{case_name}.req.json"
        sp = tmp_path / f"ren_{case_name}.res.json"
        rp.write_text(json.dumps(req_body), encoding="utf-8")
        rc, _, err = _run_node(
            wp_dir / "scripts/render_sign_run.mjs", ["--request", str(rp), "--result", str(sp)], wp_dir, env,
        )
        assert not (cdir / "3D单签署进展汇总.md").exists()
        assert not (cdir / "remind.txt").exists()
        assert not (cdir / "nudge_plan_verified.json").exists()
        assert not sp.exists()
        _assert_no_temp_leaks(env)
        return rc, err, cdir

    # (1) 无 priorArtifacts，即便 candidateDir 放了同名 sign_report.json 也绝不回退猜测
    cdir_guess = tmp_path / "ren_no_prior"
    cdir_guess.mkdir()
    shutil.copyfile(out_a / "sign_report.json", cdir_guess / "sign_report.json")
    rp_np = tmp_path / "np.req.json"
    sp_np = tmp_path / "np.res.json"
    rp_np.write_text(json.dumps({"runId": valid_run_id, "candidateDir": str(cdir_guess), "priorArtifacts": []}), encoding="utf-8")
    rc_np, _, err_np = _run_node(
        wp_dir / "scripts/render_sign_run.mjs", ["--request", str(rp_np), "--result", str(sp_np)], wp_dir, env,
    )
    assert rc_np == 21 and "missing_prior_sign_report" in err_np and not sp_np.exists()

    # (2) 错误 runId
    rc, err, _ = _try_render("wrong_run", {
        "runId": "different-run",
        "priorArtifacts": [valid_prior],
    })
    assert rc == 13 and "sign_report_run_mismatch" in err

    # (3) 重复 role
    rc, err, _ = _try_render("dup_role", {
        "runId": valid_run_id,
        "priorArtifacts": [valid_prior, valid_prior],
    })
    assert rc == 21 and "duplicate_prior_sign_report" in err

    for field, exit_code, error in (
        ("runId", 21, "missing_run_id"),
        ("stageId", 13, "prior_stage_mismatch"),
        ("sha256", 13, "prior_integrity_mismatch_sign_report"),
    ):
        prior = {key: val for key, val in valid_prior.items() if key != field}
        request = {"priorArtifacts": [prior]}
        if field != "runId":
            request["runId"] = valid_run_id
        rc, err, _ = _try_render(f"no_{field}", request)
        assert rc == exit_code and error in err

    # stage-only without explicit stageId must also be rejected for required sign_report
    stage_only_prior = {key: val for key, val in valid_prior.items() if key != "stageId"}
    stage_only_prior["stage"] = "extract-sign"
    rc, err, _ = _try_render("stage_only", {"runId": valid_run_id, "priorArtifacts": [stage_only_prior]})
    assert rc == 13 and "prior_stage_mismatch" in err

    # (4) Bind business data and outer summary counts even if the host file hash is updated.
    tampered = json.loads(json.dumps(valid_sign))
    tampered["data"]["project"] = "TAMPERED"
    tampered_path = tmp_path / "tampered_sign.json"
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
    rc, err, _ = _try_render("tampered_data", {
        "runId": valid_run_id,
        "priorArtifacts": [_prior(tampered_path)],
    })
    assert rc == 13 and "sign_report_integrity_mismatch" in err
    tampered = json.loads(json.dumps(valid_sign))
    tampered["summaryCounts"]["distinctOwnersTotal"] += 10
    assert tampered["data"] == valid_sign["data"]
    tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
    rc, err, _ = _try_render("tampered_counts", {"runId": valid_run_id, "priorArtifacts": [_prior(tampered_path)]})
    assert rc == 13 and "sign_report_integrity_mismatch" in err

    for name, gates in (
        ("gate_blocked", {"exportBlocked": True, "statusBlocked": False}),
        ("gate_extra", {"exportBlocked": False, "statusBlocked": False, "extra": False}),
        ("gate_number", {"exportBlocked": 0, "statusBlocked": False}),
    ):
        gated = json.loads(json.dumps(valid_sign))
        gated.pop("integrity")
        gated["data"]["gates"] = gates
        gated["integrity"] = {"payloadSha256": _canonical_sha256(gated)}
        gated_path = tmp_path / "gated_sign.json"
        gated_path.write_text(json.dumps(gated), encoding="utf-8")
        rc, err, _ = _try_render(name, {"runId": valid_run_id, "priorArtifacts": [_prior(gated_path)]})
        assert rc == 13 and "gate_unverified" in err

    # (6) priorArtifacts sha256 不匹配
    rc, err, _ = _try_render("bad_sha", {
        "runId": valid_run_id,
        "priorArtifacts": [{**valid_prior, "sha256": "0" * 64}],
    })
    assert rc == 13 and "prior_integrity_mismatch_sign_report" in err

    # P1-9: wp-extract 数据库故障（db_unavailable）不得带 IDC_INPUT_ERROR: 前缀
    db_miss_dir = tmp_path / "wp_dbmiss"
    db_miss_dir.mkdir()
    req_db = tmp_path / "db.req.json"
    res_db = tmp_path / "db.res.json"
    req_db.write_text(json.dumps({
        "runId": "r-db", "candidateDir": str(db_miss_dir),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": DATE, "data_source_mode": "archive", "data_root": str(tmp_path / "empty_db_dir")}},
    }), encoding="utf-8")
    (tmp_path / "empty_db_dir").mkdir()
    c_db, _, e_db = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs", ["--request", str(req_db), "--result", str(res_db)], wp_dir, env,
    )
    assert c_db == 20 and e_db.startswith("runtime_error:") and "IDC_INPUT_ERROR:" not in e_db
    assert "empty_db_dir" not in e_db

    # P1-11: 去重人数、截断披露、紧急项排在末尾仍置顶，以及敏感 AI 文案过滤
    synthetic_groups = [
        {
            "owner": f"普通人{i:02d}", "area": "A区", "flowCount": 1, "total": 1, "returned": 1,
            "items": [{"serial": f"S-{i:02d}", "stage": "会签", "days": 2, "addSign": False, "returned": False, "external": False}],
        }
        for i in range(18)
    ]
    # 同人跨区 + 紧急退回单排在末尾
    synthetic_groups.append({
        "owner": "普通人00", "area": "B区", "flowCount": 1, "total": 1, "returned": 1,
        "items": [{"serial": "URGENT-99", "stage": "审批", "days": 20, "addSign": False, "returned": True, "external": False}],
    })
    synth_data = {
        "project": "DEMO-X", "businessDate": DATE, "dataDate": DATE, "stale": False,
        "scope": {"projects": ["DEMO-X"], "departments": [], "watchlistOnly": False, "coverage": "all"},
        "summary": {"total": {"flows": 25, "parts": 50, "complete": 5, "totalRate": "20.0", "countersignRate": "30.0", "t2Rate": "10.0"},
                    "longCycle": {"flows": 0, "parts": 0, "complete": 0, "totalRate": None, "t2Rate": None}},
        "overdueItems": [{"serial": "URGENT-99", "stage": "审批", "days": 20}],
        "regressItems": [],
        "ownerGroups": synthetic_groups,
        "provenance": {"settingsSource": "synthetic"},
    }
    synth_counts = {
        "ownerGroupsTotal": 60, "ownerGroupsReturned": 19,
        "distinctOwnersTotal": 52, "distinctOwnersReturned": 18,
        "ownerItemsTotal": 60, "ownerItemsReturned": 19,
        "overdueTotal": 3, "overdueReturned": 1,
    }
    dirty_nudge = {
        "overall": r"联系 C:\secret\file.txt 或 13800138000 处理",
        "owners": [
            {"owner": "不存在的编造人", "priority": "P0", "nudge": "编造口径"},
            {"owner": "普通人00", "priority": "P0", "nudge": "请优先处理退回单"},
        ],
        "today_focus": ["安全关注项", "私发 test@example.com"],
        "risks": ["跨科室风险正常文本"],
    }
    md_out = render_sign_markdown(synth_data, dirty_nudge, counts=synth_counts)
    assert "来源未记录" in md_out
    assert "共 52 人 / 60 组，当前展示前 19 组" in md_out
    synth_bad_src = {**synth_data, "provenance": {**synth_data["provenance"], "sourceCounts": {"tdc": 99, "ibom": 0}}}
    assert "来源未核实" in render_sign_markdown(synth_bad_src, counts=synth_counts)
    assert "共 3 份，展示前 1 份" in md_out
    assert "13800138000" not in md_out and r"C:\secret\file.txt" not in md_out and "test@example.com" not in md_out
    assert "不存在的编造人" not in md_out and "请优先处理退回单" in md_out
    synth_data["summary"]["total"]["totalRate"] = 0
    assert "总签署率 0%" in render_sign_markdown(synth_data, counts=synth_counts)
    synth_data["summary"]["total"]["totalRate"] = None
    md_none = render_sign_markdown(synth_data, counts=synth_counts)
    assert "总签署率 —，" in md_none and "—%" not in md_none
    rem_none = render_sign_remind(synth_data, counts=synth_counts)
    assert "总签单率—" in rem_none and "—%" not in rem_none
    synth_data["summary"]["total"]["totalRate"] = 0

    rem_out = render_sign_remind(synth_data, dirty_nudge, limit=300, counts=synth_counts)
    rem_lines = rem_out.rstrip("\n").splitlines()
    assert "待签52人/逾期3单" in rem_lines[0]
    assert "URGENT-99" in rem_lines[1] and rem_lines[1].startswith("⚠")  # 末尾紧急项必须置顶
    assert len(rem_out.rstrip("\n")) <= 300 and len(rem_lines) <= 32

    # P2-15: 严格 validate.mjs 必须直接失败（拒绝自依赖、未批准工具、重复输出角色、未声明输入）
    for mut_name, mut_fn in (
        ("self_dep", lambda w: w["stages"][0].__setitem__("dependsOn", ["extract-sign"])),
        ("bad_tool", lambda w: w["stages"][1]["executor"]["allowedTools"].append("bash_exec")),
        ("dup_role", lambda w: w["stages"][2]["outputs"].append({"role": "sign_report", "fileName": "x.json"})),
        ("bad_input", lambda w: w["stages"][2]["inputs"].append("undeclared_role")),
    ):
        bad_wp = tmp_path / f"bad_wp_{mut_name}"
        shutil.copytree(wp_dir, bad_wp)
        wj = json.loads((bad_wp / "workpackage.json").read_text(encoding="utf-8"))
        mut_fn(wj)
        (bad_wp / "workpackage.json").write_text(json.dumps(wj, ensure_ascii=False, indent=2), encoding="utf-8")
        rc_v, o_v, _ = _run_node(bad_wp / "scripts/validate.mjs", [], bad_wp, env)
        assert rc_v != 0, (mut_name, o_v)


def test_stage_publication_partial_write_and_runtime_hygiene(tmp_path):
    runtime_uri = (ROOT / "tools/aipro/vse_runtime.mjs").as_uri()
    program = tmp_path / "stage-test.mjs"
    program.write_text(f"import * as runtime from {json.dumps(runtime_uri)};\n" + r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { syncBuiltinESMExports } from 'node:module';
import { pathToFileURL } from 'node:url';

const candidate = path.resolve('candidate');
const result = path.resolve('result.json');
const oldFirst = path.resolve('old-first.txt');
const oldFirst2 = path.resolve('old-first-2.txt');
fs.mkdirSync(candidate);
const realWrite = fs.writeFileSync;
const realSync = fs.fsyncSync;
let writes = 0;
const files = ['first.txt', 'second.txt'].map((fileName) => ({
  fileName, bytes: 3, sha256: runtime.sha256(Buffer.from('abc')), encoding: 'utf-8', content: 'abc',
}));
const commit = () => runtime.commitStageOutputs(candidate, files, new Set(files.map((f) => f.fileName)), result, { ok: true });

fs.writeFileSync = (fd, bytes) => {
  if (++writes === 2) {
    realWrite(fd, bytes.subarray(0, 1));
    throw new Error('injected write failure');
  }
  return realWrite(fd, bytes);
};
syncBuiltinESMExports();
assert.throws(commit, /injected write failure/);
assert.deepEqual(fs.readdirSync(candidate), []);
assert.equal(fs.existsSync(result), false);

fs.writeFileSync = realWrite;
const sameResult = path.join(candidate, 'result.json');
let syncs = 0;
fs.fsyncSync = (fd) => {
  if (++syncs === 3) throw new Error('injected result fsync failure');
  return realSync(fd);
};
syncBuiltinESMExports();
assert.throws(
  () => runtime.commitStageOutputs(candidate, files, new Set(files.map((f) => f.fileName)), sameResult, { ok: true }),
  /injected result fsync failure/,
);
assert.deepEqual(fs.readdirSync(candidate), []);
assert.equal(fs.existsSync(sameResult), false);

// Separate result dir fsync failure in pinned child must roll back both result.json and all candidate files.
fs.fsyncSync = realSync;
syncBuiltinESMExports();
const childFsyncPreload = path.resolve('child-fsync-fail.mjs');
fs.writeFileSync(
  childFsyncPreload,
  "import fs from 'node:fs';\n"
  + "import { syncBuiltinESMExports } from 'node:module';\n"
  + "if (process.argv.includes('--publish-result-pinned')) {\n"
  + "  fs.fsyncSync = () => { throw new Error('injected child result fsync failure'); };\n"
  + "  syncBuiltinESMExports();\n"
  + "}\n",
);
const prevNodeOpts = process.env.NODE_OPTIONS;
process.env.NODE_OPTIONS = '--import=' + pathToFileURL(childFsyncPreload).href;
try {
  assert.throws(commit, (err) => err && err.code === 'publish_failed');
  assert.deepEqual(fs.readdirSync(candidate), []);
  assert.equal(fs.existsSync(result), false);
} finally {
  if (prevNodeOpts === undefined) delete process.env.NODE_OPTIONS;
  else process.env.NODE_OPTIONS = prevNodeOpts;
  fs.unlinkSync(childFsyncPreload);
}

// Replace an earlier candidate while a later write fails. Rollback must preserve the replacement.
fs.fsyncSync = realSync;
writes = 0;
fs.writeFileSync = (fd, bytes) => {
  if (++writes === 2) {
    const first = path.join(candidate, 'first.txt');
    fs.renameSync(first, oldFirst);
    realWrite(first, 'replacement');
    throw new Error('injected replacement');
  }
  return realWrite(fd, bytes);
};
syncBuiltinESMExports();
assert.throws(commit, /injected replacement/);
assert.deepEqual(fs.readdirSync(candidate), ['first.txt']);
assert.equal(fs.readFileSync(path.join(candidate, 'first.txt'), 'utf-8'), 'replacement');
fs.unlinkSync(path.join(candidate, 'first.txt'));

// Replace an earlier candidate while a later write SUCCEEDS. Final whole-set verification must reject before result.json.
writes = 0;
fs.writeFileSync = (fd, bytes) => {
  if (++writes === 2) {
    const first = path.join(candidate, 'first.txt');
    fs.renameSync(first, oldFirst2);
    realWrite(first, 'silent-replacement');
  }
  return realWrite(fd, bytes);
};
syncBuiltinESMExports();
assert.throws(commit, /artifact_write_verify_failed/);
assert.equal(fs.existsSync(result), false);
assert.deepEqual(fs.readdirSync(candidate), ['first.txt']);
assert.equal(fs.readFileSync(path.join(candidate, 'first.txt'), 'utf-8'), 'silent-replacement');
fs.unlinkSync(path.join(candidate, 'first.txt'));

// Temp directory cleanup must verify (dev, ino) so a replaced directory at the same path is preserved.
fs.writeFileSync = realWrite;
syncBuiltinESMExports();
const tmpHandle = runtime.createPrivateTempDir('vse-identity-');
const movedTmp = tmpHandle.dir + '-moved';
fs.renameSync(tmpHandle.dir, movedTmp);
fs.mkdirSync(tmpHandle.dir);
fs.writeFileSync(path.join(tmpHandle.dir, 'sentinel.txt'), 'keep');
runtime.cleanupPrivateTempDir(tmpHandle);
assert.equal(fs.readFileSync(path.join(tmpHandle.dir, 'sentinel.txt'), 'utf-8'), 'keep');
fs.rmSync(tmpHandle.dir, { recursive: true, force: true });
fs.rmSync(movedTmp, { recursive: true, force: true });

commit();
assert.deepEqual(fs.readdirSync(candidate).sort(), ['first.txt', 'second.txt']);
assert.deepEqual(JSON.parse(fs.readFileSync(result, 'utf-8')), { ok: true });

// Corrupted (non-directory) component entries under LOCALAPPDATA must fail closed cleanly, never throw ENOTDIR.
const badLocal = path.resolve('bad-local');
const badComp = path.join(badLocal, 'idc_ai_pro', 'runtime', 'components');
fs.mkdirSync(badComp, { recursive: true });
fs.writeFileSync(path.join(badComp, 'python-core'), 'not-a-dir');
fs.writeFileSync(path.join(badComp, 'python-graphics'), 'not-a-dir');
const prevLocal = process.env.LOCALAPPDATA;
const prevPy = process.env.IDC_AI_MANAGED_PYTHON;
const prevSys = process.env.VSE_AIPRO_ALLOW_SYSTEM_PYTHON;
process.env.LOCALAPPDATA = badLocal;
delete process.env.IDC_AI_MANAGED_PYTHON;
delete process.env.VSE_AIPRO_ALLOW_SYSTEM_PYTHON;
assert.throws(() => runtime.resolveManagedPython(), (err) => err && err.code === 'managed_python_missing');
assert.deepEqual(runtime.collectManagedSitePackages(), []);
process.env.LOCALAPPDATA = prevLocal;
if (prevPy !== undefined) process.env.IDC_AI_MANAGED_PYTHON = prevPy;
if (prevSys !== undefined) process.env.VSE_AIPRO_ALLOW_SYSTEM_PYTHON = prevSys;

fs.mkdirSync('safe-site');
fs.writeFileSync('not-a-dir', '');
const extras = [path.resolve('safe-site'), path.resolve('not-a-dir'), path.resolve('missing')];
try {
  fs.symlinkSync(path.resolve('safe-site'), 'linked-site', 'junction');
  extras.push(path.resolve('linked-site'));
} catch (err) {
  if (!['EACCES', 'EPERM', 'ENOSYS'].includes(err.code)) throw err;
}
Object.assign(process.env, {
  PYTHONPATH: 'injected', PYTHONHOME: 'injected', PYTHONUSERBASE: 'injected', PYTHONSTARTUP: 'injected',
  IDC_AI_EXTRA_SITE_PACKAGES: extras.join(path.delimiter),
});
const env = runtime.buildIsolatedPythonEnv('vse_core');
assert.equal(env.PYTHONPATH, ['vse_core', path.resolve('safe-site')].join(path.delimiter));
for (const key of ['PYTHONHOME', 'PYTHONUSERBASE', 'PYTHONSTARTUP']) assert.equal(env[key], undefined);
const stderr = [
  'IDC_INPUT_ERROR: invalid_request/duplicate_input_snapshot', 'runtime_error: excel_com_timeout',
  'runtime_error: C:/private/secret', 'IDC_INPUT_ERROR: /tmp/secret',
  'IDC_INPUT_ERROR: invalid extra text', 'runtime_error: ' + 'a'.repeat(81),
];
assert.equal(runtime.filterSafeStderr(stderr.join('\n')), stderr.slice(0, 2).join('\n') + '\n');
""", encoding="utf-8")
    rc, out, err = _run_node(program, [], tmp_path, _isolated_env(tmp_path))
    assert rc == 0, (out, err)


def test_bundle_rename_retry_boundaries(tmp_path):
    runtime_uri = (ROOT / "tools/aipro/vse_runtime.mjs").as_uri()
    program = tmp_path / "bundle-retry.mjs"
    program.write_text(f"import * as runtime from {json.dumps(runtime_uri)};\n" + r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { syncBuiltinESMExports } from 'node:module';

const real = { ...fs };
const fail = (code) => { throw Object.assign(new Error(code), { code }); };
const files = ['first.svg', 'second.svg'].map((fileName) => ({
  fileName, bytes: 3, encoding: 'utf-8', content: 'abc',
  sha256: 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
}));
const sentinel = (dir) => path.join(dir, 'keep.txt');

function bundle(name, {
  faults = [], platform = 'win32', onRename, onSleep, onLstat, onWrite, onRead, onCleanup,
  input = files, error, message, attempts, waits = [], writes = [2, 2], cleanup = 0, check,
} = {}) {
  const cwd = path.resolve(name);
  const parent = path.join(cwd, 'parent');
  const target = path.join(parent, 'target');
  const moved = path.join(cwd, 'moved');
  const ctx = { parent, target, moved, now: 0, staging: null, renames: 0 };
  real.mkdirSync(parent, { recursive: true });
  const sleeps = [];
  const writesSeen = [];
  const readsSeen = [];
  let removals = 0;
  fs.lstatSync = (file, ...args) => {
    onLstat?.(ctx, file, sleeps);
    return real.lstatSync(file, ...args);
  };
  fs.writeFileSync = (file, bytes, options) => {
    assert.equal(options.flag, 'wx');
    assert.ok(files.some(({ fileName }) => path.basename(file) === fileName));
    writesSeen.push(file);
    return onWrite ? onWrite(file, bytes, options) : real.writeFileSync(file, bytes, options);
  };
  fs.readFileSync = (file, ...args) => {
    readsSeen.push(file);
    return onRead ? onRead(file) : real.readFileSync(file, ...args);
  };
  fs.renameSync = (from, to) => {
    ctx.staging = from;
    const fault = faults[ctx.renames++];
    onRename?.(ctx);
    if (fault) fail(fault);
    return real.renameSync(from, to);
  };
  fs.rmSync = (file, options) => {
    ++removals;
    assert.deepEqual(options, { recursive: true, force: true });
    onCleanup?.();
    return real.rmSync(file, options);
  };
  syncBuiltinESMExports();
  try {
    const publish = () => runtime.publishBundleDir(cwd, 'parent/target', input, {
      retryRuntime: {
        platform, nowMs: () => ctx.now,
        sleepMs: (delay) => { sleeps.push(delay); ctx.now += delay; onSleep?.(ctx); },
      },
    });
    if (error || message) {
      assert.throws(publish, error ? { code: error } : { message }, name);
    } else {
      publish();
    }
  } finally {
    for (const method of ['lstatSync', 'writeFileSync', 'readFileSync', 'renameSync', 'rmSync']) {
      fs[method] = real[method];
    }
    syncBuiltinESMExports();
  }
  assert.equal(ctx.renames, attempts, name);
  assert.deepEqual(sleeps, waits, name);
  assert.deepEqual([writesSeen.length, readsSeen.length], writes, name);
  assert.equal(new Set(writesSeen).size, writesSeen.length, name);
  assert.equal(removals, cleanup, name);
  if (check) {
    check(ctx);
  } else if (error || message) {
    assert.deepEqual(real.readdirSync(parent), [], name);
  } else {
    assert.deepEqual(real.readdirSync(parent), ['target'], name);
    assert.deepEqual(real.readdirSync(target).sort(), files.map(({ fileName }) => fileName));
    for (const file of files) {
      const bytes = real.readFileSync(path.join(target, file.fileName));
      assert.deepEqual(bytes, Buffer.from('abc'));
      assert.equal(runtime.sha256(bytes), file.sha256);
    }
  }
}

bundle('first', { attempts: 1 });
for (const fault of ['EBUSY', 'EPERM', 'EACCES']) {
  bundle(fault, { faults: [fault], attempts: 2, waits: [50] });
}
const fullWaits = [50, 150, 300];
bundle('last', { faults: ['EBUSY', 'EPERM', 'EACCES'], attempts: 4, waits: fullWaits });
bundle('locked', {
  faults: Array(4).fill('EBUSY'), attempts: 4, waits: fullWaits, error: 'publish_failed', cleanup: 1,
});
bundle('linux', { platform: 'linux', faults: ['EBUSY'], attempts: 1, error: 'publish_failed', cleanup: 1 });
bundle('io', { faults: ['EIO'], attempts: 1, error: 'publish_failed', cleanup: 1 });
bundle('before-sleep', {
  faults: ['EBUSY'], attempts: 1, error: 'publish_failed', cleanup: 1,
  onRename: (ctx) => { ctx.now = 951; },
});
bundle('at-wake', {
  faults: ['EBUSY'], attempts: 1, waits: [50], error: 'publish_failed', cleanup: 1,
  onSleep: (ctx) => { ctx.now = 1000; },
});
bundle('after-rechecks', {
  faults: ['EBUSY'], attempts: 1, waits: [50], error: 'publish_failed', cleanup: 1,
  onLstat: (ctx, file, sleeps) => { if (sleeps.length && file === ctx.target) ctx.now = 1000; },
});

bundle('raced-with-eperm', {
  faults: ['EPERM'], attempts: 1, error: 'output_exists', cleanup: 1,
  onRename: ({ target }) => { real.mkdirSync(target); real.writeFileSync(sentinel(target), 'keep'); },
  check: ({ target }) => assert.equal(real.readFileSync(sentinel(target), 'utf8'), 'keep'),
});
for (const type of ['dir', 'file', 'junction', 'dangling-junction']) {
  bundle('raced-' + type, {
    faults: ['EBUSY'], attempts: 1, waits: [50], error: 'output_exists', cleanup: 1,
    onSleep: ({ target, moved }) => {
      if (type === 'dir') real.mkdirSync(target);
      if (type === 'file') real.writeFileSync(target, 'keep');
      if (type.endsWith('junction')) {
        real.mkdirSync(moved);
        real.writeFileSync(sentinel(moved), 'keep');
        real.symlinkSync(moved, target, 'junction');
        if (type === 'dangling-junction') real.renameSync(moved, moved + '-saved');
      }
    },
    check: ({ target, moved }) => {
      if (type === 'dir') assert.deepEqual(real.readdirSync(target), []);
      if (type === 'file') assert.equal(real.readFileSync(target, 'utf8'), 'keep');
      if (type.endsWith('junction')) {
        assert.ok(real.lstatSync(target).isSymbolicLink());
        const saved = type === 'junction' ? moved : moved + '-saved';
        assert.equal(real.readFileSync(sentinel(saved), 'utf8'), 'keep');
      }
    },
  });
}
for (const fault of ['EEXIST', 'ENOTEMPTY']) {
  bundle(fault, { faults: [fault], attempts: 1, error: 'output_exists', cleanup: 1 });
}
for (const fault of ['EACCES', 'ENOTDIR']) {
  bundle('target-' + fault, {
    faults: ['EPERM'], attempts: 1, error: 'output_parent_unavailable', cleanup: 1,
    onLstat: (ctx, file) => { if (ctx.renames && file === ctx.target) fail(fault); },
  });
}
if (process.platform === 'win32') {
  bundle('real-kernel-directory-conflict', {
    attempts: 1, error: 'output_exists', cleanup: 1,
    onRename: ({ target }) => real.mkdirSync(target),
    check: ({ target }) => assert.deepEqual(real.readdirSync(target), []),
  });
}

for (const entry of ['staging', 'parent']) {
  for (const replacement of ['dir', 'missing', 'junction']) {
    bundle(entry + '-' + replacement, {
      faults: ['EBUSY'], attempts: 1, waits: [50], error: 'unsafe_path',
      onSleep: (ctx) => {
        real.renameSync(ctx[entry], ctx.moved);
        if (replacement === 'dir') {
          real.mkdirSync(ctx[entry]);
          real.writeFileSync(sentinel(ctx[entry]), 'keep');
        }
        if (replacement === 'junction') real.symlinkSync(ctx.moved, ctx[entry], 'junction');
      },
      check: (ctx) => {
        const old = entry === 'staging' ? ctx.moved : path.join(ctx.moved, path.basename(ctx.staging));
        assert.equal(real.readFileSync(path.join(old, 'first.svg'), 'utf8'), 'abc');
        if (replacement === 'dir') assert.equal(real.readFileSync(sentinel(ctx[entry]), 'utf8'), 'keep');
        if (replacement === 'missing') assert.equal(real.existsSync(ctx[entry]), false);
        if (replacement === 'junction') assert.ok(real.lstatSync(ctx[entry]).isSymbolicLink());
      },
    });
  }
  bundle(entry + '-access', {
    faults: ['EBUSY'], attempts: 1, waits: [50],
    error: entry === 'staging' ? 'publish_failed' : 'output_parent_unavailable',
    onLstat: (ctx, file, sleeps) => { if (sleeps.length && file === ctx[entry]) fail('EACCES'); },
    check: ({ staging, target }) => {
      assert.equal(real.readFileSync(path.join(staging, 'first.svg'), 'utf8'), 'abc');
      assert.equal(real.existsSync(target), false);
    },
  });
}
bundle('partial-write', {
  attempts: 0, writes: [1, 0], cleanup: 1, error: 'EIO',
  onWrite: (file, bytes, options) => { real.writeFileSync(file, bytes.subarray(0, 1), options); fail('EIO'); },
});
bundle('read-failed', {
  attempts: 0, writes: [1, 1], cleanup: 1, error: 'EIO', onRead: () => fail('EIO'),
});
bundle('read-checksum', {
  attempts: 0, writes: [1, 1], cleanup: 1, message: 'artifact_write_verify_failed',
  onRead: () => Buffer.from('bad'),
});
bundle('input-checksum', {
  attempts: 0, writes: [1, 1], cleanup: 1, message: 'artifact_checksum_mismatch',
  input: [files[0], { ...files[1], content: 'bad' }],
});
bundle('cleanup-failed', {
  attempts: 1, faults: ['ENOTEMPTY'], cleanup: 1, error: 'output_exists',
  onCleanup: () => fail('EPERM'),
  check: ({ staging, target }) => {
    assert.equal(real.readFileSync(path.join(staging, 'first.svg'), 'utf8'), 'abc');
    assert.equal(real.existsSync(target), false);
  },
});

const handle = runtime.createPrivateTempDir();
const tempParent = path.dirname(handle.dir);
const savedParent = tempParent + '-saved';
real.renameSync(tempParent, savedParent);
real.mkdirSync(tempParent);
real.renameSync(path.join(savedParent, path.basename(handle.dir)), handle.dir);
real.writeFileSync(sentinel(handle.dir), 'keep');
runtime.cleanupPrivateTempDir(handle);
assert.equal(real.readFileSync(sentinel(handle.dir), 'utf8'), 'keep');

const longSpelling = path.join(path.dirname(tempParent), 'Long Temp Directory');
const simulatedRealpath = (file, ...args) => real.realpathSync(file, ...args);
simulatedRealpath.native = (file, ...args) => {
  const resolved = real.realpathSync.native(file, ...args);
  return path.join(longSpelling, path.relative(tempParent, resolved));
};
fs.realpathSync = simulatedRealpath;
syncBuiltinESMExports();
try {
  const shortTemp = runtime.createPrivateTempDir();
  assert.equal(shortTemp.parentReal, longSpelling);
  assert.notEqual(shortTemp.parentDir, shortTemp.parentReal);
  runtime.cleanupPrivateTempDir(shortTemp);
  assert.equal(real.existsSync(shortTemp.dir), false);
} finally {
  fs.realpathSync = real.realpathSync;
  syncBuiltinESMExports();
}
""", encoding="utf-8")
    rc, out, err = _run_node(program, [], tmp_path, _isolated_env(tmp_path))
    assert rc == 0, out + err


def test_skill_runner_pyout_error_boundary(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    dist = build_all(tmp_path / "dist/aipro", repo=ROOT)
    runner = dist / "skills/vse-sign-daily/scripts/vse_run.mjs"
    work = tmp_path / "work"
    work.mkdir()
    env = _isolated_env(tmp_path)
    local = Path(env["LOCALAPPDATA"])
    form_database(local, "tdc_sor", [])
    (local / "root").rename(local / "VSE-Toolbox")
    python_core = local / "idc_ai_pro/runtime/components/python-core"
    python_core.mkdir(parents=True)
    (python_core / "2.0").mkdir()
    (python_core / "1.0").mkdir()
    (python_core / "1.0/python.exe").touch()
    python_fallback = python_core.with_name("python")
    python_fallback.mkdir()

    def real_pyout(exit_code, args):
        output = tmp_path / "producer.json"
        child = subprocess.run(
            [sys.executable, "-B", "-P", "-m", "services.agent_cli.aipro", "--pyout", str(output), *args],
            cwd=work,
            env={**env, "PYTHONPATH": str(runner.parent / "vse_core"), "PYTHONUTF8": "1"},
            capture_output=True,
            timeout=30,
        )
        assert child.returncode == exit_code, child.stderr
        return json.loads(output.read_text(encoding="utf-8"))

    sign = real_pyout(0, [*BASE, "--fixture", "--charts", "--out-dir", "bundle"])
    empty = real_pyout(10, [
        "deliverable-forms", "query", "--form", "tdc_sor", "--chart", "risk", "--out-dir", "empty-bundle",
    ])
    query = real_pyout(0, ["capabilities"])
    sign_env = json.loads(sign["stdoutLine"])
    assert "paletteSource" in sign_env["meta"]
    chart_error = {
        **sign_env, "status": "internal_error", "data": None, "artifacts": [],
        "error": {"code": "chart_cid_mismatch", "retryable": False},
    }
    chart_pyout = {
        **sign, "exitCode": 70, "status": "internal_error", "files": [], "targetDir": None,
        "stdoutLine": json.dumps(chart_error, ensure_ascii=False) + "\n",
    }

    preload = tmp_path / "runner-faults.mjs"
    preload.write_text(r"""
import fs from 'node:fs';
import childProcess from 'node:child_process';
import path from 'node:path';
import { syncBuiltinESMExports } from 'node:module';

const { mode, status, payload, py, core, fallback } = JSON.parse(fs.readFileSync(process.env.VSE_TEST_CASE, 'utf8'));
const real = { ...fs };
const fail = (code) => { throw Object.assign(new Error('sensitive fault details'), { code }); };
const component = path.join(process.env.LOCALAPPDATA, 'idc_ai_pro', 'runtime', 'components', 'python-core');
let renames = 0;
process.on('exit', () => real.writeFileSync('rename-count', String(renames)));
fs.lstatSync = (file, ...args) => {
  if (mode === 'core-denied' && file === path.join(path.dirname(process.argv[1]), 'vse_core')) fail('EACCES');
  if (mode === 'python-denied' && file === py) fail('EACCES');
  if (mode === 'component-lstat-denied' && file === component) fail('EPERM');
  if (mode === 'candidate-denied' && file === path.join(component, '2.0', 'python.exe')) fail('EIO');
  if (mode === 'fallback-python' && file === path.join(component, 'python.exe')) fail('EBUSY');
  return real.lstatSync(file, ...args);
};
fs.readdirSync = (dir, ...args) => {
  if (mode === 'component-enum-denied' && dir === component) fail('EACCES');
  return real.readdirSync(dir, ...args);
};
fs.mkdtempSync = (prefix, ...args) => {
  if (mode === 'temp-denied' && path.basename(prefix) === 'vse-aipro-') fail('EACCES');
  return real.mkdtempSync(prefix, ...args);
};
fs.readFileSync = (file, ...args) => {
  if (mode === 'pyout-denied' && path.basename(String(file)) === 'result.pyout.json') fail('EACCES');
  return real.readFileSync(file, ...args);
};
fs.renameSync = (...args) => {
  ++renames;
  if (mode === 'rename-failed') fail('EIO');
  return real.renameSync(...args);
};
if (mode === 'top-level-fault') {
  process.stderr.write = () => fail('EIO');
}
childProcess.spawnSync = (command, args) => {
  if (mode === 'spawn-threw') fail('EIO');
  if (mode === 'candidate-denied' && command !== core) fail('EIO');
  if (mode === 'fallback-python' && command !== fallback) fail('EIO');
  if (payload !== null) real.writeFileSync(args[args.indexOf('--pyout') + 1], payload);
  const stderr = mode === 'top-level-fault'
    ? 'runtime_error: injected_safe_code\n'
    : 'Traceback: sensitive filesystem path C:/private/data\n';
  return {
    status: mode === 'no-status' ? null : status, stderr,
    signal: mode === 'signaled' ? 'SIGTERM' : null,
    error: mode === 'spawn-error' ? new Error('sensitive process details') : undefined,
  };
};
syncBuiltinESMExports();
""", encoding="utf-8")
    missing_runner = tmp_path / "missing-core"
    missing_runner.mkdir()
    for name in ("vse_run.mjs", "vse_runtime.mjs"):
        shutil.copyfile(runner.parent / name, missing_runner / name)
    case_file = tmp_path / "runner-case.json"
    env["VSE_TEST_CASE"] = str(case_file)

    def run(mode, expected_exit=70, expected_code=None, *, pyout=None, raw=None,
            status=0, renames=0, omit_py=False, expected_env=None, script=runner):
        case_env = dict(env)
        actual_py = case_env["IDC_AI_MANAGED_PYTHON"]
        if omit_py:
            del case_env["IDC_AI_MANAGED_PYTHON"]
        if mode in {"python-missing", "python-directory"}:
            case_env["IDC_AI_MANAGED_PYTHON"] = str(work if mode == "python-directory" else tmp_path / "missing.exe")
        case_file.write_text(json.dumps({
            "mode": mode, "status": status, "py": actual_py,
            "core": str(python_core / "1.0/python.exe"),
            "fallback": str(python_fallback / "python.exe"),
            "payload": json.dumps(pyout, ensure_ascii=False) if pyout is not None else raw,
        }), encoding="utf-8")
        request_command = (pyout or {}).get("command")
        cli_args = request_command.split(".") if isinstance(request_command, str) else []
        proc = subprocess.run(
            [_node_exe(), "--import", preload.as_uri(), str(script), *cli_args],
            cwd=work, env=case_env, capture_output=True, timeout=30,
        )
        assert proc.returncode == expected_exit, (mode, proc.stdout, proc.stderr)
        assert not proc.stderr, (mode, proc.stderr)
        assert len(proc.stdout.splitlines()) == 1, (mode, proc.stdout)
        reply = json.loads(proc.stdout)
        jsonschema.validate(reply, _aipro_schema())
        assert (work / "rename-count").read_text(encoding="ascii") == str(renames), mode
        if expected_env is not None:
            assert reply == expected_env, mode
        elif expected_code:
            assert reply["error"] == {"code": expected_code, "retryable": False}, mode
            assert reply["status"] == ("invalid_request" if expected_exit == 21 else "internal_error"), mode
            assert reply["command"] == (sign["command"] if renames or expected_exit == 21 else None), mode
            assert reply["meta"]["source"] == (sign["source"] if renames or expected_exit == 21 else None), mode
        _assert_no_temp_leaks(env)

    run("core-missing", expected_code="vse_core_missing", script=missing_runner / runner.name)
    for mode, error, omit_py in (
        ("core-denied", "unexpected_error", False),
        ("python-missing", "managed_python_missing", False),
        ("python-directory", "managed_python_missing", False),
        ("python-denied", "unexpected_error", False),
        ("component-lstat-denied", "unexpected_error", True),
        ("component-enum-denied", "unexpected_error", True),
        ("temp-denied", "unexpected_error", False),
        ("top-level-fault", "unexpected_error", False),
        ("spawn-threw", "python_exec_failed", False),
        ("spawn-error", "python_exec_failed", False),
        ("signaled", "python_exec_failed", False),
        ("no-status", "python_exec_failed", False),
        ("no-pyout", "python_exec_failed", False),
        ("pyout-denied", "empty_pyout", False),
    ):
        provide_pyout = mode in {"spawn-error", "signaled", "no-status", "pyout-denied"}
        run(mode, expected_code=error, omit_py=omit_py, pyout=sign if provide_pyout else None)

    for raw in ('{"exitCode":', "null", "[]"):
        run("bad-pyout", expected_code="empty_pyout", raw=raw)

    for mode, payload, child_status in (
        ("missing-exit", {k: v for k, v in sign.items() if k != "exitCode"}, 0),
        ("non-integer-exit", {**sign, "exitCode": 0.5}, 0),
        ("unknown-exit", {**sign, "exitCode": 22}, 22),
        ("child-exit-disagrees", sign, 10),
        ("invalid-stdout", {**sign, "stdoutLine": "not json"}, 0),
        ("multiple-lines", {**sign, "stdoutLine": sign["stdoutLine"] + "{}\n"}, 0),
        ("multiple-line-endings", {**sign, "stdoutLine": sign["stdoutLine"].rstrip() + "\r\n\n"}, 0),
        ("inconsistent-status", {**sign, "status": "empty"}, 0),
        ("missing-command", {k: v for k, v in sign.items() if k != "command"}, 0),
        ("inconsistent-command", {**sign, "command": "help"}, 0),
        ("inconsistent-source", {**sign, "source": "static"}, 0),
        ("error-with-files", {**chart_pyout, "files": sign["files"], "targetDir": sign["targetDir"]}, 70),
    ):
        run(mode, expected_code="empty_pyout", pyout=payload, status=child_status)

    for mode, changes in (
        ("partial-meta", {"meta": {"source": sign["source"]}}),
        ("extra-envelope-key", {"extra": True}),
        ("bad-warning-type", {"meta": {**sign_env["meta"], "warnings": {}}}),
        ("inconsistent-stdout-status", {"status": "empty"}),
        ("object-prototype-status", {"status": "toString"}),
        ("artifact-count", {"artifacts": []}),
        ("non-object-data", {"data": []}),
    ):
        payload = {**sign, "stdoutLine": json.dumps({**sign_env, **changes})}
        run(mode, expected_code="empty_pyout", pyout=payload)

    for error in (
        {"code": "unknown", "retryable": False},
        {"code": "chart_cid_mismatch", "retryable": True},
        {"code": "chart_cid_mismatch", "retryable": False, "detail": "sensitive"},
    ):
        raw_line = json.dumps({**chart_error, "error": error})
        run("bad-error-70", expected_code="empty_pyout", pyout={**chart_pyout, "stdoutLine": raw_line}, status=70)

    assert not (work / sign["targetDir"]).exists()
    run("valid-error", expected_env=chart_error, pyout=chart_pyout, status=70)
    run("rename-failed", expected_code="publish_failed", pyout=sign, renames=1)
    assert not (work / sign["targetDir"]).exists()
    run("sign", 0, expected_env=sign_env, pyout=sign, renames=1)
    run("output-exists", 21, expected_code="output_exists", pyout=sign)
    run("empty-chart", 10, expected_env=json.loads(empty["stdoutLine"]), pyout=empty, status=10, renames=1)
    for pyout in (sign, empty):
        for artifact in json.loads(pyout["stdoutLine"])["artifacts"]:
            data = (work / artifact["relativePath"]).read_bytes()
            assert hashlib.sha256(data).hexdigest() == artifact["sha256"]

    query_env = json.loads(query["stdoutLine"])
    run("json-only", 0, expected_env=query_env, pyout=query)
    run("json-crlf", 0, expected_env=query_env, pyout={**query, "stdoutLine": query["stdoutLine"].rstrip() + "\r\n"})
    run("json-without-newline", 0, expected_env=query_env, pyout={**query, "stdoutLine": query["stdoutLine"].rstrip()})
    run("candidate-denied", 0, expected_env=query_env, pyout=query, omit_py=True)
    (python_core / "1.0/python.exe").unlink()
    run("candidate-denied", expected_code="unexpected_error", omit_py=True)
    (python_fallback / "python.exe").touch()
    run("fallback-python", 0, expected_env=query_env, pyout=query, omit_py=True)
    (python_fallback / "python.exe").unlink()

    stage_dir = dist / "workpackages/vse-sign-daily-digest/scripts"
    for stage in ("extract_sign_run.mjs", "render_sign_run.mjs"):
        for mode, error in (("python-denied", "unexpected_error"), ("normal", "managed_python_missing")):
            stage_env = dict(env)
            case_file.write_text(json.dumps({"mode": mode, "py": env["IDC_AI_MANAGED_PYTHON"]}), encoding="utf-8")
            if mode == "normal":
                stage_env["IDC_AI_MANAGED_PYTHON"] = str(tmp_path / "missing.exe")
            proc = subprocess.run(
                [_node_exe(), "--import", preload.as_uri(), str(stage_dir / stage),
                 "--request", "unused-request", "--result", "unused-result"],
                cwd=work, env=stage_env, capture_output=True, timeout=30,
            )
            assert (proc.returncode, proc.stdout) == (70, b"")
            assert proc.stderr.decode("ascii").splitlines() == [f"runtime_error: {error}"]


def test_embedded_skill_exit70_guidance(tmp_path):
    codes_and_reasons = {
        "managed_python_missing": "未找到可用的受管 Python",
        "vse_core_missing": "未找到技能内嵌内核",
        "chart_cid_mismatch": "签署日报邮件正文引用的图表与内嵌图片不一致",
        "publish_failed": "成品校验或发布失败，无法确认完整交付",
        "python_exec_failed": "受管 Python 未正常完成结果交接",
        "empty_pyout": "无法读取或验证计算结果",
        "unexpected_error": "运行时出现未分类的内部错误，无法生成可信结果",
    }
    dist = build_all(tmp_path / "dist/aipro", repo=ROOT)
    for source, target in (("vse-sign-daily", "vse-sign-daily"), ("vse-deliverables", "vse-project-deliverables")):
        skill = ROOT / "skills" / source / "SKILL.md"
        content = skill.read_text(encoding="utf-8")
        for index, (code, reason) in enumerate(codes_and_reasons.items()):
            line, = (line for line in content.splitlines() if line.startswith(f"- `{code}`"))
            assert reason in line
            if index < 3:
                assert "立即停止，不重试" in line
        for guidance in (
            "command: null", "retryable: false", "会话首次调用", "原参数", "重新调用一次",
            "原目标目录确实不存在", "未收到有效的结构化错误码", "原始 `error.code`",
            "下一步动作", "20 / db_unavailable", "--agent-cli", "schemaVersion",
        ):
            assert guidance in content
        assert (dist / "skills" / target / "SKILL.md").read_bytes() == skill.read_bytes()


def test_workpackage_archive_reminds_before_pagination_with_actual_thresholds(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    raw = configured_report()
    raw["thresholds"] = {**raw["thresholds"], "overdueDays": 5}
    raw["summary"]["total"]["totalRate"] = "0"
    raw["flows"] = [
        {"serial": f"DEMO-{i:03}", "stage": "审批", "days": 6 if i == 53 else 2,
         "todo": [{"name": f"演示责任人{i:03}", "area": "内部", "returned": i == 54}]}
        for i in range(55)
    ]
    save(archive(root), raw)

    dist = build_all(tmp_path / "dist", repo=ROOT)
    wp_dir = dist / "workpackages/vse-sign-daily-digest"
    env = _isolated_env(tmp_path)
    candidate = tmp_path / "work"
    candidate.mkdir()
    run_id = "r" * 120 + "末尾"
    extract_request = {
        "runId": run_id, "candidateDir": str(candidate),
        "input": {"inputValues": {
            "data_source_mode": "archive", "project": "DEMO-A",
            "business_date": DATE, "data_root": str(root),
        }},
    }

    def run_stage(stage, body):
        request_path = tmp_path / f"{stage}.request.json"
        result_path = tmp_path / f"{stage}.result.json"
        request_path.write_text(json.dumps(body), encoding="utf-8")
        rc, _, err = _run_node(
            wp_dir / f"scripts/{stage}_sign_run.mjs",
            ["--request", str(request_path), "--result", str(result_path)], wp_dir, env,
        )
        assert rc == 0, err
        return json.loads(result_path.read_text(encoding="utf-8"))

    extracted = run_stage("extract", extract_request)
    assert "总签署率 0%" in extracted["summary"]
    sign_path = candidate / "sign_report.json"
    sign = json.loads(sign_path.read_text(encoding="utf-8"))
    assert sign["runId"] == run_id and sign["thresholds"]["overdueDays"] == 5
    assert len(sign["data"]["ownerGroups"]) == 50 and len(sign["urgentItems"]) == 32
    assert all(group["owner"] != "演示责任人054" for group in sign["data"]["ownerGroups"])
    run_stage("render", {"runId": run_id, "candidateDir": str(candidate), "priorArtifacts": [_prior(sign_path)]})
    lines = (candidate / "remind.txt").read_text(encoding="utf-8").splitlines()
    assert "总签单率0%" in lines[0]
    assert lines[1].startswith("⚠") and "DEMO-054" in lines[1]
    assert lines[2].startswith("⚠") and "DEMO-053" in lines[2]
    assert lines[3].startswith("●")
    assert "总签署率 0%" in (candidate / "3D单签署进展汇总.md").read_text(encoding="utf-8")


@pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell 5.1 production smoke")
def test_production_smoke_quotes_workbook_paths_and_leaves_inputs_untouched(tmp_path):
    from tools.build_aipro_pkgs import build_deploy_bundle

    powershell = shutil.which("powershell.exe")
    if not powershell:
        pytest.skip("Windows PowerShell 5.1 is unavailable")
    pil = pytest.importorskip("PIL")
    bundle_zip, _ = build_deploy_bundle(tmp_path / "smoke bundle.zip", repo=ROOT)
    root = tmp_path / "smoke bundle with spaces"
    with zipfile.ZipFile(bundle_zip) as bundle:
        bundle.extractall(root)
    smoke = root / "run_prod_smoke.ps1"
    samples = root / "samples"
    inputs = tmp_path / "user workbook directory"
    inputs.mkdir()
    workbook = inputs / "real input with spaces.xlsx"
    workbook.write_bytes(ENCRYPTED_CONTAINER_SIGNATURES[0] + bytes(1024))
    untouched = inputs / ".vse-c1-com-existing"
    untouched.mkdir()
    marker = untouched / "sentinel.txt"
    marker.write_bytes(b"keep original")
    before = workbook.read_bytes()

    env = _isolated_env(tmp_path, extra_site=Path(pil.__file__).resolve().parents[1])
    env.pop("IDC_AI_MANAGED_NODE", None)
    env.pop("IDC_AI_MANAGED_PYTHON", None)
    args = [
        powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(smoke),
        "-NodeExe", _node_exe(), "-PythonExe", sys.executable, "-TestEncryptedXlsx", str(workbook),
    ]

    def run_smoke(environment):
        proc = subprocess.run(args, cwd=root, env=environment, capture_output=True, timeout=90)
        out_base = root.with_name(f"{root.name}.prod-smoke-out")
        reports = sorted(out_base.glob("run-*/smoke-report.txt"), key=lambda p: p.stat().st_mtime_ns)
        assert reports, proc.stderr.decode("utf-8", errors="replace")
        return proc.returncode, reports[-1].read_text(encoding="utf-8")

    rc, report = run_smoke(env)
    assert rc == 0, report
    for status in (
        "PASS [C1-2a]", "PASS [C1-4a]", "PASS [C1-4a-ibom]",
        "PASS [C1-4a-ibom-inspect]", "PASS [C1-4a-ibom-verify]",
        "PASS [C1-4a-r7-realshape]", "PASS [C1-4b-block]",
        "PASS [C1-4a-tdc-verify]", "PASS [C1-4a-r8-dual]", "PASS [C1-4a-r8-config]",
        "PASS [C1-4a-r8-local]", "PASS [C1-4a-r8-tmp]",
        "SKIP [C1-4c]", "SKIP [C1-4d]", "必测检查项统计：PASS=19, FAIL=0", "可选环境项统计：",
    ):
        assert status in report, (status, report)

    if not Path(r"D:\IDC AI PRO\resources\bin\node.exe").exists() and not Path(r"C:\Program Files\IDC AI PRO\resources\bin\node.exe").exists():
        no_managed_env = {k: v for k, v in env.items() if k.upper() != "IDC_AI_MANAGED_NODE"}
        proc_no_node = subprocess.run(
            [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(smoke), "-PythonExe", sys.executable],
            cwd=root, env=no_managed_env, capture_output=True, timeout=30,
        )
        assert proc_no_node.returncode != 0

    (samples / "demo_sign_report_ibom_plain.xlsx").unlink()
    rc_no_ibom, report_no_ibom = run_smoke(env)
    assert rc_no_ibom == 1 and "FAIL [C1-4a-ibom]" in report_no_ibom
    (samples / "demo_sign_report_plain.xlsx").unlink()
    rc, report = run_smoke(env)
    assert rc == 1 and "FAIL [C1-4a]" in report
    assert sorted(p.name for p in inputs.iterdir()) == [untouched.name, workbook.name]
    assert marker.read_bytes() == b"keep original" and workbook.read_bytes() == before


def test_sanitized_partner_bundle_strips_real_seeds_and_runs_cleanly(tmp_path):
    from tools.build_aipro_pkgs import verify_sanitized_bundle

    pil = pytest.importorskip("PIL")
    san = build_all(tmp_path / "sanitized_dist", repo=ROOT, sanitized=True)
    verify_sanitized_bundle(san, repo=ROOT)
    runner = san / "skills/vse-sign-daily/scripts/vse_run.mjs"
    work = tmp_path / "ws"
    work.mkdir()
    env = _isolated_env(tmp_path, extra_site=Path(pil.__file__).resolve().parents[1])
    rc, out, err = _run_node(
        runner, [*BASE, "--fixture", "--charts", "--summary-md", "--remind", "--out-dir", "out-san"], work, env,
    )
    assert rc == 0 and not err, out
    reply = json.loads(out)
    assert reply["status"] == "ok" and len(reply["artifacts"]) == 8
    wp_dir = san / "workpackages/vse-sign-daily-digest"
    rc_v, _, _ = _run_node(wp_dir / "scripts/validate.mjs", [], wp_dir, env)
    assert rc_v == 0
    rc_s, _, _ = _run_node(wp_dir / "scripts/selftest.mjs", ["--fixture", "--out", str(tmp_path / "wp_st")], wp_dir, env)
    assert rc_s == 0


@pytest.mark.parametrize("variant", ["tdc", "ibom"])
@pytest.mark.parametrize("reverse_rows", [False, True])
def test_inspect_and_show_agree_on_exact_project_buckets(tmp_path, monkeypatch, capsysbinary, variant, reverse_rows):
    from services.agent_cli import aipro
    from services.tdc_official_rows import variant_file_headers

    jsonschema = pytest.importorskip("jsonschema")
    schema = _aipro_schema()
    monkeypatch.chdir(tmp_path)

    def unexpected_db_access(*args):
        pytest.fail("offline inspect without an explicit root accessed the desktop database")

    monkeypatch.setattr(aipro, "resolve_data_source", unexpected_db_access)
    short = "A/B [CKD], 总成"
    prefix = "长车型" * 33
    projects = [short, prefix + "甲", prefix + "乙"]
    serials = ("3D-20261201-001", "IBOM-20261119-01", "202612010001")
    shared = {
        "流水单号": serials[0], "零件号": "2450123456", "零件名称": "普通支架",
        "状态": "审批中", "申请日期": "2026-11-01", "车身": "合成甲(未签)",
        "待审批人员": "合成甲", "应签人数": 1, "已签人数": 0, "未签人数": 1,
    }
    rows = [
        {**shared, "项目/车型": short},
        {**shared, "项目/车型": projects[1], "车身": "合成乙(未签)", "待审批人员": "合成乙"},
        {**shared, "项目/车型": projects[2]},
        *[{**shared, "项目/车型": short, "流水单号": serial} for serial in serials[1:]],
        {**shared, "项目/车型": "取消车型", "状态": "取消" if variant == "ibom" else "已废弃"},
    ]
    headers = variant_file_headers("data_model", variant)
    assert len(headers) == 47
    _build_plain_xlsx(tmp_path / "source.xlsx", headers, rows[::-1] if reverse_rows else rows)

    def invoke_aipro(action, *flags):
        code = aipro.main(["sign-daily", action, "--business-date", DATE, "--input-file", "source.xlsx", *flags])
        reply = json.loads(capsysbinary.readouterr().out)
        jsonschema.validate(reply, schema)
        return code, reply

    code, reply = invoke_aipro("inspect")
    assert code == 0, reply
    counts = {row["project"]: row for row in reply["data"]["projects"]}
    assert set(counts) == set(projects)
    assert len({row["selectionId"] for row in counts.values()}) == 3
    code, reply = invoke_aipro("inspect", "--project-filter", "a/b [ckd],")
    assert code == 0, reply
    assert [row["project"] for row in reply["data"]["projects"]] == [short]
    code, reply = invoke_aipro("show", "--project", "A/B")
    assert code == 11 and reply["error"]["code"] == "scope_absent"

    for project, flow_count in zip(projects, (3, 1, 1)):
        per_source = {"tdc": 0, "ibom": 0, variant: flow_count}
        code, reply = invoke_aipro("inspect", "--project", project)
        assert code == 0, reply
        assert reply["data"]["selectedProject"] == project
        assert reply["data"]["desktopConclusionsSource"] is None
        preview = reply["data"]["summaryPreview"]
        assert preview["flows"] == counts[project]["flows"] == flow_count
        assert preview["sourceCounts"] == counts[project]["sourceCounts"] == per_source

        artifacts = ("--summary-md", "--remind", "--out-dir", "daily-20261202-01") if project == short else ()
        code, reply = invoke_aipro("show", "--project", project, *artifacts)
        assert code == 0, reply
        data = reply["data"]
        assert data["project"] == project and data["scope"]["projects"] == [project]
        assert data["summary"]["total"]["flows"] == flow_count
        assert data["provenance"]["sourceCounts"] == per_source
        if project == short:
            assert {item["serial"] for group in data["ownerGroups"] for item in group["items"]} == set(serials)
            folder = tmp_path / "daily-20261202-01"
            markdown = (folder / "3D单签署进展汇总.md").read_text(encoding="utf-8")
            assert markdown.startswith(r"# 3D单签署进展汇总（A/B \[CKD\], 总成")
            for artifact in (markdown, (folder / "remind.txt").read_text(encoding="utf-8")):
                assert all(serial in artifact for serial in serials)


@pytest.mark.parametrize("project", ["型" * 257, "demo@example.invalid"])
def test_inspect_fails_closed_on_unreturnable_project(tmp_path, monkeypatch, capsysbinary, project):
    from services.agent_cli import aipro

    monkeypatch.chdir(tmp_path)
    write_txt(tmp_path / "source.txt", [{"流水单号": "DEMO-01", "项目/车型": project, "状态": "审批中"}])
    args = ["sign-daily", "inspect", "--business-date", DATE, "--input-file", "source.txt"]
    assert aipro.main(args) == 13
    reply = json.loads(capsysbinary.readouterr().out)
    assert reply["error"]["code"] == "gate_unverified" and reply["data"] is None
    assert aipro.main([*args, "--project", project]) == 21
    reply = json.loads(capsysbinary.readouterr().out)
    assert reply["error"]["code"] == "invalid_arguments" and reply["data"] is None


@pytest.mark.parametrize("name, key", [
    ("前 /右前门内板", "前前门内板"),
    ("2450123456 前围板", "2450123456前围板"),
    ("0211234567 前围板", None),
    ("前保险杠本体 13812345678", None),
])
def test_inspect_review_name_round_trip_and_sensitive_key_block(tmp_path, monkeypatch, capsysbinary, name, key):
    from services.agent_cli import aipro

    monkeypatch.chdir(tmp_path)
    write_txt(tmp_path / "source.txt", [
        {"流水单号": "DEMO-01", "项目/车型": "DEMO-A", "状态": "审批中", "零件号": "2450123456", "零件名称": name},
    ])
    code = aipro.main([
        "sign-daily", "inspect", "--business-date", DATE, "--input-file", "source.txt", "--project", "DEMO-A",
    ])
    reply = json.loads(capsysbinary.readouterr().out)
    if key is None:
        assert code == 13 and reply["error"]["code"] == "gate_unverified" and reply["data"] is None
    else:
        assert code == 0, reply
        item, = reply["data"]["reviewItems"]
        assert item["key"] == key and item["names"] == [name]


def test_workpackage_extract_keeps_exact_project_and_urgent_serial(tmp_path, capsysbinary):
    from services.agent_cli import aipro

    project = "长车型" * 33 + " [CKD]"
    serial = "202612010001"
    report_path = tmp_path / "source.txt"
    write_txt(report_path, [{
        "流水单号": serial, "项目/车型": project, "状态": "审批中", "应签人数": 1, "已签人数": 0,
        "申请日期": "2026-11-01", "车身": "合成甲(未签)", "待审批人员": "合成甲",
    }])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    req, res = tmp_path / "request.json", tmp_path / "result.json"

    def extract(value):
        req.write_text(json.dumps({
            "runId": "wave1", "candidateDir": str(candidate),
            "input": {"inputValues": {"project": value, "business_date": DATE, "data_source_mode": "file"}},
            "inputSnapshots": [{"role": "report_file", "snapshotPath": str(report_path)}],
        }), encoding="utf-8")
        return aipro.main(["wp-extract", "--request", str(req), "--result", str(res)])

    for value, error in ((" " + project, b"invalid_arguments"), ("   ", b"missing_project"), (123, b"invalid_arguments")):
        assert extract(value) == 21
        assert error in capsysbinary.readouterr().err
        assert not list(candidate.iterdir()) and not res.exists()
    assert extract(project) == 0
    result = json.loads(res.read_text(encoding="utf-8"))
    report = next(item for item in result["outputs"]["files"] if item["role"] == "sign_report")
    sign_report = json.loads(report["content"])
    assert sign_report["data"]["project"] == project
    assert sign_report["urgentItems"][0]["serial"] == serial


def test_nudge_plan_accepts_matching_business_serial_and_rejects_sensitive_value():
    from services.agent_cli.aipro import _sanitize_nudge_plan

    serial, unsafe = "3D-20261201-001", "13812345678"
    items = [{"serial": value} for value in (serial, unsafe)]
    ledger = {"ownerGroups": [{"owner": "合成甲", "items": items}]}
    plan = {"owners": [{"owner": "合成甲", "items": [{**item, "nudge": "请复核"} for item in items]}]}

    clean, _ = _sanitize_nudge_plan(plan, ledger)

    assert clean["owners"][0]["items"] == [{"serial": serial, "nudge": "请复核"}]


@pytest.mark.parametrize("part", ["2450123456", "2450123456 前围板"])
def test_d5_forms_round_trip_business_serial_and_part_number(tmp_path, part):
    from tests.test_agent_cli_forms import query, values_for

    key = "tdc_data_model"
    serial = "3D-20261201-001"
    values = values_for(key, **{"项目/车型": "F620S", "流水单号": serial, "零件号": part, "状态": "2"})
    root = form_database(tmp_path, key, [(values, {"stage": "F620S", "status": "2"}, {})])
    with closing(sqlite3.connect(root / "data" / "vse_toolbox.db")) as db:
        db.execute("CREATE TABLE data_model_vehicle_arch_links(vehicle,serial,active)")
        db.execute("INSERT INTO data_model_vehicle_arch_links VALUES ('F625M',?,1)", (serial,))
        db.commit()

    code, reply = query(tmp_path, root, key)

    assert code == 0, reply
    assert reply["data"]["d5"]["linkDetails"][0]["serial"] == serial
    assert any(item["handoff"]["recordNo"] == serial and item["handoff"]["partNo"] == part
               for item in reply["data"]["focusItems"])


def test_phase2_offline_inspect_and_conclusions_confirmation_closure(tmp_path):
    import hmac as hmac_mod

    from plugins.sign_daily.service import SnapshotStore

    jsonschema = pytest.importorskip("jsonschema")
    pil = pytest.importorskip("PIL")
    schema = _aipro_schema()

    dist = build_all(tmp_path / "dist", repo=ROOT)
    runner = dist / "skills/vse-sign-daily/scripts/vse_run.mjs"
    wp_dir = dist / "workpackages/vse-sign-daily-digest"
    work = tmp_path / "work"
    work.mkdir()
    env = _isolated_env(tmp_path, extra_site=Path(pil.__file__).resolve().parents[1])

    header = ["序号", *official_contract_headers("data_model")[1:]]
    full_project = "SYNTH-P 2027 LHD"
    current_rows = [
        {
            "流水单号": "SYN-01", "零件号": "SP-1", "零件名称": "前保险杠本体",
            "项目/车型": full_project, "序号": 1, "状态": "审批中", "申请日期": DATE,
            "造型": "合成甲", "车身": "合成甲(未签)", "待审批人员": "合成甲", "应签人数": 1, "已签人数": 0,
        },
        {
            "流水单号": "SYN-02", "零件号": "SP-2", "零件名称": "普通支架",
            "项目/车型": full_project, "序号": 2, "状态": "已发布", "申请日期": DATE,
            "造型": "合成甲", "车身": "合成甲", "待审批人员": "", "应签人数": 1, "已签人数": 1,
        },
        {
            "流水单号": "OTH-01", "零件号": "OP-1", "零件名称": "普通支架",
            "项目/车型": "OTHER-P", "序号": 3, "状态": "已发布", "申请日期": DATE,
            "造型": "合成甲", "车身": "合成甲", "待审批人员": "", "应签人数": 1, "已签人数": 1,
        },
    ]
    baseline_rows = [
        current_rows[0],
        {
            "流水单号": "SYN-00", "零件号": "SP-0", "零件名称": "后保险杠本体",
            "项目/车型": full_project, "序号": 2, "状态": "已发布", "申请日期": "2026-11-23",
            "造型": "合成甲", "车身": "合成甲", "待审批人员": "", "应签人数": 1, "已签人数": 1,
        },
    ]
    _build_plain_xlsx(work / "ibom_cur.xlsx", header, current_rows)
    _build_plain_xlsx(work / "ibom_base.xlsx", header, baseline_rows)

    # 1) 项目发现（简码过滤只返回精确原值，绝不自动代选出报）
    rc_list, out_list, err_list = _run_node(
        runner,
        ["sign-daily", "inspect", "--business-date", DATE, "--input-file", "ibom_cur.xlsx", "--project-filter", "SYNTH-P"],
        work, env,
    )
    assert rc_list == 0 and not err_list, out_list
    rep_list = json.loads(out_list)
    jsonschema.validate(rep_list, schema)
    assert rep_list["data"]["selectedProject"] is None
    assert rep_list["data"]["readyToShow"] is False
    assert [p["project"] for p in rep_list["data"]["projects"]] == [full_project]

    # 2) 简码直接 show 仍按精确匹配返回 scope_absent；完整名未确认长周期返回 long_cycle_review
    rc_short, out_short, _ = _run_node(
        runner, ["sign-daily", "show", "--project", "SYNTH-P", "--business-date", DATE, "--input-file", "ibom_cur.xlsx"],
        work, env,
    )
    assert rc_short == 11 and json.loads(out_short)["error"]["code"] == "scope_absent"

    rc_blk, out_blk, _ = _run_node(
        runner, [
            "sign-daily", "show", "--project", full_project, "--business-date", DATE,
            "--input-file", "ibom_cur.xlsx", "--baseline-file", "ibom_base.xlsx", "--baseline-date", "2026-11-23",
            "--summary-md", "--out-dir", "blocked_lc",
        ],
        work, env,
    )
    assert rc_blk == 13 and json.loads(out_blk)["error"]["code"] == "long_cycle_review"
    assert not (work / "blocked_lc").exists()

    # 3) 预检完整项目 + 含基线 + 只读查询本机桌面结论表
    desktop_root = tmp_path / "desktop_vse"
    (desktop_root / "data").mkdir(parents=True)
    with closing(sqlite3.connect(desktop_root / "data" / "vse_toolbox.db")) as conn:
        store = SnapshotStore(conn, "p_sign_daily_")
        _, migrate = store.migration()
        migrate(conn)
        conn.execute(
            f"INSERT INTO {store.conclusion_table} VALUES (?,?,?,?,?,?)",
            (full_project, "前保险杠本体", 1, "hit", "R1", "2026-11-24T08:00:00Z"),
        )
        conn.commit()

    rc_insp, out_insp, err_insp = _run_node(
        runner, [
            "--data-root", str(desktop_root), "sign-daily", "inspect",
            "--business-date", DATE, "--input-file", "ibom_cur.xlsx",
            "--baseline-file", "ibom_base.xlsx", "--baseline-date", "2026-11-23",
            "--project", full_project,
        ],
        work, env,
    )
    assert rc_insp == 0 and not err_insp, out_insp
    rep_insp = json.loads(out_insp)
    jsonschema.validate(rep_insp, schema)
    idata = rep_insp["data"]
    assert idata["readyToShow"] is False and idata["desktopConclusionsSource"] == "sqlite"
    by_key = {item["key"]: item for item in idata["reviewItems"]}
    assert "前保险杠本体" in by_key and by_key["前保险杠本体"]["desktopConclusion"] is True
    assert "后保险杠本体" in by_key and by_key["后保险杠本体"]["baselineFlows"] == 1
    assert by_key["后保险杠本体"]["desktopConclusion"] is None

    def make_confirm_doc(*, receipt_key: str | None = None, **overrides):
        from datetime import datetime, timezone

        doc = {
            "schemaVersion": "1.0",
            "kind": "sign_daily_long_cycle_conclusions",
            "confirmedByHuman": True,
            "confirmedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": "human_confirm",
            "project": full_project,
            "businessDate": DATE,
            "baselineDate": "2026-11-23",
            "inputSha256": idata["inputSha256"],
            "baselineSha256": idata["baselineSha256"],
            "seedVersion": idata["seedVersion"],
            "rulesDigest": idata["rulesDigest"],
            "reviewDigest": idata["reviewDigest"],
            "decisions": [
                {"candidateId": item["candidateId"], "key": item["key"], "include": item["defaultInclude"]}
                for item in idata["reviewItems"]
            ],
        }
        doc.update(overrides)
        if receipt_key is not None:
            body = {k: v for k, v in doc.items() if k != "receiptSignature"}
            canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            doc["receiptSignature"] = hmac_mod.new(receipt_key.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
        return doc

    # 4) 严格防篡改矩阵：缺项/多出项/重复项/未人工确认/哈希不匹配/缺宿主回执均阻断且零落盘
    tamper_cases = [
        ("missing_item", make_confirm_doc(decisions=[
            {"candidateId": idata["reviewItems"][0]["candidateId"], "key": idata["reviewItems"][0]["key"], "include": True}
        ])),
        ("dup_item", make_confirm_doc(decisions=[
            {"candidateId": idata["reviewItems"][0]["candidateId"], "key": idata["reviewItems"][0]["key"], "include": True},
            {"candidateId": idata["reviewItems"][0]["candidateId"], "key": idata["reviewItems"][0]["key"], "include": True},
        ])),
        ("extra_item", make_confirm_doc(decisions=[
            *[{"candidateId": it["candidateId"], "key": it["key"], "include": True} for it in idata["reviewItems"]],
            {"candidateId": "lc_0000000000000000", "key": "编造零件", "include": False},
        ])),
        ("not_human", make_confirm_doc(confirmedByHuman=False)),
        ("wrong_input_sha", make_confirm_doc(inputSha256="0" * 64)),
        ("wrong_base_sha", make_confirm_doc(baselineSha256="f" * 64)),
        ("wrong_review_digest", make_confirm_doc(reviewDigest="a" * 64)),
    ]
    for label, bad_doc in tamper_cases:
        cfile = work / f"bad_{label}.json"
        cfile.write_text(json.dumps(bad_doc, ensure_ascii=False), encoding="utf-8")
        rc_t, out_t, _ = _run_node(
            runner, [
                "sign-daily", "show", "--project", full_project, "--business-date", DATE,
                "--input-file", "ibom_cur.xlsx", "--baseline-file", "ibom_base.xlsx", "--baseline-date", "2026-11-23",
                "--conclusions-file", cfile.name, "--summary-md", "--out-dir", f"bad_out_{label}",
            ],
            work, env,
        )
        rep_t = json.loads(out_t)
        assert rc_t == 13 and rep_t["error"]["code"] == "conclusions_unverified", (label, rep_t)
        assert not (work / f"bad_out_{label}").exists()
        jsonschema.validate(rep_t, schema)

    # 宿主启用不可伪造回执密钥时：无签名/错签名阻断，正确 HMAC 通过并出全套 8 件产物
    receipt_env = {**env, "IDC_AI_HUMAN_RECEIPT_KEY": "host-test-secret-key"}
    unsigned_file = work / "unsigned.json"
    unsigned_file.write_text(json.dumps(make_confirm_doc(), ensure_ascii=False), encoding="utf-8")
    rc_nosig, out_nosig, _ = _run_node(
        runner, [
            "sign-daily", "show", "--project", full_project, "--business-date", DATE,
            "--input-file", "ibom_cur.xlsx", "--baseline-file", "ibom_base.xlsx", "--baseline-date", "2026-11-23",
            "--conclusions-file", unsigned_file.name,
        ],
        work, receipt_env,
    )
    assert rc_nosig == 13 and json.loads(out_nosig)["error"]["code"] == "conclusions_unverified"

    signed_file = work / "confirmed.json"
    signed_file.write_text(
        json.dumps(make_confirm_doc(receipt_key="host-test-secret-key"), ensure_ascii=False),
        encoding="utf-8",
    )
    rc_ok, out_ok, err_ok = _run_node(
        runner, [
            "sign-daily", "show", "--project", full_project, "--business-date", DATE,
            "--input-file", "ibom_cur.xlsx", "--baseline-file", "ibom_base.xlsx", "--baseline-date", "2026-11-23",
            "--conclusions-file", signed_file.name, "--charts", "--summary-md", "--remind", "--out-dir", "daily-20261202-01",
        ],
        work, receipt_env,
    )
    assert rc_ok == 0 and not err_ok, out_ok
    rep_ok = json.loads(out_ok)
    jsonschema.validate(rep_ok, schema)
    assert rep_ok["data"]["provenance"]["sourceCounts"] == {"tdc": 0, "ibom": 2}
    assert rep_ok["data"]["summary"]["longCycle"]["flows"] == 1
    assert rep_ok["data"]["baseline"]["longCycle"]["flows"] == 2
    assert len(rep_ok["artifacts"]) == 8
    assert "单源 iBOM（2 份" in (work / "daily-20261202-01" / "3D单签署进展汇总.md").read_text(encoding="utf-8")

    # 5) WorkPackage stage① 同步支持 conclusions_file 闭环
    wp_out = tmp_path / "wp_confirmed"
    wp_out.mkdir()
    wp_req = tmp_path / "wp_conf.request.json"
    wp_res = tmp_path / "wp_conf.result.json"
    wp_req.write_text(json.dumps({
        "runId": "run-phase2-confirmed",
        "candidateDir": str(wp_out),
        "input": {"inputValues": {
            "data_source_mode": "file", "project": full_project,
            "business_date": DATE, "baseline_date": "2026-11-23",
        }},
        "inputSnapshots": [
            {"role": "report_file", "snapshotPath": str(work / "ibom_cur.xlsx")},
            {"role": "baseline_file", "snapshotPath": str(work / "ibom_base.xlsx")},
            {"role": "conclusions_file", "snapshotPath": str(signed_file)},
        ],
    }), encoding="utf-8")
    rc_wp, _, err_wp = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs", ["--request", str(wp_req), "--result", str(wp_res)],
        wp_dir, receipt_env,
    )
    assert rc_wp == 0, err_wp
    wp_sign = json.loads((wp_out / "sign_report.json").read_text(encoding="utf-8"))
    assert wp_sign["data"]["provenance"]["sourceCounts"] == {"tdc": 0, "ibom": 2}
    assert wp_sign["data"]["summary"]["longCycle"]["flows"] == 1


def test_wave2_inspect_paginates_large_review_sets_and_enforces_full_signoff(tmp_path, monkeypatch, capsysbinary):
    import hmac as hmac_mod
    from datetime import datetime, timedelta, timezone

    from services.agent_cli import aipro
    from services.tdc_official_rows import variant_file_headers

    jsonschema = pytest.importorskip("jsonschema")
    schema = _aipro_schema()
    monkeypatch.chdir(tmp_path)

    headers = variant_file_headers("data_model", "ibom")
    project = "SYNTH-PAGE 2027 [CKD]"
    base_row = {
        "项目/车型": project, "状态": "审批中", "申请日期": DATE,
        "造型": "合成甲", "车身": "合成甲(未签)", "待审批人员": "合成甲", "应签人数": 1, "已签人数": 0,
    }
    # 44 today candidates + 1 baseline-only candidate = 45 long Chinese names genuinely > 32 KiB.
    today_rows = [
        {
            **base_row,
            "序号": i,
            "流水单号": f"IBOM-20261202-{i:03d}",
            "零件号": f"245012{i:04d}",
            "零件名称": f"前门内板超长车身结构模块第{i:03d}号" + "专用强化结构单元" * 16,
        }
        for i in range(1, 45)
    ]
    # Also add an unrelated unrenderable project row to verify it does not DoS selected --project.
    today_rows.append({
        **base_row, "序号": 999, "项目/车型": "dirty@example.invalid",
        "流水单号": "IBOM-20261202-999", "零件号": "2450129999", "零件名称": "普通支架",
    })
    baseline_rows = [
        today_rows[0],
        {
            **base_row,
            "序号": 2,
            "流水单号": "IBOM-20261201-045",
            "零件号": "2450120045",
            "零件名称": "后侧门外板基线独有超长车身结构模块第045号" + "专用强化结构单元" * 16,
            "申请日期": "2026-11-23",
        },
    ]
    _build_plain_xlsx(tmp_path / "cur45.xlsx", headers, today_rows)
    _build_plain_xlsx(tmp_path / "base45.xlsx", headers, baseline_rows)

    def call_aipro(*args):
        code = aipro.main(list(args))
        raw = capsysbinary.readouterr().out
        assert raw.endswith(b"\n") and len(raw.splitlines()) == 1
        reply = json.loads(raw.decode("utf-8"))
        jsonschema.validate(reply, schema)
        return code, raw, reply

    base_inspect = (
        "sign-daily", "inspect", "--business-date", DATE,
        "--input-file", "cur45.xlsx", "--baseline-file", "base45.xlsx", "--baseline-date", "2026-11-23",
        "--project", project,
    )

    # Non-paginated inspect must fail closed (never silently truncate reviewItems).
    rc_np, _, rep_np = call_aipro(*base_inspect)
    assert rc_np == 13 and rep_np["error"]["code"] == "output_budget_exceeded"

    # Paginated traversal: every page <= 32768 UTF-8 bytes, shared digest, strict order, no dups/gaps.
    collected = []
    seen_keys = set()
    offset = 0
    digest = None
    first_data = None
    pages = 0
    while offset is not None:
        page_args = [*base_inspect, "--review-offset", str(offset)]
        if digest is not None:
            page_args.extend(["--review-digest", digest])
        rc_p, raw_p, rep_p = call_aipro(*page_args)
        assert rc_p == 0, rep_p
        assert len(raw_p) <= 32768
        pdata = rep_p["data"]
        if first_data is None:
            first_data = pdata
            digest = pdata["reviewDigest"]
        else:
            assert pdata["reviewDigest"] == digest
        assert pdata["readyToShow"] is False
        rpage = pdata["reviewPage"]
        assert rpage["offset"] == offset and rpage["total"] == 45
        assert 1 <= rpage["returned"] == len(pdata["reviewItems"]) <= 100
        for item in pdata["reviewItems"]:
            assert item["key"] not in seen_keys
            seen_keys.add(item["key"])
            collected.append(item)
        offset = rpage["nextOffset"]
        pages += 1
        assert pages <= 20
    assert pages >= 2 and len(collected) == 45
    assert [it["key"] for it in collected] == sorted(it["key"] for it in collected)
    assert any(it["baselineFlows"] == 1 and it["todayFlows"] == 0 for it in collected)

    # offset > 0 without --review-digest -> 21 / review_digest_required; stale digest -> 13 / review_digest_mismatch.
    rc_req, _, rep_req = call_aipro(*base_inspect, "--review-offset", "1")
    assert rc_req == 21 and rep_req["error"]["code"] == "review_digest_required"
    rc_mm, _, rep_mm = call_aipro(*base_inspect, "--review-offset", "1", "--review-digest", "0" * 64)
    assert rc_mm == 13 and rep_mm["error"]["code"] == "review_digest_mismatch"
    rc_oob, _, rep_oob = call_aipro(*base_inspect, "--review-offset", "45", "--review-digest", digest)
    assert rc_oob == 21 and rep_oob["error"]["code"] == "invalid_review_offset"

    # 512 KiB conclusions budget pre-check.
    with monkeypatch.context() as ctx:
        ctx.setattr(aipro, "_CONCLUSIONS_MAX_BYTES", 256)
        rc_cb, _, rep_cb = call_aipro(*base_inspect, "--review-offset", "0")
        assert rc_cb == 13 and rep_cb["error"]["code"] == "conclusions_budget_exceeded"

    # Full signoff works for both CLI show and WP wp-extract (with HMAC).
    receipt_key = "wave2-hmac-secret"
    monkeypatch.setenv("IDC_AI_HUMAN_RECEIPT_KEY", receipt_key)

    def make_doc(*, key_override=receipt_key, **overrides):
        doc = {
            "schemaVersion": "1.0",
            "kind": "sign_daily_long_cycle_conclusions",
            "confirmedByHuman": True,
            "confirmedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": "human_confirm",
            "project": project,
            "businessDate": DATE,
            "baselineDate": "2026-11-23",
            "inputSha256": first_data["inputSha256"],
            "baselineSha256": first_data["baselineSha256"],
            "seedVersion": first_data["seedVersion"],
            "rulesDigest": first_data["rulesDigest"],
            "reviewDigest": digest,
            "decisions": [
                {"candidateId": it["candidateId"], "key": it["key"], "include": it["defaultInclude"]}
                for it in collected
            ],
        }
        doc.update(overrides)
        if key_override is not None:
            body = {k: v for k, v in doc.items() if k != "receiptSignature"}
            canon = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
            doc["receiptSignature"] = hmac_mod.new(key_override.encode("utf-8"), canon, hashlib.sha256).hexdigest()
        return doc

    # Negative tamper matrix (zero published output on every failure).
    bad_cases = [
        ("missing_one", make_doc(decisions=[
            {"candidateId": it["candidateId"], "key": it["key"], "include": True} for it in collected[:-1]
        ])),
        ("extra_one", make_doc(decisions=[
            *[{"candidateId": it["candidateId"], "key": it["key"], "include": True} for it in collected],
            {"candidateId": "lc_0000000000000000", "key": "额外零件", "include": False},
        ])),
        ("dup_one", make_doc(decisions=[
            {"candidateId": collected[0]["candidateId"], "key": collected[0]["key"], "include": True},
            {"candidateId": collected[0]["candidateId"], "key": collected[0]["key"], "include": True},
            *[{"candidateId": it["candidateId"], "key": it["key"], "include": True} for it in collected[2:]],
        ])),
        ("changed_key", make_doc(decisions=[
            {"candidateId": collected[0]["candidateId"], "key": collected[0]["key"] + "改", "include": True},
            *[{"candidateId": it["candidateId"], "key": it["key"], "include": True} for it in collected[1:]],
        ])),
        ("expired_at", make_doc(confirmedAt=(datetime.now(timezone.utc) - timedelta(days=31)).isoformat(timespec="seconds"))),
        ("future_at", make_doc(confirmedAt=(datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(timespec="seconds"))),
        ("bad_hmac", make_doc(key_override="wrong-secret")),
    ]
    for label, doc in bad_cases:
        cf = tmp_path / f"t_{label}.json"
        cf.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        rc_b, _, rep_b = call_aipro(
            "sign-daily", "show", "--project", project, "--business-date", DATE,
            "--input-file", "cur45.xlsx", "--baseline-file", "base45.xlsx", "--baseline-date", "2026-11-23",
            "--conclusions-file", cf.name, "--summary-md", "--out-dir", f"out_{label}",
        )
        assert rc_b == 13 and rep_b["error"]["code"] == "conclusions_unverified", (label, rep_b)
        assert not (tmp_path / f"out_{label}").exists()

    valid_file = tmp_path / "confirmed45.json"
    valid_file.write_text(json.dumps(make_doc(), ensure_ascii=False), encoding="utf-8")
    rc_show, _, rep_show = call_aipro(
        "sign-daily", "show", "--project", project, "--business-date", DATE,
        "--input-file", "cur45.xlsx", "--baseline-file", "base45.xlsx", "--baseline-date", "2026-11-23",
        "--conclusions-file", valid_file.name, "--summary-md", "--remind", "--out-dir", "daily-45",
    )
    assert rc_show == 0, rep_show
    assert (tmp_path / "daily-45" / "3D单签署进展汇总.md").is_file()

    # Changed input or baseline invalidates the confirmed file.
    _build_plain_xlsx(tmp_path / "cur45_changed.xlsx", headers, today_rows[:-1])
    rc_ci, _, rep_ci = call_aipro(
        "sign-daily", "show", "--project", project, "--business-date", DATE,
        "--input-file", "cur45_changed.xlsx", "--baseline-file", "base45.xlsx", "--baseline-date", "2026-11-23",
        "--conclusions-file", valid_file.name,
    )
    assert rc_ci == 13 and rep_ci["error"]["code"] == "conclusions_unverified"

    # WP wp-extract accepts the full 45-item signoff.
    wp_cand = tmp_path / "wp45"
    wp_cand.mkdir()
    wp_req, wp_res = tmp_path / "wp45.req.json", tmp_path / "wp45.res.json"
    wp_req.write_text(json.dumps({
        "runId": "run-wave2-45",
        "candidateDir": str(wp_cand),
        "input": {"inputValues": {"data_source_mode": "file", "project": project, "business_date": DATE, "baseline_date": "2026-11-23"}},
        "inputSnapshots": [
            {"role": "report_file", "snapshotPath": str(tmp_path / "cur45.xlsx")},
            {"role": "baseline_file", "snapshotPath": str(tmp_path / "base45.xlsx")},
            {"role": "conclusions_file", "snapshotPath": str(valid_file)},
        ],
    }), encoding="utf-8")
    assert aipro.main(["wp-extract", "--request", str(wp_req), "--result", str(wp_res)]) == 0
    capsysbinary.readouterr()

    # 101 candidates (old >100 hard reject is removed for paginated flow).
    rows101 = [
        {**base_row, "序号": i, "流水单号": f"IBOM-20261202-{i:04d}", "零件号": f"245013{i:04d}", "零件名称": f"前门内板第{i:03d}项"}
        for i in range(1, 102)
    ]
    _build_plain_xlsx(tmp_path / "cur101.xlsx", headers, rows101)
    rc_101_np, _, rep_101_np = call_aipro(
        "sign-daily", "inspect", "--business-date", DATE, "--input-file", "cur101.xlsx", "--project", project,
    )
    assert rc_101_np == 13 and rep_101_np["error"]["code"] == "output_budget_exceeded"
    items101, off, dig101, d101 = [], 0, None, None
    while off is not None:
        args101 = ["sign-daily", "inspect", "--business-date", DATE, "--input-file", "cur101.xlsx", "--project", project, "--review-offset", str(off)]
        if dig101 is not None:
            args101.extend(["--review-digest", dig101])
        rc_p, raw_p, rep_p = call_aipro(*args101)
        assert rc_p == 0 and len(raw_p) <= 32768
        d101 = d101 or rep_p["data"]
        dig101 = dig101 or rep_p["data"]["reviewDigest"]
        assert rep_p["data"]["reviewDigest"] == dig101
        items101.extend(rep_p["data"]["reviewItems"])
        off = rep_p["data"]["reviewPage"]["nextOffset"]
    assert len(items101) == 101 and len({it["key"] for it in items101}) == 101
    doc101 = {
        "schemaVersion": "1.0", "kind": "sign_daily_long_cycle_conclusions", "confirmedByHuman": True,
        "confirmedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source": "human_confirm",
        "project": project, "businessDate": DATE, "baselineDate": None,
        "inputSha256": d101["inputSha256"], "baselineSha256": None,
        "seedVersion": d101["seedVersion"], "rulesDigest": d101["rulesDigest"], "reviewDigest": dig101,
        "decisions": [{"candidateId": it["candidateId"], "key": it["key"], "include": False} for it in items101],
    }
    canon101 = json.dumps(doc101, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    doc101["receiptSignature"] = hmac_mod.new(receipt_key.encode("utf-8"), canon101, hashlib.sha256).hexdigest()
    (tmp_path / "confirmed101.json").write_text(json.dumps(doc101, ensure_ascii=False), encoding="utf-8")
    rc_s101, _, _ = call_aipro(
        "sign-daily", "show", "--project", project, "--business-date", DATE,
        "--input-file", "cur101.xlsx", "--conclusions-file", "confirmed101.json",
    )
    assert rc_s101 == 0

    # Zero-candidate paginated inspect + r6 non-paginated response compatibility (no reviewPage key).
    _build_plain_xlsx(tmp_path / "cur0.xlsx", headers, [{**base_row, "序号": 1, "流水单号": "IBOM-20261202-001", "零件号": "2450120001", "零件名称": "普通支架"}])
    rc_0, _, rep_0 = call_aipro("sign-daily", "inspect", "--business-date", DATE, "--input-file", "cur0.xlsx", "--project", project)
    assert rc_0 == 0 and "reviewPage" not in rep_0["data"] and rep_0["data"]["readyToShow"] is True
    rc_0p, _, rep_0p = call_aipro("sign-daily", "inspect", "--business-date", DATE, "--input-file", "cur0.xlsx", "--project", project, "--review-offset", "0")
    assert rc_0p == 0 and rep_0p["data"]["reviewPage"] == {"offset": 0, "returned": 0, "total": 0, "nextOffset": None}
    assert rep_0p["data"]["readyToShow"] is True
    rc_0oob, _, rep_0oob = call_aipro(
        "sign-daily", "inspect", "--business-date", DATE, "--input-file", "cur0.xlsx",
        "--project", project, "--review-offset", "1", "--review-digest", rep_0p["data"]["reviewDigest"],
    )
    assert rc_0oob == 21 and rep_0oob["error"]["code"] == "invalid_review_offset"


def test_wave3_full_md_owners_baseline_alerts_and_wp_full_ledger(tmp_path):
    from services.tdc_official_rows import variant_file_headers

    jsonschema = pytest.importorskip("jsonschema")
    schema = _aipro_schema()

    dist = build_all(tmp_path / "dist", repo=ROOT)
    runner = dist / "skills/vse-sign-daily/scripts/vse_run.mjs"
    wp_dir = dist / "workpackages/vse-sign-daily-digest"
    work = tmp_path / "work"
    work.mkdir()
    env = _isolated_env(tmp_path)

    headers = variant_file_headers("data_model", "ibom")
    project = "FULL-MD 2027"
    rows = []
    # Group 1 ("大单主" in 车身科): 55 flows (exceeds max --limit 50).
    for idx in range(1, 56):
        rows.append({
            "序号": idx, "流水单号": f"IBOM-20261202-{idx:03d}", "零件号": f"245020{idx:04d}",
            "零件名称": "普通支架", "项目/车型": project, "状态": "审批中", "申请日期": DATE,
            "车身": "大单主(未签)", "待审批人员": "大单主", "应签人数": 1, "已签人数": 0,
        })
    # Same owner ("大单主") in a second area (造型) -> 2 groups for 1 distinct owner.
    rows.append({
        "序号": 56, "流水单号": "IBOM-20261202-056", "零件号": "2450200056",
        "零件名称": "普通支架", "项目/车型": project, "状态": "审批中", "申请日期": DATE,
        "造型": "大单主(未签)", "待审批人员": "大单主", "应签人数": 1, "已签人数": 0,
    })
    # 24 intermediate distinct owners (1..24) + 1 tail owner ("尾组专员") = 26 distinct owners, 27 groups.
    for idx in range(1, 25):
        owner = f"责甲{idx:02d}"
        rows.append({
            "序号": 56 + idx, "流水单号": f"IBOM-20261202-{56 + idx:03d}", "零件号": f"245021{idx:04d}",
            "零件名称": "普通支架", "项目/车型": project, "状态": "审批中", "申请日期": DATE,
            "造型": f"{owner}(未签)", "待审批人员": owner, "应签人数": 1, "已签人数": 0,
        })
    rows.append({
        "序号": 99, "流水单号": "IBOM-20261202-099", "零件号": "2450299999",
        "零件名称": "普通支架", "项目/车型": project, "状态": "审批中", "申请日期": DATE,
        "总装": "尾组专员(未签)", "待审批人员": "尾组专员", "应签人数": 1, "已签人数": 0,
    })
    _build_plain_xlsx(work / "d2.xlsx", headers, rows)

    expected_serials = {r["流水单号"] for r in rows}
    expected_owners = {"大单主", "尾组专员", *(f"责甲{i:02d}" for i in range(1, 25))}
    assert len(expected_owners) == 26

    for lim in (1, 10, 50):
        out_name = f"md-lim-{lim}"
        rc, out, err = _run_node(
            runner, [
                "sign-daily", "show", "--project", project, "--business-date", DATE,
                "--input-file", "d2.xlsx", "--limit", str(lim),
                "--summary-md", "--remind", "--out-dir", out_name,
            ],
            work, env,
        )
        assert rc == 0 and not err, out
        assert len(out.encode("utf-8")) <= 32768
        rep = json.loads(out)
        jsonschema.validate(rep, schema)
        assert len(rep["data"]["ownerGroups"]) <= lim
        md = (work / out_name / "3D单签署进展汇总.md").read_text(encoding="utf-8")
        assert "共 26 人 / 27 组）" in md
        assert "当前展示前" not in md and "展示前" not in md
        for owner in expected_owners:
            assert f"### {owner}（" in md, (lim, owner)
        for serial in expected_serials:
            assert f"`{serial}`" in md, (lim, serial)
        assert "大单主（造型" in md and "尾组专员（总装" in md

    # WorkPackage stage① -> stage③ also renders ALL 26 owners / 27 groups / 81 serials via fullOwnerGroups.
    wp_cand = tmp_path / "wp_full"
    wp_cand.mkdir()
    req1, res1 = tmp_path / "wp1.req.json", tmp_path / "wp1.res.json"
    # Test UTF-8 BOM on Windows WP request JSON!
    req1_obj = {
        "runId": "run-wave3-full",
        "candidateDir": str(wp_cand),
        "input": {"inputValues": {"data_source_mode": "file", "project": project, "business_date": DATE}},
        "inputSnapshots": [{"role": "report_file", "snapshotPath": str(work / "d2.xlsx")}],
    }
    req1.write_bytes(b"\xef\xbb\xbf" + json.dumps(req1_obj, ensure_ascii=False).encode("utf-8"))
    rc1, _, err1 = _run_node(wp_dir / "scripts/extract_sign_run.mjs", ["--request", str(req1), "--result", str(res1)], wp_dir, env)
    assert rc1 == 0, err1

    sign_path = wp_cand / "sign_report.json"
    sign_doc = json.loads(sign_path.read_text(encoding="utf-8"))
    assert len(sign_doc["fullOwnerGroups"]) == 27
    assert len(sign_doc["data"]["ownerGroups"]) == 27 and len(sign_doc["data"]["ownerGroups"][0]["items"]) == 50
    assert len(sign_doc["fullOwnerGroups"][0]["items"]) == 55

    req3, res3 = tmp_path / "wp3.req.json", tmp_path / "wp3.res.json"
    req3_obj = {
        "runId": "run-wave3-full",
        "candidateDir": str(wp_cand),
        "priorArtifacts": [_prior(sign_path)],
    }
    req3.write_bytes(b"\xef\xbb\xbf" + json.dumps(req3_obj, ensure_ascii=False).encode("utf-8"))
    rc3, _, err3 = _run_node(wp_dir / "scripts/render_sign_run.mjs", ["--request", str(req3), "--result", str(res3)], wp_dir, env)
    assert rc3 == 0, err3
    wp_md = (wp_cand / "3D单签署进展汇总.md").read_text(encoding="utf-8")
    for owner in expected_owners:
        assert f"### {owner}（" in wp_md
    for serial in expected_serials:
        assert f"`{serial}`" in wp_md

    # Legacy r6 ledger (no fullOwnerGroups, truncated ownerGroups) renders with explicit warning notice.
    from services.agent_cli.aipro import _canonical_sha256

    legacy_dir = tmp_path / "wp_legacy"
    legacy_dir.mkdir()
    r6_doc = {k: v for k, v in sign_doc.items() if k not in ("fullOwnerGroups", "integrity")}
    r6_doc["integrity"] = {"payloadSha256": _canonical_sha256(r6_doc)}
    r6_sign_path = legacy_dir / "sign_report.json"
    r6_sign_path.write_text(json.dumps(r6_doc, ensure_ascii=False), encoding="utf-8")
    req_leg, res_leg = tmp_path / "leg.req.json", tmp_path / "leg.res.json"
    req_leg.write_text(json.dumps({
        "runId": "run-wave3-full", "candidateDir": str(legacy_dir), "priorArtifacts": [_prior(r6_sign_path)],
    }), encoding="utf-8")
    rc_leg, _, err_leg = _run_node(wp_dir / "scripts/render_sign_run.mjs", ["--request", str(req_leg), "--result", str(res_leg)], wp_dir, env)
    assert rc_leg == 0, err_leg
    leg_md = (legacy_dir / "3D单签署进展汇总.md").read_text(encoding="utf-8")
    assert "历史台账仅含部分责任人，请重新抽取生成完整清单。" in leg_md

    # Consecutive D1/D2 baseline: valid delta vs wrong-project baseline alert (incl. 120-char shortest remind + empty todos).
    long_project = "超长实盘项目名称" * 12 + " [CKD]"
    d1_valid = [
        {
            "序号": 1, "流水单号": "IBOM-20261201-001", "零件号": "2450300001", "零件名称": "普通支架",
            "项目/车型": long_project, "状态": "审批中", "申请日期": "2026-11-23",
            "造型": "合成甲(未签)", "车身": "合成乙(未签)", "待审批人员": "合成甲、合成乙", "应签人数": 2, "已签人数": 0,
        },
    ]
    d2_done = [
        {
            "序号": 1, "流水单号": "IBOM-20261201-001", "零件号": "2450300001", "零件名称": "普通支架",
            "项目/车型": long_project, "状态": "已发布", "申请日期": "2026-11-23",
            "造型": "合成甲", "车身": "合成乙", "待审批人员": "", "应签人数": 2, "已签人数": 2,
        },
    ]
    d1_wrong_proj = [{**d1_valid[0], "项目/车型": "OTHER-PROJECT"}]
    _build_plain_xlsx(work / "lp_d1.xlsx", headers, d1_valid)
    _build_plain_xlsx(work / "lp_d2.xlsx", headers, d2_done)
    _build_plain_xlsx(work / "lp_wrong.xlsx", headers, d1_wrong_proj)

    rc_v, out_v, _ = _run_node(
        runner, [
            "sign-daily", "show", "--project", long_project, "--business-date", DATE,
            "--input-file", "lp_d2.xlsx", "--baseline-file", "lp_d1.xlsx", "--baseline-date", "2026-11-23",
            "--summary-md", "--remind", "--out-dir", "base-ok",
        ],
        work, env,
    )
    assert rc_v == 0, out_v
    rep_v = json.loads(out_v)
    assert rep_v["data"]["progress"]["newlyCompletedCount"] == 1
    assert rep_v["data"]["provenance"]["baselineRejected"] is False
    assert "指定基线未覆盖本项目" not in (work / "base-ok" / "3D单签署进展汇总.md").read_text(encoding="utf-8")

    rc_rej, out_rej, _ = _run_node(
        runner, [
            "sign-daily", "show", "--project", long_project, "--business-date", DATE,
            "--input-file", "lp_d2.xlsx", "--baseline-file", "lp_wrong.xlsx", "--baseline-date", "2026-11-23",
            "--summary-md", "--remind", "--remind-limit", "120", "--out-dir", "base-rej-empty",
        ],
        work, env,
    )
    assert rc_rej == 0, out_rej
    rep_rej = json.loads(out_rej)
    assert rep_rej["data"]["provenance"]["baselineRejected"] is True and rep_rej["data"]["progress"] is None
    rej_md = (work / "base-rej-empty" / "3D单签署进展汇总.md").read_text(encoding="utf-8")
    assert rej_md.index("指定基线未覆盖本项目，本次仅展示当日数据。") < rej_md.index("全部流程")
    rej_rem = (work / "base-rej-empty" / "remind.txt").read_text(encoding="utf-8").rstrip("\n")
    assert len(rej_rem) <= 120 and "指定基线未覆盖本项目，本次仅展示当日数据。" in rej_rem

    # Also verify baselineRejected alert survives in 120-char remind when pending entries exist!
    rc_rej2, out_rej2, _ = _run_node(
        runner, [
            "sign-daily", "show", "--project", long_project, "--business-date", DATE,
            "--input-file", "lp_d1.xlsx", "--baseline-file", "lp_wrong.xlsx", "--baseline-date", "2026-11-23",
            "--remind", "--remind-limit", "120", "--out-dir", "base-rej-todo",
        ],
        work, env,
    )
    assert rc_rej2 == 0, out_rej2
    rej_rem2 = (work / "base-rej-todo" / "remind.txt").read_text(encoding="utf-8").rstrip("\n")
    assert len(rej_rem2) <= 120 and "指定基线未覆盖本项目，本次仅展示当日数据。" in rej_rem2

    # WP input conflict: baseline snapshot with explicit fixture/archive mode must fail with 21/binding_conflict.
    bad_wp_req, bad_wp_res = tmp_path / "wp_bad_mode.req.json", tmp_path / "wp_bad_mode.res.json"
    bad_wp_req.write_text(json.dumps({
        "runId": "run-bad-mode", "candidateDir": str(wp_cand),
        "input": {"inputValues": {"data_source_mode": "fixture", "project": "DEMO-A", "business_date": DATE, "baseline_date": "2026-11-23"}},
        "inputSnapshots": [{"role": "baseline_file", "snapshotPath": str(work / "lp_d1.xlsx")}],
    }), encoding="utf-8")
    rc_bm, _, err_bm = _run_node(wp_dir / "scripts/extract_sign_run.mjs", ["--request", str(bad_wp_req), "--result", str(bad_wp_res)], wp_dir, env)
    assert rc_bm == 21 and "binding_conflict" in err_bm

    # Verifier reconciledWithUpstream: no expected -> False, match -> True, mismatch -> False + exit 21.
    verifier = ROOT / "tools/aipro/verify_ibom_connector_xlsx.mjs"
    rc_vn, out_vn, _ = _run_node(verifier, ["--file", str(work / "lp_d2.xlsx"), "--json"], work, env)
    assert rc_vn == 0 and json.loads(out_vn)["reconciledWithUpstream"] is False
    rc_vm, out_vm, _ = _run_node(verifier, ["--file", str(work / "lp_d2.xlsx"), "--smart-query-total", "1", "--json"], work, env)
    assert rc_vm == 0 and json.loads(out_vm)["reconciledWithUpstream"] is True
    rc_vx, out_vx, _ = _run_node(verifier, ["--file", str(work / "lp_d2.xlsx"), "--smart-query-total", "9", "--json"], work, env)
    jvx = json.loads(out_vx)
    assert rc_vx == 21 and jvx["ok"] is False and jvx["reconciledWithUpstream"] is False and jvx["error"] == "count_mismatch"


def test_wave3_node_manifest_mismatch_and_stdout_cap_block_publish(tmp_path):
    dist = build_all(tmp_path / "dist", repo=ROOT)
    runner = dist / "skills/vse-sign-daily/scripts/vse_run.mjs"
    work = tmp_path / "work"
    work.mkdir()
    env = _isolated_env(tmp_path)
    # Build a valid pyout via a mock preload that intercepts spawnSync and injects a mismatched manifest.
    preload = tmp_path / "preload_mismatch.mjs"
    case_file = tmp_path / "mismatch_case.json"
    preload.write_text(
        "import { readFileSync, writeFileSync } from 'node:fs';\n"
        "import cp from 'node:child_process';\n"
        "import { syncBuiltinESMExports } from 'node:module';\n"
        "const cfg = JSON.parse(readFileSync(process.env.MISMATCH_CASE, 'utf-8'));\n"
        "const orig = cp.spawnSync;\n"
        "cp.spawnSync = function(cmd, args, opts) {\n"
        "  const idx = args.indexOf('--pyout');\n"
        "  if (idx >= 0) {\n"
        "    writeFileSync(args[idx + 1], JSON.stringify(cfg.pyout), 'utf-8');\n"
        "    return { status: cfg.status ?? 0, signal: null, stdout: '', stderr: '' };\n"
        "  }\n"
        "  return orig.apply(this, arguments);\n"
        "};\n"
        "syncBuiltinESMExports();\n",
        encoding="utf-8",
    )
    content = "# ok\n"
    raw_bytes = content.encode("utf-8")
    digest = hashlib.sha256(raw_bytes).hexdigest()
    base_env = {
        "schemaVersion": "1.0", "command": "sign-daily.show", "status": "ok",
        "data": {"project": "DEMO-A"}, "error": None,
        "meta": {"source": "fixture", "redaction": "business-minimal-v1", "truncated": False, "lists": {}, "warnings": []},
        "artifacts": [{"kind": "summary-md", "relativePath": "out-mm/3D单签署进展汇总.md", "mime": "text/markdown", "bytes": len(raw_bytes), "sha256": digest}],
    }
    base_file = {"role": "summary-md", "fileName": "3D单签署进展汇总.md", "mimeType": "text/markdown", "encoding": "utf-8", "content": content, "bytes": len(raw_bytes), "sha256": digest}

    # Case 1: manifest sha256 differs from pyout.files sha256 -> empty_pyout, zero published output.
    bad_env = {**base_env, "artifacts": [{**base_env["artifacts"][0], "sha256": "0" * 64}]}
    case_file.write_text(json.dumps({
        "status": 0,
        "pyout": {"exitCode": 0, "status": "ok", "command": "sign-daily.show", "source": "fixture",
                  "stdoutLine": json.dumps(bad_env) + "\n", "targetDir": "out-mm", "files": [base_file]},
    }), encoding="utf-8")
    p1 = subprocess.run(
        [_node_exe(), "--import", preload.as_uri(), str(runner), "sign-daily", "show"],
        cwd=work, env={**env, "MISMATCH_CASE": str(case_file)}, capture_output=True, timeout=20,
    )
    assert p1.returncode == 70 and json.loads(p1.stdout)["error"]["code"] == "empty_pyout"
    assert not (work / "out-mm").exists()

    # Case 2: stdoutLine exceeds 32768 UTF-8 bytes -> empty_pyout, zero published output.
    big_env = {**base_env, "data": {"pad": "x" * 33000}, "artifacts": []}
    case_file.write_text(json.dumps({
        "status": 0,
        "pyout": {"exitCode": 0, "status": "ok", "command": "sign-daily.show", "source": "fixture",
                  "stdoutLine": json.dumps(big_env) + "\n", "targetDir": None, "files": []},
    }), encoding="utf-8")
    p2 = subprocess.run(
        [_node_exe(), "--import", preload.as_uri(), str(runner), "sign-daily", "show"],
        cwd=work, env={**env, "MISMATCH_CASE": str(case_file)}, capture_output=True, timeout=20,
    )
    assert p2.returncode == 70 and json.loads(p2.stdout)["error"]["code"] == "empty_pyout"


def test_wave3_artifact_budget_exceeded_aborts_whole_batch(tmp_path, monkeypatch, capsysbinary):
    from services.agent_cli import aipro

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(aipro, "_SUMMARY_MD_MAX_BYTES", 32)
    code = aipro.main([
        "sign-daily", "show", "--project", "DEMO-A", "--business-date", DATE,
        "--fixture", "--charts", "--summary-md", "--out-dir", "budget-fail",
    ])
    reply = json.loads(capsysbinary.readouterr().out)
    assert code == 13 and reply["error"]["code"] == "artifact_budget_exceeded"
    assert not (tmp_path / "budget-fail").exists()


def test_wave4_sanitized_scanner_catches_deep_leaks_without_echoing_values(tmp_path):
    from tools.build_aipro_pkgs import _write_plain_xlsx, verify_sanitized_bundle

    roster_lines = [
        line.strip()
        for line in (ROOT / "plugins/sign_daily/seeds/roster.csv").read_text(encoding="utf-8-sig").splitlines()[1:]
        if line.strip()
    ]
    assert len(roster_lines) > 200
    deep_row = roster_lines[200]
    deep_name = deep_row.split(",", 1)[0].strip()

    # 1) Row beyond 50 leaked in Markdown must fail closed and NOT echo leaked value.
    d1 = tmp_path / "case_row"
    d1.mkdir()
    (d1 / "note.md").write_text(f"leak: {deep_row}\n", encoding="utf-8")
    with pytest.raises(RuntimeError) as exc1:
        verify_sanitized_bundle(d1, repo=ROOT)
    assert "roster_record" in str(exc1.value) and "note.md" in str(exc1.value)
    assert deep_name not in str(exc1.value) and deep_row not in str(exc1.value)

    # 2) Single roster name beyond row 50 leaked inside .xlsx worksheet XML must fail closed.
    d2 = tmp_path / "case_xlsx"
    d2.mkdir()
    _write_plain_xlsx(d2 / "leak.xlsx", ["负责人"], [{"负责人": deep_name}])
    with pytest.raises(RuntimeError) as exc2:
        verify_sanitized_bundle(d2, repo=ROOT)
    assert "roster_name" in str(exc2.value) and "leak.xlsx!xl/worksheets/sheet1.xml" in str(exc2.value)
    assert deep_name not in str(exc2.value)

    # 3) Forbidden token leaked inside UTF-16 .txt must fail closed without echoing the token.
    d3 = tmp_path / "case_utf16"
    d3.mkdir()
    (d3 / "sample.txt").write_bytes("col\t310S\n".encode("utf-16"))
    with pytest.raises(RuntimeError) as exc3:
        verify_sanitized_bundle(d3, repo=ROOT)
    assert "forbidden_token" in str(exc3.value) and "sample.txt" in str(exc3.value)
    assert "310S" not in str(exc3.value)

    # 4) Real personnel from seed.json leaked in JSON must fail closed without echoing name.
    seed_meta = json.loads((ROOT / "plugins/sign_daily/seeds/seed.json").read_text(encoding="utf-8-sig"))
    added = (seed_meta.get("roster") or {}).get("added") or []
    if added:
        person = str(added[0]).strip()
        d4 = tmp_path / "case_person"
        d4.mkdir()
        (d4 / "meta.json").write_text(json.dumps({"owner": person}, ensure_ascii=False), encoding="utf-8")
        with pytest.raises(RuntimeError) as exc4:
            verify_sanitized_bundle(d4, repo=ROOT)
        assert "seed_personnel" in str(exc4.value) and "meta.json" in str(exc4.value)
        assert person not in str(exc4.value)


def test_r8_sanitized_scanner_covers_bat_gbk_and_blocks_runtime_state(tmp_path):
    from tools.build_aipro_pkgs import verify_sanitized_bundle

    roster = (ROOT / "plugins/sign_daily/seeds/roster.csv").read_text(encoding="utf-8-sig").splitlines()[1:]
    assert len(roster) == 784
    seed_meta = json.loads((ROOT / "plugins/sign_daily/seeds/seed.json").read_text(encoding="utf-8-sig"))
    metadata_names = {
        *seed_meta["roster"]["added"],
        *(entry.split("：", 1)[0].strip() for entry in seed_meta["roster"]["corrections"]),
    }
    tail_names = (line.split(",", 1)[0].strip() for line in reversed(roster))
    last_name = next(name for name in tail_names if not any(person in name for person in metadata_names))
    leak_cases = (
        ("script.BAT", b"@echo F620S\n", "forbidden_token", "F620S"),
        ("notes.csv", f"负责人\n{last_name}\n".encode("gbk"), "roster_name", last_name),
        ("note.md", last_name.encode("utf-8"), "roster_name", last_name),
        ("samples/demo.dat", f"负责人\n{last_name}\n".encode("utf-8"), "roster_name", last_name),
        (f"{last_name}.txt", b"demo", "roster_name", last_name),
        (f"nested/{last_name}/Settings.JSON", b"{}", "forbidden_runtime_state", last_name),
        ("nested/run/Decisions/demo.json", b"{}", "forbidden_runtime_state", "demo"),
        ("nested/Backups/settings/0.json", b"{}", "forbidden_runtime_state", "0.json"),
        ("nested/Confirmed.JSON", b"{}", "forbidden_runtime_state", "Confirmed.JSON"),
    )
    for idx, (rel, raw, category, leaked) in enumerate(leak_cases):
        bundle = tmp_path / str(idx)
        path = bundle / rel
        path.parent.mkdir(parents=True)
        path.write_bytes(raw)
        with pytest.raises(RuntimeError, match=rf"sanitized bundle check failed \({category}\)") as exc:
            verify_sanitized_bundle(bundle, repo=ROOT)
        assert leaked not in str(exc.value)


def test_wave4_deploy_zip_assembly_dual_bundles_and_real_ibom_smoke(tmp_path):
    from tools.build_aipro_pkgs import (
        _SANITIZED_ROSTER_CSV,
        _SANITIZED_SEED_JSON,
        build_deploy_bundle,
        verify_sanitized_bundle,
    )

    def verify_unpacked_sha256sums(root: Path) -> set[str]:
        manifest_path = root / "SHA256SUMS.txt"
        assert manifest_path.is_file()
        declared: dict[str, str] = {}
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            digest, rel = line.split("  ", 1)
            assert rel not in declared
            declared[rel] = digest
        actual_files = {
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and p != manifest_path
        }
        assert set(declared.keys()) == actual_files
        for rel, expected_sha in declared.items():
            actual_sha = hashlib.sha256((root / rel).read_bytes()).hexdigest()
            assert actual_sha == expected_sha, rel
        return actual_files

    prod_zip, prod_sha = build_deploy_bundle(tmp_path / "prod-r8.zip", repo=ROOT, sanitized=False)
    san_zip, san_sha = build_deploy_bundle(tmp_path / "san-r8.zip", repo=ROOT, sanitized=True)
    for bundle_zip, digest in ((prod_zip, prod_sha), (san_zip, san_sha)):
        assert hashlib.sha256(bundle_zip.read_bytes()).hexdigest() == digest
        assert bundle_zip.with_suffix(".zip.sha256").read_text(encoding="utf-8") == f"{digest}  {bundle_zip.name}\n"
    assert prod_sha != san_sha

    prod_dir, san_dir = tmp_path / "unpacked_prod", tmp_path / "unpacked_san"
    with zipfile.ZipFile(prod_zip) as zf:
        zf.extractall(prod_dir)
    with zipfile.ZipFile(san_zip) as zf:
        zf.extractall(san_dir)

    prod_files = verify_unpacked_sha256sums(prod_dir)
    san_files = verify_unpacked_sha256sums(san_dir)
    assert prod_files == san_files
    for required in (
        "00_从零开始部署与验收操作指引.md",
        "01_完整生产验收规范.md",
        "run_prod_smoke.ps1",
        "verify_ibom_connector_xlsx.mjs",
        "vse_local.mjs",
        "手操出日报.bat",
        "schemas/agent_cli_aipro_v1.schema.json",
        "schemas/agent_cli_aipro_v2.schema.json",
        "samples/demo_sign_report_utf16.txt",
        "samples/demo_sign_report_plain.xlsx",
        "samples/demo_sign_report_ibom_plain.xlsx",
        "samples/demo_sign_report_ibom_realistic_d1.xlsx",
        "samples/demo_sign_report_ibom_realistic_d2.xlsx",
        "samples/demo_sign_report_ibom_wrong_proj.xlsx",
        "samples/demo_sign_report_tdc_realistic_d1.xlsx",
        "samples/demo_sign_report_tdc_realistic_d2.xlsx",
        "samples/nudge_plan.sample.json",
    ):
        assert required in prod_files

    verify_sanitized_bundle(san_dir, repo=ROOT)
    seed_targets = (
        "skills/vse-sign-daily/scripts/vse_core/_vse_agent_sign/seeds",
        "skills/vse-project-deliverables/scripts/vse_core/_vse_agent_sign/seeds",
        "workpackages/vse-sign-daily-digest/scripts/vse_core/_vse_agent_sign/seeds",
    )
    orig_roster = (ROOT / "plugins/sign_daily/seeds/roster.csv").read_bytes()
    orig_seed = (ROOT / "plugins/sign_daily/seeds/seed.json").read_bytes()
    for rel_seed in seed_targets:
        assert (san_dir / rel_seed / "roster.csv").read_bytes() == _SANITIZED_ROSTER_CSV
        assert (san_dir / rel_seed / "seed.json").read_bytes() == _SANITIZED_SEED_JSON
        assert (prod_dir / rel_seed / "roster.csv").read_bytes() == orig_roster
        assert (prod_dir / rel_seed / "seed.json").read_bytes() == orig_seed

    for root in (prod_dir, san_dir):
        assert len(list(root.rglob("vse_core"))) == len(seed_targets)
        assert list(root.rglob("vse_local.mjs")) == [root / "vse_local.mjs"]
        assert list(root.rglob("手操出日报.bat")) == [root / "手操出日报.bat"]
        for rel in prod_files:
            parts = Path(rel.lower()).parts
            assert parts[-1] not in {"settings.json", "confirmed.json"}
            assert not {"decisions", "backups"}.intersection(parts[:-1])

    if os.name == "nt" and shutil.which("powershell.exe"):
        pil = pytest.importorskip("PIL")
        env = _isolated_env(tmp_path, extra_site=Path(pil.__file__).resolve().parents[1])
        for root in (prod_dir, san_dir):
            samples = root / "samples"
            proc = subprocess.run(
                [
                    shutil.which("powershell.exe"), "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", str(root / "run_prod_smoke.ps1"),
                    "-NodeExe", _node_exe(), "-PythonExe", sys.executable,
                    "-TestRealIbomXlsx", str(samples / "demo_sign_report_ibom_realistic_d2.xlsx"),
                    "-RealProject", "DEMO/A [CKD], 总成", "-RealUpstreamTotal", "13",
                    "-TestRealTdcXlsx", str(samples / "demo_sign_report_tdc_realistic_d2.xlsx"),
                    "-RealTdcUpstreamTotal", "3",
                ],
                cwd=root, env=env, capture_output=True, timeout=90,
            )
            reports = list(root.with_name(f"{root.name}.prod-smoke-out").glob("run-*/smoke-report.txt"))
            assert len(reports) == 1, proc.stderr.decode("utf-8", errors="replace")
            report_text = reports[0].read_text(encoding="utf-8")
            assert proc.returncode == 0, report_text
            for tag in (
                "C1-4a-r7-realshape", "C1-4a-tdc-verify", "C1-4a-r8-dual", "C1-4a-r8-config",
                "C1-4a-r8-local", "C1-4a-r8-tmp", "C1-4c-verify", "C1-4c-inspect", "C1-4d-verify", "C1-4d-inspect",
            ):
                assert f"PASS [{tag}]" in report_text, report_text
            assert "必测检查项统计：PASS=19, FAIL=0" in report_text
            assert "DEMO-TDC-OLD" not in report_text and "DEMO-TDC-IN-FLIGHT" not in report_text
            run_root = reports[0].parent
            assert not list((run_root / "temp").iterdir())
            expected = {f"{role}.{suffix}" for role in ("external", "sections", "approval") for suffix in ("svg", "png")}
            outputs = list((run_root / "r8-local-out").iterdir())
            assert {path.name for path in outputs} == expected | {"3D单签署进展汇总.md", "remind.txt"}
            for path in outputs:
                raw = path.read_bytes()
                assert raw and not raw.startswith(ENCRYPTED_CONTAINER_SIGNATURES)
                if path.suffix == ".png":
                    assert raw.startswith(b"\x89PNG\r\n\x1a\n")
            for workbook in samples.glob("*.xlsx"):
                assert hashlib.sha256(workbook.read_bytes()).hexdigest() in (
                    root / "SHA256SUMS.txt"
                ).read_text(encoding="utf-8")


def test_r81_workpackage_host_contract_and_relative_prior_paths(tmp_path):
    dist_dir = build_all(tmp_path / "aipro_dist", repo=ROOT)
    wp_dir = dist_dir / "workpackages/vse-sign-daily-digest"
    env = _isolated_env(tmp_path)

    manifest = json.loads((wp_dir / "workpackage.json").read_text(encoding="utf-8"))
    top_input_ids = [item["id"] for item in manifest["inputs"]]
    assert manifest["stages"][0]["inputs"] == top_input_ids
    for item in manifest["deliverables"]:
        assert item["path"] == item["fileName"] and not item["path"].startswith("output/")

    # validate.mjs rejects stale output/ prefix and missing first-stage inputs
    for name, mutate in (
        ("stale_deliverable_prefix", lambda w: w["deliverables"][0].__setitem__("path", "output/3D单签署进展汇总.md")),
        ("missing_stage0_inputs", lambda w: w["stages"][0].pop("inputs", None)),
    ):
        bad_wp = tmp_path / f"bad_r81_{name}"
        shutil.copytree(wp_dir, bad_wp)
        doc = json.loads((bad_wp / "workpackage.json").read_text(encoding="utf-8"))
        mutate(doc)
        (bad_wp / "workpackage.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        rc, out, _ = _run_node(bad_wp / "scripts/validate.mjs", [], bad_wp, env)
        assert rc != 0, (name, out)

    # Extract stage outputs[role] = absPath + metrics + artifacts
    run_id = "r81-host-contract"
    cdir = tmp_path / "cand_r81"
    cdir.mkdir()
    ext_req = tmp_path / "ext.req.json"
    ext_res = tmp_path / "ext.res.json"
    ext_req.write_text(json.dumps({
        "runId": run_id,
        "candidateDir": str(cdir),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-11-24", "data_source_mode": "fixture"}},
    }), encoding="utf-8")
    rc_ext, _, err_ext = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs", ["--request", str(ext_req), "--result", str(ext_res)], wp_dir, env,
    )
    assert rc_ext == 0, err_ext
    ext_doc = json.loads(ext_res.read_text(encoding="utf-8"))
    assert set(ext_doc) == {"summary", "outputs", "artifacts", "metrics"}
    assert ext_doc["outputs"] == {
        "sign_report": str(cdir / "sign_report.json"),
        "chart_external": str(cdir / "external.svg"),
        "chart_sections": str(cdir / "sections.svg"),
        "chart_approval": str(cdir / "approval.svg"),
    }
    assert ext_doc["metrics"]["project"] == "DEMO-A"

    # Relative priorArtifacts inside candidateDir succeeds when stageId + sha256 + runId all match
    sign_bytes = (cdir / "sign_report.json").read_bytes()
    sign_sha = hashlib.sha256(sign_bytes).hexdigest()
    rel_render_dir = tmp_path / "render_rel"
    rel_render_dir.mkdir()
    (rel_render_dir / "stage1").mkdir()
    (rel_render_dir / "stage1" / "sign_report.json").write_bytes(sign_bytes)
    ren_req = tmp_path / "ren_rel.req.json"
    ren_res = tmp_path / "ren_rel.res.json"
    ren_req.write_text(json.dumps({
        "runId": run_id,
        "candidateDir": str(rel_render_dir),
        "priorArtifacts": [{
            "role": "sign_report",
            "stageId": "extract-sign",
            "path": "stage1/sign_report.json",
            "bytes": len(sign_bytes),
            "sha256": sign_sha,
        }],
    }), encoding="utf-8")
    rc_ren, _, err_ren = _run_node(
        wp_dir / "scripts/render_sign_run.mjs", ["--request", str(ren_req), "--result", str(ren_res)], wp_dir, env,
    )
    assert rc_ren == 0, err_ren
    ren_doc = json.loads(ren_res.read_text(encoding="utf-8"))
    assert set(ren_doc) == {"summary", "outputs", "artifacts", "metrics"}
    assert ren_doc["outputs"] == {
        "summary_md": str(rel_render_dir / "3D单签署进展汇总.md"),
        "remind_txt": str(rel_render_dir / "remind.txt"),
        "nudge_plan_verified": str(rel_render_dir / "nudge_plan_verified.json"),
    }
    assert ren_doc["metrics"]["nudge_source"] == "规则兜底"

    # Unsafe relative priorArtifacts (traversal, rooted slash, drive-relative, junction/symlink escape) MUST fail closed
    outside = tmp_path / "outside_prior"
    outside.mkdir()
    (outside / "sign_report.json").write_bytes(sign_bytes)
    escape_dir = tmp_path / "render_escape"
    escape_dir.mkdir()
    link_sub = escape_dir / "linked"
    if os.name == "nt":
        junc = subprocess.run(
            f'cmd.exe /d /v:off /c mklink /J "{link_sub}" "{outside}"',
            capture_output=True, timeout=30,
        )
        assert junc.returncode == 0, junc.stderr
    else:
        link_sub.symlink_to(outside, target_is_directory=True)

    for case, bad_path in (
        ("parent_traversal", "../outside_prior/sign_report.json"),
        ("leading_slash", "/sign_report.json"),
        ("leading_backslash", "\\sign_report.json"),
        ("drive_relative", "C:sign_report.json"),
        ("reparse_escape", "linked/sign_report.json"),
    ):
        bad_req = tmp_path / f"bad_rel_{case}.req.json"
        bad_res = tmp_path / f"bad_rel_{case}.res.json"
        bad_req.write_text(json.dumps({
            "runId": run_id,
            "candidateDir": str(escape_dir),
            "priorArtifacts": [{
                "role": "sign_report",
                "stageId": "extract-sign",
                "path": bad_path,
                "bytes": len(sign_bytes),
                "sha256": sign_sha,
            }],
        }), encoding="utf-8")
        rc_bad, _, err_bad = _run_node(
            wp_dir / "scripts/render_sign_run.mjs", ["--request", str(bad_req), "--result", str(bad_res)], wp_dir, env,
        )
        assert rc_bad == 21 and "unreadable_prior_sign_report" in err_bad, (case, rc_bad, err_bad)
        assert not bad_res.exists()


def test_r81_wp_single_read_stdin_and_candidate_dir_identity_reverify(tmp_path):
    dist_dir = build_all(tmp_path / "aipro_dist", repo=ROOT)
    wp_dir = dist_dir / "workpackages/vse-sign-daily-digest"
    env = _isolated_env(tmp_path)

    # (1) If host mutates reqPath on disk AFTER Node reads it (before Python spawns),
    #     Python consumes Node's exact reqBytes via stdin ('--request -') and NEVER mixes run B into dir A.
    dir_a = tmp_path / "cand_A"
    dir_b = tmp_path / "cand_B"
    dir_a.mkdir()
    dir_b.mkdir()
    req_path = tmp_path / "shared.req.json"
    res_path = tmp_path / "shared.res.json"
    req_a = {
        "runId": "run-A-only",
        "candidateDir": str(dir_a),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-11-24", "data_source_mode": "fixture"}},
    }
    req_b = {
        "runId": "run-B-mutated",
        "candidateDir": str(dir_b),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-11-24", "data_source_mode": "fixture"}},
    }
    req_path.write_text(json.dumps(req_a), encoding="utf-8")

    mutate_preload = tmp_path / "mutate-req-preload.mjs"
    mutate_preload.write_text(
        "import cp from 'node:child_process';\n"
        "import fs from 'node:fs';\n"
        "import { syncBuiltinESMExports } from 'node:module';\n"
        "const origSpawnSync = cp.spawnSync;\n"
        "cp.spawnSync = (...args) => {\n"
        "  fs.writeFileSync(process.env.TEST_MUTATE_REQ_PATH, process.env.TEST_MUTATE_REQ_BODY, 'utf-8');\n"
        "  return origSpawnSync(...args);\n"
        "};\n"
        "syncBuiltinESMExports();\n",
        encoding="utf-8",
    )
    env_mut = {
        **env,
        "NODE_OPTIONS": f"--import={mutate_preload.as_uri()}",
        "TEST_MUTATE_REQ_PATH": str(req_path),
        "TEST_MUTATE_REQ_BODY": json.dumps(req_b),
    }
    rc, _, err = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs", ["--request", str(req_path), "--result", str(res_path)], wp_dir, env_mut,
    )
    assert rc == 0, err
    ledger = json.loads((dir_a / "sign_report.json").read_text(encoding="utf-8"))
    assert ledger["runId"] == "run-A-only"
    assert not list(dir_b.iterdir())

    # (2) If candidateDir is swapped with a different directory inode between initial check and commit,
    #     commitStageOutputs MUST detect the identity mismatch and fail closed with exit 21 / unsafe_path.
    swap_dir = tmp_path / "cand_swap"
    moved_dir = tmp_path / "cand_moved_orig"
    swap_dir.mkdir()
    swap_req = tmp_path / "swap.req.json"
    swap_res = tmp_path / "swap.res.json"
    swap_req.write_text(json.dumps({
        "runId": "run-swap-check",
        "candidateDir": str(swap_dir),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-11-24", "data_source_mode": "fixture"}},
    }), encoding="utf-8")

    swap_preload = tmp_path / "swap-dir-preload.mjs"
    swap_preload.write_text(
        "import cp from 'node:child_process';\n"
        "import fs from 'node:fs';\n"
        "import { syncBuiltinESMExports } from 'node:module';\n"
        "const origSpawnSync = cp.spawnSync;\n"
        "cp.spawnSync = (...args) => {\n"
        "  const res = origSpawnSync(...args);\n"
        "  fs.renameSync(process.env.TEST_SWAP_DIR, process.env.TEST_MOVED_DIR);\n"
        "  fs.mkdirSync(process.env.TEST_SWAP_DIR);\n"
        "  return res;\n"
        "};\n"
        "syncBuiltinESMExports();\n",
        encoding="utf-8",
    )
    env_swap = {
        **env,
        "NODE_OPTIONS": f"--import={swap_preload.as_uri()}",
        "TEST_SWAP_DIR": str(swap_dir),
        "TEST_MOVED_DIR": str(moved_dir),
    }
    rc_sw, _, err_sw = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs", ["--request", str(swap_req), "--result", str(swap_res)], wp_dir, env_swap,
    )
    assert rc_sw == 21 and "unsafe_path" in err_sw, (rc_sw, err_sw)
    assert not list(swap_dir.iterdir()) and not list(moved_dir.iterdir()) and not swap_res.exists()

    # (3) Directory swap right before process.chdir pin: dotStat identity check catches mismatch immediately,
    #     creates zero lock/artifact files in either directory, and restores cwd cleanly.
    prepin_dir = tmp_path / "cand_prepin"
    prepin_moved = tmp_path / "cand_prepin_moved"
    prepin_dir.mkdir()
    prepin_req = tmp_path / "prepin.req.json"
    prepin_res = tmp_path / "prepin.res.json"
    prepin_req.write_text(json.dumps({
        "runId": "run-prepin-swap",
        "candidateDir": str(prepin_dir),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-11-24", "data_source_mode": "fixture"}},
    }), encoding="utf-8")
    prepin_preload = tmp_path / "prepin-swap-preload.mjs"
    prepin_preload.write_text(
        "import fs from 'node:fs';\n"
        "const origChdir = process.chdir;\n"
        "let swapped = false;\n"
        "process.chdir = (target) => {\n"
        "  if (!swapped && typeof target === 'string' && target.toLowerCase() === process.env.TEST_PREPIN_DIR.toLowerCase()) {\n"
        "    swapped = true;\n"
        "    fs.renameSync(process.env.TEST_PREPIN_DIR, process.env.TEST_PREPIN_MOVED);\n"
        "    fs.mkdirSync(process.env.TEST_PREPIN_DIR);\n"
        "  }\n"
        "  return origChdir.call(process, target);\n"
        "};\n",
        encoding="utf-8",
    )
    rc_pre, _, err_pre = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs",
        ["--request", str(prepin_req), "--result", str(prepin_res)],
        wp_dir,
        {
            **env,
            "NODE_OPTIONS": f"--import={prepin_preload.as_uri()}",
            "TEST_PREPIN_DIR": str(prepin_dir),
            "TEST_PREPIN_MOVED": str(prepin_moved),
        },
    )
    assert rc_pre == 21 and "unsafe_path" in err_pre, (rc_pre, err_pre)
    assert not list(prepin_dir.iterdir()) and not list(prepin_moved.iterdir()) and not prepin_res.exists()

    # (4) Attempted swap STRICTLY BETWEEN file #1 closing and file #2 opening (ZERO artifact handles open,
    #     ONLY the CWD directory pin active) + verify zero residue before AND after final cwd restore.
    mid_dir = tmp_path / "cand_mid"
    mid_moved = tmp_path / "cand_mid_moved"
    mid_post_moved = tmp_path / "cand_mid_post_moved"
    mid_dir.mkdir()
    mid_req = tmp_path / "mid.req.json"
    mid_res = tmp_path / "mid.res.json"
    mid_req.write_text(json.dumps({
        "runId": "run-mid-swap",
        "candidateDir": str(mid_dir),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-11-24", "data_source_mode": "fixture"}},
    }), encoding="utf-8")
    mid_preload = tmp_path / "mid-swap-preload.mjs"
    mid_preload.write_text(
        "import fs from 'node:fs';\n"
        "import { syncBuiltinESMExports } from 'node:module';\n"
        "const origOpen = fs.openSync;\n"
        "const origChdir = process.chdir;\n"
        "let attempted = false;\n"
        "fs.openSync = (p, flags, ...rest) => {\n"
        "  if (!attempted && flags === 'wx' && p === 'external.svg') {\n"
        "    attempted = true;\n"
        "    try {\n"
        "      fs.renameSync(process.env.TEST_MID_DIR, process.env.TEST_MID_MOVED);\n"
        "      fs.mkdirSync(process.env.TEST_MID_DIR);\n"
        "    } catch (e) {\n"
        "      process.stderr.write('PIN_BLOCKED_BETWEEN_WRITES:' + e.code + '\\n');\n"
        "    }\n"
        "    throw Object.assign(new Error('unsafe_path'), { code: 'unsafe_path' });\n"
        "  }\n"
        "  return origOpen(p, flags, ...rest);\n"
        "};\n"
        "syncBuiltinESMExports();\n"
        "let entered = false;\n"
        "process.chdir = (target) => {\n"
        "  const res = origChdir.call(process, target);\n"
        "  if (!entered && typeof target === 'string' && target.toLowerCase() === process.env.TEST_MID_DIR.toLowerCase()) {\n"
        "    entered = true;\n"
        "  } else if (entered) {\n"
        "    entered = false;\n"
        "    if (fs.existsSync(process.env.TEST_MID_DIR) && !fs.existsSync(process.env.TEST_MID_POST_MOVED)) {\n"
        "      fs.renameSync(process.env.TEST_MID_DIR, process.env.TEST_MID_POST_MOVED);\n"
        "    }\n"
        "  }\n"
        "  return res;\n"
        "};\n",
        encoding="utf-8",
    )
    rc_mid, _, err_mid = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs",
        ["--request", str(mid_req), "--result", str(mid_res)],
        wp_dir,
        {
            **env,
            "NODE_OPTIONS": f"--import={mid_preload.as_uri()}",
            "TEST_MID_DIR": str(mid_dir),
            "TEST_MID_MOVED": str(mid_moved),
            "TEST_MID_POST_MOVED": str(mid_post_moved),
        },
    )
    assert rc_mid == 21 and "unsafe_path" in err_mid, (rc_mid, err_mid)
    if os.name == "nt":
        assert "PIN_BLOCKED_BETWEEN_WRITES:EBUSY" in err_mid and not mid_moved.exists()
    assert not mid_res.exists()
    assert mid_post_moved.is_dir() and not mid_dir.exists()
    assert list(mid_post_moved.iterdir()) == []
    if mid_moved.exists():
        assert list(mid_moved.iterdir()) == []

    # (4b) Separate result directory (--result in a different directory from candidateDir):
    #      (i) swapping result.dir right between parent pre-check and pinned child spawn rejects with unsafe_path
    #          and rolls back all candidate files;
    #      (ii) after result.json is written, verified, and CLOSED (zero artifact/result file handles open),
    #           both result.dir (child OS CWD pin) and candidateDir (parent OS CWD pin) block rename on Windows
    #           (EBUSY), and rollback removes both result.json and all 4 candidate files with zero residue;
    #      (iii) pre-existing result.json in separate result.dir returns 21/output_exists without touching it
    #            and rolls back all 4 candidate files.
    sep_cand = tmp_path / "sep_cand_pre"
    sep_res_dir = tmp_path / "sep_res_pre"
    sep_res_moved = tmp_path / "sep_res_pre_moved"
    sep_cand.mkdir()
    sep_res_dir.mkdir()
    sep_req = tmp_path / "sep_pre.req.json"
    sep_res = sep_res_dir / "extract.result.json"
    sep_req.write_text(json.dumps({
        "runId": "run-sep-res-pre",
        "candidateDir": str(sep_cand),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-11-24", "data_source_mode": "fixture"}},
    }), encoding="utf-8")
    sep_pre_preload = tmp_path / "sep-res-pre-preload.mjs"
    sep_pre_preload.write_text(
        "import cp from 'node:child_process';\n"
        "import fs from 'node:fs';\n"
        "import { syncBuiltinESMExports } from 'node:module';\n"
        "const origSpawn = cp.spawnSync;\n"
        "let swapped = false;\n"
        "cp.spawnSync = (cmd, args, opts) => {\n"
        "  if (!swapped && Array.isArray(args) && args.includes('--publish-result-pinned')) {\n"
        "    swapped = true;\n"
        "    fs.renameSync(process.env.TEST_SEP_RES_DIR, process.env.TEST_SEP_RES_MOVED);\n"
        "    fs.mkdirSync(process.env.TEST_SEP_RES_DIR);\n"
        "  }\n"
        "  return origSpawn(cmd, args, opts);\n"
        "};\n"
        "syncBuiltinESMExports();\n",
        encoding="utf-8",
    )
    rc_sep_pre, _, err_sep_pre = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs",
        ["--request", str(sep_req), "--result", str(sep_res)],
        wp_dir,
        {
            **env,
            "NODE_OPTIONS": f"--import={sep_pre_preload.as_uri()}",
            "TEST_SEP_RES_DIR": str(sep_res_dir),
            "TEST_SEP_RES_MOVED": str(sep_res_moved),
        },
    )
    assert rc_sep_pre == 21 and "unsafe_path" in err_sep_pre, (rc_sep_pre, err_sep_pre)
    assert sep_res_moved.is_dir() and list(sep_res_moved.iterdir()) == []
    assert list(sep_res_dir.iterdir()) == [] and list(sep_cand.iterdir()) == []

    sep_cand2 = tmp_path / "sep_cand_mid"
    sep_cand_moved2 = tmp_path / "sep_cand_mid_moved"
    sep_cand_post_moved2 = tmp_path / "sep_cand_mid_post_moved"
    sep_res_dir2 = tmp_path / "sep_res_mid"
    sep_res_moved2 = tmp_path / "sep_res_mid_moved"
    sep_res_post_moved2 = tmp_path / "sep_res_mid_post_moved"
    sep_diag2 = tmp_path / "sep_mid_diag.txt"
    sep_cand2.mkdir()
    sep_res_dir2.mkdir()
    sep_req2 = tmp_path / "sep_mid.req.json"
    sep_res2 = sep_res_dir2 / "extract.result.json"
    sep_req2.write_text(json.dumps({
        "runId": "run-sep-res-mid",
        "candidateDir": str(sep_cand2),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-11-24", "data_source_mode": "fixture"}},
    }), encoding="utf-8")
    sep_mid_preload = tmp_path / "sep-res-mid-preload.mjs"
    sep_mid_preload.write_text(
        "import fs from 'node:fs';\n"
        "import { syncBuiltinESMExports } from 'node:module';\n"
        "if (process.argv.includes('--publish-result-pinned')) {\n"
        "  const origOpen = fs.openSync;\n"
        "  const origClose = fs.closeSync;\n"
        "  let readVerifyFd = null;\n"
        "  let fired = false;\n"
        "  fs.openSync = (p, flags, ...rest) => {\n"
        "    const fd = origOpen(p, flags, ...rest);\n"
        "    if (p === 'extract.result.json' && flags === 'r') readVerifyFd = fd;\n"
        "    return fd;\n"
        "  };\n"
        "  fs.closeSync = (fd) => {\n"
        "    const ret = origClose(fd);\n"
        "    if (!fired && readVerifyFd !== null && fd === readVerifyFd) {\n"
        "      fired = true;\n"
        "      if (!fs.existsSync('extract.result.json')) {\n"
        "        throw new Error('expected_result_on_disk_before_pin_check');\n"
        "      }\n"
        "      try {\n"
        "        fs.renameSync(process.env.TEST_SEP_RES_DIR2, process.env.TEST_SEP_RES_MOVED2);\n"
        "        fs.mkdirSync(process.env.TEST_SEP_RES_DIR2);\n"
        "      } catch (e) {\n"
        "        fs.appendFileSync(process.env.TEST_SEP_DIAG2, 'RESULT_PIN_BLOCKED:' + e.code + '\\n');\n"
        "      }\n"
        "      try {\n"
        "        fs.renameSync(process.env.TEST_SEP_CAND2, process.env.TEST_SEP_CAND_MOVED2);\n"
        "        fs.mkdirSync(process.env.TEST_SEP_CAND2);\n"
        "      } catch (e) {\n"
        "        fs.appendFileSync(process.env.TEST_SEP_DIAG2, 'CAND_PIN_BLOCKED:' + e.code + '\\n');\n"
        "      }\n"
        "      throw Object.assign(new Error('unsafe_path'), { code: 'unsafe_path' });\n"
        "    }\n"
        "    return ret;\n"
        "  };\n"
        "  syncBuiltinESMExports();\n"
        "}\n",
        encoding="utf-8",
    )
    rc_sep_mid, _, err_sep_mid = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs",
        ["--request", str(sep_req2), "--result", str(sep_res2)],
        wp_dir,
        {
            **env,
            "NODE_OPTIONS": f"--import={sep_mid_preload.as_uri()}",
            "TEST_SEP_RES_DIR2": str(sep_res_dir2),
            "TEST_SEP_RES_MOVED2": str(sep_res_moved2),
            "TEST_SEP_CAND2": str(sep_cand2),
            "TEST_SEP_CAND_MOVED2": str(sep_cand_moved2),
            "TEST_SEP_DIAG2": str(sep_diag2),
        },
    )
    assert rc_sep_mid == 21 and "unsafe_path" in err_sep_mid, (rc_sep_mid, err_sep_mid)
    if os.name == "nt":
        diag_text = sep_diag2.read_text(encoding="utf-8") if sep_diag2.exists() else ""
        assert "RESULT_PIN_BLOCKED:EBUSY" in diag_text and not sep_res_moved2.exists(), diag_text
        assert "CAND_PIN_BLOCKED:EBUSY" in diag_text and not sep_cand_moved2.exists(), diag_text
    sep_res_dir2.rename(sep_res_post_moved2)
    sep_cand2.rename(sep_cand_post_moved2)
    assert sep_res_post_moved2.is_dir() and not sep_res_dir2.exists() and list(sep_res_post_moved2.iterdir()) == []
    assert sep_cand_post_moved2.is_dir() and not sep_cand2.exists() and list(sep_cand_post_moved2.iterdir()) == []
    if sep_res_moved2.exists():
        assert list(sep_res_moved2.iterdir()) == []
    if sep_cand_moved2.exists():
        assert list(sep_cand_moved2.iterdir()) == []

    sep_cand3 = tmp_path / "sep_cand_exists"
    sep_res_dir3 = tmp_path / "sep_res_exists"
    sep_cand3.mkdir()
    sep_res_dir3.mkdir()
    sep_res3 = sep_res_dir3 / "extract.result.json"
    sep_res3.write_text('{"sentinel":true}\n', encoding="utf-8")
    sep_req3 = tmp_path / "sep_exists.req.json"
    sep_req3.write_text(json.dumps({
        "runId": "run-sep-res-exists",
        "candidateDir": str(sep_cand3),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-11-24", "data_source_mode": "fixture"}},
    }), encoding="utf-8")
    rc_sep_ex, _, err_sep_ex = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs", ["--request", str(sep_req3), "--result", str(sep_res3)], wp_dir, env,
    )
    assert rc_sep_ex == 21 and "output_exists" in err_sep_ex, (rc_sep_ex, err_sep_ex)
    assert sep_res3.read_text(encoding="utf-8") == '{"sentinel":true}\n'
    assert list(sep_cand3.iterdir()) == []

    # (4b)(iv) Abnormal child termination DURING fsyncSync (after CREATED_RES emitted):
    #          parent recovery unlinks result.json by exact (dev, ino), both dirs empty, retry succeeds.
    # (4b)(v)  Abnormal child termination AFTER result.json is written, verified, and closed:
    #          parent recovery unlinks result.json by exact (dev, ino), both dirs empty, retry succeeds.
    # (4b)(vi) Concurrent in-place content tamper of result.json right after write close:
    #          verifyFileIdentityAndDigest catches mismatch, child unlinks tampered file (same dev/ino),
    #          parent rolls back candidates, both dirs empty, and retry succeeds cleanly.
    for phase in ("kill_during_fsync", "kill_after_verify", "tamper_in_place"):
        to_cand = tmp_path / f"sep_cand_to_{phase}"
        to_res_dir = tmp_path / f"sep_res_to_{phase}"
        to_diag = tmp_path / f"sep_diag_to_{phase}.txt"
        to_cand.mkdir()
        to_res_dir.mkdir()
        to_req = tmp_path / f"sep_to_{phase}.req.json"
        to_res = to_res_dir / "extract.result.json"
        to_req.write_text(json.dumps({
            "runId": f"run-sep-rec-{phase}",
            "candidateDir": str(to_cand),
            "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-11-24", "data_source_mode": "fixture"}},
        }), encoding="utf-8")
        to_preload = tmp_path / f"sep-to-{phase}-preload.mjs"
        to_preload.write_text(
            "import fs from 'node:fs';\n"
            "import { syncBuiltinESMExports } from 'node:module';\n"
            "if (process.argv.includes('--publish-result-pinned')) {\n"
            "  if (process.env.TEST_TO_PHASE === 'kill_during_fsync') {\n"
            "    const origFsync = fs.fsyncSync;\n"
            "    fs.fsyncSync = (fd) => {\n"
            "      const r = origFsync(fd);\n"
            "      fs.appendFileSync(process.env.TEST_TO_DIAG, 'FSYNC_KILL_ENTERED:true\\n');\n"
            "      process.kill(process.pid, 'SIGKILL');\n"
            "      return r;\n"
            "    };\n"
            "    syncBuiltinESMExports();\n"
            "  } else if (process.env.TEST_TO_PHASE === 'kill_after_verify') {\n"
            "    const origOpen = fs.openSync;\n"
            "    const origClose = fs.closeSync;\n"
            "    let readVerifyFd = null;\n"
            "    let fired = false;\n"
            "    fs.openSync = (p, flags, ...rest) => {\n"
            "      const fd = origOpen(p, flags, ...rest);\n"
            "      if (p === 'extract.result.json' && flags === 'r') readVerifyFd = fd;\n"
            "      return fd;\n"
            "    };\n"
            "    fs.closeSync = (fd) => {\n"
            "      const r = origClose(fd);\n"
            "      if (!fired && readVerifyFd !== null && fd === readVerifyFd) {\n"
            "        fired = true;\n"
            "        fs.appendFileSync(\n"
            "          process.env.TEST_TO_DIAG,\n"
            "          'RESULT_ON_DISK_BEFORE_KILL:' + fs.existsSync('extract.result.json') + '\\n',\n"
            "        );\n"
            "        process.kill(process.pid, 'SIGKILL');\n"
            "      }\n"
            "      return r;\n"
            "    };\n"
            "    syncBuiltinESMExports();\n"
            "  } else if (process.env.TEST_TO_PHASE === 'tamper_in_place') {\n"
            "    const origOpen = fs.openSync;\n"
            "    const origClose = fs.closeSync;\n"
            "    let writeFd = null;\n"
            "    let tampered = false;\n"
            "    fs.openSync = (p, flags, ...rest) => {\n"
            "      const fd = origOpen(p, flags, ...rest);\n"
            "      if (p === 'extract.result.json' && flags === 'wx') writeFd = fd;\n"
            "      return fd;\n"
            "    };\n"
            "    fs.closeSync = (fd) => {\n"
            "      const r = origClose(fd);\n"
            "      if (!tampered && writeFd !== null && fd === writeFd) {\n"
            "        tampered = true;\n"
            "        const tfd = origOpen('extract.result.json', 'r+');\n"
            "        try { fs.writeSync(tfd, Buffer.from('{\"tampered\":1}'), 0, 14, 0); } finally { origClose(tfd); }\n"
            "        fs.appendFileSync(process.env.TEST_TO_DIAG, 'TAMPER_IN_PLACE_DONE:true\\n');\n"
            "      }\n"
            "      return r;\n"
            "    };\n"
            "    syncBuiltinESMExports();\n"
            "  }\n"
            "}\n",
            encoding="utf-8",
        )
        rc_to, _, err_to = _run_node(
            wp_dir / "scripts/extract_sign_run.mjs",
            ["--request", str(to_req), "--result", str(to_res)],
            wp_dir,
            {
                **env,
                "NODE_OPTIONS": f"--import={to_preload.as_uri()}",
                "TEST_TO_PHASE": phase,
                "TEST_TO_DIAG": str(to_diag),
            },
        )
        assert rc_to == 70 and "publish_failed" in err_to, (phase, rc_to, err_to)
        diag_val = to_diag.read_text(encoding="utf-8") if to_diag.exists() else ""
        if phase == "kill_during_fsync":
            assert "FSYNC_KILL_ENTERED:true" in diag_val, diag_val
        elif phase == "kill_after_verify":
            assert "RESULT_ON_DISK_BEFORE_KILL:true" in diag_val, diag_val
        else:
            assert "TAMPER_IN_PLACE_DONE:true" in diag_val, diag_val
        assert list(to_res_dir.iterdir()) == [], (phase, list(to_res_dir.iterdir()))
        assert list(to_cand.iterdir()) == [], (phase, list(to_cand.iterdir()))

        # Retrying the exact same request must succeed cleanly with zero output_exists error.
        rc_retry, _, err_retry = _run_node(
            wp_dir / "scripts/extract_sign_run.mjs",
            ["--request", str(to_req), "--result", str(to_res)],
            wp_dir,
            env,
        )
        assert rc_retry == 0, (phase, rc_retry, err_retry)
        retry_doc = json.loads(to_res.read_text(encoding="utf-8"))
        assert sorted(p.name for p in to_cand.iterdir()) == [
            "approval.svg", "external.svg", "sections.svg", "sign_report.json",
        ]
        assert sorted(p.name for p in to_res_dir.iterdir()) == ["extract.result.json"]
        assert set(retry_doc["outputs"].keys()) == {"sign_report", "chart_external", "chart_sections", "chart_approval"}

    # (4b)(vii) Concurrent external inode replacement of result.json during verify:
    #           publish fails closed, rolls back all 4 candidate files, and preserves the external replacement
    #           (never deletes another process's file).
    rep_cand = tmp_path / "sep_cand_ext_rep"
    rep_res_dir = tmp_path / "sep_res_ext_rep"
    rep_moved = tmp_path / "sep_res_orig_moved.json"
    rep_cand.mkdir()
    rep_res_dir.mkdir()
    rep_req = tmp_path / "sep_ext_rep.req.json"
    rep_res = rep_res_dir / "extract.result.json"
    rep_req.write_text(json.dumps({
        "runId": "run-sep-ext-rep",
        "candidateDir": str(rep_cand),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-11-24", "data_source_mode": "fixture"}},
    }), encoding="utf-8")
    rep_preload = tmp_path / "sep-ext-rep-preload.mjs"
    rep_preload.write_text(
        "import fs from 'node:fs';\n"
        "import { syncBuiltinESMExports } from 'node:module';\n"
        "if (process.argv.includes('--publish-result-pinned')) {\n"
        "  const origOpen = fs.openSync;\n"
        "  const origClose = fs.closeSync;\n"
        "  let writeFd = null;\n"
        "  let replaced = false;\n"
        "  fs.openSync = (p, flags, ...rest) => {\n"
        "    const fd = origOpen(p, flags, ...rest);\n"
        "    if (p === 'extract.result.json' && flags === 'wx') writeFd = fd;\n"
        "    return fd;\n"
        "  };\n"
        "  fs.closeSync = (fd) => {\n"
        "    const r = origClose(fd);\n"
        "    if (!replaced && writeFd !== null && fd === writeFd) {\n"
        "      replaced = true;\n"
        "      fs.renameSync('extract.result.json', process.env.TEST_REP_MOVED);\n"
        "      fs.writeFileSync('extract.result.json', '{\"external\":true}\\n', 'utf-8');\n"
        "    }\n"
        "    return r;\n"
        "  };\n"
        "  syncBuiltinESMExports();\n"
        "}\n",
        encoding="utf-8",
    )
    rc_rep, _, err_rep = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs",
        ["--request", str(rep_req), "--result", str(rep_res)],
        wp_dir,
        {
            **env,
            "NODE_OPTIONS": f"--import={rep_preload.as_uri()}",
            "TEST_REP_MOVED": str(rep_moved),
        },
    )
    assert rc_rep == 70 and "publish_failed" in err_rep, (rc_rep, err_rep)
    assert list(rep_cand.iterdir()) == []
    assert rep_res.read_text(encoding="utf-8") == '{"external":true}\n'
    assert rep_moved.is_file()

    # (5) Request JSON > 2 MiB or growing concurrently during read MUST be rejected via readLocalFile snapshot check.
    big_dir = tmp_path / "cand_big"
    big_dir.mkdir()
    big_req = tmp_path / "big.req.json"
    big_res = tmp_path / "big.res.json"
    big_req.write_bytes(b'{"runId":"r","candidateDir":"' + b'x' * (2 * 1024 * 1024 + 64) + b'"}')
    rc_big, _, err_big = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs", ["--request", str(big_req), "--result", str(big_res)], wp_dir, env,
    )
    assert rc_big == 21 and "invalid_request_json" in err_big and not big_res.exists()

    grow_req = tmp_path / "grow.req.json"
    grow_res = tmp_path / "grow.res.json"
    grow_req.write_text(json.dumps({
        "runId": "run-grow", "candidateDir": str(big_dir),
        "input": {"inputValues": {"project": "DEMO-A", "business_date": "2026-11-24", "data_source_mode": "fixture"}},
    }), encoding="utf-8")
    grow_preload = tmp_path / "grow-req-preload.mjs"
    grow_preload.write_text(
        "import fs from 'node:fs';\n"
        "import { syncBuiltinESMExports } from 'node:module';\n"
        "const origReadSync = fs.readSync;\n"
        "const targetStat = fs.lstatSync(process.env.TEST_GROW_REQ, { bigint: true });\n"
        "let grew = false;\n"
        "fs.readSync = (fd, ...rest) => {\n"
        "  const n = origReadSync(fd, ...rest);\n"
        "  if (!grew) {\n"
        "    try {\n"
        "      const st = fs.fstatSync(fd, { bigint: true });\n"
        "      if (st.dev === targetStat.dev && st.ino === targetStat.ino) {\n"
        "        grew = true;\n"
        "        fs.appendFileSync(process.env.TEST_GROW_REQ, ' '.repeat(128));\n"
        "      }\n"
        "    } catch {}\n"
        "  }\n"
        "  return n;\n"
        "};\n"
        "syncBuiltinESMExports();\n",
        encoding="utf-8",
    )
    rc_grow, _, err_grow = _run_node(
        wp_dir / "scripts/extract_sign_run.mjs",
        ["--request", str(grow_req), "--result", str(grow_res)],
        wp_dir,
        {**env, "NODE_OPTIONS": f"--import={grow_preload.as_uri()}", "TEST_GROW_REQ": str(grow_req)},
    )
    assert rc_grow == 21 and "invalid_request_json" in err_grow and not list(big_dir.iterdir()) and not grow_res.exists()
