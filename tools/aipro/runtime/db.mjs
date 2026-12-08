// M1 受管 Node 22 原生 node:sqlite 单写权威底座（WAL/DELETE、全生命周期维护协调、单调 fence 租约、VACUUM INTO 备份、损库可救援可回滚恢复）。
import { randomBytes, randomUUID } from 'node:crypto';
import {
  closeSync,
  copyFileSync,
  existsSync,
  fstatSync,
  fsyncSync,
  linkSync,
  lstatSync,
  mkdirSync,
  openSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmdirSync,
  rmSync,
  unlinkSync,
  writeSync,
} from 'node:fs';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';

import {
  assertSafeDirChain,
  cleanupPrivateTempDir,
  createPrivateTempDir,
  ensureLocalDirectory,
  sha256,
} from '../vse_runtime.mjs';
import {
  SQLITE_HEADER,
  VseRuntimeError,
  assertPlainBytes,
  cleanupOwnedSnapshotDirSafe,
  fail,
  gate,
  readFilePrefixSafe,
  redactSensitiveText,
  safeCopyPlainFile,
  sanitizeForJson,
} from './io_safe.mjs';

export const SCHEMA_VERSION = 3;
const BUSY_WAIT_BUFFER = new Int32Array(new SharedArrayBuffer(4));
const MAINT_COORD_DB = '.vse_db_coord.sqlite';
const MAINT_LOCK_NAME = '.vse_db_maint.lock';
const CONN_LOCK_PREFIX = '.vse_db_conn_';
const CONN_LOCK_RE = /^\.vse_db_conn_(\d+)_[0-9a-f]+\.lock$/;
const RESTORE_PREV_PREFIX = '.restore-prev-';
const RESTORE_PREV_RE = /^\.restore-prev-(\d+)-[0-9a-f]+$/;
const RESTORE_STATE_FILE = '.restore_state.json';
const RESTORE_STATE_TMP_RE = /^\.restore_state\.tmp-\d+-[0-9a-f]{8}$/;
const VALID_RESTORE_PHASES = new Set(['staging', 'installing', 'rolling_back', 'committed']);

const EXPECTED_SCHEMA_COLUMNS = {
  schema_migrations: ['version', 'applied_at'],
  snapshots: [
    'id', 'source_system', 'project', 'tdc_project', 'business_date', 'baseline_date',
    'input_sha256', 'baseline_sha256', 'source_file_name', 'row_count',
    'summary_json', 'artifacts_json', 'output_dir', 'stage_dir', 'idempotency_key',
    'request_fingerprint', 'allow_degraded', 'degraded',
    'lease_name', 'lease_owner', 'lease_fence', 'status', 'created_at',
  ],
  sync_leases: ['name', 'owner', 'fence', 'acquired_at', 'expires_at'],
  published_jobs: [
    'idempotency_key', 'request_fingerprint', 'lease_name', 'fence',
    'snapshot_id', 'result_json', 'published_at',
  ],
  auth_breakers: [
    'site', 'state', 'reason_code', 'http_status', 'latched_at',
    'last_probe_at', 'probe_count', 'password_submissions', 'last_valid_snapshot_id',
  ],
  config_revisions: [
    'dataset', 'revision', 'sha256', 'row_count', 'payload_json',
    'diff_json', 'actor', 'note', 'created_at',
  ],
  roster_entries: ['name', 'department', 'team', 'responsibility', 'updated_revision'],
  collab_drafts: [
    'draft_id', 'channel', 'snapshot_id', 'status', 'recipient_summary',
    'payload_json', 'confirmation_digest', 'created_at', 'confirmed_at', 'confirmed_by',
  ],
  audit_log: ['id', 'ts', 'action', 'actor', 'target', 'status', 'code', 'detail_json'],
};

// Base columns required in EVERY legitimate historical VSE schema (v1..v3) so foreign DBs with a generic schema_migrations table are rejected (Astra R9 P1-1).
const BASE_V1_SCHEMA_COLUMNS = {
  schema_migrations: ['version', 'applied_at'],
  snapshots: [
    'id', 'source_system', 'project', 'tdc_project', 'business_date', 'baseline_date',
    'input_sha256', 'baseline_sha256', 'source_file_name', 'row_count',
    'summary_json', 'artifacts_json', 'output_dir', 'idempotency_key', 'status', 'created_at',
  ],
  sync_leases: ['name', 'owner', 'fence', 'acquired_at', 'expires_at'],
  published_jobs: ['idempotency_key', 'lease_name', 'fence', 'snapshot_id', 'result_json', 'published_at'],
  auth_breakers: [
    'site', 'state', 'reason_code', 'http_status', 'latched_at',
    'last_probe_at', 'probe_count', 'password_submissions', 'last_valid_snapshot_id',
  ],
  config_revisions: [
    'dataset', 'revision', 'sha256', 'row_count', 'payload_json',
    'diff_json', 'actor', 'note', 'created_at',
  ],
  roster_entries: ['name', 'department', 'team', 'responsibility', 'updated_revision'],
  collab_drafts: [
    'draft_id', 'channel', 'snapshot_id', 'status', 'recipient_summary',
    'payload_json', 'confirmation_digest', 'created_at', 'confirmed_at',
  ],
  audit_log: ['id', 'ts', 'action', 'actor', 'target', 'status', 'code', 'detail_json'],
};

function sleepSync(ms) {
  if (ms > 0) Atomics.wait(BUSY_WAIT_BUFFER, 0, 0, ms);
}

function isSqliteBusy(err) {
  const msg = String(err?.message ?? '');
  return err?.errcode === 5 || err?.errcode === 6 || /database is locked|SQLITE_BUSY/i.test(msg);
}

// Conservative PID liveness probe: ONLY definitive ESRCH means dead; EPERM or any unknown error is treated as alive (Astra R6 P1-1).
function isProcessAlive(pid) {
  if (!Number.isInteger(pid) || pid <= 0) return false;
  if (pid === process.pid) return true;
  try {
    process.kill(pid, 0);
    return true;
  } catch (err) {
    return err?.code !== 'ESRCH';
  }
}

function parseLockPid(lockPath) {
  try {
    const raw = readFileSync(lockPath, 'utf8').trim();
    const pid = Number(raw.split(':')[0]);
    return Number.isInteger(pid) && pid > 0 ? pid : null;
  } catch {
    return null;
  }
}

function lstatOrNull(filePath) {
  try {
    return lstatSync(filePath, { bigint: true });
  } catch (err) {
    if (err?.code === 'ENOENT') return null;
    throw err;
  }
}

export function resolveStateDbPath(runtimeRoot) {
  const rootInfo = assertSafeDirChain(runtimeRoot);
  const dataDir = path.join(rootInfo.resolved, 'data');
  ensureLocalDirectory(dataDir);
  return path.join(dataDir, 'vse_state.sqlite');
}

// Verify main DB file AND existing WAL/SHM/journal sidecars using lstat (catches dangling symlinks, P1-5).
export function verifySqlitePlainHeader(dbPath) {
  const resolved = path.resolve(dbPath);
  const sidecars = [`${resolved}-wal`, `${resolved}-shm`, `${resolved}-journal`];
  for (const sc of sidecars) {
    const st = lstatOrNull(sc);
    if (!st) continue;
    gate(!st.isSymbolicLink() && st.isFile(), 'E_UNSAFE_PATH', 'SQLite sidecar must be regular file');
    let head;
    try {
      head = readFilePrefixSafe(sc, 16);
    } catch (err) {
      // Concurrent short-lived SQLite close may remove -wal/-shm/-journal cleanly between lstat and open (Carbon R11 P1-1).
      if ((err?.code === 'ENOENT' || (err instanceof VseRuntimeError && err.code === 'E_FILE_NOT_FOUND')) && !lstatOrNull(sc)) {
        continue;
      }
      throw err;
    }
    if (head.length > 0) assertPlainBytes(head);
  }
  const mainStat = lstatOrNull(resolved);
  if (!mainStat) return { exists: false, plain: true };
  gate(!mainStat.isSymbolicLink() && mainStat.isFile(), 'E_UNSAFE_PATH', 'SQLite DB path must be regular file');
  const head = readFilePrefixSafe(resolved, 16);
  if (head.length === 0) return { exists: true, plain: true, empty: true };
  assertPlainBytes(head, SQLITE_HEADER, 'E_DB_CORRUPT');
  return { exists: true, plain: true, headHex: head.toString('hex') };
}

function unlinkIfSameStat(filePath, expectedStat) {
  if (!expectedStat) return;
  try {
    const cur = lstatOrNull(filePath);
    if (cur && !cur.isSymbolicLink() && cur.dev === expectedStat.dev && cur.ino === expectedStat.ino) {
      rmSync(filePath, { force: true });
    }
  } catch { /* ignore */ }
}

function writeRestoreStateAtomic(stashDir, stateObj) {
  const payload = Buffer.from(JSON.stringify(stateObj) + '\n', 'utf8');
  const tmpPath = path.join(stashDir, `.restore_state.tmp-${process.pid}-${randomBytes(4).toString('hex')}`);
  const finalPath = path.join(stashDir, RESTORE_STATE_FILE);
  let fd;
  try {
    fd = openSync(tmpPath, 'wx', 0o600);
    writeSync(fd, payload);
    fsyncSync(fd);
    closeSync(fd);
    fd = undefined;
    renameSync(tmpPath, finalPath);
  } catch (err) {
    if (fd !== undefined) {
      try { closeSync(fd); } catch { /* ignore */ }
    }
    try { rmSync(tmpPath, { force: true }); } catch { /* ignore */ }
    throw err;
  }
}

