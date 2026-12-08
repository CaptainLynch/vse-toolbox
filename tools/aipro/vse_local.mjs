// 本地手操入口。计算和复核由现有离线 CLI 完成，明文文件由受管 Node 发布。
import { spawnSync } from 'node:child_process';
import { existsSync, readdirSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath, pathToFileURL } from 'node:url';

const entryDir = path.dirname(fileURLToPath(import.meta.url));
const packagedScripts = path.join(entryDir, 'skills', 'vse-sign-daily', 'scripts');
const deployed = existsSync(path.join(packagedScripts, 'vse_run.mjs'));
const scripts = deployed ? packagedScripts : entryDir;
const packageRoot = deployed ? entryDir : path.resolve(entryDir, '../..');
const runner = path.join(scripts, 'vse_run.mjs');
const core = deployed ? path.join(scripts, 'vse_core') : packageRoot;
const verifier = path.join(entryDir, 'verify_ibom_connector_xlsx.mjs');
const {
  assertLocalPath, assertSafeDirChain, assertSameDirectory, assertTargetMissing, atomicWriteLocalFile,
  buildIsolatedPythonEnv, cleanupPrivateTempDir, configBackupRevisions, createPrivateTempDir,
  ensureLocalDirectory, pathsOverlap, publishBundleDir, readLocalFile, replaceWithBackup,
  resolveManagedPython, sha256, verifyFullSignBundle, withDirectoryLock,
} = await import(pathToFileURL(path.join(scripts, 'vse_runtime.mjs')));

const MIB = 1024 * 1024;
const MAX_CONFIG = 2 * MIB;
const MAX_CONFIRM = 512 * 1024;
const SHA = /^[0-9a-f]{64}$/;
const REPORT_FLAGS = [
  'input-file', 'tdc-input-file', 'baseline-file', 'tdc-baseline-file',
  'business-date', 'baseline-date', 'project', 'tdc-project', 'config-dir', 'conclusions-file', 'out-dir',
];
const FILE_SLOTS = {
  'input-file': 'in_primary', 'tdc-input-file': 'in_tdc',
  'baseline-file': 'base_primary', 'tdc-baseline-file': 'base_tdc',
};
const CONFIG_FLAGS = {
  init: ['config-dir'],
  edit: ['config-dir', 'dataset', 'mode', 'changes', 'revert', 'commit'],
  import: ['config-dir', 'dataset', 'mode', 'view', 'format', 'file', 'commit'],
  export: ['config-dir', 'dataset', 'view', 'format', 'out'],
  backups: ['config-dir'],
  restore: ['config-dir', 'dataset', 'revision', 'commit'],
};
const MESSAGES = {
  artifact_options: '成品选项不完整或互相冲突。',
  cancelled: '已取消。',
  config_changed: '配置已变化，请重新预览后提交。',
  config_invalid: '配置或历史结论文件无效。',
  config_locked: '配置正被另一个进程使用，或锁文件仍存在。',
  config_unavailable: '找不到配置，请先初始化。',
  conclusions_unverified: '人工结论未通过宿主回执或本次绑定校验。',
  empty_pyout: '成品清单或内容校验失败。',
  input_unavailable: '无法读取所选的导出件。',
  invalid_arguments: '参数有误。可用命令为 menu、report、verify、config。',
  invalid_table: '文件表头不符合官方 47 列模板，请确认未增删改列。',
  long_cycle_review: '存在待复核零件，请提交本次绑定的 --conclusions-file，或使用菜单人工确认。',
  managed_python_missing: '找不到 IDC AI Pro 受管 Python。',
  output_exists: '目标已存在，请选择新的路径。',
  output_parent_unavailable: '成品目标的父目录不存在或不可访问。',
  rich_png_unavailable: '无法生成高清中文 PNG，请检查 Pillow 与中文字体。',
  scope_absent: '指定报表里没有可选项目。',
  unsafe_path: '路径须为本地普通路径，且不能与程序、源报表目录或配置目录重叠。',
};

class LocalError extends Error {
  constructor(code, exitCode = 21, reply = null, hintMessage = null) {
    super(code);
    this.code = code;
    this.exitCode = exitCode;
    this.reply = reply;
    this.hintMessage = hintMessage;
  }
}

