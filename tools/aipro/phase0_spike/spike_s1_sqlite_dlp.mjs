import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { existsSync, writeFileSync } from 'node:fs';
import { setTimeout as delay } from 'node:timers/promises';
import {
  DLP, SQLITE, clearHeader, gate, openDb, readPrefix, rejection, runSpike,
  safeLeaf, serveWorker, transaction, withWorkers,
} from './common.mjs';

const SELF = import.meta.url;
const WAL_MAGIC = [0x377f0682, 0x377f0683];
const PHASES = ['before-write', 'uncommitted-write', 'after-commit'];

function checkDb(file) {
  clearHeader(readPrefix(file), SQLITE, 'E_SQLITE_HEADER');
}

function checkSidecar(file, required = false) {
  if (!required && !existsSync(file)) return null;
  const bytes = readPrefix(file);
  clearHeader(bytes);
  return bytes;
}

async function worker([file, role]) {
  const db = openDb(file, role === 'reader');
  const count = db.prepare('SELECT COUNT(*) AS n FROM commits');
  const insert = role === 'reader' ? null : db.prepare('INSERT INTO commits VALUES (?)');
  return serveWorker(async ({ start, phase }) => {
    if (role === 'reader') {
      const samples = [];
      for (let index = 0; index < 80; index++) {
        samples.push(count.get().n);
        await delay(3);
      }
      return { samples };
    }
    if (role === 'writer') {
      for (let seq = start; seq < start + 50; seq++) {
        transaction(db, true, () => insert.run(seq));
        await delay(1);
      }
      return { commits: 50 };
    }
    transaction(db, true, () => insert.run(start));
    if (phase !== 'after-commit') db.exec('BEGIN IMMEDIATE');
    if (phase === 'uncommitted-write') insert.run(-start);
    return { confirmed: start, phase };
  }, () => db.close());
}

async function concurrentTransactions(file, db) {
  return withWorkers(async (start) => {
    const writers = [start(SELF, file, 'writer'), start(SELF, file, 'writer')];
    const reader = start(SELF, file, 'reader');
    const ready = await Promise.all([...writers, reader].map((item) => item.next()));
    assert(ready.every((item) => item.ready));
    // Queue competing writers behind a real SQLite write lock.
    db.exec('BEGIN IMMEDIATE');
    const writing = writers.map((item, index) => item.request({ start: 1 + index * 50 }));
    const reading = reader.request({});
    try {
      await delay(45);
    } finally {
      db.exec('COMMIT');
    }
    const [{ samples }, ...writes] = await Promise.all([reading, ...writing]);
    assert(samples.every((value, index) => value >= (samples[index - 1] ?? 0) && value <= 100));
    assert(samples.some((value) => value > 0 && value < 100));
    const commits = writes.reduce((total, item) => total + item.commits, 0);
    assert.equal(commits, 100);
    await Promise.all([...writers, reader].map((item) => item.close(false)));
    return { commits, concurrentReadSamples: samples.length, conflicts: 0 };
  });
}

function checkCheckpoint(file, db, mode) {
  checkDb(file);
  if (mode === 'WAL') {
    const wal = checkSidecar(file + '-wal', true);
    assert(wal.length >= 4 && WAL_MAGIC.includes(wal.readUInt32BE(0)));
    checkSidecar(file + '-shm', true);
    const checkpoint = db.prepare('PRAGMA wal_checkpoint(TRUNCATE)').get();
    assert.equal(checkpoint.busy, 0);
    checkSidecar(file + '-shm', true);
    assert.equal(checkSidecar(file + '-wal', true).length, 0);
  }
  checkDb(file);
}

async function recover(file, mode) {
  const confirmed = new Set(Array.from({ length: 100 }, (_, index) => index + 1));
  for (let trial = 0; trial < 10; trial++) {
    const phase = PHASES[trial % PHASES.length];
    const seq = 101 + trial;
    await withWorkers(async (start) => {
      const writer = start(SELF, file, 'crash');
      assert((await writer.next()).ready);
      const ack = await writer.request({ start: seq, phase });
      assert.deepEqual(ack, { confirmed: seq, phase });
      confirmed.add(ack.confirmed);
      if (mode === 'DELETE' && phase === 'uncommitted-write') {
        checkSidecar(file + '-journal', true);
      }
      if (mode === 'WAL') {
        checkSidecar(file + '-wal', true);
        checkSidecar(file + '-shm', true);
      }
      await writer.kill();
    });
    const restarted = openDb(file);
    try {
      assert.equal(restarted.prepare('PRAGMA integrity_check').get().integrity_check, 'ok');
      const actual = restarted.prepare('SELECT seq FROM commits ORDER BY seq').all().map((row) => row.seq);
      assert.deepEqual(actual, [...confirmed]);
      checkDb(file);
    } finally {
      restarted.close();
    }
  }
  return { forcedKills: 10, phases: PHASES, confirmedLost: 0, integrity: 'ok' };
}

function pythonRead(python, file) {
  if (!python) return 'SKIP';
  const source = [
    'import pathlib, sqlite3, sys',
    'with sqlite3.connect(pathlib.Path(sys.argv[1]).as_uri() + "?mode=ro", uri=True) as db:',
    '    assert db.execute("SELECT COUNT(*), SUM(seq) FROM commits").fetchone() == (110, 6105)',
  ].join('\n');
  const result = spawnSync(python, ['-I', '-B', '-c', source, file], {
    windowsHide: true, timeout: 10000, stdio: 'ignore',
  });
  gate(result.status === 0, 'E_PYTHON_READBACK');
  return 'PASS';
}

async function s1(_id, scratch, args) {
  const negative = args['--negative'];
  if (negative) {
    gate(negative === 'dlp', 'E_SPIKE_ARGUMENT');
    const fixture = safeLeaf(scratch, 'dlp.sqlite');
    writeFileSync(fixture, Buffer.concat([DLP, Buffer.alloc(32)]), { flag: 'wx' });
    checkDb(fixture);
  }
  rejection(() => clearHeader(DLP, SQLITE, 'E_SQLITE_HEADER'), 'E_DLP_HEADER');
  const modes = [];
  for (const mode of ['WAL', 'DELETE']) {
    const file = safeLeaf(scratch, mode + '.sqlite');
    const db = openDb(file);
    let concurrent;
    try {
      assert.equal(db.prepare('PRAGMA journal_mode=' + mode).get().journal_mode, mode.toLowerCase());
      assert.equal(db.prepare('PRAGMA busy_timeout').get().timeout, 10000);
      db.exec('CREATE TABLE commits(seq INTEGER PRIMARY KEY)');
      concurrent = await concurrentTransactions(file, db);
      checkCheckpoint(file, db, mode);
    } finally {
      db.close();
    }
    const recovery = await recover(file, mode);
    const pythonReadback = pythonRead(args['--python'], file);
    modes.push({ mode, ...concurrent, ...recovery, busyTimeoutMs: 10000, pythonReadback });
  }
  return { modes, dlpRejected: true };
}

await runSpike(SELF, ['S1'], s1, worker);