// Strict per-phase validation of .restore_state.json: distinguishes ENOENT (null) from corrupt/partial/symlink/DLP manifest (Carbon R9 P2-1 / Astra R11 #1, #6).
function readRestoreStateSafe(stashDir, expectedTargetName, familyNames) {
  const statePath = path.join(stashDir, RESTORE_STATE_FILE);
  const st = lstatOrNull(statePath);
  if (!st) return null;
  gate(!st.isSymbolicLink() && st.isFile(), 'E_DB_CORRUPT', 'Restore state manifest must be a regular file');
  gate(st.size <= 65536n, 'E_DB_CORRUPT', 'Restore state manifest exceeds size limit');
  let parsed;
  try {
    const raw = readFileSync(statePath);
    assertPlainBytes(raw);
    parsed = JSON.parse(raw.toString('utf8'));
  } catch (err) {
    if (err instanceof VseRuntimeError && err.code === 'E_DLP_CONTAINER') throw err;
    fail('E_DB_CORRUPT', 'Restore state manifest is unreadable or corrupt');
  }
  gate(
    parsed && typeof parsed === 'object' && !Array.isArray(parsed) && typeof parsed.phase === 'string' && VALID_RESTORE_PHASES.has(parsed.phase),
    'E_DB_CORRUPT',
    'Restore state manifest has invalid or unknown phase',
  );
  gate(
    typeof parsed.targetName === 'string' && parsed.targetName.length > 0 && parsed.targetName === expectedTargetName,
    'E_DB_CORRUPT',
    'Restore state manifest targetName is missing or mismatched',
  );
  const familySet = new Set(familyNames);
  gate(
    Array.isArray(parsed.movedFiles) && parsed.movedFiles.every((f) => typeof f === 'string' && familySet.has(f)),
    'E_DB_CORRUPT',
    'Restore state manifest movedFiles is missing or invalid',
  );
  if (parsed.installStarted !== undefined) {
    gate(typeof parsed.installStarted === 'boolean', 'E_DB_CORRUPT', 'Restore state installStarted must be boolean');
  }
  if (parsed.hadOriginalMain !== undefined) {
    gate(typeof parsed.hadOriginalMain === 'boolean', 'E_DB_CORRUPT', 'Restore state hadOriginalMain must be boolean');
  }
  if (parsed.candidateCleaned !== undefined) {
    gate(typeof parsed.candidateCleaned === 'boolean', 'E_DB_CORRUPT', 'Restore state candidateCleaned must be boolean');
  }
  if (parsed.phase === 'staging') {
    gate(parsed.installStarted === false, 'E_DB_CORRUPT', 'Staging manifest requires installStarted=false');
  } else if (parsed.phase === 'installing') {
    gate(parsed.installStarted === true, 'E_DB_CORRUPT', 'Installing manifest requires installStarted=true');
    // Refuse incomplete installing manifest missing both explicit hadOriginalMain and movedFiles proof of original main (Astra R11 #6).
    gate(
      typeof parsed.hadOriginalMain === 'boolean' || parsed.movedFiles.includes(expectedTargetName),
      'E_DB_CORRUPT',
      'Installing manifest lacks authoritative original-main evidence',
    );
  } else if (parsed.phase === 'committed') {
    gate(parsed.installStarted !== false, 'E_DB_CORRUPT', 'Committed manifest cannot have installStarted=false');
  }
  return parsed;
}

function listRestoreStashNames(dataDir) {
  let entries;
  try {
    entries = readdirSync(dataDir, { withFileTypes: true });
  } catch {
    // Never treat a directory enumeration I/O failure as "zero pending stashes" (Astra R8 P1-2).
    fail('E_DB_BUSY', 'Failed to scan database directory for pending restore stashes');
  }
  const names = [];
  for (const e of entries) {
    if (!e.name.startsWith(RESTORE_PREV_PREFIX)) continue;
    gate(!e.isSymbolicLink() && e.isDirectory(), 'E_UNSAFE_PATH', 'Restore stash entry must be a regular directory');
    names.push(e.name);
  }
  return names.sort().reverse();
}

function assertCoordLockFree(dataDir) {
  const coordPath = path.join(path.resolve(dataDir), MAINT_COORD_DB);
  const st = lstatOrNull(coordPath);
  if (!st) return;
  gate(!st.isSymbolicLink() && st.isFile(), 'E_UNSAFE_PATH', 'Maintenance coordination DB must be regular file');
  let probe;
  try {
    probe = new DatabaseSync(coordPath, { readOnly: true });
    probe.exec('PRAGMA busy_timeout = 0');
    probe.prepare('SELECT 1 FROM sqlite_master LIMIT 1').get();
  } catch (err) {
    if (isSqliteBusy(err)) {
      fail('E_DB_BUSY', 'Database maintenance/restore is currently in progress');
    }
    throw err;
  } finally {
    if (probe) {
      try { probe.close(); } catch { /* ignore */ }
    }
  }
}

function assertNotUnderMaintenance(dataDir) {
  const resolvedDir = path.resolve(dataDir);
  assertCoordLockFree(resolvedDir);
  const lockPath = path.join(resolvedDir, MAINT_LOCK_NAME);
  const st = lstatOrNull(lockPath);
  if (!st) return;
  gate(!st.isSymbolicLink() && st.isFile(), 'E_UNSAFE_PATH');
  const pid = parseLockPid(lockPath);
  if (pid && !isProcessAlive(pid)) {
    // Reclaim dead PID's stale lock ONLY inside OS-kernel exclusive maintenance lock (zero race with new holder, Astra R6 P1-1).
    withMaintenanceLock(resolvedDir, () => {});
    return;
  }
  fail('E_DB_BUSY', 'Database maintenance/restore is currently in progress');
}

function restoreStashedFamilyStrict(dirResolved, stashDir, targetName, namesToRestore) {
  // Move main DB FIRST; fail-closed if main OR ANY stashed sidecar fails to move back (NEVER open split DB).
  const ordered = [...namesToRestore].sort((a, b) => (a === targetName ? -1 : (b === targetName ? 1 : 0)));
  for (const name of ordered) {
    const src = path.join(stashDir, name);
    if (!lstatOrNull(src)) continue;
    const dst = path.join(dirResolved, name);
    if (lstatOrNull(dst)) {
      fail('E_DB_CORRUPT', `Unexpected target file ${name} already present while restoring stashed generation`);
    }
    try {
      renameSync(src, dst);
    } catch {
      fail('E_DB_BUSY', `Failed to restore stashed database file ${name}; refusing to open incomplete database`);
    }
  }
}

function removeLiveFamilyStrict(dirResolved, familyNames, contextLabel) {
  for (const name of familyNames) {
    const livePath = path.join(dirResolved, name);
    if (!lstatOrNull(livePath)) continue;
    try {
      rmSync(livePath, { force: true });
    } catch {
      fail('E_DB_BUSY', `Failed to remove ${name} during ${contextLabel}`);
    }
    gate(!lstatOrNull(livePath), 'E_DB_BUSY', `Live file ${name} remained on disk during ${contextLabel}`);
  }
}

// Validate EVERY entry inside a restore stash BEFORE reading manifest, moving, or deleting ANY file (Astra R9/R11 #1).
function assertRestoreStashLayoutSafe(stashDir, familyNames) {
  const dirStat = lstatOrNull(stashDir);
  gate(dirStat && !dirStat.isSymbolicLink() && dirStat.isDirectory(), 'E_UNSAFE_PATH', 'Restore stash path must be a regular directory');
  const familySet = new Set(familyNames);
  let entries;
  try {
    entries = readdirSync(stashDir, { withFileTypes: true });
  } catch {
    fail('E_DB_BUSY', 'Failed to inspect restore stash directory layout');
  }
  for (const entry of entries) {
    const full = path.join(stashDir, entry.name);
    const est = lstatOrNull(full);
    if (!est) continue;
    const isKnownState = entry.name === RESTORE_STATE_FILE || RESTORE_STATE_TMP_RE.test(entry.name);
    const isAllowed = !est.isSymbolicLink() && est.isFile() && (isKnownState || familySet.has(entry.name));
    gate(isAllowed, 'E_DB_CORRUPT', `Unrecognized or unsafe entry inside restore stash: ${entry.name}`);
  }
}

// Flat non-recursive stash cleaner: refuses unrecognized entries, unlinks .restore_state.json LAST right before rmdirSync (Astra R9/R11 #1).
function removeKnownRestoreStashDir(stashDir, familyNames, { allowCommittedFamily = false } = {}) {
  const dirStat = lstatOrNull(stashDir);
  if (!dirStat) return;
  gate(!dirStat.isSymbolicLink() && dirStat.isDirectory(), 'E_UNSAFE_PATH', 'Restore stash path must be a regular directory');
  const familySet = new Set(familyNames);
  let entries;
  try {
    entries = readdirSync(stashDir, { withFileTypes: true });
  } catch {
    fail('E_DB_BUSY', 'Failed to inspect restore stash directory before cleanup');
  }
  const filesToUnlink = [];
  for (const entry of entries) {
    const full = path.join(stashDir, entry.name);
    const est = lstatOrNull(full);
    if (!est) continue;
    if (!allowCommittedFamily && familySet.has(entry.name)) {
      fail('E_DB_BUSY', 'Refusing to remove restore stash while database files remain');
    }
    const isKnownState = entry.name === RESTORE_STATE_FILE || RESTORE_STATE_TMP_RE.test(entry.name);
    const isAllowed = !est.isSymbolicLink() && est.isFile() && (isKnownState || (allowCommittedFamily && familySet.has(entry.name)));
    gate(isAllowed, 'E_DB_CORRUPT', `Refusing to remove unrecognized or unsafe entry in restore stash: ${entry.name}`);
    filesToUnlink.push({ name: entry.name, full, stat: est });
  }
  // Always unlink .restore_state.json LAST so mid-cleanup crash on a committed stash NEVER leaves old DB files looking like a legacy stash (Astra R11 #1).
  filesToUnlink.sort((a, b) => (a.name === RESTORE_STATE_FILE ? 1 : (b.name === RESTORE_STATE_FILE ? -1 : 0)));
  for (const item of filesToUnlink) {
    const cur = lstatOrNull(item.full);
    if (!cur) continue;
    gate(!cur.isSymbolicLink() && cur.isFile() && cur.dev === item.stat.dev && cur.ino === item.stat.ino, 'E_UNSAFE_PATH');
    try {
      unlinkSync(item.full);
    } catch {
      fail('E_DB_BUSY', 'Failed to unlink restore stash file during cleanup');
    }
  }
  try {
    rmdirSync(stashDir);
  } catch {
    fail('E_DB_BUSY', 'Failed to remove completed restore stash directory');
  }
  gate(!lstatOrNull(stashDir), 'E_DB_BUSY', 'Restore stash directory remained on disk after cleanup');
}

