// M2 花名册唯一真源：同快照导出、Python 权威规范化校验、模板/预览强绑定 CAS 提交、防公式注入与回滚（P1-10/11/12）。
import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import path from 'node:path';

import {
  buildIsolatedPythonEnv,
  readLocalFile,
  resolveManagedPython,
  sha256,
} from '../vse_runtime.mjs';
import {
  appendAudit,
  appendAuditBestEffort,
  withImmediateTx,
  withReadSnapshotTx,
} from './db.mjs';
import {
  ZIP_HEADER,
  assertPlainBytes,
  buildPlainXlsx,
  containsSensitiveCredentialPattern,
  encodeUtf8BomCsv,
  fail,
  gate,
  hasPrefix,
  parseRfc4180Csv,
  readExistingFileUtf8Safe,
  redactSensitiveText,
  resolveVseCoreDir,
  writePlainAtomicFile,
} from './io_safe.mjs';

export const ROSTER_DATASET = 'roster';
export const ROSTER_MAX_ROWS = 10_000;
const ROSTER_FILE_BUDGET = 8 * 1024 * 1024;
const TEMPLATE_HEADERS = ['name', 'department', 'team', 'responsibility'];

const HEADER_ALIASES = new Map([
  ['name', 'name'],
  ['姓名', 'name'],
  ['department', 'department'],
  ['科室', 'department'],
  ['部门', 'department'],
  ['team', 'team'],
  ['班组', 'team'],
  ['小组', 'team'],
  ['responsibility', 'responsibility'],
  ['职责', 'responsibility'],
  ['备注', 'responsibility'],
]);

function canonicalJsonBytes(value) {
  return Buffer.from(JSON.stringify(value), 'utf8');
}

export function normalizeRosterRows(rawRows) {
  gate(Array.isArray(rawRows), 'E_ROSTER_INVALID', 'Roster rows must be an array');
  gate(rawRows.length <= ROSTER_MAX_ROWS, 'E_ROSTER_INVALID', 'Roster row limit exceeded');
  const seen = new Set();
  const normalized = [];
  for (let i = 0; i < rawRows.length; i++) {
    const raw = rawRows[i];
    gate(raw && typeof raw === 'object', 'E_ROSTER_INVALID', `Invalid row at index ${i}`);
    const name = String(raw.name ?? '').trim();
    const department = String(raw.department ?? '').trim();
    const team = String(raw.team ?? '');
    const responsibility = String(raw.responsibility ?? '');
    gate(name.length > 0 && name.length <= 80, 'E_ROSTER_INVALID', `Row ${i + 1}: empty or overlong name`);
    gate(department.length > 0 && department.length <= 120, 'E_ROSTER_INVALID', `Row ${i + 1}: empty or overlong department`);
    gate(!seen.has(name), 'E_ROSTER_INVALID', `Duplicate roster name detected at row ${i + 1}`);
    seen.add(name);
    normalized.push({ name, department, team, responsibility });
  }
  normalized.sort((a, b) => a.name.localeCompare(b.name, 'en'));
  return normalized;
}

export function rowsDigest(rows) {
  return sha256(canonicalJsonBytes(rows));
}

function readRosterStateInCurrentTx(db) {
  const revRow = db.prepare(
    'SELECT revision, sha256, row_count, actor, note, created_at FROM config_revisions WHERE dataset = ? ORDER BY revision DESC LIMIT 1',
  ).get(ROSTER_DATASET);
  const rows = db.prepare(
    'SELECT name, department, team, responsibility FROM roster_entries ORDER BY name',
  ).all().map((r) => ({
    name: r.name,
    department: r.department,
    team: r.team,
    responsibility: r.responsibility,
  }));
  return {
    dataset: ROSTER_DATASET,
    revision: revRow ? Number(revRow.revision) : 0,
    sha256: revRow ? String(revRow.sha256) : rowsDigest(rows),
    rowCount: rows.length,
    actor: revRow?.actor ?? null,
    note: revRow?.note ?? '',
    createdAt: revRow?.created_at ?? null,
    rows,
  };
}

// Always read revision + rows inside a single SQLite read snapshot transaction (P1-11).
export function getCurrentRosterState(db) {
  return withReadSnapshotTx(db, () => readRosterStateInCurrentTx(db));
}

const SETTINGS_JSON_MAX_BYTES = 2 * 1024 * 1024;

