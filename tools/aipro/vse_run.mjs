// Node 包装器：运行内嵌 vse_core，并由受管 Node 进程原子落盘成品（DLP 适配）。
import { spawnSync } from 'node:child_process';
import { lstatSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  buildIsolatedPythonEnv,
  cleanupPrivateTempDir,
  createPrivateTempDir,
  filterSafeStderr,
  publishBundleDir,
  resolveManagedPython,
} from './vse_runtime.mjs';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const vseCoreDir = path.join(scriptDir, 'vse_core');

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
const INTERNAL_ERROR_CODES = new Set([
  'unexpected_error', 'publish_failed', 'chart_cid_mismatch', 'vse_core_missing',
  'managed_python_missing', 'python_exec_failed', 'empty_pyout',
]);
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

function prepareCliArgs(rawArgs) {
  const args = [...rawArgs];
  const wantsChartOrEml = args.includes('--charts') || args.includes('--chart') || args.includes('--eml');
  if (wantsChartOrEml && !args.includes('--rich-png') && !args.includes('--no-rich-png')) {
    return ['--rich-png', ...args];
  }
  return args;
}

function errorEnvelope(code, { status = 'internal_error', command = null, source = null } = {}) {
  return JSON.stringify({
    schemaVersion: '1.0',
    command,
    status,
    data: null,
    error: { code, retryable: false },
    meta: { source, redaction: 'business-minimal-v1', truncated: false, lists: {}, warnings: [] },
    artifacts: [],
  }) + '\n';
}

function errorResponse(code, { status = 'internal_error', command = null, source = null } = {}) {
  return { exitCode: STATUS_TO_EXIT[status], line: errorEnvelope(code, { status, command, source }) };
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

function normalizeTargetRel(targetDir) {
  return String(targetDir).replace(/\\/g, '/').replace(/\/+$/, '');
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

function validatePyout(pyout, childStatus) {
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
  if (env.schemaVersion !== '1.0' || !ALLOWED_COMMANDS.has(env.command) || env.command !== pyout.command) return false;
  if (typeof env.status !== 'string' || !Object.hasOwn(STATUS_TO_EXIT, env.status)) return false;
  if (STATUS_TO_EXIT[env.status] !== pyout.exitCode) return false;
  if (Object.hasOwn(pyout, 'status') && pyout.status !== env.status) return false;
  if (!validMeta(env.meta, pyout.source) || !Array.isArray(env.artifacts) || !Array.isArray(pyout.files)) return false;

  const noFiles = pyout.targetDir == null && pyout.files.length === 0 && env.artifacts.length === 0;
  if (env.status === 'ok' || env.status === 'empty') {
    const hasFiles = typeof pyout.targetDir === 'string' && pyout.targetDir.length > 0 &&
      pyout.files.length > 0 && validArtifactManifestMatch(pyout.targetDir, env.artifacts, pyout.files);
    return env.error === null && isObject(env.data) && (noFiles || hasFiles);
  }

  const { error } = env;
  if (env.data !== null || !noFiles || !isObject(error)) return false;
  if (typeof error.code !== 'string' || typeof error.retryable !== 'boolean') return false;
  return env.status !== 'internal_error' || (
    Object.keys(error).length === 2 && error.retryable === false && INTERNAL_ERROR_CODES.has(error.code)
  );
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

  let raw;
  try {
    raw = readFileSync(pyoutPath, 'utf-8');
  } catch (err) {
    return errorResponse(err?.code === 'ENOENT' ? 'python_exec_failed' : 'empty_pyout');
  }

  let pyout;
  try {
    pyout = JSON.parse(raw);
  } catch {
    return errorResponse('empty_pyout');
  }
  if (!validatePyout(pyout, child.status)) return errorResponse('empty_pyout');

  const { exitCode, command, source, targetDir, files, stdoutLine } = pyout;
  if ((exitCode === 0 || exitCode === 10) && targetDir && files.length > 0) {
    try {
      publishBundleDir(cwd, targetDir, files, { vseCoreDir, allowedNames: ALLOWED_SKILL_FILES });
    } catch (err) {
      if (OUTPUT_REQUEST_ERRORS.has(err?.code)) {
        return errorResponse(err.code, { status: 'invalid_request', command, source });
      }
      return errorResponse('publish_failed', { command, source });
    }
  }
  return { exitCode, line: stdoutLine.endsWith('\n') ? stdoutLine : stdoutLine + '\n' };
}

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
