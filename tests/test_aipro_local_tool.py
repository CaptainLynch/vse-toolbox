import hashlib
import json
import os
import shutil
import subprocess
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from services.agent_cli import aipro
from tests.test_aipro_dual_source import BASE, DAY, IBOM, TDC, export, row
from tests.test_aipro_packaging import ROOT, _isolated_env, _node_exe
from tests.test_aipro_settings import rule
from tools.build_aipro_pkgs import build_deploy_bundle


AIPRO = ROOT / "tools/aipro"
SUMMARY = "3D单签署进展汇总.md"
BUNDLE = {
    **{f"{role}.svg": (role, "image/svg+xml") for role in ("external", "sections", "approval")},
    **{f"{role}.png": (f"{role}-png", "image/png") for role in ("external", "sections", "approval")},
    SUMMARY: ("summary-md", "text/markdown"),
    "remind.txt": ("remind-txt", "text/plain"),
}


def local(cwd, env, *args, stdin="", entry=None, preload=None):
    node = [_node_exe(), *(['--import', preload.as_uri()] if preload else [])]
    return subprocess.run(
        [*node, str(entry or AIPRO / "vse_local.mjs"), *map(str, args)],
        cwd=cwd, env=env, input=stdin.encode(), capture_output=True, timeout=60,
    )


@pytest.fixture
def paths(tmp_path):
    dirs = {key: tmp_path / f"{key} 中文 & (空格) !" for key in ("source", "out", "cwd", "config")}
    for directory in dirs.values():
        directory.mkdir()
    return dirs


@pytest.fixture
def graphics_env(tmp_path):
    pil = pytest.importorskip("PIL")
    env = _isolated_env(tmp_path, extra_site=Path(pil.__file__).resolve().parents[1])
    # Only the variables used by the offline child processes reach the fixture.
    allowed = {
        "PATH", "SYSTEMROOT", "SYSTEMDRIVE", "PROGRAMFILES", "COMSPEC", "WINDIR", "HOME", "TEMP", "TMP",
        "TMPDIR", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PYTHONDONTWRITEBYTECODE",
        "IDC_AI_EXTRA_SITE_PACKAGES", "IDC_AI_MANAGED_PYTHON",
    }
    return {key: val for key, val in env.items() if key.upper() in allowed}


def config(paths, env, action, *args, **options):
    return local(paths["cwd"], env, "config", action, "--config-dir", paths["config"], *args, **options)


def document(result, code=0):
    assert result.returncode == code, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def error(result, code, name):
    reply = document(result, code)
    assert reply["error"]["code"] == name


def initialize(paths, env):
    assert document(config(paths, env, "init")) == {"revision": 0}
    return paths["config"] / "settings.json"


def report_args(current, target, *extra):
    return ("report", "--input-file", current, "--project", IBOM,
            "--business-date", DAY, "--out-dir", target, *extra)


def fail_offline_imports(tmp_path, env, fault=""):
    patch_dir = tmp_path / "offline"
    patch_dir.mkdir(exist_ok=True)
    (patch_dir / "sitecustomize.py").write_text(
        "import builtins, os, socket\n"
        "def deny(*args, **kw):\n    raise RuntimeError('offline fixture')\n"
        "socket.create_connection = deny\n"
        "socket.socket.connect = deny\n"
        "original = builtins.__import__\n"
        "def guarded(name, *args, **kw):\n"
        "    root = name.partition('.')[0]\n"
        "    if root in ('PyQt5', 'PyQt6', 'tkinter', 'win32com', 'webview', 'openai') or "
        "(root == 'PIL' and os.environ.get('TEST_FAULT') == 'pillow'):\n"
        "        raise ImportError(name)\n"
        "    return original(name, *args, **kw)\n"
        "builtins.__import__ = guarded\n"
        "if os.environ.get('TEST_FAULT') == 'font':\n"
        "    from PIL import ImageFont\n"
        "    def missing(*args, **kw):\n        raise OSError('no usable CJK font')\n"
        "    ImageFont.truetype = missing\n"
        "if os.environ.get('TEST_FAULT') == 'third_png':\n"
        "    from PIL import Image\n"
        "    save, count = Image.Image.save, 0\n"
        "    def failed_third(self, *args, **kw):\n"
        "        global count\n"
        "        count += 1\n"
        "        if count == 3:\n            raise RuntimeError('third PNG failed')\n"
        "        return save(self, *args, **kw)\n"
        "    Image.Image.save = failed_third\n",
        encoding="utf-8",
    )
    return {
        **env, "TEST_FAULT": fault,
        "IDC_AI_EXTRA_SITE_PACKAGES": str(patch_dir) + os.pathsep + env["IDC_AI_EXTRA_SITE_PACKAGES"],
    }


