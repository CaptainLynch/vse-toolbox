import assert from 'node:assert/strict';
import { readFileSync, writeFileSync } from 'node:fs';
import { sha256 } from '../vse_runtime.mjs';
import {
  ZIP, assertClean, clearHeader, gate, makeWorkbook, openDb, publishFiles,
  rejection, runSpike, safeLeaf, serveWorker, transaction, withWorkers, xmlEscape,
} from './common.mjs';

const SELF = import.meta.url;
const BUDGET = 409600;
const CATEGORIES = ['SOR', '数模', 'A 面', 'EWO', 'PAA', 'NCR'];
const FIELDS = ['id', 'name', 'team', 'responsibility'];

function validateHtml(html) {
  gate(Buffer.byteLength(html, 'utf8') <= BUDGET, 'E_HTML_BUDGET');
  // Scan the final bytes, including script text and alternate anchor attribute order.
  gate(!/https?:\/\/|(?:src|href)\s*=\s*["']?\s*\/\/|\b(?:localStorage|sessionStorage)\b|<a\b[^>]*\sdownload\b/i.test(html),
    'E_HTML_UNSAFE');
}

const DASHBOARD_CSS = [
  'body{margin:0;background:#eef3f9;color:#14243b;font:15px system-ui,sans-serif}',
  'main{max-width:940px;margin:auto;padding:24px}h1{margin:0 0 18px}',
  'section{background:#fff;border:1px solid #dce5ef;border-radius:12px;padding:18px;margin:0 0 16px}',
  'svg{display:block;width:100%;height:auto}rect{fill:#176576}text{fill:#14243b;font:15px system-ui,sans-serif}',
  'table{border-collapse:collapse;width:100%;margin-top:12px}th,td{padding:8px;text-align:left;border-bottom:1px solid #dde7f1}',
  'a{color:#125b72}label{display:inline-block;margin-right:8px}select{max-width:100%;font:inherit}',
].join('');

function dashboard() {
  const data = Array.from({ length: 186 }, (_, index) => ({
    id: 'DEMO-' + String(index + 1).padStart(3, '0'),
    category: CATEGORIES[index % CATEGORIES.length],
    overdue: (index * 11) % 43,
    state: index % 4 === 0 ? '已完成' : '待处理',
  }));
  const aggregates = CATEGORIES.map((category) => ({
    category,
    pending: data.filter((row) => row.category === category && row.state === '待处理').length,
  }));
  const focused = data.filter((row) => row.state === '待处理').sort((a, b) => b.overdue - a.overdue).slice(0, 100);
  assert.equal(focused.length, 100);
  const bars = aggregates.map(({ category, pending }, index) => {
    const y = index * 36;
    const length = pending * 15;
    return '<text x="4" y="' + (y + 20) + '">' + xmlEscape(category) + '</text>'
      + '<rect x="85" y="' + (y + 4) + '" width="' + length + '" height="21" rx="4"></rect>'
      + '<text x="' + (96 + length) + '" y="' + (y + 20) + '">' + pending + '</text>';
  }).join('');
  const rows = focused.map(({ id, category, overdue }) => '<tr data-category="' + xmlEscape(category)
    + '"><td>' + id + '</td><td>' + xmlEscape(category) + '</td><td>' + overdue + '</td></tr>').join('');
  const options = CATEGORIES.map((category) => '<option>' + xmlEscape(category) + '</option>').join('');
  const html = [
    '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
    '<title>交付物看板（合成）</title><style>', DASHBOARD_CSS, '</style><main>',
    '<h1>交付物看板（合成）</h1><section><h2>各类待处理单数</h2>',
    '<svg viewBox="0 0 620 214" role="img" aria-label="六类交付物待处理单数">', bars, '</svg></section>',
    '<section><h2>焦点单</h2><label for="category">交付物类别</label>',
    '<select id="category"><option value="">全部</option>', options, '</select>',
    '<table><thead><tr><th>单号</th><th>类别</th><th>逾期天数</th></tr></thead><tbody>',
    rows, '</tbody></table><p><a href="phase0-details.xlsx">打开明细工作簿</a></p></section></main>',
    '<script>document.querySelector("#category").addEventListener("change",event=>{',
    'document.querySelectorAll("tr[data-category]").forEach(row=>{',
    'row.hidden=Boolean(event.target.value&&row.dataset.category!==event.target.value);});});</script></html>',
  ].join('');
  const workbook = makeWorkbook([
    ['单号', '类别', '逾期天数', '状态'],
    ...data.map(({ id, category, overdue, state }) => [id, category, overdue, state]),
  ]);
  return { html, workbook, categories: aggregates.length, focusItems: focused.length };
}

function csvEncode(rows) {
  return [FIELDS, ...rows].map((row) => (
    row.map((field) => '"' + String(field).replaceAll('"', '""') + '"').join(',')
  )).join('\r\n') + '\r\n';
}

function csvDecode(csv) {
  // Match exactly the quoted RFC 4180 dialect this exporter writes.
  const cell = /"((?:""|[^"])*)"([,]|\r\n)/y;
  let row = [];
  const items = [];
  while (cell.lastIndex < csv.length) {
    const match = cell.exec(csv);
    gate(match, 'E_ROSTER_CSV');
    row.push(match[1].replaceAll('""', '"'));
    if (match[2] === '\r\n') {
      gate(row.length === FIELDS.length, 'E_ROSTER_CSV');
      items.push(row);
      row = [];
    }
  }
  gate(row.length === 0 && JSON.stringify(items.shift()) === JSON.stringify(FIELDS), 'E_ROSTER_CSV');
  return items;
}