// Validate candidate rows against authoritative Python aipro_settings AND exact compact serialized byte budget (P1-10).
export function validateRosterAgainstAuthoritativeSettings(rows, revision, vseCoreDir) {
  const coreDir = resolveVseCoreDir(vseCoreDir);
  const py = resolveManagedPython();
  const payload = {
    version: 1,
    revision: Number(revision),
    roster: {
      mode: 'replace',
      rows: rows.map((r) => ({ name: r.name, department: r.department, deleted: false })),
    },
    rules: { mode: 'overlay', rows: [] },
    vocabulary: null,
    personAreas: {},
    areaNames: {},
  };
  const exactSerializedBytes = Buffer.byteLength(JSON.stringify(payload) + '\n', 'utf8');
  gate(exactSerializedBytes <= SETTINGS_JSON_MAX_BYTES, 'E_ROSTER_BUDGET', 'Serialized settings.json exceeds 2 MiB budget');
  const script = [
    'import json, sys',
    'sys.path.insert(0, sys.argv[1])',
    'from services.agent_cli import aipro_settings',
    'from services.agent_cli.sign_modules import leaf',
    'raw = json.loads(sys.stdin.read())',
    'clean = aipro_settings.validate_settings(raw)',
    'rules = leaf("rules")',
    'norm_map = {}',
    'for r in raw["roster"]["rows"]:',
    '    n, _ = rules.normalize_name(r["name"])',
    '    norm_map[r["name"]] = n',
    'print(json.dumps({"ok": True, "normalizedNames": norm_map, "count": len(clean["roster"]["rows"])}, ensure_ascii=True))',
  ].join('\n');

  const res = spawnSync(py, ['-B', '-P', '-c', script, coreDir], {
    input: JSON.stringify(payload),
    encoding: 'utf8',
    env: buildIsolatedPythonEnv(coreDir),
    timeout: 25_000,
    maxBuffer: 8 * 1024 * 1024,
    windowsHide: true,
  });
  if (res.status !== 0) {
    fail('E_ROSTER_INVALID', 'Authoritative aipro_settings validation rejected roster (normalized duplicate, invalid field, or budget exceeded)');
  }
  const parsed = JSON.parse(String(res.stdout || '').trim());
  const nameMap = parsed.normalizedNames || {};
  const normalizedRows = normalizeRosterRows(rows.map((r) => ({
    ...r,
    name: nameMap[r.name] ?? r.name,
  })));
  const finalPayload = buildExternalConfigPayloadFromRosterState({ revision: Number(revision), rows: normalizedRows });
  const finalBytes = Buffer.byteLength(JSON.stringify(finalPayload) + '\n', 'utf8');
  gate(finalBytes <= SETTINGS_JSON_MAX_BYTES, 'E_ROSTER_BUDGET', 'Final materialized settings.json exceeds 2 MiB budget');
  return normalizedRows;
}

export function parseTableRowsFromGrid(grid) {
  gate(Array.isArray(grid) && grid.length >= 1, 'E_ROSTER_INVALID', 'Empty roster table');
  const headerCells = grid[0].map((c) => String(c ?? '').replace(/^\uFEFF/, '').trim());
  const colIndex = {};
  for (let i = 0; i < headerCells.length; i++) {
    const key = HEADER_ALIASES.get(headerCells[i].toLowerCase()) ?? HEADER_ALIASES.get(headerCells[i]);
    if (key && colIndex[key] === undefined) {
      colIndex[key] = i;
    }
  }
  gate(colIndex.name !== undefined && colIndex.department !== undefined, 'E_ROSTER_INVALID',
    'Roster table must include name/姓名 and department/科室 columns');

  // Trim trailing empty rows only; reject blank separator rows embedded in middle of data (P1-12).
  let lastNonEmpty = grid.length - 1;
  while (lastNonEmpty >= 1) {
    const line = grid[lastNonEmpty];
    if (Array.isArray(line) && !line.every((cell) => String(cell ?? '').trim() === '')) break;
    lastNonEmpty -= 1;
  }

  const out = [];
  for (let r = 1; r <= lastNonEmpty; r++) {
    const line = grid[r];
    gate(Array.isArray(line), 'E_ROSTER_INVALID', `Malformed row ${r + 1}`);
    const isBlank = line.every((cell) => String(cell ?? '').trim() === '');
    gate(!isBlank, 'E_ROSTER_INVALID', `Unexpected blank row at line ${r + 1}`);
    out.push({
      name: String(line[colIndex.name] ?? '').trim(),
      department: String(line[colIndex.department] ?? '').trim(),
      team: colIndex.team !== undefined ? String(line[colIndex.team] ?? '') : '',
      responsibility: colIndex.responsibility !== undefined ? String(line[colIndex.responsibility] ?? '') : '',
    });
  }
  return normalizeRosterRows(out);
}

