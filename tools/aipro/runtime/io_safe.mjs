// M1 全链路受管 Node 安全 I/O、DLP 头校验、明文发布/复制、纯 Node XLSX & UTF-8 BOM CSV 与全通道脱敏原语。
import { randomBytes } from 'node:crypto';
import {
  closeSync,
  existsSync,
  fstatSync,
  fsyncSync,
  lstatSync,
  mkdirSync,
  openSync,
  readdirSync,
  readFileSync,
  readSync,
  realpathSync,
  renameSync,
  rmdirSync,
  rmSync,
  unlinkSync,
  writeSync,
} from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  assertLocalPath,
  assertSafeDirChain,
  assertSafeFileName,
  assertSameDirectory,
  ensureLocalDirectory,
  readLocalFile,
  sha256,
} from '../vse_runtime.mjs';

export const DLP_HEADER = Buffer.from('17da5fa01633cd9abc5b6cbf14aa1e33', 'hex');
export const SQLITE_HEADER = Buffer.from('SQLite format 3\0', 'ascii');
export const ZIP_HEADER = Buffer.from('504b0304', 'hex');
export const UTF8_BOM = Buffer.from([0xef, 0xbb, 0xbf]);
export const SNAPSHOT_OWNER_MARKER = '.vse_snapshot_owner.json';

export const RUNTIME_ERROR_CODE_MAP = Object.freeze({
  ENOENT: 'E_FILE_NOT_FOUND',
  ENOTDIR: 'E_FILE_NOT_FOUND',
  EEXIST: 'E_OUTPUT_EXISTS',
  unsafe_path: 'E_UNSAFE_PATH',
  input_budget_exceeded: 'E_INPUT_BUDGET',
  managed_python_missing: 'E_MANAGED_PYTHON_MISSING',
  file_changed: 'E_FILE_CHANGED',
  output_exists: 'E_OUTPUT_EXISTS',
  publish_failed: 'E_PUBLISH_FAILED',
  invalid_json: 'E_INVALID_REQUEST',
  empty_pyout: 'E_CORE_FAILED',
});

export const ALLOWED_EXTERNAL_ERROR_CODES = new Set([
  'E_ARTIFACT_TAMPERED',
  'E_AUTH_EXPIRED',
  'E_BASELINE_INTEGRITY',
  'E_BASELINE_PAIR_REQUIRED',
  'E_CAS_CONFLICT',
  'E_COMPUTE_FAILED',
  'E_CONFIRM_DIGEST_MISMATCH',
  'E_CORE_CONCLUSIONS_UNVERIFIED',
  'E_CORE_FAILED',
  'E_CORE_INPUT_REJECTED',
  'E_CORE_LONG_CYCLE_REVIEW',
  'E_CORE_RICH_PNG_UNAVAILABLE',
  'E_CORE_SCOPE_ABSENT',
  'E_CROSS_SOURCE_BASELINE',
  'E_DASHBOARD_BUDGET',
  'E_DASHBOARD_POLICY',
  'E_DB_BUSY',
  'E_DB_CORRUPT',
  'E_DLP_CONTAINER',
  'E_DRAFT_ALREADY_FINALIZED',
  'E_DRAFT_NOT_FOUND',
  'E_DUPLICATE_ARTIFACT',
  'E_DUPLICATE_WP_SNAPSHOT',
  'E_EMPTY_ROSTER_CONFIRM_REQUIRED',
  'E_FILE_CHANGED',
  'E_FILE_FORMAT',
  'E_FILE_NOT_FOUND',
  'E_HUMAN_CONFIRM_REQUIRED',
  'E_IDEMPOTENCY_CONFLICT',
  'E_IDEMPOTENCY_KEY_REQUIRED',
  'E_INCOMPLETE_BUNDLE',
  'E_INPUT_BUDGET',
  'E_INVALID_BASELINE_DATE',
  'E_INVALID_CHANNEL',
  'E_INVALID_CONFIRM_DIGEST',
  'E_INVALID_FORMAT',
  'E_INVALID_PROBE',
  'E_INVALID_REQUEST',
  'E_INVALID_SITE',
  'E_INVALID_WP_ARGS',
  'E_INVALID_WP_REQUEST',
  'E_INVALID_WP_SNAPSHOT',
  'E_LEASE_BUSY',
  'E_LEASE_INVALID',
  'E_MANAGED_PYTHON_MISSING',
  'E_MERGED_SUMMARY',
  'E_METRICS_INVALID',
  'E_MISSING_WP_INPUT',
  'E_OUTPUT_EXISTS',
  'E_PREVIEW_MISMATCH',
  'E_PREVIEW_TOKEN_REQUIRED',
  'E_PUBLISH_FAILED',
  'E_REVISION_NOT_FOUND',
  'E_ROSTER_BLANK_ROW',
  'E_ROSTER_BUDGET',
  'E_ROSTER_CSV_PARSE',
  'E_ROSTER_EMPTY',
  'E_ROSTER_FORMULA_FORBIDDEN',
  'E_ROSTER_INVALID',
  'E_ROSTER_MISSING_SHEET',
  'E_ROSTER_NOT_INITIALIZED',
  'E_ROSTER_SEED_MISSING',
  'E_ROSTER_TRUNCATED',
  'E_RUNTIME_LOAD_FAILED',
  'E_RUNTIME_ROOT_NOT_FOUND',
  'E_SENSITIVE_INPUT',
  'E_SITE_MISMATCH',
  'E_SNAPSHOT_NOT_FOUND',
  'E_SQLITE_BUSY',
  'E_STALE_LEASE',
  'E_SUMMARY_SCHEMA',
  'E_TOKEN_ENCRYPTED_UNREADABLE',
  'E_TOKEN_METADATA',
  'E_UNEXPANDED_PATH',
  'E_UNEXPECTED',
  'E_UNKNOWN_COMMAND',
  'E_UNLOCK_EVIDENCE_REQUIRED',
  'E_UNSAFE_ARGUMENT',
  'E_UNSAFE_BRIDGE_ROOT',
  'E_UNSAFE_CREDENTIAL_MODE',
  'E_UNSAFE_PATH',
  'E_VSE_CORE_MISSING',
  'E_WORKBOOK_FORMAT',
  'E_WORKBOOK_HEADERS',
  'E_WP_FAILED',
  'E_XLSX_BOUNDS',
  'E_XLSX_INVALID_XML',
  'E_XLSX_LIMIT',
]);

