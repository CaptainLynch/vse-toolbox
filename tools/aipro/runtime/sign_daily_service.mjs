// M2 iBOM/TDC 47 列签署日报闭环：单次读固定字节、纯内存管道零 TEMP、全量责任人/逾期投影、默认 8 件套 verifyFullSignBundle 与两阶段持久发布（P1-1/3/4/5/13/P2-2）。
import { spawnSync } from 'node:child_process';
import { randomBytes, randomUUID } from 'node:crypto';
import { existsSync, lstatSync } from 'node:fs';
import path from 'node:path';

import {
  assertSafeDirChain,
  assertSafeFileName,
  buildIsolatedPythonEnv,
  cleanupPrivateTempDir,
  createPrivateTempDir,
  decodeAndVerifyFile,
  ensureLocalDirectory,
  readLocalFile,
  resolveManagedPython,
  sha256,
  verifyFullSignBundle,
} from '../vse_runtime.mjs';
import {
  acquireLease,
  appendAudit,
  assertLeaseHeldInTx,
  makeUniqueLeaseOwner,
  reconcilePendingPublications,
  releaseLease,
  withImmediateTx,
} from './db.mjs';
import { assertBreakerReady, normalizeSite } from './auth_breaker.mjs';
import {
  SNAPSHOT_OWNER_MARKER,
  ZIP_HEADER,
  assertPlainBytes,
  buildPlainXlsx,
  cleanupOwnedSnapshotDirSafe,
  fail,
  gate,
  promoteStagedDir,
  readSnapshotDirOwner,
  resolveVseCoreDir,
  stagePlainDir,
  writePlainAtomicFile,
  xmlEscape,
} from './io_safe.mjs';
import {
  buildExternalConfigPayloadFromRosterState,
  getCurrentRosterState,
} from './roster_cas.mjs';

export const DASHBOARD_MAX_BYTES = 400 * 1024; // 409,600 bytes hard ceiling (Q5)
const INPUT_BUDGET_BYTES = 32 * 1024 * 1024;
const REPORT_TAIL_HEADERS = [
  '流程名', '流水单号', '发布属性', '申请人', '部门', '申请日期', '项目/车型',
  '零件号', '数模号', '零件名称', '数量', '重量（单件）', '零件合计', '版本号',
  '对应IA号', 'EWO/SOR号', '最新审批记录', '造型', '总体工程', 'CAE', '整车性能',
  '车身', '内外饰', '底盘', '动力', '空调电子', '尺寸工程', '冲压', '车身制造',
  '涂装', '总装', '新能源', '感知质量', '造型专家审核', 'NVH', '加签人员',
  '设计工程师', '主任工程师', '专家/经理', '首席/总监', '应签人数', '已签人数',
  '未签人数', '签署率', '待审批人员', '状态',
];
export const IBOM_47_HEADERS = ['序号', ...REPORT_TAIL_HEADERS];
export const TDC_47_HEADERS = ['实例号', ...REPORT_TAIL_HEADERS];

