"""Load only fixed sign-domain leaves and verify the installed archive producer."""

from __future__ import annotations

import hashlib
import importlib
import json
import re
import sys
from pathlib import Path

from .contract import Failure
from .paths import REPO, check_path, is_bundled, read_file

LEAVES = ("rules", "settings", "service", "importer", "mail", "excel_proxy")
SEEDS = ("roster.csv", "long_cycle.csv", "seed.json")
CORE_FILES = (
    "rules.py", "service.py", "scheduled.py", "mail.py", "seeds/roster.csv",
    "seeds/long_cycle.csv", "seeds/seed.json",
)
CONTRACT_FILES = (
    *(f"{name}.py" for name in LEAVES),
    "scheduled.py",
    "static/chart.js",
    "plugin.json",
    *(f"seeds/{seed}" for seed in SEEDS),
)


def leaf(name):
    if name not in LEAVES:
        raise ValueError("Unrecognized sign module")
    prefix = "_vse_agent_sign" if getattr(sys, "frozen", False) or is_bundled() else "plugins.sign_daily"
    return importlib.import_module(f"{prefix}.{name}")


def _version(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,8}\.\d{1,8}\.\d{1,8}", value):
        raise ValueError
    return tuple(int(part) for part in value.split("."))


def _metadata(path, maximum):
    return json.loads(read_file(path, maximum).decode("utf-8-sig"))


def _resolve_bundled_program_root(source) -> Path | None:
    install_root = source.install_root
    if install_root is not None:
        boot_file = install_root / "state" / "boot.json"
        if boot_file.exists() or boot_file.is_symlink():
            boot = _metadata(boot_file, 64 * 1024)
            app_info = boot.get("app")
            if not isinstance(app_info, dict):
                raise ValueError
            trial = app_info.get("trial")
            current = app_info.get("current")
            if trial is not None and trial != current:
                raise ValueError
            _version(current)
            candidate = install_root / "app" / current
            check_path(candidate, directory=True)
            return candidate
        app_dir = install_root / "app"
        if app_dir.exists() or app_dir.is_symlink():
            check_path(app_dir, directory=True)
            candidates = []
            for entry in sorted(app_dir.iterdir()):
                if not entry.is_dir():
                    continue
                try:
                    _version(entry.name)
                except ValueError:
                    continue
                if (entry / "MANIFEST.json").exists() or (entry / "plugins" / "sign_daily").is_dir():
                    candidates.append(entry)
            if len(candidates) != 1:
                raise ValueError
            check_path(candidates[0], directory=True)
            return candidates[0]
        if (install_root / "MANIFEST.json").exists() or (install_root / "MANIFEST.json").is_symlink():
            return install_root
        if (install_root / "plugins" / "sign_daily").is_dir():
            return install_root
        return None

    if (source.root / "MANIFEST.json").exists() or (source.root / "MANIFEST.json").is_symlink():
        return source.root
    if (source.root / "plugins" / "sign_daily").is_dir():
        return source.root
    return None


def _verify_core_hashes(actual_dir: Path, expected_sha256: dict) -> None:
    for key in CORE_FILES:
        digest = hashlib.sha256(read_file(actual_dir / key, 1024**2)).hexdigest()
        if digest != expected_sha256[key]:
            raise ValueError


def _verify_manifest(manifest: Path, expected_sha256: dict) -> None:
    entries = _metadata(manifest, 8 * 1024**2)["files"]
    deployment = {item["path"]: item["sha256"] for item in entries}
    if any(deployment.get(f"plugins/sign_daily/{key}") != expected_sha256[key] for key in CORE_FILES):
        raise ValueError


def check_archive_producer(source, *, match_host_manifest: bool = False) -> str:
    frozen = bool(getattr(sys, "frozen", False))
    bundled_pkg = is_bundled()
    updates = source.root / "data" / "plugin-updates"
    try:
        try:
            active = _metadata(updates / "active.json", 64 * 1024)
        except FileNotFoundError:
            active = {"plugins": {}}
        installed = active["plugins"].get("sign-daily")

        if frozen:
            program_root = Path(sys.executable).parent
            expected = _metadata(Path(sys._MEIPASS) / "_vse_agent_sign" / "contract.json", 64 * 1024)
        elif bundled_pkg:
            program_root = _resolve_bundled_program_root(source)
            expected = _metadata(REPO / "_vse_agent_sign" / "contract.json", 64 * 1024)
        else:
            program_root = REPO
            bundled = REPO / "plugins" / "sign_daily"
            expected = {
                "version": _metadata(bundled / "plugin.json", 64 * 1024)["version"],
                "sha256": {
                    key: hashlib.sha256(read_file(bundled / key, 1024**2)).hexdigest() for key in CORE_FILES
                },
            }

        deployed_bundled = (program_root / "plugins" / "sign_daily") if program_root is not None else None
        manifest = (program_root / "MANIFEST.json") if program_root is not None else None
        deployed_version = None
        if deployed_bundled is not None and (deployed_bundled / "plugin.json").exists():
            deployed_version = _metadata(deployed_bundled / "plugin.json", 64 * 1024)["version"]
        elif frozen:
            deployed_version = expected["version"]

        if installed is not None:
            active_version = installed["version"]
            installed_ver = _version(active_version)
            actual_dir = updates / "installed" / "sign-daily" / active_version
            # AI-pro follows host override selection. The external CLI retains
            # its hash check for legacy installations recorded without a manifest.
            if match_host_manifest:
                installed_manifest = actual_dir / "plugin.json"
                if installed_manifest.is_file():
                    manifest_version = _metadata(installed_manifest, 64 * 1024)["version"]
                    if manifest_version != active_version:
                        raise ValueError
                    installed_ver = _version(manifest_version)
                else:
                    installed_ver = None
            if installed_ver is not None and (deployed_version is None or installed_ver > _version(deployed_version)):
                _verify_core_hashes(actual_dir, expected["sha256"])
                return "verified"

        if frozen:
            if manifest is not None and (manifest.exists() or manifest.is_symlink()):
                _verify_manifest(manifest, expected["sha256"])
                _verify_core_hashes(deployed_bundled, expected["sha256"])
                return "verified"
            return "verified"

        if bundled_pkg:
            if program_root is None:
                if source.install_root is not None:
                    raise ValueError
                return "unverified_portable"
            if manifest is not None and (manifest.exists() or manifest.is_symlink()):
                _verify_manifest(manifest, expected["sha256"])
            if deployed_bundled is None or not deployed_bundled.is_dir():
                raise ValueError
            _verify_core_hashes(deployed_bundled, expected["sha256"])
            return "verified"

        return "source"
    except (OSError, ValueError, KeyError, TypeError, AttributeError, Failure, RecursionError):
        raise Failure("blocked", "sign_version_mismatch") from None