function parseFlags(args, allowed, repeat = []) {
  const result = Object.create(null);
  for (let i = 0; i < args.length; i += 2) {
    const raw = args[i];
    const key = raw.slice(2);
    const value = args[i + 1];
    if (!raw.startsWith('--') || !allowed.includes(key) || !value || value.startsWith('--')) {
      throw new LocalError('invalid_arguments');
    }
    if (repeat.includes(key)) {
      (result[key] ??= []).push(value);
    } else {
      if (key in result) throw new LocalError('invalid_arguments');
      result[key] = value;
    }
  }
  return result;
}

function requireFlags(options, ...names) {
  if (names.some(name => !options[name])) throw new LocalError('invalid_arguments');
}

function localPath(value) {
  const resolved = path.resolve(value);
  assertLocalPath(resolved);
  return resolved;
}

function protectPath(value, protectedPaths) {
  if (protectedPaths.some(item => item && pathsOverlap(value, item))) throw new LocalError('unsafe_path');
}

function jsonLine(doc) {
  process.stdout.write(JSON.stringify(doc) + '\n');
}

function parseJson(bytes) {
  return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
}

function canonicalBinding(binding) {
  return JSON.stringify(binding, Object.keys(binding).sort());
}

function python(args, input) {
  const child = spawnSync(resolveManagedPython(), ['-B', '-P', ...args], {
    env: buildIsolatedPythonEnv(core), input, timeout: 60_000, maxBuffer: 8 * MIB, shell: false,
  });
  if (child.error || child.signal || child.status === null) throw new LocalError('python_exec_failed', 70);
  return child;
}

function validateWindowsPaths(entries) {
  if (process.platform !== 'win32') return;
  // Node lstat catches symlinks and junctions. The shared Python policy also
  // checks Windows drive type and the reparse attribute on every component.
  const check = `
import json, sys
from pathlib import Path
from services.agent_cli.contract import Failure
from services.agent_cli.paths import check_path
try:
    for name, directory in json.load(sys.stdin):
        check_path(Path(name), directory=directory)
except (Failure, OSError):
    sys.exit(21)
`;
  const child = python(['-c', check], Buffer.from(JSON.stringify(entries)));
  if (child.status !== 0) throw new LocalError('unsafe_path');
}

function runRunner(run, args) {
  assertSameDirectory(run);
  const child = spawnSync(process.execPath, [runner, ...args], {
    cwd: run.resolved, shell: false, timeout: 120_000, maxBuffer: 2 * MIB,
  });
  assertSameDirectory(run);
  if (child.stderr?.length) process.stderr.write(child.stderr);
  if (child.error || child.signal || child.status === null) throw new LocalError('python_exec_failed', 70);
  let reply;
  try {
    reply = parseJson(child.stdout);
  } catch {
    throw new LocalError('empty_pyout', 70);
  }
  if (child.status) throw new LocalError(reply.error?.code ?? 'unexpected_error', child.status, reply);
  if (reply.schemaVersion !== '2.0' || reply.status !== 'ok') throw new LocalError('empty_pyout', 70);
  return reply;
}

function newRun() {
  const handle = createPrivateTempDir('vse-local-');
  try {
    validateWindowsPaths([[handle.real, true]]);
    const info = assertSafeDirChain(handle.real);
    if (info.stat.dev !== handle.dev || info.stat.ino !== handle.ino) throw new LocalError('unsafe_path');
    return { handle, info };
  } catch (err) {
    cleanupPrivateTempDir(handle);
    throw err;
  }
}

