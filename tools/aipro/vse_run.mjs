// Node 包装器：运行内嵌 vse_core，并由受管 Node 进程原子落盘成品（DLP 适配）。
import { spawnSync } from 'node:child_process';
import { existsSync, lstatSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  buildIsolatedPythonEnv,
  cleanupPrivateTempDir,
  createPrivateTempDir,
  decodeAndVerifyFile,
  filterSafeStderr,
  publishBundleDir,
  readBoundedJsonFile,
  resolveManagedPython,
  sha256,
  verifyFullSignBundle,
} from './vse_runtime.mjs';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const bundledCore = path.join(scriptDir, 'vse_core');
const sourceRoot = path.resolve(scriptDir, '../..');
const vseCoreDir = !existsSync(bundledCore) && path.basename(scriptDir) === 'aipro' &&
  path.basename(path.dirname(scriptDir)) === 'tools' && existsSync(path.join(sourceRoot, 'services/agent_cli/aipro.py'))
  ? sourceRoot : bundledCore;

const STATUS_TO_EXIT = {
  ok: 0,
  empty: 10,
  no_snapshot: 11,
  not_found: 12,
  blocked: 13,
  db_unavailable: 20,
  invalid_request: 21,
  internal_error: 70,
};
const ALLOWED_COMMANDS = new Set([
  'help', 'capabilities', 'sign-daily.show', 'sign-daily.inspect', 'project-overview.list', 'project-overview.show',
  'deliverable-forms.list', 'deliverable-forms.query', 'tir-report.show', null,
]);
const ALLOWED_SOURCES = new Set(['archive', 'fixture', 'txt', 'sqlite', 'static', null]);
const ENVELOPE_KEYS = new Set(['schemaVersion', 'command', 'status', 'data', 'error', 'meta', 'artifacts']);
const META_KEYS = new Set(['source', 'redaction', 'truncated', 'lists', 'warnings', 'paletteSource']);
const ERROR_CODES = {
  no_snapshot: new Set([
    'report_absent', 'scope_absent', 'form_snapshot_absent', 'tir_report_absent',
  ]),
  not_found: new Set([
    'phase_absent', 'workspace_project_absent',
  ]),
  blocked: new Set([
    'input_budget_exceeded', 'scope_unverified', 'gate_unverified', 'manual_eml_unavailable',
    'long_cycle_review', 'status_code_unmapped', 'sign_version_mismatch', 'artifact_budget_exceeded',
    'output_budget_exceeded', 'encrypted_xlsx_requires_txt_or_com', 'protected_workbook', 'conclusions_unverified',
    'review_digest_mismatch', 'conclusions_budget_exceeded', 'review_item_unrenderable', 'excel_com_unavailable',
    'excel_com_identity_unverified', 'excel_com_read_failed', 'excel_com_timeout',
  ]),
  db_unavailable: new Set([
    'db_missing', 'open_failed', 'ambiguous_root', 'invalid_project_registry',
    'schema_missing', 'busy', 'read_timeout', 'invalid_database',
    'wal_access', 'evidence_incomplete', 'invalid_snapshot_time',
  ]),
  invalid_request: new Set([
    'invalid_arguments', 'invalid_date', 'invalid_timestamp', 'invalid_limit',
    'invalid_workspace_project', 'binding_conflict', 'fixture_project', 'baseline_pair_required',
    'invalid_baseline_date', 'artifact_options', 'unsupported_filter', 'unsafe_path',
    'invalid_txt', 'input_unavailable', 'output_exists', 'output_parent_unavailable',
    'invalid_input', 'invalid_workbook', 'invalid_review_offset', 'review_digest_required',
  ]),
  internal_error: new Set([
    'unexpected_error', 'publish_failed', 'chart_cid_mismatch', 'vse_core_missing',
    'managed_python_missing', 'python_exec_failed', 'empty_pyout',
  ]),
};
const V2_ERROR_CODES = {
  invalid_request: new Set(['source_variant_mismatch', 'config_invalid', 'config_unavailable', 'invalid_table']),
  blocked: new Set([
    'dual_source_conflict', 'dual_scope_incomplete', 'dual_date_mismatch',
    'config_budget_exceeded', 'rich_png_unavailable',
  ]),
};
const OUTPUT_REQUEST_ERRORS = new Set(['output_exists', 'output_parent_unavailable', 'unsafe_path']);

