# -*- coding: utf-8 -*-
"""Build single-directory P0' IDC AI Pro runtime bundle (single authoritative vse_core, non-destructive staging)."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Sequence

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.build_aipro_pkgs import (  # noqa: E402
    _copy_exact,
    _sha256_bytes,
    _stage_vse_core,
    _validate_out_dir,
    _write_plain_xlsx,
    verify_sanitized_bundle,
)

DEFAULT_OUT = ROOT / "dist" / "aipro-p0"

RUNTIME_MODULES = (
    "io_safe.mjs",
    "db.mjs",
    "auth_breaker.mjs",
    "session_bridge.mjs",
    "roster_cas.mjs",
    "sign_daily_service.mjs",
    "automation_and_collab.mjs",
    "wp_adapter.mjs",
    "vse_cli.mjs",
)

DOCS_TO_INCLUDE = (
    "docs/P0_QUALITY_GATES_20261207.md",
    "docs/P0_ARCHITECTURE_CONTRACT_20261207.md",
    "docs/P0_DEPLOY_AND_ACCEPTANCE_GUIDE.md",
)

REPORT_TAIL_HEADERS = [
    "流程名", "流水单号", "发布属性", "申请人", "部门", "申请日期", "项目/车型",
    "零件号", "数模号", "零件名称", "数量", "重量（单件）", "零件合计", "版本号",
    "对应IA号", "EWO/SOR号", "最新审批记录", "造型", "总体工程", "CAE", "整车性能",
    "车身", "内外饰", "底盘", "动力", "空调电子", "尺寸工程", "冲压", "车身制造",
    "涂装", "总装", "新能源", "感知质量", "造型专家审核", "NVH", "加签人员",
    "设计工程师", "主任工程师", "专家/经理", "首席/总监", "应签人数", "已签人数",
    "未签人数", "签署率", "待审批人员", "状态",
]
IBOM_47_HEADERS = ["序号", *REPORT_TAIL_HEADERS]
TDC_47_HEADERS = ["实例号", *REPORT_TAIL_HEADERS]
MERGED_48_HEADERS = [*IBOM_47_HEADERS, "来源系统"]


def _build_thin_skill_md() -> str:
    return "\n".join([
        "---",
        "name: vse-sign-daily-p0",
        "description: VSE 3D单签署日报与权威台账（P0′单一运行目录薄包装，统一转发至 runtime/vse_cli.mjs）",
        "---",
        "",
        "# VSE 签署日报（P0′ 单一运行目录版）",
        "",
        "本技能不包含独立 Python 副本，所有操作必须通过 AI Pro 受管 `node.exe` 调用唯一权威运行目录（默认 `D:\\vse-aipro-runtime`）下的 `runtime/vse_cli.mjs`：",
        "",
        "1. **初始化与自检**：`node D:\\vse-aipro-runtime\\runtime\\vse_cli.mjs health --runtime-root D:\\vse-aipro-runtime`",
        "2. **47 列 iBOM/TDC 出报**：`node D:\\vse-aipro-runtime\\runtime\\vse_cli.mjs sign-daily run --runtime-root D:\\vse-aipro-runtime "
        "--project <项目全称> --business-date <YYYY-MM-DD> --input-file <47列.xlsx> --auto-baseline`",
        "   - 命中长周期疑似件时，先运行 `sign-daily inspect --runtime-root D:\\vse-aipro-runtime --project <项目全称> --business-date <YYYY-MM-DD> --input-file <47列.xlsx> --auto-baseline` 获取与 `run --auto-baseline` 逐字节一致的 `reviewDigest`。",
        "   - 严禁传入 48 列合并汇总表；仅接收浏览器直导或官方工作包 Stage 1 的 47 列单源原件。",
        "   - 默认强制执行完整 8 件套 `verifyFullSignBundle` 门禁（SVG + PNG + Markdown + remind）；"
        "仅在明确接受降级无 PNG 时传入 `--allow-degraded`。",
        "   - 生成的 `dashboard.html`（≤400 KiB）在工作区预览查看，全量未截断 `details.xlsx` 用原生表格预览。",
        "3. **花名册台账维护**：`roster export`（默认 `.xlsx` / 可选 UTF-8 BOM `.csv`）→ Excel 编辑 → "
        "`roster diff --input <file>` 获取 `previewToken` → "
        "`roster commit --input <file> --base-revision <N> --preview-token <token>`（过期或未预览自动阻断）。",
        "4. **认证熔断解封**：遇 401/403/302 自动熔断且零密码提交；人工在浏览器完成重登录后，通过 "
        "`breaker unlock --site <ibom|tdc|aras|tir> --manual-relogin-confirmed --http-status 200 --probe-id <id>` 解封。",
        "5. **零额度定时调度**：使用 `automation render-spec --arg health` 生成 AI Pro 原生脚本型自动化"
        "（`summarizeWithAi=false`、PowerShell 单引号字面量），严禁使用 Windows 任务计划，严禁配置 `cookie-login` 或保存密码。",
        "6. **邮件/飞书催办**：先 `collab draft` 展示草稿与摘要，必须经人工明确确认后通过 "
        "`collab confirm --draft-id <id> --digest <sha256> --human-confirmed --confirmed-by <approver>` 一次性放行。",
        "",
    ])


def _build_thin_wp_json() -> str:
    outputs = [
        {
            "role": "dashboard_html",
            "label": "签署日报离线交互看板 (≤400KiB)",
            "fileName": "dashboard.html",
            "mimeType": "text/html",
        },
        {
            "role": "details_xlsx",
            "label": "全量明文待签明细工作簿",
            "fileName": "details.xlsx",
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        },
        {
            "role": "summary_md",
            "label": "3D单签署进展汇总(Markdown)",
            "fileName": "3D单签署进展汇总.md",
            "mimeType": "text/markdown",
        },
        {
            "role": "remind_txt",
            "label": "弹窗提醒文本",
            "fileName": "remind.txt",
            "mimeType": "text/plain",
        },
        {
            "role": "chart_external",
            "label": "图1 外区域会签未签单情况 (SVG)",
            "fileName": "external.svg",
            "mimeType": "image/svg+xml",
        },
        {
            "role": "chart_sections",
            "label": "图2 内部科室会签未签单情况 (SVG)",
            "fileName": "sections.svg",
            "mimeType": "image/svg+xml",
        },
        {
            "role": "chart_approval",
            "label": "图3 审批未签单情况 (SVG)",
            "fileName": "approval.svg",
            "mimeType": "image/svg+xml",
        },
        {
            "role": "chart_external_png",
            "label": "图1 外区域会签未签单情况 (PNG)",
            "fileName": "external.png",
            "mimeType": "image/png",
        },
        {
            "role": "chart_sections_png",
            "label": "图2 内部科室会签未签单情况 (PNG)",
            "fileName": "sections.png",
            "mimeType": "image/png",
        },
        {
            "role": "chart_approval_png",
            "label": "图3 审批未签单情况 (PNG)",
            "fileName": "approval.png",
            "mimeType": "image/png",
        },
        {
            "role": "report_envelope",
            "label": "确定性签署日报台账(留痕)",
            "fileName": "report_envelope.json",
            "mimeType": "application/json",
        },
    ]
    doc = {
        "$schema": "workpackage.schema.json",
        "id": "vse-sign-daily-p0",
        "name": "VSE 3D单签署日报（P0′ 单写权威版）",
        "version": "1.0.0-p0",
        "description": (
            "薄包装工作包：复用单一运行目录 runtime/wp_adapter.mjs 与唯一 vse_core，"
            "执行 47 列契约门禁、单写 SQLite 归档，输出离线交互看板、全量明文 XLSX 与完整 8 件套。"
        ),
        "category": "研发工程",
        "icon": "📊",
        "inputs": [
            {
                "id": "report_file",
                "label": "本日 47 列数模签署明细文件（.xlsx）",
                "type": "file",
                "accept": [".xlsx"],
                "multiple": False,
                "required": True,
                "hint": "请上传 iBOM 或 TDC 原始 47 列导出件（严禁 48 列合并汇总表）。",
            },
            {
                "id": "baseline_file",
                "label": "同源对比基线文件（可选，.xlsx）",
                "type": "file",
                "accept": [".xlsx"],
                "multiple": False,
                "required": False,
                "hint": "必须与本日报表同源（iBOM 对 iBOM / TDC 对 TDC），并填写早于业务日期的基线日期。",
            },
            {
                "id": "conclusions_file",
                "label": "人工长周期复核结论文件（可选，.json）",
                "type": "file",
                "accept": [".json"],
                "multiple": False,
                "required": False,
                "hint": "命中待复核长周期件时提供。",
            },
            {
                "id": "project",
                "label": "车型项目代号",
                "type": "text",
                "required": True,
                "placeholder": "例如：DEMO-A",
                "hint": "与官方报表「项目/车型」列完全一致。",
            },
            {
                "id": "business_date",
                "label": "业务日期（YYYY-MM-DD）",
                "type": "text",
                "required": True,
                "placeholder": "例如：2026-12-07",
                "hint": "数据截至业务日期。",
            },
            {
                "id": "baseline_date",
                "label": "基线日期（YYYY-MM-DD，上传基线文件时必填）",
                "type": "text",
                "required": False,
                "placeholder": "例如：2026-12-06",
                "hint": "必须严格早于业务日期。",
            },
            {
                "id": "auto_baseline",
                "label": "自动匹配最近同源历史基线（true/false）",
                "type": "text",
                "required": False,
                "placeholder": "false",
                "hint": "未上传基线文件时，可设为 true 从权威库按同源历史归档自动匹配。",
            },
            {
                "id": "allow_degraded",
                "label": "允许降级无 PNG 模式（true/false，默认 false）",
                "type": "text",
                "required": False,
                "placeholder": "false",
                "hint": "默认强制要求完整 8 件套；仅在缺少 Pillow 时显式设为 true 降级。",
            },
        ],
        "stages": [
            {
                "id": "run-sign-daily",
                "name": "① 单写签署日报计算与明文交付（脚本）",
                "goal": "校验 47 列单源契约、执行确定性计算与完整 8 件套验真，落盘看板、全量 XLSX 与归档快照。",
                "inputs": [
                    "report_file",
                    "baseline_file",
                    "conclusions_file",
                    "project",
                    "business_date",
                    "baseline_date",
                    "auto_baseline",
                    "allow_degraded",
                ],
                "executor": {
                    "tool": "script",
                    "entrypoint": "scripts/run_p0_stage.mjs",
                },
                "outputs": outputs,
            }
        ],
        "deliverables": [
            {**item, "path": item["fileName"]}
            for item in outputs
        ],
    }
    return json.dumps(doc, ensure_ascii=False, indent=2) + "\n"


def _build_thin_wp_script() -> str:
    return "\n".join([
        "// 薄包装 WorkPackage 入口：单一运行根强绑定，兼容同包运行与独立安装至 ~/.idc-ai/agent/workpackages-dev/（P0-4 / Astra R5 P1-6 & P2-6）。",
        "import { existsSync } from 'node:fs';",
        "import path from 'node:path';",
        "import { fileURLToPath, pathToFileURL } from 'node:url';",
        "",
        "const here = path.dirname(fileURLToPath(import.meta.url));",
        "const argv = process.argv.slice(2);",
        "let hasExplicitRoot = false;",
        "let explicitRoot = null;",
        "let argError = false;",
        "for (let i = 0; i < argv.length; i++) {",
        "  const tok = String(argv[i]);",
        "  if (tok === '--runtime-root') {",
        "    hasExplicitRoot = true;",
        "    if (i + 1 >= argv.length || String(argv[i + 1]).startsWith('--')) {",
        "      argError = true;",
        "      break;",
        "    }",
        "    explicitRoot = String(argv[i + 1]).trim();",
        "    if (!explicitRoot) argError = true;",
        "    break;",
        "  }",
        "  if (tok.startsWith('--runtime-root=')) {",
        "    hasExplicitRoot = true;",
        "    explicitRoot = tok.slice('--runtime-root='.length).trim();",
        "    if (!explicitRoot) argError = true;",
        "    break;",
        "  }",
        "}",
        "if (argError) {",
        "  process.stderr.write('IDC_INPUT_ERROR: E_INVALID_WP_ARGS\\n');",
        "  process.exitCode = 21;",
        "} else {",
        "  const rawEnvRoot = process.env.VSE_AIPRO_RUNTIME_ROOT;",
        "  const hasEnvRoot = typeof rawEnvRoot === 'string' && rawEnvRoot.length > 0;",
        "  const envRoot = hasEnvRoot ? rawEnvRoot.trim() : null;",
        "  const siblingRoot = path.resolve(here, '..', '..', '..');",
        "  // Explicit --runtime-root or VSE_AIPRO_RUNTIME_ROOT (including whitespace-only!) MUST NOT fall back (Astra R6 P1-6 / Carbon P2-1).",
        "  const candidates = hasExplicitRoot",
        "    ? (explicitRoot ? [explicitRoot] : [])",
        "    : (hasEnvRoot ? (envRoot ? [envRoot] : []) : [siblingRoot, 'D:\\\\vse-aipro-runtime']);",
        "  let adapterPath = null;",
        "  let resolvedRoot = null;",
        "  for (const cand of candidates) {",
        "    const resolved = path.resolve(cand);",
        "    const probe = path.join(resolved, 'runtime', 'wp_adapter.mjs');",
        "    if (existsSync(probe)) {",
        "      adapterPath = probe;",
        "      resolvedRoot = resolved;",
        "      break;",
        "    }",
        "  }",
        "  if (!adapterPath || !resolvedRoot) {",
        "    process.stderr.write('runtime_error: E_RUNTIME_ROOT_NOT_FOUND\\n');",
        "    process.exitCode = 70;",
        "  } else {",
        "    try {",
        "      const { mainWorkpackage } = await import(pathToFileURL(adapterPath).href);",
        "      process.exitCode = mainWorkpackage(argv, { defaultRuntimeRoot: resolvedRoot, lockedRuntimeRoot: resolvedRoot });",
        "    } catch {",
        "      process.stderr.write('runtime_error: E_RUNTIME_LOAD_FAILED\\n');",
        "      process.exitCode = 70;",
        "    }",
        "  }",
        "}",
        "",
    ])


def _synthetic_sign_records(*, serial_prefix: str, day: str, pending_name: str, is_ibom: bool) -> list[dict]:
    id_col = "序号" if is_ibom else "实例号"
    base_row = {h: "" for h in (IBOM_47_HEADERS if is_ibom else TDC_47_HEADERS)}
    row1 = dict(base_row)
    row1.update({
        id_col: "1",
        "流程名": "数模设计审核流程",
        "流水单号": f"{serial_prefix}0001",
        "发布属性": "正式发布",
        "申请人": "演示甲",
        "部门": "车身科",
        "申请日期": day,
        "项目/车型": "DEMO-A",
        "零件号": "P-10001",
        "数模号": "M-10001",
        "零件名称": "普通支架",
        "数量": "1",
        "版本号": "A",
        "车身": f"{pending_name}(未签)",
        "设计工程师": "演示甲",
        "应签人数": "2",
        "已签人数": "1",
        "未签人数": "1",
        "签署率": "50%",
        "待审批人员": pending_name,
        "状态": "审批中",
    })
    row2 = dict(base_row)
    row2.update({
        id_col: "2",
        "流程名": "数模设计审核流程",
        "流水单号": f"{serial_prefix}0002",
        "发布属性": "正式发布",
        "申请人": "演示乙",
        "部门": "车身科",
        "申请日期": day,
        "项目/车型": "DEMO-A",
        "零件号": "P-10002",
        "数模号": "M-10002",
        "零件名称": "普通支架",
        "数量": "1",
        "版本号": "A",
        "车身": "演示乙",
        "设计工程师": "演示乙",
        "应签人数": "2",
        "已签人数": "2",
        "未签人数": "0",
        "签署率": "100%",
        "待审批人员": "",
        "状态": "已发布",
    })
    return [row1, row2]


def _write_p0_synthetic_samples(samples_dir: Path) -> None:
    samples_dir.mkdir(parents=True, exist_ok=True)
    ibom_today = _synthetic_sign_records(
        serial_prefix="20261207", day="2026-12-07", pending_name="演示丁", is_ibom=True,
    )
    ibom_prev = _synthetic_sign_records(
        serial_prefix="20261207", day="2026-12-06", pending_name="演示丁", is_ibom=True,
    )
    ibom_prev[1]["状态"] = "审批中"
    ibom_prev[1]["车身"] = "合成甲(未签)"
    ibom_prev[1]["已签人数"] = "1"
    ibom_prev[1]["未签人数"] = "1"
    ibom_prev[1]["待审批人员"] = "合成甲"

    tdc_today = _synthetic_sign_records(
        serial_prefix="20261207", day="2026-12-07", pending_name="演示丁", is_ibom=False,
    )
    merged_rows = [{**row, "来源系统": "iBOM"} for row in ibom_today]

    _write_plain_xlsx(samples_dir / "sample_ibom_47.xlsx", IBOM_47_HEADERS, ibom_today)
    _write_plain_xlsx(samples_dir / "sample_ibom_47_prev.xlsx", IBOM_47_HEADERS, ibom_prev)
    _write_plain_xlsx(samples_dir / "sample_tdc_47.xlsx", TDC_47_HEADERS, tdc_today)
    _write_plain_xlsx(samples_dir / "sample_merged_48.xlsx", MERGED_48_HEADERS, merged_rows)


_MANIFEST_HEADER_PREFIX = "# VSE IDC AI Pro P0' Runtime Bundle SHA256 Manifest"
_REQUIRED_P0_ZIP_MEMBERS = frozenset({
    "MANIFEST.sha256.txt",
    "vse_runtime.mjs",
    "runtime/vse_cli.mjs",
    "workpackages/vse-sign-daily-p0/workpackage.json",
})


def _write_manifest(bundle_root: Path) -> Path:
    # Deterministic header independent of build date so identical sources yield identical hashes across days (Astra R6 P2-1).
    lines = [
        f"{_MANIFEST_HEADER_PREFIX} (v1)",
    ]
    for fp in sorted(p for p in bundle_root.rglob("*") if p.is_file()):
        rel = fp.relative_to(bundle_root).as_posix()
        if rel == "MANIFEST.sha256.txt":
            continue
        digest = _sha256_bytes(fp.read_bytes())
        lines.append(f"{digest}  {rel}")
    manifest_path = bundle_root / "MANIFEST.sha256.txt"
    manifest_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return manifest_path


_SHA256_SIDECAR_RE = re.compile(r"^([0-9a-f]{64})  ([^\r\n]+)\r?\n?$")
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


def _stat_is_reparse(st: os.stat_result) -> bool:
    attrs = getattr(st, "st_file_attributes", 0)
    reparse_tag = getattr(st, "st_reparse_tag", 0)
    return stat.S_ISLNK(st.st_mode) or bool(attrs & _REPARSE_ATTR) or bool(reparse_tag)


def _unlink_owned_temp(path_obj: Path | None, expected_id: tuple[int, int] | None) -> None:
    if path_obj is None or expected_id is None:
        return
    try:
        st = os.lstat(path_obj)
        if not _stat_is_reparse(st) and stat.S_ISREG(st.st_mode) and (st.st_dev, st.st_ino) == expected_id:
            path_obj.unlink(missing_ok=True)
    except OSError:
        pass


def _write_publish_state_atomic(state_path: Path, payload: dict) -> None:
    if _is_reparse_or_symlink(state_path):
        raise RuntimeError(f"E_TARGET_INVALID: Publish state path must not be a symlink: {state_path}")
    tmp_path, fd, tmp_id = _open_exclusive_temp_file(state_path.parent, state_path.name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write((json.dumps(payload, sort_keys=True) + "\n").encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, state_path)
    except Exception:
        _unlink_owned_temp(tmp_path, tmp_id)
        raise


def _remove_publish_state_safe(state_path: Path) -> None:
    try:
        st = os.lstat(state_path)
        if not _stat_is_reparse(st) and stat.S_ISREG(st.st_mode):
            state_path.unlink(missing_ok=True)
    except OSError:
        pass


def _verify_owned_backup_candidate(resolved_zip: Path, state: dict) -> tuple[Path, tuple[int, int]] | None:
    """Strictly verify backup ownership by target-specific filename regex, exact (dev, ino), and priorSha256 (Astra R11 #9)."""
    backup_name = state.get("backupName")
    prior_sha = state.get("priorSha256")
    backup_dev = state.get("backupDev")
    backup_ino = state.get("backupIno")
    if not (
        isinstance(backup_name, str)
        and isinstance(prior_sha, str)
        and len(prior_sha) == 64
        and isinstance(backup_dev, int)
        and isinstance(backup_ino, int)
    ):
        return None
    if not re.fullmatch(rf"\.{re.escape(resolved_zip.name)}\.prev\.\d+\.[0-9a-f]{{12}}\.tmp", backup_name):
        return None
    backup_path = resolved_zip.parent / backup_name
    try:
        st = os.lstat(backup_path)
    except OSError:
        return None
    if _stat_is_reparse(st) or not stat.S_ISREG(st.st_mode):
        return None
    if (st.st_dev, st.st_ino) != (backup_dev, backup_ino):
        return None
    try:
        actual_sha = hashlib.sha256(backup_path.read_bytes()).hexdigest()
    except OSError:
        return None
    if actual_sha != prior_sha:
        return None
    return backup_path, (st.st_dev, st.st_ino)


def _recover_interrupted_publish_locked(state_path: Path, resolved_zip: Path, sha_file: Path) -> None:
    """Finish or roll back a crash-interrupted paired ZIP/.sha256 publish inside the target lock (Astra R9 P1-6 / R11 #9)."""
    try:
        st = os.lstat(state_path)
    except FileNotFoundError:
        return
    if _stat_is_reparse(st) or not stat.S_ISREG(st.st_mode):
        raise RuntimeError(f"E_TARGET_INVALID: Publish recovery state must be a regular file: {state_path}")
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception:
        _remove_publish_state_safe(state_path)
        return
    if not isinstance(state, dict) or state.get("phase") != "replacing" or state.get("zipName") != resolved_zip.name:
        _remove_publish_state_safe(state_path)
        return

    expected_new_sha = state.get("newSha256")
    prior_sha = state.get("priorSha256")
    had_prior = bool(state.get("hadPriorZip"))
    verified_backup = _verify_owned_backup_candidate(resolved_zip, state)

    cur_zip_sha = None
    if resolved_zip.exists() and not _is_reparse_or_symlink(resolved_zip) and resolved_zip.is_file():
        cur_zip_sha = hashlib.sha256(resolved_zip.read_bytes()).hexdigest()

    if isinstance(expected_new_sha, str) and len(expected_new_sha) == 64 and cur_zip_sha == expected_new_sha:
        # Previous publisher committed the new ZIP and died before replacing .sha256: roll forward atomically.
        rec_sha_tmp, rec_fd, rec_id = _open_exclusive_temp_file(resolved_zip.parent, sha_file.name)
        try:
            with os.fdopen(rec_fd, "wb") as stream:
                stream.write(f"{expected_new_sha}  {resolved_zip.name}\n".encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(rec_sha_tmp, sha_file)
            rec_sha_tmp = None
            rec_id = None
        finally:
            _unlink_owned_temp(rec_sha_tmp, rec_id)
        if verified_backup is not None:
            _unlink_owned_temp(verified_backup[0], verified_backup[1])
    elif had_prior and verified_backup is not None and not resolved_zip.exists():
        os.replace(verified_backup[0], resolved_zip)
    elif had_prior and verified_backup is not None and isinstance(prior_sha, str) and cur_zip_sha == prior_sha:
        # Crash happened after backup copy and before ZIP replace; verify old sidecar still matches prior_sha and reclaim verified backup (Astra R11 #9 P2).
        if sha_file.exists() and not _is_reparse_or_symlink(sha_file) and sha_file.is_file():
            m = _SHA256_SIDECAR_RE.match(sha_file.read_text(encoding="utf-8", errors="replace"))
            if m and m.group(1) == prior_sha and m.group(2) == resolved_zip.name:
                _unlink_owned_temp(verified_backup[0], verified_backup[1])

    _remove_publish_state_safe(state_path)


@contextmanager
def _target_publish_lock(target_zip: Path):
    """OS-kernel cross-process exclusive publish lock & recovery state colocated in target_zip.parent so ALL publishers share ONE lock regardless of TEMP env (Astra R8 P1-7 / R11 #8)."""
    resolved_parent = target_zip.parent.resolve()
    resolved_parent.mkdir(parents=True, exist_ok=True)
    norm_key = os.path.normcase(os.path.realpath(str(target_zip)))
    digest = hashlib.sha256(norm_key.encode("utf-8")).hexdigest()[:24]
    lock_db = resolved_parent / f".vse-p0-publish-{digest}.lock.sqlite"
    state_path = resolved_parent / f".vse-p0-publish-{digest}.state.json"
    if _is_reparse_or_symlink(lock_db):
        raise RuntimeError(f"E_TARGET_INVALID: Publish lock path must not be a symlink: {lock_db}")
    conn = sqlite3.connect(str(lock_db), timeout=15.0, isolation_level=None)
    tx_open = False
    try:
        conn.execute("PRAGMA busy_timeout = 15000")
        conn.execute("BEGIN EXCLUSIVE")
        tx_open = True
        yield state_path
    except sqlite3.OperationalError as exc:
        raise RuntimeError(f"E_TARGET_BUSY: Concurrent publish lock timed out for {target_zip}") from exc
    finally:
        if tx_open:
            try:
                conn.execute("COMMIT")
            except sqlite3.Error:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _open_exclusive_temp_file(parent_dir: Path, prefix: str) -> tuple[Path, int, tuple[int, int]]:
    """Create a brand-new temp file via O_CREAT|O_EXCL (never truncates existing file or follows symlinks, Astra R6 P0-3)."""
    for _ in range(16):
        cand = parent_dir / f".{prefix}.{os.getpid()}.{secrets.token_hex(6)}.tmp"
        try:
            fd = os.open(str(cand), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        fst = os.fstat(fd)
        return cand, fd, (fst.st_dev, fst.st_ino)
    raise RuntimeError("E_TARGET_INVALID: Unable to allocate exclusive temp file")


def _is_reparse_or_symlink(node: Path) -> bool:
    try:
        st = os.lstat(node)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    if getattr(node, "is_junction", lambda: False)():
        return True
    if getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR:
        return True
    if getattr(st, "st_reparse_tag", 0) != 0:
        return True
    return False


def _walk_check_no_reparse(base: Path, tail_parts: Sequence[str]) -> None:
    cur = base
    if _is_reparse_or_symlink(cur):
        raise RuntimeError(f"E_TARGET_INVALID: Symlink or reparse point forbidden in target path chain: {cur}")
    for part in tail_parts:
        if part in ("", "."):
            continue
        cur = cur / part
        if _is_reparse_or_symlink(cur):
            raise RuntimeError(f"E_TARGET_INVALID: Symlink or reparse point forbidden in target path chain: {cur}")


def _assert_raw_path_no_symlinks(raw_path: Path) -> None:
    """Reject '..' traversal and walk every raw unresolved segment for symlinks & NTFS junctions before resolve() (P0-3 / Carbon R5-P1-3)."""
    if ".." in raw_path.parts:
        raise RuntimeError(f"E_TARGET_INVALID: Parent traversal segment '..' forbidden in target path: {raw_path}")
    if raw_path.is_absolute():
        anchor = Path(raw_path.anchor)
        _walk_check_no_reparse(anchor, raw_path.parts[1:])
    else:
        cwd = Path.cwd()
        cwd_anchor = Path(cwd.anchor)
        _walk_check_no_reparse(cwd_anchor, list(cwd.parts[1:]) + list(raw_path.parts))


def _assert_existing_release_file_safe(target_file: Path, *, kind: str, paired_zip: Path | None = None) -> None:
    """Verify existing zip or .sha256 target is a regular non-reparse prior P0 release artifact pair before replacing (Astra R6 P1-4)."""
    _assert_raw_path_no_symlinks(target_file)
    try:
        st = os.lstat(target_file)
    except FileNotFoundError:
        return
    if _is_reparse_or_symlink(target_file) or not stat.S_ISREG(st.st_mode):
        raise RuntimeError(f"E_TARGET_INVALID: Refusing to replace non-regular or reparse target: {target_file}")
    if kind == "zip":
        if not zipfile.is_zipfile(target_file):
            raise RuntimeError(f"E_TARGET_INVALID: Refusing to overwrite existing non-ZIP file: {target_file}")
        with zipfile.ZipFile(target_file, "r") as zf:
            names = set(zf.namelist())
            if not _REQUIRED_P0_ZIP_MEMBERS.issubset(names):
                raise RuntimeError(f"E_TARGET_INVALID: Refusing to overwrite unrelated ZIP missing P0 runtime markers: {target_file}")
            manifest_head = zf.read("MANIFEST.sha256.txt")[:128].decode("utf-8", errors="strict")
            if not manifest_head.startswith(_MANIFEST_HEADER_PREFIX):
                raise RuntimeError(f"E_TARGET_INVALID: Refusing to overwrite non-P0 ZIP manifest header: {target_file}")
    elif kind == "sha256":
        if st.st_size > 512:
            raise RuntimeError(f"E_TARGET_INVALID: Refusing to overwrite unexpected .sha256 file: {target_file}")
        content = target_file.read_text(encoding="utf-8", errors="strict")
        m = _SHA256_SIDECAR_RE.match(content)
        if not m:
            raise RuntimeError(f"E_TARGET_INVALID: Refusing to overwrite non-SHA256 sidecar file: {target_file}")
        if paired_zip is not None:
            if m.group(2) != paired_zip.name:
                raise RuntimeError(f"E_TARGET_INVALID: Refusing to overwrite .sha256 sidecar for different target: {target_file}")
            # Refuse orphaned .sha256 sidecar without a paired release ZIP (Astra R7 P2-2).
            if not paired_zip.exists() or _is_reparse_or_symlink(paired_zip):
                raise RuntimeError(f"E_TARGET_INVALID: Refusing to overwrite orphaned .sha256 sidecar without paired ZIP: {target_file}")
            actual_zip_sha = hashlib.sha256(paired_zip.read_bytes()).hexdigest()
            if m.group(1) != actual_zip_sha:
                raise RuntimeError(f"E_TARGET_INVALID: Refusing to overwrite mismatched .sha256 sidecar: {target_file}")


def _assert_target_dir_safe_non_destructive(target_dir: Path) -> bool:
    """Reject any symlink/junction, non-empty target directory, or existing runtime state (P0-2). Returns True if empty dir exists."""
    _assert_raw_path_no_symlinks(target_dir)
    try:
        st = os.lstat(target_dir)
    except FileNotFoundError:
        return False
    if _is_reparse_or_symlink(target_dir) or not stat.S_ISDIR(st.st_mode):
        raise RuntimeError(f"E_TARGET_INVALID: Target path is not a regular directory: {target_dir}")
    entries = list(target_dir.iterdir())
    if not entries:
        return True
    state_markers = [
        entry.name for entry in entries
        if entry.name.lower() in {"data", "backups"}
        or entry.name.lower().endswith((".sqlite", ".sqlite-wal", ".sqlite-shm"))
    ]
    if state_markers:
        raise RuntimeError(
            f"E_TARGET_CONTAINS_STATE: Refusing to overwrite live runtime directory containing {state_markers}"
        )
    raise RuntimeError(
        f"E_TARGET_NOT_EMPTY: Refusing to overwrite non-empty directory ({len(entries)} entries): {target_dir}. "
        "Supply a new/empty directory or use an explicit upgrade workflow that preserves data/."
    )


def _populate_p0_stage(stage_dir: Path, repo: Path, *, sanitized: bool) -> None:
    # 1. Single shared runtime foundation (exact relative path ../vse_runtime.mjs preserved)
    _copy_exact(repo / "tools" / "aipro" / "vse_runtime.mjs", stage_dir / "vse_runtime.mjs")
    runtime_dir = stage_dir / "runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    for mod in RUNTIME_MODULES:
        _copy_exact(repo / "tools" / "aipro" / "runtime" / mod, runtime_dir / mod)

    # 2. Single authoritative vse_core (zero duplicated copies across skills/workpackages)
    _stage_vse_core(stage_dir / "vse_core", repo=repo, sanitized=sanitized)

    # 3. Thin skill & real WorkPackage wrapper (protocol adapter, zero Python copies)
    skill_dir = stage_dir / "skills" / "vse-sign-daily-p0"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(_build_thin_skill_md(), encoding="utf-8")

    wp_dir = stage_dir / "workpackages" / "vse-sign-daily-p0"
    (wp_dir / "scripts").mkdir(parents=True, exist_ok=True)
    (wp_dir / "workpackage.json").write_text(_build_thin_wp_json(), encoding="utf-8")
    (wp_dir / "scripts" / "run_p0_stage.mjs").write_text(_build_thin_wp_script(), encoding="utf-8")

    # 4. Standalone smoke script, docs, and synthetic samples
    _copy_exact(
        repo / "tools" / "aipro" / "p0_templates" / "run_p0_smoke.ps1",
        stage_dir / "scripts" / "run_p0_smoke.ps1",
    )
    for doc_rel in DOCS_TO_INCLUDE:
        src = repo / doc_rel
        if src.is_file():
            _copy_exact(src, stage_dir / doc_rel)
    _write_p0_synthetic_samples(stage_dir / "samples")

    # 5. Enforce single vse_core invariant and zero runtime state files
    vse_cores = [p for p in stage_dir.rglob("vse_core") if p.is_dir()]
    if len(vse_cores) != 1:
        raise RuntimeError(f"Expected exactly 1 vse_core directory, found {len(vse_cores)}")
    if (stage_dir / "data").exists():
        raise RuntimeError("Runtime state directory data/ must never be packaged")

    # 6. Write bidirectional manifest & run sanitized leak scan when requested
    _write_manifest(stage_dir)
    if sanitized:
        verify_sanitized_bundle(stage_dir, repo=repo)


def stage_p0_runtime_dir(target_dir: Path, repo: Path = ROOT, *, sanitized: bool = False) -> Path:
    _assert_raw_path_no_symlinks(target_dir)
    resolved_target = target_dir.resolve()
    empty_dir_existed = _assert_target_dir_safe_non_destructive(resolved_target)
    resolved_target.parent.mkdir(parents=True, exist_ok=True)

    stage_dir = Path(tempfile.mkdtemp(prefix=f".vse-p0-stage-{resolved_target.name}-", dir=str(resolved_target.parent)))
    try:
        _populate_p0_stage(stage_dir, repo=repo, sanitized=sanitized)
        # Re-check non-destructive guard immediately before promoting stage into target.
        empty_dir_existed = _assert_target_dir_safe_non_destructive(resolved_target)
        if empty_dir_existed:
            resolved_target.rmdir()
        stage_dir.rename(resolved_target)
        return resolved_target
    except Exception:
        shutil.rmtree(stage_dir, ignore_errors=True)
        raise


def build_p0_zip(zip_path: Path, repo: Path = ROOT, *, sanitized: bool = False) -> tuple[Path, str]:
    _assert_raw_path_no_symlinks(zip_path)
    resolved_zip = zip_path.resolve()
    sha_file = resolved_zip.with_suffix(resolved_zip.suffix + ".sha256")
    _validate_out_dir(resolved_zip.parent, repo)
    resolved_zip.parent.mkdir(parents=True, exist_ok=True)

    tmp_zip: Path | None = None
    tmp_zip_id: tuple[int, int] | None = None
    tmp_sha: Path | None = None
    tmp_sha_id: tuple[int, int] | None = None
    backup_zip: Path | None = None
    backup_zip_id: tuple[int, int] | None = None
    zip_replaced = False
    had_prior_zip = False

    try:
        # 1. Exclusively create BOTH temp files (O_CREAT|O_EXCL, zero truncate/symlink risk, Astra R6 P0-3).
        tmp_zip, zip_fd, tmp_zip_id = _open_exclusive_temp_file(resolved_zip.parent, resolved_zip.name)
        zip_stream = os.fdopen(zip_fd, "wb")
        with zip_stream as zstream:
            with tempfile.TemporaryDirectory(prefix="vse-p0-build-") as tmp:
                stage = Path(tmp) / "bundle"
                stage_p0_runtime_dir(stage, repo=repo, sanitized=sanitized)
                with zipfile.ZipFile(zstream, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for fp in sorted(p for p in stage.rglob("*") if p.is_file()):
                        arcname = fp.relative_to(stage).as_posix()
                        zi = zipfile.ZipInfo(arcname, date_time=(2026, 1, 1, 0, 0, 0))
                        zi.compress_type = zipfile.ZIP_DEFLATED
                        zi.external_attr = 0o644 << 16
                        zf.writestr(zi, fp.read_bytes())
            zstream.flush()
            os.fsync(zstream.fileno())

        digest = hashlib.sha256(tmp_zip.read_bytes()).hexdigest()
        tmp_sha, sha_fd, tmp_sha_id = _open_exclusive_temp_file(resolved_zip.parent, sha_file.name)
        sha_stream = os.fdopen(sha_fd, "wb")
        with sha_stream as sstream:
            sstream.write(f"{digest}  {resolved_zip.name}\n".encode("utf-8"))
            sstream.flush()
            os.fsync(sstream.fileno())

        # 2. ALL paired existing-target reads/checks, crash recovery, backup, atomic paired replace, and rollback run strictly inside target lock (Astra R9/R11 #8, #9 / Carbon R8 P2-1).
        with _target_publish_lock(resolved_zip) as publish_state_path:
            wrote_own_state = False
            prior_sha256: str | None = None
            try:
                _recover_interrupted_publish_locked(publish_state_path, resolved_zip, sha_file)
                _assert_existing_release_file_safe(resolved_zip, kind="zip")
                _assert_existing_release_file_safe(sha_file, kind="sha256", paired_zip=resolved_zip)
                if resolved_zip.exists():
                    had_prior_zip = True
                    prior_bytes = resolved_zip.read_bytes()
                    prior_sha256 = hashlib.sha256(prior_bytes).hexdigest()
                    backup_zip, bk_fd, backup_zip_id = _open_exclusive_temp_file(resolved_zip.parent, f"{resolved_zip.name}.prev")
                    bk_stream = os.fdopen(bk_fd, "wb")
                    with bk_stream as bstream:
                        bstream.write(prior_bytes)
                        bstream.flush()
                        os.fsync(bstream.fileno())

                _write_publish_state_atomic(publish_state_path, {
                    "phase": "replacing",
                    "newSha256": digest,
                    "priorSha256": prior_sha256,
                    "zipName": resolved_zip.name,
                    "backupName": backup_zip.name if backup_zip is not None else None,
                    "backupDev": backup_zip_id[0] if backup_zip_id is not None else None,
                    "backupIno": backup_zip_id[1] if backup_zip_id is not None else None,
                    "hadPriorZip": had_prior_zip,
                })
                wrote_own_state = True

                os.replace(tmp_zip, resolved_zip)
                zip_replaced = True
                tmp_zip = None
                tmp_zip_id = None

                os.replace(tmp_sha, sha_file)
                tmp_sha = None
                tmp_sha_id = None
                # Both ZIP and sidecar are atomically committed: NEVER roll back or fail on post-commit temp cleanup (Carbon R8 P2-1 / Astra R9 P1-7).
                zip_replaced = False
                _remove_publish_state_safe(publish_state_path)
                wrote_own_state = False
            except Exception:
                keep_backup = False
                if zip_replaced:
                    try:
                        if had_prior_zip and backup_zip is not None and backup_zip.exists():
                            os.replace(backup_zip, resolved_zip)
                            backup_zip = None
                            backup_zip_id = None
                        elif not had_prior_zip:
                            resolved_zip.unlink(missing_ok=True)
                    except OSError:
                        # Preserve prior ZIP backup AND publish state on disk if rollback replace failed so next locked publish recovers cleanly (Astra R7 P1-3 / R9 P1-6).
                        keep_backup = True
                if not keep_backup:
                    # Only remove publish_state_path if THIS call wrote it; preserve prior publisher's state if recovery hit a transient error (Astra R11 #9).
                    if wrote_own_state:
                        _remove_publish_state_safe(publish_state_path)
                    _unlink_owned_temp(backup_zip, backup_zip_id)
                    backup_zip = None
                    backup_zip_id = None
                raise

        _unlink_owned_temp(backup_zip, backup_zip_id)
        backup_zip = None
        backup_zip_id = None
        return resolved_zip, digest
    except Exception:
        _unlink_owned_temp(tmp_zip, tmp_zip_id)
        _unlink_owned_temp(tmp_sha, tmp_sha_id)
        raise


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build single-directory P0' IDC AI Pro runtime bundle.")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT, help="New or empty directory output (when --zip not set)")
    parser.add_argument("--zip", type=Path, default=None, help="Optional output zip path")
    parser.add_argument("--sanitized", action="store_true", help="Build sanitized partner bundle with leak check")
    args = parser.parse_args(argv)

    if args.zip is not None:
        zpath, digest = build_p0_zip(args.zip, repo=ROOT, sanitized=args.sanitized)
        print(json.dumps({"ok": True, "zip": str(zpath), "sha256": digest, "sanitized": args.sanitized}))
        return 0

    _assert_raw_path_no_symlinks(args.out_dir)
    _validate_out_dir(args.out_dir.resolve(), ROOT)
    staged = stage_p0_runtime_dir(args.out_dir, repo=ROOT, sanitized=args.sanitized)
    print(json.dumps({"ok": True, "dir": str(staged), "sanitized": args.sanitized}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