function reportPaths(options) {
  requireFlags(options, 'input-file', 'business-date', 'out-dir');
  const out = localPath(options['out-dir']);
  const config = options['config-dir'] ? localPath(options['config-dir']) : null;
  const slots = Object.entries(FILE_SLOTS).filter(([flag]) => options[flag]).map(([flag, stem]) => {
    const original = localPath(options[flag]);
    const ext = path.extname(original).toLowerCase();
    if (!['.xlsx', '.txt'].includes(ext)) throw new LocalError('invalid_arguments');
    return { flag, original, name: stem + ext, budget: ext === '.txt' ? 15 * MIB : 64 * MIB };
  });
  const conclusions = options['conclusions-file'] ? localPath(options['conclusions-file']) : null;
  protectPath(out, [packageRoot, config, ...slots.map(slot => path.dirname(slot.original))]);
  if (config) {
    protectPath(config, [packageRoot]);
    try {
      assertSafeDirChain(config);
    } catch (err) {
      if (err.code === 'ENOENT') throw new LocalError('config_unavailable');
      throw err;
    }
  }
  const parentPath = path.dirname(out);
  let parent;
  try {
    parent = assertSafeDirChain(parentPath);
  } catch (err) {
    if (err.code === 'ENOENT') throw new LocalError('output_parent_unavailable');
    throw err;
  }
  assertTargetMissing(out);
  const files = [...slots.map(slot => slot.original), ...(conclusions ? [conclusions] : [])];
  validateWindowsPaths([[parentPath, true], ...(config ? [[config, true]] : []), ...files.map(file => [file, false])]);
  return { out, parent, config, slots, conclusions };
}

function copyInputs(run, slots) {
  let combined = 0;
  const names = new Map();
  for (const { flag, original, name, budget } of slots) {
    const input = readLocalFile(original, Math.min(budget, 64 * MIB - combined));
    combined += input.bytes.length;
    const file = path.join(run.resolved, name);
    atomicWriteLocalFile(file, input.bytes, null, () => assertSameDirectory(run));
    if (readLocalFile(file, budget).sha256 !== input.sha256) throw new LocalError('file_changed');
    names.set(flag, name);
  }
  return names;
}

function reportArgs(names, options, config) {
  const args = ['--response-schema', '2.0', '--business-date', options['business-date']];
  for (const [flag, value] of names) args.push(`--${flag}`, value);
  for (const flag of ['project', 'tdc-project', 'baseline-date']) {
    if (options[flag]) args.push(`--${flag}`, options[flag]);
  }
  if (config) args.push('--config-dir', config);
  return args;
}

async function chooseProject(run, filename, date, label, ask) {
  let filter = [];
  while (true) {
    const reply = runRunner(run, ['sign-daily', 'inspect', '--response-schema', '2.0',
      '--input-file', filename, '--business-date', date, ...filter]);
    console.log(`\n${label ?? (reply.data.sourceVariant === 'tdc' ? 'TDC' : 'iBOM')} 项目`);
    const projects = reply.data.projects;
    projects.forEach((item, index) => console.log(`[${index + 1}] ${item.project}`));
    if (reply.meta.lists.projects.truncated || !projects.length) {
      const word = await ask('请输入项目关键词以缩小范围');
      if (!word) continue;
      filter = ['--project-filter', word];
      continue;
    }
    const choice = await ask('请输入项目编号，或输入关键词重新筛选');
    const index = Number(choice) - 1;
    if (/^\d+$/.test(choice) && projects[index]) return projects[index].project;
    if (choice && !/^\d+$/.test(choice)) filter = ['--project-filter', choice];
  }
}

function reviewPages(run, args) {
  const first = runRunner(run, ['sign-daily', 'inspect', ...args, '--review-offset', '0']).data;
  let pageData = first;
  const items = [];
  const seen = new Set();
  const total = first.reviewPage?.total;
  while (true) {
    const page = pageData.reviewPage;
    if (!page || page.total !== total || page.offset !== items.length ||
        pageData.reviewDigest !== first.reviewDigest || page.returned !== pageData.reviewItems.length ||
        page.offset + page.returned > total) throw new LocalError('empty_pyout', 70);
    for (const item of pageData.reviewItems) {
      if (seen.has(item.key)) throw new LocalError('empty_pyout', 70);
      seen.add(item.key);
      items.push(item);
    }
    if (page.nextOffset === null && items.length === total) return { data: first, items };
    if (!page.returned || page.nextOffset !== items.length || items.length >= total || !SHA.test(first.reviewDigest)) {
      throw new LocalError('empty_pyout', 70);
    }
    pageData = runRunner(run, ['sign-daily', 'inspect', ...args,
      '--review-offset', String(page.nextOffset), '--review-digest', first.reviewDigest]).data;
  }
}