function safeRemoveEmptyStash(stashDir, familyNames) {
  // Invariant: NEVER delete a non-committed restore stash if ANY DB/WAL/SHM/journal or unrecognized entry remains inside it (Astra R7/R8/R9/R11).
  removeKnownRestoreStashDir(stashDir, familyNames, { allowCommittedFamily: false });
}

// Single authoritative idempotent rollback executor shared by BOTH immediate restore rollback AND crash recovery (Astra R8/R9/R11 #2, #6).
function executeRollingBackLocked(dirInfo, stashDir, targetName, state) {
  const familyNames = [targetName, `${targetName}-wal`, `${targetName}-shm`, `${targetName}-journal`];
  assertRestoreStashLayoutSafe(stashDir, familyNames);
  const mainPath = path.join(dirInfo.resolved, targetName);
  const stashedMain = path.join(stashDir, targetName);
  const hasStashedMain = Boolean(lstatOrNull(stashedMain));
  const hasLiveMain = Boolean(lstatOrNull(mainPath));

  // Resolve hadOriginalMain strictly: NEVER infer false from an omitted field (Astra R11 #6).
  let hadOriginalMain;
  if (typeof state.hadOriginalMain === 'boolean') {
    hadOriginalMain = state.hadOriginalMain;
  } else if (Array.isArray(state.movedFiles) && state.movedFiles.includes(targetName)) {
    hadOriginalMain = true;
  } else if (state.installStarted === false && !hasStashedMain) {
    hadOriginalMain = hasLiveMain;
  } else {
    fail('E_DB_CORRUPT', 'Rollback manifest lacks authoritative hadOriginalMain evidence');
  }

  if (state.installStarted === true && hadOriginalMain === false) {
    // Two durable sub-phases: (1) purge uncommitted candidate once, persist candidateCleaned=true, (2) restore any stashed sidecars idempotently (Astra R9/R11 #2).
    if (state.candidateCleaned === false) {
      removeLiveFamilyStrict(dirInfo.resolved, familyNames, 'rollback of candidate without prior main DB');
      writeRestoreStateAtomic(stashDir, { ...state, phase: 'rolling_back', hadOriginalMain: false, candidateCleaned: true });
    } else if (state.candidateCleaned !== true) {
      // Legacy rolling_back without candidateCleaned: ONLY safe to purge live candidate if movedFiles is empty (zero original sidecars ever existed!).
      const movedOriginalSidecars = Array.isArray(state.movedFiles) ? state.movedFiles : [];
      if (movedOriginalSidecars.length > 0) {
        const ambiguousRestored = movedOriginalSidecars.some(
          (n) => Boolean(lstatOrNull(path.join(dirInfo.resolved, n))) || !lstatOrNull(path.join(stashDir, n)),
        );
        gate(!ambiguousRestored, 'E_DB_CORRUPT', 'Ambiguous legacy rollback without candidateCleaned; preserving live sidecars');
      }
      removeLiveFamilyStrict(dirInfo.resolved, familyNames, 'rollback of candidate without prior main DB');
      writeRestoreStateAtomic(stashDir, { ...state, phase: 'rolling_back', hadOriginalMain: false, candidateCleaned: true });
    }
    restoreStashedFamilyStrict(dirInfo.resolved, stashDir, targetName, familyNames.slice(1));
    safeRemoveEmptyStash(stashDir, familyNames);
    return;
  }

  if (hasStashedMain) {
    if (state.installStarted === true && state.candidateCleaned !== true) {
      removeLiveFamilyStrict(dirInfo.resolved, familyNames, 'rollback recovery');
      writeRestoreStateAtomic(stashDir, { ...state, phase: 'rolling_back', hadOriginalMain, candidateCleaned: true });
    }
    restoreStashedFamilyStrict(dirInfo.resolved, stashDir, targetName, familyNames);
    safeRemoveEmptyStash(stashDir, familyNames);
  } else if (hasLiveMain) {
    // Main DB was already moved back during interrupted rollback (or never moved during staging); restore ALL remaining stashed sidecars unconditionally.
    restoreStashedFamilyStrict(dirInfo.resolved, stashDir, targetName, familyNames.slice(1));
    safeRemoveEmptyStash(stashDir, familyNames);
  } else if (!familyNames.some((n) => Boolean(lstatOrNull(path.join(stashDir, n))))) {
    safeRemoveEmptyStash(stashDir, familyNames);
  } else {
    fail('E_DB_CORRUPT', 'Restore rollback stash has sidecars without matching main database');
  }
}

// Recover interrupted restore stashes STRICTLY under exclusive maintenance lock & zero active connections (Astra R6/R8/R9/R11).
function recoverPendingRestoreStashLocked(dirInfo, targetName) {
  const stashes = listRestoreStashNames(dirInfo.resolved);
  if (stashes.length === 0) return;
  assertNoActiveConnMarkers(dirInfo.resolved);
  const familyNames = [targetName, `${targetName}-wal`, `${targetName}-shm`, `${targetName}-journal`];
  const mainPath = path.join(dirInfo.resolved, targetName);

  for (const stashName of stashes) {
    const m = RESTORE_PREV_RE.exec(stashName);
    gate(Boolean(m), 'E_DB_CORRUPT', `Malformed restore stash directory name: ${stashName}`);
    const ownerPid = Number(m[1]);
    if (ownerPid && ownerPid !== process.pid && isProcessAlive(ownerPid)) {
      fail('E_DB_BUSY', 'Active restore process owns pending restore stash');
    }
    const stashDir = path.join(dirInfo.resolved, stashName);
    // Validate ALL stash entries (including symlink manifest check!) BEFORE reading manifest or mutating anything (Astra R11 #1).
    assertRestoreStashLayoutSafe(stashDir, familyNames);
    const state = readRestoreStateSafe(stashDir, targetName, familyNames);

    if (state) {
      if (state.phase === 'committed') {
        // New generation was already verified & committed; clean up ONLY known files via non-recursive rmdir with manifest unlinked LAST (Astra R11 #1).
        removeKnownRestoreStashDir(stashDir, familyNames, { allowCommittedFamily: true });
        continue;
      }

      if (state.phase === 'staging') {
        // Crash occurred BEFORE installing any new generation: live files in dataDir are ORIGINAL same-generation sidecars!
        // Persist rolling_back state strictly BEFORE moving any file (Astra R8 P0-1).
        const nextState = { ...state, phase: 'rolling_back', installStarted: false, candidateCleaned: false };
        writeRestoreStateAtomic(stashDir, nextState);
        executeRollingBackLocked(dirInfo, stashDir, targetName, nextState);
        continue;
      }

      if (state.phase === 'installing') {
        // ALL pre-existing original files were moved into stash BEFORE entering 'installing'; any live family file is half-installed new gen.
        const nextState = { ...state, phase: 'rolling_back', installStarted: true, candidateCleaned: false };
        writeRestoreStateAtomic(stashDir, nextState);
        executeRollingBackLocked(dirInfo, stashDir, targetName, nextState);
        continue;
      }

      if (state.phase === 'rolling_back') {
        executeRollingBackLocked(dirInfo, stashDir, targetName, state);
        continue;
      }

      fail('E_DB_CORRUPT', `Unknown restore stash phase: ${state.phase}`);
    }

    // No state manifest in stashDir (layout already validated above).
    const stashedMain = path.join(stashDir, targetName);
    const hasStashedMain = Boolean(lstatOrNull(stashedMain));
    const hasLiveMain = Boolean(lstatOrNull(mainPath));
    const hasAnyStashedFamily = familyNames.some((n) => Boolean(lstatOrNull(path.join(stashDir, n))));

    if (!hasAnyStashedFamily) {
      // Dead-PID empty/temp-only init stash created before first state write: clean up cleanly to prevent retry deadlock (Astra R8 P1-1 / Carbon R8 P1-2).
      safeRemoveEmptyStash(stashDir, familyNames);
      continue;
    }

    // Legacy stash without manifest: ONLY restore when live main DB is absent AND stashed main exists; fail-closed if ambiguous or orphaned sidecars.
    if (!hasLiveMain && hasStashedMain) {
      restoreStashedFamilyStrict(dirInfo.resolved, stashDir, targetName, familyNames);
      safeRemoveEmptyStash(stashDir, familyNames);
    } else {
      fail('E_DB_CORRUPT', 'Ambiguous or incomplete legacy restore stash without state manifest');
    }
  }
}

function acquireConnSessionMarker(dataDir) {
  const dirInfo = assertSafeDirChain(dataDir);
  assertNotUnderMaintenance(dirInfo.resolved);
  const markerName = `${CONN_LOCK_PREFIX}${process.pid}_${randomBytes(6).toString('hex')}.lock`;
  const markerPath = path.join(dirInfo.resolved, markerName);
  let fd;
  let createdMarker = false;
  let markerStat = null;
  try {
    fd = openSync(markerPath, 'wx', 0o600);
    createdMarker = true;
    markerStat = fstatSync(fd, { bigint: true });
    writeSync(fd, `${process.pid}:${Date.now()}\n`);
    closeSync(fd);
    fd = undefined;
    // Re-check maintenance lock after marker creation to close TOCTOU with restore.
    assertNotUnderMaintenance(dirInfo.resolved);
  } catch (err) {
    if (fd !== undefined) {
      try { closeSync(fd); } catch { /* ignore */ }
      fd = undefined;
    }
    // Clean up marker on ANY error, including openSync->fstatSync window (Astra R8 P1-6 / R11 #5).
    if (markerStat) {
      unlinkIfSameStat(markerPath, markerStat);
    } else if (createdMarker) {
      try {
        const cur = lstatOrNull(markerPath);
        if (cur && !cur.isSymbolicLink() && cur.isFile() && cur.size === 0n) {
          unlinkSync(markerPath);
        }
      } catch { /* ignore */ }
    }
    throw err;
  }
  return { path: markerPath, stat: markerStat };
}