// Strict XLSX roster loader: single-pass full-archive bounded decompression, duplicate-member guard, encoding-aware Expat DTD/ENTITY guard on ALL XML/rels AND all relationship targets, case-insensitive unique sheet names & all-sheet formula guard (Astra R8 P0-3 / P2-1 & Carbon R8 P1-1 / P2-2).
function parseXlsxRosterViaPython(bytes, vseCoreDir) {
  const py = resolveManagedPython();
  const script = [
    'import io, json, posixpath, sys, zipfile',
    'from xml.etree import ElementTree as ET',
    'from xml.parsers import expat',
    'sys.path.insert(0, sys.argv[1])',
    'from services.xlsx_preview import SNIFF_BYTES, _read_sheet_names_and_paths, _read_workbook_previews',
    'MAX_ENTRIES = 256',
    'MAX_MEMBER_BYTES = 16 * 1024 * 1024',
    'MAX_TOTAL_BYTES = 32 * 1024 * 1024',
    'class _ForbiddenXmlConstruct(Exception):',
    '    pass',
    'def assert_xml_safe_encoding_aware(raw_xml):',
    '    parser = expat.ParserCreate()',
    '    def _forbid(*_args):',
    '        raise _ForbiddenXmlConstruct("E_UNSAFE_XML")',
    '    parser.StartDoctypeDeclHandler = _forbid',
    '    parser.EntityDeclHandler = _forbid',
    '    parser.UnparsedEntityDeclHandler = _forbid',
    '    parser.NotationDeclHandler = _forbid',
    '    try:',
    '        parser.Parse(raw_xml, True)',
    '    except _ForbiddenXmlConstruct:',
    '        sys.stderr.write("E_UNSAFE_XML")',
    '        sys.exit(7)',
    '    except (expat.ExpatError, ValueError):',
    '        sys.stderr.write("E_MALFORMED_XML")',
    '        sys.exit(11)',
    'raw = sys.stdin.buffer.read()',
    'with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:',
    '    infos = zf.infolist()',
    '    if len(infos) > MAX_ENTRIES:',
    '        sys.stderr.write("E_ZIP_BOMB")',
    '        sys.exit(6)',
    '    declared_total = 0',
    '    seen_norm_names = set()',
    '    for info in infos:',
    '        norm_name = posixpath.normpath(info.filename.replace("\\\\", "/")).casefold()',
    '        if norm_name in seen_norm_names:',
    '            sys.stderr.write("E_DUP_MEMBER")',
    '            sys.exit(9)',
    '        seen_norm_names.add(norm_name)',
    '        if info.file_size > MAX_MEMBER_BYTES:',
    '            sys.stderr.write("E_ZIP_BOMB")',
    '            sys.exit(6)',
    '        declared_total += info.file_size',
    '    if declared_total > MAX_TOTAL_BYTES:',
    '        sys.stderr.write("E_ZIP_BOMB")',
    '        sys.exit(6)',
    '    # Bounded single-pass read of EVERY member + encoding-aware Expat DTD/ENTITY guard on all XML/rels BEFORE any ElementTree parse.',
    '    actual_total = 0',
    '    member_bytes = {}',
    '    for info in infos:',
    '        remaining = MAX_TOTAL_BYTES - actual_total',
    '        cap = min(MAX_MEMBER_BYTES, remaining)',
    '        if cap < 0:',
    '            sys.stderr.write("E_ZIP_BOMB")',
    '            sys.exit(6)',
    '        with zf.open(info, "r") as fp:',
    '            chunk = fp.read(cap + 1)',
    '        if len(chunk) > cap:',
    '            sys.stderr.write("E_ZIP_BOMB")',
    '            sys.exit(6)',
    '        actual_total += len(chunk)',
    '        if info.filename.lower().endswith((".xml", ".rels")):',
    '            assert_xml_safe_encoding_aware(chunk)',
    '        member_bytes[info.filename] = chunk',
    '    sheet_pairs_list = list(_read_sheet_names_and_paths(zf))',
    '    if len(sheet_pairs_list) != len({name.casefold() for name, _ in sheet_pairs_list}):',
    '        sys.stderr.write("E_DUP_SHEET")',
    '        sys.exit(8)',
    '    sheet_pairs = dict(sheet_pairs_list)',
    '    if "Roster" not in sheet_pairs:',
    '        sys.stderr.write("E_MISSING_ROSTER_SHEET")',
    '        sys.exit(4)',
    '    ws_paths = {p for _, p in sheet_pairs_list}',
    '    for name in member_bytes:',
    '        low = name.lower()',
    '        if low.startswith("xl/worksheets/") and low.endswith(".xml"):',
    '            ws_paths.add(name)',
    '    ws_roots = {}',
    '    for ws_path in sorted(ws_paths):',
    '        if ws_path not in member_bytes:',
    '            sys.stderr.write("E_MISSING_SHEET_PART")',
    '            sys.exit(10)',
    '        # Unconditionally run encoding-aware Expat DTD/ENTITY guard on EVERY parsed worksheet regardless of suffix (Astra R8 P0-3 / Carbon R8 P1-1).',
    '        assert_xml_safe_encoding_aware(member_bytes[ws_path])',
    '        root = ET.fromstring(member_bytes[ws_path])',
    '        ws_roots[ws_path] = root',
    '        for elem in root.iter():',
    '            if elem.tag.endswith("}f") or elem.tag == "f":',
    '                sys.stderr.write("E_FORMULA_CELL")',
    '                sys.exit(3)',
    '    roster_xml = ws_roots[sheet_pairs["Roster"]]',
    '    non_empty_row_nums = []',
    '    for row_el in roster_xml.iter():',
    '        if not (row_el.tag.endswith("}row") or row_el.tag == "row"):',
    '            continue',
    '        r_attr = row_el.attrib.get("r", "")',
    '        r_num = int(r_attr) if r_attr.isdigit() else (len(non_empty_row_nums) + 1)',
    '        has_text = any((el.text or "").strip() for el in row_el.iter() if el.tag.endswith(("}t", "}v")) or el.tag in ("t", "v"))',
    '        if has_text:',
    '            non_empty_row_nums.append(r_num)',
    '    if non_empty_row_nums:',
    '        for expected_idx, actual_r in enumerate(non_empty_row_nums, start=1):',
    '            if actual_r != expected_idx:',
    '                sys.stderr.write("E_SPARSE_BLANK_ROW")',
    '                sys.exit(5)',
    'previews = _read_workbook_previews(io.BytesIO(raw), bytes(raw[:SNIFF_BYTES]), len(raw), max_rows=10005, max_columns=16)',
    'by_name = {p.sheet_name: p for p in previews}',
    'target_prev = by_name.get("Roster")',
    'if target_prev is None:',
    '    sys.exit(4)',
    'if target_prev.truncated:',
    '    sys.stderr.write("E_TRUNCATED")',
    '    sys.exit(2)',
    'meta = {}',
    'meta_prev = by_name.get("_vse_meta")',
    'if meta_prev is not None:',
    '    for row in meta_prev.rows:',
    '        if len(row) >= 2 and row[0]: meta[str(row[0])] = "" if row[1] is None else str(row[1])',
    'print(json.dumps({"rows": target_prev.rows, "meta": meta, "sheet": target_prev.sheet_name}, ensure_ascii=True))',
  ].join('\n');

  const res = spawnSync(py, ['-B', '-P', '-c', script, vseCoreDir], {
    input: bytes,
    encoding: 'utf8',
    env: buildIsolatedPythonEnv(vseCoreDir),
    timeout: 30_000,
    maxBuffer: 16 * 1024 * 1024,
    windowsHide: true,
  });
  if (res.status === 2) fail('E_ROSTER_TRUNCATED', 'Roster workbook exceeded row/column preview limit (truncated)');
  if (res.status === 3) fail('E_ROSTER_FORMULA_FORBIDDEN', 'Formula cells are forbidden in roster workbook');
  if (res.status === 4) fail('E_ROSTER_MISSING_SHEET', 'Roster workbook must contain a worksheet named Roster');
  if (res.status === 5) fail('E_ROSTER_BLANK_ROW', 'Sparse blank row detected inside Roster worksheet');
  if (res.status === 6) fail('E_ROSTER_BUDGET', 'Roster workbook exceeded decompressed member or total size budget');
  if (res.status === 7) fail('E_ROSTER_INVALID', 'Unsafe XML DOCTYPE/ENTITY construct forbidden in roster workbook');
  if (res.status === 8) fail('E_ROSTER_INVALID', 'Duplicate worksheet name forbidden in roster workbook');
  if (res.status === 9) fail('E_ROSTER_INVALID', 'Duplicate archive member path forbidden in roster workbook');
  if (res.status === 10) fail('E_ROSTER_INVALID', 'Referenced worksheet member is missing from roster workbook');
  if (res.status === 11) fail('E_ROSTER_INVALID', 'Malformed, unsupported-encoding, or truncated XML inside roster workbook');
  gate(res.status === 0, 'E_ROSTER_INVALID', 'Failed to read roster xlsx via stateless Python');
  const parsed = JSON.parse(res.stdout);
  let embeddedRev = null;
  if (parsed.meta && Object.prototype.hasOwnProperty.call(parsed.meta, 'base_revision')) {
    const rawRev = String(parsed.meta.base_revision ?? '').trim();
    gate(/^[1-9]\d*$/.test(rawRev), 'E_ROSTER_INVALID', 'Corrupt base_revision inside XLSX _vse_meta');
    embeddedRev = Number(rawRev);
  }
  return {
    rows: parseTableRowsFromGrid(parsed.rows),
    embeddedBaseRevision: embeddedRev,
    metaSource: embeddedRev !== null ? 'xlsx:_vse_meta' : null,
  };
}

