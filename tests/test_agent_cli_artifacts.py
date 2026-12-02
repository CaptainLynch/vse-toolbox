import hashlib
import os
import re
import struct
import subprocess
import zlib
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
from xml.etree import ElementTree

import pytest

from tests.test_agent_cli_contract import invoke
from tests.test_agent_cli_sign_daily import BASE, archive, configured_report, save


def test_sign_bundle(tmp_path):
    args = (*BASE, "--fixture", "--charts", "--eml", "--out-dir")
    code, reply = invoke(tmp_path, *args, "bundle")
    assert code == 0, reply
    assert len(reply["artifacts"]) == 4
    for item in reply["artifacts"]:
        raw = (tmp_path / item["relativePath"]).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == item["sha256"]
        assert len(raw) == item["bytes"]
        if item["mime"] == "image/svg+xml":
            assert ElementTree.fromstring(raw).tag.endswith("}svg")
    message = BytesParser(policy=policy.default).parsebytes((tmp_path / "bundle" / "report.eml").read_bytes())
    assert message["X-Unsent"] == "1"
    assert message["To"] is None and message["Cc"] is None
    assert "合成演示" in message.get_body(("plain",)).get_content()
    html = message.get_body(("html",)).get_content()
    refs = set(re.findall(r'cid:(sd-[\w-]+)', html))
    images = {part["Content-ID"].strip("<>"): part.get_payload(decode=True)
              for part in message.walk() if part.get_content_type() == "image/png"}
    assert refs and refs == images.keys()
    for raw in images.values():
        assert_valid_png(raw)
    assert "编号" in html
    code, again = invoke(tmp_path, *args, "other")
    assert code == 0
    assert [x["sha256"] for x in again["artifacts"][:3]] == [x["sha256"] for x in reply["artifacts"][:3]]
    assert invoke(tmp_path, *args, "bundle")[1]["error"]["code"] == "output_exists"


@pytest.mark.parametrize("dated_parent", [
    "2026-11-25 VSE测试包冒烟验证", "2026-11-25-VSE测试包冒烟验证", "daily-20261202-01",
])
def test_sign_bundle_publishes_to_dated_output(tmp_path, dated_parent):
    target = f"成果/{dated_parent}/日报"
    parent = (tmp_path / target).parent
    parent.mkdir(parents=True)

    code, reply = invoke(tmp_path, *BASE, "--fixture", "--charts", "--eml", "--out-dir", target)

    assert code == 0, reply
    names = {"external.svg", "sections.svg", "approval.svg", "report.eml"}
    assert {item["relativePath"] for item in reply["artifacts"]} == {f"{target}/{name}" for name in names}
    assert {item.name for item in (tmp_path / target).iterdir()} == names
    assert {item.name for item in parent.iterdir()} == {"日报"}


@pytest.mark.parametrize("target", [
    "../other", "date/../other", "C:other", "a:stream", "CON.txt", "tail.", "tail ",
    r"\\server\root", "example@example.invalid", "daily-20260230-01", "13812345678",
])
def test_unsafe_output(tmp_path, target):
    code, reply = invoke(tmp_path, *BASE, "--fixture", "--charts", "--out-dir", target)
    assert code == 21
    assert reply["error"]["code"] == "unsafe_path"
    assert not list(tmp_path.iterdir())


def test_output_parent_must_exist(tmp_path):
    code, reply = invoke(tmp_path, *BASE, "--fixture", "--charts", "--out-dir", "missing/out")
    assert code == 21
    assert reply["error"]["code"] == "output_parent_unavailable"
    assert not list(tmp_path.iterdir())


def assert_valid_png(raw):
    assert raw.startswith(b"\x89PNG\r\n\x1a\n")
    position = 8
    chunks = {}
    while position < len(raw):
        length, kind = struct.unpack_from(">I4s", raw, position)
        payload = raw[position + 8:position + 8 + length]
        assert zlib.crc32(kind + payload) == struct.unpack_from(">I", raw, position + 8 + length)[0]
        chunks[kind] = payload
        position += 12 + length
    assert position == len(raw)
    assert list(chunks) == [b"IHDR", b"PLTE", b"IDAT", b"IEND"]
    width, height, depth, mode, *_ = struct.unpack(">IIBBBBB", chunks[b"IHDR"])
    assert width == 720 and width * height <= 2_000_000
    assert depth == 8 and mode == 3
    data = zlib.decompress(chunks[b"IDAT"])
    assert len(data) == (width + 1) * height
    assert all(item == 0 for item in data[::width + 1])