export function normalizeExternalErrorCode(rawCode, fallback = 'E_UNEXPECTED') {
  if (typeof rawCode === 'string') {
    if (ALLOWED_EXTERNAL_ERROR_CODES.has(rawCode)) return rawCode;
    const mapped = RUNTIME_ERROR_CODE_MAP[rawCode];
    if (mapped && ALLOWED_EXTERNAL_ERROR_CODES.has(mapped)) return mapped;
  }
  return fallback;
}

const RUNTIME_DIR = path.dirname(fileURLToPath(import.meta.url));
const SENSITIVE_ASSIGN_RE = /((?:authorization|bearer|cookie|set-cookie|access_?token|refresh_?token|id_?token|session_?token|bot_?token|token|password|passwd|pwd|secret|client_?secret|private_?key|api_?key|apikey|session_?id|credential)\s*[:=]\s*)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;}"']+)/gi;
const BEARER_RE = /\b(Bearer\s+)[A-Za-z0-9._~+/=-]{6,}/gi;
const JWT_RE = /\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}\b/g;
const SYNTH_MARKER_RE = /SYNTH_(?:TOKEN|COOKIE|SECRET|CRED)_[A-Za-z0-9]+/g;
const SENSITIVE_KEY_RE = /^(?:password|passwd|pwd|access_?token|refresh_?token|id_?token|session_?token|bot_?token|token|cookie|set_?cookie|authorization|secret|client_?secret|private_?key|api_?key|apikey|credential)$/i;
const UNEXPANDED_ENV_RE = /(?:\$env:[A-Za-z_][A-Za-z0-9_]*|%[A-Za-z_][A-Za-z0-9_]*%|\$\{[^}]+\}|\$\([^)]+\))/i;
const ILLEGAL_XML_CTRL_RE = /[\x00-\x08\x0B\x0C\x0E-\x1F\uFFFE\uFFFF]/;
const FORMULA_TRIGGER_RE = /^[=+\-@\t\r]/;
const XLSX_MAX_CELL_CHARS = 32767;
const XLSX_MAX_ROWS = 1048576;
const XLSX_MAX_COLS = 16384;

export class VseRuntimeError extends Error {
  constructor(code, message = code, detail = undefined) {
    super(message);
    this.name = 'VseRuntimeError';
    this.code = code;
    this.detail = detail;
  }
}

export function fail(code, message = code, detail = undefined) {
  throw new VseRuntimeError(code, message, detail);
}

export function gate(condition, code, message = code, detail = undefined) {
  if (!condition) fail(code, message, detail);
}

export function hasPrefix(buf, expected) {
  return Buffer.isBuffer(buf) && buf.length >= expected.length
    && buf.subarray(0, expected.length).equals(expected);
}

export function assertPlainBytes(buf, expectedMagic = null, magicCode = 'E_FILE_FORMAT') {
  gate(Buffer.isBuffer(buf), 'E_FILE_FORMAT', 'buffer required');
  if (hasPrefix(buf, DLP_HEADER)) {
    fail('E_DLP_CONTAINER', 'File starts with enterprise DLP encrypted container header');
  }
  if (expectedMagic && !hasPrefix(buf, expectedMagic)) {
    fail(magicCode, 'File header does not match expected format');
  }
}

// Re-verify fd identity after openSync to close lstat->open TOCTOU (P1-5).
export function readFilePrefixSafe(filePath, length = 16) {
  const resolved = path.resolve(filePath);
  assertLocalPath(resolved);
  const dirInfo = assertSafeDirChain(path.dirname(resolved));
  const leafName = path.basename(resolved);
  assertSafeFileName(leafName);
  const target = path.join(dirInfo.resolved, leafName);
  const lst = lstatSync(target, { bigint: true });
  gate(!lst.isSymbolicLink() && lst.isFile(), 'E_UNSAFE_PATH', 'target must be regular file');
  const fd = openSync(target, 'r');
  try {
    const fst = fstatSync(fd, { bigint: true });
    gate(
      fst.isFile() && fst.dev === lst.dev && fst.ino === lst.ino,
      'E_UNSAFE_PATH',
      'file identity changed between lstat and open',
    );
    assertSameDirectory(dirInfo);
    const buf = Buffer.alloc(length);
    const n = readSync(fd, buf, 0, length, 0);
    return buf.subarray(0, n);
  } finally {
    closeSync(fd);
  }
}

// Verify on-disk bytes after close to prove enterprise DLP did not wrap written output (P1-5).
export function verifyDiskFilePlainAndDigest(filePath, expectedSha256, expectedMagic = null) {
  const head = readFilePrefixSafe(filePath, 16);
  if (head.length > 0) {
    assertPlainBytes(head, expectedMagic, 'E_PUBLISH_FAILED');
  }
  const { bytes } = readLocalFile(filePath, 64 * 1024 * 1024);
  if (bytes.length > 0) assertPlainBytes(bytes, expectedMagic, 'E_PUBLISH_FAILED');
  const actualSha = sha256(bytes);
  gate(actualSha === expectedSha256, 'E_PUBLISH_FAILED', 'On-disk digest verification mismatch');
  return { bytes: bytes.length, sha256: actualSha };
}