def check_bundle(target, reply=None):
    from PIL import Image, ImageChops, ImageDraw, ImageFont

    assert set(BUNDLE) == {item.name for item in target.iterdir()}
    if reply:
        assert len(reply["artifacts"]) == 8
        for artifact in reply["artifacts"]:
            name = artifact["relativePath"].rsplit("/", 1)[-1]
            raw = (target / name).read_bytes()
            assert (artifact["kind"], artifact["mime"]) == BUNDLE[name]
            assert artifact["bytes"] == len(raw)
            assert artifact["sha256"] == hashlib.sha256(raw).hexdigest()
    empty = 0
    for role in ("external", "sections", "approval"):
        svg = (target / f"{role}.svg").read_text(encoding="utf-8")
        assert svg.lstrip().startswith("<svg")
        with Image.open(target / f"{role}.png") as png:
            assert png.format == "PNG" and png.width == aipro.WIDTH
            assert png.height > 0 and png.getextrema() != ((255, 255),) * 3
            if "本阶段无未签" in svg:
                empty += 1
                expected = Image.new("RGB", (png.width * 2, png.height * 2), "white")
                font = ImageFont.truetype(aipro._find_cjk_font_path(), 24)
                ImageDraw.Draw(expected).text((64, 76), "本阶段无未签", fill="#30323a", font=font, anchor="ls")
                expected = expected.resize(png.size, Image.Resampling.LANCZOS)
                assert ImageChops.difference(png, expected).getbbox() is None
    assert empty
    assert "签署进展" in (target / SUMMARY).read_text(encoding="utf-8")
    assert 0 < len((target / "remind.txt").read_text(encoding="utf-8")) <= 700


def test_full_bundle_requires_complete_options_before_input(tmp_path, monkeypatch, capsysbinary):
    monkeypatch.chdir(tmp_path)
    args = ["sign-daily", "show", "--business-date", DAY, "--project", IBOM,
            "--input-file", "missing.xlsx", "--require-full-bundle"]
    assert aipro.main(args) == 21
    capture = capsysbinary.readouterr()
    assert json.loads(capture.out)["schemaVersion"] == "1.0"
    assert capture.err.splitlines() == [b"IDC_INPUT_ERROR: response_schema_required"]
    assert aipro.main([*args, "--response-schema", "2.0"]) == 21
    assert json.loads(capsysbinary.readouterr().out)["error"]["code"] == "artifact_options"


@pytest.mark.parametrize("dual", [False, True])
def test_report_from_unrelated_cwd(tmp_path, paths, graphics_env, dual):
    env = fail_offline_imports(tmp_path, graphics_env)
    current = paths["source"] / "今天 & (1) !.xlsx"
    export(current, "ibom", [row(IBOM)])
    before = current.read_bytes()
    args = []
    if dual:
        tdc = paths["source"] / "TDC.txt"
        export(tdc, "tdc", [row(TDC, 流水单号="0022")])
        args = ["--tdc-input-file", tdc, "--tdc-project", TDC]
    target = paths["out"] / "结果"
    initialize(paths, env)
    result = local(paths["cwd"], env, *report_args(current, target, "--config-dir", paths["config"], *args))
    check_bundle(target, document(result))
    assert current.read_bytes() == before


@pytest.mark.parametrize("fault", ["pillow", "font", "third_png"])
def test_png_failure_never_publishes(tmp_path, paths, graphics_env, fault):
    env = fail_offline_imports(tmp_path, graphics_env, fault)
    current = paths["source"] / "ibom.xlsx"
    export(current, "ibom", [row(IBOM)])
    out = paths["out"] / "absent"
    error(local(paths["cwd"], env, *report_args(current, out)), 13, "rich_png_unavailable")
    assert list(paths["out"].iterdir()) == []
    assert list(Path(env["TEMP"]).iterdir()) == []


def menu_input(paths, current, out, *answers, day=DAY, config=True, tdc="", prefilled=False, baseline=None):
    base = [str(baseline), BASE] if baseline else [""]
    fields = ["1", *([] if prefilled else [str(current)]), str(tdc), day, *base,
              str(paths["config"]) if config else "", str(out), *answers]
    return "\n".join(fields) + "\n"


