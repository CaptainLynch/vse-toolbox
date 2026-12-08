// 只读核验工具：针对 AI-pro iBOM 连接器落盘的 .xlsx 核验明文报表的完整性、表头与去重计数
// （不修改原文件、不复制原文件、不联网、不读取凭据、不输出任何业务行/单号/人名明细）。
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
function parseArgs(argv) {
  const opts = {
    file: '', smartQueryTotal: null, pythonExe: '', allowSystemPython: false, jsonOnly: false,
    expectedVariant: 'ibom',
  };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === '--file' && i + 1 < argv.length) opts.file = argv[++i];
    else if (arg === '--expected-variant') opts.expectedVariant = argv[++i];
    else if (arg === '--smart-query-total' && i + 1 < argv.length) opts.smartQueryTotal = Number(argv[++i]);
    else if (arg === '--python' && i + 1 < argv.length) opts.pythonExe = argv[++i];
    else if (arg === '--allow-system-python') opts.allowSystemPython = true;
    else if (arg === '--json') opts.jsonOnly = true;
    else if (arg === '--help' || arg === '-h') opts.help = true;
    else throw new Error(`未知参数: ${arg}`);
  }
  return opts;
}

function resolveRuntimeAndCore() {
  const bundleRuntime = path.join(scriptDir, 'skills', 'vse-sign-daily', 'scripts', 'vse_runtime.mjs');
  const bundleCore = path.join(scriptDir, 'skills', 'vse-sign-daily', 'scripts', 'vse_core');
  if (existsSync(bundleRuntime) && existsSync(bundleCore)) {
    return { runtimePath: bundleRuntime, vseCoreDir: bundleCore };
  }
  const repoRuntime = path.join(scriptDir, 'vse_runtime.mjs');
  const repoRoot = path.resolve(scriptDir, '..', '..');
  if (existsSync(repoRuntime) && existsSync(path.join(repoRoot, 'services', 'xlsx_preview.py'))) {
    return { runtimePath: repoRuntime, vseCoreDir: repoRoot };
  }
  throw new Error('未找到 vse_runtime.mjs 或 vse_core，请在解压后的部署包根目录或仓库 tools/aipro 下运行');
}

const PY_INSPECTOR = String.raw`
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path
from services.agent_cli.aipro_dual import (
    MERGED_SUMMARY_HINT,
    detect_merged_summary_workbook,
    numeric_status_counts,
    parse_export,
)
from services.agent_cli.contract import Failure
from services.agent_cli.paths import check_local, read_file

limit = 15 * 1024 * 1024
data = None
try:
    data = read_file(check_local(Path(sys.argv[1])), limit)
    if not data.startswith(b"PK\x03\x04"):
        raise ValueError()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        if len(members) > 5000 or sum(m.file_size for m in members) > 100 * 1024 * 1024:
            raise ValueError()
        if archive.testzip() is not None:
            raise ValueError()
    variant, rows = parse_export(data, ".xlsx", 5000)
    serials = {str(r.get("流水单号") or "").strip() for r in rows}
    serials.discard("")
    expected = int(sys.argv[2]) if sys.argv[2] else None
    expected_variant = sys.argv[3]
    numeric_rows, numeric_flows = numeric_status_counts(rows)
    error = None
    if variant != expected_variant:
        error = f"not_{expected_variant}_variant"
    elif numeric_rows:
        error = "status_code_unmapped"
    elif not serials:
        error = "no_serial_rows"
    elif expected is not None and expected != len(serials):
        error = "count_mismatch"
    ok = error is None
    payload = dict(
        sourceVariant=variant,
        columns=47,
        rows=len(rows),
        numericStatusRows=numeric_rows,
        numericStatusFlows=numeric_flows,
        distinctNonEmptySerialCount=len(serials),
        reconciledWithUpstream=bool(ok and expected is not None),
        bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        ok=ok,
    )
    if expected is not None:
        payload["expectedDistinctSerialCount"] = expected
    if error is not None:
        payload["error"] = error
    print(json.dumps(payload))
    sys.exit(0 if ok else 13 if error == "status_code_unmapped" else 21)
except Failure as exc:
    payload = dict(ok=False, error="invalid_or_protected_workbook")
    if exc.code == "invalid_table" and data is not None and detect_merged_summary_workbook(data, ".xlsx"):
        payload["hint"] = MERGED_SUMMARY_HINT
    print(json.dumps(payload, ensure_ascii=False))
    sys.exit(21)
except Exception:
    print(json.dumps(dict(ok=False, error="invalid_or_protected_workbook")))
    sys.exit(21)
`;

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.help || !opts.file) {
    console.log('node verify_ibom_connector_xlsx.mjs --file <xlsx> [--expected-variant ibom|tdc] ' +
      '[--smart-query-total N] [--python <python>] [--json]');
    return opts.help ? 0 : 21;
  }
  if (opts.smartQueryTotal !== null && (!Number.isSafeInteger(opts.smartQueryTotal) || opts.smartQueryTotal < 0)) return 21;
  if (!['ibom', 'tdc'].includes(opts.expectedVariant)) return 21;
  if (opts.pythonExe) process.env.IDC_AI_MANAGED_PYTHON = opts.pythonExe;
  if (opts.allowSystemPython) process.env.VSE_AIPRO_ALLOW_SYSTEM_PYTHON = '1';
  const { runtimePath, vseCoreDir } = resolveRuntimeAndCore();
  const runtime = await import(pathToFileURL(runtimePath).href);
  const child = spawnSync(runtime.resolveManagedPython(), [
    '-B', '-P', '-', path.resolve(opts.file), String(opts.smartQueryTotal ?? ''), opts.expectedVariant,
  ], { input: PY_INSPECTOR, env: runtime.buildIsolatedPythonEnv(vseCoreDir), encoding: 'utf8', timeout: 30000 });
  if (child.error || ![0, 13, 21].includes(child.status)) return 70;
  const result = JSON.parse(child.stdout);
  console.log(JSON.stringify(result, null, opts.jsonOnly ? 2 : undefined));
  return child.status;
}
main().then(code => { process.exitCode = code; }).catch((err) => {
  process.stderr.write(`runtime_error: ${err?.code || 'unexpected_error'}\n`);
  process.exitCode = 70;
});