function assertNoActiveConnMarkers(dataDir) {
  const entries = readdirSync(dataDir, { withFileTypes: true });
  for (const entry of entries) {
    if (!entry.name.startsWith(CONN_LOCK_PREFIX) || !entry.name.endsWith('.lock')) continue;
    const full = path.join(dataDir, entry.name);
    const st = lstatOrNull(full);
    if (!st || st.isSymbolicLink() || !st.isFile()) continue;
    // Parse PID atomically from filename first so a fresh openSync before writeSync is NEVER misclassified as dead (P1-1).
    const m = CONN_LOCK_RE.exec(entry.name);
    const namePid = m ? Number(m[1]) : null;
    const pid = (Number.isInteger(namePid) && namePid > 0) ? namePid : parseLockPid(full);
    if (!pid || isProcessAlive(pid)) {
      fail('E_DB_BUSY', 'Cannot restore database while active DB connections exist');
    }
    // Definitely dead PID (ESRCH) and caller holds exclusive maintenance lock: clean stale marker safely.
    unlinkIfSameStat(full, st);
  }
}

// OS-kernel serialized exclusive maintenance lock via SQLite BEGIN EXCLUSIVE on .vse_db_coord.sqlite + atomic .vse_db_maint.lock (Astra R6 P1-1).
export function withMaintenanceLock(dataDir, fn) {
  ensureLocalDirectory(dataDir);
  const dirInfo = assertSafeDirChain(dataDir);
  const coordPath = path.join(dirInfo.resolved, MAINT_COORD_DB);
  const coordStat = lstatOrNull(coordPath);
  if (coordStat) {
    gate(!coordStat.isSymbolicLink() && coordStat.isFile(), 'E_UNSAFE_PATH', 'Maintenance coordination DB must be regular file');
  }

  let coordDb;
  let txOpen = false;
  try {
    coordDb = new DatabaseSync(coordPath);
    coordDb.exec('PRAGMA busy_timeout = 0');
    coordDb.exec('PRAGMA journal_mode = DELETE');
    coordDb.exec('BEGIN EXCLUSIVE');
    txOpen = true;
    coordDb.exec('CREATE TABLE IF NOT EXISTS _maint_coord (id INTEGER PRIMARY KEY)');
  } catch (err) {
    if (txOpen && coordDb) {
      try { coordDb.exec('ROLLBACK'); } catch { /* ignore */ }
    }
    if (coordDb) {
      try { coordDb.close(); } catch { /* ignore */ }
    }
    if (isSqliteBusy(err)) {
      fail('E_DB_BUSY', 'Database maintenance lock is already held');
    }
    throw err;
  }

  const lockPath = path.join(dirInfo.resolved, MAINT_LOCK_NAME);
  let acquiredStat = null;
  try {
    // Holding OS-kernel BEGIN EXCLUSIVE serializes stale-lock inspection & reclamation with ZERO race window.
    const existingStat = lstatOrNull(lockPath);
    if (existingStat) {
      gate(!existingStat.isSymbolicLink() && existingStat.isFile(), 'E_UNSAFE_PATH');
      const pid = parseLockPid(lockPath);
      if (!pid || isProcessAlive(pid)) {
        fail('E_DB_BUSY', 'Database maintenance lock is already held');
      }
      unlinkIfSameStat(lockPath, existingStat);
    }

    const tmpName = `.vse_db_maint.tmp-${process.pid}-${randomBytes(6).toString('hex')}`;
    const tmpPath = path.join(dirInfo.resolved, tmpName);
    let fd;
    try {
      fd = openSync(tmpPath, 'wx', 0o600);
      writeSync(fd, `${process.pid}:${Date.now()}\n`);
      fsyncSync(fd);
      closeSync(fd);
      fd = undefined;
      linkSync(tmpPath, lockPath);
      acquiredStat = lstatOrNull(lockPath);
    } finally {
      if (fd !== undefined) {
        try { closeSync(fd); } catch { /* ignore */ }
      }
      try { rmSync(tmpPath, { force: true }); } catch { /* ignore */ }
    }

    return fn(dirInfo);
  } finally {
    unlinkIfSameStat(lockPath, acquiredStat);
    try { coordDb.exec('COMMIT'); } catch {
      try { coordDb.exec('ROLLBACK'); } catch { /* ignore */ }
    }
    try { coordDb.close(); } catch { /* ignore */ }
  }
}

function statSig(st) {
  return st ? `${st.dev}:${st.ino}:${st.size}:${st.mtimeNs}` : 'NONE';
}

// Zero-mutation read-only ownership probe BEFORE opening an existing DB writable (handles cleanly-closed WAL header, hot journal, 0-byte identity re-check, and concurrent short-lived close races, Astra R9/R11 #4 & Carbon R11 P1-1).
function probeExistingDbOwnershipReadOnly(resolved, busyTimeoutMs = 10000) {
  const journalPath = `${resolved}-journal`;
  const walPath = `${resolved}-wal`;
  const shmPath = `${resolved}-shm`;
  const maxAttempts = 12;
  const deadline = Date.now() + Math.min(Math.max(Number(busyTimeoutMs) || 10000, 500), 4000);

  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    const preStat = lstatOrNull(resolved);
    if (!preStat) return;
    gate(!preStat.isSymbolicLink() && preStat.isFile(), 'E_UNSAFE_PATH', 'SQLite DB path must be regular file');

    const jStat = lstatOrNull(journalPath);
    const wStat = lstatOrNull(walPath);
    const sStat = lstatOrNull(shmPath);
    if (jStat) gate(!jStat.isSymbolicLink() && jStat.isFile(), 'E_UNSAFE_PATH', 'SQLite journal must be regular file');
    if (wStat) gate(!wStat.isSymbolicLink() && wStat.isFile(), 'E_UNSAFE_PATH', 'SQLite WAL must be regular file');
    if (sStat) gate(!sStat.isSymbolicLink() && sStat.isFile(), 'E_UNSAFE_PATH', 'SQLite SHM must be regular file');

    const preMainSig = statSig(preStat);
    const preJSig = statSig(jStat);
    const preWSig = statSig(wStat);
    const preSSig = statSig(sStat);

    const diskChanged = () => (
      statSig(lstatOrNull(resolved)) !== preMainSig
      || statSig(lstatOrNull(journalPath)) !== preJSig
      || statSig(lstatOrNull(walPath)) !== preWSig
      || statSig(lstatOrNull(shmPath)) !== preSSig
    );

    let verified = false;
    if (preStat.size === 0n && !jStat && !wStat) {
      // Empty 0-byte file: skip SQLite open but STILL execute the uniform post-probe (dev, ino) check below (Astra R11 #4).
      verified = true;
    } else {
      const head20 = readFilePrefixSafe(resolved, 20);
      // Cleanly-closed WAL-mode DB without -shm still has format bytes 18/19 == 2; opening readOnly in writable dir would create -wal/-shm (Astra R11 #4).
      // When -shm already exists (active WAL), native readOnly SQLite uses -shm reader locks without writing/checkpointing and prevents STATUS_DELETE_PENDING races (Carbon R11 P1-1).
      const isWalHeader = head20.length >= 20 && (head20[18] === 2 || head20[19] === 2);
      const needsTempCopyProbe = Boolean(jStat) || (!sStat && (Boolean(wStat) || isWalHeader));

      if (!needsTempCopyProbe) {
        let roProbe;
        try {
          roProbe = new DatabaseSync(resolved, { readOnly: true });
          roProbe.exec('PRAGMA busy_timeout = 500');
          assertDbSchemaOwnershipOrEmpty(roProbe);
          verified = true;
        } catch (err) {
          if (attempt < maxAttempts && Date.now() < deadline && (isSqliteBusy(err) || diskChanged())) {
            sleepSync(Math.min(120, 15 * attempt));
            continue;
          }
          if (err instanceof VseRuntimeError) throw err;
          if (isSqliteBusy(err)) fail('E_DB_BUSY', 'Database busy during read-only ownership probe');
          fail('E_DB_CORRUPT', 'Existing database failed read-only ownership verification');
        } finally {
          if (roProbe) {
            try { roProbe.close(); } catch { /* ignore */ }
          }
        }
      } else {
        // Hot rollback journal, active/unindexed WAL, or cleanly-closed WAL header: probe an isolated temp copy so original DB & dir stay 100% untouched!
        const tmpHandle = createPrivateTempDir('vse-db-roprobe-');
        let tempProbe;
        let copyTransient = false;
        let changedDuringCopy = false;
        try {
          const tmpMain = path.join(tmpHandle.real, 'probe.sqlite');
          try {
            copyFileSync(resolved, tmpMain);
            if (jStat) copyFileSync(journalPath, `${tmpMain}-journal`);
            if (wStat) copyFileSync(walPath, `${tmpMain}-wal`);
          } catch (copyErr) {
            if (copyErr?.code === 'ENOENT' || copyErr?.code === 'EBUSY' || copyErr?.code === 'EPERM' || copyErr?.code === 'EACCES') {
              copyTransient = true;
            } else {
              throw copyErr;
            }
          }
          if (!copyTransient) {
            changedDuringCopy = diskChanged();
            tempProbe = new DatabaseSync(tmpMain, { readOnly: false });
            tempProbe.exec('PRAGMA busy_timeout = 500');
            assertDbSchemaOwnershipOrEmpty(tempProbe);
            verified = true;
          }
        } catch (err) {
          if (attempt < maxAttempts && Date.now() < deadline && (changedDuringCopy || diskChanged() || isSqliteBusy(err))) {
            copyTransient = true;
          } else {
            if (err instanceof VseRuntimeError) throw err;
            fail('E_DB_CORRUPT', 'Existing database with pending journal/WAL failed ownership verification');
          }
        } finally {
          if (tempProbe) {
            try { tempProbe.close(); } catch { /* ignore */ }
          }
          cleanupPrivateTempDir(tmpHandle);
        }
        if (copyTransient) {
          if (attempt < maxAttempts && Date.now() < deadline) {
            sleepSync(Math.min(120, 15 * attempt));
            continue;
          }
          fail('E_DB_BUSY', 'Database sidecars changed continuously during concurrent ownership probe');
        }
      }
    }

    if (verified) {
      // Uniform post-probe (dev, ino) file identity verification for ALL existing DB branches including 0-byte (Astra R9/R11 #4).
      const postStat = lstatOrNull(resolved);
      gate(
        postStat
          && !postStat.isSymbolicLink()
          && postStat.isFile()
          && postStat.dev === preStat.dev
          && postStat.ino === preStat.ino,
        'E_FILE_CHANGED',
        'Database file identity changed between read-only probe and writable open',
      );
      return;
    }
  }
  fail('E_DB_BUSY', 'Database ownership probe timed out under concurrent open/close activity');
}