function readCompanionCsvMetaRevision(csvPath) {
  const dir = path.dirname(path.resolve(csvPath));
  const stem = path.parse(csvPath).name;
  const metaPath = path.join(dir, `${stem}_meta.json`);
  if (!existsSync(metaPath)) return null;
  let parsed;
  try {
    parsed = JSON.parse(readExistingFileUtf8Safe(metaPath, 64 * 1024));
  } catch {
    fail('E_ROSTER_INVALID', 'Companion roster *_meta.json is corrupt or encrypted');
  }
  gate(
    parsed && typeof parsed === 'object' && parsed.dataset === ROSTER_DATASET
      && Number.isInteger(parsed.base_revision) && parsed.base_revision >= 1,
    'E_ROSTER_INVALID',
    'Companion roster *_meta.json has invalid dataset or base_revision',
  );
  return parsed.base_revision;
}

export function loadRosterFile(filePath, { vseCoreDir = null } = {}) {
  const { bytes } = readLocalFile(filePath, ROSTER_FILE_BUDGET);
  assertPlainBytes(bytes);
  const ext = path.extname(filePath).toLowerCase();
  if (ext === '.xlsx' || hasPrefix(bytes, ZIP_HEADER)) {
    const coreDir = resolveVseCoreDir(vseCoreDir);
    return parseXlsxRosterViaPython(bytes, coreDir);
  }
  const grid = parseRfc4180Csv(bytes, { maxRows: ROSTER_MAX_ROWS, unguardFormula: true });
  const companionRev = readCompanionCsvMetaRevision(filePath);
  return {
    rows: parseTableRowsFromGrid(grid),
    embeddedBaseRevision: companionRev,
    metaSource: companionRev !== null ? 'csv:companion_meta' : null,
  };
}

