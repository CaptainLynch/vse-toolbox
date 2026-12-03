// 结构自检（严格门禁）：校验阶段 DAG、批准工具集、输入输出角色唯一性与入口脚本。
import { readFileSync, existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(here, '..');
const wpPath = path.join(root, 'workpackage.json');

const APPROVED_AGENT_TOOLS = new Set([
  'task_context_read',
  'task_candidate_put_json',
  'task_step_submit_result',
]);

const errors = [];
const warns = [];

if (!existsSync(wpPath)) {
  console.error('workpackage.json 不存在：' + wpPath);
  process.exitCode = 1;
} else {
  const wp = JSON.parse(readFileSync(wpPath, 'utf-8'));

  for (const k of ['id', 'name', 'version', 'description', 'inputs', 'stages', 'deliverables']) {
    if (wp[k] === undefined) errors.push(`缺顶层字段 ${k}`);
  }
  if (!/^[a-z0-9][a-z0-9-]*$/.test(String(wp.id || ''))) {
    errors.push(`id 必须为小写字母/数字/连字符：${wp.id}`);
  }

  const inputIds = new Set();
  for (const [i, inp] of (wp.inputs || []).entries()) {
    if (!inp.id) errors.push(`inputs[${i}] 缺 id`);
    else if (inputIds.has(inp.id)) errors.push(`inputs id 重复：${inp.id}`);
    else inputIds.add(inp.id);
    if (!['file', 'text'].includes(inp.type)) {
      errors.push(`inputs[${inp.id}] type=${inp.type} 不在允许枚举 file|text 内`);
    }
    if (inp.type === 'file' && !Array.isArray(inp.accept)) {
      errors.push(`inputs[${inp.id}] 是 file 但未声明 accept`);
    }
  }

  const stages = Array.isArray(wp.stages) ? wp.stages : [];
  const stageById = new Map();
  const seenStageIds = new Set();
  const declaredOutputRoles = new Map();

  for (const [i, st] of stages.entries()) {
    if (!st.id) {
      errors.push(`stages[${i}] 缺 id`);
      continue;
    }
    if (seenStageIds.has(st.id)) {
      errors.push(`stages id 重复：${st.id}`);
    }

    for (const dep of st.dependsOn || []) {
      if (dep === st.id) {
        errors.push(`stage ${st.id}: 禁止自依赖`);
      } else if (!seenStageIds.has(dep)) {
        errors.push(`stage ${st.id}: dependsOn 引用了未定义或未前置声明的阶段 ${dep}`);
      }
    }

    seenStageIds.add(st.id);
    stageById.set(st.id, st);

    const ex = st.executor || {};
    if (ex.tool === 'script') {
      if (!ex.entrypoint) errors.push(`stage ${st.id}: script 执行器缺 entrypoint`);
      else if (!existsSync(path.join(root, ex.entrypoint))) {
        errors.push(`stage ${st.id}: entrypoint 文件不存在 ${ex.entrypoint}`);
      }
    } else if (ex.tool === 'agent') {
      if (!ex.instruction) errors.push(`stage ${st.id}: agent 执行器缺 instruction`);
      if (!Array.isArray(ex.allowedTools) || !ex.allowedTools.length) {
        errors.push(`stage ${st.id}: agent 执行器缺 allowedTools`);
      } else {
        for (const t of ex.allowedTools) {
          if (!APPROVED_AGENT_TOOLS.has(t)) {
            errors.push(`stage ${st.id}: allowedTools 包含未批准工具 ${t}`);
          }
        }
      }
    } else {
      errors.push(`stage ${st.id}: executor.tool=${ex.tool} 不是已知类型`);
    }

    if (i === 0 && inputIds.size > 0 && (!Array.isArray(st.inputs) || !st.inputs.length)) {
      errors.push(`stage ${st.id}: 首阶段必须显式声明消费的顶层 inputs`);
    }
    for (const role of st.inputs || []) {
      if (!declaredOutputRoles.has(role) && !inputIds.has(role)) {
        errors.push(`stage ${st.id}: inputs 引用了未声明的角色 ${role}`);
      }
    }
    for (const out of st.outputs || []) {
      if (!out.role || !out.fileName) {
        errors.push(`stage ${st.id}: outputs 项缺 role/fileName`);
        continue;
      }
      if (declaredOutputRoles.has(out.role)) {
        errors.push(`stage ${st.id}: output role 重复声明 ${out.role}`);
      }
      declaredOutputRoles.set(out.role, out.fileName);
    }
  }

  // 全图环检测（防御前向引用或动态修改导致的环）
  const color = new Map();
  function hasCycle(id) {
    const state = color.get(id) || 0;
    if (state === 1) return true;
    if (state === 2) return false;
    color.set(id, 1);
    const st = stageById.get(id);
    for (const dep of (st && st.dependsOn) || []) {
      if (stageById.has(dep) && hasCycle(dep)) return true;
    }
    color.set(id, 2);
    return false;
  }
  for (const id of stageById.keys()) {
    if (hasCycle(id)) errors.push(`stage ${id}: 检测到依赖环`);
  }

  const deliverableRoles = new Set();
  for (const [i, d] of (wp.deliverables || []).entries()) {
    if (!d.role) { errors.push(`deliverables[${i}] 缺 role`); continue; }
    if (deliverableRoles.has(d.role)) errors.push(`deliverables role 重复：${d.role}`);
    deliverableRoles.add(d.role);
    if (!declaredOutputRoles.has(d.role)) {
      errors.push(`deliverables[${d.role}] 在任何 stage.outputs 里都没声明`);
    } else {
      const stageFile = declaredOutputRoles.get(d.role);
      if (d.fileName !== stageFile) {
        errors.push(`deliverables[${d.role}] fileName=${d.fileName} 与阶段产出 ${stageFile} 不一致`);
      }
      if (d.path !== stageFile) {
        errors.push(`deliverables[${d.role}] path=${d.path} 必须与 candidateDir 根目录相对文件名 ${stageFile} 一致`);
      }
    }
  }

  console.log(`工作包：${wp.id} v${wp.version} | 阶段 ${stages.length} 个 | 输入 ${(wp.inputs || []).length} 个 | 交付 ${(wp.deliverables || []).length} 个`);
  if (warns.length) { console.log('\n提示：'); for (const w of warns) console.log('  · ' + w); }
  if (errors.length) {
    console.log('\n错误：');
    for (const e of errors) console.log('  ✗ ' + e);
    process.exitCode = 1;
  } else {
    console.log('\n结构自检通过 ✓');
  }
}