function allRows(db) {
  return db.prepare('SELECT id, name, team, responsibility FROM roster ORDER BY id')
    .all().map((row) => FIELDS.map((name) => row[name]));
}

function revision(rows) {
  return sha256(JSON.stringify(rows));
}

function differences(before, proposed) {
  gate(before.length === proposed.length, 'E_ROSTER_CSV');
  return proposed.flatMap((row, index) => {
    const old = before[index];
    gate(old[0] === row[0], 'E_ROSTER_CSV');
    const changes = FIELDS.slice(1).flatMap((field, col) => (
      old[col + 1] === row[col + 1] ? [] : [{ field, before: old[col + 1], after: row[col + 1] }]
    ));
    return changes.length ? [{ id: row[0], changes }] : [];
  });
}

function applyCas(db, baseRevision, csv) {
  return transaction(db, true, () => {
    const prior = allRows(db);
    gate(revision(prior) === baseRevision, 'E_REVISION_CONFLICT');
    const proposed = csvDecode(csv);
    const diff = differences(prior, proposed);
    const byId = new Map(proposed.map((row) => [row[0], row]));
    const update = db.prepare('UPDATE roster SET name=?, team=?, responsibility=? WHERE id=?');
    for (const { id } of diff) assert.equal(update.run(...byId.get(id).slice(1), id).changes, 1);
    return { diff, revision: revision(allRows(db)) };
  });
}

async function worker([file]) {
  const db = openDb(file);
  await serveWorker(({ baseRevision, csv }) => applyCas(db, baseRevision, csv), () => db.close());
}

async function roster(scratch, negative) {
  const dbFile = safeLeaf(scratch, 'roster.sqlite');
  const csvFile = safeLeaf(scratch, 'roster.csv');
  const db = openDb(dbFile);
  try {
    db.exec('CREATE TABLE roster(id TEXT PRIMARY KEY, name TEXT, team TEXT, responsibility TEXT)');
    const insert = db.prepare('INSERT INTO roster VALUES (?,?,?,?)');
    transaction(db, true, () => {
      for (let index = 1; index <= 784; index++) {
        insert.run(String(index).padStart(4, '0'), '合成员工 ' + index,
          '测试部门,' + index % 6, '岗位 "A"\n值班');
      }
    });
    const prior = allRows(db);
    const baseRevision = revision(prior);
    const originalCsv = csvEncode(prior);
    writeFileSync(csvFile, originalCsv, { flag: 'wx' });
    const proposed = csvDecode(readFileSync(csvFile, 'utf8'));
    assert.deepEqual(proposed, prior);
    for (const row of proposed.slice(0, 50)) row[3] = '已调整,' + row[0];
    const updatedCsv = csvEncode(proposed);
    writeFileSync(csvFile, updatedCsv);
    const candidateCsv = readFileSync(csvFile, 'utf8');
    const preview = differences(prior, csvDecode(candidateCsv));
    assert.equal(preview.length, 50);
    const committed = applyCas(db, baseRevision, candidateCsv);
    assert.deepEqual(committed.diff, preview);
    assert.equal(committed.revision, revision(proposed));
    assert.notEqual(committed.revision, baseRevision);
    assert.deepEqual(csvDecode(csvEncode(allRows(db))), proposed);
    const casConflicts = await withWorkers(async (start) => {
      const writers = [start(SELF, dbFile), start(SELF, dbFile)];
      assert((await Promise.all(writers.map((item) => item.next()))).every(({ ready }) => ready));
      const stale = await Promise.allSettled(writers.map((item) => item.request({
        baseRevision, csv: originalCsv,
      })));
      assert(stale.every((reply) => reply.status === 'rejected' && reply.reason.message === 'E_REVISION_CONFLICT'));
      await Promise.all(writers.map((item) => item.close(false)));
      return stale.length;
    });
    assert.deepEqual(allRows(db), proposed);
    if (negative) applyCas(db, baseRevision, originalCsv);
    return { rows: proposed.length, diffRows: preview.length, casConflicts, roundTripMatches: true };
  } finally {
    db.close();
  }
}

async function s5(_id, scratch, args, output) {
  const negative = args['--negative'];
  const extra = '界'.repeat(136534);
  if (negative === 'oversize') validateHtml(extra);
  if (negative === 'storage') validateHtml('<script>localStorage.setItem("x", "y")</script>');
  if (negative === 'session-storage') validateHtml('<script>sessionStorage.x</script>');
  if (negative === 'download') validateHtml('<a href="local" download>file</a>');
  if (negative === 'external') validateHtml('<img src="https://example.invalid/a">');
  gate(!negative || negative === 'stale-revision', 'E_SPIKE_ARGUMENT');
  const { html, workbook, categories, focusItems } = dashboard();
  validateHtml(html);
  rejection(() => validateHtml(extra), 'E_HTML_BUDGET');
  for (const forbidden of [
    '<script>localStorage.setItem("x", "y")</script>', '<script>sessionStorage.x</script>',
    '<a href="local" download="x">x</a>', '<img src="http://example.invalid/a">',
    '<img src="https://example.invalid/a">', '<img src="//example.invalid/a">',
  ]) rejection(() => validateHtml(forbidden), 'E_HTML_UNSAFE');
  clearHeader(workbook, ZIP, 'E_WORKBOOK_FORMAT');
  assertClean(html + workbook.toString('utf8'));
  const cas = await roster(scratch, negative);
  publishFiles(output, { 'phase0-details.xlsx': workbook, 'phase0-dashboard.html': html });
  return { htmlBytes: Buffer.byteLength(html, 'utf8'), categories, focusItems, ...cas };
}

await runSpike(SELF, ['S5'], s5, worker);