function ledgerState(config, binding) {
  const hash = sha256(canonicalBinding(binding));
  const directory = path.join(config, 'decisions');
  const file = path.join(directory, hash + '.json');
  let prior = null;
  try {
    prior = readLocalFile(file, MAX_CONFIG, { missing: true });
  } catch (err) {
    if (err.code !== 'ENOENT') throw err;
  }
  const doc = prior && parseJson(prior.bytes);
  const entries = doc?.items ?? doc?.decisions ?? [];
  if (doc && (doc.version !== 1 || !Number.isSafeInteger(doc.revision) || doc.revision < 0 ||
      !doc.projectBinding || canonicalBinding(doc.projectBinding) !== canonicalBinding(binding) ||
      !Array.isArray(entries))) throw new LocalError('config_invalid');
  return { hash, directory, file, prior, revision: doc?.revision ?? 0, entries };
}

function confirmDocument(data, decisions, confirmedAt) {
  const keys = ['businessDate', 'baselineDate', 'inputSha256', 'baselineSha256',
    'seedVersion', 'rulesDigest', 'reviewDigest', 'projectBinding', 'rosterDigest'];
  return {
    ...Object.fromEntries(keys.map(key => [key, data[key]])),
    schemaVersion: '2.0', kind: 'sign_daily_long_cycle_conclusions', confirmedByHuman: true,
    confirmedAt, source: 'human_confirm', project: data.selectedProject, decisions,
  };
}

async function decideItems(items, ask) {
  const decisions = new Map();
  const reusable = items.filter(item => item.todayFlows > 0 &&
    typeof item.configDecision === 'boolean' && !item.configDecisionDrifted);
  if (reusable.length) {
    console.log(`可沿用历史结论的零件共 ${reusable.length} 项。`);
    reusable.forEach((item, index) => console.log(
      `[${index + 1}] ${item.names.join('、') || item.key} · ${item.configDecision ? '计入' : '不计入'}`));
    reusable.forEach(item => decisions.set(item.key, item.configDecision));
    while (true) {
      const choice = await ask('回车确认沿用，或输入序号改判');
      if (!choice) break;
      const item = reusable[Number(choice) - 1];
      if (/^\d+$/.test(choice) && item) {
        decisions.set(item.key, await yesNo(ask, `${item.names.join('、') || item.key} 是否计入长周期`));
        console.log(`[${choice}] 已改为${decisions.get(item.key) ? '计入' : '不计入'}`);
      }
    }
  }
  for (const item of items) {
    if (decisions.has(item.key)) continue;
    const flags = [item.configDecisionDrifted && '【规则漂移】', item.todayFlows === 0 && '【仅基线】']
      .filter(Boolean).join('');
    console.log(`${flags}${item.names.join('、') || item.key} · ${item.rule || item.autoResult} · ${item.reason || ''}`);
    decisions.set(item.key, await yesNo(ask, '是否计入长周期'));
  }
  return items.map(item => ({ candidateId: item.candidateId, key: item.key, include: decisions.get(item.key) }));
}

function saveLedger(config, binding, previous, items, data, decisions, confirmedAt) {
  withDirectoryLock(config, recheck => {
    const live = ledgerState(config, binding);
    if (live.prior?.sha256 !== previous?.prior?.sha256 ||
        live.prior?.stat.ino !== previous?.prior?.stat.ino) throw new LocalError('config_changed');
    const merged = new Map(live.entries.map(entry => [entry.key, entry]));
    const includes = new Map(decisions.map(item => [item.key, item.include]));
    for (const item of items) {
      merged.set(item.key, { key: item.key, include: includes.get(item.key), rulesDigest: data.rulesDigest,
        autoResult: item.autoResult, ruleId: item.rule, confirmedAt });
    }
    if (merged.size > 10_000 || !Number.isSafeInteger(live.revision + 1)) throw new LocalError('config_invalid');
    const doc = {
      version: 1, revision: live.revision + 1, projectBinding: binding, updatedAt: confirmedAt,
      items: [...merged.values()].sort((a, b) => a.key < b.key ? -1 : a.key > b.key ? 1 : 0),
    };
    const bytes = Buffer.from(JSON.stringify(doc) + '\n');
    if (bytes.length > MAX_CONFIG) throw new LocalError('config_budget_exceeded', 13);
    ensureLocalDirectory(live.directory);
    replaceWithBackup(config, live.file, bytes, live.prior, ['decisions', live.hash], live.revision, recheck);
  });
}