export function resolveSafeChildPath(dirInfo, leafName, allowedNames) {
  assertSafeFileName(leafName, allowedNames);
  const full = path.join(dirInfo.resolved, leafName);
  assertSameDirectory(dirInfo);
  return full;
}

export function resolveVseCoreDir(explicitCoreDir = null) {
  if (explicitCoreDir) {
    const info = assertSafeDirChain(explicitCoreDir);
    gate(existsSync(path.join(info.resolved, 'services', 'agent_cli', 'aipro.py')), 'E_VSE_CORE_MISSING');
    return info.resolved;
  }
  const bundled = path.resolve(RUNTIME_DIR, '..', 'vse_core');
  if (existsSync(path.join(bundled, 'services', 'agent_cli', 'aipro.py'))) {
    return assertSafeDirChain(bundled).resolved;
  }
  const repoRoot = path.resolve(RUNTIME_DIR, '..', '..', '..');
  if (existsSync(path.join(repoRoot, 'services', 'agent_cli', 'aipro.py'))) {
    return assertSafeDirChain(repoRoot).resolved;
  }
  fail('E_VSE_CORE_MISSING', 'Cannot locate authoritative vse_core directory');
}

export function assertExpandedAbsolutePath(rawPath, code = 'E_UNEXPANDED_PATH') {
  gate(typeof rawPath === 'string' && rawPath.trim().length > 0, code, 'Path must be non-empty string');
  const trimmed = rawPath.trim();
  gate(!/[\x00-\x1f\x7f]/.test(trimmed), code, 'Control character forbidden in path');
  gate(!UNEXPANDED_ENV_RE.test(trimmed), code, 'Unexpanded environment variable is forbidden');
  gate(!trimmed.startsWith('//') && !trimmed.startsWith('\\\\'), 'E_UNSAFE_PATH', 'UNC path is forbidden');
  if (process.platform === 'win32') {
    gate(/^[A-Za-z]:[\\/]/.test(trimmed), code, 'Windows path must be drive-rooted absolute');
  } else {
    gate(path.isAbsolute(trimmed), code, 'Path must be absolute');
  }
  const tail = process.platform === 'win32' ? trimmed.slice(3) : trimmed.slice(1);
  for (const seg of tail.split(/[\\/]+/).filter(Boolean)) {
    gate(seg !== '.' && seg !== '..', 'E_UNSAFE_PATH', 'Relative dot segment forbidden in path');
  }
  const normalized = process.platform === 'win32' ? trimmed.replace(/\//g, '\\') : trimmed;
  assertLocalPath(normalized);
  return path.resolve(normalized);
}

export function redactSensitiveText(input, extraMarkers = []) {
  let out = String(input ?? '');
  out = out.replace(SENSITIVE_ASSIGN_RE, '$1[REDACTED]');
  out = out.replace(BEARER_RE, '$1[REDACTED]');
  out = out.replace(JWT_RE, '[REDACTED_JWT]');
  out = out.replace(SYNTH_MARKER_RE, '[REDACTED_MARKER]');
  for (const marker of extraMarkers) {
    if (typeof marker === 'string' && marker.length >= 6) {
      out = out.split(marker).join('[REDACTED]');
    }
  }
  return out;
}

export function containsSensitiveCredentialPattern(input) {
  const text = String(input ?? '');
  SENSITIVE_ASSIGN_RE.lastIndex = 0;
  BEARER_RE.lastIndex = 0;
  JWT_RE.lastIndex = 0;
  SYNTH_MARKER_RE.lastIndex = 0;
  const hit = SENSITIVE_ASSIGN_RE.test(text)
    || BEARER_RE.test(text)
    || JWT_RE.test(text)
    || SYNTH_MARKER_RE.test(text);
  SENSITIVE_ASSIGN_RE.lastIndex = 0;
  BEARER_RE.lastIndex = 0;
  JWT_RE.lastIndex = 0;
  SYNTH_MARKER_RE.lastIndex = 0;
  return hit;
}

export function sanitizeForJson(value, extraMarkers = []) {
  if (typeof value === 'string') return redactSensitiveText(value, extraMarkers);
  if (Array.isArray(value)) return value.map((item) => sanitizeForJson(item, extraMarkers));
  if (value && typeof value === 'object') {
    const out = {};
    for (const [k, v] of Object.entries(value)) {
      if (SENSITIVE_KEY_RE.test(k)) {
        out[k] = '[REDACTED]';
      } else {
        out[k] = sanitizeForJson(v, extraMarkers);
      }
    }
    return out;
  }
  return value;
}

function restoreCwdSafe(prevCwd, primaryErr) {
  try {
    process.chdir(prevCwd);
  } catch (restoreErr) {
    if (!primaryErr) throw restoreErr;
  }
}

function writeNewFilePinned(dirPath, fileName, bytes, { verifyOnDisk = true } = {}) {
  assertSafeFileName(fileName);
  const buf = Buffer.isBuffer(bytes) ? bytes : Buffer.from(String(bytes), 'utf8');
  if (buf.length > 0) assertPlainBytes(buf);
  const expectedSha = sha256(buf);
  const dirInfo = assertSafeDirChain(dirPath);
  const prevCwd = process.cwd();
  let primaryErr = null;
  let fd;
  let createdStat = null;
  process.chdir(dirInfo.resolved);
  try {
    const dotStat = lstatSync('.', { bigint: true });
    gate(dotStat.dev === dirInfo.stat.dev && dotStat.ino === dirInfo.stat.ino, 'E_UNSAFE_PATH');
    fd = openSync(fileName, 'wx', 0o600);
    createdStat = fstatSync(fd, { bigint: true });
    let offset = 0;
    while (offset < buf.length) {
      offset += writeSync(fd, buf, offset, buf.length - offset);
    }
    fsyncSync(fd);
    closeSync(fd);
    fd = undefined;
    const finalPath = path.join(dirInfo.resolved, fileName);
    if (verifyOnDisk) {
      verifyDiskFilePlainAndDigest(finalPath, expectedSha);
    }
    return { path: finalPath, bytes: buf.length, sha256: expectedSha };
  } catch (err) {
    primaryErr = err;
    if (fd !== undefined) {
      try { closeSync(fd); } catch { /* ignore */ }
      fd = undefined;
    }
    // Remove ONLY the exact file this call created via wx if write/fsync/verify failed (Carbon R8 P1-3).
    if (createdStat) {
      try {
        const dotStat = lstatSync('.', { bigint: true });
        if (dotStat.dev === dirInfo.stat.dev && dotStat.ino === dirInfo.stat.ino) {
          const cur = lstatSync(fileName, { bigint: true });
          if (!cur.isSymbolicLink() && cur.isFile() && cur.dev === createdStat.dev && cur.ino === createdStat.ino) {
            unlinkSync(fileName);
          }
        }
      } catch { /* ignore */ }
    }
    if (err?.code === 'EEXIST') fail('E_OUTPUT_EXISTS', `Target already exists: ${fileName}`);
    if (err instanceof VseRuntimeError) throw err;
    fail('E_PUBLISH_FAILED', redactSensitiveText(err?.message || 'write failed'));
  } finally {
    restoreCwdSafe(prevCwd, primaryErr);
  }
}

export function writePlainExclusiveFile(targetDir, fileName, bytes) {
  ensureLocalDirectory(targetDir);
  return writeNewFilePinned(targetDir, fileName, bytes, { verifyOnDisk: true });
}

export function writePlainAtomicFile(targetDir, fileName, bytes) {
  assertSafeFileName(fileName);
  const buf = Buffer.isBuffer(bytes) ? bytes : Buffer.from(String(bytes), 'utf8');
  if (buf.length > 0) assertPlainBytes(buf);
  ensureLocalDirectory(targetDir);
  const dirInfo = assertSafeDirChain(targetDir);
  const tmpName = `.${fileName}.tmp-${process.pid}-${randomBytes(6).toString('hex')}`;
  const written = writeNewFilePinned(dirInfo.resolved, tmpName, buf, { verifyOnDisk: true });
  const prevCwd = process.cwd();
  let primaryErr = null;
  process.chdir(dirInfo.resolved);
  try {
    const dotStat = lstatSync('.', { bigint: true });
    gate(dotStat.dev === dirInfo.stat.dev && dotStat.ino === dirInfo.stat.ino, 'E_UNSAFE_PATH');
    try {
      const existing = lstatSync(fileName, { bigint: true });
      gate(!existing.isSymbolicLink() && existing.isFile(), 'E_UNSAFE_PATH');
    } catch (err) {
      if (err?.code !== 'ENOENT') throw err;
    }
    renameSync(tmpName, fileName);
    const finalPath = path.join(dirInfo.resolved, fileName);
    verifyDiskFilePlainAndDigest(finalPath, written.sha256);
    return { path: finalPath, bytes: buf.length, sha256: written.sha256 };
  } catch (err) {
    primaryErr = err;
    try {
      const dotStat = lstatSync('.', { bigint: true });
      if (dotStat.dev === dirInfo.stat.dev && dotStat.ino === dirInfo.stat.ino) {
        rmSync(tmpName, { force: true });
      }
    } catch { /* ignore */ }
    if (err instanceof VseRuntimeError) throw err;
    fail('E_PUBLISH_FAILED', redactSensitiveText(err?.message || 'atomic replace failed'));
  } finally {
    restoreCwdSafe(prevCwd, primaryErr);
  }
}

export function safeCopyPlainFile(srcPath, dstDir, dstName, { maxBytes = 64 * 1024 * 1024, overwrite = false } = {}) {
  const { bytes } = readLocalFile(srcPath, maxBytes);
  assertPlainBytes(bytes);
  return overwrite
    ? writePlainAtomicFile(dstDir, dstName, bytes)
    : writePlainExclusiveFile(dstDir, dstName, bytes);
}

// Stage plain files inside a private sibling folder and return stage info (for two-phase publish, P1-1 / Astra R6/R8 P0-2).
export function stagePlainDir(parentDir, stageName, fileMap) {
  assertSafeFileName(stageName);
  ensureLocalDirectory(parentDir);
  const parentInfo = assertSafeDirChain(parentDir);
  const prevCwd = process.cwd();
  let primaryErr = null;
  let createdStageStat = null;
  let shouldCleanup = false;
  process.chdir(parentInfo.resolved);
  try {
    const dotStat = lstatSync('.', { bigint: true });
    gate(dotStat.dev === parentInfo.stat.dev && dotStat.ino === parentInfo.stat.ino, 'E_UNSAFE_PATH');
    mkdirSync(stageName, { mode: 0o700 });
    createdStageStat = lstatSync(stageName, { bigint: true });
    const stagePath = path.join(parentInfo.resolved, stageName);
    const records = [];
    for (const [name, content] of Object.entries(fileMap)) {
      const rec = writeNewFilePinned(stagePath, name, content, { verifyOnDisk: true });
      records.push({
        fileName: name,
        bytes: rec.bytes,
        sha256: rec.sha256,
        stagePath: rec.path,
      });
    }
    return { parentInfo, stageName, stagePath, stageStat: createdStageStat, files: records };
  } catch (err) {
    primaryErr = err;
    shouldCleanup = Boolean(createdStageStat);
    if (err instanceof VseRuntimeError) throw err;
    fail('E_PUBLISH_FAILED', redactSensitiveText(err?.message || 'stagePlainDir failed'));
  } finally {
    restoreCwdSafe(prevCwd, primaryErr);
    if (shouldCleanup) {
      try {
        cleanupChildDirByStatSafe(parentInfo, stageName, createdStageStat);
      } catch { /* preserve primary error */ }
    }
  }
}

export function promoteStagedDir(staged, folderName) {
  assertSafeFileName(folderName);
  const { parentInfo, stageName, stageStat, files } = staged || {};
  gate(parentInfo && stageName && stageStat && Array.isArray(files), 'E_UNSAFE_PATH', 'Missing staged directory identity');
  const prevCwd = process.cwd();
  let primaryErr = null;
  let movedOwnedToFolder = false;
  process.chdir(parentInfo.resolved);
  try {
    const dotStat = lstatSync('.', { bigint: true });
    gate(dotStat.dev === parentInfo.stat.dev && dotStat.ino === parentInfo.stat.ino, 'E_UNSAFE_PATH');
    const preStat = lstatSync(stageName, { bigint: true });
    gate(
      !preStat.isSymbolicLink()
        && preStat.isDirectory()
        && preStat.dev === stageStat.dev
        && preStat.ino === stageStat.ino,
      'E_UNSAFE_PATH',
      'Staged directory identity changed before promotion',
    );
    gate(!existsSync(folderName), 'E_OUTPUT_EXISTS', `Output directory already exists: ${folderName}`);
    renameSync(stageName, folderName);
    const postStat = lstatSync(folderName, { bigint: true });
    gate(
      !postStat.isSymbolicLink()
        && postStat.isDirectory()
        && postStat.dev === stageStat.dev
        && postStat.ino === stageStat.ino,
      'E_UNSAFE_PATH',
      'Promoted directory identity mismatch after rename',
    );
    movedOwnedToFolder = true;
    const finalDir = realpathSync.native(path.join(parentInfo.resolved, folderName));
    // Re-verify actual promoted directory entries, plain bytes, digests, and post-verify identity (Astra R8 P0-2).
    const actualEntries = readdirSync(finalDir, { withFileTypes: true });
    gate(actualEntries.length === files.length, 'E_PUBLISH_FAILED', 'Promoted directory entry count mismatch');
    const verifiedFiles = [];
    for (const f of files) {
      const fPath = path.join(finalDir, f.fileName);
      const v = verifyDiskFilePlainAndDigest(fPath, f.sha256);
      gate(v.bytes === f.bytes && v.sha256 === f.sha256, 'E_PUBLISH_FAILED', `Promoted file digest mismatch: ${f.fileName}`);
      verifiedFiles.push({
        fileName: f.fileName,
        bytes: v.bytes,
        sha256: v.sha256,
        path: fPath,
      });
    }
    const finalStat = lstatSync(finalDir, { bigint: true });
    gate(
      !finalStat.isSymbolicLink()
        && finalStat.isDirectory()
        && finalStat.dev === stageStat.dev
        && finalStat.ino === stageStat.ino,
      'E_UNSAFE_PATH',
      'Promoted directory replaced during verification',
    );
    return {
      dir: finalDir,
      dirStat: finalStat,
      files: verifiedFiles,
    };
  } catch (err) {
    primaryErr = err;
    if (err instanceof VseRuntimeError) throw err;
    fail('E_PUBLISH_FAILED', redactSensitiveText(err?.message || 'promoteStagedDir failed'));
  } finally {
    restoreCwdSafe(prevCwd, primaryErr);
    if (primaryErr && movedOwnedToFolder) {
      try {
        cleanupChildDirByStatSafe(parentInfo, folderName, stageStat);
      } catch { /* preserve primary error */ }
    }
  }
}

function readOwnerMarkerInCwd() {
  let markerStat = null;
  try {
    markerStat = lstatSync(SNAPSHOT_OWNER_MARKER, { bigint: true });
  } catch {
    return null;
  }
  if (!markerStat || markerStat.isSymbolicLink() || !markerStat.isFile() || markerStat.size > 4096n) {
    return null;
  }
  try {
    const raw = readFileSync(SNAPSHOT_OWNER_MARKER);
    assertPlainBytes(raw);
    const parsed = JSON.parse(raw.toString('utf8'));
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed) || typeof parsed.snapshotId !== 'string' || !parsed.snapshotId) {
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

export function readSnapshotDirOwner(parentInfo, childName) {
  try {
    assertSafeFileName(childName);
  } catch {
    return null;
  }
  const prevCwd = process.cwd();
  let primaryErr = null;
  try {
    process.chdir(parentInfo.resolved);
    const dotStat = lstatSync('.', { bigint: true });
    if (dotStat.dev !== parentInfo.stat.dev || dotStat.ino !== parentInfo.stat.ino) return null;
    if (!existsSync(childName)) return null;
    const st = lstatSync(childName, { bigint: true });
    if (st.isSymbolicLink() || !st.isDirectory()) return null;
    process.chdir(childName);
    const insideStat = lstatSync('.', { bigint: true });
    if (insideStat.dev !== st.dev || insideStat.ino !== st.ino) return null;
    return readOwnerMarkerInCwd();
  } catch (err) {
    primaryErr = err;
    return null;
  } finally {
    restoreCwdSafe(prevCwd, primaryErr);
  }
}

// Pre-verify ownership -> quarantine-rename -> post-rename (dev, ino) & owner re-verify -> chdir-pin -> regular-file-only unlink -> non-recursive rmdir (Astra R8 P0-2 / Carbon R9 P1-1).
// Eliminates check-then-rmSync(mutableName) rebind window, never momentarily renames unowned dirs, and restores name if any pre-unlink check throws.
function quarantineAndRemoveFlatDir(parentInfo, childName, { expectedStat = null, expectedSnapshotId = null } = {}) {
  if (!expectedStat && !(typeof expectedSnapshotId === 'string' && expectedSnapshotId)) return false;
  assertSafeFileName(childName);
  const prevCwd = process.cwd();
  let primaryErr = null;
  let tombstone = null;
  let quarantined = false;
  let unlinkedAny = false;
  const restoreQuarantined = () => {
    if (!quarantined || unlinkedAny || !tombstone) return;
    try {
      process.chdir(parentInfo.resolved);
      const dot = lstatSync('.', { bigint: true });
      if (dot.dev === parentInfo.stat.dev && dot.ino === parentInfo.stat.ino) {
        renameSync(tombstone, childName);
        quarantined = false;
      }
    } catch { /* leave untouched if cannot restore */ }
  };
  try {
    process.chdir(parentInfo.resolved);
    const dotStat = lstatSync('.', { bigint: true });
    if (dotStat.dev !== parentInfo.stat.dev || dotStat.ino !== parentInfo.stat.ino) return false;
    if (!existsSync(childName)) return false;
    const preStat = lstatSync(childName, { bigint: true });
    if (preStat.isSymbolicLink() || !preStat.isDirectory()) return false;
    if (expectedStat && (preStat.dev !== expectedStat.dev || preStat.ino !== expectedStat.ino)) return false;

    let targetStat = expectedStat || preStat;
    // Pre-verify snapshot owner BEFORE renaming so foreign/concurrent dirs are NEVER transiently renamed (Carbon R9 P1-1).
    if (expectedSnapshotId) {
      process.chdir(childName);
      const preInsideStat = lstatSync('.', { bigint: true });
      if (preInsideStat.dev !== targetStat.dev || preInsideStat.ino !== targetStat.ino) return false;
      const preOwner = readOwnerMarkerInCwd();
      if (!preOwner || preOwner.snapshotId !== expectedSnapshotId) return false;
      targetStat = expectedStat || preInsideStat;
      process.chdir(parentInfo.resolved);
      const dotBeforeRename = lstatSync('.', { bigint: true });
      if (dotBeforeRename.dev !== parentInfo.stat.dev || dotBeforeRename.ino !== parentInfo.stat.ino) return false;
    }

    tombstone = `.vse-trash-${process.pid}-${randomBytes(8).toString('hex')}`;
    renameSync(childName, tombstone);
    quarantined = true;

    const tombStat = lstatSync(tombstone, { bigint: true });
    if (
      tombStat.isSymbolicLink()
      || !tombStat.isDirectory()
      || tombStat.dev !== targetStat.dev
      || tombStat.ino !== targetStat.ino
    ) {
      // Name was rebound before rename: NEVER touch contents; restore original name and abort.
      restoreQuarantined();
      return false;
    }

    process.chdir(tombstone);
    const insideStat = lstatSync('.', { bigint: true });
    if (insideStat.dev !== targetStat.dev || insideStat.ino !== targetStat.ino) {
      restoreQuarantined();
      return false;
    }

    if (expectedSnapshotId) {
      const owner = readOwnerMarkerInCwd();
      if (!owner || owner.snapshotId !== expectedSnapshotId) {
        restoreQuarantined();
        return false;
      }
    }

    // Pre-verify every entry inside pinned tombstone is a flat regular file (refuse subdirs/symlinks).
    const entries = readdirSync('.', { withFileTypes: true });
    const fileNames = [];
    for (const entry of entries) {
      const est = lstatSync(entry.name, { bigint: true });
      if (est.isSymbolicLink() || !est.isFile()) {
        restoreQuarantined();
        return false;
      }
      fileNames.push({ name: entry.name, stat: est });
    }

    // Set unlinkedAny ONLY after the first unlinkSync actually succeeds so any pre-unlink failure or empty-dir rmdir failure restores childName cleanly (Astra R11 #7).
    for (const item of fileNames) {
      const cur = lstatSync(item.name, { bigint: true });
      if (!cur.isSymbolicLink() && cur.isFile() && cur.dev === item.stat.dev && cur.ino === item.stat.ino) {
        unlinkSync(item.name);
        unlinkedAny = true;
      }
    }

    process.chdir(parentInfo.resolved);
    const dotAfter = lstatSync('.', { bigint: true });
    if (dotAfter.dev !== parentInfo.stat.dev || dotAfter.ino !== parentInfo.stat.ino) return false;
    const finalTombStat = lstatSync(tombstone, { bigint: true });
    if (
      finalTombStat.isSymbolicLink()
      || !finalTombStat.isDirectory()
      || finalTombStat.dev !== targetStat.dev
      || finalTombStat.ino !== targetStat.ino
    ) {
      return false;
    }
    rmdirSync(tombstone);
    quarantined = false;
    return true;
  } catch (err) {
    primaryErr = err;
    restoreQuarantined();
    return false;
  } finally {
    restoreQuarantined();
    restoreCwdSafe(prevCwd, primaryErr);
  }
}

// Strictly require verified .vse_snapshot_owner.json matching expectedSnapshotId (and optional expectedStat) before deletion (Astra R6/R8 P0-2).
export function cleanupOwnedSnapshotDirSafe(parentInfo, childName, expectedSnapshotId, expectedStat = null) {
  if (typeof expectedSnapshotId !== 'string' || !expectedSnapshotId) return false;
  return quarantineAndRemoveFlatDir(parentInfo, childName, { expectedStat, expectedSnapshotId });
}

export function cleanupChildDirByStatSafe(parentInfo, childName, expectedStat) {
  if (!expectedStat) return false;
  return quarantineAndRemoveFlatDir(parentInfo, childName, { expectedStat });
}

export function publishPlainDir(parentDir, folderName, fileMap) {
  assertSafeFileName(folderName);
  ensureLocalDirectory(parentDir);
  const parentInfo = assertSafeDirChain(parentDir);
  if (existsSync(path.join(parentInfo.resolved, folderName))) {
    fail('E_OUTPUT_EXISTS', `Output directory already exists: ${folderName}`);
  }
  const stageName = `.stage-${folderName}-${process.pid}-${randomBytes(4).toString('hex')}`;
  const staged = stagePlainDir(parentInfo.resolved, stageName, fileMap);
  try {
    return promoteStagedDir(staged, folderName);
  } catch (err) {
    cleanupChildDirByStatSafe(parentInfo, stageName, staged.stageStat);
    throw err;
  }
}

// ── UTF-8 BOM CSV 编码（可逆防 Excel 公式注入）与 RFC4180 严格解析 ─────────
export function escapeCsvFormulaText(value) {
  const text = String(value ?? '');
  if (FORMULA_TRIGGER_RE.test(text)) return `'${text}`;
  if (text.startsWith("'") && (FORMULA_TRIGGER_RE.test(text.slice(1)) || text.slice(1).startsWith("'"))) {
    return `'${text}`;
  }
  return text;
}

export function unescapeCsvFormulaText(value) {
  const text = String(value ?? '');
  if (text.startsWith("'") && (FORMULA_TRIGGER_RE.test(text.slice(1)) || text.slice(1).startsWith("'"))) {
    return text.slice(1);
  }
  return text;
}

export function encodeCsvCell(value, { guardFormula = true } = {}) {
  const text = guardFormula ? escapeCsvFormulaText(value) : String(value ?? '');
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

export function encodeUtf8BomCsv(headers, rows, { guardFormula = true } = {}) {
  const lines = [headers.map((h) => encodeCsvCell(h, { guardFormula: false })).join(',')];
  for (const row of rows) {
    lines.push(row.map((c) => encodeCsvCell(c, { guardFormula })).join(','));
  }
  const body = Buffer.from(lines.join('\r\n') + '\r\n', 'utf8');
  return Buffer.concat([UTF8_BOM, body]);
}

export function parseRfc4180Csv(inputBytes, { maxRows = 10_000, unguardFormula = true } = {}) {
  const buf = Buffer.isBuffer(inputBytes) ? inputBytes : Buffer.from(String(inputBytes), 'utf8');
  assertPlainBytes(buf);
  let text = buf.toString('utf8');
  if (text.startsWith('\uFEFF')) text = text.slice(1);
  const rows = [];
  let row = [];
  let cell = '';
  let quoted = false;
  let cellStart = true;

  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (quoted) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          cell += '"';
          i += 1;
        } else {
          quoted = false;
        }
      } else {
        cell += ch;
      }
      continue;
    }
    if (cellStart && ch === '"') {
      quoted = true;
      cellStart = false;
      continue;
    }
    if (ch === ',') {
      row.push(cell);
      cell = '';
      cellStart = true;
      continue;
    }
    if (ch === '\r' || ch === '\n') {
      if (ch === '\r' && text[i + 1] === '\n') i += 1;
      row.push(cell);
      rows.push(row);
      gate(rows.length <= maxRows + 1, 'E_ROSTER_INVALID', 'CSV row limit exceeded');
      row = [];
      cell = '';
      cellStart = true;
      continue;
    }
    if (!cellStart && ch === '"') {
      fail('E_ROSTER_INVALID', 'Unescaped quote inside unquoted CSV field');
    }
    cell += ch;
    cellStart = false;
  }
  gate(!quoted, 'E_ROSTER_INVALID', 'Unterminated quoted CSV field');
  if (row.length > 0 || cell.length > 0) {
    row.push(cell);
    rows.push(row);
    gate(rows.length <= maxRows + 1, 'E_ROSTER_INVALID', 'CSV row limit exceeded');
  }
  if (!unguardFormula || rows.length <= 1) return rows;
  return [rows[0], ...rows.slice(1).map((r) => r.map((c) => unescapeCsvFormulaText(c)))];
}

