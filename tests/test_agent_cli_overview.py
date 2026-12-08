import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from tests.test_agent_cli_contract import invoke


def test_freshness_boundary():
    from services.project_status_analytics import sync_freshness

    at = datetime(2026, 11, 24, tzinfo=timezone.utc)
    assert sync_freshness("2026-11-23T00:00:00Z", at) == "fresh"
    assert sync_freshness("2026-11-22T23:59:59Z", at) == "stale"
    assert sync_freshness(None, at) == "unknown"


def test_phase_id_is_exact_and_no_binding_write(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    path = data / "vse_toolbox.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE project_status_phases(id,display_name,status,start_date,end_date,
                overall_progress,planned_progress,updated_at);
            INSERT INTO project_status_phases VALUES
                ('VPI-T2','A','进行中','2026-11-24','2026-12-24',1,2,'2026-11-23T17:01:00Z'),
                ('B','B','进行中','2026-11-24','2026-12-24',35,42,'2026-11-23T17:01:00Z');
            CREATE TABLE project_status_milestones(id,phase_id,name,milestone_date,status,type,sort_order);
            INSERT INTO project_status_milestones VALUES(1,'B','待排期',NULL,'未开始','planned',0);
            CREATE TABLE project_status_deliverables(id,phase_id,name,source,status,progress,planned_date,actual_date,sort_order);
            INSERT INTO project_status_deliverables VALUES('VPI-T2-D1','VPI-T2','A1','','已完成',100,NULL,NULL,0),
                ('B-D1','B','B1','人工','进行中',32,'2026-12-01',NULL,0);
        """)
    code, reply = invoke(work, "--data-root", str(tmp_path), "project-overview", "show", "--phase", "B",
                         "--as-of", "2026-11-23T17:00:00Z")
    assert code == 0, reply
    data = reply["data"]
    assert data["phase"]["overallProgress"] == 35
    assert data["milestones"][0]["date"] is None
    assert [(item["id"], item["effectiveProgress"], item["freshness"]) for item in data["deliverables"]] == [
        ("B-D1", 32, "unknown"),
    ]
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='project_status_update_bindings'").fetchone()