export function seedRosterIfEmpty(db, { vseCoreDir = null, seedFilePath = null, actor = 'init' } = {}) {
  const current = getCurrentRosterState(db);
  if (current.revision > 0) {
    return { seeded: false, ...current };
  }
  const coreDir = resolveVseCoreDir(vseCoreDir);
  const candidates = seedFilePath
    ? [seedFilePath]
    : [
      path.join(coreDir, '_vse_agent_sign', 'seeds', 'roster.csv'),
      path.join(coreDir, 'plugins', 'sign_daily', 'seeds', 'roster.csv'),
    ];
  const chosen = candidates.find((p) => existsSync(p));
  gate(chosen, 'E_ROSTER_SEED_MISSING', 'Authoritative roster seed CSV not found');
  const loaded = loadRosterFile(chosen, { vseCoreDir: coreDir });
  const rows = validateRosterAgainstAuthoritativeSettings(loaded.rows, 1, coreDir);
  const digest = rowsDigest(rows);
  const nowIso = new Date().toISOString();

  withImmediateTx(db, () => {
    const again = db.prepare('SELECT revision FROM config_revisions WHERE dataset = ? LIMIT 1').get(ROSTER_DATASET);
    if (again) return;
    db.prepare('DELETE FROM roster_entries').run();
    const ins = db.prepare(
      'INSERT INTO roster_entries(name, department, team, responsibility, updated_revision) VALUES (?, ?, ?, ?, 1)',
    );
    for (const r of rows) ins.run(r.name, r.department, r.team, r.responsibility);
    db.prepare(
      `INSERT INTO config_revisions(dataset, revision, sha256, row_count, payload_json, diff_json, actor, note, created_at)
       VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?)`,
    ).run(
      ROSTER_DATASET,
      digest,
      rows.length,
      JSON.stringify(rows),
      JSON.stringify({ added: rows.length, updated: 0, removed: 0 }),
      redactSensitiveText(actor),
      'initial_seed',
      nowIso,
    );
    appendAudit(db, {
      action: 'roster.seed',
      actor,
      target: ROSTER_DATASET,
      status: 'ok',
      detail: { revision: 1, rowCount: rows.length, sha256: digest },
    });
  });

  return { seeded: true, ...getCurrentRosterState(db) };
}

export function exportRosterTemplate(db, { format = 'xlsx', outDir, fileName = null } = {}) {
  // Atomic single read snapshot so revision, sha256, and rows are guaranteed consistent (P1-11).
  const state = getCurrentRosterState(db);
  gate(state.revision >= 1, 'E_ROSTER_NOT_INITIALIZED', 'Roster has not been seeded yet');
  const fmt = String(format).toLowerCase();
  gate(fmt === 'xlsx' || fmt === 'csv', 'E_INVALID_FORMAT', 'Format must be xlsx or csv');

  const dataRows = state.rows.map((r) => [r.name, r.department, r.team, r.responsibility]);
  if (fmt === 'xlsx') {
    const targetName = fileName || `roster_rev${state.revision}.xlsx`;
    const xlsxBytes = buildPlainXlsx([
      { name: 'Roster', rows: [TEMPLATE_HEADERS, ...dataRows] },
      {
        name: '_vse_meta',
        rows: [
          ['key', 'value'],
          ['dataset', ROSTER_DATASET],
          ['base_revision', String(state.revision)],
          ['sha256', state.sha256],
          ['row_count', String(state.rowCount)],
        ],
      },
    ]);
    const fileRec = writePlainAtomicFile(outDir, targetName, xlsxBytes);
    return {
      format: 'xlsx',
      baseRevision: state.revision,
      rowCount: state.rowCount,
      sha256: state.sha256,
      file: fileRec,
    };
  }

  const targetName = fileName || `roster_rev${state.revision}.csv`;
  const csvBytes = encodeUtf8BomCsv(TEMPLATE_HEADERS, dataRows, { guardFormula: true });
  const fileRec = writePlainAtomicFile(outDir, targetName, csvBytes);
  const metaName = `${path.parse(targetName).name}_meta.json`;
  const metaRec = writePlainAtomicFile(
    outDir,
    metaName,
    JSON.stringify({
      dataset: ROSTER_DATASET,
      base_revision: state.revision,
      sha256: state.sha256,
      row_count: state.rowCount,
      encoding: 'utf-8-bom',
      formula_guard: 'reversible-leading-apostrophe',
    }, null, 2) + '\n',
  );
  return {
    format: 'csv',
    encoding: 'utf-8-bom',
    baseRevision: state.revision,
    rowCount: state.rowCount,
    sha256: state.sha256,
    file: fileRec,
    metaFile: metaRec,
  };
}