def ledger_path(paths, ibom=IBOM):
    binding = {"canonical": ibom, "ibom": ibom, "tdc": None}
    digest = hashlib.sha256(json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return paths["config"] / "decisions" / (digest + ".json")


def test_menu_history_reconfirmation_rule_drift_cancel_and_receipt(paths, graphics_env, tmp_path):
    env = graphics_env
    settings = initialize(paths, env)
    current = paths["source"] / "i.xlsx"
    export(current, "ibom", [row(IBOM, 零件名称="前保险杠本体")])
    ledger = ledger_path(paths)
    target = paths["out"] / "day-one"
    first = local(paths["cwd"], env, "menu", stdin=menu_input(paths, current, target, "1", "n"))
    assert first.returncode == 0, (first.stdout, first.stderr)
    assert (target / SUMMARY).is_file()
    saved = json.loads(ledger.read_bytes())
    assert saved["revision"] == 1 and saved["items"][0]["include"] is False
    assert set(saved) == {"version", "revision", "projectBinding", "updatedAt", "items"}
    assert set(saved["items"][0]) == {"key", "include", "rulesDigest", "autoResult", "ruleId", "confirmedAt"}

    skip = paths["out"] / "no-non-interactive-reuse"
    noninteractive = report_args(current, skip, "--config-dir", paths["config"])
    error(local(paths["cwd"], env, *noninteractive), 13, "long_cycle_review")
    error(local(paths["cwd"], env, *noninteractive, "--yes"), 21, "invalid_arguments")
    assert not skip.exists()

    second_target = paths["out"] / "day-two"
    second = local(paths["cwd"], env, "menu",
                   stdin=menu_input(paths, current, second_target, "1", "", day="2026-11-26"))
    assert second.returncode == 0, (second.stdout, second.stderr)
    assert "可沿用历史结论的零件共 1 项" in second.stdout.decode()
    latest = json.loads(ledger.read_bytes())
    assert latest["revision"] == 2 and latest["items"][0]["include"] is False
    backups = paths["config"] / "backups/decisions" / ledger.stem
    assert json.loads((backups / "1.json").read_bytes()) == saved

    changes = tmp_path / "rule.json"
    changes.write_text(json.dumps([rule("LOCAL100")], ensure_ascii=False), encoding="utf-8")
    edit = ("--dataset", "rules", "--mode", "overlay", "--changes", changes)
    preview = document(config(paths, env, "edit", *edit))
    assert document(config(paths, env, "edit", *edit, "--commit", preview["previewDigest"]))["revision"] == 1
    assert json.loads(settings.read_bytes())["revision"] == 1
    for suffix, extra in (("cancel", ("q",)), ("eof", ())):
        out = paths["out"] / suffix
        cancelled = local(paths["cwd"], env, "menu", stdin=menu_input(paths, current, out, "1", *extra))
        assert cancelled.returncode == 21 and b"cancelled" in cancelled.stderr
        assert "规则漂移" in cancelled.stdout.decode()
        assert not out.exists() and json.loads(ledger.read_bytes()) == latest
        assert list(Path(env["TEMP"]).iterdir()) == []

    blocked = paths["out"] / "receipt"
    receipt_env = {**env, "IDC_AI_HUMAN_RECEIPT_KEY": "synthetic-host-test"}
    receipt = local(paths["cwd"], receipt_env, "menu", stdin=menu_input(paths, current, blocked, "1", "y"))
    assert receipt.returncode == 13 and b"conclusions_unverified" in receipt.stderr
    assert not blocked.exists() and json.loads(ledger.read_bytes()) == latest

    drift_target = paths["out"] / "drift-reviewed"
    drift = local(paths["cwd"], env, "menu", stdin=menu_input(paths, current, drift_target, "1", "y"))
    assert drift.returncode == 0 and "规则漂移" in drift.stdout.decode()
    review = json.loads(ledger.read_bytes())
    assert review["items"][0]["include"] is True
    assert review["items"][0]["rulesDigest"] != latest["items"][0]["rulesDigest"]

    # A same-project baseline-only item requires an explicit choice despite matching history.
    baseline = paths["source"] / "base.xlsx"
    shutil.copyfile(current, baseline)
    export(current, "ibom", [row(IBOM, 零件名称="普通演示支架")])
    baseline_target = paths["out"] / "baseline-only"
    compared = local(paths["cwd"], env, "menu",
                     stdin=menu_input(paths, current, baseline_target, "1", "n", baseline=baseline))
    assert compared.returncode == 0, (compared.stdout, compared.stderr)
    assert "仅基线" in compared.stdout.decode()


def test_menu_searches_projects_per_source_and_verify_forwards(paths, graphics_env):
    source = paths["source"] / "multi.xlsx"
    tdc = paths["source"] / "tdc.xlsx"
    project = "Z-筛选后项目"
    export(source, "ibom", [row(f"P-{i:03d}") for i in range(51)] + [row(project)])
    export(tdc, "tdc", [row("A-非所选"), row(TDC, 流水单号="0010")])
    destination = paths["out"] / "dual-menu"
    result = local(paths["cwd"], graphics_env, "menu", stdin=menu_input(
        paths, source, destination, "筛选后", "1", "2", config=False, tdc=tdc,
    ))
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "请输入项目关键词" in result.stdout.decode()
    assert f"iBOM 项目：{project}" in result.stdout.decode()
    assert f"TDC 项目：{TDC}" in result.stdout.decode()
    check_bundle(destination)
    args = ("--file", tdc, "--expected-variant", "tdc", "--smart-query-total", "2", "--json")
    forwarded = local(paths["cwd"], graphics_env, "verify", *args)
    direct = subprocess.run([_node_exe(), str(AIPRO / "verify_ibom_connector_xlsx.mjs"), *map(str, args)],
                            cwd=paths["cwd"], env=graphics_env, capture_output=True, timeout=30)
    assert (forwarded.returncode, forwarded.stdout, forwarded.stderr) == (0, direct.stdout, direct.stderr)
    wrong = local(paths["cwd"], graphics_env, "verify", "--file", tdc, "--expected-variant", "ibom", "--json")
    assert document(wrong, 21)["error"] == "not_ibom_variant"
    via_menu = local(paths["cwd"], graphics_env, "menu", stdin=f"3\n{tdc}\ntdc\n2\n")
    assert via_menu.returncode == 0 and b'"reconciledWithUpstream":true' in via_menu.stdout


def test_every_review_page_reaches_the_menu(paths, graphics_env, tmp_path):
    initialize(paths, graphics_env)
    current = paths["source"] / "many.xlsx"
    changes = tmp_path / "rules.json"
    names = [f"分页零件示例{index:03d}" for index in range(101)]
    changes.write_text(json.dumps([rule(f"P{index}", name) for index, name in enumerate(names)],
                                  ensure_ascii=False), encoding="utf-8")
    edit = ("--dataset", "rules", "--mode", "replace", "--changes", changes)
    preview = document(config(paths, graphics_env, "edit", *edit))
    document(config(paths, graphics_env, "edit", *edit, "--commit", preview["previewDigest"]))
    export(current, "ibom", [row(IBOM, 零件名称=name, 流水单号=f"{n + 1:04d}") for n, name in enumerate(names)])
    target = paths["out"] / "many"
    result = local(paths["cwd"], graphics_env, "menu", stdin=menu_input(
        paths, current, target, "1", *(["n"] * len(names)),
    ))
    assert result.returncode == 0, (result.stdout[-300:], result.stderr)
    assert len(json.loads(ledger_path(paths).read_bytes())["items"]) == len(names)
    assert all(name in result.stdout.decode() for name in names)


def test_bound_noninteractive_conclusions(paths, graphics_env):
    from datetime import datetime, timezone

    current = paths["source"] / "i.xlsx"
    export(current, "ibom", [row(IBOM, 零件名称="前保险杠本体")])
    inspect = subprocess.run([
        _node_exe(), str(AIPRO / "vse_run.mjs"), "sign-daily", "inspect", "--response-schema", "2.0",
        "--project", IBOM, "--business-date", DAY, "--input-file", current.name, "--review-offset", "0",
    ], cwd=current.parent, env=graphics_env, capture_output=True, timeout=30)
    data = document(inspect)["data"]
    keys = ["businessDate", "baselineDate", "inputSha256", "baselineSha256",
            "seedVersion", "rulesDigest", "reviewDigest", "projectBinding", "rosterDigest"]
    confirmation = {
        **{key: data[key] for key in keys},
        "schemaVersion": "2.0", "kind": "sign_daily_long_cycle_conclusions",
        "confirmedByHuman": True, "confirmedAt": datetime.now(timezone.utc).isoformat(),
        "source": "human_confirm", "project": IBOM,
        "decisions": [{"candidateId": item["candidateId"], "key": item["key"], "include": False}
                      for item in data["reviewItems"]],
    }
    file = paths["out"] / "reviewed.json"
    file.write_text(json.dumps(confirmation, ensure_ascii=False), encoding="utf-8")
    target = paths["out"] / "confirmed"
    arguments = report_args(current, target, "--conclusions-file", file)
    check_bundle(target, document(local(paths["cwd"], graphics_env, *arguments)))
    error(local(paths["cwd"], graphics_env, *arguments), 21, "output_exists")
    assert not list(paths["config"].iterdir())
    confirmation["rulesDigest"] = "0" * 64
    file.write_text(json.dumps(confirmation, ensure_ascii=False), encoding="utf-8")
    target = paths["out"] / "stale"
    error(local(paths["cwd"], graphics_env, *report_args(current, target, "--conclusions-file", file)),
          13, "conclusions_unverified")
    assert not target.exists()


def test_config_lifecycle_concurrent_commit_and_backup_rotation(paths, graphics_env, tmp_path):
    settings = initialize(paths, graphics_env)
    assert document(config(paths, graphics_env, "init"), 21)["errors"] == [{"code": "output_exists"}]
    base = settings.read_bytes()
    table = tmp_path / "导入 & (名字) !.csv"
    table.write_text("姓名,科室\n合成甲,工程部\n", encoding="utf-8")
    import_args = ("--dataset", "roster", "--mode", "overlay", "--view", "effective",
                   "--format", "utf8-csv", "--file", table)
    preview = document(config(paths, graphics_env, "import", *import_args))
    assert preview["diffSummary"]["roster"]["added"] == 1
    assert settings.read_bytes() == base and {item.name for item in settings.parent.iterdir()} == {"settings.json"}

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(config, paths, graphics_env, "import", *import_args,
                                "--commit", preview["previewDigest"]) for _ in range(2)]
        results = sorted([attempt.result() for attempt in attempts], key=lambda result: result.returncode)
    assert document(results[0])["revision"] == 1
    error(results[1], 21, "config_changed")
    assert (settings.parent / "backups/settings/0.json").read_bytes() == base

    for fmt, encoding in (("utf8-csv", "utf-8-sig"), ("gbk-csv", "gbk"), ("utf16-tsv", "utf-16")):
        for view in ("effective", "local"):
            destination = paths["out"] / f"{view}-{fmt}.csv"
            args = ("--dataset", "roster", "--view", view, "--format", fmt, "--out", destination)
            published = document(config(paths, graphics_env, "export", *args))
            raw = destination.read_bytes()
            assert "合成甲" in raw.decode(encoding) and published["sha256"] == hashlib.sha256(raw).hexdigest()
            error(config(paths, graphics_env, "export", *args), 21, "output_exists")

    change = tmp_path / "roster.json"
    revert = ("--dataset", "roster", "--mode", "overlay", "--revert", "合成甲")
    drop = document(config(paths, graphics_env, "edit", *revert))
    assert drop["diffSummary"]["roster"]["removed"] == 1
    assert document(config(paths, graphics_env, "edit", *revert, "--commit", drop["previewDigest"]))["revision"] == 2
    for revision in range(3, 8):
        change.write_text(json.dumps([{"name": "合成甲", "department": f"工程部{revision}", "deleted": False}],
                                     ensure_ascii=False), encoding="utf-8")
        edit = ("--dataset", "roster", "--mode", "overlay", "--changes", change)
        digest = document(config(paths, graphics_env, "edit", *edit))["previewDigest"]
        assert document(config(paths, graphics_env, "edit", *edit, "--commit", digest))["revision"] == revision
    assert document(config(paths, graphics_env, "backups"))["revisions"] == [6, 5, 4, 3, 2]
    restore = ("--revision", "4")
    before = json.loads(settings.read_bytes())
    digest = document(config(paths, graphics_env, "restore", *restore))["previewDigest"]
    assert json.loads(settings.read_bytes()) == before
    assert document(config(paths, graphics_env, "restore", *restore, "--commit", digest))["revision"] == 8
    final = json.loads(settings.read_bytes())
    assert final["roster"]["rows"][0]["department"] == "工程部4"
    assert document(config(paths, graphics_env, "backups"))["revisions"] == [7, 6, 5, 4, 3]
    menu = local(paths["cwd"], graphics_env, "menu", stdin=f"2\nbackups\n{paths['config']}\n")
    assert menu.returncode == 0 and b'"revisions":[7,6,5,4,3]' in menu.stdout