// ── 纯 Node 零依赖明文多 Sheet XLSX 生成器（带 XML 控制字符与边界校验，P2-1）──────
const CRC_TABLE = new Uint32Array(256);
for (let i = 0; i < 256; i++) {
  let c = i;
  for (let bit = 0; bit < 8; bit++) {
    c = (c & 1) ? (0xedb88320 ^ (c >>> 1)) : (c >>> 1);
  }
  CRC_TABLE[i] = c >>> 0;
}

function crc32(buf) {
  let c = 0xffffffff;
  for (const byte of buf) c = CRC_TABLE[(c ^ byte) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}

export function assertValidXmlText(text) {
  const str = String(text ?? '');
  gate(!ILLEGAL_XML_CTRL_RE.test(str), 'E_XLSX_INVALID_XML', 'Illegal XML 1.0 control character in cell');
  return str;
}

export function xmlEscape(text) {
  const clean = String(text ?? '').replace(ILLEGAL_XML_CTRL_RE, '');
  return clean
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function colRef(index) {
  let n = index + 1;
  let out = '';
  while (n > 0) {
    const rem = (n - 1) % 26;
    out = String.fromCharCode(65 + rem) + out;
    n = Math.floor((n - 1) / 26);
  }
  return out;
}

function zipEntries(entries) {
  const localParts = [];
  const centralParts = [];
  let offset = 0;
  for (const [name, content] of entries) {
    const nameBuf = Buffer.from(name, 'utf8');
    const data = Buffer.isBuffer(content) ? content : Buffer.from(String(content), 'utf8');
    const sum = crc32(data);
    const local = Buffer.alloc(30);
    local.writeUInt32LE(0x04034b50, 0);
    local.writeUInt16LE(20, 4);
    local.writeUInt16LE(0x0800, 6);
    local.writeUInt16LE(0, 8);
    local.writeUInt32LE(sum, 14);
    local.writeUInt32LE(data.length, 18);
    local.writeUInt32LE(data.length, 22);
    local.writeUInt16LE(nameBuf.length, 26);
    localParts.push(local, nameBuf, data);

    const central = Buffer.alloc(46);
    central.writeUInt32LE(0x02014b50, 0);
    central.writeUInt16LE(20, 4);
    central.writeUInt16LE(20, 6);
    central.writeUInt16LE(0x0800, 8);
    central.writeUInt16LE(0, 10);
    central.writeUInt32LE(sum, 16);
    central.writeUInt32LE(data.length, 20);
    central.writeUInt32LE(data.length, 24);
    central.writeUInt16LE(nameBuf.length, 28);
    central.writeUInt32LE(offset, 42);
    centralParts.push(central, nameBuf);

    offset += local.length + nameBuf.length + data.length;
  }
  const centralBuf = Buffer.concat(centralParts);
  const eocd = Buffer.alloc(22);
  eocd.writeUInt32LE(0x06054b50, 0);
  eocd.writeUInt16LE(entries.length, 8);
  eocd.writeUInt16LE(entries.length, 10);
  eocd.writeUInt32LE(centralBuf.length, 12);
  eocd.writeUInt32LE(offset, 16);
  return Buffer.concat([...localParts, centralBuf, eocd]);
}

function buildWorksheetXml(rows) {
  gate(Array.isArray(rows) && rows.length <= XLSX_MAX_ROWS, 'E_XLSX_BOUNDS', 'Row count exceeds Excel limit');
  const rowXml = rows.map((row, rIdx) => {
    gate(Array.isArray(row) && row.length <= XLSX_MAX_COLS, 'E_XLSX_BOUNDS', 'Column count exceeds Excel limit');
    const cells = row.map((val, cIdx) => {
      const ref = `${colRef(cIdx)}${rIdx + 1}`;
      if (val === null || val === undefined || val === '') {
        return `<c r="${ref}" t="inlineStr"><is><t></t></is></c>`;
      }
      if (typeof val === 'number' && Number.isFinite(val)) {
        return `<c r="${ref}"><v>${val}</v></c>`;
      }
      const text = assertValidXmlText(String(val));
      gate(text.length <= XLSX_MAX_CELL_CHARS, 'E_XLSX_BOUNDS', 'Cell text exceeds 32767 characters');
      const spaceAttr = /^\s|\s$|\n/.test(text) ? ' xml:space="preserve"' : '';
      return `<c r="${ref}" t="inlineStr"><is><t${spaceAttr}>${xmlEscape(text)}</t></is></c>`;
    }).join('');
    return `<row r="${rIdx + 1}">${cells}</row>`;
  }).join('');
  return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    + `<sheetData>${rowXml}</sheetData></worksheet>`;
}

function deduplicateSheetName(rawName, seenLower, fallbackIdx) {
  const baseClean = assertValidXmlText(String(rawName || `Sheet${fallbackIdx}`))
    .replace(/[\\/*?:[\]]/g, '_')
    .replace(/^'+|'+$/g, '')
    .trim()
    .slice(0, 31) || `Sheet${fallbackIdx}`;
  let candidate = baseClean;
  let suffix = 2;
  while (seenLower.has(candidate.toLowerCase())) {
    const tag = `_${suffix}`;
    candidate = baseClean.slice(0, Math.max(1, 31 - tag.length)) + tag;
    suffix += 1;
  }
  seenLower.add(candidate.toLowerCase());
  return candidate;
}

export function buildPlainXlsx(sheets) {
  gate(Array.isArray(sheets) && sheets.length > 0, 'E_FILE_FORMAT', 'sheets must be non-empty array');
  const overrides = [
    '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
  ];
  const sheetNodes = [];
  const relNodes = [];
  const entries = [];
  const seenNames = new Set();

  sheets.forEach((sheet, idx) => {
    const num = idx + 1;
    const uniqueName = deduplicateSheetName(sheet.name, seenNames, num);
    overrides.push(
      `<Override PartName="/xl/worksheets/sheet${num}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>`,
    );
    sheetNodes.push(`<sheet name="${xmlEscape(uniqueName)}" sheetId="${num}" r:id="rId${num}"/>`);
    relNodes.push(
      `<Relationship Id="rId${num}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet${num}.xml"/>`,
    );
    entries.push([`xl/worksheets/sheet${num}.xml`, buildWorksheetXml(sheet.rows ?? [])]);
  });

  const contentTypes = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    + '<Default Extension="xml" ContentType="application/xml"/>'
    + overrides.join('')
    + '</Types>';

  const rootRels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    + '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
    + '</Relationships>';

  const workbook = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
    + 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    + `<sheets>${sheetNodes.join('')}</sheets></workbook>`;

  const wbRels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    + relNodes.join('')
    + '</Relationships>';

  return zipEntries([
    ['[Content_Types].xml', contentTypes],
    ['_rels/.rels', rootRels],
    ['xl/workbook.xml', workbook],
    ['xl/_rels/workbook.xml.rels', wbRels],
    ...entries,
  ]);
}

export function readExistingFileUtf8Safe(filePath, maxBytes = 2 * 1024 * 1024) {
  const { bytes } = readLocalFile(filePath, maxBytes);
  assertPlainBytes(bytes);
  return bytes.toString('utf8');
}
