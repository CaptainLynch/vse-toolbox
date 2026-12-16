// 端到端自检：模拟阶段①③ 交互，核对完整性摘要传递、明文格式与提醒字符上限。
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { assertSafeDirChain } from './vse_runtime.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, '..');
const argv = process.argv.slice(2);

function arg(name, dflt) {
  const i = argv.indexOf('--' + name);
  return i >= 0 && argv[i + 1] ? argv[i + 1] : dflt;
}

const useFixture = argv.includes('--fixture') || !arg('file', '');
const fileArg = arg('file', '');
const baseArg = arg('baseline', '');
const tdcFile = arg('tdc-file', '');
const tdcBaseline = arg('tdc-baseline', '');
const tdcProject = arg('tdc-project', '');
const baseDate = arg('baseline-date', '');
const conclusionsArg = arg('conclusions', '');
const explicitOut = arg('out', '');
const outRoot = path.resolve(explicitOut || path.join(root, '.selftest'));
const nudgeArg = arg('nudge', '');
const limitChars = Number(arg('limit', '700')) || 700;
const runId = `selftest-${Date.now()}`;

function ensureOutputDirectory(dir) {
  if (!existsSync(dir)) {
    ensureOutputDirectory(path.dirname(dir));
    try {
      mkdirSync(dir);
    } catch (err) {
      if (err.code !== 'EEXIST') throw err;
    }
  }
  assertSafeDirChain(dir);
}

ensureOutputDirectory(outRoot);
const outDir = explicitOut && readdirSync(outRoot).length === 0
  ? outRoot
  : mkdtempSync(path.join(outRoot, 'run-'));
console.log('自检输出目录：' + outDir);

const snapshots = [];
const inputValues = {
  project: arg('project', useFixture ? 'DEMO-A' : ''),
  business_date: arg('date', '2026-11-24'),
  data_source_mode: useFixture ? 'fixture' : 'file',
  remind_limit_chars: String(limitChars),
};
if (!useFixture) {
  snapshots.push({ role: 'report_file', snapshotPath: path.resolve(fileArg) });
  if (baseArg) {
    snapshots.push({ role: 'baseline_file', snapshotPath: path.resolve(baseArg) });
    inputValues.baseline_date = baseDate;
  }
  if (conclusionsArg) {
    snapshots.push({ role: 'conclusions_file', snapshotPath: path.resolve(conclusionsArg) });
  }
}
if (tdcFile) snapshots.push({ role: 'tdc_report_file', snapshotPath: path.resolve(tdcFile) });
if (tdcBaseline) snapshots.push({ role: 'tdc_baseline_file', snapshotPath: path.resolve(tdcBaseline) });
if (tdcProject) inputValues.tdc_project = tdcProject;

const childEnv = { ...process.env };
delete childEnv.VSE_AIPRO_ALLOW_SYSTEM_PYTHON;
if (argv.includes('--allow-system-python')) {
  childEnv.VSE_AIPRO_ALLOW_SYSTEM_PYTHON = '1';
}

function runStage(label, wrapper, reqObj) {
  const reqPath = path.join(outDir, `${label}.request.json`);
  const resPath = path.join(outDir, `${label}.result.json`);
  writeFileSync(reqPath, JSON.stringify(reqObj, null, 2), { encoding: 'utf-8', flag: 'wx' });
  const r = spawnSync(process.execPath, [path.join(here, wrapper), '--request', reqPath, '--result', resPath], {
    encoding: 'utf-8',
    env: childEnv,
  });
  const ok = r.status === 0;
  console.log(`\n[${label}] ${ok ? '✓ 通过' : '✗ 失败(exit ' + r.status + ')'}`);
  if (r.stdout) console.log('  stdout: ' + String(r.stdout).trim().split('\n').slice(-2).join(' '));
  if (!ok && r.stderr) console.log('  stderr: ' + String(r.stderr).trim());
  return { ok, resPath };
}

