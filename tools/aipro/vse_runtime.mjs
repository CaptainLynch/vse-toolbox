// 共享受管运行时启动与安全明文落盘模块（DLP 适配，严格禁止 process.exit 跳过清理）。
import { spawnSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import {
  closeSync,
  existsSync,
  fstatSync,
  fsyncSync,
  linkSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  openSync,
  readdirSync,
  readFileSync,
  readSync,
  realpathSync,
  renameSync,
  rmSync,
  unlinkSync,
  writeFileSync,
  writeSync,
} from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { performance } from 'node:perf_hooks';
import { fileURLToPath } from 'node:url';

const DEVICE_RE = /^(?:CON|PRN|AUX|NUL|CLOCK\$|CONIN\$|CONOUT\$|COM[1-9]|LPT[1-9])$/i;
const PROTECTED_NAMES = new Set(['skills', '.agents', '.codex']);
const INHERITED_PYTHON_PATHS = new Set(['PYTHONHOME', 'PYTHONUSERBASE', 'PYTHONSTARTUP', 'PYTHONPATH']);
const SAFE_STDERR_RE = /^(?:IDC_INPUT_ERROR:|runtime_error:)[ \t]*((?:(?:invalid_request|no_snapshot|not_found|blocked|db_unavailable|internal_error)\/)?[A-Za-z0-9_-]+)$/;
const RENAME_DELAYS_MS = [50, 150, 300];
const RENAME_BUDGET_MS = 1000;
const WINDOWS_RENAME_LOCKS = new Set(['EBUSY', 'EPERM', 'EACCES']);
const UNSAFE_DIR_ERRORS = new Set(['unsafe_path', 'ENOENT', 'ENOTDIR', 'ELOOP']);
const RENAME_WAIT_BUFFER = new Int32Array(new SharedArrayBuffer(4));

function codedError(code) {
  return Object.assign(new Error(code), { code });
}

function isMissingEntry(err) {
  return err?.code === 'ENOENT' || err?.code === 'ENOTDIR';
}

function sleepForRename(ms) {
  if (ms > 0) Atomics.wait(RENAME_WAIT_BUFFER, 0, 0, ms);
}

export function sha256(buf) {
  return createHash('sha256').update(buf).digest('hex');
}

function normCase(p) {
  const resolved = path.resolve(p).replace(/[\\/]+$/, '');
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved;
}

function isRelativeTo(child, parent) {
  const c = normCase(child);
  const p = normCase(parent);
  if (c === p) return true;
  const sep = path.sep;
  return c.startsWith(p.endsWith(sep) ? p : p + sep);
}

export function assertSafeDirChain(dirPath) {
  const resolved = path.resolve(dirPath);
  assertLocalPath(resolved);
  let cur = resolved;
  let stat;
  while (true) {
    const st = lstatSync(cur, { bigint: true });
    if (st.isSymbolicLink() || !st.isDirectory()) {
      const err = new Error('unsafe_path');
      err.code = 'unsafe_path';
      throw err;
    }
    if (cur === resolved) stat = st;
    const parent = path.dirname(cur);
    if (parent === cur) break;
    cur = parent;
  }
  const real = realpathSync.native(resolved);
  if (normCase(real) !== normCase(resolved) || !sameIdentity(stat, lstatSync(resolved, { bigint: true }))) {
    const err = new Error('unsafe_path');
    err.code = 'unsafe_path';
    throw err;
  }
  return { resolved, real, stat };
}

function sameIdentity(first, second) {
  return first.dev === second.dev && first.ino === second.ino;
}

export function assertSafeFileName(fileName, allowedNames) {
  if (typeof fileName !== 'string' || !fileName || fileName.length > 120) {
    const err = new Error('unsafe_path');
    err.code = 'unsafe_path';
    throw err;
  }
  if (
    fileName === '.' ||
    fileName === '..' ||
    fileName.includes('/') ||
    fileName.includes('\\') ||
    /[<>:"|?*\x00-\x1f]/.test(fileName) ||
    fileName.endsWith(' ') ||
    fileName.endsWith('.') ||
    DEVICE_RE.test(fileName.split('.')[0].trimEnd())
  ) {
    const err = new Error('unsafe_path');
    err.code = 'unsafe_path';
    throw err;
  }
  if (allowedNames && !allowedNames.has(fileName)) {
    const err = new Error('unsafe_path');
    err.code = 'unsafe_path';
    throw err;
  }
}

export function resolveManagedPython() {
  const envPy = process.env.IDC_AI_MANAGED_PYTHON;
  if (envPy) {
    try {
      if (lstatSync(envPy).isFile()) return envPy;
    } catch (err) {
      if (!isMissingEntry(err)) throw codedError('unexpected_error');
    }
    throw codedError('managed_python_missing');
  }

  let sawAccessError = false;
  function probe(read) {
    try {
      return read();
    } catch (err) {
      if (!isMissingEntry(err)) sawAccessError = true;
      return undefined;
    }
  }

  const la = process.env.LOCALAPPDATA;
  if (la) {
    const compRoot = path.join(la, 'idc_ai_pro', 'runtime', 'components');
    for (const compName of ['python-core', 'python']) {
      const base = path.join(compRoot, compName);
      if (!probe(() => lstatSync(base))?.isDirectory()) continue;
      const direct = path.join(base, 'python.exe');
      if (probe(() => lstatSync(direct))?.isFile()) return direct;
      const versions = (probe(() => readdirSync(base)) ?? []).filter((name) => /^\d/.test(name)).sort().reverse();
      for (const version of versions) {
        const candidate = path.join(base, version, 'python.exe');
        if (probe(() => lstatSync(candidate))?.isFile()) return candidate;
      }
    }
  }
  if (process.env.VSE_AIPRO_ALLOW_SYSTEM_PYTHON === '1') {
    return 'python';
  }
  throw codedError(sawAccessError ? 'unexpected_error' : 'managed_python_missing');
}

export function collectManagedSitePackages() {
  const out = [];
  const la = process.env.LOCALAPPDATA;
  if (la) {
    const compRoot = path.join(la, 'idc_ai_pro', 'runtime', 'components');
    for (const name of ['python-core', 'python-graphics', 'python-office-com']) {
      const dir = path.join(compRoot, name);
      try {
        if (!existsSync(dir) || !lstatSync(dir).isDirectory()) continue;
        const direct = path.join(dir, 'Lib', 'site-packages');
        if (existsSync(direct) && !out.includes(direct)) out.push(direct);
        const subs = readdirSync(dir).sort().reverse();
        for (const sub of subs) {
          const nested = path.join(dir, sub, 'Lib', 'site-packages');
          if (existsSync(nested) && !out.includes(nested)) {
            out.push(nested);
            break;
          }
        }
      } catch {
        continue;
      }
    }
  }
  const extra = process.env.IDC_AI_EXTRA_SITE_PACKAGES;
  if (extra) {
    for (const item of extra.split(path.delimiter)) {
      if (!item) continue;
      try {
        const { resolved } = assertSafeDirChain(item);
        if (!out.includes(resolved)) out.push(resolved);
      } catch {
        // An invalid optional site directory does not enter the child's import path.
      }
    }
  }
  return out;
}

export function buildIsolatedPythonEnv(vseCoreDir) {
  const env = {};
  for (const [k, v] of Object.entries(process.env)) {
    if (INHERITED_PYTHON_PATHS.has(k.toUpperCase())) continue;
    env[k] = v;
  }
  const parts = [vseCoreDir, ...collectManagedSitePackages()];
  env.PYTHONPATH = parts.join(path.delimiter);
  env.PYTHONSAFEPATH = '1';
  env.PYTHONNOUSERSITE = '1';
  env.PYTHONDONTWRITEBYTECODE = '1';
  env.PYTHONUTF8 = '1';
  env.PYTHONIOENCODING = 'utf-8';
  return env;
}

export function createPrivateTempDir(prefix = 'vse-aipro-') {
  const base = os.tmpdir();
  // Windows TEMP can use a short name. Record the resolved identity without
  // requiring the original spelling to match it.
  assertLocalPath(base);
  for (let cur = path.resolve(base); ; cur = path.dirname(cur)) {
    const st = lstatSync(cur, { bigint: true });
    if (st.isSymbolicLink() || !st.isDirectory()) throw codedError('unsafe_path');
    if (path.dirname(cur) === cur) break;
  }
  const parentReal = realpathSync.native(base);
  const parentStat = lstatSync(base, { bigint: true });
  if (!matchesDirectory(base, parentStat, parentReal)) throw codedError('unsafe_path');
  const dir = mkdtempSync(path.join(base, prefix));
  const stat = lstatSync(dir, { bigint: true });
  if (stat.isSymbolicLink() || !stat.isDirectory()) throw codedError('unsafe_path');
  const real = realpathSync.native(dir);
  return {
    dir, real, dev: stat.dev, ino: stat.ino,
    parentDir: base, parentReal, parentDev: parentStat.dev, parentIno: parentStat.ino,
  };
}

function hasIdentity(stat) {
  return typeof stat?.dev === 'bigint' && typeof stat?.ino === 'bigint';
}

function matchesDirectory(dir, stat, real) {
  const current = lstatSync(dir, { bigint: true });
  return !current.isSymbolicLink() && current.isDirectory() && sameIdentity(stat, current) &&
    normCase(realpathSync.native(dir)) === normCase(real);
}

export function cleanupPrivateTempDir(handle) {
  if (!handle?.dir || !handle.real || !handle.parentDir || !handle.parentReal || !hasIdentity(handle)) return;
  const parent = { dev: handle.parentDev, ino: handle.parentIno };
  if (!hasIdentity(parent)) return;
  try {
    if (
      matchesDirectory(handle.parentDir, parent, handle.parentReal) &&
      matchesDirectory(handle.dir, handle, handle.real)
    ) {
      rmSync(handle.dir, { recursive: true, force: true });
    }
  } catch {
    /* best effort cleanup */
  }
}

export function decodeAndVerifyFile(item, allowedNames) {
  assertSafeFileName(item && item.fileName, allowedNames);
  if (item.encoding !== 'utf-8' && item.encoding !== 'base64') {
    throw new Error('artifact_checksum_mismatch');
  }
  const buf = item.encoding === 'utf-8'
    ? Buffer.from(String(item.content ?? ''), 'utf-8')
    : Buffer.from(String(item.content ?? ''), 'base64');
  if (buf.length !== item.bytes || sha256(buf) !== item.sha256) {
    throw new Error('artifact_checksum_mismatch');
  }
  return buf;
}

export function assertTargetMissing(outDir) {
  try {
    lstatSync(outDir, { bigint: true });
  } catch (err) {
    if (err?.code === 'ENOENT') return;
    throw codedError('output_parent_unavailable');
  }
  throw codedError('output_exists');
}

function reverifyParent(parentDir, parentInfo) {
  try {
    const after = assertSafeDirChain(parentDir);
    if (normCase(after.real) !== normCase(parentInfo.real) || !sameIdentity(parentInfo.stat, after.stat)) {
      throw codedError('unsafe_path');
    }
  } catch (err) {
    throw codedError(UNSAFE_DIR_ERRORS.has(err?.code) ? 'unsafe_path' : 'output_parent_unavailable');
  }
}

function reverifyStaging(staging, stagingStat, stagingReal) {
  try {
    if (!matchesDirectory(staging, stagingStat, stagingReal)) throw codedError('unsafe_path');
  } catch (err) {
    throw codedError(UNSAFE_DIR_ERRORS.has(err?.code) ? 'unsafe_path' : 'publish_failed');
  }
}

export function publishBundleDir(cwd, targetRel, files, { vseCoreDir, allowedNames, retryRuntime, syncFiles } = {}) {
  const {
    platform = process.platform,
    nowMs = () => performance.now(),
    sleepMs = sleepForRename,
  } = retryRuntime ?? {};
  const cwdInfo = assertSafeDirChain(cwd);
  if (typeof targetRel !== 'string' || !targetRel || path.isAbsolute(targetRel)) {
    const err = new Error('unsafe_path');
    err.code = 'unsafe_path';
    throw err;
  }
  const segments = targetRel.split(/[\\/]/);
  for (const seg of segments) {
    assertSafeFileName(seg, null);
    if (PROTECTED_NAMES.has(seg.toLowerCase())) {
      const err = new Error('unsafe_path');
      err.code = 'unsafe_path';
      throw err;
    }
  }
  const outDir = path.resolve(cwdInfo.resolved, ...segments);
  if (!isRelativeTo(outDir, cwdInfo.resolved) || normCase(outDir) === normCase(cwdInfo.resolved)) {
    const err = new Error('unsafe_path');
    err.code = 'unsafe_path';
    throw err;
  }
  if (vseCoreDir && isRelativeTo(outDir, vseCoreDir)) {
    const err = new Error('unsafe_path');
    err.code = 'unsafe_path';
    throw err;
  }

  const parentDir = path.dirname(outDir);
  let parentInfo;
  try {
    parentInfo = assertSafeDirChain(parentDir);
  } catch (err) {
    const wrapped = new Error('output_parent_unavailable');
    wrapped.code = err && err.code === 'unsafe_path' ? 'unsafe_path' : 'output_parent_unavailable';
    throw wrapped;
  }

  assertTargetMissing(outDir);

  const staging = mkdtempSync(path.join(parentInfo.resolved, '.vse-node-'));
  let stagingStat;
  let stagingReal;
  try {
    stagingStat = lstatSync(staging, { bigint: true });
    if (stagingStat.isSymbolicLink() || !stagingStat.isDirectory()) throw codedError('unsafe_path');
    stagingReal = realpathSync.native(staging);
    const seen = new Set();
    const verified = [];
    for (const item of files) {
      if (seen.has(item.fileName)) throw new Error('duplicate_artifact_name');
      seen.add(item.fileName);
      const buf = decodeAndVerifyFile(item, allowedNames);
      const dst = path.join(staging, item.fileName);
      if (syncFiles) {
        writeExclusiveVerified(dst, buf, item.sha256, verified);
      } else {
        writeFileSync(dst, buf, { flag: 'wx' });
        const written = readFileSync(dst);
        if (written.length !== item.bytes || sha256(written) !== item.sha256) {
          throw new Error('artifact_write_verify_failed');
        }
      }
    }
    const deadlineMs = nowMs() + RENAME_BUDGET_MS;
    for (let attempt = 0; ; attempt++) {
      reverifyParent(parentDir, parentInfo);
      reverifyStaging(staging, stagingStat, stagingReal);
      assertTargetMissing(outDir);
      for (const entry of verified) verifyFileIdentityAndDigest(entry, entry.bytes, entry.sha256);
      if (attempt > 0 && nowMs() >= deadlineMs) throw codedError('publish_failed');
      try {
        // Windows rejects a directory or junction created after the last lstat
        // with EPERM. For ordinary files, Windows ReplaceIfExists semantics
        // make the preceding lstat and managed single-writer workspace essential.
        renameSync(staging, outDir);
        return;
      } catch (err) {
        reverifyParent(parentDir, parentInfo);
        if (err?.code === 'EEXIST' || err?.code === 'ENOTEMPTY') throw codedError('output_exists');
        assertTargetMissing(outDir);
        if (platform !== 'win32' || !WINDOWS_RENAME_LOCKS.has(err?.code) || attempt >= RENAME_DELAYS_MS.length) {
          throw codedError('publish_failed');
        }
        const delay = RENAME_DELAYS_MS[attempt];
        if (nowMs() + delay > deadlineMs) throw codedError('publish_failed');
        sleepMs(delay);
        if (nowMs() >= deadlineMs) throw codedError('publish_failed');
      }
    }
  } catch (err) {
    try {
      if (parentInfo.real && hasIdentity(parentInfo.stat) && stagingReal && hasIdentity(stagingStat)) {
        reverifyParent(parentDir, parentInfo);
        reverifyStaging(staging, stagingStat, stagingReal);
        rmSync(staging, { recursive: true, force: true });
      }
    } catch {
      /* ignore */
    }
    throw err;
  }
}

export function assertSameDirectory(before) {
  const after = assertSafeDirChain(before.resolved);
  if (normCase(after.real) !== normCase(before.real) || !sameIdentity(before.stat, after.stat)) {
    const err = new Error('unsafe_path');
    err.code = 'unsafe_path';
    throw err;
  }
}

function verifyFileIdentityAndDigest(owner, expectedBytes, expectedDigest) {
  const before = lstatSync(owner.path, { bigint: true });
  if (!before.isFile() || !sameIdentity(owner, before)) throw new Error('artifact_write_verify_failed');
  const readFd = openSync(owner.path, 'r');
  let written;
  try {
    if (!sameIdentity(owner, fstatSync(readFd, { bigint: true }))) throw new Error('artifact_write_verify_failed');
    written = readFileSync(readFd);
  } finally {
    closeSync(readFd);
  }
  const after = lstatSync(owner.path, { bigint: true });
  if (!after.isFile() || !sameIdentity(owner, after) || written.length !== expectedBytes || sha256(written) !== expectedDigest) {
    throw new Error('artifact_write_verify_failed');
  }
}

function writeExclusiveVerified(dst, buf, digest, created, onCreated = null) {
  const fd = openSync(dst, 'wx', 0o600);
  let owner;
  try {
    const { dev, ino } = fstatSync(fd, { bigint: true });
    owner = { path: dst, dev, ino, bytes: buf.length, sha256: digest };
    created.push(owner);
    if (onCreated) onCreated(owner);
    writeFileSync(fd, buf);
    fsyncSync(fd);
  } finally {
    closeSync(fd);
  }
  verifyFileIdentityAndDigest(owner, owner.bytes, owner.sha256);
  return owner;
}

export function publishCandidateFiles(candidateDir, files, allowedNames) {
  return publishStageFiles(candidateDir, files, allowedNames);
}

export function commitStageOutputs(
  candidateDir, files, allowedNames, resPath, finalResult, expectedCandidateInfo = null,
) {
  const buf = Buffer.from(JSON.stringify(finalResult, null, 2) + '\n', 'utf-8');
  const resultDir = assertSafeDirChain(path.dirname(resPath));
  const resultName = path.basename(resPath);
  assertSafeFileName(resultName, null);
  return publishStageFiles(
    candidateDir, files, allowedNames,
    { dir: resultDir, name: resultName, buf },
    expectedCandidateInfo,
  );
}

function unlinkCreatedEntries(entries) {
  for (const entry of [...entries].reverse()) {
    try {
      const current = lstatSync(entry.path, { bigint: true });
      if (current.isFile() && sameIdentity(entry, current)) unlinkSync(entry.path);
    } catch {
      /* ignore */
    }
  }
}

const TMP_RESULT_NAME_RE = /^\.vse-res-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.tmp$/i;
const CHILD_ID_RE = /^CREATED_TMP:(\d+):(\d+)$/;

function emitChildLine(line) {
  const buf = Buffer.from(line + '\n', 'utf-8');
  let off = 0;
  while (off < buf.length) {
    off += writeSync(1, buf, off, buf.length - off);
  }
}

function parseChildResultStdout(stdoutText) {
  let tmpId = null;
  let ok = false;
  let errCode = '';
  for (const rawLine of String(stdoutText || '').split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) continue;
    if (line === 'OK') {
      ok = true;
      continue;
    }
    if (line.startsWith('ERR:')) {
      errCode = line.slice(4).trim();
      continue;
    }
    const match = CHILD_ID_RE.exec(line);
    if (match) {
      tmpId = { dev: BigInt(match[1]), ino: BigInt(match[2]) };
    }
  }
  return { tmpId, ok, errCode };
}

function unlinkRecoveredFile(fileName, allowedIds, allowUnreported, dirInfo) {
  const delays = [0, ...RENAME_DELAYS_MS];
  for (let i = 0; i < delays.length; i++) {
    if (delays[i] > 0) sleepForRename(delays[i]);
    const dotStat = lstatSync('.', { bigint: true });
    if (!dotStat.isDirectory() || !sameIdentity(dirInfo.stat, dotStat)) return;
    assertSameDirectory(dirInfo);
    let current;
    try {
      current = lstatSync(fileName, { bigint: true });
    } catch (err) {
      if (isMissingEntry(err)) return;
      throw err;
    }
    if (!current.isFile() || current.isSymbolicLink()) return;
    if (allowedIds.length > 0) {
      if (!allowedIds.some((id) => sameIdentity(id, current))) return;
    } else if (!allowUnreported) {
      return;
    }
    try {
      unlinkSync(fileName);
      return;
    } catch (err) {
      if (isMissingEntry(err)) return;
      if (process.platform === 'win32' && WINDOWS_RENAME_LOCKS.has(err?.code) && i + 1 < delays.length) {
        continue;
      }
      return;
    }
  }
}

function recoverFailedSeparateResult(result, recovery) {
  if (!recovery || !result) return;
  try {
    process.chdir(result.dir.resolved);
    const dotStat = lstatSync('.', { bigint: true });
    if (!dotStat.isDirectory() || !sameIdentity(result.dir.stat, dotStat)) return;
    assertSameDirectory(result.dir);
    // Always remove our unique staging tmpName (matching tmpId if reported, or if killed right before CREATED_TMP).
    unlinkRecoveredFile(
      recovery.tmpName,
      recovery.tmpId ? [recovery.tmpId] : [],
      !recovery.tmpId,
      result.dir,
    );
    // Remove result.name ONLY when its (dev, ino) matches our child's hard-linked staging file identity.
    if (recovery.tmpId) {
      unlinkRecoveredFile(result.name, [recovery.tmpId], false, result.dir);
    }
  } catch {
    /* result.dir unavailable or replaced during recovery; never touch replacement directory */
  }
}

function serializeDirInfo(info) {
  return {
    resolved: info.resolved,
    real: info.real,
    dev: String(info.stat.dev),
    ino: String(info.stat.ino),
  };
}

function deserializeDirInfo(raw) {
  if (!raw || typeof raw.resolved !== 'string' || typeof raw.real !== 'string') {
    throw codedError('unsafe_path');
  }
  return {
    resolved: raw.resolved,
    real: raw.real,
    stat: { dev: BigInt(raw.dev), ino: BigInt(raw.ino) },
  };
}

function readBoundedStdin(maxBytes) {
  const chunks = [];
  let total = 0;
  const buf = Buffer.allocUnsafe(65536);
  while (true) {
    let n;
    try {
      n = readSync(0, buf, 0, buf.length, null);
    } catch (err) {
      if (err?.code === 'EAGAIN') continue;
      if (err?.code === 'EOF') break;
      throw err;
    }
    if (n === 0) break;
    total += n;
    if (total > maxBytes) throw codedError('publish_failed');
    chunks.push(Buffer.from(buf.subarray(0, n)));
  }
  return Buffer.concat(chunks, total);
}

function publishResultPinned(result, candidateDirInfo) {
  const tmpName = `.vse-res-${randomUUID()}.tmp`;
  const payload = JSON.stringify({
    resultDir: serializeDirInfo(result.dir),
    candidateDir: serializeDirInfo(candidateDirInfo),
    name: result.name,
    tmpName,
    sha256: sha256(result.buf),
    contentB64: result.buf.toString('base64'),
  });
  const proc = spawnSync(
    process.execPath,
    [fileURLToPath(import.meta.url), '--publish-result-pinned'],
    {
      cwd: result.dir.resolved,
      input: payload,
      encoding: 'utf-8',
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
      timeout: 30_000,
      maxBuffer: 1024 * 1024,
    },
  );
  const parsed = parseChildResultStdout(proc.stdout);
  const recovery = { tmpName, tmpId: parsed.tmpId };
  if (proc.error) {
    const code = UNSAFE_DIR_ERRORS.has(proc.error.code) ? 'unsafe_path' : 'publish_failed';
    throw Object.assign(codedError(code), { separateResultRecovery: recovery });
  }
  if (proc.status !== 0 || !parsed.ok) {
    const code = parsed.errCode === 'unsafe_path' || parsed.errCode === 'EEXIST'
      ? parsed.errCode
      : 'publish_failed';
    throw Object.assign(codedError(code), { separateResultRecovery: recovery });
  }
}

function runPinnedResultPublisher() {
  const created = [];
  try {
    const raw = readBoundedStdin(4 * 1024 * 1024).toString('utf-8');
    const req = JSON.parse(raw);
    const resultDir = deserializeDirInfo(req.resultDir);
    const candidateDir = deserializeDirInfo(req.candidateDir);
    assertSafeFileName(req.name, null);
    assertSafeFileName(req.tmpName, null);
    if (!TMP_RESULT_NAME_RE.test(req.tmpName)) throw codedError('unsafe_path');
    if (typeof req.contentB64 !== 'string' || typeof req.sha256 !== 'string') {
      throw codedError('publish_failed');
    }
    const buf = Buffer.from(req.contentB64, 'base64');
    if (sha256(buf) !== req.sha256) throw codedError('publish_failed');

    // Child process starts with OS CWD pinned directly on resultDir while parent stays pinned on candidateDir:
    // - Windows NTFS: both processes hold independent SetCurrentDirectory handles (no FILE_SHARE_DELETE).
    // - POSIX: each process stays bound to its own original directory inode ('.') across write and rollback.
    const dotStat = lstatSync('.', { bigint: true });
    if (!dotStat.isDirectory() || !sameIdentity(resultDir.stat, dotStat)) {
      throw codedError('unsafe_path');
    }
    assertSameDirectory(resultDir);
    assertSameDirectory(candidateDir);

    // Fail fast if result.name already exists before staging tmpName.
    try {
      lstatSync(req.name, { bigint: true });
      throw codedError('EEXIST');
    } catch (err) {
      if (err?.code !== 'ENOENT') throw err;
    }

    // Stage complete verified bytes in unique tmpName, emit (dev, ino) before write/fsync, then hard-link
    // into req.name so callers never see partial bytes and parent can recover even if child is SIGKILL/timeout-killed.
    const tmpOwner = writeExclusiveVerified(req.tmpName, buf, req.sha256, created, (owner) => {
      emitChildLine(`CREATED_TMP:${owner.dev}:${owner.ino}`);
    });
    assertSameDirectory(resultDir);
    assertSameDirectory(candidateDir);

    // Atomically publish via hard-link (fails with EEXIST without overwriting, shares exact tmpOwner (dev, ino),
    // and never exposes partial bytes). If hard-linking is unavailable, fail closed and roll back cleanly.
    linkSync(req.tmpName, req.name);
    const resOwner = {
      path: req.name, dev: tmpOwner.dev, ino: tmpOwner.ino, bytes: tmpOwner.bytes, sha256: tmpOwner.sha256,
    };
    created.push(resOwner);
    unlinkSync(req.tmpName);
    created.shift();
    verifyFileIdentityAndDigest(resOwner, resOwner.bytes, resOwner.sha256);
    assertSameDirectory(resultDir);
    assertSameDirectory(candidateDir);
    emitChildLine('OK');
    process.exitCode = 0;
  } catch (err) {
    if (created.length) {
      unlinkCreatedEntries(created);
    }
    const code = err?.code === 'EEXIST'
      ? 'EEXIST'
      : (UNSAFE_DIR_ERRORS.has(err?.code) ? 'unsafe_path' : 'publish_failed');
    try {
      emitChildLine(`ERR:${code}`);
    } catch {
      /* ignore */
    }
    process.exitCode = code === 'EEXIST' || code === 'unsafe_path' ? 21 : 70;
  }
}

function publishStageFiles(candidateDir, files, allowedNames, result, expectedCandidateInfo = null) {
  let dirInfo;
  if (expectedCandidateInfo) {
    assertSameDirectory(expectedCandidateInfo);
    const current = assertSafeDirChain(candidateDir);
    if (
      normCase(current.real) !== normCase(expectedCandidateInfo.real) ||
      !sameIdentity(expectedCandidateInfo.stat, current.stat)
    ) {
      throw codedError('unsafe_path');
    }
    dirInfo = expectedCandidateInfo;
  } else {
    dirInfo = assertSafeDirChain(candidateDir);
  }
  const savedCwd = process.cwd();
  let pinned = false;
  const candidateCreated = [];
  const separateResultDir = Boolean(result && normCase(result.dir.real) !== normCase(dirInfo.real));
  try {
    // Pin candidateDir via the OS process CWD handle:
    // - On Windows NTFS, SetCurrentDirectory omits FILE_SHARE_DELETE, blocking renames of
    //   candidateDir and its ancestors across writes and rollback without creating any lock file.
    // - On POSIX, bare relative file names stay bound to the original directory inode ('.'),
    //   so rollback still unlinks created artifacts from the original directory even if renamed.
    process.chdir(dirInfo.resolved);
    pinned = true;
    const dotStat = lstatSync('.', { bigint: true });
    if (!dotStat.isDirectory() || !sameIdentity(dirInfo.stat, dotStat)) {
      throw codedError('unsafe_path');
    }
    assertSameDirectory(dirInfo);

    const seen = new Set();
    const writtenCandidates = [];
    for (const item of files) {
      if (seen.has(item.fileName)) throw new Error('duplicate_artifact_name');
      seen.add(item.fileName);
      const buf = decodeAndVerifyFile(item, allowedNames);
      assertSameDirectory(dirInfo);
      writtenCandidates.push(writeExclusiveVerified(item.fileName, buf, item.sha256, candidateCreated));
    }
    assertSameDirectory(dirInfo);
    for (const entry of writtenCandidates) {
      verifyFileIdentityAndDigest(entry, entry.bytes, entry.sha256);
    }
    if (result) {
      assertSameDirectory(result.dir);
      if (separateResultDir) {
        // Keep parent pinned on candidateDir while a child process holds an independent OS CWD pin on result.dir.
        assertSameDirectory(dirInfo);
        publishResultPinned(result, dirInfo);
      } else {
        writeExclusiveVerified(result.name, result.buf, sha256(result.buf), candidateCreated);
        assertSameDirectory(result.dir);
        assertSameDirectory(dirInfo);
      }
    }
    return [...seen];
  } catch (err) {
    if (pinned && candidateCreated.length) {
      unlinkCreatedEntries(candidateCreated);
    }
    if (separateResultDir && err?.separateResultRecovery) {
      recoverFailedSeparateResult(result, err.separateResultRecovery);
    }
    throw err;
  } finally {
    if (pinned) {
      try {
        process.chdir(savedCwd);
      } catch {
        /* ignore */
      }
    }
  }
}

export function filterSafeStderr(rawStderr) {
  if (!rawStderr) return '';
  const kept = [];
  for (const line of String(rawStderr).split(/\r?\n/)) {
    // Stage errors optionally prefix a symbolic code with its response status.
    const match = SAFE_STDERR_RE.exec(line);
    if (match && match[1].length <= 80) kept.push(line);
  }
  return kept.length ? kept.join('\n') + '\n' : '';
}

export function readBoundedFileBytes(filePath, maxBytes = 2 * 1024 * 1024) {
  return readLocalFile(filePath, maxBytes).bytes;
}

export function parseUtf8JsonBuffer(buf) {
  let text = buf.toString('utf-8');
  if (text.startsWith('\uFEFF')) text = text.slice(1);
  return JSON.parse(text);
}

export function readBoundedJsonFile(filePath, maxBytes = 2 * 1024 * 1024) {
  return parseUtf8JsonBuffer(readBoundedFileBytes(filePath, maxBytes));
}

const REQUIRED_SIGN_FILES = new Map([
  ...['external', 'sections', 'approval'].flatMap(role => [
    [`${role}.svg`, [role, 'image/svg+xml']],
    [`${role}.png`, [`${role}-png`, 'image/png']],
  ]),
  ['3D单签署进展汇总.md', ['summary-md', 'text/markdown']],
  ['remind.txt', ['remind-txt', 'text/plain']],
]);
const PNG_SIGNATURE = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
const MIB = 1024 * 1024;

export function verifyFullSignBundle(artifacts, target, getContent, remindLimit = 700) {
  if (!Array.isArray(artifacts) || artifacts.length !== REQUIRED_SIGN_FILES.size) throw codedError('empty_pyout');
  let total = 0;
  const seen = new Set();
  return artifacts.map(artifact => {
    const name = artifact?.relativePath?.slice(target.length + 1);
    const spec = REQUIRED_SIGN_FILES.get(name);
    if (!spec || artifact.relativePath !== `${target}/${name}` || seen.has(name) ||
        artifact.kind !== spec[0] || artifact.mime !== spec[1] ||
        !Number.isInteger(artifact.bytes) || artifact.bytes <= 0 ||
        artifact.bytes > (spec[0] === 'summary-md' ? 2 * MIB : MIB) ||
        !/^[a-f0-9]{64}$/.test(artifact.sha256)) throw codedError('empty_pyout');
    seen.add(name);
    total += artifact.bytes;
    if (total > 8 * MIB) throw codedError('empty_pyout');
    const content = getContent(name, artifact.bytes);
    if (content.length !== artifact.bytes || sha256(content) !== artifact.sha256) throw codedError('empty_pyout');
    if (spec[1] === 'image/png') {
      const imageOk = content.length >= 45 && content.subarray(0, 8).equals(PNG_SIGNATURE) &&
        content.toString('ascii', 12, 16) === 'IHDR' &&
        content.readUInt32BE(16) * content.readUInt32BE(20) > 0 &&
        content.readUInt32BE(16) * content.readUInt32BE(20) <= 2_000_000 &&
        content.toString('ascii', content.length - 8, content.length - 4) === 'IEND';
      if (!imageOk) throw codedError('empty_pyout');
    } else {
      const decoded = new TextDecoder('utf-8', { fatal: true }).decode(content);
      if ((spec[1] === 'image/svg+xml' && !/^<svg[\s>]/.test(decoded.trimStart())) ||
          (name === 'remind.txt' && [...decoded].length > remindLimit)) throw codedError('empty_pyout');
    }
    return { fileName: name, role: spec[0], mimeType: spec[1], bytes: content.length,
      sha256: artifact.sha256, encoding: 'base64', content: content.toString('base64') };
  });
}

export function assertLocalPath(filePath) {
  if (!path.isAbsolute(filePath) ||
      (process.platform === 'win32' && !/^[A-Za-z]:[\\/]/.test(filePath)) ||
      filePath.startsWith('//')) throw codedError('unsafe_path');
  const root = path.parse(filePath).root;
  for (const part of filePath.slice(root.length).split(path.sep).filter(Boolean)) {
    assertSafeFileName(part);
  }
}

export function pathsOverlap(first, second) {
  return isRelativeTo(first, second) || isRelativeTo(second, first);
}

export function ensureLocalDirectory(dirPath) {
  try {
    return assertSafeDirChain(dirPath);
  } catch (err) {
    if (err.code !== 'ENOENT') throw err;
  }
  const parent = assertSafeDirChain(path.dirname(dirPath));
  assertSafeFileName(path.basename(dirPath));
  assertSameDirectory(parent);
  try {
    mkdirSync(dirPath, { mode: 0o700 });
  } catch (err) {
    if (err.code !== 'EEXIST') throw err;
  }
  assertSameDirectory(parent);
  return assertSafeDirChain(dirPath);
}

export function readLocalFile(filePath, maxBytes, { missing = false } = {}) {
  const resolved = path.resolve(filePath);
  const parent = assertSafeDirChain(path.dirname(resolved));
  assertSafeFileName(path.basename(resolved));
  let entry;
  try {
    entry = lstatSync(resolved, { bigint: true });
  } catch (err) {
    if (missing && err.code === 'ENOENT') return null;
    throw err;
  }
  if (!entry.isFile() || entry.isSymbolicLink() || normCase(realpathSync.native(resolved)) !== normCase(resolved)) {
    throw codedError('unsafe_path');
  }
  if (entry.size > BigInt(maxBytes)) throw codedError('input_budget_exceeded');
  const bytes = Buffer.alloc(Number(entry.size));
  const fd = openSync(resolved, 'r');
  try {
    assertFileSnapshot(entry, fstatSync(fd, { bigint: true }));
    let used = 0;
    while (used < bytes.length) {
      const read = readSync(fd, bytes, used, bytes.length - used, null);
      if (!read) throw codedError('file_changed');
      used += read;
    }
    assertFileSnapshot(entry, fstatSync(fd, { bigint: true }));
  } finally {
    closeSync(fd);
  }
  assertFileSnapshot(entry, lstatSync(resolved, { bigint: true }));
  assertSameDirectory(parent);
  return { stat: entry, bytes, sha256: sha256(bytes) };
}

function assertFileSnapshot(expected, actual) {
  if (!actual.isFile() || !sameIdentity(expected, actual) || expected.size !== actual.size ||
      expected.mtimeNs !== actual.mtimeNs || expected.ctimeNs !== actual.ctimeNs) {
    throw codedError('file_changed');
  }
}

function unlinkOwned(owner) {
  try {
    if (sameIdentity(owner, lstatSync(owner.path, { bigint: true }))) unlinkSync(owner.path);
  } catch (err) {
    if (err.code !== 'ENOENT') throw err;
  }
}

export function withDirectoryLock(directory, fn, { name = '.lock', timeoutMs = 3000 } = {}) {
  const parent = assertSafeDirChain(directory);
  assertSafeFileName(name);
  const lock = path.join(parent.resolved, name);
  const deadline = performance.now() + timeoutMs;
  let fd;
  while (fd === undefined) {
    assertSameDirectory(parent);
    try {
      fd = openSync(lock, 'wx', 0o600);
    } catch (err) {
      if (err.code !== 'EEXIST') throw err;
      const existing = lstatSync(lock, { bigint: true, throwIfNoEntry: false });
      if (existing && (!existing.isFile() || existing.isSymbolicLink() || existing.nlink !== 1n)) {
        throw codedError('unsafe_path');
      }
      const left = deadline - performance.now();
      if (left <= 0) throw codedError('config_locked');
      sleepForRename(Math.min(40, left));
    }
  }
  const owner = { path: lock, ...fstatSync(fd, { bigint: true }) };
  const recheck = () => {
    assertSameDirectory(parent);
    if (!sameIdentity(owner, lstatSync(lock, { bigint: true }))) throw codedError('unsafe_path');
  };
  try {
    recheck();
    return fn(recheck);
  } finally {
    closeSync(fd);
    assertSameDirectory(parent);
    unlinkOwned(owner);
  }
}

export function atomicWriteLocalFile(destination, bytes, prior = null, recheck = () => {}) {
  const parent = assertSafeDirChain(path.dirname(destination));
  assertSafeFileName(path.basename(destination));
  const file = path.join(parent.resolved, `.vse-write-${randomUUID()}.tmp`);
  const created = [];
  try {
    writeExclusiveVerified(file, bytes, sha256(bytes), created);
    recheck();
    assertSameDirectory(parent);
    verifyFileIdentityAndDigest(created[0], created[0].bytes, created[0].sha256);
    if (prior) {
      const live = readLocalFile(destination, prior.bytes.length);
      assertFileSnapshot(prior.stat, live.stat);
      if (prior.sha256 !== live.sha256) throw codedError('file_changed');
      renameSync(file, destination);
    } else {
      try {
        // Hard-link creation publishes the complete file and never replaces a
        // destination that appears between validation and the commit syscall.
        linkSync(file, destination);
      } catch (err) {
        if (err.code === 'EEXIST') throw codedError('output_exists');
        throw err;
      }
    }
    return { path: destination, dev: created[0].dev, ino: created[0].ino };
  } finally {
    try {
      assertSameDirectory(parent);
      for (const owner of created) unlinkOwned(owner);
    } catch {
      // An identity mismatch must never remove another invocation's files.
    }
  }
}

export function configBackupRevisions(directory) {
  let files;
  try {
    const parent = assertSafeDirChain(directory);
    files = readdirSync(directory, { withFileTypes: true });
    assertSameDirectory(parent);
  } catch (err) {
    if (err.code === 'ENOENT') return [];
    throw err;
  }
  const revisions = [];
  for (const entry of files) {
    if (!/^(0|[1-9][0-9]*)\.json$/.test(entry.name)) continue;
    if (!entry.isFile() || entry.isSymbolicLink()) throw codedError('unsafe_path');
    const revision = Number(path.basename(entry.name, '.json'));
    if (!Number.isSafeInteger(revision)) throw codedError('config_invalid');
    revisions.push(revision);
  }
  return revisions.sort((a, b) => b - a);
}

export function replaceWithBackup(config, destination, bytes, prior, backupParts, revision, recheck) {
  if (!prior) return atomicWriteLocalFile(destination, bytes, null, recheck);
  let backupDir = config;
  for (const name of ['backups', ...backupParts]) {
    backupDir = ensureLocalDirectory(path.join(backupDir, name)).resolved;
  }
  const backupInfo = assertSafeDirChain(backupDir);
  const revisions = configBackupRevisions(backupDir);
  const backupPath = path.join(backupDir, `${revision}.json`);
  const existing = readLocalFile(backupPath, prior.bytes.length, { missing: true });
  if (existing && existing.sha256 !== prior.sha256) throw codedError('config_changed');
  const owner = existing ? null : atomicWriteLocalFile(backupPath, prior.bytes, null, recheck);
  try {
    atomicWriteLocalFile(destination, bytes, prior, recheck);
  } catch (err) {
    if (owner) {
      assertSameDirectory(backupInfo);
      unlinkOwned(owner);
    }
    throw err;
  }
  const retained = [...new Set([...revisions, revision])].sort((a, b) => b - a);
  for (const old of retained.slice(5)) {
    try {
      recheck();
      assertSameDirectory(backupInfo);
      unlinkSync(path.join(backupDir, `${old}.json`));
    } catch {
      process.stderr.write('已保存新修订，旧备份清理失败。\n');
      break;
    }
  }
}

const RUNTIME_SELF_PATH = fileURLToPath(import.meta.url);
if (
  process.argv[1] &&
  normCase(process.argv[1]) === normCase(RUNTIME_SELF_PATH) &&
  process.argv[2] === '--publish-result-pinned'
) {
  runPinnedResultPublisher();
}