function detectMergedSummaryHint(run, names) {
  const staged = [...names.values()].map(name => path.join(run.resolved, name));
  if (!staged.length) return null;
  const script = `
import json, sys
from pathlib import Path
from services.agent_cli.aipro_dual import MERGED_SUMMARY_HINT, detect_merged_summary_workbook
from services.agent_cli.paths import check_local, read_file
for item in json.load(sys.stdin):
    path = Path(item)
    try:
        raw = read_file(check_local(path), 15 * 1024 * 1024)
        if detect_merged_summary_workbook(raw, path.suffix.lower()):
            print(MERGED_SUMMARY_HINT)
            break
    except Exception:
        continue
`;
  try {
    const child = python(['-c', script], Buffer.from(JSON.stringify(staged)));
    if (child.status === 0) {
      const hint = child.stdout.toString('utf-8').trim();
      return hint || null;
    }
  } catch {
    /* keep standard invalid_table message */
  }
  return null;
}

async function report(options, { ask, initialConfig } = {}) {
  if (!ask) requireFlags(options, 'project');
  const inputs = reportPaths(options);
  if (initialConfig) protectPath(inputs.out, [initialConfig]);
  const { handle, info: run } = newRun();
  let names = null;
  try {
    names = copyInputs(run, inputs.slots);
    if (ask) {
      options.project = await chooseProject(run, names.get('input-file'), options['business-date'],
        names.has('tdc-input-file') ? 'iBOM' : null, ask);
      if (names.has('tdc-input-file')) options['tdc-project'] = await chooseProject(
        run, names.get('tdc-input-file'), options['business-date'], 'TDC', ask);
    }
    const args = reportArgs(names, options, inputs.config);
    const { data, items } = reviewPages(run, args);
    let confirmedAt;
    let decisions;
    let previous;
    const confirmation = [];
    if (ask) {
      const { ibom, tdc } = data.projectBinding;
      if (ibom !== null) console.log(`iBOM 项目：${ibom}`);
      if (tdc !== null) console.log(`TDC 项目：${tdc}`);
      console.log(`业务日期：${data.businessDate}，基线日期：${data.baselineDate ?? '无'}`);
    }
    if (items.length && !data.blockers.some(code => code !== 'long_cycle_review')) {
      let bytes;
      if (ask) {
        if (inputs.config) previous = ledgerState(inputs.config, data.projectBinding);
        const history = new Map((previous?.entries ?? []).map(item => [item.key, item]));
        decisions = await decideItems(items.map(item => {
          const old = history.get(item.key);
          return { ...item, configDecision: old?.include, configDecisionDrifted: old && old.rulesDigest !== data.rulesDigest };
        }), ask);
        confirmedAt = new Date().toISOString();
        bytes = Buffer.from(JSON.stringify(confirmDocument(data, decisions, confirmedAt)));
        if (bytes.length > MAX_CONFIRM) throw new LocalError('conclusions_budget_exceeded', 13);
      } else {
        if (!inputs.conclusions) throw new LocalError('long_cycle_review', 13);
        bytes = readLocalFile(inputs.conclusions, MAX_CONFIRM).bytes;
      }
      atomicWriteLocalFile(path.join(run.resolved, 'confirmed.json'), bytes, null, () => assertSameDirectory(run));
      confirmation.push('--conclusions-file', 'confirmed.json');
    }
    const reply = runRunner(run, ['sign-daily', 'show', ...args, ...confirmation, '--charts', '--rich-png',
      '--summary-md', '--remind', '--remind-limit', '700', '--require-full-bundle', '--out-dir', 'result']);
    let files;
    try {
      const result = assertSafeDirChain(path.join(run.resolved, 'result'));
      files = verifyFullSignBundle(reply.artifacts, 'result', (name, bytes) =>
        readLocalFile(path.join(result.resolved, name), bytes).bytes);
      if (readdirSync(result.resolved).length !== files.length) throw new LocalError('empty_pyout', 70);
      assertSameDirectory(result);
    } catch {
      throw new LocalError('empty_pyout', 70);
    }
    assertSameDirectory(inputs.parent);
    validateWindowsPaths([[inputs.parent.resolved, true]]);
    const name = path.basename(inputs.out);
    withDirectoryLock(inputs.parent.resolved, recheck => {
      recheck();
      assertSameDirectory(inputs.parent);
      publishBundleDir(inputs.parent.resolved, name, files, { syncFiles: true });
    }, {
      name: `.vse-publish-${sha256(name.toLowerCase()).slice(0, 16)}.lock`,
    });
    if (ask) {
      console.log(`日报已生成：${inputs.out}`);
      if (decisions) {
        try {
          if (initialConfig) configAction('init', { 'config-dir': initialConfig });
          saveLedger(inputs.config ?? initialConfig, data.projectBinding, previous, items, data, decisions, confirmedAt);
        } catch {
          process.stderr.write('日报已生成、历史结论未保存。\n');
          return 70;
        }
      }
    } else {
      for (const artifact of reply.artifacts) artifact.relativePath = name + artifact.relativePath.slice(6);
      jsonLine(reply);
    }
    return 0;
  } catch (err) {
    if (err instanceof LocalError && err.code === 'invalid_table' && names && !err.hintMessage) {
      err.hintMessage = detectMergedSummaryHint(run, names);
    }
    throw err;
  } finally {
    cleanupPrivateTempDir(handle);
  }
}

