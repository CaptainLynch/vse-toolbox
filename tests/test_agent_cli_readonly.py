import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from tests.test_agent_cli_contract import invoke


def test_wal_snapshot_and_authorizer(tmp_path):
    from services.agent_cli.db_read import ReadSession, read_snapshot
    from services.agent_cli.paths import DataSource

    path = tmp_path / "空 格 #%.db"
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE app_settings(setting_key, value_json)")
        writer.execute("INSERT INTO app_settings VALUES ('demo', '1')")
        writer.commit()
        source = DataSource(tmp_path, path)

        def read(tx):
            assert isinstance(tx, ReadSession)
            before = tx.select("app_settings", ("value_json",))
            writer.execute("UPDATE app_settings SET value_json='2'")
            writer.commit()
            after = tx.select("app_settings", ("value_json",))
            assert before == after
            return before[0]["value_json"]

        assert read_snapshot(source, ("app_settings",), read) == "1"
        assert read_snapshot(source, ("app_settings",), read) == "2"

        writer.execute("UPDATE app_settings SET value_json='uncommitted'")
        assert read_snapshot(source, ("app_settings",), lambda tx: tx.select("app_settings", ("value_json",))) == [
            {"value_json": "2"}
        ]
        writer.rollback()


@pytest.mark.parametrize("sql", [
    "UPDATE app_settings SET value_json=2", "CREATE TABLE arbitrary(a)", "COMMIT",
    "PRAGMA table_info(app_settings)", "SELECT * FROM pragma_table_info('app_settings')",
    "ATTACH ':memory:' AS attached", "CREATE TEMP TABLE nope(a)", "SELECT random()",
    "SELECT load_extension('nope')",
])
def test_authorizer_deny(sql):
    from services.agent_cli.db_read import authorizer

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE TABLE app_settings(setting_key, value_json)")
        conn.execute("BEGIN")
        conn.set_authorizer(authorizer(("app_settings",)))
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute(sql)
        conn.execute("ROLLBACK")


def test_schema_mismatch_and_no_database_creation(tmp_path):
    opts = ("--data-root", str(tmp_path), "deliverable-forms", "list")
    assert invoke(tmp_path, *opts)[1]["error"]["code"] == "db_missing"
    assert not list(tmp_path.iterdir())
    data = tmp_path / "data"
    data.mkdir()
    path = data / "vse_toolbox.db"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE deliverable_form_snapshots(id, snapshot_at, form_key)")
    code, reply = invoke(tmp_path, *opts)
    assert code == 20 and reply["error"] == {"code": "schema_missing", "retryable": False}


def _phase_db(root, name):
    directory = root / "data"
    directory.mkdir(parents=True)
    with closing(sqlite3.connect(directory / "vse_toolbox.db")) as db:
        db.execute("CREATE TABLE project_status_phases(id,display_name,start_date,end_date,updated_at)")
        db.execute("INSERT INTO project_status_phases VALUES ('SAME',?,NULL,NULL,NULL)", (name,))
        db.commit()


def test_deployment_selection_is_exact(tmp_path, monkeypatch):
    import json
    import sys

    from services.agent_cli.contract import Root
    from services.agent_cli.overview import PHASES, _list
    from services.agent_cli.db_read import read_snapshot
    from services.agent_cli.paths import resolve_data_source

    root = tmp_path / "安装 # 计划"
    _phase_db(root, "主项目")
    _phase_db(root / "projects" / "p1", "另一个项目")
    state = root / "state"
    state.mkdir()
    registry = state / "projects.json"
    payload = {"active": "main", "projects": [{"id": "main", "name": "主项目"}, {"id": "p1", "name": "另一个项目"}]}
    registry.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.delenv("VSE_DATA_ROOT", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(root / "app" / "1" / "VSE-WebUI.exe"))

    selection = resolve_data_source(Root(None, "p1"))
    payload["active"] = "p1"
    registry.write_text(json.dumps(payload), encoding="utf-8")
    assert selection.project_id == "p1"
    assert read_snapshot(selection, (PHASES,), _list)[0]["display_name"] == "另一个项目"
    explicit = resolve_data_source(Root(str(root), None))
    assert read_snapshot(explicit, (PHASES,), _list)[0]["display_name"] == "主项目"
    assert Path(selection.database).is_relative_to(root / "projects" / "p1")


def test_portable_ambiguous_roots(tmp_path, monkeypatch):
    import sys

    from services.agent_cli.contract import Failure, Root
    from services.agent_cli.paths import resolve_data_source

    local = tmp_path / "local"
    portable = tmp_path / "portable"
    _phase_db(local / "VSE-Toolbox", "local")
    _phase_db(portable, "portable")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.delenv("VSE_DATA_ROOT", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(portable / "VSE-WebUI.exe"))
    with pytest.raises(Failure, match="ambiguous_root"):
        resolve_data_source(Root(None, None))
    with pytest.raises(Failure, match="db_missing"):
        resolve_data_source(Root(str(tmp_path / "missing"), None))


def test_cold_wal_uses_sqlite_coordination(tmp_path):
    from services.agent_cli.db_read import read_snapshot
    from services.agent_cli.paths import DataSource

    path = tmp_path / "cold.db"
    script = """
import os, sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute('PRAGMA journal_mode=WAL')
conn.execute('PRAGMA wal_autocheckpoint=0')
conn.execute('CREATE TABLE app_settings(setting_key,value_json)')
conn.execute("INSERT INTO app_settings VALUES ('key','committed')")
conn.commit()
os._exit(0)
"""
    subprocess.run([sys.executable, "-B", "-c", script, str(path)], check=True, timeout=10)
    assert path.with_name("cold.db-wal").stat().st_size > 0
    path.with_name("cold.db-shm").unlink(missing_ok=True)
    before = path.read_bytes()
    assert read_snapshot(
        DataSource(tmp_path, path), ("app_settings",), lambda tx: tx.select("app_settings", ("value_json",)),
    ) == [{"value_json": "committed"}]
    assert path.read_bytes() == before


def test_exclusive_rollback_journal_is_retryable(tmp_path):
    from services.agent_cli.contract import Failure
    from services.agent_cli.db_read import read_snapshot
    from services.agent_cli.paths import DataSource

    path = tmp_path / "exclusive.db"
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("CREATE TABLE app_settings(setting_key,value_json)")
        writer.execute("BEGIN EXCLUSIVE")
        with pytest.raises(Failure, match="busy") as error:
            read_snapshot(DataSource(tmp_path, path), ("app_settings",), lambda tx: tx.select("app_settings", ("value_json",)))
        assert error.value.retryable
        writer.rollback()
