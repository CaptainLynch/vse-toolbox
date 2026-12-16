import os
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_agent_cli_contract import ROOT
from tests.test_agent_cli_sign_daily import BASE, archive, configured_report, save, write_txt

AUDIT = r"""
import runpy, sys, os
path, *args = sys.argv[1:]
sys.path.insert(0, os.path.dirname(path))
import core.runtime_paths
deny = ("flask", "web", "host", "core.db_common", "core.db_manager",
        "core.credential_provider", "win32com", "pythoncom", "win32crypt", "requests",
        "plugins.sign_daily.scheduled", "plugins.sign_daily.backend", "services.user_notifications",
        "services.tdc_auth", "services.ibom_auth", "services.sign_daily_excel_reader",
        "services.excel_toolbox", "PIL", "matplotlib", "urllib.request", "webbrowser")

def probe(*_):
    raise AssertionError("unexpected write probe")

core.runtime_paths._can_write_data_dir = probe
core.runtime_paths.app_root = probe

def forbidden(name):
    return any(name == mod or name.startswith(mod + ".") for mod in deny)

def hook(event, args):
    if event == "import":
        assert not forbidden(args[0]), args[0]
    assert event not in ("socket.connect", "subprocess.Popen", "os.system"), event
    assert event not in ("os.mkdir", "os.rename", "os.remove", "os.rmdir"), event
    if event == "sqlite3.connect":
        assert args[0].endswith("?mode=ro&cache=private"), args[0]
    if event == "open" and isinstance(args[0], str):
        assert ".write_probe" not in args[0]
        assert not (args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)), event

sys.addaudithook(hook)
sys.argv = [path, "--agent-cli", *args]
try:
    runpy.run_path(path, run_name="__main__")
finally:
    assert not [name for name in sys.modules if forbidden(name)]
"""


@pytest.mark.parametrize("args,exit_code", [
    (("help",), 0), (("capabilities",), 0),
    (("sign-daily", "show", "--project", "DEMO-A", "--business-date", "2026-11-24", "--fixture"), 0),
    (("deliverable-forms", "list"), 20), (("project-overview", "list"), 20),
])
def test_import_isolation(tmp_path, args, exit_code):
    run = subprocess.run(
        [sys.executable, "-B", "-c", AUDIT, str(ROOT / "webui.py"),
         *(() if exit_code == 0 else ("--data-root", str(tmp_path))), *args],
        cwd=tmp_path, capture_output=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=20,
    )
    assert run.returncode == exit_code, run.stderr.decode(errors="replace")
    assert not run.stderr
    assert len(run.stdout.splitlines()) == 1
    assert list(tmp_path.iterdir()) == []


def test_frozen_private_package_and_thin_skills():
    spec = (ROOT / "VSE-WebUI.spec").read_text(encoding="utf-8")
    for leaf in ("rules", "settings", "service", "importer", "mail"):
        assert f"_vse_agent_sign.{leaf}" in spec
    assert 'mkdtemp(prefix="vse_agent_sign_")' in spec
    assert not (ROOT / "_vse_agent_sign").exists()
    assert "plugins.sign_daily.backend" not in spec
    for name in ("vse-sign-daily", "vse-deliverables"):
        folder = Path(ROOT, "skills", name)
        assert [item.name for item in folder.iterdir()] == ["SKILL.md"]
        content = (folder / "SKILL.md").read_text(encoding="utf-8")
        assert "--agent-cli" in content
        assert "schemaVersion" in content


@pytest.mark.parametrize("branch", ["txt", "archive", "overview", "forms"])
def test_import_isolation_with_actual_evidence(tmp_path, branch):
    import sqlite3
    from contextlib import closing
    from datetime import date

    from services.agent_cli.sign_fixture import fixture
    from tests.test_agent_cli_forms import form_database

    if branch == "txt":
        source, _, _ = fixture(date(2026, 11, 24))
        write_txt(tmp_path / "input.txt", source.records)
        args = (*BASE, "--input-txt", "input.txt")
    elif branch == "archive":
        save(archive(tmp_path), configured_report())
        args = ("--data-root", str(tmp_path), *BASE)
    else:
        root = form_database(tmp_path, "tdc_sor", [([], {}, {})])
        if branch == "overview":
            with closing(sqlite3.connect(root / "data" / "vse_toolbox.db")) as db:
                db.executescript("""
                    CREATE TABLE project_status_phases(id,display_name,status,start_date,end_date,
                        overall_progress,planned_progress,updated_at);
                    INSERT INTO project_status_phases VALUES ('OTHER','演示','进行中',NULL,NULL,0,0,NULL);
                    CREATE TABLE project_status_milestones(id,phase_id,name,milestone_date,status,type,sort_order);
                    CREATE TABLE project_status_deliverables(id,phase_id,name,source,status,progress,planned_date,
                        actual_date,sort_order);
                """)
            inputs = ("project-overview", "show", "--phase", "OTHER")
        else:
            inputs = ("deliverable-forms", "query", "--form", "tdc_sor")
        args = ("--data-root", str(root), *inputs)
    run = subprocess.run(
        [sys.executable, "-B", "-c", AUDIT, str(ROOT / "webui.py"), *args],
        cwd=tmp_path, capture_output=True, timeout=20,
    )
    assert run.returncode == 0, (run.stdout.decode("utf-8"), run.stderr.decode(errors="replace"))
    assert not run.stderr and len(run.stdout.splitlines()) == 1
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((ROOT / "schemas" / "agent_cli_v1.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(json.loads(run.stdout), schema)