function configOp(request) {
  const input = Buffer.from(JSON.stringify(request));
  if (input.length > MAX_CONFIG) throw new LocalError('config_budget_exceeded', 13);
  const child = python(['-m', 'services.agent_cli.aipro', 'config-op'], input);
  if (child.status !== 0) {
    const reply = parseJson(child.stdout);
    throw new LocalError(reply.errors?.[0]?.code ?? 'config_invalid', child.status, reply);
  }
  return request.op === 'export-table' ? child.stdout : parseJson(child.stdout);
}

function configAction(action, options, interactiveCommit) {
  requireFlags(options, 'config-dir');
  const directory = localPath(options['config-dir']);
  protectPath(directory, [packageRoot]);
  const settings = path.join(directory, 'settings.json');
  const request = { configDir: directory };
  if (action === 'init') {
    request.op = 'init-doc';
    configOp(request);
    validateWindowsPaths([[path.dirname(directory), true]]);
    ensureLocalDirectory(directory);
    return withDirectoryLock(directory, recheck => {
      const preview = configOp(request);
      atomicWriteLocalFile(settings, Buffer.from(JSON.stringify(preview.nextSettings) + '\n'), null, recheck);
      return { revision: preview.nextSettings.revision };
    });
  }
  assertSafeDirChain(directory);
  if (action === 'backups') {
    const revisions = configBackupRevisions(path.join(directory, 'backups', 'settings'));
    for (const backupRevision of revisions) {
      configOp({ ...request, op: 'preview-restore', dataset: 'settings', backupRevision });
    }
    return { revisions };
  }
  if (action !== 'restore') requireFlags(options, 'dataset');
  request.dataset = options.dataset ?? 'settings';
  if (action === 'export') {
    requireFlags(options, 'view', 'format', 'out');
    const out = localPath(options.out);
    protectPath(out, [packageRoot, directory]);
    validateWindowsPaths([[path.dirname(out), true]]);
    assertTargetMissing(out);
    const bytes = configOp({ ...request, op: 'export-table', view: options.view, format: options.format });
    atomicWriteLocalFile(out, bytes);
    return { bytes: bytes.length, sha256: sha256(bytes) };
  }
  request.op = `preview-${action}`;
  const operation = () => configOp(options.changes ? {
    ...request, changes: parseJson(readLocalFile(localPath(options.changes), MAX_CONFIG).bytes),
  } : request);
  if (action === 'edit') {
    if (!options.changes && !options.revert?.length) throw new LocalError('invalid_arguments');
    const table = ['roster', 'rules'].includes(request.dataset);
    if (!table && (options.revert || options.mode)) throw new LocalError('invalid_arguments');
    if (table) {
      requireFlags(options, 'mode');
      request.mode = options.mode;
      if (options.revert) request.removeKeys = options.revert;
    }
    request.changes = [];
  } else if (action === 'import') {
    requireFlags(options, 'mode', 'view', 'format', 'file');
    Object.assign(request, { mode: options.mode, view: options.view, format: options.format,
      tablePath: localPath(options.file) });
  } else {
    requireFlags(options, 'revision');
    request.backupRevision = Number(options.revision);
    if (!/^\d+$/.test(options.revision) || !Number.isSafeInteger(request.backupRevision)) {
      throw new LocalError('invalid_arguments');
    }
  }
  const { commit } = options;
  if (!commit) {
    const { nextSettings, ...preview } = operation();
    return interactiveCommit
      ? { preview, commit: () => configAction(action, { ...options, commit: preview.previewDigest }) }
      : preview;
  }
  if (!SHA.test(commit)) throw new LocalError('invalid_arguments');
  return withDirectoryLock(directory, recheck => {
    const prior = readLocalFile(settings, MAX_CONFIG);
    const preview = operation();
    if (preview.previewDigest !== commit) throw new LocalError('config_changed');
    const revision = preview.nextSettings.revision;
    if (!Number.isSafeInteger(revision) || parseJson(prior.bytes).revision !== revision - 1) {
      throw new LocalError('config_changed');
    }
    const bytes = Buffer.from(JSON.stringify(preview.nextSettings) + '\n');
    if (bytes.length > MAX_CONFIG) throw new LocalError('config_budget_exceeded', 13);
    replaceWithBackup(directory, settings, bytes, prior, ['settings'], revision - 1, recheck);
    return { previewDigest: commit, revision };
  });
}