def test_publish_and_config_rename_faults_recover_without_partial_results(paths, graphics_env, tmp_path):
    env = graphics_env
    settings = initialize(paths, env)
    original = settings.read_bytes()
    patch = tmp_path / "rename-fault.mjs"
    patch.write_text("""
import fs from 'node:fs';
import path from 'node:path';
import { syncBuiltinESMExports } from 'node:module';
const rename = fs.renameSync;
fs.renameSync = (source, target) => {
  if (path.basename(target) === process.env.TEST_FAIL_TARGET)
    throw Object.assign(new Error('fault'), { code: 'EIO' });
  return rename(source, target);
};
syncBuiltinESMExports();
""", encoding="utf-8")
    table = tmp_path / "rows.csv"
    table.write_text("姓名,科室\n合成甲,工程部\n", encoding="utf-8")
    opts = ("--dataset", "roster", "--mode", "overlay", "--view", "effective", "--format", "utf8-csv", "--file", table)
    digest = document(config(paths, env, "import", *opts))["previewDigest"]
    commit = (*opts, "--commit", digest)
    failed = config(paths, {**env, "TEST_FAIL_TARGET": "settings.json"}, "import", *commit, preload=patch)
    assert failed.returncode != 0 and settings.read_bytes() == original
    assert document(config(paths, env, "backups"))["revisions"] == []
    assert not list(paths["config"].glob(".vse-write-*")) and not (paths["config"] / ".lock").exists()
    assert document(config(paths, env, "import", *commit))["revision"] == 1

    current = paths["source"] / "i.xlsx"
    export(current, "ibom", [row(IBOM)])
    final = paths["out"] / "rename-fault"
    args = report_args(current, final)
    error(local(paths["cwd"], {**env, "TEST_FAIL_TARGET": final.name}, *args, preload=patch), 70, "publish_failed")
    assert not list(paths["out"].iterdir())
    assert list(Path(env["TEMP"]).iterdir()) == []
    check_bundle(final, document(local(paths["cwd"], env, *args)))