const ALLOWED_SKILL_FILES = new Set([
  'external.svg',
  'sections.svg',
  'approval.svg',
  'risk.svg',
  'section.svg',
  'ncr-cost.svg',
  'report.eml',
  'external.png',
  'sections.png',
  'approval.png',
  'risk.png',
  'section.png',
  'ncr-cost.png',
  '3D单签署进展汇总.md',
  'remind.txt',
]);

function requestContract(args) {
  const schemaFlags = args.filter(arg => arg === '--response-schema');
  const schemaVersion = schemaFlags.length === 1 && args[args.indexOf('--response-schema') + 1] === '2.0'
    ? '2.0' : '1.0';
  let command = null;
  for (const [i, arg] of args.entries()) {
    if (['help', 'capabilities', '--help'].includes(arg)) {
      command = arg === '--help' ? 'help' : arg;
      break;
    }
    const compound = arg === 'tir-report' ? 'tir-report.show' : `${arg}.${args[i + 1]}`;
    if (ALLOWED_COMMANDS.has(compound)) {
      command = compound;
      break;
    }
  }
  const value = flag => args.includes(flag) ? args[args.indexOf(flag) + 1] : undefined;
  return {
    schemaVersion, command, dual: args.includes('--tdc-input-file'), externalConfig: args.includes('--config-dir'),
    project: value('--project'), tdcProject: value('--tdc-project'),
    day: value('--business-date'), baselineDay: value('--baseline-date'),
    target: value('--out-dir'), charts: args.includes('--charts'), richPng: args.includes('--rich-png'),
    summary: args.includes('--summary-md'), remind: args.includes('--remind'), eml: args.includes('--eml'),
    fullBundle: args.includes('--require-full-bundle'), remindLimit: Number(value('--remind-limit') ?? 700),
  };
}

function prepareCliArgs(rawArgs) {
  const args = [...rawArgs];
  const wantsChartOrEml = args.includes('--charts') || args.includes('--chart') || args.includes('--eml');
  if (request.schemaVersion === '1.0' && wantsChartOrEml && !args.includes('--rich-png') &&
    !args.includes('--no-rich-png')) {
    return ['--rich-png', ...args];
  }
  return args;
}

function errorEnvelope(code, { status = 'internal_error', command = null, source = null, schemaVersion } = {}) {
  return JSON.stringify({
    schemaVersion,
    command,
    status,
    data: null,
    error: { code, retryable: false },
    meta: { source, redaction: 'business-minimal-v1', truncated: false, lists: {}, warnings: [] },
    artifacts: [],
  }) + '\n';
}

function errorResponse(code, options = {}) {
  return {
    exitCode: STATUS_TO_EXIT[options.status ?? 'internal_error'],
    line: errorEnvelope(code, { schemaVersion: request.schemaVersion, ...options }),
  };
}

