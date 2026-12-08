// P0-4 & Carbon R4-P0-1 真实 IDC AI Pro WorkPackage 宿主脚本协议适配器
// 严格对齐宿主 req.input.inputValues + runId + inputSnapshots[].role/(snapshotPath|path) 协议，受管 Node 原子写 --result。
import path from 'node:path';

import {
  assertSafeDirChain,
  commitStageOutputs,
  ensureLocalDirectory,
  parseUtf8JsonBuffer,
  readBoundedFileBytes,
  readLocalFile,
  sha256,
} from '../vse_runtime.mjs';
import { openStateDb, resolveStateDbPath } from './db.mjs';
import {
  VseRuntimeError,
  assertPlainBytes,
  fail,
  gate,
  normalizeExternalErrorCode,
} from './io_safe.mjs';
import { seedRosterIfEmpty } from './roster_cas.mjs';
import { runSignDailyPipeline } from './sign_daily_service.mjs';

const STAGE_DELIVERABLE_ROLES = [
  ['dashboard_html', 'dashboard.html', 'text/html'],
  ['details_xlsx', 'details.xlsx', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'],
  ['summary_md', '3D单签署进展汇总.md', 'text/markdown'],
  ['remind_txt', 'remind.txt', 'text/plain'],
  ['chart_external', 'external.svg', 'image/svg+xml'],
  ['chart_sections', 'sections.svg', 'image/svg+xml'],
  ['chart_approval', 'approval.svg', 'image/svg+xml'],
  ['chart_external_png', 'external.png', 'image/png'],
  ['chart_sections_png', 'sections.png', 'image/png'],
  ['chart_approval_png', 'approval.png', 'image/png'],
  ['report_envelope', 'report_envelope.json', 'application/json'],
];

const ALLOWED_STAGE_FILES = new Set(STAGE_DELIVERABLE_ROLES.map(([, fileName]) => fileName));

const INPUT_ERROR_CODES = new Set([
  'E_INVALID_WP_ARGS',
  'E_INVALID_WP_REQUEST',
  'E_MISSING_WP_INPUT',
  'E_DUPLICATE_WP_SNAPSHOT',
  'E_INVALID_WP_SNAPSHOT',
  'E_MERGED_SUMMARY',
  'E_WORKBOOK_HEADERS',
  'E_CROSS_SOURCE_BASELINE',
  'E_BASELINE_PAIR_REQUIRED',
  'E_INVALID_BASELINE_DATE',
  'E_INVALID_REQUEST',
  'E_FILE_NOT_FOUND',
  'E_OUTPUT_EXISTS',
  'E_INPUT_BUDGET',
  'E_UNSAFE_PATH',
  'E_CORE_INPUT_REJECTED',
  'E_CORE_LONG_CYCLE_REVIEW',
  'E_CORE_CONCLUSIONS_UNVERIFIED',
  'E_CORE_SCOPE_ABSENT',
  'unsafe_path',
  'input_budget_exceeded',
  'ENOENT',
  'ENOTDIR',
  'EEXIST',
]);

const NON_RETRYABLE_CORE_STATUSES = new Set(['invalid_request', 'no_snapshot', 'not_found', 'blocked']);

function parseWpArgv(argv) {
  let requestPath = null;
  let resultPath = null;
  let runtimeRoot = null;
  let vseCoreDir = null;
  const readFlagVal = (idx, tok, flag) => {
    if (tok === flag) {
      gate(idx + 1 < argv.length && !String(argv[idx + 1]).startsWith('--'), 'E_INVALID_WP_ARGS', `${flag} requires value`);
      return { value: String(argv[idx + 1]), nextIdx: idx + 1 };
    }
    if (tok.startsWith(`${flag}=`)) {
      return { value: tok.slice(flag.length + 1), nextIdx: idx };
    }
    return null;
  };
  let hasRuntimeRootFlag = false;
  let hasVseCoreFlag = false;
  for (let i = 0; i < argv.length; i++) {
    const tok = String(argv[i]);
    let hit = readFlagVal(i, tok, '--request');
    if (hit) { requestPath = hit.value; i = hit.nextIdx; continue; }
    hit = readFlagVal(i, tok, '--result');
    if (hit) { resultPath = hit.value; i = hit.nextIdx; continue; }
    hit = readFlagVal(i, tok, '--runtime-root');
    if (hit) { runtimeRoot = hit.value; hasRuntimeRootFlag = true; i = hit.nextIdx; continue; }
    hit = readFlagVal(i, tok, '--vse-core');
    if (hit) { vseCoreDir = hit.value; hasVseCoreFlag = true; i = hit.nextIdx; continue; }
  }
  gate(typeof requestPath === 'string' && requestPath.trim().length > 0, 'E_INVALID_WP_ARGS', '--request <path> is required');
  gate(typeof resultPath === 'string' && resultPath.trim().length > 0, 'E_INVALID_WP_ARGS', '--result <path> is required');
  if (hasRuntimeRootFlag) {
    gate(typeof runtimeRoot === 'string' && runtimeRoot.trim().length > 0, 'E_INVALID_WP_ARGS', '--runtime-root cannot be empty');
  }
  if (hasVseCoreFlag) {
    gate(typeof vseCoreDir === 'string' && vseCoreDir.trim().length > 0, 'E_INVALID_WP_ARGS', '--vse-core cannot be empty');
  }
  return {
    requestPath: requestPath.trim(),
    resultPath: resultPath.trim(),
    runtimeRoot: hasRuntimeRootFlag ? runtimeRoot.trim() : null,
    vseCoreDir: hasVseCoreFlag ? vseCoreDir.trim() : null,
  };
}

function extractInputValues(req) {
  if (req.input !== undefined) {
    gate(req.input !== null && typeof req.input === 'object' && !Array.isArray(req.input),
      'E_INVALID_WP_REQUEST', 'request.input must be object');
    if (req.input.inputValues !== undefined) {
      gate(
        req.input.inputValues !== null && typeof req.input.inputValues === 'object' && !Array.isArray(req.input.inputValues),
        'E_INVALID_WP_REQUEST',
        'request.input.inputValues must be object',
      );
      return req.input.inputValues;
    }
  }
  if (req.inputs !== undefined) {
    gate(req.inputs !== null && typeof req.inputs === 'object' && !Array.isArray(req.inputs),
      'E_INVALID_WP_REQUEST', 'request.inputs must be object');
    return req.inputs;
  }
  return {};
}

// Exact Python 3 str.strip() Unicode whitespace set (excludes U+FEFF BOM, Astra R7 P2-5).
const PY_STRIP_WS_RE = /^[\t\n\v\f\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\t\n\v\f\r \x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/g;

// Exact parity with services/agent_cli/aipro.py:_require_run_id: required, Python strip() non-empty, Unicode code-point length <= 128, no Cc/Cs (Astra R6 P2-3 / R7 P2-5).
function validateRequiredRunId(req) {
  gate(typeof req.runId === 'string' && req.runId.replace(PY_STRIP_WS_RE, '').length > 0, 'E_INVALID_WP_REQUEST', 'runId is required');
  const codePoints = [...req.runId];
  gate(codePoints.length <= 128, 'E_INVALID_WP_REQUEST', 'runId exceeds 128 Unicode code points');
  for (const ch of codePoints) {
    const cp = ch.codePointAt(0);
    if (cp <= 0x1f || (cp >= 0x7f && cp <= 0x9f) || (cp >= 0xd800 && cp <= 0xdfff)) {
      fail('E_INVALID_WP_REQUEST', 'Invalid control or surrogate character in runId');
    }
  }
  return req.runId;
}

function findSnapshotPath(req, role, inputValues) {
  if (req.inputSnapshots !== undefined && req.inputSnapshots !== null) {
    gate(Array.isArray(req.inputSnapshots), 'E_INVALID_WP_REQUEST', 'inputSnapshots must be array');
    const matches = [];
    for (const snap of req.inputSnapshots) {
      if (!snap || typeof snap !== 'object' || Array.isArray(snap)) continue;
      const snapRole = snap.role ?? snap.inputId ?? snap.id;
      if (snapRole === role) matches.push(snap);
    }
    gate(matches.length <= 1, 'E_DUPLICATE_WP_SNAPSHOT', `Duplicate snapshot binding for role ${role}`);
    if (matches.length === 1) {
      const candidate = matches[0].snapshotPath ?? matches[0].path;
      gate(typeof candidate === 'string' && candidate.trim().length > 0,
        'E_INVALID_WP_SNAPSHOT', `Empty snapshot path for role ${role}`);
      return candidate.trim();
    }
  }
  const fallback = inputValues[role];
  if (fallback === undefined || fallback === null || fallback === '') return null;
  gate(typeof fallback === 'string' && fallback.trim().length > 0, 'E_INVALID_WP_SNAPSHOT', `Invalid path for ${role}`);
  return fallback.trim();
}

function inputText(vals, key) {
  const val = vals[key];
  if (val === undefined || val === null) return null;
  gate(typeof val === 'string', 'E_INVALID_WP_REQUEST', `Input ${key} must be string`);
  const trimmed = val.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function inputBool(vals, key, defaultVal = false) {
  const val = vals[key];
  if (val === undefined || val === null || val === '') return defaultVal;
  if (typeof val === 'boolean') return val;
  if (typeof val === 'string') {
    const low = val.trim().toLowerCase();
    if (['1', 'true', 'yes', 'on'].includes(low)) return true;
    if (['0', 'false', 'no', 'off'].includes(low)) return false;
  }
  fail('E_INVALID_WP_REQUEST', `Invalid boolean value for ${key}`);
}

export function runWorkpackageStage(argv, { defaultRuntimeRoot, lockedRuntimeRoot = null }) {
  const { requestPath, resultPath, runtimeRoot, vseCoreDir } = parseWpArgv(argv);
  const reqBytes = readBoundedFileBytes(requestPath, 2 * 1024 * 1024);
  assertPlainBytes(reqBytes);
  let req;
  try {
    req = parseUtf8JsonBuffer(reqBytes);
  } catch {
    fail('E_INVALID_WP_REQUEST', 'Malformed request JSON');
  }
  gate(req && typeof req === 'object' && !Array.isArray(req), 'E_INVALID_WP_REQUEST', 'Request must be JSON object');
  validateRequiredRunId(req);
  gate(typeof req.candidateDir === 'string' && req.candidateDir.trim().length > 0, 'E_INVALID_WP_REQUEST', 'candidateDir is required');
  const candidateInfo = assertSafeDirChain(req.candidateDir.trim());

  const vals = extractInputValues(req);
  const reportFile = findSnapshotPath(req, 'report_file', vals);
  const project = inputText(vals, 'project');
  const businessDate = inputText(vals, 'business_date');
  gate(reportFile, 'E_MISSING_WP_INPUT', 'report_file input snapshot is required');
  gate(project, 'E_MISSING_WP_INPUT', 'project input is required');
  gate(businessDate, 'E_MISSING_WP_INPUT', 'business_date input is required');

  const baselineFile = findSnapshotPath(req, 'baseline_file', vals);
  const baselineDate = inputText(vals, 'baseline_date');
  const conclusionsFile = findSnapshotPath(req, 'conclusions_file', vals);
  const autoBaseline = inputBool(vals, 'auto_baseline', false);
  const allowDegraded = inputBool(vals, 'allow_degraded', false);
  const noRichPng = inputBool(vals, 'no_rich_png', false);

  // Enforce exact host baseline pairing rules at WP boundary (Astra R5 P2-5).
  if ((baselineFile && !baselineDate) || (!baselineFile && baselineDate)) {
    fail('E_BASELINE_PAIR_REQUIRED', 'baseline_file and baseline_date must be provided together');
  }

  // Single authoritative runtime root for both module loading and SQLite state (Astra R5 P1-6).
  let resolvedRoot;
  if (lockedRuntimeRoot) {
    resolvedRoot = path.resolve(lockedRuntimeRoot);
    if (runtimeRoot) {
      const normExplicit = process.platform === 'win32' ? path.resolve(runtimeRoot).toLowerCase() : path.resolve(runtimeRoot);
      const normLocked = process.platform === 'win32' ? resolvedRoot.toLowerCase() : resolvedRoot;
      gate(normExplicit === normLocked, 'E_RUNTIME_ROOT_NOT_FOUND', 'Runtime root mismatch between loader and adapter');
    }
  } else {
    resolvedRoot = path.resolve(runtimeRoot || defaultRuntimeRoot);
  }
  ensureLocalDirectory(resolvedRoot);
  assertSafeDirChain(resolvedRoot);

  const dbPath = resolveStateDbPath(resolvedRoot);
  const db = openStateDb(dbPath, { journalMode: 'WAL' });
  let runOut;
  try {
    seedRosterIfEmpty(db, { vseCoreDir });
    runOut = runSignDailyPipeline(db, {
      runtimeRoot: resolvedRoot,
      inputFile: reportFile,
      project,
      businessDate,
      baselineFile,
      baselineDate,
      autoBaseline,
      conclusionsFile,
      allowDegraded,
      richPng: allowDegraded ? !noRichPng : true,
      vseCoreDir,
    });
  } finally {
    db.close();
  }

  // Verify EVERY persisted snapshot artifact on disk (including archived source_input.xlsx) strictly matches bytes & SHA-256 (Astra R5 P1-5 / R7 P2-4).
  const expectedArtifacts = new Map(
    (Array.isArray(runOut.artifacts) ? runOut.artifacts : []).map((a) => [a.fileName, a]),
  );
  const readVerifiedPersistedArtifact = (fileName, expected) => {
    const srcPath = path.join(runOut.outputDir, fileName);
    let loaded;
    try {
      loaded = readLocalFile(srcPath, 32 * 1024 * 1024, { missing: true });
    } catch {
      fail('E_ARTIFACT_TAMPERED', `Persisted snapshot artifact unreadable or replaced: ${fileName}`);
    }
    if (!loaded) {
      fail('E_ARTIFACT_TAMPERED', `Persisted snapshot artifact missing on disk: ${fileName}`);
    }
    try {
      assertPlainBytes(loaded.bytes);
    } catch {
      fail('E_ARTIFACT_TAMPERED', `Persisted snapshot artifact failed plain-bytes integrity check: ${fileName}`);
    }
    const digest = sha256(loaded.bytes);
    gate(
      loaded.bytes.length === Number(expected.bytes) && digest === String(expected.sha256),
      'E_ARTIFACT_TAMPERED',
      `Persisted snapshot artifact tampered on disk: ${fileName}`,
    );
    return { bytes: loaded.bytes, digest };
  };

  const checkedFileNames = new Set();
  const filesToCommit = [];
  const artifacts = [];
  const outputs = {};
  for (const [role, fileName, mimeType] of STAGE_DELIVERABLE_ROLES) {
    const expected = expectedArtifacts.get(fileName);
    if (!expected) {
      if ((allowDegraded || runOut.degraded) && fileName.endsWith('.png')) continue;
      fail('E_INCOMPLETE_BUNDLE', `Expected deliverable missing from snapshot record: ${fileName}`);
    }
    checkedFileNames.add(fileName);
    const { bytes, digest } = readVerifiedPersistedArtifact(fileName, expected);
    const isText = mimeType.startsWith('text/') || mimeType === 'application/json' || mimeType === 'image/svg+xml';
    filesToCommit.push({
      fileName,
      encoding: isText ? 'utf-8' : 'base64',
      content: isText ? bytes.toString('utf8') : bytes.toString('base64'),
      bytes: bytes.length,
      sha256: digest,
    });
    artifacts.push({
      role,
      path: fileName,
      fileName,
      mimeType,
      bytes: bytes.length,
      sha256: digest,
    });
    outputs[role] = path.join(candidateInfo.resolved, fileName);
  }
  for (const [fileName, expected] of expectedArtifacts.entries()) {
    if (checkedFileNames.has(fileName)) continue;
    readVerifiedPersistedArtifact(fileName, expected);
  }

  const m = runOut.metrics;
  const rateText = m.totalRate === null ? '-' : `${m.totalRate}%`;
  const summaryText = `${runOut.project} (${runOut.businessDate} · ${runOut.sourceSystem.toUpperCase()})：`
    + `总单 ${m.totalFlows}（零件 ${m.totalParts}）、已完成 ${m.totalComplete}、待签 ${m.totalPending}、逾期 ${m.overdueCount}、`
    + `总完成率 ${rateText}${runOut.degraded ? '（降级模式）' : ''}`;

  const finalResult = {
    summary: summaryText,
    outputs,
    artifacts,
    metrics: {
      snapshot_id: runOut.snapshotId,
      source_system: runOut.sourceSystem,
      total_flows: m.totalFlows,
      total_parts: m.totalParts,
      total_complete: m.totalComplete,
      total_pending: m.totalPending,
      overdue_count: m.overdueCount,
      total_rate: m.totalRate,
      countersign_rate: m.countersignRate,
      t2_rate: m.t2Rate,
      dashboard_bytes: runOut.dashboardBytes,
      allow_degraded: Boolean(runOut.allowDegraded),
      degraded: Boolean(runOut.degraded),
      written: filesToCommit.map((f) => f.fileName),
    },
  };

  commitStageOutputs(candidateInfo.resolved, filesToCommit, ALLOWED_STAGE_FILES, resultPath, finalResult, candidateInfo);
  return finalResult;
}

export function mainWorkpackage(argv, { defaultRuntimeRoot, lockedRuntimeRoot = null }) {
  try {
    const res = runWorkpackageStage(argv, { defaultRuntimeRoot, lockedRuntimeRoot });
    process.stdout.write(JSON.stringify({ ok: true, summary: res.summary, outputsCount: Object.keys(res.outputs).length }) + '\n');
    return 0;
  } catch (err) {
    const code = normalizeExternalErrorCode(
      err instanceof VseRuntimeError ? err.code : err?.code,
      'E_WP_FAILED',
    );
    const coreStatus = String(err?.detail?.coreStatus || '').toLowerCase();
    const isInputErr = INPUT_ERROR_CODES.has(code)
      || INPUT_ERROR_CODES.has(err?.code)
      || NON_RETRYABLE_CORE_STATUSES.has(coreStatus);
    const prefix = isInputErr ? 'IDC_INPUT_ERROR:' : 'runtime_error:';
    // Strictly closed-set error code only: never echo untrusted internal messages (P1-9 / P2-2).
    process.stderr.write(`${prefix} ${code}\n`);
    return isInputErr ? 21 : 70;
  }
}