def test_ledger_failure_keeps_published_report(paths, graphics_env):
    initialize(paths, graphics_env)
    current = paths["source"] / "i.xlsx"
    export(current, "ibom", [row(IBOM, 零件名称="前保险杠本体")])
    out = paths["out"] / "success-without-history"
    lock = paths["config"] / ".lock"
    lock.write_bytes(b"another process")
    result = local(paths["cwd"], graphics_env, "menu",
                   stdin=menu_input(paths, current, out, "1", "n"))
    assert result.returncode == 70 and "日报已生成、历史结论未保存".encode() in result.stderr
    assert not ledger_path(paths).exists() and lock.read_bytes() == b"another process"
    check_bundle(out)


def test_report_rejects_overlapping_directories_and_output_collision(paths, graphics_env):
    initialize(paths, graphics_env)
    current = paths["source"] / "i.xlsx"
    export(current, "ibom", [row(IBOM)])
    for invalid in (paths["source"] / "new", paths["config"] / "new", AIPRO / "new"):
        error(local(paths["cwd"], graphics_env,
                    *report_args(current, invalid, "--config-dir", paths["config"])), 21, "unsafe_path")
        assert not invalid.exists()
    existing = paths["out"] / "existing"
    existing.mkdir()
    (existing / "keep.txt").write_bytes(b"keep")
    error(local(paths["cwd"], graphics_env, *report_args(current, existing)), 21, "output_exists")
    assert (existing / "keep.txt").read_bytes() == b"keep"