def test_svg_group_layout_escape_and_budget():
    from services.agent_cli.charts import _groups, layout, sign_svg
    from services.agent_cli.contract import Failure

    group = {
        "group": '<script onload="x">', "special": True, "personTimes": 31, "flows": 1, "people": 31,
        "bars": [{"label": "演示" * 7, "count": 1} for _ in range(31)],
    }
    model = layout(_groups([group]), ("#3370ff", "#abcdef"))
    assert len(model.bars) == 31
    assert len(model.captions) == 2 and "（续）" in model.captions[1][2]
    assert model.bars[0].y < model.bars[-1].y
    svg = sign_svg("测试", model)
    assert b"<script" not in svg and b"#abcdef" in svg
    assert ElementTree.fromstring(svg).tag.endswith("}svg")
    assert sign_svg("测试", model) == svg
    assert "本阶段无未签".encode() in sign_svg("测试", layout([], ("#3370ff", "#abcdef")))
    with pytest.raises(Failure, match="artifact_budget_exceeded") as err:
        layout(_groups([group] * 20), ("#3370ff", "#abcdef"))
    assert err.value.status == "blocked"


def test_junction_cannot_escape_workspace(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    linked = work / "linked"
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(linked), str(outside)], check=True, capture_output=True)
    else:
        linked.symlink_to(outside, target_is_directory=True)
    (outside / "test.txt").write_text("opaque", encoding="utf-8")
    assert invoke(work, *BASE, "--fixture", "--charts", "--out-dir", "linked/a")[1]["error"]["code"] == "unsafe_path"
    assert invoke(work, *BASE, "--input-txt", "linked/test.txt")[1]["error"]["code"] == "unsafe_path"
    assert [item.name for item in outside.iterdir()] == ["test.txt"]


def test_nonoverwriting_race_and_secondary_write_failure(tmp_path, monkeypatch):
    from services.agent_cli.artifacts import Output, prepare
    from services.agent_cli.contract import Failure

    out = Output(tmp_path / "out", "out")
    artifacts = {"external": b"one", "sections": b"two"}
    bundle = prepare({}, out, artifacts)
    fsync = os.fsync
    calls = 0

    def fail_second(fd):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("synthetic disk failure")
        fsync(fd)

    with monkeypatch.context() as context:
        context.setattr(os, "fsync", fail_second)
        with pytest.raises(Failure, match="publish_failed"):
            bundle.publish()
    assert not list(tmp_path.iterdir())

    def publish():
        try:
            bundle.publish()
        except Failure as error:
            return error.code
        return "ok"

    with ThreadPoolExecutor(2) as executor:
        assert sorted(executor.map(lambda _: publish(), range(2))) == ["ok", "output_exists"]
    assert sorted(item.name for item in out.path.iterdir()) == ["external.svg", "sections.svg"]


def test_empty_eml_and_projection_redaction(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    at = "2026-11-23T17:00:00Z"
    raw = configured_report()
    raw.update(snapshotAt=at, summaryLines=["SECRET1"], text="SECRET1", html="<script>SECRET1</script>")
    raw["scopeKey"] = '{"projects":["DEMO-A"],"departments":["C:\\\\SECRET2 home\\\\malicious"]}'
    raw["flows"][0]["applicant"] = "SECRET3@example.invalid"
    raw["flows"][0]["serial"] = "https://example.invalid/?token=SECRET4"
    raw["charts"] = {}
    save(archive(root), raw)
    code, reply = invoke(work, "--data-root", str(root), *BASE, "--charts", "--eml", "--out-dir", "out")
    assert code == 0, reply
    message = BytesParser(policy=policy.default).parsebytes((work / "out" / "report.eml").read_bytes())
    texts = [message.get_body((kind,)).get_content() for kind in ("plain", "html")]
    assert "cid:" not in texts[1]
    assert "2026-11-24 01:00" not in texts[1]  # Empty charts omit the chart time caption.
    assert all(f"SECRET{index}" not in "".join(texts) + str(reply) for index in range(1, 5))
    assert all(part.get_content_type() != "image/png" for part in message.walk())


def test_archive_eml_preserves_business_serials(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    raw = configured_report()
    serials = ("3D-20261201-001", "IBOM-20261119-01", "202612010001")
    raw["flows"] = [{**raw["flows"][0], "serial": serial} for serial in serials]
    save(archive(root), raw)

    code, reply = invoke(tmp_path, "--data-root", str(root), *BASE, "--eml", "--out-dir", "daily-20261202-01")

    assert code == 0, reply
    message = BytesParser(policy=policy.default).parsebytes((tmp_path / "daily-20261202-01/report.eml").read_bytes())
    html = message.get_body(("html",)).get_content()
    assert all(serial in html for serial in serials)
