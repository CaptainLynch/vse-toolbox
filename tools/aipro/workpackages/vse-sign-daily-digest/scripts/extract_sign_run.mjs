// Node 包装器：工作包阶段① 确定性计算 -> Node 独占落盘 sign_report.json 与三张 SVG（DLP 适配）。
import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  assertSafeDirChain,
  buildIsolatedPythonEnv,
  cleanupPrivateTempDir,
  createPrivateTempDir,
  filterSafeStderr,
  commitStageOutputs,
  readBoundedJsonFile,
  resolveManagedPython,
} from './vse_runtime.mjs';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const vseCoreDir = path.join(scriptDir, 'vse_core');
const ALLOWED_STAGE1_FILES = new Set(['sign_report.json', 'external.svg', 'sections.svg', 'approval.svg']);

function run() {
  const args = process.argv.slice(2);
  const reqIdx = args.indexOf('--request');
  const resIdx = args.indexOf('--result');
  if (reqIdx < 0 || resIdx < 0 || reqIdx + 1 >= args.length || resIdx + 1 >= args.length) {
    console.error('IDC_INPUT_ERROR: invalid_arguments');
    return 21;
  }
  const reqPath = args[reqIdx + 1];
  const resPath = args[resIdx + 1];

  if (!existsSync(vseCoreDir)) {
    console.error('runtime_error: vse_core_missing');
    return 70;
  }
  let py;
  try {
    py = resolveManagedPython();
  } catch (err) {
    console.error(`runtime_error: ${err?.code === 'managed_python_missing' ? 'managed_python_missing' : 'unexpected_error'}`);
    return 70;
  }

  let req;
  try {
    req = readBoundedJsonFile(reqPath, 2 * 1024 * 1024);
    if (!req || typeof req !== 'object' || Array.isArray(req) || typeof req.candidateDir !== 'string' || !req.candidateDir.trim()) {
      throw new Error('invalid_candidate_dir');
    }
    assertSafeDirChain(req.candidateDir);
  } catch {
    console.error('IDC_INPUT_ERROR: invalid_request_json');
    return 21;
  }

  let tmpHandle;
  try {
    tmpHandle = createPrivateTempDir('vse-wp-extract-');
  } catch {
    console.error('runtime_error: temp_dir_failed');
    return 70;
  }
  const pyoutPath = path.join(tmpHandle.dir, 'extract.pyout.json');
  try {
    let child;
    try {
      child = spawnSync(
        py,
        ['-B', '-P', '-m', 'services.agent_cli.aipro', 'wp-extract',
          '--request', reqPath, '--result', pyoutPath, '--host-result', path.resolve(resPath)],
        { env: buildIsolatedPythonEnv(vseCoreDir), encoding: 'utf-8', maxBuffer: 16 * 1024 * 1024 },
      );
    } catch {
      console.error('runtime_error: spawn_python_failed');
      return 70;
    }
    const safeErr = filterSafeStderr(child.stderr);
    if (safeErr) process.stderr.write(safeErr);
    if (child.error) {
      console.error('runtime_error: spawn_python_failed');
      return 70;
    }
    if (child.status !== 0) {
      if (!safeErr) console.error(`runtime_error: python_exit_${child.status ?? 70}`);
      return child.status || 70;
    }

    let obj;
    try {
      obj = JSON.parse(readFileSync(pyoutPath, 'utf-8'));
    } catch {
      console.error('runtime_error: bad_pyout');
      return 70;
    }

    const outs = obj.outputs || {};
    const files = outs.files || [];

    const finalResult = {
      summary: obj.summary,
      artifacts: obj.artifacts || [],
      outputs: {
        project: outs.project || '',
        business_date: outs.business_date || '',
        flows: outs.flows || 0,
        owners: outs.owners || 0,
        owner_groups: outs.owner_groups || 0,
      },
    };
    try {
      commitStageOutputs(req.candidateDir, files, ALLOWED_STAGE1_FILES, resPath, finalResult);
    } catch (err) {
      if (err?.code === 'EEXIST' || err?.code === 'unsafe_path') {
        console.error(`IDC_INPUT_ERROR: ${err.code === 'EEXIST' ? 'output_exists' : 'unsafe_path'}`);
        return 21;
      }
      console.error('runtime_error: publish_failed');
      return 70;
    }
    console.log('extract_sign wrapper OK:', String(finalResult.summary || '').slice(0, 180));
    return 0;
  } finally {
    cleanupPrivateTempDir(tmpHandle);
  }
}

process.exitCode = run();