function verifyStageResult(label, resPath, expectedRoleFiles) {
  const doc = JSON.parse(readFileSync(resPath, 'utf-8'));
  if (!doc || typeof doc !== 'object' || !doc.outputs || typeof doc.outputs !== 'object' || Array.isArray(doc.outputs)) {
    console.error(`[${label}] result.outputs 缺失或非法`);
    return false;
  }
  if (!doc.metrics || typeof doc.metrics !== 'object' || Array.isArray(doc.metrics)) {
    console.error(`[${label}] result.metrics 缺失或非法`);
    return false;
  }
  const outputKeys = Object.keys(doc.outputs);
  if (outputKeys.length !== expectedRoleFiles.length) {
    console.error(`[${label}] result.outputs 角色数量不符：${outputKeys.length}`);
    return false;
  }
  const byRole = new Map((doc.artifacts || []).map((a) => [a.role, a]));
  for (const [role, fileName] of expectedRoleFiles) {
    const absPath = doc.outputs[role];
    const expectedPath = path.join(outDir, fileName);
    if (absPath !== expectedPath || !path.isAbsolute(absPath) || !existsSync(absPath)) {
      console.error(`[${label}] result.outputs[${role}] 路径不符或不存在：${absPath}`);
      return false;
    }
    const art = byRole.get(role);
    if (!art || art.path !== fileName || !/^[a-f0-9]{64}$/.test(String(art.sha256 || ''))) {
      console.error(`[${label}] result.artifacts[${role}] 缺少相对路径或哈希`);
      return false;
    }
  }
  return true;
}

function runAll() {
  const stage1 = runStage('extract', 'extract_sign_run.mjs', {
    runId,
    candidateDir: outDir,
    input: { inputValues },
    inputSnapshots: snapshots,
  });
  if (!stage1.ok) return 1;
  if (!verifyStageResult('extract', stage1.resPath, [
    ['sign_report', 'sign_report.json'],
    ['chart_external', 'external.svg'],
    ['chart_sections', 'sections.svg'],
    ['chart_approval', 'approval.svg'],
  ])) return 1;

  const signPath = path.join(outDir, 'sign_report.json');
  if (!existsSync(signPath)) {
    console.error('sign_report.json 未生成');
    return 1;
  }
  const signBytes = readFileSync(signPath);
  const signSha = createHash('sha256').update(signBytes).digest('hex');

  const priorArtifacts = [{
    role: 'sign_report',
    stageId: 'extract-sign',
    path: signPath,
    bytes: signBytes.length,
    sha256: signSha,
  }];
  if (nudgeArg) {
    const nudgePath = path.resolve(nudgeArg);
    const nb = readFileSync(nudgePath);
    priorArtifacts.push({
      role: 'nudge_plan',
      stageId: 'draft-nudges',
      path: nudgePath,
      bytes: nb.length,
      sha256: createHash('sha256').update(nb).digest('hex'),
    });
  }

  const stage3 = runStage('render', 'render_sign_run.mjs', {
    runId,
    candidateDir: outDir,
    input: { inputValues: { remind_limit_chars: String(limitChars) } },
    priorArtifacts,
  });
  if (!stage3.ok) return 1;
  if (!verifyStageResult('render', stage3.resPath, [
    ['summary_md', '3D单签署进展汇总.md'],
    ['remind_txt', 'remind.txt'],
    ['nudge_plan_verified', 'nudge_plan_verified.json'],
  ])) return 1;

  const expected = [
    ['sign_report.json', '{'],
    ['external.svg', '<'],
    ['sections.svg', '<'],
    ['approval.svg', '<'],
    ['3D单签署进展汇总.md', '#'],
    ['remind.txt', '【'],
    ['nudge_plan_verified.json', '{'],
  ];
  for (const [name, prefix] of expected) {
    const fp = path.join(outDir, name);
    if (!existsSync(fp)) {
      console.error(`缺失产物：${name}`);
      return 1;
    }
    const txt = readFileSync(fp, 'utf-8');
    if (!txt.startsWith(prefix)) {
      console.error(`明文校验失败（非 ${prefix} 开头）：${name}`);
      return 1;
    }
  }

  const remind = readFileSync(path.join(outDir, 'remind.txt'), 'utf-8').trimEnd();
  const lineCount = remind.split('\n').length;
  if (remind.length > limitChars || lineCount > 32) {
    console.error(`remind.txt 超出预算：${remind.length} chars / ${lineCount} lines`);
    return 1;
  }
  console.log(`\n全部产物校验通过 ✓（remind.txt: ${remind.length} 字符 / ${lineCount} 行）`);
  return 0;
}

process.exitCode = runAll();