export function openStateDb(dbPath, {
  readOnly = false,
  journalMode = 'WAL',
  busyTimeoutMs = 10000,
  skipMaintenanceCheck = false,
} = {}) {
  const resolved = path.resolve(dbPath);
  const parent = path.dirname(resolved);
  if (!readOnly) ensureLocalDirectory(parent);
  assertSafeDirChain(parent);

  let connMarker = null;
  if (!skipMaintenanceCheck) {
    for (let attempt = 0; attempt < 3; attempt++) {
      // Check maintenance lock FIRST before inspecting or touching any restore stash (P0-1 / Carbon R5-P1-1).
      assertNotUnderMaintenance(parent);
      if (listRestoreStashNames(parent).length > 0) {
        withMaintenanceLock(parent, (dirInfo) => {
          recoverPendingRestoreStashLocked(dirInfo, path.basename(resolved));
        });
      }
      connMarker = acquireConnSessionMarker(parent);
      // Re-verify NO new restore stash appeared between pre-check and marker creation; clean up marker if enumeration throws (Astra R7 P1-1 / R9).
      let postMarkerStashes;
      try {
        postMarkerStashes = listRestoreStashNames(parent);
      } catch (err) {
        unlinkIfSameStat(connMarker.path, connMarker.stat);
        connMarker = null;
        throw err;
      }
      if (postMarkerStashes.length === 0) break;
      unlinkIfSameStat(connMarker.path, connMarker.stat);
      connMarker = null;
      if (attempt === 2) {
        fail('E_DB_BUSY', 'Pending restore stash persisted across connection open retries');
      }
    }
  }

  let db;
  try {
    const maxOpenAttempts = 6;
    for (let openAttempt = 1; openAttempt <= maxOpenAttempts; openAttempt++) {
      try {
        verifySqlitePlainHeader(resolved);
        if (!readOnly) {
          // Strictly read-only / zero-mutation ownership probe BEFORE opening writable (prevents hot-journal replay or WAL creation/checkpoint on foreign DBs, Astra R9/R11 #4 & Carbon R11 P1-1).
          probeExistingDbOwnershipReadOnly(resolved, busyTimeoutMs);
        }
        db = new DatabaseSync(resolved, { readOnly });
        db.exec(`PRAGMA busy_timeout = ${Number(busyTimeoutMs) || 10000}`);
        db.exec('PRAGMA foreign_keys = ON');
        if (!readOnly) {
          assertDbSchemaOwnershipOrEmpty(db);
          const mode = journalMode === 'DELETE' ? 'DELETE' : 'WAL';
          const curMode = String(db.prepare('PRAGMA journal_mode').get()?.journal_mode ?? '').toLowerCase();
          if (curMode !== mode.toLowerCase()) {
            db.exec(`PRAGMA journal_mode = ${mode}`);
          }
          db.exec('PRAGMA synchronous = FULL');
          migrateSchema(db);
          // Verify connection did NOT fall back to readonly under Windows NTFS WAL -shm STATUS_DELETE_PENDING during concurrent db.close().
          // Note: BEGIN IMMEDIATE alone succeeds on a readonly SQLite handle; a 0-row DML forces OP_Transaction(write=1) check with zero bytes written.
          db.exec('BEGIN IMMEDIATE');
          db.exec('DELETE FROM schema_migrations WHERE 0');
          db.exec('ROLLBACK');
        }
        break;
      } catch (openErr) {
        if (db) {
          try { db.close(); } catch { /* ignore */ }
          db = undefined;
        }
        // Windows NTFS WAL -shm STATUS_DELETE_PENDING during concurrent short-lived db.close() surfaces as transient SQLITE_BUSY or SQLITE_READONLY (errcode 8); reopen cleanly (Carbon R11 P1-1).
        const isTransientWinWalOpen = !readOnly && (isSqliteBusy(openErr) || openErr?.errcode === 8);
        if (isTransientWinWalOpen && openAttempt < maxOpenAttempts) {
          sleepSync(Math.min(120, 20 * openAttempt));
          continue;
        }
        throw openErr;
      }
    }
  } catch (err) {
    if (db) {
      try { db.close(); } catch { /* ignore */ }
    }
    if (connMarker) {
      unlinkIfSameStat(connMarker.path, connMarker.stat);
    }
    throw err;
  }

  if (connMarker) {
    let released = false;
    const releaseMarker = () => {
      if (released) return;
      released = true;
      unlinkIfSameStat(connMarker.path, connMarker.stat);
    };
    const origClose = db.close.bind(db);
    db.close = () => {
      try {
        return origClose();
      } finally {
        process.removeListener('exit', releaseMarker);
        releaseMarker();
      }
    };
    process.once('exit', releaseMarker);
  }
  return db;
}

const MIGRATION_BASE_SQL = `
CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS snapshots (
  id TEXT PRIMARY KEY,
  source_system TEXT NOT NULL CHECK (source_system IN ('ibom', 'tdc', 'dual')),
  project TEXT NOT NULL,
  tdc_project TEXT,
  business_date TEXT NOT NULL,
  baseline_date TEXT,
  input_sha256 TEXT NOT NULL,
  baseline_sha256 TEXT,
  source_file_name TEXT NOT NULL,
  row_count INTEGER NOT NULL DEFAULT 0,
  summary_json TEXT NOT NULL,
  artifacts_json TEXT NOT NULL,
  output_dir TEXT NOT NULL,
  stage_dir TEXT NOT NULL DEFAULT '',
  idempotency_key TEXT UNIQUE,
  request_fingerprint TEXT NOT NULL DEFAULT '',
  allow_degraded INTEGER NOT NULL DEFAULT 0 CHECK (allow_degraded IN (0, 1)),
  degraded INTEGER NOT NULL DEFAULT 0 CHECK (degraded IN (0, 1)),
  lease_name TEXT NOT NULL DEFAULT '',
  lease_owner TEXT NOT NULL DEFAULT '',
  lease_fence INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'published' CHECK (status IN ('publishing', 'published', 'failed', 'superseded')),
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snapshots_source_proj_date
  ON snapshots(source_system, project, business_date DESC, created_at DESC);

CREATE TABLE IF NOT EXISTS sync_leases (
  name TEXT PRIMARY KEY,
  owner TEXT NOT NULL,
  fence INTEGER NOT NULL,
  acquired_at TEXT NOT NULL,
  expires_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS published_jobs (
  idempotency_key TEXT PRIMARY KEY,
  request_fingerprint TEXT NOT NULL DEFAULT '',
  lease_name TEXT NOT NULL,
  fence INTEGER NOT NULL,
  snapshot_id TEXT,
  result_json TEXT NOT NULL,
  published_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_breakers (
  site TEXT PRIMARY KEY,
  state TEXT NOT NULL CHECK (state IN ('ok', 'needs_reauth')),
  reason_code TEXT NOT NULL DEFAULT '',
  http_status INTEGER,
  latched_at TEXT,
  last_probe_at TEXT NOT NULL,
  probe_count INTEGER NOT NULL DEFAULT 0,
  password_submissions INTEGER NOT NULL DEFAULT 0 CHECK (password_submissions = 0),
  last_valid_snapshot_id TEXT
);

CREATE TABLE IF NOT EXISTS config_revisions (
  dataset TEXT NOT NULL,
  revision INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  row_count INTEGER NOT NULL,
  payload_json TEXT NOT NULL,
  diff_json TEXT NOT NULL,
  actor TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  PRIMARY KEY (dataset, revision)
);

CREATE TABLE IF NOT EXISTS roster_entries (
  name TEXT PRIMARY KEY,
  department TEXT NOT NULL,
  team TEXT NOT NULL DEFAULT '',
  responsibility TEXT NOT NULL DEFAULT '',
  updated_revision INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS collab_drafts (
  draft_id TEXT PRIMARY KEY,
  channel TEXT NOT NULL CHECK (channel IN ('mail', 'feishu')),
  snapshot_id TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('draft_pending_confirm', 'confirmed_ready', 'cancelled')),
  recipient_summary TEXT NOT NULL DEFAULT '',
  payload_json TEXT NOT NULL,
  confirmation_digest TEXT NOT NULL,
  created_at TEXT NOT NULL,
  confirmed_at TEXT,
  confirmed_by TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL,
  action TEXT NOT NULL,
  actor TEXT NOT NULL,
  target TEXT NOT NULL,
  status TEXT NOT NULL,
  code TEXT NOT NULL DEFAULT '',
  detail_json TEXT NOT NULL DEFAULT '{}'
);
`;

export function withImmediateTx(db, fn, { maxAttempts = 25, baseDelayMs = 15 } = {}) {
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    let begun = false;
    try {
      db.exec('BEGIN IMMEDIATE');
      begun = true;
      const value = fn(db);
      db.exec('COMMIT');
      return value;
    } catch (err) {
      if (begun) {
        try { db.exec('ROLLBACK'); } catch { /* ignore */ }
      }
      if (isSqliteBusy(err) && attempt < maxAttempts) {
        sleepSync(Math.min(250, baseDelayMs * attempt));
        continue;
      }
      throw err;
    }
  }
  fail('E_SQLITE_BUSY', 'SQLite write transaction timed out');
}