export function computeRosterDiff(currentRows, candidateRows) {
  const curMap = new Map(currentRows.map((r) => [r.name, r]));
  const nextMap = new Map(candidateRows.map((r) => [r.name, r]));
  const added = [];
  const updated = [];
  const removed = [];
  let unchangedCount = 0;

  for (const [name, nextRow] of nextMap.entries()) {
    const prev = curMap.get(name);
    if (!prev) {
      added.push(nextRow);
      continue;
    }
    const changedFields = [];
    for (const field of ['department', 'team', 'responsibility']) {
      if (prev[field] !== nextRow[field]) {
        changedFields.push({ field, before: prev[field], after: nextRow[field] });
      }
    }
    if (changedFields.length > 0) {
      updated.push({ name, changes: changedFields });
    } else {
      unchangedCount += 1;
    }
  }
  for (const [name, prevRow] of curMap.entries()) {
    if (!nextMap.has(name)) removed.push(prevRow);
  }
  return {
    added,
    updated,
    removed,
    addedCount: added.length,
    updatedCount: updated.length,
    removedCount: removed.length,
    unchangedCount,
    hasChanges: added.length > 0 || updated.length > 0 || removed.length > 0,
  };
}

export function computePreviewToken({ baseRevision, candidateSha256, addedCount, updatedCount, removedCount }) {
  return sha256(Buffer.from(JSON.stringify({
    dataset: ROSTER_DATASET,
    baseRevision: Number(baseRevision),
    candidateSha256: String(candidateSha256),
    addedCount: Number(addedCount),
    updatedCount: Number(updatedCount),
    removedCount: Number(removedCount),
  }), 'utf8'));
}

function parseStrictPositiveRev(value, label) {
  if (typeof value === 'number') {
    gate(Number.isInteger(value) && value >= 1, 'E_CAS_CONFLICT', `Invalid ${label}`);
    return value;
  }
  if (typeof value === 'string' && /^[1-9]\d*$/.test(value.trim())) {
    return Number(value.trim());
  }
  fail('E_CAS_CONFLICT', `Invalid ${label}; must be positive integer`);
}

function resolveBoundBaseRevision(explicitBase, embeddedBase) {
  const hasExplicit = explicitBase !== null && explicitBase !== undefined;
  const parsedExplicit = hasExplicit ? parseStrictPositiveRev(explicitBase, 'explicit base_revision') : null;
  const hasEmbedded = embeddedBase !== null && embeddedBase !== undefined;
  const parsedEmbedded = hasEmbedded ? parseStrictPositiveRev(embeddedBase, 'embedded base_revision') : null;
  if (parsedExplicit !== null && parsedEmbedded !== null && parsedExplicit !== parsedEmbedded) {
    fail('E_CAS_CONFLICT', `Explicit base_revision ${parsedExplicit} disagrees with template embedded base_revision ${parsedEmbedded}`);
  }
  const effective = parsedExplicit !== null ? parsedExplicit : parsedEmbedded;
  gate(effective !== null && Number.isInteger(effective) && effective >= 1,
    'E_CAS_CONFLICT', 'Valid base_revision is required for CAS operation');
  return effective;
}

export function previewRosterDiff(db, { inputPath, baseRevision = null, vseCoreDir = null } = {}) {
  const coreDir = resolveVseCoreDir(vseCoreDir);
  const current = getCurrentRosterState(db);
  const loaded = loadRosterFile(inputPath, { vseCoreDir: coreDir });
  const candidateRows = validateRosterAgainstAuthoritativeSettings(loaded.rows, current.revision + 1, coreDir);
  const effectiveBase = resolveBoundBaseRevision(baseRevision, loaded.embeddedBaseRevision);
  const diff = computeRosterDiff(current.rows, candidateRows);
  const candidateSha = rowsDigest(candidateRows);
  const conflict = effectiveBase !== current.revision;
  const previewToken = conflict ? null : computePreviewToken({
    baseRevision: effectiveBase,
    candidateSha256: candidateSha,
    addedCount: diff.addedCount,
    updatedCount: diff.updatedCount,
    removedCount: diff.removedCount,
  });
  return {
    dataset: ROSTER_DATASET,
    currentRevision: current.revision,
    baseRevision: effectiveBase,
    embeddedBaseRevision: loaded.embeddedBaseRevision,
    conflict,
    candidateRowCount: candidateRows.length,
    candidateSha256: candidateSha,
    previewToken,
    diff,
  };
}