function verify(args) {
  const child = spawnSync(process.execPath, [verifier, ...args], { shell: false, stdio: 'inherit' });
  if (child.error || child.signal || child.status === null) throw new LocalError('verifier_failed', 70);
  return child.status;
}

async function yesNo(ask, prompt) {
  while (true) {
    const answer = (await ask(`${prompt} [y/n]`)).toLowerCase();
    if (answer === 'y' || answer === 'n') return answer === 'y';
    console.log('请输入 y 或 n，或输入 q 取消。');
  }
}

async function menuConfig(ask) {
  const action = await ask('配置操作（init、edit、import、export、backups、restore）');
  if (!Object.hasOwn(CONFIG_FLAGS, action)) throw new LocalError('invalid_arguments');
  const options = { 'config-dir': await ask('配置目录') };
  if (['edit', 'import', 'export'].includes(action)) options.dataset = await ask('数据集（roster / rules；edit 也支持 vocabulary、personAreas、areaNames）');
  if (action === 'edit' || action === 'import') {
    if (['roster', 'rules'].includes(options.dataset)) options.mode = await ask('模式（overlay / replace）');
  }
  if (action === 'edit') {
    options.changes = await ask('改动 JSON 文件（仅撤销覆盖行时留空）');
    if (options.mode) {
      const keys = await ask('撤销本地覆盖行，输入主键，用逗号分隔（可留空）');
      if (keys) options.revert = keys.split(',').map(key => key.trim());
    }
  }
  if (action === 'import' || action === 'export') {
    options.view = await ask('视图（effective / local）');
    options.format = await ask('格式（utf8-csv / gbk-csv / utf16-tsv）');
    const flag = action === 'import' ? 'file' : 'out';
    options[flag] = await ask(action === 'import' ? '导入文件' : '新目标文件');
  }
  if (action === 'restore') {
    options.revision = await ask('备份修订号');
    options.dataset = (await ask('恢复数据集（回车恢复全部设置）')) || 'settings';
  }
  const result = configAction(action, options, true);
  jsonLine(result.preview ?? result);
  if (result.commit && await yesNo(ask, '是否提交此配置变更')) jsonLine(result.commit());
  return 0;
}