def test_agent_runner_does_not_expose_config_ops(paths, graphics_env):
    result = subprocess.run(
        [_node_exe(), str(AIPRO / "vse_run.mjs"), "config-op"],
        cwd=paths["cwd"], env=graphics_env,
        input=json.dumps({"op": "init-doc", "configDir": str(paths["config"])}).encode(),
        capture_output=True, timeout=30,
    )
    error(result, 21, "invalid_arguments")
    assert list(paths["config"].iterdir()) == []


@pytest.mark.parametrize("tamper", ["missing", "mime", "digest", "budget"])
def test_strict_runner_checks_independent_payload_and_manifest(paths, graphics_env, tmp_path, tamper):
    current = paths["source"] / "i.xlsx"
    export(current, "ibom", [row(IBOM)])
    patch = tmp_path / "bad-pyout.mjs"
    patch.write_text(r"""
import cp from 'node:child_process';
import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';
import { syncBuiltinESMExports } from 'node:module';
const spawn = cp.spawnSync;
cp.spawnSync = (command, args, options) => {
  const child = spawn(command, args, options);
  const index = args.indexOf('--pyout');
  if (index < 0 || child.status) return child;
  const file = args[index + 1];
  const pyout = JSON.parse(readFileSync(file, 'utf8'));
  const reply = JSON.parse(pyout.stdoutLine);
  const png = pyout.files.findIndex(item => item.fileName === 'approval.png');
  const artifact = reply.artifacts[png];
  const record = pyout.files[png];
  switch (process.env.TEST_TAMPER) {
    case 'missing':
      pyout.files.splice(png, 1);
      reply.artifacts.splice(png, 1);
      break;
    case 'mime':
      artifact.mime = record.mimeType = 'text/plain';
      break;
    case 'digest':
      artifact.sha256 = record.sha256 = 'f'.repeat(64);
      break;
    case 'budget': {
      const oversized = Buffer.alloc(1024 * 1024 + 1);
      record.encoding = 'base64';
      record.content = oversized.toString('base64');
      record.bytes = artifact.bytes = oversized.length;
      record.sha256 = artifact.sha256 = createHash('sha256').update(oversized).digest('hex');
      break;
    }
  }
  pyout.stdoutLine = JSON.stringify(reply) + '\n';
  writeFileSync(file, JSON.stringify(pyout));
  return child;
};
syncBuiltinESMExports();
""", encoding="utf-8")
    args = [
        "sign-daily", "show", "--response-schema", "2.0", "--project", IBOM, "--business-date", DAY,
        "--input-file", current.name, "--out-dir", "strict-invalid", "--require-full-bundle",
        "--charts", "--rich-png", "--summary-md", "--remind", "--remind-limit", "700",
    ]
    outcome = subprocess.run(
        [_node_exe(), "--import", patch.as_uri(), str(AIPRO / "vse_run.mjs"), *args],
        cwd=current.parent, env={**graphics_env, "TEST_TAMPER": tamper}, capture_output=True, timeout=60,
    )
    error(outcome, 70, "empty_pyout")
    assert not (current.parent / "strict-invalid").exists()