export function withReadSnapshotTx(db, fn) {
  let begun = false;
  try {
    db.exec('BEGIN DEFERRED');
    begun = true;
    const val = fn(db);
    db.exec('COMMIT');
    return val;
  } catch (err) {
    if (begun) {
      try { db.exec('ROLLBACK'); } catch { /* ignore */ }
    }
    throw err;
  }
}

function ensureColumn(db, table, col, ddl) {
  const cols = new Set(db.prepare(`PRAGMA table_info(${table})`).all().map((r) => r.name));
  if (!cols.has(col)) {
    db.exec(`ALTER TABLE ${table} ADD COLUMN ${ddl}`);
  }
}

function assertDbSchemaOwnershipOrEmpty(db) {
  // Inspect ALL non-internal SQLite objects (tables, views, triggers, indexes) AND full VSE table/column structure (Astra R6 P1-2 / R8 P1-4, P1-5 / R9 P1-1).
  const existingUv = Number(db.prepare('PRAGMA user_version').get()?.user_version ?? 0);
  const existingObjects = db
    .prepare("SELECT type, name FROM sqlite_master WHERE substr(name, 1, 7) != 'sqlite_'")
    .all();

  if (existingObjects.length === 0) {
    gate(
      Number.isInteger(existingUv) && existingUv === 0,
      'E_DB_CORRUPT',
      `Empty database has unexpected non-zero user_version: ${existingUv}`,
    );
    return;
  }

  validateSchemaStructure(db, { allowPriorVersion: true });
}

export function migrateSchema(db) {
  // Fast read-only path when DB is already cleanly at current SCHEMA_VERSION (avoids redundant write tx on every short-lived open, Carbon R11 P1-1).
  const existingUv = Number(db.prepare('PRAGMA user_version').get()?.user_version ?? 0);
  if (existingUv === SCHEMA_VERSION) {
    validateSchemaStructure(db, { allowPriorVersion: false });
    return;
  }
  withImmediateTx(db, () => {
    assertDbSchemaOwnershipOrEmpty(db);

    db.exec(MIGRATION_BASE_SQL);
    ensureColumn(db, 'snapshots', 'stage_dir', "stage_dir TEXT NOT NULL DEFAULT ''");
    ensureColumn(db, 'snapshots', 'request_fingerprint', "request_fingerprint TEXT NOT NULL DEFAULT ''");
    ensureColumn(db, 'snapshots', 'allow_degraded', 'allow_degraded INTEGER NOT NULL DEFAULT 0');
    ensureColumn(db, 'snapshots', 'degraded', 'degraded INTEGER NOT NULL DEFAULT 0');
    ensureColumn(db, 'snapshots', 'lease_name', "lease_name TEXT NOT NULL DEFAULT ''");
    ensureColumn(db, 'snapshots', 'lease_owner', "lease_owner TEXT NOT NULL DEFAULT ''");
    ensureColumn(db, 'snapshots', 'lease_fence', 'lease_fence INTEGER NOT NULL DEFAULT 0');
    ensureColumn(db, 'published_jobs', 'request_fingerprint', "request_fingerprint TEXT NOT NULL DEFAULT ''");
    ensureColumn(db, 'collab_drafts', 'confirmed_by', "confirmed_by TEXT NOT NULL DEFAULT ''");
    const row = db.prepare('SELECT MAX(version) AS v FROM schema_migrations').get();
    const current = Number(row?.v ?? 0);
    if (current < SCHEMA_VERSION) {
      db.prepare('INSERT OR IGNORE INTO schema_migrations(version, applied_at) VALUES (?, ?)')
        .run(SCHEMA_VERSION, new Date().toISOString());
    }
    db.exec(`PRAGMA user_version = ${SCHEMA_VERSION}`);
  });
}

// Redact ALL text columns and detail JSON in audit_log (P1-9).
export function appendAudit(db, { action, actor = 'system', target = '', status = 'ok', code = '', detail = {} }) {
  const safeAction = redactSensitiveText(action ?? 'unknown').slice(0, 128);
  const safeActor = redactSensitiveText(actor ?? 'system').slice(0, 128);
  const safeTarget = redactSensitiveText(target ?? '').slice(0, 256);
  const safeStatus = redactSensitiveText(status ?? 'ok').slice(0, 32);
  const safeCode = redactSensitiveText(code ?? '').slice(0, 64);
  const safeDetail = JSON.stringify(sanitizeForJson(detail ?? {}));
  db.prepare(
    `INSERT INTO audit_log(ts, action, actor, target, status, code, detail_json)
     VALUES (?, ?, ?, ?, ?, ?, ?)`,
  ).run(new Date().toISOString(), safeAction, safeActor, safeTarget, safeStatus, safeCode, safeDetail);
}

// Persist rejection audit independently outside rolled-back transaction (P1-8).
export function appendAuditBestEffort(db, entry) {
  try {
    withImmediateTx(db, () => appendAudit(db, entry));
  } catch {
    /* audit failure must not mask primary security error */
  }
}

export function makeUniqueLeaseOwner(prefix = 'worker') {
  return `${prefix}-${process.pid}-${randomUUID().slice(0, 8)}`;
}

// Acquire lease with persistent monotonic fence, in-tx clock, and no same-owner hijacking (P1-2).
export function acquireLease(db, { name, owner = makeUniqueLeaseOwner(), ttlMs = 120_000, nowMs = null }) {
  gate(typeof name === 'string' && name.length > 0, 'E_LEASE_INVALID');
  gate(typeof owner === 'string' && owner.length > 0, 'E_LEASE_INVALID');
  return withImmediateTx(db, () => {
    const clock = nowMs === null || nowMs === undefined ? Date.now() : Number(nowMs);
    const existing = db.prepare('SELECT owner, fence, expires_at FROM sync_leases WHERE name = ?').get(name);
    if (existing && Number(existing.expires_at) > clock) {
      fail('E_LEASE_BUSY', `Lease ${name} is already held until expiry`);
    }
    const fence = existing ? Number(existing.fence) + 1 : 1;
    const expiresAt = clock + ttlMs;
    const acquiredAt = new Date(clock).toISOString();
    if (existing) {
      db.prepare('UPDATE sync_leases SET owner = ?, fence = ?, acquired_at = ?, expires_at = ? WHERE name = ?')
        .run(owner, fence, acquiredAt, expiresAt, name);
    } else {
      db.prepare('INSERT INTO sync_leases(name, owner, fence, acquired_at, expires_at) VALUES (?, ?, ?, ?, ?)')
        .run(name, owner, fence, acquiredAt, expiresAt);
    }
    return { name, owner, fence, expiresAt, acquiredAt };
  });
}

export function assertLeaseHeldInTx(db, lease, nowMs = null) {
  const clock = nowMs === null || nowMs === undefined ? Date.now() : Number(nowMs);
  const row = db.prepare('SELECT owner, fence, expires_at FROM sync_leases WHERE name = ?').get(lease.name);
  gate(
    row && row.owner === lease.owner && Number(row.fence) === Number(lease.fence) && Number(row.expires_at) > clock,
    'E_STALE_LEASE',
    'Lease lost or fenced out by newer owner',
  );
}

// Release lease WITHOUT deleting row so fence remains strictly monotonic across restarts/reuses (P1-2).
export function releaseLease(db, lease) {
  return withImmediateTx(db, () => {
    const res = db.prepare('UPDATE sync_leases SET expires_at = 0 WHERE name = ? AND owner = ? AND fence = ?')
      .run(lease.name, lease.owner, lease.fence);
    return Number(res.changes ?? 0) > 0;
  });
}

export function publishIdempotent(db, {
  lease,
  idempotencyKey,
  requestFingerprint = '',
  snapshotId = null,
  resultObj = {},
  writeWork = null,
  nowMs = null,
}) {
  gate(typeof idempotencyKey === 'string' && idempotencyKey.length > 0, 'E_IDEMPOTENCY_KEY_REQUIRED');
  return withImmediateTx(db, () => {
    const clock = nowMs === null || nowMs === undefined ? Date.now() : Number(nowMs);
    assertLeaseHeldInTx(db, lease, clock);
    const replay = db.prepare(
      'SELECT snapshot_id, request_fingerprint, result_json, published_at FROM published_jobs WHERE idempotency_key = ?',
    ).get(idempotencyKey);
    if (replay) {
      if (requestFingerprint) {
        if (!replay.request_fingerprint || replay.request_fingerprint !== requestFingerprint) {
          fail('E_IDEMPOTENCY_CONFLICT', 'Idempotency key reused with mismatched or missing request fingerprint');
        }
      }
      return {
        replay: true,
        snapshotId: replay.snapshot_id,
        result: JSON.parse(replay.result_json),
        publishedAt: replay.published_at,
      };
    }
    let finalSnapshotId = snapshotId;
    let finalResult = resultObj;
    if (typeof writeWork === 'function') {
      const produced = writeWork(db);
      if (produced && typeof produced === 'object') {
        if (produced.snapshotId !== undefined) finalSnapshotId = produced.snapshotId;
        if (produced.result !== undefined) finalResult = produced.result;
      }
    }
    const publishedAt = new Date(clock).toISOString();
    db.prepare(
      `INSERT INTO published_jobs(
         idempotency_key, request_fingerprint, lease_name, fence, snapshot_id, result_json, published_at
       ) VALUES (?, ?, ?, ?, ?, ?, ?)`,
    ).run(
      idempotencyKey,
      String(requestFingerprint || ''),
      lease.name,
      lease.fence,
      finalSnapshotId,
      JSON.stringify(sanitizeForJson(finalResult)),
      publishedAt,
    );
    return { replay: false, snapshotId: finalSnapshotId, result: finalResult, publishedAt };
  });
}