async function menu(prefilled) {
  const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });
  rl.on('SIGINT', () => rl.close());
  const lines = rl[Symbol.asyncIterator]();
  const ask = async prompt => {
    process.stdout.write(`${prompt}：\n`);
    const { value, done } = await lines.next();
    const answer = value?.trim();
    if (done || ['q', 'quit', 'cancel', '取消'].includes(answer.toLowerCase())) throw new LocalError('cancelled');
    return answer;
  };
  try {
    console.log('[1] 生成日报\n[2] 维护花名册与长周期规则/词表\n[3] 核验导出件');
    const item = await ask('请选择');
    if (item === '2') return await menuConfig(ask);
    if (item === '3') {
      const args = ['--file', await ask('导出件路径')];
      const variant = await ask('预期来源（ibom / tdc，可留空）');
      const total = await ask('上游总数（可留空）');
      if (variant) args.push('--expected-variant', variant);
      if (total) args.push('--smart-query-total', total);
      return verify(args);
    }
    if (item !== '1') throw new LocalError('invalid_arguments');
    if (prefilled) console.log(`当日报表：${prefilled}`);
    const options = {
      'input-file': prefilled || await ask('当日报表路径'),
      'tdc-input-file': await ask('第二来源 TDC 当日报表（可留空）'),
      'business-date': await ask('业务日期（YYYY-MM-DD）'),
      'baseline-file': await ask('主来源基线报表（可留空）'),
    };
    if (options['baseline-file']) {
      if (options['tdc-input-file']) options['tdc-baseline-file'] = await ask('TDC 基线报表');
      options['baseline-date'] = await ask('基线日期（YYYY-MM-DD）');
    }
    const defaultConfig = localPath(path.join(process.env.LOCALAPPDATA || os.homedir(), 'VSE 日报配置'));
    const config = await ask(`配置目录（可留空，默认 ${defaultConfig}）`);
    let initialConfig;
    if (!config && !existsSync(path.join(defaultConfig, 'settings.json'))) {
      initialConfig = defaultConfig;
    } else {
      options['config-dir'] = config || defaultConfig;
    }
    options['out-dir'] = await ask('新成品目录（父目录须已存在）');
    return await report(options, { ask, initialConfig });
  } finally {
    rl.close();
  }
}

async function main(args) {
  assertSafeDirChain(scripts);
  assertSafeDirChain(core);
  const [command = 'menu', ...rest] = args;
  if (command === 'menu' && rest.length <= 1) return menu(rest[0]);
  if (command === 'verify') return verify(rest);
  if (command === 'report') return report(parseFlags(rest, REPORT_FLAGS));
  if (command === 'config') {
    const [action, ...flags] = rest;
    if (!Object.hasOwn(CONFIG_FLAGS, action)) throw new LocalError('invalid_arguments');
    jsonLine(configAction(action, parseFlags(flags, CONFIG_FLAGS[action], ['revert'])));
    return 0;
  }
  throw new LocalError('invalid_arguments');
}

try {
  process.exitCode = await main(process.argv.slice(2));
} catch (err) {
  const code = err?.code === 'ENOENT' ? 'input_unavailable' :
    err instanceof SyntaxError ? 'config_invalid' : err?.code || 'unexpected_error';
  const blocked = ['long_cycle_review', 'input_budget_exceeded', 'config_budget_exceeded'].includes(code);
  const exit = err?.exitCode ?? (blocked ? 13 : ['empty_pyout', 'publish_failed', 'unexpected_error'].includes(code) ? 70 : 21);
  const status = exit === 13 ? 'blocked' : exit === 70 ? 'internal_error' : 'invalid_request';
  process.stderr.write(`${err?.hintMessage ?? MESSAGES[code] ?? '操作失败。'} [${code}]\n`);
  if (!['menu', undefined].includes(process.argv[2])) {
    jsonLine(err.reply ?? { status, error: { code, retryable: false } });
  }
  process.exitCode = exit;
}