def test_legacy_png_stays_optional_on_v1(paths, graphics_env, tmp_path):
    env = fail_offline_imports(tmp_path, graphics_env, "pillow")
    current = paths["source"] / "i.xlsx"
    export(current, "ibom", [row(IBOM)])
    command = [
        _node_exe(), str(AIPRO / "vse_run.mjs"), "sign-daily", "show", "--input-file", current.name,
        "--project", IBOM, "--business-date", DAY, "--charts", "--rich-png", "--out-dir", "legacy",
    ]
    outcome = subprocess.run(command, cwd=current.parent, env=env, capture_output=True, timeout=30)
    assert document(outcome)["schemaVersion"] == "1.0"
    assert {item.name for item in (current.parent / "legacy").iterdir()} == {
        "external.svg", "sections.svg", "approval.svg",
    }


def test_report_rejects_reparse_output_path_and_requires_managed_python(paths, graphics_env):
    current = paths["source"] / "i.xlsx"
    export(current, "ibom", [row(IBOM)])
    linked = paths["cwd"] / "linked-out"
    if os.name == "nt":
        junction = subprocess.run(f'cmd.exe /d /v:off /c mklink /J "{linked}" "{paths["out"]}"',
                                  capture_output=True, timeout=30)
        assert junction.returncode == 0, junction.stderr
    else:
        linked.symlink_to(paths["out"], target_is_directory=True)
    error(local(paths["cwd"], graphics_env, *report_args(current, linked / "never")), 21, "unsafe_path")
    assert not list(paths["out"].iterdir())
    no_python = {key: val for key, val in graphics_env.items() if key != "IDC_AI_MANAGED_PYTHON"}
    outcome = local(paths["cwd"], no_python, *report_args(current, paths["out"] / "never"))
    assert outcome.returncode in (21, 70)
    assert json.loads(outcome.stdout)["error"]["code"] == "managed_python_missing"