// Scoped two-phase publication recovery: ONLY claims interrupted rows for THIS lease's (source_system, project)
// or rows whose persisted lease is provably expired/superseded, preventing cross-project deletion (P1-1 / R4-P1-1).
export function reconcilePendingPublications(db, outputsParentDir, {
  sourceSystem = null,
  project = null,
  lease = null,
} = {}) {
  const claimed = withImmediateTx(db, () => {
    const clock = Date.now();
    if (lease) {
      assertLeaseHeldInTx(db, lease, clock);
    }
    const rows = sourceSystem && project
      ? db.prepare(
        `SELECT id, stage_dir, output_dir, lease_name, lease_owner, lease_fence
         FROM snapshots
         WHERE status = 'publishing' AND source_system = ? AND project = ?`,
      ).all(sourceSystem, project)
      : db.prepare(
        `SELECT id, stage_dir, output_dir, lease_name, lease_owner, lease_fence
         FROM snapshots
         WHERE status = 'publishing'`,
      ).all();

    const toClean = [];
    for (const row of rows) {
      let stale = false;
      if (lease && row.lease_name && row.lease_name === lease.name) {
        // Same lease scope held exclusively by caller; any prior fence is provably dead.
        stale = Number(row.lease_fence) < Number(lease.fence);
      } else if (!row.lease_name) {
        // Legacy/unleased orphan row inside caller's exclusively held (source_system, project) scope.
        stale = Boolean(sourceSystem && project);
      } else {
        const lrow = db.prepare('SELECT owner, fence, expires_at FROM sync_leases WHERE name = ?').get(row.lease_name);
        stale = !lrow
          || Number(lrow.expires_at) <= clock
          || Number(lrow.fence) > Number(row.lease_fence)
          || lrow.owner !== row.lease_owner;
      }
      if (!stale) continue;
      const upd = db.prepare(
        "UPDATE snapshots SET status = 'failed', idempotency_key = NULL WHERE id = ? AND status = 'publishing'",
      ).run(row.id);
      if (Number(upd.changes ?? 0) !== 1) continue;
      const outputReferencedByPublished = row.output_dir
        ? Boolean(db.prepare("SELECT 1 FROM snapshots WHERE status = 'published' AND output_dir = ? LIMIT 1").get(row.output_dir))
        : true;
      appendAudit(db, {
        action: 'snapshot.reconcile_failed',
        actor: lease?.owner || 'recovery',
        target: row.id,
        status: 'ok',
        detail: { stageDir: row.stage_dir },
      });
      toClean.push({
        id: row.id,
        stageDir: row.stage_dir,
        outputDir: outputReferencedByPublished ? '' : row.output_dir,
      });
    }
    return toClean;
  });

  if (claimed.length === 0) return { cleaned: 0 };
  let parentInfo = null;
  if (outputsParentDir && lstatOrNull(outputsParentDir)) {
    try { parentInfo = assertSafeDirChain(outputsParentDir); } catch { parentInfo = null; }
  }
  if (parentInfo) {
    for (const item of claimed) {
      if (item.stageDir && item.stageDir.startsWith('.stage-')) {
        // Strictly require verified snapshot ownership marker for BOTH stage_dir and output_dir (Astra R6 P0-2).
        try {
          cleanupOwnedSnapshotDirSafe(parentInfo, item.stageDir, item.id);
        } catch { /* best effort */ }
      }
      if (item.outputDir) {
        const outBase = path.basename(item.outputDir);
        if (path.resolve(path.dirname(item.outputDir)) === path.resolve(parentInfo.resolved)) {
          try {
            cleanupOwnedSnapshotDirSafe(parentInfo, outBase, item.id);
          } catch { /* best effort */ }
        }
      }
    }
  }
  return { cleaned: claimed.length };
}

function validateSchemaStructure(db, { allowPriorVersion = false } = {}) {
  const tables = new Set(
    db.prepare("SELECT name FROM sqlite_master WHERE type = 'table'").all().map((r) => r.name),
  );
  for (const tbl of Object.keys(EXPECTED_SCHEMA_COLUMNS)) {
    gate(tables.has(tbl), 'E_DB_CORRUPT', `Missing required table: ${tbl}`);
  }
  const versionRow = db.prepare('SELECT MAX(version) AS v FROM schema_migrations').get();
  const migVer = Number(versionRow?.v ?? 0);
  const uv = Number(db.prepare('PRAGMA user_version').get()?.user_version ?? 0);
  gate(
    Number.isInteger(migVer) && migVer >= 1 && migVer <= SCHEMA_VERSION,
    'E_DB_CORRUPT',
    `Unsupported schema_migrations version: ${migVer}`,
  );
  gate(
    Number.isInteger(uv) && uv === migVer,
    'E_DB_CORRUPT',
    `Inconsistent SQLite user_version (${uv}) vs schema_migrations (${migVer})`,
  );
  if (!allowPriorVersion) {
    gate(migVer === SCHEMA_VERSION && uv === SCHEMA_VERSION, 'E_DB_CORRUPT', `Expected schema v${SCHEMA_VERSION}, got v${migVer}`);
  }
  // Verify full v3 columns when at SCHEMA_VERSION, or full V1 base columns across all 9 VSE tables for historical versions (Astra R9 P1-1).
  const reqMap = (!allowPriorVersion || migVer === SCHEMA_VERSION) ? EXPECTED_SCHEMA_COLUMNS : BASE_V1_SCHEMA_COLUMNS;
  for (const [tbl, reqCols] of Object.entries(reqMap)) {
    const actualCols = new Set(db.prepare(`PRAGMA table_info(${tbl})`).all().map((r) => r.name));
    for (const col of reqCols) {
      gate(actualCols.has(col), 'E_DB_CORRUPT', `Missing required column ${tbl}.${col}`);
    }
  }
  return migVer;
}

export function checkDbIntegrity(db, dbPath) {
  const header = verifySqlitePlainHeader(dbPath);
  const integrityRow = db.prepare('PRAGMA integrity_check').get();
  const integrity = String(integrityRow?.integrity_check ?? '');
  const journalRow = db.prepare('PRAGMA journal_mode').get();
  const versionRow = db.prepare('SELECT MAX(version) AS v FROM schema_migrations').get();
  validateSchemaStructure(db);
  return {
    ok: integrity === 'ok' && header.plain,
    integrity,
    journalMode: String(journalRow?.journal_mode ?? '').toUpperCase(),
    schemaVersion: Number(versionRow?.v ?? 0),
    header,
  };
}