export function commitRosterChanges(db, {
  inputPath,
  baseRevision = null,
  previewToken = null,
  allowEmpty = false,
  actor = 'human',
  note = '',
  vseCoreDir = null,
} = {}) {
  const coreDir = resolveVseCoreDir(vseCoreDir);
  gate(!containsSensitiveCredentialPattern(note), 'E_SENSITIVE_INPUT', 'Credential pattern forbidden in note');
  const safeNote = redactSensitiveText(note ?? '');
  const safeActor = redactSensitiveText(actor ?? 'human');

  const loaded = loadRosterFile(inputPath, { vseCoreDir: coreDir });
  const expectedBase = resolveBoundBaseRevision(baseRevision, loaded.embeddedBaseRevision);
  if (loaded.rows.length === 0) {
    gate(allowEmpty === true, 'E_EMPTY_ROSTER_CONFIRM_REQUIRED', 'Clearing roster to 0 rows requires explicit allowEmpty=true');
  }
  const candidateRows = validateRosterAgainstAuthoritativeSettings(loaded.rows, expectedBase + 1, coreDir);
  const candidateSha = rowsDigest(candidateRows);

  let conflictDetail = null;
  let previewError = null;
  const committed = withImmediateTx(db, () => {
    const current = readRosterStateInCurrentTx(db);
    if (current.revision !== expectedBase) {
      conflictDetail = { expectedBase, currentRevision: current.revision };
      return null;
    }
    const diff = computeRosterDiff(current.rows, candidateRows);
    const expectedToken = computePreviewToken({
      baseRevision: expectedBase,
      candidateSha256: candidateSha,
      addedCount: diff.addedCount,
      updatedCount: diff.updatedCount,
      removedCount: diff.removedCount,
    });
    if (previewToken === null || previewToken === undefined || String(previewToken).trim() === '') {
      previewError = 'missing';
      return null;
    }
    if (String(previewToken).trim() !== expectedToken) {
      previewError = 'mismatch';
      return null;
    }

    const nextRevision = current.revision + 1;
    const nowIso = new Date().toISOString();

    db.prepare('DELETE FROM roster_entries').run();
    const ins = db.prepare(
      'INSERT INTO roster_entries(name, department, team, responsibility, updated_revision) VALUES (?, ?, ?, ?, ?)',
    );
    for (const r of candidateRows) ins.run(r.name, r.department, r.team, r.responsibility, nextRevision);

    const diffSummary = {
      addedCount: diff.addedCount,
      updatedCount: diff.updatedCount,
      removedCount: diff.removedCount,
      unchangedCount: diff.unchangedCount,
    };
    db.prepare(
      `INSERT INTO config_revisions(dataset, revision, sha256, row_count, payload_json, diff_json, actor, note, created_at)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
    ).run(
      ROSTER_DATASET,
      nextRevision,
      candidateSha,
      candidateRows.length,
      JSON.stringify(candidateRows),
      JSON.stringify(diffSummary),
      safeActor,
      safeNote,
      nowIso,
    );
    appendAudit(db, {
      action: 'roster.commit',
      actor: safeActor,
      target: ROSTER_DATASET,
      status: 'ok',
      detail: { baseRevision: expectedBase, revision: nextRevision, ...diffSummary, sha256: candidateSha },
    });
    return {
      dataset: ROSTER_DATASET,
      previousRevision: current.revision,
      revision: nextRevision,
      rowCount: candidateRows.length,
      sha256: candidateSha,
      previewToken: expectedToken,
      diff,
    };
  });

  if (conflictDetail) {
    appendAuditBestEffort(db, {
      action: 'roster.commit_rejected',
      actor: safeActor,
      target: ROSTER_DATASET,
      status: 'blocked',
      code: 'E_CAS_CONFLICT',
      detail: conflictDetail,
    });
    fail('E_CAS_CONFLICT', `Stale base_revision ${conflictDetail.expectedBase}; current revision is ${conflictDetail.currentRevision}`, conflictDetail);
  }
  if (previewError) {
    const code = previewError === 'missing' ? 'E_PREVIEW_TOKEN_REQUIRED' : 'E_PREVIEW_MISMATCH';
    appendAuditBestEffort(db, {
      action: 'roster.commit_rejected',
      actor: safeActor,
      target: ROSTER_DATASET,
      status: 'blocked',
      code,
      detail: { expectedBase },
    });
    fail(
      code,
      previewError === 'missing'
        ? 'previewToken is required; run roster diff first and pass its previewToken'
        : 'previewToken does not match current candidate diff; re-run roster diff',
    );
  }
  return committed;
}

export function rollbackRosterToRevision(db, {
  targetRevision,
  baseRevision,
  actor = 'human',
  note = '',
  vseCoreDir = null,
} = {}) {
  const target = Number(targetRevision);
  const expectedBase = Number(baseRevision);
  gate(Number.isInteger(target) && target >= 1, 'E_ROSTER_INVALID', 'Invalid targetRevision');
  gate(Number.isInteger(expectedBase) && expectedBase >= 1, 'E_CAS_CONFLICT', 'Valid baseRevision required');
  gate(!containsSensitiveCredentialPattern(note), 'E_SENSITIVE_INPUT', 'Credential pattern forbidden in note');
  const safeActor = redactSensitiveText(actor ?? 'human');
  const safeNote = redactSensitiveText(note || `rollback_to_rev_${target}`);

  // Pre-read & validate rollback candidate against authoritative settings & 2 MiB UTF-8 budget with nextRevision (Astra R5 P1-7).
  const preState = getCurrentRosterState(db);
  if (preState.revision !== expectedBase) {
    fail('E_CAS_CONFLICT', `Stale base_revision ${expectedBase}; current revision is ${preState.revision}`);
  }
  const histPre = db.prepare(
    'SELECT payload_json, sha256 FROM config_revisions WHERE dataset = ? AND revision = ?',
  ).get(ROSTER_DATASET, target);
  gate(histPre, 'E_REVISION_NOT_FOUND', `Roster revision ${target} not found`);
  const parsedHistRows = normalizeRosterRows(JSON.parse(histPre.payload_json));
  const candidateNextRevision = expectedBase + 1;
  const validatedRows = validateRosterAgainstAuthoritativeSettings(
    parsedHistRows,
    candidateNextRevision,
    vseCoreDir,
  );

  return withImmediateTx(db, () => {
    const current = readRosterStateInCurrentTx(db);
    if (current.revision !== expectedBase) {
      fail('E_CAS_CONFLICT', `Stale base_revision ${expectedBase}; current revision is ${current.revision}`);
    }
    const nextRevision = current.revision + 1;
    const finalPayload = buildExternalConfigPayloadFromRosterState({ revision: nextRevision, rows: validatedRows });
    const finalBytes = Buffer.byteLength(JSON.stringify(finalPayload) + '\n', 'utf8');
    gate(finalBytes <= SETTINGS_JSON_MAX_BYTES, 'E_ROSTER_BUDGET', 'Rollback settings.json exceeds 2 MiB budget');

    const diff = computeRosterDiff(current.rows, validatedRows);
    const digest = rowsDigest(validatedRows);
    const nowIso = new Date().toISOString();

    db.prepare('DELETE FROM roster_entries').run();
    const ins = db.prepare(
      'INSERT INTO roster_entries(name, department, team, responsibility, updated_revision) VALUES (?, ?, ?, ?, ?)',
    );
    for (const r of validatedRows) ins.run(r.name, r.department, r.team, r.responsibility, nextRevision);

    db.prepare(
      `INSERT INTO config_revisions(dataset, revision, sha256, row_count, payload_json, diff_json, actor, note, created_at)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
    ).run(
      ROSTER_DATASET,
      nextRevision,
      digest,
      validatedRows.length,
      JSON.stringify(validatedRows),
      JSON.stringify({
        rollbackTo: target,
        addedCount: diff.addedCount,
        updatedCount: diff.updatedCount,
        removedCount: diff.removedCount,
      }),
      safeActor,
      safeNote,
      nowIso,
    );
    appendAudit(db, {
      action: 'roster.rollback',
      actor: safeActor,
      target: ROSTER_DATASET,
      status: 'ok',
      detail: { baseRevision: expectedBase, rollbackTo: target, revision: nextRevision, sha256: digest },
    });
    return {
      dataset: ROSTER_DATASET,
      rolledBackTo: target,
      revision: nextRevision,
      rowCount: validatedRows.length,
      sha256: digest,
      diff,
    };
  });
}

// Once initialized (revision >= 1), ALWAYS emit mode='replace' even when roster is intentionally empty (P1-10).
export function buildExternalConfigPayloadFromRosterState(state) {
  return {
    version: 1,
    revision: Number(state.revision),
    roster: {
      mode: Number(state.revision) >= 1 ? 'replace' : 'overlay',
      rows: (state.rows ?? []).map((r) => ({
        name: r.name,
        department: r.department,
        deleted: false,
      })),
    },
    rules: { mode: 'overlay', rows: [] },
    vocabulary: null,
    personAreas: {},
    areaNames: {},
  };
}

export function buildExternalConfigPayloadFromDb(db) {
  return buildExternalConfigPayloadFromRosterState(getCurrentRosterState(db));
}