const FORBIDDEN_DASHBOARD_PATTERNS = [
  /https?:\/\//i,
  /\blocalStorage\b/i,
  /\bsessionStorage\b/i,
  /\bindexedDB\b/i,
  /\bfetch\s*\(/i,
  /\bXMLHttpRequest\b/i,
  /\bURL\.createObjectURL\b/i,
  /\sdownload(?:=|\s|>)/i,
];

function exactHeaders(actual, expected) {
  return Array.isArray(actual) && actual.length === expected.length
    && expected.every((h, idx) => actual[idx] === h);
}

export function classifySignWorkbookHeaders(headers) {
  gate(Array.isArray(headers) && headers.length > 0, 'E_WORKBOOK_HEADERS', 'Empty workbook header row');
  if (headers.length === 48 && headers[47] === '来源系统'
      && (exactHeaders(headers.slice(0, 47), IBOM_47_HEADERS) || exactHeaders(headers.slice(0, 47), TDC_47_HEADERS))) {
    fail(
      'E_MERGED_SUMMARY',
      'Rejected 48-column merged summary workbook; supply Stage-1 single-source 47-column iBOM or TDC export instead',
    );
  }
  if (exactHeaders(headers, IBOM_47_HEADERS)) return 'ibom';
  if (exactHeaders(headers, TDC_47_HEADERS)) return 'tdc';
  fail('E_WORKBOOK_HEADERS', `Unsupported workbook header signature (columns=${headers.length})`);
}

// Inspect already-loaded immutable Buffer (zero second file read, P1-3).
export function inspectSignWorkbookBytes(bytes, fileName, { vseCoreDir = null } = {}) {
  assertPlainBytes(bytes, ZIP_HEADER, 'E_WORKBOOK_FORMAT');
  const coreDir = resolveVseCoreDir(vseCoreDir);
  const py = resolveManagedPython();
  const script = [
    'import json, sys',
    'sys.path.insert(0, sys.argv[1])',
    'from services.xlsx_preview import read_xlsx_header_row_bytes',
    'header, extra = read_xlsx_header_row_bytes(sys.stdin.buffer.read(), max_columns=48)',
    'while header and header[-1] in (None, ""): header.pop()',
    'print(json.dumps({"header": header, "extra": bool(extra)}, ensure_ascii=True))',
  ].join('\n');

  const res = spawnSync(py, ['-B', '-P', '-c', script, coreDir], {
    input: bytes,
    encoding: 'utf8',
    env: buildIsolatedPythonEnv(coreDir),
    timeout: 25_000,
    maxBuffer: 128 * 1024,
    windowsHide: true,
  });
  gate(res.status === 0, 'E_WORKBOOK_FORMAT', 'Failed to inspect workbook headers via services.xlsx_preview');
  const parsed = JSON.parse(res.stdout);
  gate(!parsed.extra, 'E_WORKBOOK_HEADERS', 'Unexpected non-blank cell beyond column 48');
  const sourceSystem = classifySignWorkbookHeaders(parsed.header);
  return {
    sourceSystem,
    columns: parsed.header.length,
    sha256: sha256(bytes),
    bytesLength: bytes.length,
    fileName,
  };
}

export function inspectSignWorkbookHeader(filePath, { vseCoreDir = null } = {}) {
  const { bytes } = readLocalFile(filePath, INPUT_BUDGET_BYTES);
  return {
    ...inspectSignWorkbookBytes(bytes, path.basename(filePath), { vseCoreDir }),
    bytes,
  };
}

const METRIC_COUNTS = ['flows', 'parts', 'complete', 'locked', 'countersignDone'];
const METRIC_RATES = ['countersignRate', 'totalRate', 't2Rate'];
const RATE_STR_RE = /^[-+]?\d+(?:\.\d)?$/;

function assertMetricGroup(group, label) {
  gate(group && typeof group === 'object', 'E_SUMMARY_SCHEMA', `Missing summary.${label}`);
  for (const key of METRIC_COUNTS) {
    gate(Number.isInteger(group[key]) && group[key] >= 0, 'E_SUMMARY_SCHEMA', `Missing or invalid summary.${label}.${key}`);
  }
  for (const key of METRIC_RATES) {
    gate(Object.prototype.hasOwnProperty.call(group, key), 'E_SUMMARY_SCHEMA', `Missing key summary.${label}.${key}`);
    const val = group[key];
    gate(val === null || (typeof val === 'string' && RATE_STR_RE.test(val)),
      'E_SUMMARY_SCHEMA', `Invalid rate format summary.${label}.${key}`);
  }
}

// Strict shared KPI projection matching services/agent_cli/sign_daily.py:_metrics (P1-4).
export function extractStrictSignMetrics(reportData, fullOverdueItems = null) {
  const total = reportData?.summary?.total;
  const lc = reportData?.summary?.longCycle;
  assertMetricGroup(total, 'total');
  assertMetricGroup(lc, 'longCycle');
  const overdueCount = Array.isArray(fullOverdueItems)
    ? fullOverdueItems.length
    : (Array.isArray(reportData?.overdueItems) ? reportData.overdueItems.length : 0);
  return {
    totalFlows: total.flows,
    totalParts: total.parts,
    totalComplete: total.complete,
    totalPending: Math.max(0, total.flows - total.complete),
    totalLocked: total.locked,
    totalCountersignDone: total.countersignDone,
    totalRate: total.totalRate,
    countersignRate: total.countersignRate,
    t2Rate: total.t2Rate,
    lcFlows: lc.flows,
    lcParts: lc.parts,
    lcComplete: lc.complete,
    lcPending: Math.max(0, lc.flows - lc.complete),
    lcLocked: lc.locked,
    lcCountersignDone: lc.countersignDone,
    lcTotalRate: lc.totalRate,
    overdueCount,
  };
}

export function assertDashboardPolicy(htmlText) {
  const buf = Buffer.from(String(htmlText), 'utf8');
  gate(buf.length <= DASHBOARD_MAX_BYTES, 'E_DASHBOARD_BUDGET', `Dashboard HTML exceeds 400 KiB (${buf.length} bytes)`);
  for (const re of FORBIDDEN_DASHBOARD_PATTERNS) {
    gate(!re.test(htmlText), 'E_DASHBOARD_POLICY', `Dashboard violated offline generative-ui policy: ${re}`);
  }
  return { bytes: buf.length, sha256: sha256(buf) };
}

export function buildSignDashboardHtml(reportData, {
  sourceSystem,
  fullOwnerGroups = null,
  fullOverdueItems = null,
  detailsFileName = 'details.xlsx',
} = {}) {
  const project = String(reportData?.project ?? '未指定项目');
  const businessDate = String(reportData?.businessDate ?? '');
  const m = extractStrictSignMetrics(reportData, fullOverdueItems);
  const ownerGroups = Array.isArray(fullOwnerGroups)
    ? fullOwnerGroups
    : (Array.isArray(reportData?.ownerGroups) ? reportData.ownerGroups : []);
  const overdueItems = Array.isArray(fullOverdueItems)
    ? fullOverdueItems
    : (Array.isArray(reportData?.overdueItems) ? reportData.overdueItems : []);

  const areaCounts = new Map();
  const focusRows = [];
  for (const grp of ownerGroups) {
    const area = String(grp.area || '未分组');
    areaCounts.set(area, (areaCounts.get(area) ?? 0) + Number(grp.flowCount ?? 0));
    for (const item of (grp.items ?? [])) {
      focusRows.push({
        serial: String(item.serial ?? ''),
        owner: String(grp.owner ?? ''),
        area,
        stage: String(item.stage ?? ''),
        days: item.days === null || item.days === undefined ? 0 : Number(item.days),
        tag: item.external ? '外部会签' : (item.returned ? '退回' : (item.addSign ? '加签' : '正常')),
      });
    }
  }
  if (focusRows.length === 0 && overdueItems.length > 0) {
    for (const item of overdueItems) {
      focusRows.push({
        serial: String(item.serial ?? ''),
        owner: '-',
        area: '逾期清单',
        stage: String(item.stage ?? ''),
        days: Number(item.days ?? 0),
        tag: '逾期',
      });
    }
  }
  focusRows.sort((a, b) => (b.days - a.days) || a.serial.localeCompare(b.serial));
  const top100 = focusRows.slice(0, 100);

  const areaBars = [...areaCounts.entries()]
    .sort((a, b) => (b[1] - a[1]) || a[0].localeCompare(b[0]))
    .slice(0, 12);
  const maxBar = Math.max(1, ...areaBars.map(([, count]) => count));
  const svgHeight = Math.max(48, areaBars.length * 32 + 12);
  const svgBars = areaBars.length > 0
    ? areaBars.map(([area, count], idx) => {
      const y = idx * 32 + 6;
      const w = Math.max(10, Math.round((count / maxBar) * 390));
      return `<text x="4" y="${y + 16}">${xmlEscape(area.slice(0, 14))}</text>`
        + `<rect x="135" y="${y}" width="${w}" height="20" rx="4"></rect>`
        + `<text x="${145 + w}" y="${y + 16}">${count}</text>`;
    }).join('')
    : '<text x="12" y="28">当前无待签科室积压</text>';

  const areaOptions = [...new Set(top100.map((r) => r.area))]
    .map((area) => `<option value="${xmlEscape(area)}">${xmlEscape(area)}</option>`)
    .join('');

  const tableRows = top100.map((row) => (
    `<tr data-area="${xmlEscape(row.area)}" data-tag="${xmlEscape(row.tag)}">`
    + `<td>${xmlEscape(row.serial)}</td>`
    + `<td>${xmlEscape(row.owner)}</td>`
    + `<td>${xmlEscape(row.area)}</td>`
    + `<td>${xmlEscape(row.stage)}</td>`
    + `<td>${row.days}</td>`
    + `<td>${xmlEscape(row.tag)}</td></tr>`
  )).join('');

  const html = '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
    + '<meta name="viewport" content="width=device-width,initial-scale=1">'
    + `<title>3D单签署看板 - ${xmlEscape(project)}</title>`
    + '<style>'
    + ':root{--bg:#eef3f9;--card:#fff;--fg:#14243b;--muted:#586a82;--bar:#176576;--border:#dce5ef}'
    + 'body.slate{--bg:#f4f5f7;--bar:#334155}body.emerald{--bg:#eef7f3;--bar:#0f766e}'
    + 'body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,sans-serif}'
    + 'main{max-width:980px;margin:auto;padding:20px}h1{margin:0 0 6px;font-size:20px}'
    + '.meta{color:var(--muted);margin:0 0 16px;font-size:13px}'
    + '.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-bottom:16px}'
    + '.kpi{background:var(--card);border:1px solid var(--border);border-radius:10px;padding:12px}'
    + '.kpi .n{font-size:22px;font-weight:700}.kpi .l{color:var(--muted);font-size:12px}'
    + 'section{background:var(--card);border:1px solid var(--border);border-radius:12px;padding:16px;margin-bottom:14px}'
    + 'svg{display:block;width:100%;height:auto}rect{fill:var(--bar)}text{fill:var(--fg);font:13px system-ui,sans-serif}'
    + '.controls{display:flex;flex-wrap:wrap;gap:12px;align-items:center;margin-bottom:10px}'
    + 'select{font:inherit;padding:4px 8px;border:1px solid var(--border);border-radius:6px}'
    + 'table{border-collapse:collapse;width:100%}th,td{padding:7px 8px;text-align:left;border-bottom:1px solid var(--border)}'
    + 'th{font-weight:600;color:var(--muted)}a{color:var(--bar)}'
    + '</style><main>'
    + `<h1>3D 单签署进度看板 · ${xmlEscape(project)}</h1>`
    + `<p class="meta">业务日：${xmlEscape(businessDate)} ｜ 数据源：${xmlEscape(String(sourceSystem || 'ibom').toUpperCase())} ｜ 长周期总数：${m.lcFlows}（已完成 ${m.lcComplete}）</p>`
    + '<div class="grid">'
    + `<div class="kpi"><div class="n">${m.totalFlows}</div><div class="l">总流程单</div></div>`
    + `<div class="kpi"><div class="n">${m.totalComplete}</div><div class="l">已完成</div></div>`
    + `<div class="kpi"><div class="n">${m.totalPending}</div><div class="l">待签署</div></div>`
    + `<div class="kpi"><div class="n">${m.overdueCount}</div><div class="l">逾期单数</div></div>`
    + `<div class="kpi"><div class="n">${xmlEscape(m.totalRate === null ? '-' : `${m.totalRate}%`)}</div><div class="l">签署完成率</div></div>`
    + '</div>'
    + '<section><h2>待签积压分布（按领域/科室，全量统计）</h2>'
    + `<svg viewBox="0 0 600 ${svgHeight}" role="img" aria-label="待签积压分布">${svgBars}</svg></section>`
    + `<section><h2>焦点待办明细（展示 Top ${top100.length} / 全量 ${focusRows.length}）</h2>`
    + '<div class="controls">'
    + `<label>领域：<select id="fArea"><option value="">全部</option>${areaOptions}</select></label>`
    + '<label>标签：<select id="fTag"><option value="">全部</option><option>外部会签</option><option>退回</option><option>加签</option><option>正常</option><option>逾期</option></select></label>'
    + '<label>配色：<select id="fTheme"><option value="">海青</option><option value="slate">石板灰</option><option value="emerald">翠绿</option></select></label>'
    + '</div>'
    + '<table><thead><tr><th>流水单号</th><th>责任人</th><th>领域</th><th>当前节点</th><th>历时(天)</th><th>标记</th></tr></thead>'
    + `<tbody>${tableRows || '<tr><td colspan="6">无待处理明细</td></tr>'}</tbody></table>`
    + `<p class="meta">完整全量明文明细见同目录工作簿：<a href="${xmlEscape(detailsFileName)}">${xmlEscape(detailsFileName)}</a></p>`
    + '</section></main>'
    + '<script>'
    + 'const a=document.getElementById("fArea"),t=document.getElementById("fTag"),th=document.getElementById("fTheme");'
    + 'function apply(){document.querySelectorAll("tbody tr[data-area]").forEach(r=>{'
    + 'const okA=!a.value||r.dataset.area===a.value;const okT=!t.value||r.dataset.tag===t.value;r.hidden=!(okA&&okT);});}'
    + 'a.addEventListener("change",apply);t.addEventListener("change",apply);'
    + 'th.addEventListener("change",()=>{document.body.className=th.value;});'
    + '</script></html>';

  const check = assertDashboardPolicy(html);
  return { html, ...check };
}

// Output FULL unpaginated owner-group detail rows to details.xlsx (P1-4).
export function buildSignDetailsXlsx(reportData, {
  sourceSystem,
  fullOwnerGroups = null,
  fullOverdueItems = null,
} = {}) {
  const m = extractStrictSignMetrics(reportData, fullOverdueItems);
  const summaryRows = [
    ['指标', '数值'],
    ['项目/车型', String(reportData?.project ?? '')],
    ['业务日期', String(reportData?.businessDate ?? '')],
    ['数据来源', String(sourceSystem ?? '')],
    ['总流程单', m.totalFlows],
    ['零件总数', m.totalParts],
    ['已完成单', m.totalComplete],
    ['待签单数', m.totalPending],
    ['会签完成单', m.totalCountersignDone],
    ['锁定单数', m.totalLocked],
    ['总完成率(%)', m.totalRate === null ? '-' : String(m.totalRate)],
    ['会签完成率(%)', m.countersignRate === null ? '-' : String(m.countersignRate)],
    ['T2完成率(%)', m.t2Rate === null ? '-' : String(m.t2Rate)],
    ['逾期单数', m.overdueCount],
    ['长周期单数', m.lcFlows],
    ['长周期已完成', m.lcComplete],
  ];

  const ownerGroups = Array.isArray(fullOwnerGroups)
    ? fullOwnerGroups
    : (Array.isArray(reportData?.ownerGroups) ? reportData.ownerGroups : []);
  const detailRows = [['流水单号', '责任人', '领域', '当前节点', '历时天数', '外部会签', '退回', '加签']];
  for (const grp of ownerGroups) {
    for (const item of (grp.items ?? [])) {
      detailRows.push([
        String(item.serial ?? ''),
        String(grp.owner ?? ''),
        String(grp.area ?? ''),
        String(item.stage ?? ''),
        item.days === null || item.days === undefined ? '' : Number(item.days),
        item.external ? '是' : '否',
        item.returned ? '是' : '否',
        item.addSign ? '是' : '否',
      ]);
    }
  }
  return buildPlainXlsx([
    { name: 'Summary', rows: summaryRows },
    { name: 'PendingDetails', rows: detailRows },
  ]);
}

const CORE_ERROR_CODE_MAP = Object.freeze({
  rich_png_unavailable: 'E_CORE_RICH_PNG_UNAVAILABLE',
  long_cycle_review: 'E_CORE_LONG_CYCLE_REVIEW',
  conclusions_unverified: 'E_CORE_CONCLUSIONS_UNVERIFIED',
  baseline_pair_required: 'E_BASELINE_PAIR_REQUIRED',
  invalid_baseline_date: 'E_INVALID_BASELINE_DATE',
  invalid_date: 'E_INVALID_REQUEST',
  missing_project: 'E_INVALID_REQUEST',
  fixture_project: 'E_INVALID_REQUEST',
  scope_absent: 'E_CORE_SCOPE_ABSENT',
  project_not_found: 'E_CORE_SCOPE_ABSENT',
});

const NON_RETRYABLE_CORE_STATUSES = new Set(['invalid_request', 'no_snapshot', 'not_found', 'blocked']);

function mapCoreErrorCode(rawCoreCode, coreStatus) {
  const key = String(rawCoreCode || '').trim().toLowerCase();
  if (CORE_ERROR_CODE_MAP[key]) return CORE_ERROR_CODE_MAP[key];
  if (NON_RETRYABLE_CORE_STATUSES.has(String(coreStatus || '').trim().toLowerCase())) {
    return 'E_CORE_INPUT_REJECTED';
  }
  return 'E_CORE_FAILED';
}

function resolveBaselineConstraint(db, { sourceSystem, project, businessDate, baselineFile, baselineDate, autoBaseline }) {
  if (baselineFile && !baselineDate) {
    fail('E_BASELINE_PAIR_REQUIRED', 'baselineFile and baselineDate must be provided together');
  }
  if (!baselineFile && baselineDate) {
    fail('E_BASELINE_PAIR_REQUIRED', 'baselineDate requires baselineFile');
  }
  if (baselineFile) {
    gate(
      typeof baselineDate === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(baselineDate) && baselineDate < businessDate,
      'E_INVALID_BASELINE_DATE',
      'baselineDate must be YYYY-MM-DD preceding businessDate',
    );
    return { mode: 'file', baselineFile, baselineDate, expectedSha256: null };
  }
  if (!autoBaseline) return { mode: 'none' };
  gate(Boolean(db), 'E_INVALID_REQUEST', 'Database handle is required when using --auto-baseline');
  gate(typeof project === 'string' && project.trim().length > 0, 'E_INVALID_REQUEST', 'project is required when using --auto-baseline');
  const prev = db.prepare(
    `SELECT id, source_system, business_date, input_sha256, output_dir, source_file_name
     FROM snapshots
     WHERE source_system = ? AND project = ? AND business_date < ? AND status = 'published'
     ORDER BY business_date DESC, created_at DESC LIMIT 1`,
  ).get(sourceSystem, project.trim(), businessDate);
  if (!prev) return { mode: 'none' };
  const candidate = path.join(prev.output_dir, 'source_input.xlsx');
  gate(existsSync(candidate), 'E_BASELINE_INTEGRITY', `Auto-baseline archived file missing for snapshot ${prev.id}`);
  return {
    mode: 'snapshot',
    baselineFile: candidate,
    baselineDate: prev.business_date,
    baselineSnapshotId: prev.id,
    expectedSha256: prev.input_sha256,
  };
}

function loadValidatedBaseline(db, { sourceSystem, project, businessDate, baselineFile, baselineDate, autoBaseline, coreDir }) {
  const basePlan = resolveBaselineConstraint(db, {
    sourceSystem,
    project: project ? String(project).trim() : '',
    businessDate,
    baselineFile,
    baselineDate,
    autoBaseline,
  });
  let baselineLoaded = null;
  if (basePlan.baselineFile) {
    baselineLoaded = inspectSignWorkbookHeader(basePlan.baselineFile, { vseCoreDir: coreDir });
    if (basePlan.expectedSha256) {
      gate(
        baselineLoaded.sha256 === basePlan.expectedSha256,
        'E_BASELINE_INTEGRITY',
        'Archived auto-baseline file SHA256 mismatch',
      );
    }
    gate(
      baselineLoaded.sourceSystem === sourceSystem,
      'E_CROSS_SOURCE_BASELINE',
      `Cross-source baseline forbidden: input=${sourceSystem}, baseline=${baselineLoaded.sourceSystem}`,
    );
  }
  return { basePlan, baselineLoaded };
}

// Stateless pure-memory Python runner: zero TEMP pyout file written by Python, returns full unpaginated groups (P1-4 & P1-5).
function invokeStatelessVseCorePipeline({
  coreDir,
  workDir,
  cfgDir,
  project,
  businessDate,
  hasBaseline,
  baselineDate,
  hasConclusions,
  wantRichPng,
  requireFullBundle,
}) {
  const py = resolveManagedPython();
  const driver = [
    'import json, sys',
    'from pathlib import Path',
    'sys.path.insert(0, sys.argv[1])',
    'from services.agent_cli import aipro, aipro_settings',
    'from services.agent_cli.contract import EXIT, Failure, error_result, parse_request',
    'from services.agent_cli.artifacts import validate_output',
    'from services.agent_cli.sign_daily import build_full_owner_groups',
    'req_cfg = json.loads(sys.stdin.read())',
    'req_args = ["sign-daily", "show", "--project", req_cfg["project"], "--business-date", req_cfg["businessDate"], "--input-txt", "__aipro_input__.txt", "--charts", "--out-dir", "bundle"]',
    'if req_cfg["hasBaseline"]: req_args.extend(["--baseline-txt", "__aipro_base__.txt", "--baseline-date", req_cfg["baselineDate"]])',
    'try:',
    '    request = parse_request(req_args)',
    '    config = aipro_settings.load_config(req_cfg["cfgDir"], out_dir=Path(req_cfg["workDir"]) / "bundle")',
    '    target = validate_output("bundle", request.root)',
    '    raw, scope = aipro._compose_from_files(',
    '        request.params, "input.xlsx", "baseline.xlsx" if req_cfg["hasBaseline"] else None,',
    '        conclusions_file="conclusions.json" if req_cfg["hasConclusions"] else None,',
    '        offline_options={}, config=config,',
    '    )',
    '    reply, thresholds = aipro._project_aipro_sign_report(raw, scope, request)',
    '    reply["schemaVersion"] = "2.0"',
    '    counts = aipro._compute_summary_counts(reply["data"], reply["meta"], raw)',
    '    full_owners, full_overdue = build_full_owner_groups(raw.get("flows", []), thresholds)',
    '    files_payload = aipro._collect_sign_artifacts(',
    '        reply, raw, thresholds, target,',
    '        want_charts=True, want_eml=False,',
    '        want_rich_png=bool(req_cfg["wantRichPng"] or req_cfg["requireFullBundle"]),',
    '        want_summary_md=True, want_remind=True, remind_limit=700,',
    '        summary_counts=counts,',
    '        require_rich_png=bool(req_cfg["requireFullBundle"]),',
    '    )',
    '    print(json.dumps({"exitCode": 0, "envelope": reply, "files": files_payload, "fullOwnerGroups": full_owners, "fullOverdueItems": full_overdue}, ensure_ascii=True))',
    'except Failure as exc:',
    '    err = error_result("sign-daily.show", "txt", exc)',
    '    err["schemaVersion"] = "2.0"',
    '    print(json.dumps({"exitCode": EXIT[err["status"]], "envelope": err, "files": [], "fullOwnerGroups": [], "fullOverdueItems": []}, ensure_ascii=True))',
    'except Exception as exc:',
    '    err = error_result("sign-daily.show", "txt", Failure("internal_error", "unexpected_error"))',
    '    err["schemaVersion"] = "2.0"',
    '    print(json.dumps({"exitCode": 70, "envelope": err, "files": [], "fullOwnerGroups": [], "fullOverdueItems": []}, ensure_ascii=True))',
  ].join('\n');

  const res = spawnSync(py, ['-B', '-P', '-c', driver, coreDir], {
    cwd: workDir,
    input: JSON.stringify({
      workDir,
      cfgDir,
      project,
      businessDate,
      hasBaseline,
      baselineDate,
      hasConclusions,
      wantRichPng,
      requireFullBundle,
    }),
    encoding: 'utf8',
    env: buildIsolatedPythonEnv(coreDir),
    timeout: 90_000,
    maxBuffer: 48 * 1024 * 1024,
    windowsHide: true,
  });
  gate(res.status === 0, 'E_COMPUTE_FAILED', `vse_core driver failed (exit=${res.status})`);
  return JSON.parse(String(res.stdout || '').trim());
}

export function runSignDailyPipeline(db, {
  runtimeRoot,
  inputFile,
  project,
  businessDate,
  baselineFile = null,
  baselineDate = null,
  autoBaseline = false,
  conclusionsFile = null,
  outputParentDir = null,
  outputFolderName = null,
  idempotencyKey = null,
  leaseOwner = makeUniqueLeaseOwner('sign'),
  allowDegraded = false,
  richPng = true,
  site = null,
  enforceBreaker = true,
  vseCoreDir = null,
} = {}) {
  gate(project && String(project).trim().length > 0, 'E_INVALID_REQUEST', 'project is required');
  gate(typeof businessDate === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(businessDate), 'E_INVALID_REQUEST', 'businessDate YYYY-MM-DD required');

  const coreDir = resolveVseCoreDir(vseCoreDir);
  const cleanups = [];
  const registerCleanup = (fn) => cleanups.push(fn);

  // Single immutable read of input workbook (P1-3) + strict source-bound breaker check (P1-6).
  const inputLoaded = inspectSignWorkbookHeader(inputFile, { vseCoreDir: coreDir });
  if (site) {
    const requestedSite = normalizeSite(site);
    gate(
      requestedSite === inputLoaded.sourceSystem,
      'E_SITE_MISMATCH',
      `Requested --site ${requestedSite} disagrees with workbook source ${inputLoaded.sourceSystem}`,
    );
  }
  if (enforceBreaker) {
    assertBreakerReady(db, inputLoaded.sourceSystem);
  }

  // Validate baseline & verify archived baseline SHA when autoBaseline (shared with inspectSignDailyInput, P1-3 / P1-4).
  const { basePlan, baselineLoaded } = loadValidatedBaseline(db, {
    sourceSystem: inputLoaded.sourceSystem,
    project: project.trim(),
    businessDate,
    baselineFile,
    baselineDate,
    autoBaseline,
    coreDir,
  });

  // Single read of optional conclusions file (P1-3).
  let conclusionsBytes = null;
  let conclusionsSha = null;
  if (conclusionsFile) {
    conclusionsBytes = readLocalFile(conclusionsFile, 2 * 1024 * 1024).bytes;
    assertPlainBytes(conclusionsBytes);
    conclusionsSha = sha256(conclusionsBytes);
  }

  const outParent = outputParentDir || path.join(runtimeRoot, 'data', 'outputs');
  ensureLocalDirectory(outParent);
  const outParentInfo = assertSafeDirChain(outParent);

  const requireFullBundle = !allowDegraded;
  const effectiveRichPng = requireFullBundle ? true : Boolean(richPng);
  const rosterState = getCurrentRosterState(db);
  const requestFingerprint = sha256(Buffer.from(JSON.stringify({
    sourceSystem: inputLoaded.sourceSystem,
    project: project.trim(),
    businessDate,
    inputSha256: inputLoaded.sha256,
    baselineSha256: baselineLoaded?.sha256 ?? null,
    baselineDate: basePlan.baselineDate ?? null,
    rosterRevision: rosterState.revision,
    rosterSha256: rosterState.sha256,
    conclusionsSha256: conclusionsSha,
    requireFullBundle,
    effectiveRichPng,
  }), 'utf8'));

  const idemKey = idempotencyKey
    || `${inputLoaded.sourceSystem}:${project.trim()}:${businessDate}:${requestFingerprint.slice(0, 24)}`;
  const leaseName = `sign-daily:${inputLoaded.sourceSystem}:${project.trim()}`;

  const lease = acquireLease(db, { name: leaseName, owner: leaseOwner, ttlMs: 120_000 });
  registerCleanup(() => releaseLease(db, lease));

  let reservedSnapshotId = null;
  let stagedDir = null;
  let promotedFolderName = null;
  let promotedDirStat = null;
  let committedPublished = false;

  try {
    // Reconcile interrupted leftovers ONLY within THIS lease's (source_system, project) scope (P1-1 / R4-P1-1).
    reconcilePendingPublications(db, outParentInfo.resolved, {
      sourceSystem: inputLoaded.sourceSystem,
      project: project.trim(),
      lease,
    });

    const safeProj = project.trim().replace(/[^A-Za-z0-9_\u4e00-\u9fa5-]+/g, '_').slice(0, 32) || 'project';
    const folderName = outputFolderName || `${businessDate}_${inputLoaded.sourceSystem}_${safeProj}_${randomUUID().slice(0, 8)}`;
    assertSafeFileName(folderName);
    const stageName = `.stage-${folderName}-${process.pid}-${randomBytes(4).toString('hex')}`;
    const candidateSnapshotId = `snap_${businessDate.replace(/-/g, '')}_${inputLoaded.sourceSystem}_${randomUUID().slice(0, 8)}`;
    const finalOutDirPath = path.join(outParentInfo.resolved, folderName);

    // Phase 1 DB reservation inside lease: check idempotency + fingerprint conflict + non-existing output dir + reserve 'publishing' row.
    const reservation = withImmediateTx(db, () => {
      assertLeaseHeldInTx(db, lease);
      const replay = db.prepare(
        'SELECT snapshot_id, request_fingerprint, result_json, published_at FROM published_jobs WHERE idempotency_key = ?',
      ).get(idemKey);
      if (replay) {
        if (!replay.request_fingerprint || replay.request_fingerprint !== requestFingerprint) {
          fail('E_IDEMPOTENCY_CONFLICT', 'Idempotency key already published with a different or missing request fingerprint');
        }
        return {
          replay: true,
          snapshotId: replay.snapshot_id,
          publishedAt: replay.published_at,
          result: JSON.parse(replay.result_json),
        };
      }
      gate(!existsSync(finalOutDirPath), 'E_OUTPUT_EXISTS', `Output directory already exists: ${folderName}`);
      const nowIso = new Date().toISOString();
      db.prepare(
        `INSERT INTO snapshots(
           id, source_system, project, tdc_project, business_date, baseline_date,
           input_sha256, baseline_sha256, source_file_name, row_count,
           summary_json, artifacts_json, output_dir, stage_dir, idempotency_key,
           request_fingerprint, allow_degraded, degraded, lease_name, lease_owner, lease_fence,
           status, created_at
         ) VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, 0, '{}', '[]', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'publishing', ?)`,
      ).run(
        candidateSnapshotId,
        inputLoaded.sourceSystem,
        project.trim(),
        businessDate,
        basePlan.baselineDate ?? null,
        inputLoaded.sha256,
        baselineLoaded?.sha256 ?? null,
        inputLoaded.fileName,
        finalOutDirPath,
        stageName,
        idemKey,
        requestFingerprint,
        allowDegraded ? 1 : 0,
        allowDegraded ? 1 : 0,
        lease.name,
        lease.owner,
        lease.fence,
        nowIso,
      );
      return { replay: false, snapshotId: candidateSnapshotId };
    });

    if (reservation.replay) {
      return {
        replay: true,
        snapshotId: reservation.snapshotId,
        publishedAt: reservation.publishedAt,
        ...reservation.result,
      };
    }
    reservedSnapshotId = reservation.snapshotId;

    // Create private temp workspaces with immediate cleanup registration (P2-2).
    const workTmp = createPrivateTempDir('vse-p0-work-');
    registerCleanup(() => cleanupPrivateTempDir(workTmp));
    const cfgTmp = createPrivateTempDir('vse-p0-cfg-');
    registerCleanup(() => cleanupPrivateTempDir(cfgTmp));

    writePlainAtomicFile(workTmp.real, 'input.xlsx', inputLoaded.bytes);
    if (baselineLoaded) {
      writePlainAtomicFile(workTmp.real, 'baseline.xlsx', baselineLoaded.bytes);
    }
    if (conclusionsBytes) {
      writePlainAtomicFile(workTmp.real, 'conclusions.json', conclusionsBytes);
    }
    // Reuse the EXACT same rosterState snapshot captured for requestFingerprint & compact JSON <= 2 MiB (P1-3, P1-10).
    const settingsPayload = buildExternalConfigPayloadFromRosterState(rosterState);
    writePlainAtomicFile(cfgTmp.real, 'settings.json', JSON.stringify(settingsPayload) + '\n');

    const computed = invokeStatelessVseCorePipeline({
      coreDir,
      workDir: workTmp.real,
      cfgDir: cfgTmp.real,
      project: project.trim(),
      businessDate,
      hasBaseline: Boolean(baselineLoaded),
      baselineDate: basePlan.baselineDate ?? null,
      hasConclusions: Boolean(conclusionsBytes),
      wantRichPng: effectiveRichPng,
      requireFullBundle,
    });

    const envelope = computed.envelope;
    if (computed.exitCode !== 0 || !envelope || envelope.status !== 'ok') {
      const errCode = envelope?.error?.code || 'compute_failed';
      const mappedCode = mapCoreErrorCode(errCode, envelope?.status);
      fail(mappedCode, `vse_core rejected run: ${mappedCode}`, {
        exitCode: computed.exitCode,
        coreStatus: envelope?.status ?? 'error',
        coreError: envelope?.error ?? null,
        data: envelope?.data ?? null,
      });
    }

    const decodedCoreFiles = new Map();
    const fileMap = {
      // Write snapshot ownership marker FIRST inside staged dir so reconciliation & rollback NEVER delete unowned dirs (Astra R5 P0-2).
      [SNAPSHOT_OWNER_MARKER]: Buffer.from(JSON.stringify({
        snapshotId: reservedSnapshotId,
        sourceSystem: inputLoaded.sourceSystem,
        project: project.trim(),
        leaseName: lease.name,
        leaseOwner: lease.owner,
        leaseFence: lease.fence,
        createdAt: new Date().toISOString(),
      }) + '\n', 'utf8'),
    };
    for (const item of (computed.files ?? [])) {
      const buf = decodeAndVerifyFile(item);
      gate(!decodedCoreFiles.has(item.fileName), 'E_DUPLICATE_ARTIFACT', `Duplicate artifact: ${item.fileName}`);
      decodedCoreFiles.set(item.fileName, buf);
      fileMap[item.fileName] = buf;
    }

    // Enforce full 8-file bundle by default via authoritative verifyFullSignBundle (P1-13).
    let actualDegraded = false;
    if (requireFullBundle) {
      let fullOk;
      try {
        fullOk = verifyFullSignBundle(
          envelope.artifacts ?? [],
          'bundle',
          (name) => decodedCoreFiles.get(name) ?? Buffer.alloc(0),
          700,
        );
      } catch (err) {
        fail('E_INCOMPLETE_BUNDLE', `Sign-daily bundle failed 8-artifact verifyFullSignBundle check: ${err?.code || 'invalid_bundle'}`);
      }
      gate(fullOk, 'E_INCOMPLETE_BUNDLE', 'Sign-daily bundle failed 8-artifact verifyFullSignBundle check');
    } else {
      const pngCount = ['external.png', 'sections.png', 'approval.png'].filter((n) => decodedCoreFiles.has(n)).length;
      actualDegraded = pngCount < 3;
    }

    const fullOwnerGroups = Array.isArray(computed.fullOwnerGroups) ? computed.fullOwnerGroups : [];
    const fullOverdueItems = Array.isArray(computed.fullOverdueItems) ? computed.fullOverdueItems : [];
    const strictMetrics = extractStrictSignMetrics(envelope.data, fullOverdueItems);

    const dashboard = buildSignDashboardHtml(envelope.data, {
      sourceSystem: inputLoaded.sourceSystem,
      fullOwnerGroups,
      fullOverdueItems,
    });
    const detailsXlsx = buildSignDetailsXlsx(envelope.data, {
      sourceSystem: inputLoaded.sourceSystem,
      fullOwnerGroups,
      fullOverdueItems,
    });

    fileMap['dashboard.html'] = Buffer.from(dashboard.html, 'utf8');
    fileMap['details.xlsx'] = detailsXlsx;
    fileMap['report_envelope.json'] = Buffer.from(JSON.stringify({
      ...envelope,
      fullOwnerGroups,
      fullOverdueItems,
    }, null, 2) + '\n', 'utf8');
    fileMap['source_input.xlsx'] = inputLoaded.bytes;

    // Phase 2: Stage all files privately and verify on-disk plain headers + digests before exposure (P1-1, P1-5).
    stagedDir = stagePlainDir(outParentInfo.resolved, stageName, fileMap);

    // Re-verify lease fence BEFORE promoting staged folder to visible final name (P1-1).
    withImmediateTx(db, () => assertLeaseHeldInTx(db, lease));
    const published = promoteStagedDir(stagedDir, folderName);
    promotedFolderName = folderName;
    promotedDirStat = published.dirStat;
    stagedDir = null;

    const resultPayload = {
      snapshotId: reservedSnapshotId,
      sourceSystem: inputLoaded.sourceSystem,
      project: envelope.data.project,
      businessDate,
      baselineDate: basePlan.baselineDate ?? null,
      inputSha256: inputLoaded.sha256,
      baselineSha256: baselineLoaded?.sha256 ?? null,
      rosterRevision: rosterState.revision,
      allowDegraded: Boolean(allowDegraded),
      degraded: actualDegraded,
      outputDir: published.dir,
      dashboardBytes: dashboard.bytes,
      summary: envelope.data.summary,
      metrics: strictMetrics,
      overdueCount: strictMetrics.overdueCount,
      ownerGroupCount: fullOwnerGroups.length,
      artifacts: published.files
        .filter((f) => f.fileName !== SNAPSHOT_OWNER_MARKER)
        .map((f) => ({ fileName: f.fileName, bytes: f.bytes, sha256: f.sha256 })),
    };

    // Phase 3: Commit published state inside fenced IMMEDIATE transaction after re-verifying final dir identity & ownership (P1-1 / Astra R8 P0-2).
    const committedAt = withImmediateTx(db, () => {
      assertLeaseHeldInTx(db, lease);
      const pubStat = lstatSync(published.dir, { bigint: true });
      gate(
        !pubStat.isSymbolicLink()
          && pubStat.isDirectory()
          && pubStat.dev === published.dirStat.dev
          && pubStat.ino === published.dirStat.ino,
        'E_UNSAFE_PATH',
        'Published directory identity changed before DB commit',
      );
      const pubOwner = readSnapshotDirOwner(outParentInfo, folderName);
      gate(
        pubOwner && pubOwner.snapshotId === reservedSnapshotId,
        'E_UNSAFE_PATH',
        'Published directory ownership mismatch before DB commit',
      );
      const nowIso = new Date().toISOString();
      const upd = db.prepare(
        `UPDATE snapshots
         SET project = ?, row_count = ?, summary_json = ?, artifacts_json = ?,
             output_dir = ?, stage_dir = '', allow_degraded = ?, degraded = ?, status = 'published'
         WHERE id = ? AND status = 'publishing'`,
      ).run(
        envelope.data.project,
        strictMetrics.totalFlows,
        JSON.stringify(envelope.data.summary),
        JSON.stringify(resultPayload.artifacts),
        published.dir,
        allowDegraded ? 1 : 0,
        actualDegraded ? 1 : 0,
        reservedSnapshotId,
      );
      gate(Number(upd.changes ?? 0) === 1, 'E_PUBLISH_FAILED', 'Snapshot reservation missing at commit');
      db.prepare(
        `INSERT INTO published_jobs(
           idempotency_key, request_fingerprint, lease_name, fence, snapshot_id, result_json, published_at
         ) VALUES (?, ?, ?, ?, ?, ?, ?)`,
      ).run(
        idemKey,
        requestFingerprint,
        lease.name,
        lease.fence,
        reservedSnapshotId,
        JSON.stringify(resultPayload),
        nowIso,
      );
      appendAudit(db, {
        action: 'sign_daily.run',
        actor: leaseOwner,
        target: reservedSnapshotId,
        status: 'ok',
        detail: {
          sourceSystem: inputLoaded.sourceSystem,
          project: envelope.data.project,
          businessDate,
          degraded: actualDegraded,
          dashboardBytes: dashboard.bytes,
          artifactCount: published.files.length,
        },
      });
      return nowIso;
    });

    committedPublished = true;
    return {
      replay: false,
      publishedAt: committedAt,
      ...resultPayload,
    };
  } catch (err) {
    // Independently guard each rollback step and verify snapshot ownership + non-published status before deleting dirs (P0-2 / Carbon P2-3).
    if (!committedPublished) {
      if (stagedDir && reservedSnapshotId) {
        try {
          cleanupOwnedSnapshotDirSafe(outParentInfo, stagedDir.stageName, reservedSnapshotId, stagedDir.stageStat);
        } catch { /* preserve primary error */ }
      }
      if (promotedFolderName && reservedSnapshotId) {
        try {
          const promotedAbs = path.join(outParentInfo.resolved, promotedFolderName);
          const publishedRef = db.prepare(
            "SELECT 1 FROM snapshots WHERE status = 'published' AND output_dir = ? LIMIT 1",
          ).get(promotedAbs);
          if (!publishedRef) {
            cleanupOwnedSnapshotDirSafe(outParentInfo, promotedFolderName, reservedSnapshotId, promotedDirStat);
          }
        } catch { /* preserve primary error */ }
      }
      if (reservedSnapshotId) {
        try {
          withImmediateTx(db, () => {
            db.prepare("UPDATE snapshots SET status = 'failed', idempotency_key = NULL WHERE id = ? AND status = 'publishing'")
              .run(reservedSnapshotId);
          });
        } catch { /* preserve primary error */ }
      }
    }
    throw err;
  } finally {
    // Run every registered cleanup independently so no prior failure leaks later resources (P2-2).
    for (let i = cleanups.length - 1; i >= 0; i--) {
      try { cleanups[i](); } catch { /* preserve primary error */ }
    }
  }
}

// Carbon R4-P1-3 & R5-P1-2 / Astra R5-P1-4: Share authoritative DB settings + resolveBaselineConstraint (--auto-baseline) with run.
export function inspectSignDailyInput({
  db = null,
  inputFile,
  businessDate,
  project = null,
  projectFilter = null,
  baselineFile = null,
  baselineDate = null,
  autoBaseline = false,
  reviewOffset = null,
  reviewDigest = null,
  vseCoreDir = null,
} = {}) {
  gate(typeof businessDate === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(businessDate), 'E_INVALID_REQUEST', 'businessDate required');
  const coreDir = resolveVseCoreDir(vseCoreDir);
  const loaded = inspectSignWorkbookHeader(inputFile, { vseCoreDir: coreDir });
  const { basePlan, baselineLoaded } = loadValidatedBaseline(db, {
    sourceSystem: loaded.sourceSystem,
    project,
    businessDate,
    baselineFile,
    baselineDate,
    autoBaseline: Boolean(autoBaseline),
    coreDir,
  });
  const cleanups = [];
  try {
    const workTmp = createPrivateTempDir('vse-p0-inspect-');
    cleanups.push(() => cleanupPrivateTempDir(workTmp));
    writePlainAtomicFile(workTmp.real, 'input.xlsx', loaded.bytes);
    if (baselineLoaded) {
      writePlainAtomicFile(workTmp.real, 'baseline.xlsx', baselineLoaded.bytes);
    }

    const cliArgs = [
      '-B', '-P', '-m', 'services.agent_cli.aipro',
      '--response-schema', '2.0',
      'sign-daily', 'inspect',
      '--business-date', businessDate,
      '--input-file', 'input.xlsx',
    ];
    if (db) {
      const cfgTmp = createPrivateTempDir('vse-p0-inspect-cfg-');
      cleanups.push(() => cleanupPrivateTempDir(cfgTmp));
      const settingsPayload = buildExternalConfigPayloadFromRosterState(getCurrentRosterState(db));
      writePlainAtomicFile(cfgTmp.real, 'settings.json', JSON.stringify(settingsPayload) + '\n');
      cliArgs.push('--config-dir', cfgTmp.real);
    }
    if (project) cliArgs.push('--project', String(project).trim());
    if (projectFilter) cliArgs.push('--project-filter', String(projectFilter));
    if (baselineLoaded) cliArgs.push('--baseline-file', 'baseline.xlsx', '--baseline-date', basePlan.baselineDate);
    if (reviewOffset !== null && reviewOffset !== undefined) cliArgs.push('--review-offset', String(reviewOffset));
    if (reviewDigest) cliArgs.push('--review-digest', String(reviewDigest));

    const py = resolveManagedPython();
    const res = spawnSync(py, cliArgs, {
      cwd: workTmp.real,
      encoding: 'utf8',
      env: buildIsolatedPythonEnv(coreDir),
      timeout: 45_000,
      maxBuffer: 4 * 1024 * 1024,
      windowsHide: true,
    });
    let parsed = null;
    try { parsed = JSON.parse(String(res.stdout || '').trim()); } catch { parsed = null; }
    if (res.status !== 0 || !parsed || parsed.status !== 'ok') {
      const errCode = parsed?.error?.code || 'inspect_failed';
      const mappedCode = mapCoreErrorCode(errCode, parsed?.status);
      fail(mappedCode, `vse_core inspect rejected input: ${mappedCode}`, {
        exitCode: res.status,
        coreStatus: parsed?.status ?? 'error',
        coreError: parsed?.error ?? null,
      });
    }
    return {
      header: {
        sourceSystem: loaded.sourceSystem,
        columns: loaded.columns,
        sha256: loaded.sha256,
        bytesLength: loaded.bytesLength,
        fileName: loaded.fileName,
      },
      baselineMode: basePlan.mode,
      baselineDate: basePlan.baselineDate ?? null,
      baselineSha256: baselineLoaded?.sha256 ?? null,
      exitCode: res.status,
      envelope: parsed,
    };
  } finally {
    for (let i = cleanups.length - 1; i >= 0; i--) {
      try { cleanups[i](); } catch { /* preserve primary error */ }
    }
  }
}