// P0-1: Consistent single-file snapshot backup via SQLite VACUUM INTO + full integrity & schema verification.
export function createPlainDbBackup(db, dbPath, backupDir, label = 'manual') {
  ensureLocalDirectory(backupDir);
  const tmpHandle = createPrivateTempDir('vse-db-bk-');
  try {
    const snapPath = path.join(tmpHandle.real, 'snapshot.sqlite');
    const escapedPath = snapPath.replace(/'/g, "''");
    db.exec(`VACUUM INTO '${escapedPath}'`);

    const head = readFilePrefixSafe(snapPath, 16);
    assertPlainBytes(head, SQLITE_HEADER, 'E_DB_CORRUPT');
    let verifyConn;
    try {
      verifyConn = new DatabaseSync(snapPath, { readOnly: true });
      const integ = verifyConn.prepare('PRAGMA integrity_check').get();
      gate(String(integ?.integrity_check ?? '') === 'ok', 'E_DB_CORRUPT', 'Backup snapshot failed integrity_check');
      validateSchemaStructure(verifyConn);
    } catch (err) {
      if (err instanceof VseRuntimeError) throw err;
      fail('E_DB_CORRUPT', 'Backup snapshot verification failed');
    } finally {
      if (verifyConn) {
        try { verifyConn.close(); } catch { /* ignore */ }
      }
    }

    const stamp = new Date().toISOString().replace(/[:.]/g, '-');
    const safeLabel = String(label || 'manual').replace(/[^A-Za-z0-9_-]/g, '').slice(0, 24) || 'manual';
    const fileName = `vse_state_${safeLabel}_${stamp}.sqlite`;
    const rec = safeCopyPlainFile(snapPath, backupDir, fileName, { overwrite: false });
    const verifyHead = readFilePrefixSafe(rec.path, 16);
    assertPlainBytes(verifyHead, SQLITE_HEADER, 'E_DB_CORRUPT');
    return rec;
  } finally {
    cleanupPrivateTempDir(tmpHandle);
  }
}

// P0-1, P1-2, P1-3 & Astra R6: Standalone single-file source stability verification + persistent state-machine restore.
export function restorePlainDbBackup(backupFile, targetDbPath) {
  const resolvedBackup = path.resolve(backupFile);
  const assertBackupStandalone = () => {
    for (const suffix of ['-wal', '-shm', '-journal']) {
      gate(
        !lstatOrNull(`${resolvedBackup}${suffix}`),
        'E_DB_CORRUPT',
        `Backup source must be standalone single-file snapshot (unexpected ${suffix} sidecar)`,
      );
    }
  };
  assertBackupStandalone();
  const backupStatBefore = lstatOrNull(resolvedBackup);
  gate(backupStatBefore && !backupStatBefore.isSymbolicLink() && backupStatBefore.isFile(), 'E_UNSAFE_PATH', 'Backup must be regular file');
  const head = readFilePrefixSafe(resolvedBackup, 16);
  assertPlainBytes(head, SQLITE_HEADER, 'E_DB_CORRUPT');

  const tmpHandle = createPrivateTempDir('vse-db-restore-');
  try {
    // Copy candidate once into private temp dir, then RE-VERIFY no WAL/SHM/journal appeared & source stat stayed identical (Astra R6 P1-3).
    const candRec = safeCopyPlainFile(resolvedBackup, tmpHandle.real, 'candidate.sqlite', { overwrite: false });
    assertBackupStandalone();
    const backupStatAfter = lstatOrNull(resolvedBackup);
    gate(
      backupStatAfter
        && !backupStatAfter.isSymbolicLink()
        && backupStatAfter.isFile()
        && backupStatAfter.dev === backupStatBefore.dev
        && backupStatAfter.ino === backupStatBefore.ino
        && backupStatAfter.size === backupStatBefore.size
        && backupStatAfter.mtimeNs === backupStatBefore.mtimeNs,
      'E_FILE_CHANGED',
      'Backup source changed during snapshot copy',
    );
    const candPath = candRec.path;
    let check;
    let migVer;
    try {
      check = new DatabaseSync(candPath, { readOnly: true });
      const row = check.prepare('PRAGMA integrity_check').get();
      gate(String(row?.integrity_check ?? '') === 'ok', 'E_DB_CORRUPT', 'Backup failed integrity_check');
      migVer = validateSchemaStructure(check, { allowPriorVersion: true });
    } catch (err) {
      if (err instanceof VseRuntimeError) throw err;
      fail('E_DB_CORRUPT', 'Backup SQLite is unreadable or corrupt');
    } finally {
      if (check) {
        try { check.close(); } catch { /* ignore */ }
      }
    }

    if (migVer < SCHEMA_VERSION) {
      let upg;
      try {
        upg = openStateDb(candPath, { readOnly: false, journalMode: 'DELETE', skipMaintenanceCheck: true });
        const row = upg.prepare('PRAGMA integrity_check').get();
        gate(String(row?.integrity_check ?? '') === 'ok', 'E_DB_CORRUPT', 'Migrated backup failed integrity_check');
        validateSchemaStructure(upg, { allowPriorVersion: false });
      } catch (err) {
        if (err instanceof VseRuntimeError) throw err;
        fail('E_DB_CORRUPT', 'Backup migration to current schema failed');
      } finally {
        if (upg) {
          try { upg.close(); } catch { /* ignore */ }
        }
      }
      for (const suffix of ['-wal', '-shm', '-journal']) {
        gate(!lstatOrNull(`${candPath}${suffix}`), 'E_DB_CORRUPT', 'Unexpected sidecar left on migrated candidate');
      }
    } else {
      // Strict v3 column check on v3 backup.
      let strictConn;
      try {
        strictConn = new DatabaseSync(candPath, { readOnly: true });
        validateSchemaStructure(strictConn, { allowPriorVersion: false });
      } catch (err) {
        if (err instanceof VseRuntimeError) throw err;
        fail('E_DB_CORRUPT', 'Backup schema structure is incomplete');
      } finally {
        if (strictConn) {
          try { strictConn.close(); } catch { /* ignore */ }
        }
      }
    }
    const verifiedCandidateSha = sha256(readFileSync(candPath));

    const resolvedTarget = path.resolve(targetDbPath);
    const targetDir = path.dirname(resolvedTarget);
    const targetName = path.basename(resolvedTarget);
    ensureLocalDirectory(targetDir);

    return withMaintenanceLock(targetDir, (dirInfo) => {
      // First clean/recover any prior interrupted restore stash while holding exclusive maintenance lock.
      if (listRestoreStashNames(dirInfo.resolved).length > 0) {
        recoverPendingRestoreStashLocked(dirInfo, targetName);
      }

      // Step 1: Reject restore if any managed DB connection (reader OR writer) is still open.
      assertNoActiveConnMarkers(dirInfo.resolved);

      // Validate target family entries via lstat (refuse symlinks/non-files, allow corrupt/DLP target for disaster recovery).
      const familyNames = [targetName, `${targetName}-wal`, `${targetName}-shm`, `${targetName}-journal`];
      for (const name of familyNames) {
        const st = lstatOrNull(path.join(dirInfo.resolved, name));
        if (!st) continue;
        gate(!st.isSymbolicLink() && st.isFile(), 'E_UNSAFE_PATH', `Target entry must be regular file: ${name}`);
      }

      // If existing target main DB looks like a valid plain SQLite file, also probe BEGIN EXCLUSIVE for external clients.
      const mainTargetStat = lstatOrNull(resolvedTarget);
      if (mainTargetStat) {
        let targetIsPlainSqlite = false;
        try {
          const targetHead = readFilePrefixSafe(resolvedTarget, 16);
          targetIsPlainSqlite = targetHead.length === 16 && targetHead.equals(SQLITE_HEADER);
        } catch {
          targetIsPlainSqlite = false;
        }
        if (targetIsPlainSqlite) {
          let probe;
          try {
            probe = new DatabaseSync(resolvedTarget);
            probe.exec('PRAGMA busy_timeout = 150');
            probe.exec('BEGIN EXCLUSIVE');
            probe.exec('COMMIT');
            probe.close();
            probe = undefined;
          } catch (err) {
            if (probe) {
              try { probe.exec('ROLLBACK'); } catch { /* ignore */ }
              try { probe.close(); } catch { /* ignore */ }
            }
            if (isSqliteBusy(err)) {
              fail('E_DB_BUSY', 'Cannot restore database while active connections exist');
            }
            // Corrupt SQLite target is allowed to proceed to disaster-recovery replacement.
          }
        }
      }

      // Step 2: Refuse orphan sidecars without main DB BEFORE staging (Astra R9 P0-2), then move existing target files into rollback stash.
      const prevDirName = `${RESTORE_PREV_PREFIX}${process.pid}-${randomBytes(4).toString('hex')}`;
      const prevDirPath = path.join(dirInfo.resolved, prevDirName);
      const hadOriginalMain = Boolean(lstatOrNull(resolvedTarget));
      if (!hadOriginalMain) {
        const orphanSidecars = familyNames.slice(1).filter((n) => Boolean(lstatOrNull(path.join(dirInfo.resolved, n))));
        gate(
          orphanSidecars.length === 0,
          'E_DB_CORRUPT',
          `Refusing restore over target missing main DB while orphan sidecars exist: ${orphanSidecars.join(', ')}`,
        );
      }
      const movedBackups = [];
      let prevDirCreated = false;
      let statePersisted = false;
      let installStarted = false;
      let committed = false;
      let installedRec = null;

      try {
        mkdirSync(prevDirPath, { mode: 0o700 });
        prevDirCreated = true;
        writeRestoreStateAtomic(prevDirPath, {
          phase: 'staging',
          installStarted: false,
          hadOriginalMain,
          candidateCleaned: false,
          pid: process.pid,
          targetName,
          movedFiles: [],
        });
        statePersisted = true;

        for (const name of familyNames) {
          const cur = path.join(dirInfo.resolved, name);
          if (!lstatOrNull(cur)) continue;
          try {
            renameSync(cur, path.join(prevDirPath, name));
            movedBackups.push(name);
            writeRestoreStateAtomic(prevDirPath, {
              phase: 'staging',
              installStarted: false,
              hadOriginalMain,
              candidateCleaned: false,
              pid: process.pid,
              targetName,
              movedFiles: [...movedBackups],
            });
          } catch (err) {
            if (err?.code === 'EBUSY' || err?.code === 'EPERM' || err?.code === 'EACCES') {
              fail('E_DB_BUSY', `Active file handle prevented moving ${name}; original DB preserved`);
            }
            throw err;
          }
        }

        // Step 3: Persist 'installing' BEFORE writing candidate; install THE EXACT VERIFIED single-file candidate & verify restored DB opens cleanly.
        writeRestoreStateAtomic(prevDirPath, {
          phase: 'installing',
          installStarted: true,
          hadOriginalMain,
          candidateCleaned: false,
          pid: process.pid,
          targetName,
          movedFiles: [...movedBackups],
        });
        installStarted = true;
        installedRec = safeCopyPlainFile(candPath, dirInfo.resolved, targetName, { overwrite: false });
        gate(installedRec.sha256 === verifiedCandidateSha, 'E_DB_CORRUPT', 'Installed DB digest diverged from verified candidate');

        let postConn;
        try {
          postConn = openStateDb(resolvedTarget, { readOnly: true, skipMaintenanceCheck: true });
          const postInteg = postConn.prepare('PRAGMA integrity_check').get();
          gate(String(postInteg?.integrity_check ?? '') === 'ok', 'E_DB_CORRUPT');
          validateSchemaStructure(postConn, { allowPriorVersion: false });
        } finally {
          if (postConn) {
            try { postConn.close(); } catch { /* ignore */ }
          }
        }

        // COMMIT POINT: New generation is verified authoritative; mark committed BEFORE stash cleanup (P0-1).
        writeRestoreStateAtomic(prevDirPath, {
          phase: 'committed',
          installStarted: true,
          hadOriginalMain,
          pid: process.pid,
          targetName,
          movedFiles: [...movedBackups],
        });
        committed = true;
      } catch (err) {
        if (!committed && prevDirCreated) {
          if (!statePersisted) {
            // Failed before first state write (zero files moved, zero candidate written): remove empty init dir cleanly.
            try { safeRemoveEmptyStash(prevDirPath, familyNames); } catch { /* preserve primary error */ }
          } else {
            // Persist rolling_back intent FIRST; if persistence fails, STOP without moving any file so prior state stays intact (Astra R8 P0-1).
            const rollbackState = {
              phase: 'rolling_back',
              installStarted,
              hadOriginalMain,
              candidateCleaned: false,
              pid: process.pid,
              targetName,
              movedFiles: [...movedBackups],
            };
            let rollbackPersisted = false;
            try {
              writeRestoreStateAtomic(prevDirPath, rollbackState);
              rollbackPersisted = true;
            } catch { /* preserve primary error; keep stash intact in prior phase */ }
            if (rollbackPersisted) {
              // Reuse the EXACT same strict rollback & stash-cleanup routine as startup recovery (Astra R8 P0-1 / P1-3 / Carbon R8 P1-3).
              try {
                executeRollingBackLocked(dirInfo, prevDirPath, targetName, rollbackState);
              } catch { /* preserve primary error; incomplete stash stays for next recovery */ }
            }
          }
        }
        throw err;
      }

      // Step 4: Post-commit old-stash cleanup OUTSIDE rollback catch — non-recursive known-file removal; failure NEVER rolls back verified new DB (P0-1 / Astra R9).
      try {
        removeKnownRestoreStashDir(prevDirPath, familyNames, { allowCommittedFamily: true });
      } catch {
        /* committed stash remains marked phase='committed' and will be safely removed on next open */
      }
      return installedRec;
    });
  } finally {
    cleanupPrivateTempDir(tmpHandle);
  }
}
