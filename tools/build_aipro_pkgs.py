# -*- coding: utf-8 -*-
"""Build standalone embedded IDC AI Pro Skill and WorkPackage bundles from a single source."""

from __future__ import annotations

import argparse
import ast
import codecs
import csv
import hashlib
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import zipfile
from datetime import date, datetime, timezone
from html import unescape
from pathlib import Path
from typing import Iterable, Sequence
from xml.etree import ElementTree
from xml.sax.saxutils import escape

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
    "schemas/agent_cli_aipro_v2.schema.json",
)
SERVICE_MODULES = (
    "services/agent_cli/__init__.py",
    "services/agent_cli/__main__.py",
    "services/agent_cli/aipro.py",
    "services/agent_cli/aipro_dual.py",
    "services/agent_cli/aipro_settings.py",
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
_SANITIZED_FORBIDDEN_TOKENS = ("F610S", "F620S", "620S", "310S", "sgmw.com.cn")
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


def _decode_scan_text(raw: bytes) -> str:
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace")


def _verify_no_runtime_state(root: Path, files: Sequence[Path]) -> None:
    for path in files:
        *parents, name = (part.casefold() for part in path.relative_to(root).parts)
        if name in {"settings.json", "confirmed.json"} or {"decisions", "backups"}.intersection(parents):
            raise RuntimeError("sanitized bundle check failed (forbidden_runtime_state): package member redacted")


def _scan_text_for_leaks(
    text: str,
    rel: str,
    real_personnel: Sequence[str],
    real_roster_lines: Sequence[str],
    real_roster_names: Sequence[str] = (),
) -> None:
    folded = text.casefold()
    if any(token.casefold() in folded for token in _SANITIZED_FORBIDDEN_TOKENS):
        raise RuntimeError(f"sanitized bundle check failed (forbidden_token): {rel}")
    for person in real_personnel:
        if person and person in text:
            raise RuntimeError(f"sanitized bundle check failed (seed_personnel): {rel}")
    for row_line in real_roster_lines:
        if row_line in text:
            raise RuntimeError(f"sanitized bundle check failed (roster_record): {rel}")
    for name in real_roster_names:
        if name and name in text:
            raise RuntimeError(f"sanitized bundle check failed (roster_name): {rel}")


def verify_sanitized_bundle(bundle_root: Path, repo: Path = ROOT) -> None:
    """Fail closed if any real roster record, personnel metadata, or real model/domain leaks into a sanitized bundle."""
    files = sorted(path for path in bundle_root.rglob("*") if path.is_file())
    _verify_no_runtime_state(bundle_root, files)
    orig_seeds = repo / "plugins" / "sign_daily" / "seeds"
    real_roster_lines = [
        line.strip()
        for line in (orig_seeds / "roster.csv").read_text(encoding="utf-8-sig").splitlines()[1:]
        if line.strip()
    ]
    real_roster_names = [
        line.split(",", 1)[0].strip()
        for line in real_roster_lines
        if line.split(",", 1)[0].strip()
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
    text_suffixes = {".py", ".json", ".md", ".mjs", ".csv", ".txt", ".ps1", ".xml", ".svg", ".bat"}
    for path in files:
        rel = path.relative_to(bundle_root).as_posix()
        _scan_text_for_leaks(rel, "package member redacted", real_personnel, real_roster_lines, real_roster_names)
        raw = path.read_bytes()
        if path.name == "roster.csv":
            if raw != _SANITIZED_ROSTER_CSV:
                raise RuntimeError(f"sanitized bundle check failed (unsanitized_roster): {rel}")
        if path.name == "seed.json":
            if raw != _SANITIZED_SEED_JSON:
                raise RuntimeError(f"sanitized bundle check failed (unsanitized_seed_meta): {rel}")
        suffix = path.suffix.lower()
        if suffix == ".xlsx":
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                    for member in sorted(zf.namelist()):
                        _scan_text_for_leaks(
                            member, f"{rel}!member redacted", real_personnel, real_roster_lines, real_roster_names,
                        )
                        if not member.lower().endswith(".xml"):
                            continue
                        xml_text = _decode_scan_text(zf.read(member))
                        location = f"{rel}!{member}"
                        _scan_text_for_leaks(
                            unescape(xml_text), location, real_personnel, real_roster_lines, real_roster_names,
                        )
                        for element in ElementTree.fromstring(xml_text).iter():
                            if element.tag.rsplit("}", 1)[-1] in {"si", "is"}:
                                _scan_text_for_leaks(
                                    "".join(element.itertext()), location, real_personnel,
                                    real_roster_lines, real_roster_names,
                                )
            except (zipfile.BadZipFile, ElementTree.ParseError):
                raise RuntimeError(f"sanitized bundle check failed (unreadable_xlsx): {rel}") from None
            continue
        is_sample = path.relative_to(bundle_root).parts[0].casefold() == "samples"
        if suffix not in text_suffixes and not is_sample:
            continue
        text = _decode_scan_text(raw)
        _scan_text_for_leaks(text, rel, real_personnel, real_roster_lines, real_roster_names)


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


def _col_letters(index: int) -> str:
    out = ""
    n = index + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def _write_plain_xlsx(path: Path, headers: Sequence[str], records: Sequence[dict]) -> None:
    rows = [list(headers)] + [[record.get(col, "") for col in headers] for record in records]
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
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/></Relationships>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/></Relationships>'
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
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in (
            ("[Content_Types].xml", content_types),
            ("_rels/.rels", root_rels),
            ("xl/workbook.xml", workbook),
            ("xl/_rels/workbook.xml.rels", wb_rels),
            ("xl/worksheets/sheet1.xml", sheet),
        ):
            info = zipfile.ZipInfo(name, date_time=(2026, 12, 2, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, data.encode("utf-8"))
    path.write_bytes(buf.getvalue())


def _write_utf16_txt(path: Path, headers: Sequence[str], records: Sequence[dict]) -> None:
    out = io.StringIO(newline="")
    writer = csv.writer(out, delimiter="\t")
    writer.writerow(headers)
    writer.writerows([record.get(col, "") for col in headers] for record in records)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out.getvalue().encode("utf-16"))


def _generate_synthetic_samples(samples_dir: Path, repo: Path) -> None:
    """Deterministically generate pure synthetic DEMO samples (zero real business data)."""
    from services.agent_cli.sign_fixture import fixture
    from services.tdc_official_rows import official_contract_headers, variant_file_headers

    samples_dir.mkdir(parents=True, exist_ok=True)
    tdc_headers = official_contract_headers("data_model")
    ibom_headers = variant_file_headers("data_model", "ibom")

    # 1) TDC UTF-16 TXT & matching plain XLSX (DEMO-A, 2026-11-24).
    source, _, _ = fixture(date(2026, 11, 24))
    _write_utf16_txt(samples_dir / "demo_sign_report_utf16.txt", tdc_headers, source.records)
    _write_plain_xlsx(samples_dir / "demo_sign_report_plain.xlsx", tdc_headers, source.records)

    # 2) r6 independent synthetic iBOM anchor: 5 upstream distinct serials, 4 active flows, totalRate=75.0%.
    ibom_anchor_rows = [
        {
            "序号": idx, "流水单号": f"DEMO-{idx}", "零件号": f"P-{idx}", "项目/车型": "DEMO-A",
            "状态": st, "申请日期": "2026-11-24", "造型": "合成甲",
            "车身": "合成甲" if st == "已发布" else "合成甲(未签)",
            "加签人员": "合成乙", "待审批人员": "合成甲" if st == "审批中" else "",
            "应签人数": 99, "已签人数": 0,
        }
        for idx, st in enumerate(("草稿", "退回", "审批中", "已发布", "取消"), 1)
    ]
    _write_plain_xlsx(samples_dir / "demo_sign_report_ibom_plain.xlsx", ibom_headers, ibom_anchor_rows)

    # 3) r7 realistic-shape synthetic iBOM D1 / D2 / wrong-project baseline samples.
    real_proj = "DEMO/A [CKD], 总成"
    d1_rows = [
        {
            "序号": 1, "流水单号": "3D-20261201-001", "零件号": "2450123456", "零件名称": "普通支架",
            "项目/车型": real_proj, "状态": "审批中", "申请日期": "2026-11-23",
            "造型": "演示甲01(未签)", "待审批人员": "演示甲01", "应签人数": 1, "已签人数": 0,
        },
        {
            "序号": 2, "流水单号": "3D-20261201-001", "零件号": "2450129999", "零件名称": "普通支架",
            "项目/车型": "OTHER/B [CKD]", "状态": "审批中", "申请日期": "2026-11-23",
            "造型": "演示隔离(未签)", "待审批人员": "演示隔离", "应签人数": 1, "已签人数": 0,
        },
    ]
    d2_rows = [
        {
            "序号": 1, "流水单号": "3D-20261201-001", "零件号": "2450123456", "零件名称": "普通支架",
            "项目/车型": real_proj, "状态": "已发布", "申请日期": "2026-11-23",
            "造型": "演示甲01", "待审批人员": "", "应签人数": 1, "已签人数": 1,
        },
        {
            "序号": 2, "流水单号": "IBOM-20261202-001", "零件号": "2450123456", "零件名称": "普通支架",
            "项目/车型": real_proj, "状态": "审批中", "申请日期": "2026-11-24",
            "造型": "演示甲01(未签)", "待审批人员": "演示甲01", "应签人数": 1, "已签人数": 0,
        },
        {
            "序号": 3, "流水单号": "202612010001", "零件号": "2450123457", "零件名称": "普通支架",
            "项目/车型": real_proj, "状态": "审批中", "申请日期": "2026-11-24",
            "车身": "演示甲02(未签)", "待审批人员": "演示甲02", "应签人数": 1, "已签人数": 0,
        },
    ]
    for idx in range(3, 13):
        owner = f"演示甲{idx:02d}"
        d2_rows.append({
            "序号": idx + 1, "流水单号": f"IBOM-20261202-{idx:03d}", "零件号": f"24501234{idx:02d}",
            "零件名称": "普通支架", "项目/车型": real_proj, "状态": "审批中", "申请日期": "2026-11-24",
            "总装": f"{owner}(未签)", "待审批人员": owner, "应签人数": 1, "已签人数": 0,
        })
    wrong_proj_rows = [d1_rows[1]]
    _write_plain_xlsx(samples_dir / "demo_sign_report_ibom_realistic_d1.xlsx", ibom_headers, d1_rows)
    _write_plain_xlsx(samples_dir / "demo_sign_report_ibom_realistic_d2.xlsx", ibom_headers, d2_rows)
    _write_plain_xlsx(samples_dir / "demo_sign_report_ibom_wrong_proj.xlsx", ibom_headers, wrong_proj_rows)

    # Mirror the iBOM order's roles and pending signers, with TDC's authoritative counts.
    tdc_project = "DEMO-TDC-OLD"
    tdc_unique = {
        "实例号": "DEMO-TDC-02", "流水单号": "DEMO-TDC-IN-FLIGHT", "零件号": "DEMO-TDC-P02",
        "零件名称": "演示普通支架", "项目/车型": tdc_project, "状态": "审批中", "申请日期": "2026-11-23",
        "车身": "演示甲02(未签)", "待审批人员": "演示甲02",
        "应签人数": 1, "已签人数": 0, "未签人数": 1, "签署率": "0%",
    }
    for day, ibom_overlap in ((1, d1_rows[0]), (2, d2_rows[0])):
        signed = ibom_overlap["已签人数"]
        overlap = {
            **ibom_overlap, "实例号": "DEMO-TDC-01", "项目/车型": tdc_project,
            "状态": "已完成" if signed else "审批中", "未签人数": 1 - signed, "签署率": f"{signed * 100}%",
        }
        records = [overlap, tdc_unique]
        if day == 2:
            records.append({
                **tdc_unique, "实例号": "DEMO-TDC-03", "流水单号": "DEMO-TDC-COMPLETE", "零件号": "DEMO-TDC-P03",
                "状态": "已完成", "车身": "演示甲03", "待审批人员": "",
                "已签人数": 1, "未签人数": 0, "签署率": "100%",
            })
        _write_plain_xlsx(samples_dir / f"demo_sign_report_tdc_realistic_d{day}.xlsx", tdc_headers, records)

    # 4) WorkPackage sample nudge plan.
    _copy_exact(
        repo / "tools" / "aipro" / "workpackages" / "vse-sign-daily-digest" / "examples" / "nudge_plan.sample.json",
        samples_dir / "nudge_plan.sample.json",
    )


def _stage_skills_and_wp(staging_root: Path, repo: Path, *, sanitized: bool = False) -> tuple[tuple[str, Path, str], ...]:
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
    return skill_specs


def build_all(out_dir: Path = DEFAULT_OUT, repo: Path = ROOT, *, sanitized: bool = False) -> Path:
    repo = Path(repo).resolve()
    out_dir = Path(os.path.abspath(out_dir))
    _check_output_parents(out_dir)
    _validate_out_dir(out_dir, repo)
    out_dir.parent.mkdir(parents=True, exist_ok=True)

    staging_root = Path(tempfile.mkdtemp(prefix=".aipro-build-", dir=out_dir.parent))
    try:
        skill_specs = _stage_skills_and_wp(staging_root, repo, sanitized=sanitized)
        skills_stage = staging_root / "skills"
        wp_target = staging_root / "workpackages" / "vse-sign-daily-digest"

        if sanitized:
            verify_sanitized_bundle(staging_root, repo=repo)
        else:
            _verify_no_runtime_state(staging_root, [path for path in staging_root.rglob("*") if path.is_file()])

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


def build_deploy_bundle(zip_path: Path, repo: Path = ROOT, *, sanitized: bool = False) -> tuple[Path, str]:
    """Assemble a complete self-contained deployment ZIP from an empty staging allowlist."""
    repo = Path(repo).resolve()
    zip_path = Path(os.path.abspath(zip_path))
    _check_output_parents(zip_path.parent)
    _check_output_path(zip_path, directory=False)
    _validate_out_dir(zip_path.parent, repo)
    zip_path.parent.mkdir(parents=True, exist_ok=True)

    staging_root = Path(tempfile.mkdtemp(prefix=".aipro-deploy-", dir=zip_path.parent))
    tmp_zip = staging_root.parent / f".{zip_path.name}.tmp"
    try:
        _stage_skills_and_wp(staging_root, repo, sanitized=sanitized)
        guide_pairs = (
            (repo / "docs" / "AIPRO_ZERO_TO_ONE_DEPLOY_GUIDE.md", staging_root / "00_从零开始部署与验收操作指引.md"),
            (repo / "docs" / "AIPRO_PROD_ACCEPTANCE_GUIDE.md", staging_root / "01_完整生产验收规范.md"),
        )
        for src_doc, dst_doc in guide_pairs:
            if sanitized:
                dst_doc.write_bytes(_scrub_sanitized_bytes(src_doc.read_bytes()))
            else:
                _copy_exact(src_doc, dst_doc)

        for name in ("run_prod_smoke.ps1", "verify_ibom_connector_xlsx.mjs", "vse_local.mjs", "手操出日报.bat"):
            _copy_exact(repo / "tools" / "aipro" / name, staging_root / name)
        for name in ("agent_cli_aipro_v1.schema.json", "agent_cli_aipro_v2.schema.json"):
            _copy_exact(repo / "schemas" / name, staging_root / "schemas" / name)
        _generate_synthetic_samples(staging_root / "samples", repo)

        if sanitized:
            verify_sanitized_bundle(staging_root, repo=repo)
        else:
            _verify_no_runtime_state(staging_root, [path for path in staging_root.rglob("*") if path.is_file()])

        _write_sha256sums(staging_root)

        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(staging_root.rglob("*")):
                if not item.is_file():
                    continue
                rel = item.relative_to(staging_root).as_posix()
                info = zipfile.ZipInfo(rel, date_time=(2026, 12, 2, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(info, item.read_bytes())

        zip_sha = _sha256_bytes(tmp_zip.read_bytes())
        os.replace(tmp_zip, zip_path)
        sha_path = Path(str(zip_path) + ".sha256")
        sha_path.write_text(f"{zip_sha}  {zip_path.name}\n", encoding="utf-8")
        return zip_path, zip_sha
    finally:
        if tmp_zip.exists():
            tmp_zip.unlink()
        if staging_root.exists():
            shutil.rmtree(staging_root, ignore_errors=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT), help="Output directory (default: dist/aipro)")
    parser.add_argument(
        "--deploy-zip",
        default="",
        help="Assemble a complete self-contained deployment ZIP (skills, WP, guides, smoke, verifier, samples, SHA256SUMS)",
    )
    parser.add_argument(
        "--sanitized",
        action="store_true",
        help="Build a partner-handoff sanitized bundle replacing real roster seeds and real model literals",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    mode = "sanitized partner" if args.sanitized else "internal production"
    if args.deploy_zip:
        built_zip, digest = build_deploy_bundle(Path(args.deploy_zip), sanitized=args.sanitized)
        print(f"Built AI Pro {mode} deploy ZIP at: {built_zip} (sha256={digest})")
        return 0
    built = build_all(Path(args.out_dir), sanitized=args.sanitized)
    print(f"Built AI Pro {mode} packages at: {built}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