def test_packaged_entry_and_windows_launcher(paths, graphics_env, tmp_path):
    deployment = tmp_path / "部署 包 & (解压) !"
    archive, _ = build_deploy_bundle(tmp_path / "staging" / "deploy.zip", ROOT, sanitized=True)
    with zipfile.ZipFile(archive) as package:
        package.extractall(deployment)
    for file in ("vse_local.mjs", "手操出日报.bat"):
        shutil.copyfile(AIPRO / file, deployment / file)
    current = paths["source"] / "当日 报表 & (拖入) !.xlsx"
    export(current, "ibom", [row(IBOM)])
    target = paths["out"] / "解包测试"
    entry = deployment / "vse_local.mjs"
    env = graphics_env
    document(local(paths["cwd"], env, "config", "init", "--config-dir", paths["config"], entry=entry))
    args = report_args(current, target, "--config-dir", paths["config"])
    check_bundle(target, document(local(paths["cwd"], env, *args, entry=entry)))
    if os.name != "nt":
        return
    launch = deployment / "手操出日报.bat"
    env = {**env, "IDC_AI_MANAGED_NODE": _node_exe()}

    def batch(*args, stdin="", env=env):
        command = '\"' + ' '.join(f'\"{value}\"' for value in (launch, *args)) + '\"'
        return subprocess.run(
            f'cmd.exe /d /v:off /s /c {command}', cwd=paths["cwd"], env=env,
            input=stdin.encode(), capture_output=True, timeout=45,
        )

    out = paths["out"] / "拖入结果 & (正式) !"
    dragged = batch(current, stdin=menu_input(paths, current, out, "1", prefilled=True))
    assert dragged.returncode == 0, (dragged.stdout, dragged.stderr)
    assert str(current).encode() in dragged.stdout
    check_bundle(out)
    target = paths["out"] / "批处理 CLI"
    check_bundle(target, document(batch(*report_args(current, target))))
    rejected = batch("verify", "--file", current, env={**env, "IDC_AI_MANAGED_NODE": str(tmp_path / "missing.exe")})
    assert rejected.returncode == 21 and "找不到 IDC AI Pro 受管 Node".encode() in rejected.stderr
    zero = batch(stdin=f"3\n{current}\nibom\n1\n")
    assert zero.returncode == 0 and "[1] 生成日报".encode() in zero.stdout


def test_merged_summary_workbook_fails_closed_with_targeted_hint(paths, graphics_env):
    from services.tdc_official_rows import variant_file_headers
    from tests.test_aipro_packaging import _build_plain_xlsx

    tdc_headers = variant_file_headers("data_model", "tdc")
    merged_summary = paths["source"] / "any-name-48col.xlsx"
    _build_plain_xlsx(merged_summary, [*tdc_headers, "来源系统"], [{**row(IBOM), "来源系统": "研发平台TDC"}])
    decoy_name = paths["source"] / "数模审批单汇总表.xlsx"
    _build_plain_xlsx(decoy_name, [*tdc_headers, "其他列"], [{**row(IBOM), "其他列": "x"}])

    ver_merged = subprocess.run(
        [_node_exe(), str(AIPRO / "verify_ibom_connector_xlsx.mjs"), "--file", str(merged_summary), "--json"],
        cwd=paths["cwd"], env=graphics_env, capture_output=True, timeout=30,
    )
    assert ver_merged.returncode == 21
    ver_doc = json.loads(ver_merged.stdout)
    assert ver_doc["ok"] is False and ver_doc["error"] == "invalid_or_protected_workbook"
    assert "batch-export" in ver_doc.get("hint", "")

    ver_decoy = subprocess.run(
        [_node_exe(), str(AIPRO / "verify_ibom_connector_xlsx.mjs"), "--file", str(decoy_name), "--json"],
        cwd=paths["cwd"], env=graphics_env, capture_output=True, timeout=30,
    )
    assert ver_decoy.returncode == 21
    decoy_doc = json.loads(ver_decoy.stdout)
    assert decoy_doc["ok"] is False and "hint" not in decoy_doc

    out_merged = paths["out"] / "merged-rejected"
    res_merged = local(paths["cwd"], graphics_env, *report_args(merged_summary, out_merged))
    error(res_merged, 21, "invalid_table")
    assert "batch-export" in res_merged.stderr.decode("utf-8")
    assert not out_merged.exists()

    out_decoy = paths["out"] / "decoy-rejected"
    res_decoy = local(paths["cwd"], graphics_env, *report_args(decoy_name, out_decoy))
    error(res_decoy, 21, "invalid_table")
    assert "batch-export" not in res_decoy.stderr.decode("utf-8")
    assert not out_decoy.exists()
