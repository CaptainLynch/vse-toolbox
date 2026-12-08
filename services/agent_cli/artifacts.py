"""Validate and publish complete bundles into the trusted workspace."""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .contract import BUDGETS, Failure, invalid, output_segment_safe
from .paths import REPO, check_local, check_path, hold_directories, installation_root, is_bundled, relative_parts, workspace

FILES = {
    "external": "external.svg", "sections": "sections.svg", "approval": "approval.svg",
    "risk": "risk.svg", "section": "section.svg", "ncr-cost": "ncr-cost.svg", "report": "report.eml",
}


@dataclass(frozen=True)
class Output:
    path: Path
    relative: str


def validate_output(value, root):
    parts = relative_parts(value)
    if any(not output_segment_safe(part) for part in parts):
        raise invalid("unsafe_path")
    try:
        cwd = workspace()
        path = cwd.joinpath(*parts)
        if path.is_relative_to(REPO):
            if is_bundled() or path.relative_to(REPO).parts[0] != "agent-output":
                raise invalid("unsafe_path")
        if any(part.casefold() in ("skills", ".agents", ".codex") for part in path.parts[:-1]):
            raise invalid("unsafe_path")
        if parts[-1].casefold() in ("skills", ".agents", ".codex"):
            raise invalid("unsafe_path")
        protected = []
        data_root = root.data_root or os.environ.get("VSE_DATA_ROOT")
        if data_root:
            protected.append(check_local(Path(data_root)))
        if getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).parent
            protected.extend((exe_dir, installation_root(exe_dir) or exe_dir))
        if any(path.is_relative_to(base) for base in protected):
            raise invalid("unsafe_path")
        check_path(path.parent, directory=True)
        if os.path.lexists(path):
            raise invalid("output_exists")
    except OSError:
        raise invalid("output_parent_unavailable") from None
    return Output(path, "/".join(parts))


def protect_data_root(target, source):
    if target.path.is_relative_to(source.root):
        if source.root != REPO or target.path.relative_to(REPO).parts[0] != "agent-output":
            raise invalid("unsafe_path")
    if is_bundled() and source.install_root is not None and target.path.is_relative_to(source.install_root):
        raise invalid("unsafe_path")


def _rename(staging_dir, out_dir):
    if os.name == "nt":
        os.rename(staging_dir, out_dir)
        return
    # Linux and macOS rename() can replace an existing empty directory.
    # Use the platform's exclusive rename operation for source runs there.
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(staging_dir), os.fsencode(out_dir)
    if sys.platform.startswith("linux"):
        code = libc.renameat2(-100, src, -100, dst, 1)
    elif sys.platform == "darwin":
        code = libc.renamex_np(src, dst, 4)
    else:
        raise OSError(errno.ENOSYS, "Exclusive rename is unavailable")
    if code != 0:
        value = ctypes.get_errno()
        raise OSError(value, os.strerror(value))


@dataclass
class Bundle:
    target: Output
    files: dict[str, bytes]
    manifest: list[dict]
    groups: tuple | None = None

    def publish(self):
        out_dir = self.target.path
        staging_dir = None
        identity = None
        try:
            with hold_directories(out_dir.parent):
                if os.path.lexists(out_dir):
                    raise invalid("output_exists")
                try:
                    staging_dir = Path(tempfile.mkdtemp(prefix=".vse-agent-", dir=out_dir.parent))
                    identity = check_path(staging_dir, directory=True)
                    for item in self.manifest:
                        path = staging_dir / FILES[item["kind"]]
                        with path.open("xb") as stream:
                            stream.write(self.files[item["kind"]])
                            stream.flush()
                            os.fsync(stream.fileno())
                        with path.open("rb") as stream:
                            if path.stat().st_size != item["bytes"] or hashlib.file_digest(stream, "sha256").hexdigest() != item["sha256"]:
                                raise OSError("Artifact verification failed")
                    if not os.path.samestat(identity, check_path(staging_dir, directory=True)):
                        raise invalid("unsafe_path")
                    try:
                        _rename(staging_dir, out_dir)
                    except FileExistsError:
                        raise invalid("output_exists") from None
                    staging_dir = None
                finally:
                    if staging_dir is not None and identity is not None:
                        try:
                            if os.path.samestat(identity, check_path(staging_dir, directory=True)):
                                shutil.rmtree(staging_dir)
                        except (OSError, Failure):
                            pass
        except OSError as exc:
            if exc.errno in (errno.EEXIST, errno.ENOTEMPTY) or os.path.lexists(out_dir):
                raise invalid("output_exists") from None
            raise Failure("internal_error", "publish_failed") from None


def prepare(reply, target, files):
    manifest = []
    total = 0
    for kind, raw in files.items():
        is_mail = kind == "report"
        cap = BUDGETS["emlBytes" if is_mail else "chartBytes"]
        total += len(raw)
        if len(raw) > cap or total > BUDGETS["artifactBytes"]:
            raise Failure("blocked", "artifact_budget_exceeded")
        manifest.append({
            "kind": kind, "relativePath": f"{target.relative}/{FILES[kind]}",
            "mime": "message/rfc822" if is_mail else "image/svg+xml",
            "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(),
        })
    reply["artifacts"] = manifest
    return Bundle(target, dict(files), manifest)
