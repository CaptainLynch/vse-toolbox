import assert from 'node:assert/strict';
import { fork } from 'node:child_process';
import {
  closeSync, fstatSync, lstatSync, mkdtempSync, openSync,
  readFileSync, readSync, rmSync, unlinkSync,
} from 'node:fs';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath } from 'node:url';
import {
  assertSafeDirChain, assertSafeFileName, assertSameDirectory, atomicWriteLocalFile, filterSafeStderr,
} from '../vse_runtime.mjs';

export const DLP = Buffer.from('17da5fa01633cd9abc5b6cbf14aa1e33', 'hex');
export const SQLITE = Buffer.from('SQLite format 3\0');
export const ZIP = Buffer.from('504b0304', 'hex');
export const MARKERS = ['SYNTH_TOKEN_9F8E7D6C', 'SYNTH_COOKIE_1A2B3C4D'];

class GateError extends Error {}

export function gate(ok, code) {
  if (!ok) throw new GateError(code);
}

export function rejection(fn, code) {
  assert.throws(fn, (err) => err instanceof GateError && err.message === code);
  return code;
}

export function prefix(bytes, expected) {
  return bytes.subarray(0, expected.length).equals(expected);
}

export function clearHeader(bytes, expected, code) {
  gate(!prefix(bytes, DLP), 'E_DLP_HEADER');
  if (expected) gate(prefix(bytes, expected), code);
}

export function readPrefix(file, length = 16) {
  const before = lstatSync(file, { bigint: true });
  gate(before.isFile() && before.nlink === 1n, 'E_UNSAFE_PATH');
  const fd = openSync(file, 'r');
  try {
    const current = fstatSync(fd, { bigint: true });
    gate(before.dev === current.dev && before.ino === current.ino, 'E_UNSAFE_PATH');
    const bytes = Buffer.alloc(length);
    return bytes.subarray(0, readSync(fd, bytes, 0, length, 0));
  } finally {
    closeSync(fd);
  }
}

export function safeLeaf(directory, name) {
  try {
    assertSafeFileName(name);
    assertSameDirectory(directory);
  } catch {
    gate(false, 'E_UNSAFE_PATH');
  }
  return path.join(directory.resolved, name);
}

export function openDb(file, readOnly = false) {
  const db = new DatabaseSync(file, { readOnly });
  db.exec('PRAGMA busy_timeout=10000');
  if (!readOnly) db.exec('PRAGMA synchronous=FULL');
  return db;
}

export function transaction(db, write, fn) {
  db.exec(write ? 'BEGIN IMMEDIATE' : 'BEGIN');
  try {
    const result = fn();
    db.exec('COMMIT');
    return result;
  } catch (err) {
    db.exec('ROLLBACK');
    throw err;
  }
}

