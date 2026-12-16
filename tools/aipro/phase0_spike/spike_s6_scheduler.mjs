import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import {
  MARKERS, assertClean, cleanStderr, gate, openDb, redact, rejection, runSpike,
  safeLeaf, serveWorker, transaction, withWorkers,
} from './common.mjs';

const SELF = import.meta.url;
const ROUNDS = 100;
const LEASE = 'phase0-sync';
const WINDOWS_CMD = [
  'schtasks.exe /Query',
  "$task = 'VSE-Phase0-' + [Guid]::NewGuid().ToString('N').Substring(0,8)",
  "$spike = (Resolve-Path -LiteralPath tools/aipro/phase0_spike/run_phase0_spike.ps1).Path",
  "$out = Join-Path $env:LOCALAPPDATA 'VSE-Phase0-Evidence'",
  "$argsText = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"{0}\" -SyntheticOnly -Only S6 -OutputDir \"{1}\"' -f $spike, $out",
  '$action = New-ScheduledTaskAction -Execute (Get-Command powershell.exe).Source -Argument $argsText',
  '$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(3)',
  '$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited',
  'Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Principal $principal -ErrorAction Stop',
  'schtasks.exe /Query /TN $task /FO LIST',
  '# schtasks.exe /Run /TN $task',
  '# schtasks.exe /Delete /TN $task /F',
];
const TRIGGER = {
  stage: 'script',
  executable: 'powershell.exe',
  arguments: [
    '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
    '<absolute-path-to-run_phase0_spike.ps1>', '-SyntheticOnly', '-Only', 'S6',
    '-OutputDir', '<absolute-path-to-phase0-evidence>',
  ],
  verification: 'Record host model sessions = 0 and model usage = 0.',
};

function snapshot(db) {
  return transaction(db, false, () => ({
    rows: db.prepare('SELECT revision FROM current_snapshot ORDER BY part').all().map((row) => row.revision),
    publications: db.prepare('SELECT count(*) AS n FROM published').get().n,
  }));
}

function tryLease(db, { key, actor, now }) {
  return transaction(db, true, () => {
    if (db.prepare('SELECT 1 FROM published WHERE idempotency_key=?').get(key)) return { replay: true };
    const result = db.prepare([
      'INSERT INTO sync_leases VALUES (?,?,?,?)',
      'ON CONFLICT(name) DO UPDATE SET fence=excluded.fence, owner=excluded.owner,',
      'expires_at=excluded.expires_at WHERE sync_leases.expires_at <= ?',
    ].join(' ')).run(LEASE, key, actor, now + 5, now);
    return { acquired: result.changes === 1 };
  });
}

function checkFence(db, { key, actor, now }) {
  const lease = db.prepare('SELECT fence, owner, expires_at FROM sync_leases WHERE name=?').get(LEASE);
  gate(lease?.fence === key && lease.owner === actor && lease.expires_at > now, 'E_LEASE_FENCE');
}

async function worker([file, actor]) {
  const db = openDb(file, actor.startsWith('reader'));
  let pending;
  await serveWorker((request) => {
    const { action, key, round } = request;
    if (action === 'read') return snapshot(db);
    if (action === 'lease') return tryLease(db, { ...request, actor });
    if (action === 'stage') {
      db.exec('BEGIN IMMEDIATE');
      try {
        checkFence(db, { ...request, actor });
        db.prepare('UPDATE current_snapshot SET revision=? WHERE part=1').run(round);
        pending = { key, round };
      } catch (err) {
        db.exec('ROLLBACK');
        throw err;
      }
      return { staged: true };
    }
    gate(action === 'commit' && pending?.key === key, 'E_SPIKE_ARGUMENT');
    try {
      assert.equal(db.prepare('UPDATE current_snapshot SET revision=? WHERE part=2').run(pending.round).changes, 1);
      db.prepare('INSERT INTO published VALUES (?,?)').run(key, pending.round);
      assert.equal(db.prepare('DELETE FROM sync_leases WHERE name=? AND fence=? AND owner=?')
        .run(LEASE, key, actor).changes, 1);
      db.exec('COMMIT');
      return { committed: true };
    } catch (err) {
      db.exec('ROLLBACK');
      throw err;
    } finally {
      pending = undefined;
    }
  }, () => db.close());
}