function isObject(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function validMeta(meta, source) {
  return isObject(meta) &&
    Object.keys(meta).every((key) => META_KEYS.has(key)) &&
    ALLOWED_SOURCES.has(meta.source) && meta.source === source &&
    meta.redaction === 'business-minimal-v1' &&
    typeof meta.truncated === 'boolean' &&
    isObject(meta.lists) && Array.isArray(meta.warnings) &&
    (!Object.hasOwn(meta, 'paletteSource') || ['default', 'stored_report'].includes(meta.paletteSource));
}

const SHA256_RE = /^[0-9a-f]{64}$/;
const MAX_STDOUT_BYTES = 32 * 1024;

function hasKeys(obj, keys) {
  return isObject(obj) && Object.keys(obj).length === keys.length && keys.every(key => Object.hasOwn(obj, key));
}

function validDay(value) {
  if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000')) return false;
  const stamp = new Date(value + 'T00:00:00Z');
  return Number.isFinite(stamp.getTime()) && stamp.toISOString().slice(0, 10) === value;
}

function manifestMatches(manifest, digest, roles, day) {
  if (!hasKeys(manifest, ['version', 'day', 'files']) || manifest.version !== 1 ||
    !validDay(manifest.day) ||
    (day !== undefined && manifest.day !== day) ||
    !Array.isArray(manifest.files) || manifest.files.length !== roles.length) return false;
  const files = [];
  for (const [i, file] of manifest.files.entries()) {
    if (!hasKeys(file, ['role', 'sha256']) || file.role !== roles[i] ||
      typeof file.sha256 !== 'string' || !SHA256_RE.test(file.sha256)) return false;
    files.push({ role: file.role, sha256: file.sha256 });
  }
  // Manifest keys are ASCII and all values are strings or integers.
  const canonical = JSON.stringify({ day: manifest.day, files, version: 1 });
  return digest === (roles.length === 2 ? sha256(Buffer.from(canonical, 'utf8')) : files[0].sha256);
}

function validSettingsEvidence(data, externalConfig) {
  if (![data.rulesDigest, data.rosterDigest].every(value => typeof value === 'string' && SHA256_RE.test(value))) {
    return false;
  }
  if (data.seedVersion !== null && typeof data.seedVersion !== 'string') return false;
  if (!externalConfig) {
    return data.settingsSource === 'release_seed' && data.configVersion === null && data.configRevision === null &&
      data.rosterMode === 'seed' && data.rulesMode === 'seed';
  }
  return data.settingsSource === 'external_config' && data.configVersion === 1 &&
    Number.isInteger(data.configRevision) && data.configRevision >= 0 &&
    [data.rosterMode, data.rulesMode].every(mode => ['overlay', 'replace'].includes(mode));
}

function validInputEvidence(env, req) {
  if (env.meta.source !== 'txt') return false;
  const data = env.command === 'sign-daily.inspect' ? env.data : env.data.provenance;
  if (!isObject(data) || !['ibom', 'tdc', 'dual'].includes(data.sourceVariant) ||
    req.dual !== (data.sourceVariant === 'dual') || !validSettingsEvidence(data, req.externalConfig)) return false;
  const roles = req.dual ? ['ibom', 'tdc'] : [data.sourceVariant];
  if (!manifestMatches(data.inputManifest, data.inputSha256, roles, req.day ?? env.data.businessDate) ||
    data.inputManifest.day !== env.data.businessDate) return false;
  if (req.baselineDay === undefined) {
    if (data.baselineManifest !== null || data.baselineSha256 !== null) return false;
  } else if (!manifestMatches(data.baselineManifest, data.baselineSha256, roles, req.baselineDay) ||
    data.baselineManifest.day >= data.inputManifest.day) return false;
  const binding = data.projectBinding;
  const canonical = req.project?.trim() || null;
  if (!hasKeys(binding, ['canonical', 'ibom', 'tdc']) || binding.canonical !== canonical ||
    binding.ibom !== (roles.includes('ibom') ? canonical : null) ||
    binding.tdc !== (roles.includes('tdc') ? req.tdcProject?.trim() || canonical : null)) return false;
  const dates = data.dateEvidence;
  if (!hasKeys(dates, ['input', 'baseline']) || !hasKeys(dates.input, roles) ||
    !hasKeys(dates.baseline, data.baselineManifest ? roles : [])) return false;
  return [...Object.values(dates.input), ...Object.values(dates.baseline)]
    .every(evidence => ['user_declared', 'host_attested'].includes(evidence));
}

function normalizeTargetRel(targetDir) {
  return String(targetDir).replace(/\\/g, '/').replace(/\/+$/, '');
}

function validSigningFiles(pyout, req) {
  if (req.eml) return false;
  const expected = new Map();
  if (req.summary) expected.set('3D单签署进展汇总.md', ['summary-md', 'text/markdown']);
  if (req.remind) expected.set('remind.txt', ['remind-txt', 'text/plain']);
  if (req.charts) {
    for (const role of ['external', 'sections', 'approval']) {
      expected.set(`${role}.svg`, [role, 'image/svg+xml']);
      if (req.richPng || req.fullBundle) expected.set(`${role}.png`, [`${role}-png`, 'image/png']);
    }
  }
  if (expected.size !== pyout.files.length || (req.fullBundle && expected.size !== 8)) return false;
  if (!expected.size) return pyout.targetDir == null;
  if (!req.target || normalizeTargetRel(req.target) !== normalizeTargetRel(pyout.targetDir)) return false;
  return pyout.files.every(file => {
    const kind = expected.get(file?.fileName);
    return kind && file.role === kind[0] && file.mimeType === kind[1];
  });
}

function validArtifactManifestMatch(targetDir, artifacts, files) {
  const normTarget = normalizeTargetRel(targetDir);
  if (!normTarget || artifacts.length !== files.length) return false;
  const byRel = new Map();
  const seenNames = new Set();
  for (const file of files) {
    if (!isObject(file)) return false;
    const { role, fileName, mimeType, bytes, sha256 } = file;
    if (typeof role !== 'string' || !role || typeof fileName !== 'string' || !ALLOWED_SKILL_FILES.has(fileName)) {
      return false;
    }
    if (seenNames.has(fileName)) return false;
    seenNames.add(fileName);
    if (typeof mimeType !== 'string' || !mimeType) return false;
    if (!Number.isInteger(bytes) || bytes < 0) return false;
    if (typeof sha256 !== 'string' || !SHA256_RE.test(sha256)) return false;
    if (typeof file.content !== 'string') return false;
    try {
      decodeAndVerifyFile(file, ALLOWED_SKILL_FILES);
    } catch {
      return false;
    }
    byRel.set(`${normTarget}/${fileName}`, file);
  }
  const matchedRels = new Set();
  for (const art of artifacts) {
    if (!isObject(art)) return false;
    const rel = art.relativePath;
    if (typeof rel !== 'string' || matchedRels.has(rel)) return false;
    const file = byRel.get(rel);
    if (!file) return false;
    if (art.kind !== file.role || art.mime !== file.mimeType || art.bytes !== file.bytes || art.sha256 !== file.sha256) {
      return false;
    }
    matchedRels.add(rel);
  }
  return matchedRels.size === byRel.size;
}

function validatePyout(pyout, childStatus, req) {
  if (!isObject(pyout) || !Number.isInteger(pyout.exitCode) || pyout.exitCode !== childStatus) return false;
  if (typeof pyout.stdoutLine !== 'string' || !pyout.stdoutLine) return false;
  const line = pyout.stdoutLine.replace(/\r?\n$/, '');
  if (/[\r\n]/.test(line)) return false;
  if (Buffer.byteLength(line + '\n', 'utf-8') > MAX_STDOUT_BYTES) return false;

  let env;
  try {
    env = JSON.parse(line);
  } catch {
    return false;
  }
  if (!isObject(env)) return false;
  const keys = Object.keys(env);
  if (keys.length !== ENVELOPE_KEYS.size || !keys.every((key) => ENVELOPE_KEYS.has(key))) return false;
  if (env.schemaVersion !== req.schemaVersion || env.command !== req.command || env.command !== pyout.command) return false;
  if (typeof env.status !== 'string' || !Object.hasOwn(STATUS_TO_EXIT, env.status)) return false;
  if (STATUS_TO_EXIT[env.status] !== pyout.exitCode) return false;
  if (Object.hasOwn(pyout, 'status') && pyout.status !== env.status) return false;
  if (!validMeta(env.meta, pyout.source) || !Array.isArray(env.artifacts) || !Array.isArray(pyout.files)) return false;

  const noFiles = pyout.targetDir == null && pyout.files.length === 0 && env.artifacts.length === 0;
  if (env.status === 'ok' || env.status === 'empty') {
    if (env.command === null || env.error !== null || !isObject(env.data)) return false;
    if (env.status === 'empty' && env.command !== 'deliverable-forms.query') return false;
    if (req.schemaVersion === '2.0' && (!validInputEvidence(env, req) || !validSigningFiles(pyout, req))) return false;
    if (env.command === 'sign-daily.inspect') return noFiles;
    const hasFiles = typeof pyout.targetDir === 'string' && pyout.targetDir.length > 0 &&
      pyout.files.length > 0 && validArtifactManifestMatch(pyout.targetDir, env.artifacts, pyout.files);
    if (req.fullBundle) {
      if (!hasFiles || req.schemaVersion !== '2.0' || env.command !== 'sign-daily.show') return false;
      try {
        const byName = new Map(pyout.files.map(file => [file.fileName, file]));
        verifyFullSignBundle(env.artifacts, normalizeTargetRel(pyout.targetDir),
          name => decodeAndVerifyFile(byName.get(name), ALLOWED_SKILL_FILES), req.remindLimit);
      } catch {
        return false;
      }
    }
    return noFiles || hasFiles;
  }

  const { error } = env;
  if (env.data !== null || !noFiles || !hasKeys(error, ['code', 'retryable'])) return false;
  const allowed = ERROR_CODES[env.status]?.has(error.code) ||
    (req.schemaVersion === '2.0' && V2_ERROR_CODES[env.status]?.has(error.code));
  const retryable = env.status === 'db_unavailable' && ['busy', 'read_timeout'].includes(error.code);
  return Boolean(allowed) && error.retryable === retryable;
}

function run(state) {
  try {
    if (!lstatSync(vseCoreDir).isDirectory()) return errorResponse('vse_core_missing');
  } catch (err) {
    const missing = err?.code === 'ENOENT' || err?.code === 'ENOTDIR';
    return errorResponse(missing ? 'vse_core_missing' : 'unexpected_error');
  }

  let py;
  try {
    py = resolveManagedPython();
  } catch (err) {
    return errorResponse(err?.code === 'managed_python_missing' ? 'managed_python_missing' : 'unexpected_error');
  }

  state.tmpHandle = createPrivateTempDir('vse-aipro-');
  const pyoutPath = path.join(state.tmpHandle.dir, 'result.pyout.json');
  const cwd = process.cwd();
  const cliArgs = prepareCliArgs(process.argv.slice(2));
  const env = buildIsolatedPythonEnv(vseCoreDir);
  let child;
  try {
    child = spawnSync(
      py,
      ['-B', '-P', '-m', 'services.agent_cli.aipro', '--pyout', pyoutPath, ...cliArgs],
      { cwd, env, encoding: 'utf-8', maxBuffer: 8 * 1024 * 1024 },
    );
  } catch {
    return errorResponse('python_exec_failed');
  }
  const safeErr = filterSafeStderr(child.stderr);
  if (safeErr) process.stderr.write(safeErr);
  if (child.error || child.signal !== null || typeof child.status !== 'number') {
    return errorResponse('python_exec_failed');
  }

  let pyout;
  try {
    pyout = request.fullBundle ? readBoundedJsonFile(pyoutPath, 20 * 1024 * 1024) :
      JSON.parse(readFileSync(pyoutPath, 'utf-8'));
  } catch (err) {
    return errorResponse(err?.code === 'ENOENT' ? 'python_exec_failed' : 'empty_pyout');
  }
  if (!validatePyout(pyout, child.status, request)) return errorResponse('empty_pyout');

  const { exitCode, command, source, targetDir, files, stdoutLine } = pyout;
  if ((exitCode === 0 || exitCode === 10) && targetDir && files.length > 0) {
    try {
      publishBundleDir(cwd, targetDir, files, {
        vseCoreDir, allowedNames: ALLOWED_SKILL_FILES, syncFiles: request.fullBundle,
      });
    } catch (err) {
      if (OUTPUT_REQUEST_ERRORS.has(err?.code)) {
        return errorResponse(err.code, { status: 'invalid_request', command, source });
      }
      return errorResponse('publish_failed', { command, source });
    }
  }
  return { exitCode, line: stdoutLine.endsWith('\n') ? stdoutLine : stdoutLine + '\n' };
}

const request = requestContract(process.argv.slice(2));
const state = {};
let response;
try {
  response = run(state);
} catch {
  response = errorResponse('unexpected_error');
} finally {
  cleanupPrivateTempDir(state.tmpHandle);
}
process.exitCode = response.exitCode;
process.stdout.write(response.line);
