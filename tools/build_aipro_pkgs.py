# -*- coding: utf-8 -*-
"""Build standalone embedded IDC AI Pro Skill and WorkPackage bundles from a single source."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Sequence

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from services.agent_cli.sign_modules import (  # noqa: E402
    CONTRACT_FILES as SIGN_CONTRACT_FILES,
    LEAVES as _SIGN_LEAF_NAMES,
)

DEFAULT_OUT = ROOT / "dist" / "aipro"
SIGN_LEAVES = tuple(f"{name}.py" for name in _SIGN_LEAF_NAMES)

CORE_MODULES = (
    "core/diagnostic_recording.py",
    "core/ewo_binding_v2.py",
    "core/form_registry.py",
    "core/form_snapshot_rows.py",
    "core/project_status_contracts.py",
    "core/redaction.py",
    "core/report_contracts.py",
    "core/report_cost_values.py",
    "core/runtime_paths.py",
    "core/section_rollup.py",
    "core/time_rules.py",
    "core/version.py",
)
CORE_DATA_FILES = (
    "core/report_headers.json",
    "schemas/agent_cli_v1.schema.json",
    "schemas/agent_cli_aipro_v1.schema.json",
)
SERVICE_MODULES = (
    "services/agent_cli/__init__.py",
    "services/agent_cli/__main__.py",
    "services/agent_cli/aipro.py",
    "services/agent_cli/artifacts.py",
    "services/agent_cli/charts.py",
    "services/agent_cli/contract.py",
    "services/agent_cli/db_read.py",
    "services/agent_cli/forms.py",
    "services/agent_cli/overview.py",
    "services/agent_cli/paths.py",
    "services/agent_cli/sign_daily.py",
    "services/agent_cli/sign_fixture.py",
    "services/agent_cli/sign_modules.py",
    "services/data_model_attribution.py",
    "services/data_model_vehicle_links.py",
    "services/data_model_watchlist.py",
    "services/deliverable_form_analysis/__init__.py",
    "services/deliverable_form_analysis/_impl.py",
    "services/deliverable_statistics.py",
    "services/form_search.py",
    "services/pagination_integrity.py",
    "services/project_status_analytics.py",
    "services/project_status_deliverable_analysis.py",
    "services/tdc_official_rows.py",
    "services/tdc_text_rows.py",
    "services/xlsx_preview.py",
)
PROTECTED_SOURCE_DIRS = (
    "core",
    "docs",
    "host",
    "memory",
    "plugins",
    "schemas",
    "services",
    "skills",
    "tests",
    "tools",
    "vse_boot",
    "web",
)

FORBIDDEN_FILENAMES = frozenset({
    "db_manager.py",
    "db_common.py",
    "credential_provider.py",
    "domain_identity.py",
    "aras_crawler.py",
    "tdc_crawler.py",
    "aras_auth.py",
    "tdc_auth.py",
    "excel_toolbox.py",
    "sign_daily_excel_reader.py",
})
FORBIDDEN_TOP_IMPORTS = (
    "flask",
    "pythoncom",
    "win32com",
    "xlwings",
    "web",
    "host",
    "core.db_manager",
    "core.db_common",
    "core.credential_provider",
    "core.domain_identity",
    "services.aras_crawler",
    "services.tdc_crawler",
    "services.aras_auth",
    "services.tdc_auth",
    "services.excel_toolbox",
    "services.sign_daily_excel_reader",
    "plugins.tir_report",
    "plugins.sign_daily.scheduled",
    "plugins.sign_daily.backend",
)
# importer.source_from_excel has an unreached lazy import for web proxy mode; all other imports must resolve.
ALLOWED_DEAD_LAZY_IMPORTS = {
    ("_vse_agent_sign/importer.py", "services.sign_daily_excel_reader"),
}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _copy_exact(src: Path, dst: Path) -> bytes:
    raw = src.read_bytes()
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(raw)
    if dst.read_bytes() != raw:
        raise RuntimeError(f"byte verification failed: {dst}")
    return raw


_SANITIZED_ROSTER_CSV = (
    "姓名,科室\n"
    "演示甲,车身科\n"
    "演示乙,车身科\n"
    "演示丁,车身科\n"
    "合成甲,车身科\n"
    "合成乙,车身科\n"
).encode("utf-8")

_SANITIZED_SEED_JSON = (json.dumps({
    "seedVersion": "sanitized-demo-1",
    "roster": {
        "source": "纯合成演示花名册（仅用于产品侧脱敏联调，不可用于生产科室归属统计）",
        "sourceRows": 5,
        "people": 5,
        "mergedSameName": 0,
        "corrections": [],
        "added": [],
        "departments": {"车身科": 5},
    },
    "longCycle": {
        "source": "通用长周期件品类规则（不含真实车型或人员）",
        "items": 43,
        "withExcludes": 4,
        "withSlash": 8,
    },
}, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

_SANITIZED_TEXT_REPLACEMENTS = (
    ("F610S", "DEMO-A"),
    ("F620S", "DEMO-A"),
    ("620S", "DEMO-A"),
    ("310S", "DEMO-A"),
    ("sgmw.com.cn", "example.invalid"),
)
_SANITIZED_FORBIDDEN_TOKENS = ("F610S", "F620S", "310S", "sgmw.com.cn")
_SANITIZED_SCRUB_FILES = frozenset({
    "core/project_status_contracts.py",
    "core/report_headers.json",
    "services/data_model_attribution.py",
    "services/deliverable_form_analysis/_impl.py",
})


def _scrub_sanitized_bytes(raw: bytes) -> bytes:
    text = raw.decode("utf-8")
    for old, new in _SANITIZED_TEXT_REPLACEMENTS:
        text = text.replace(old, new)
    return text.encode("utf-8")


def _stage_sign_package(source: Path, core_root: Path, *, sanitized: bool = False) -> None:
    pkg = core_root / "_vse_agent_sign"
    (pkg / "seeds").mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_bytes(b"")

    sha_map: dict[str, str] = {}
    for rel in SIGN_CONTRACT_FILES:
        src = source / rel
        if sanitized and rel == "seeds/roster.csv":
            raw = _SANITIZED_ROSTER_CSV
            (pkg / rel).write_bytes(raw)
        elif sanitized and rel == "seeds/seed.json":
            raw = _SANITIZED_SEED_JSON
            (pkg / rel).write_bytes(raw)
        else:
            raw = src.read_bytes()
            if rel in SIGN_LEAVES or rel.startswith("seeds/"):
                _copy_exact(src, pkg / rel)
        sha_map[rel] = _sha256_bytes(raw)

    version = json.loads((source / "plugin.json").read_text(encoding="utf-8"))["version"]
    contract_bytes = json.dumps({"version": version, "sha256": sha_map}, sort_keys=True).encode("utf-8")
    (pkg / "contract.json").write_bytes(contract_bytes)


def _stage_vse_core(vse_core_dir: Path, repo: Path = ROOT, *, sanitized: bool = False) -> None:
    if vse_core_dir.exists():
        shutil.rmtree(vse_core_dir)
    vse_core_dir.mkdir(parents=True, exist_ok=True)

    _stage_sign_package(repo / "plugins" / "sign_daily", vse_core_dir, sanitized=sanitized)

    (vse_core_dir / "core").mkdir(parents=True, exist_ok=True)
    (vse_core_dir / "core" / "__init__.py").write_bytes(
        b'"""Pure core package marker for embedded vse_core."""\n'
    )
    (vse_core_dir / "services").mkdir(parents=True, exist_ok=True)
    (vse_core_dir / "services" / "__init__.py").write_bytes(
        b'"""Pure services package marker for embedded vse_core."""\n'
    )

    for rel in (*CORE_MODULES, *CORE_DATA_FILES, *SERVICE_MODULES):
        dst = vse_core_dir / rel
        if sanitized and rel in _SANITIZED_SCRUB_FILES:
            raw = _scrub_sanitized_bytes((repo / rel).read_bytes())
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(raw)
        else:
            _copy_exact(repo / rel, dst)

    verify_vse_core_isolation(vse_core_dir)


def verify_sanitized_bundle(bundle_root: Path, repo: Path = ROOT) -> None:
    """Fail closed if any real roster record, personnel metadata, or real model/domain leaks into a sanitized bundle."""
    orig_seeds = repo / "plugins" / "sign_daily" / "seeds"
    real_roster_lines = [
        line.strip()
        for line in (orig_seeds / "roster.csv").read_text(encoding="utf-8-sig").splitlines()[1:]
        if line.strip()
    ]
    orig_seed_meta = json.loads((orig_seeds / "seed.json").read_text(encoding="utf-8-sig"))
    real_personnel = [
        *[str(name).strip() for name in (orig_seed_meta.get("roster") or {}).get("added") or [] if str(name).strip()],
        *[
            str(entry).split("：", 1)[0].strip()
            for entry in (orig_seed_meta.get("roster") or {}).get("corrections") or []
            if str(entry).strip()
        ],
    ]
    for path in sorted(bundle_root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(bundle_root).as_posix()
        if path.name == "roster.csv":
            if path.read_bytes() != _SANITIZED_ROSTER_CSV:
                raise RuntimeError(f"unsanitized roster.csv in bundle: {rel}")
        if path.name == "seed.json":
            if path.read_bytes() != _SANITIZED_SEED_JSON:
                raise RuntimeError(f"unsanitized seed.json in bundle: {rel}")
        if path.suffix.lower() not in (".py", ".json", ".md", ".mjs", ".csv", ".txt", ".ps1"):
            continue
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        for token in _SANITIZED_FORBIDDEN_TOKENS:
            if token in text:
                raise RuntimeError(f"forbidden real token {token!r} in sanitized bundle file: {rel}")
        for person in real_personnel:
            if person and person in text:
                raise RuntimeError(f"real seed personnel name leaked in sanitized bundle file: {rel}")
        for row_line in real_roster_lines[:50]:
            if row_line in text:
                raise RuntimeError(f"real roster record leaked in sanitized bundle file: {rel}")


def _is_type_checking(test: ast.expr) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _iter_import_refs(tree: ast.Module, pkg: str) -> Iterable[tuple[str, str | None, bool]]:
    """Yield (module_name, imported_symbol_or_None, inside_function)."""
    def walk_node(node: ast.AST, in_func: bool) -> Iterable[tuple[str, str | None, bool]]:
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, None, in_func
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level > 0:
                anc = pkg.split(".")[: len(pkg.split(".")) - node.level + 1]
                full = ".".join(anc + ([base] if base else []))
            else:
                full = base
            yield full, None, in_func
            for alias in node.names:
                if full and alias.name != "*":
                    yield full, alias.name, in_func
        else:
            children = node.orelse if isinstance(node, ast.If) and _is_type_checking(node.test) else ast.iter_child_nodes(node)
            next_func = in_func or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            for child in children:
                yield from walk_node(child, next_func)

    yield from walk_node(tree, False)


def _is_forbidden(mod: str) -> bool:
    return any(mod == item or mod.startswith(item + ".") for item in FORBIDDEN_TOP_IMPORTS)


def _top_level_symbols(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8-sig"), filename=str(py_file))
    names: set[str] = set()
    compound = (ast.Module, ast.If, ast.Try, getattr(ast, "TryStar", ast.Try))

    def assigned(target: ast.expr) -> None:
        if isinstance(target, ast.Name):
            names.add(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                assigned(element)
        elif isinstance(target, ast.Starred):
            assigned(target.value)

    def visit(node: ast.AST) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                assigned(target)
        elif isinstance(node, ast.AnnAssign):
            assigned(node.target)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                names.add(alias.asname or alias.name.split(".")[0])
        elif isinstance(node, compound):
            children = node.orelse if isinstance(node, ast.If) and _is_type_checking(node.test) else ast.iter_child_nodes(node)
            for child in children:
                visit(child)

    visit(tree)
    return names


def verify_vse_core_isolation(vse_core_dir: Path) -> None:
    """Fail closed if any forbidden file, forbidden import, or missing internal module enters vse_core."""
    for path in vse_core_dir.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(vse_core_dir).as_posix()
        if path.name in FORBIDDEN_FILENAMES:
            raise RuntimeError(f"forbidden file in vse_core: {rel}")
        if rel.startswith(("web/", "host/")):
            raise RuntimeError(f"forbidden directory in vse_core: {rel}")

    symbol_cache: dict[Path, set[str]] = {}

    def defines(module_path: Path, sym: str) -> bool:
        if module_path not in symbol_cache:
            symbol_cache[module_path] = _top_level_symbols(module_path)
        return sym in symbol_cache[module_path]

    for py_file in sorted(vse_core_dir.rglob("*.py")):
        rel = py_file.relative_to(vse_core_dir).as_posix()
        mod_path = rel[:-3].replace("/", ".")
        pkg = mod_path[:-9] if mod_path.endswith(".__init__") else mod_path.rsplit(".", 1)[0]
        tree = ast.parse(py_file.read_text(encoding="utf-8-sig"), filename=rel)
        for mod, sym, in_func in _iter_import_refs(tree, pkg):
            full_ref = f"{mod}.{sym}" if sym else mod
            if ((rel, mod) in ALLOWED_DEAD_LAZY_IMPORTS or (rel, full_ref) in ALLOWED_DEAD_LAZY_IMPORTS) and in_func:
                continue
            if _is_forbidden(mod) or _is_forbidden(full_ref):
                raise RuntimeError(f"forbidden import {full_ref!r} in {rel}")

            root_ns = mod.split(".")[0]
            if root_ns not in ("core", "services", "_vse_agent_sign", "plugins"):
                continue
            if root_ns == "plugins":
                raise RuntimeError(f"forbidden plugins import {full_ref!r} in {rel}")

            parts = mod.split(".")
            mod_file = vse_core_dir.joinpath(*parts).with_suffix(".py")
            mod_init = vse_core_dir.joinpath(*parts, "__init__.py")
            if not (mod_file.is_file() or mod_init.is_file()):
                raise RuntimeError(f"unresolved internal module {mod!r} in {rel}")

            if sym is None:
                continue
            if mod_file.is_file():
                found = defines(mod_file, sym)
            else:
                sub_file = vse_core_dir.joinpath(*parts, sym).with_suffix(".py")
                sub_pkg = vse_core_dir.joinpath(*parts, sym, "__init__.py")
                found = sub_file.is_file() or sub_pkg.is_file() or defines(mod_init, sym)
            if not found:
                raise RuntimeError(f"unresolved internal import {full_ref!r} in {rel}")


def _write_bundle_manifest(bundle_dir: Path, bundle_id: str, version: str) -> None:
    files = []
    for path in sorted(bundle_dir.rglob("*")):
        if not path.is_file() or path.name == "BUNDLE_MANIFEST.json":
            continue
        raw = path.read_bytes()
        files.append({
            "path": path.relative_to(bundle_dir).as_posix(),
            "bytes": len(raw),
            "sha256": _sha256_bytes(raw),
        })
    manifest = {
        "bundleId": bundle_id,
        "version": version,
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "files": files,
    }
    (bundle_dir / "BUNDLE_MANIFEST.json").write_bytes(
        json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    )


def _write_sha256sums(out_dir: Path) -> None:
    lines = []
    for path in sorted(out_dir.rglob("*")):
        if not path.is_file() or path.name == "SHA256SUMS.txt":
            continue
        rel = path.relative_to(out_dir).as_posix()
        digest = _sha256_bytes(path.read_bytes())
        lines.append(f"{digest}  {rel}")
    (out_dir / "SHA256SUMS.txt").write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def _validate_out_dir(out_dir: Path, repo: Path) -> None:
    resolved_out = out_dir.resolve()
    resolved_repo = repo.resolve()
    if resolved_out.parent == resolved_out:
        raise ValueError(f"refusing to build into filesystem root: {resolved_out}")
    if resolved_out == resolved_repo or resolved_repo.is_relative_to(resolved_out):
        raise ValueError(f"out_dir overlaps repository root: {resolved_out}")
    for name in PROTECTED_SOURCE_DIRS:
        src = (resolved_repo / name).resolve()
        if resolved_out == src or resolved_out.is_relative_to(src) or src.is_relative_to(resolved_out):
            raise ValueError(f"out_dir overlaps protected source tree {name!r}: {resolved_out}")


def _check_output_path(path: Path, *, directory: bool = True) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not expected_type(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(f"unsafe bundle output path: {path}")


def _check_output_parents(path: Path) -> None:
    for parent in (*reversed(path.parents), path):
        _check_output_path(parent)


def _swap_batch(items: Sequence[tuple[Path, Path]], backup_parent: Path) -> None:
    for staged, final in items:
        _check_output_parents(final.parent)
        _check_output_path(final, directory=staged.is_dir())
    backup_root = Path(tempfile.mkdtemp(prefix=".aipro-backup-", dir=backup_parent))
    changed: list[tuple[Path, Path | None, bool]] = []
    try:
        for index, (staged, final) in enumerate(items):
            backup = None
            if final.exists():
                backup = backup_root / str(index)
                os.replace(final, backup)
            changed.append((final, backup, False))
            os.replace(staged, final)
            changed[-1] = (final, backup, True)
    except BaseException:
        rollback_error = None
        for final, backup, published in reversed(changed):
            try:
                if published:
                    os.replace(final, backup_root / f"discard-{final.name}")
                if backup is not None:
                    os.replace(backup, final)
            except OSError as exc:
                rollback_error = rollback_error or exc
        if rollback_error is not None:
            raise RuntimeError(f"bundle rollback incomplete, backups preserved in {backup_root}") from rollback_error
        shutil.rmtree(backup_root)
        raise
    shutil.rmtree(backup_root)


def build_all(out_dir: Path = DEFAULT_OUT, repo: Path = ROOT, *, sanitized: bool = False) -> Path:
    repo = Path(repo).resolve()
    out_dir = Path(os.path.abspath(out_dir))
    _check_output_parents(out_dir)
    _validate_out_dir(out_dir, repo)
    out_dir.parent.mkdir(parents=True, exist_ok=True)

    staging_root = Path(tempfile.mkdtemp(prefix=".aipro-build-", dir=out_dir.parent))
    try:
        skills_stage = staging_root / "skills"
        wps_stage = staging_root / "workpackages"

        skill_specs = (
            ("vse-sign-daily", repo / "skills" / "vse-sign-daily" / "SKILL.md", "0.2.0"),
            ("vse-project-deliverables", repo / "skills" / "vse-deliverables" / "SKILL.md", "0.2.0"),
        )
        for skill_name, skill_md, version in skill_specs:
            target = skills_stage / skill_name
            if sanitized:
                target.mkdir(parents=True, exist_ok=True)
                (target / "SKILL.md").write_bytes(_scrub_sanitized_bytes(skill_md.read_bytes()))
            else:
                _copy_exact(skill_md, target / "SKILL.md")
            _copy_exact(repo / "tools" / "aipro" / "vse_runtime.mjs", target / "scripts" / "vse_runtime.mjs")
            _copy_exact(repo / "tools" / "aipro" / "vse_run.mjs", target / "scripts" / "vse_run.mjs")
            _stage_vse_core(target / "scripts" / "vse_core", repo=repo, sanitized=sanitized)
            _write_bundle_manifest(target, skill_name, version)

        wp_src = repo / "tools" / "aipro" / "workpackages" / "vse-sign-daily-digest"
        wp_target = wps_stage / "vse-sign-daily-digest"
        for item in sorted(wp_src.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(wp_src)
            if "__pycache__" in rel.parts or rel.parts[0].startswith(".selftest"):
                continue
            if sanitized and item.suffix.lower() in (".json", ".md"):
                dst = wp_target / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(_scrub_sanitized_bytes(item.read_bytes()))
            else:
                _copy_exact(item, wp_target / rel)
        _copy_exact(repo / "tools" / "aipro" / "vse_runtime.mjs", wp_target / "scripts" / "vse_runtime.mjs")
        _stage_vse_core(wp_target / "scripts" / "vse_core", repo=repo, sanitized=sanitized)
        wp_meta = json.loads((wp_src / "workpackage.json").read_text(encoding="utf-8"))
        _write_bundle_manifest(wp_target, wp_meta["id"], wp_meta["version"])

        if sanitized:
            verify_sanitized_bundle(staging_root, repo=repo)

        _write_sha256sums(staging_root)

        # Stage and validate the complete bundle before replacing any managed output.
        for parent in (out_dir / "skills", out_dir / "workpackages"):
            _check_output_parents(parent)
            parent.mkdir(parents=True, exist_ok=True)
        items = [
            (skills_stage / skill_name, out_dir / "skills" / skill_name)
            for skill_name, _, _ in skill_specs
        ]
        items.extend([
            (wp_target, out_dir / "workpackages" / "vse-sign-daily-digest"),
            (staging_root / "SHA256SUMS.txt", out_dir / "SHA256SUMS.txt"),
        ])
        _swap_batch(items, out_dir.parent)
        return out_dir
    finally:
        if staging_root.exists():
            shutil.rmtree(staging_root, ignore_errors=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT), help="Output directory (default: dist/aipro)")
    parser.add_argument(
        "--sanitized",
        action="store_true",
        help="Build a partner-handoff sanitized bundle replacing real roster seeds and real model literals",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    built = build_all(Path(args.out_dir), sanitized=args.sanitized)
    mode = "sanitized partner" if args.sanitized else "internal production"
    print(f"Built AI Pro {mode} packages at: {built}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