async function scheduler(file) {
  const db = openDb(file);
  try {
    db.exec([
      'PRAGMA journal_mode=WAL;',
      'CREATE TABLE sync_leases(name TEXT PRIMARY KEY, fence TEXT, owner TEXT, expires_at INTEGER);',
      'CREATE TABLE published(idempotency_key TEXT PRIMARY KEY, revision INTEGER UNIQUE);',
      'CREATE TABLE current_snapshot(part INTEGER PRIMARY KEY, revision INTEGER);',
      'INSERT INTO current_snapshot VALUES (1,0),(2,0);',
    ].join('\n'));
    await withWorkers(async (start) => {
      const owner = start(SELF, file, 'owner');
      const writers = [start(SELF, file, 'writer-1'), start(SELF, file, 'writer-2')];
      const readers = Array.from({ length: 5 }, (_, index) => start(SELF, file, 'reader-' + index));
      const all = [owner, ...writers, ...readers];
      assert((await Promise.all(all.map((item) => item.next()))).every(({ ready }) => ready));
      const readAll = async (expected) => {
        const reads = await Promise.all(readers.map((reader) => reader.request({ action: 'read' })));
        for (const value of reads) {
          assert.deepEqual(value, { rows: [expected, expected], publications: expected });
        }
      };
      for (let round = 1; round <= ROUNDS; round++) {
        const request = { key: 'synthetic-' + round, now: round * 10, round };
        const lease = { ...request, action: 'lease' };
        assert.deepEqual(await owner.request(lease), { acquired: true });
        const contenders = await Promise.all(writers.map((item) => item.request(lease)));
        assert(contenders.every((item) => item.acquired === false));
        assert.deepEqual(await owner.request({ ...request, action: 'stage' }), { staged: true });
        await readAll(round - 1);
        assert.deepEqual(await owner.request({ ...request, action: 'commit' }), { committed: true });
        await readAll(round);
        const repeats = await Promise.all(writers.map((item) => item.request(lease)));
        assert(repeats.every((item) => item.replay === true));
      }
      const abandoned = { key: 'abandoned', now: ROUNDS * 10 + 1 };
      assert.deepEqual(await owner.request({ action: 'lease', ...abandoned }), { acquired: true });
      const takeover = { key: 'takeover', now: abandoned.now + 5 };
      assert.deepEqual(await writers[0].request({ action: 'lease', ...takeover }), { acquired: true });
      await assert.rejects(owner.request({
        action: 'stage', ...abandoned, now: takeover.now, round: ROUNDS + 1,
      }), /E_LEASE_FENCE/);
      await readAll(ROUNDS);
      await Promise.all(all.map((item) => item.close(false)));
    });
    const revisions = db.prepare('SELECT revision FROM published ORDER BY revision').all();
    assert.deepEqual(revisions.map((value) => value.revision), Array.from({ length: ROUNDS }, (_, i) => i + 1));
    return {
      rounds: ROUNDS, competingWriters: 2, readers: 5, duplicates: 0, lostUpdates: 0,
      partialPublications: 0, idempotencyEffectsPerKey: 1, modelCalls: 0, staleLeaseFenced: true,
    };
  } finally {
    db.close();
  }
}

function redactionGate(scratch, negative) {
  const [token, cookie] = MARKERS;
  const error = new Error('bridge rejected authorization ' + token);
  const url = 'http://127.0.0.1/probe?session=' + encodeURIComponent(cookie) + '&token=' + token;
  const raw = spawnSync(process.execPath, [
    '-e', 'process.stderr.write(require("node:fs").readFileSync(0))',
  ], {
    input: 'runtime_error: auth_expired\n' + error.message + '\n' + url,
    encoding: 'utf8', windowsHide: true, timeout: 5000, maxBuffer: 4096,
  });
  assert.equal(raw.status, 0);
  assert(MARKERS.every((marker) => raw.stderr.includes(marker)));
  if (negative) assertClean(raw.stderr);
  const normalized = { error: redact(error.message), url: redact(url), stderr: cleanStderr(raw.stderr) };
  assert.equal(normalized.stderr, 'runtime_error: auth_expired\n');
  assert(!normalized.url.includes('session=') && !normalized.url.includes('token='));
  const outputs = {
    'simulated-report.json': JSON.stringify(normalized),
    'simulated-report.md': Object.values(normalized).join('\n'),
    'simulated-task.log': normalized.stderr + normalized.url,
  };
  for (const [name, data] of Object.entries(outputs)) {
    assertClean(data);
    const file = safeLeaf(scratch, name);
    writeFileSync(file, data, { flag: 'wx' });
    assertClean(readFileSync(file, 'utf8'));
  }
  return { markerHits: 0, scannedChannels: Object.keys(outputs).length + 2 };
}

function queryScheduler(enabled) {
  if (!enabled || process.platform !== 'win32' || !process.env.SystemRoot) return { status: 'SKIP' };
  const exe = path.join(process.env.SystemRoot, 'System32', 'schtasks.exe');
  const result = spawnSync(exe, ['/Query'], {
    encoding: 'utf8', windowsHide: true, timeout: 12000, maxBuffer: 2 * 1024 * 1024,
  });
  if (result.status === 0) return { status: 'PASS', query: 'AVAILABLE' };
  const failure = String(result.stderr);
  const query = /group policy|组策略/i.test(failure) ? 'POLICY_DENIED'
    : /access is denied|拒绝访问/i.test(failure) ? 'ACCESS_DENIED' : 'UNAVAILABLE';
  return { status: 'MANUAL_PENDING', query };
}

async function s6(_id, scratch, args) {
  const negative = args['--negative'];
  if (negative === 'escape') safeLeaf(scratch, '..\\outside.json');
  if (negative === 'marker-leak') redactionGate(scratch, true);
  gate(!negative, 'E_SPIKE_ARGUMENT');
  const invalidNames = ['..', '../escape', '..\\escape', 'C:\\escape', 'D:escape', 'bad?.txt', 'CON.txt', 'tail.'];
  for (const name of invalidNames) rejection(() => safeLeaf(scratch, name), 'E_UNSAFE_PATH');
  const redaction = redactionGate(scratch, false);
  const leases = await scheduler(safeLeaf(scratch, 'scheduler.sqlite'));
  return {
    ...leases, ...redaction, rejectedPaths: invalidNames.length, pathCases: invalidNames.length,
    schtasks: queryScheduler(args['--query-schtasks']), templates: { trigger: TRIGGER, schtasks: WINDOWS_CMD },
  };
}

await runSpike(SELF, ['S6'], s6, worker);