export function redact(text) {
  return String(text)
    .replace(/[?][^\s"'<>]*/g, '?[REDACTED]')
    .replace(/SYNTH_(?:TOKEN|COOKIE)_[a-f0-9]+/gi, '[REDACTED]');
}

export function assertClean(text) {
  gate(!MARKERS.some((marker) => String(text).includes(marker)), 'E_SENSITIVE_OUTPUT');
}

export function cleanStderr(text) {
  return filterSafeStderr(redact(text));
}

const statuses = new Set(['PASS', 'FAIL', 'SKIP', 'MANUAL_PENDING']);

export function publishFiles(directory, files) {
  const created = [];
  try {
    for (const [name, content] of Object.entries(files)) {
      const file = safeLeaf(directory, name);
      created.push(atomicWriteLocalFile(file, Buffer.from(content)));
    }
    assertSameDirectory(directory);
  } catch (error) {
    assertSameDirectory(directory);
    for (const { path: file, dev, ino } of created) {
      const entry = lstatSync(file, { bigint: true, throwIfNoEntry: false });
      if (entry?.dev === dev && entry.ino === ino) unlinkSync(file);
    }
    throw error;
  }
}

function publicCode(err) {
  if (err instanceof GateError) return err.message;
  if (err?.code === 'ERR_SQLITE_ERROR') return 'E_SQLITE';
  if (err?.code === 'ERR_ASSERTION') return 'E_ASSERTION';
  if (err?.code === 'unsafe_path') return 'E_UNSAFE_PATH';
  return 'E_SPIKE_RUNTIME';
}

export async function runSpike(url, ids, run, worker) {
  if (fileURLToPath(url) !== process.argv[1]) return;
  if (process.send && process.argv[2] === '--worker') {
    try {
      await worker(process.argv.slice(3));
      if (process.connected) process.disconnect();
    } catch (err) {
      if (process.connected) process.send({ error: publicCode(err) });
      process.exitCode = 1;
    }
    return;
  }
  const idIndex = process.argv.indexOf('--spike', 2);
  const id = idIndex >= 0 && ids.includes(process.argv[idIndex + 1])
    ? process.argv[idIndex + 1] : ids[0];
  let result;
  try {
    const args = {};
    const valueFlags = new Set(['--spike', '--work', '--negative', '--ibom-sample', '--python']);
    const switches = new Set(['--live-audit', '--query-schtasks']);
    for (let index = 2; index < process.argv.length; index++) {
      const flag = process.argv[index];
      gate(!(flag in args), 'E_SPIKE_ARGUMENT');
      if (switches.has(flag)) args[flag] = true;
      else {
        gate(valueFlags.has(flag) && index + 1 < process.argv.length, 'E_SPIKE_ARGUMENT');
        args[flag] = process.argv[++index];
      }
    }
    gate(!args['--spike'] || ids.includes(args['--spike']), 'E_SPIKE_ARGUMENT');
    gate(args['--work'], 'E_SPIKE_ARGUMENT');
    const output = assertSafeDirChain(args['--work']);
    const scratch = assertSafeDirChain(mkdtempSync(path.join(output.resolved, '.scratch-')));
    try {
      const evidence = await run(id, scratch, args, output);
      result = { id, status: 'PASS', evidence };
      assertClean(JSON.stringify(result));
    } finally {
      assertSameDirectory(output);
      assertSameDirectory(scratch);
      gate(path.dirname(scratch.resolved) === output.resolved, 'E_UNSAFE_PATH');
      rmSync(scratch.resolved, { recursive: true, maxRetries: 5, retryDelay: 100 });
    }
  } catch (err) {
    result = { id, status: 'FAIL', code: publicCode(err) };
    process.exitCode = 1;
  }
  process.stdout.write(JSON.stringify(result) + '\n');
}

// A worker has one in-flight command. All worker diagnostics use typed IPC;
// raw stdout and stderr never leave the child.
export function startWorker(url, ...args) {
  const child = fork(fileURLToPath(url), ['--worker', ...args.map(String)], {
    execArgv: ['--no-warnings'], stdio: ['ignore', 'ignore', 'ignore', 'ipc'],
    windowsHide: true,
  });
  let pending;
  let finished = false;
  const queue = [];
  const closed = new Promise((resolve) => {
    const finish = (code, signal) => {
      finished = true;
      if (pending) pending(null);
      resolve({ code, signal });
    };
    child.once('exit', finish);
    child.once('error', () => finish(null, null));
  });
  child.on('message', (msg) => {
    if (pending) pending(msg);
    else queue.push(msg);
  });
  async function next() {
    if (queue.length) return check(queue.shift());
    gate(!finished && !pending, 'E_WORKER_EXIT');
    const msg = await new Promise((resolve) => {
      const timeout = setTimeout(() => pending(null), 18000);
      pending = (value) => {
        clearTimeout(timeout);
        pending = undefined;
        resolve(value);
      };
    });
    return check(msg);
  }
  function check(msg) {
    gate(msg && !msg.error, msg?.error || 'E_WORKER_EXIT');
    return msg;
  }
  return {
    next, closed,
    async request(msg) {
      gate(child.connected, 'E_WORKER_EXIT');
      child.send(msg, (err) => {
        if (err && pending) pending(null);
      });
      return next();
    },
    async close(force = true) {
      if (!finished) {
        if (force) child.kill('SIGKILL');
        else if (child.connected) child.disconnect();
      }
      return closed;
    },
    async kill() {
      gate(!finished && child.kill('SIGKILL'), 'E_FORCE_KILL');
      const stopped = await closed;
      gate(stopped.signal === 'SIGKILL', 'E_FORCE_KILL');
    },
  };
}

export function serveWorker(handler, close) {
  process.on('message', async (request) => {
    try {
      process.send?.(await handler(request));
    } catch (err) {
      process.send?.({ error: publicCode(err) });
    }
  });
  return new Promise((resolve) => {
    process.once('disconnect', () => {
      close?.();
      resolve();
    });
    process.send({ ready: true });
  });
}

export async function withWorkers(body) {
  const workers = [];
  try {
    return await body((...args) => {
      const worker = startWorker(...args);
      workers.push(worker);
      return worker;
    });
  } finally {
    await Promise.all(workers.map((worker) => worker.close()));
  }
}

const CRC_TABLE = Array.from({ length: 256 }, (_, index) => {
  let crc = index;
  for (let bit = 0; bit < 8; bit++) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
  return crc;
});

function crc32(buffer) {
  let crc = 0xffffffff;
  for (const byte of buffer) crc = (crc >>> 8) ^ CRC_TABLE[(crc ^ byte) & 0xff];
  return (crc ^ 0xffffffff) >>> 0;
}

function zipStored(files) {
  const local = [];
  const central = [];
  let offset = 0;
  for (const [filename, content] of Object.entries(files)) {
    const name = Buffer.from(filename);
    const bytes = Buffer.from(content);
    const entry = Buffer.alloc(30);
    ZIP.copy(entry);
    entry.writeUInt16LE(20, 4);
    entry.writeUInt16LE(0x5c87, 12);
    entry.writeUInt32LE(crc32(bytes), 14);
    entry.writeUInt32LE(bytes.length, 18);
    entry.writeUInt32LE(bytes.length, 22);
    entry.writeUInt16LE(name.length, 26);
    const record = Buffer.alloc(46);
    record.writeUInt32LE(0x02014b50, 0);
    record.writeUInt16LE(20, 4);
    entry.copy(record, 6, 4);
    record.writeUInt32LE(offset, 42);
    local.push(entry, name, bytes);
    central.push(record, name);
    offset += entry.length + name.length + bytes.length;
  }
  const directory = Buffer.concat(central);
  const end = Buffer.alloc(22);
  end.writeUInt32LE(0x06054b50, 0);
  end.writeUInt16LE(central.length / 2, 8);
  end.writeUInt16LE(central.length / 2, 10);
  end.writeUInt32LE(directory.length, 12);
  end.writeUInt32LE(offset, 16);
  return Buffer.concat([...local, directory, end]);
}

export function xmlEscape(text) {
  return String(text).replace(/[&<>"']/g, (ch) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&apos;' }[ch]
  ));
}

const OFFICE_REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships';
const PACKAGE = 'http://schemas.openxmlformats.org/package/2006/';
const MAIN = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main';
const SHEET = 'xl/worksheets/sheet1.xml';

function columnRef(index) {
  let name = '';
  for (let col = index + 1; col; col = Math.floor((col - 1) / 26)) {
    name = String.fromCharCode(65 + (col - 1) % 26) + name;
  }
  return name;
}

export function makeWorkbook(rows) {
  const sheet = rows.map((row, index) => {
    const number = index + 1;
    const cells = row.map((value, col) => '<c r="' + columnRef(col) + number
      + '" t="inlineStr"><is><t xml:space="preserve">' + xmlEscape(value)
      + '</t></is></c>').join('');
    return '<row r="' + number + '">' + cells + '</row>';
  }).join('');
  return zipStored({
    '[Content_Types].xml': '<Types xmlns="' + PACKAGE + 'content-types">'
      + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
      + '<Default Extension="xml" ContentType="application/xml"/>'
      + '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
      + '<Override PartName="/' + SHEET + '" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
      + '</Types>',
    '_rels/.rels': '<Relationships xmlns="' + PACKAGE + 'relationships"><Relationship Id="rId1" Type="'
      + OFFICE_REL + '/officeDocument" Target="xl/workbook.xml"/></Relationships>',
    'xl/workbook.xml': '<workbook xmlns="' + MAIN + '" xmlns:r="' + OFFICE_REL
      + '"><sheets><sheet name="Data" sheetId="1" r:id="rId1"/></sheets></workbook>',
    'xl/_rels/workbook.xml.rels': '<Relationships xmlns="' + PACKAGE
      + 'relationships"><Relationship Id="rId1" Type="' + OFFICE_REL
      + '/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
    [SHEET]: '<worksheet xmlns="' + MAIN + '"><sheetData>' + sheet + '</sheetData></worksheet>',
  });
}

// This reader handles only the deterministic, uncompressed fixture dialect
// produced above. Real XLSX files go through the repository's XLSX reader.
export function fixtureHeaders(bytes) {
  clearHeader(bytes, ZIP, 'E_WORKBOOK_FORMAT');
  for (let start = 0; start + 30 <= bytes.length && prefix(bytes.subarray(start), ZIP);) {
    const length = bytes.readUInt32LE(start + 18);
    const nameEnd = start + 30 + bytes.readUInt16LE(start + 26);
    const dataStart = nameEnd + bytes.readUInt16LE(start + 28);
    const end = dataStart + length;
    gate(end <= bytes.length && bytes.readUInt16LE(start + 8) === 0, 'E_WORKBOOK_FORMAT');
    if (bytes.toString('utf8', start + 30, nameEnd) === SHEET) {
      const sheet = bytes.subarray(dataStart, end);
      gate(crc32(sheet) === bytes.readUInt32LE(start + 14), 'E_WORKBOOK_FORMAT');
      const row = /<row r="1">(.*?)<\/row>/s.exec(sheet.toString('utf8'));
      gate(row, 'E_WORKBOOK_FORMAT');
      return Array.from(row[1].matchAll(/<t xml:space="preserve">(.*?)<\/t>/gs),
        ([, cell]) => cell.replace(/&(amp|lt|gt|quot|apos);/g, (_, name) => (
          { amp: '&', lt: '<', gt: '>', quot: '"', apos: "'" }[name]
        )));
    }
    start = end;
  }
  gate(false, 'E_WORKBOOK_FORMAT');
}

function writeReport(directory, json) {
  assertClean(json);
  const report = JSON.parse(json);
  assert(report.results.every((item) => /^[\w-]+$/.test(item.id) && statuses.has(item.status)));
  const lines = ['# Phase 0 Spike', '', 'Mode: ' + report.mode, '',
    '| Check | Status | Evidence |', '| --- | --- | --- |'];
  let schedulerTemplates;
  for (const { id, status, code, evidence } of report.results) {
    const { templates, ...metrics } = evidence ?? {};
    if (id === 'S6') schedulerTemplates = templates;
    const detail = JSON.stringify(evidence ? metrics : code ?? '').replace(/[|\r\n<>]/g, ' ');
    lines.push('| ' + id + ' | ' + status + ' | ' + detail + ' |');
  }
  lines.push('', Object.entries(report.counts).map(([status, count]) => status + '=' + count).join(' '), '');
  if (schedulerTemplates) {
    const { trigger, schtasks } = schedulerTemplates;
    const quotedArguments = trigger.arguments.map((arg) => arg.startsWith('<') ? '"' + arg + '"' : arg);
    lines.push('## AI Pro Trigger (script stage)', '', '~~~powershell',
      [trigger.executable, ...quotedArguments].join(' '), '~~~', '', trigger.verification,
      '', '## Windows Task Scheduler (manual)', '', '~~~powershell', ...schtasks, '~~~', '');
  }
  const markdown = lines.join('\n');
  assertClean(markdown);
  publishFiles(directory, {
    'phase0-report.json': json + '\n',
    'phase0-report.md': markdown,
  });
}

if (fileURLToPath(import.meta.url) === process.argv[1] && process.argv[2] === '--report') {
  try {
    const directory = assertSafeDirChain(process.argv[3]);
    const json = Buffer.from(readFileSync(0, 'utf8').trim(), 'base64').toString('utf8');
    writeReport(directory, json);
  } catch {
    process.exitCode = 1;
  }
}
