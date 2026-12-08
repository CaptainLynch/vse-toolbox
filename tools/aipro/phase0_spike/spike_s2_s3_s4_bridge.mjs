import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { createCipheriv, randomBytes } from 'node:crypto';
import { lstatSync, readdirSync, writeFileSync } from 'node:fs';
import { createServer, request } from 'node:http';
import { homedir } from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  assertSafeDirChain, assertSameDirectory, atomicWriteLocalFile, readLocalFile, sha256,
} from '../vse_runtime.mjs';
import {
  MARKERS, ZIP, clearHeader, fixtureHeaders, gate, makeWorkbook, readPrefix, rejection,
  runSpike, safeLeaf, serveWorker, withWorkers,
} from './common.mjs';

const SELF = import.meta.url;
const LIMIT = 32 * 1024 * 1024;
const REPORT_HEADERS = [
  '流程名', '流水单号', '发布属性', '申请人', '部门', '申请日期', '项目/车型',
  '零件号', '数模号', '零件名称', '数量', '重量（单件）', '零件合计', '版本号',
  '对应IA号', 'EWO/SOR号', '最新审批记录', '造型', '总体工程', 'CAE', '整车性能',
  '车身', '内外饰', '底盘', '动力', '空调电子', '尺寸工程', '冲压', '车身制造',
  '涂装', '总装', '新能源', '感知质量', '造型专家审核', 'NVH', '加签人员',
  '设计工程师', '主任工程师', '专家/经理', '首席/总监', '应签人数', '已签人数',
  '未签人数', '签署率', '待审批人员', '状态',
];
export const IBOM_HEADERS = ['序号', ...REPORT_HEADERS];
export const TDC_HEADERS = ['实例号', ...REPORT_HEADERS];
export const TIR_HEADERS = [
  '申请单号', '序号', '故障报告编号', '责任工程师', '责任科室', '当前节点', '未操作者', '提出人', '提出科室',
  '提出日期', '发放日期', '故障等级', '问题状态', '项目编号', '项目阶段', '试验名称', '故障主题', '零件名称',
  '是否是架构项目', '所属架构平台', '是否是架构件', '一级故障模式', '三级故障模式', '试验规范', '试验地点',
  '故障背景', '车辆编号', '车辆配置', '车辆识别号（VIN）', '变速箱型号', '发动机型号', '发动机号', '电池信息',
  '故障关闭类型', '车辆验证里程（km）', '零件试验里程（km）', '坏路（km）',
  '根本原因（2/6）-计划', '根本原因（2/6）-实际', '长期措施（3/6）-计划', '长期措施（3/6）-实际',
  '措施实施（4/6）-计划', '措施实施（4/6）-实际', '验证开始（5/6）-计划', '验证开始（5/6）-实际',
  '关闭（6/6）-计划', '关闭（6/6）-实际', '试验认证协调员', '责任区域', '责任区域VSE',
];

function matches(headers, expected) {
  return headers.length === expected.length && expected.every((cell, index) => cell === headers[index]);
}

function classifyExport(headers) {
  const official = [IBOM_HEADERS, TDC_HEADERS];
  if (headers.length === 48 && headers[47] === '来源系统'
      && official.some((expected) => matches(headers.slice(0, 47), expected))) {
    gate(false, 'E_MERGED_SUMMARY');
  }
  const role = official.findIndex((expected) => matches(headers, expected));
  gate(role !== -1, 'E_WORKBOOK_HEADERS');
  return role === 0 ? 'ibom' : 'tdc';
}

function workbookFixture(headers, value) {
  return makeWorkbook([headers, headers.map(() => value)]);
}

function inspectRealIbom(sample, python) {
  const source = readLocalFile(sample, LIMIT).bytes;
  clearHeader(source, ZIP, 'E_WORKBOOK_FORMAT');
  let headers;
  if (python) {
    const parser = [
      'import json, sys',
      'sys.path.insert(0, sys.argv[1])',
      'from services.xlsx_preview import read_xlsx_header_row_bytes',
      'header, extra = read_xlsx_header_row_bytes(sys.stdin.buffer.read(), max_columns=48)',
      'while header and header[-1] in (None, ""): header.pop()',
      'print(json.dumps([header, extra], ensure_ascii=True))',
    ].join('\n');
    const repository = fileURLToPath(new URL('../../../', SELF));
    const result = spawnSync(python, ['-I', '-B', '-c', parser, repository], {
      input: source, encoding: 'utf8', timeout: 20000, windowsHide: true, maxBuffer: 32768,
    });
    gate(result.status === 0, 'E_WORKBOOK_FORMAT');
    const [parsed, extra] = JSON.parse(result.stdout);
    gate(!extra, 'E_WORKBOOK_HEADERS');
    headers = parsed;
  } else {
    try {
      headers = fixtureHeaders(source);
    } catch {
      gate(false, 'E_SAMPLE_PYTHON_REQUIRED');
    }
  }
  gate(classifyExport(headers) === 'ibom', 'E_WORKBOOK_HEADERS');
  return { status: 'PASS', columns: 47, parser: python ? 'repository' : 'synthetic' };
}

function validateCredentialConfig(config) {
  const serialized = JSON.stringify(config);
  gate(!/"password"\s*:|"cookie-login"/i.test(serialized), 'E_UNSAFE_CREDENTIAL_MODE');
}

const scenarios = new Map([
  ['unauthorized', { status: 401 }],
  ['forbidden', { status: 403 }],
  ['redirect', { status: 302, location: '/login' }],
  ['login-html', { status: 200, type: 'text/html', body: '<form>Sign in</form>' }],
  ['ok', { status: 200, type: 'application/json', body: '{"readOnly":true}' }],
]);

async function withMock(fn) {
  const traffic = { probeRequests: 0, loginRequests: 0, passwordSubmissions: 0 };
  const server = createServer((req, res) => {
    const isLogin = req.url === '/login';
    if (isLogin) traffic.loginRequests++;
    if (req.method !== 'GET') traffic.passwordSubmissions++;
    const spec = req.method === 'GET' && req.url?.startsWith('/probe/')
      ? scenarios.get(req.url.slice(7)) : undefined;
    if (spec) traffic.probeRequests++;
    res.writeHead(spec?.status ?? 404, {
      'Content-Type': spec?.type ?? 'text/plain',
      ...(spec?.location ? { Location: spec.location } : {}),
    });
    res.end(spec?.body ?? '');
  });
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolve);
  });
  try {
    return await fn(server.address().port, traffic);
  } finally {
    await new Promise((resolve) => server.close(resolve));
  }
}

async function probe(port, scenario) {
  gate(scenarios.has(scenario), 'E_SPIKE_ARGUMENT');
  return new Promise((resolve, reject) => {
    const req = request({
      hostname: '127.0.0.1', port, method: 'GET', path: '/probe/' + scenario,
      agent: false, timeout: 3000,
    }, (res) => {
      let body = '';
      res.setEncoding('utf8');
      res.on('data', (chunk) => { body += chunk; });
      res.once('error', reject);
      res.once('end', () => {
        resolve({
          status: res.statusCode,
          healthy: res.statusCode === 200 && res.headers['content-type'] === 'application/json'
            && body === '{"readOnly":true}',
        });
      });
    });
    req.once('timeout', () => req.destroy());
    req.once('error', reject);
    req.end();
  });
}

function writeState(file, value, prior = null) {
  atomicWriteLocalFile(file, Buffer.from(JSON.stringify(value)), prior);
}

async function schedule(file, port, scenario, credentialHash) {
  const prior = readLocalFile(file, 8192);
  const state = JSON.parse(prior.bytes);
  if (state.expired && state.blockedHash === credentialHash) {
    return { state, status: null, code: 'E_AUTH_EXPIRED' };
  }
  const { healthy, status } = await probe(port, scenario);
  if (!healthy) {
    const next = { ...state, expired: true, blockedHash: credentialHash };
    writeState(file, next, prior);
    return { state: next, status, code: 'E_AUTH_EXPIRED' };
  }
  const next = { ...state, expired: false, blockedHash: null };
  writeState(file, next, prior);
  return { state: next, status, code: null };
}

async function scheduleWorker([file, port]) {
  await serveWorker(({ scenario, hash }) => schedule(file, Number(port), scenario, hash));
}

async function breaker(scratch, scenariosToTest) {
  return withMock(async (port, traffic) => {
    const failureStatuses = [];
    const oldHash = sha256('synthetic-credential-revision-1');
    const secondHash = sha256('synthetic-credential-revision-2');
    const newHash = sha256('synthetic-credential-revision-3');
    const rows = [{ order: 'DEMO-007', status: 'signed' }];
    const snapshot = { cursor: 7, rows, digest: sha256(JSON.stringify(rows)) };
    for (const scenario of scenariosToTest) {
      const file = safeLeaf(scratch, scenario + '.json');
      writeState(file, { expired: false, blockedHash: null, snapshot });
      const before = traffic.probeRequests;
      const initial = await schedule(file, port, scenario, oldHash);
      failureStatuses.push(initial.status);
      assert.equal(initial.code, 'E_AUTH_EXPIRED');
      assert.equal(initial.state.expired, true);
      assert.deepEqual(initial.state.snapshot, snapshot);
      for (let attempt = 0; attempt < 4; attempt++) {
        const latched = await schedule(file, port, 'ok', oldHash);
        assert.deepEqual(latched, { ...initial, status: null });
      }
      assert.equal(traffic.probeRequests - before, 1);
      await withWorkers(async (start) => {
        const restarted = start(SELF, file, port);
        assert((await restarted.next()).ready);
        assert.deepEqual(await restarted.request({ scenario: 'ok', hash: oldHash }),
          { ...initial, status: null });
        assert.equal(traffic.probeRequests - before, 1);
        const unchanged = await restarted.request({ scenario: 'forbidden', hash: secondHash });
        assert.equal(unchanged.code, 'E_AUTH_EXPIRED');
        assert.equal(unchanged.state.expired, true);
        assert.deepEqual(unchanged.state.snapshot, snapshot);
        const unlocked = await restarted.request({ scenario: 'ok', hash: newHash });
        assert.equal(unlocked.status, 200);
        assert.equal(unlocked.code, null);
        assert.deepEqual(unlocked.state, { expired: false, blockedHash: null, snapshot });
        assert.equal(traffic.probeRequests - before, 3);
        await restarted.close(false);
      });
    }
    assert.equal(traffic.passwordSubmissions, 0);
    assert.equal(traffic.loginRequests, 0);
    return { ...traffic, failureStatuses, restartWhileLatched: true, snapshotPreserved: true };
  });
}

async function s2(scratch, args) {
  const negative = args['--negative'];
  const password = { nested: { password: 'synthetic-only' } };
  const cookieLogin = { mode: 'cookie-login' };
  const summary = workbookFixture([...IBOM_HEADERS, '来源系统'], 'summary');
  if (negative === 'password' || negative === 'cookie-login') {
    validateCredentialConfig(negative === 'password' ? password : cookieLogin);
  }
  if (negative === 'summary') classifyExport(fixtureHeaders(summary));
  gate(!negative || negative === '401', 'E_SPIKE_ARGUMENT');
  validateCredentialConfig({ mode: 'read-only-probe' });
  for (const unsafe of [password, cookieLogin]) {
    rejection(() => validateCredentialConfig(unsafe), 'E_UNSAFE_CREDENTIAL_MODE');
  }
  const scenariosToTest = negative ? ['unauthorized'] : [...scenarios.keys()].filter((key) => key !== 'ok');
  const state = await breaker(scratch, scenariosToTest);
  gate(!negative, 'E_AUTH_EXPIRED');
  const acceptedColumns = [IBOM_HEADERS, TDC_HEADERS].map((expected, index) => {
    const headers = fixtureHeaders(workbookFixture(expected, 'synthetic'));
    assert.equal(classifyExport(headers), ['ibom', 'tdc'][index]);
    assert.equal(headers.length, 47);
    return headers.length;
  });
  const rejectedSummary = rejection(() => classifyExport(fixtureHeaders(summary)), 'E_MERGED_SUMMARY');
  const sample = args['--ibom-sample']
    ? inspectRealIbom(args['--ibom-sample'], args['--python']) : { status: 'SKIP' };
  return { ...state, acceptedColumns, rejectedSummary, unsafeConfigsRejected: 2, ibomSample: sample };
}

class SessionBridgeReader {
  readMetadata(file) {
    const bytes = readLocalFile(file, 128 * 1024).bytes;
    try {
      clearHeader(bytes);
      const text = bytes.toString('utf8').replace(/^\uFEFF/, '').trimStart();
      gate(!text.startsWith('v1:'), 'E_TOKEN_ENCRYPTED_UNREADABLE');
      let data;
      try {
        data = JSON.parse(text);
      } catch {
        gate(false, 'E_TOKEN_METADATA');
      }
      gate(data !== null && typeof data === 'object' && !Array.isArray(data), 'E_TOKEN_METADATA');
      return {
        readable: true, encryptedV1: false,
        hasAccessToken: typeof data.accessToken === 'string' && data.accessToken.length > 0,
      };
    } finally {
      bytes.fill(0);
    }
  }
}

function auditDirectory(directory, ecm, reader) {
  const summary = { readable: 0, encryptedV1: 0, tokenShape: 0, rejected: 0 };
  try {
    const root = assertSafeDirChain(directory);
    const eligible = readdirSync(root.resolved, { withFileTypes: true }).filter((entry) => (
      ecm ? /\.(enc|json)$/i.test(entry.name) : entry.isDirectory()
    ));
    gate(eligible.length <= 128, 'E_TOKEN_METADATA');
    for (const entry of eligible) {
      try {
        const candidate = safeLeaf(root, entry.name);
        if (ecm) {
          const header = readPrefix(candidate, 32);
          if (header.toString('utf8').replace(/^\uFEFF/, '').trimStart().startsWith('v1:')) {
            summary.encryptedV1++;
            continue;
          }
          const meta = reader.readMetadata(candidate);
          summary.readable++;
          summary.tokenShape += Number(meta.hasAccessToken);
        } else {
          const credentials = safeLeaf(assertSafeDirChain(candidate), 'credentials.json');
          const header = readPrefix(credentials, 32);
          clearHeader(header);
          if (header.toString('utf8').replace(/^\uFEFF/, '').trimStart().startsWith('v1:')) {
            summary.encryptedV1++;
          } else if (header.toString('utf8').replace(/^\uFEFF/, '').trimStart().startsWith('{')) {
            summary.readable++;
          } else {
            summary.rejected++;
          }
        }
      } catch {
        summary.rejected++;
      }
    }
    assertSameDirectory(root);
    return { directory: 'readable', ...summary };
  } catch (err) {
    return { directory: err?.code === 'ENOENT' ? 'missing' : 'unavailable' };
  }
}

function s3(scratch, args) {
  const plain = safeLeaf(scratch, 'plain.enc');
  const encrypted = safeLeaf(scratch, 'encrypted.enc');
  const synthetic = JSON.stringify({ accessToken: MARKERS[0], refreshToken: MARKERS[1] });
  const iv = randomBytes(12);
  const key = randomBytes(32);
  const cipher = createCipheriv('aes-256-gcm', key, iv);
  key.fill(0);
  const ciphertext = Buffer.concat([cipher.update(synthetic), cipher.final()]);
  const fixtures = [synthetic, 'v1:' + Buffer.concat([iv, cipher.getAuthTag(), ciphertext]).toString('base64')];
  for (const [index, file] of [plain, encrypted].entries()) {
    writeFileSync(file, fixtures[index], { flag: 'wx', mode: 0o600 });
  }
  const reader = new SessionBridgeReader();
  if (args['--negative'] === 'encrypted') reader.readMetadata(encrypted);
  gate(!args['--negative'], 'E_SPIKE_ARGUMENT');
  const metadata = reader.readMetadata(plain);
  assert.deepEqual(metadata, { readable: true, encryptedV1: false, hasAccessToken: true });
  const encryptedRejected = rejection(() => reader.readMetadata(encrypted), 'E_TOKEN_ENCRYPTED_UNREADABLE');
  const filesUnchanged = [plain, encrypted].every((file, index) => (
    lstatSync(file).isFile() && readLocalFile(file, 8192).sha256 === sha256(fixtures[index])
  ));
  assert(filesUnchanged);
  let audit = { status: 'SKIP' };
  if (args['--live-audit']) {
    const agent = path.join(homedir(), '.idc-ai', 'agent');
    audit = {
      status: 'MANUAL_PENDING',
      ecmTokens: auditDirectory(path.join(agent, 'ecm-tokens'), true, reader),
      connectorsUser: auditDirectory(path.join(agent, 'connectors-user'), false, reader),
    };
  }
  return { metadata, encryptedRejected, filesUnchanged, audit };
}

function acceptTir(file, stateFile) {
  const bytes = readLocalFile(file, LIMIT).bytes;
  const headers = fixtureHeaders(bytes);
  gate(matches(headers, TIR_HEADERS), 'E_WORKBOOK_HEADERS');
  const prior = readLocalFile(stateFile, LIMIT, { missing: true });
  const cursor = prior ? JSON.parse(prior.bytes).cursor : 0;
  writeState(stateFile, { cursor: cursor + 1, snapshot: bytes.toString('base64') }, prior);
  return cursor + 1;
}

function s4(scratch, args) {
  const good = safeLeaf(scratch, 'tir-good.xlsx');
  const bad = safeLeaf(scratch, 'tir-bad.xlsx');
  const state = safeLeaf(scratch, 'tir-state.json');
  const changed = TIR_HEADERS.with(24, '伪造表头');
  for (const [file, headers] of [[good, TIR_HEADERS], [bad, changed]]) {
    writeFileSync(file, workbookFixture(headers, 'synthetic'), { flag: 'wx' });
    clearHeader(readPrefix(file), ZIP, 'E_WORKBOOK_FORMAT');
  }
  const cursor = acceptTir(good, state);
  const before = readLocalFile(state, LIMIT).bytes;
  assert.equal(cursor, 1);
  assert.equal(TIR_HEADERS.length, 50);
  const rejected = rejection(() => acceptTir(bad, state), 'E_WORKBOOK_HEADERS');
  const after = readLocalFile(state, LIMIT).bytes;
  assert.deepEqual(after, before);
  const cursorAfterRejection = JSON.parse(after).cursor;
  if (args['--negative'] === 'wrong-header') gate(false, rejected);
  gate(!args['--negative'], 'E_SPIKE_ARGUMENT');
  return {
    columns: TIR_HEADERS.length, goodCursor: cursor, cursorAfterRejection,
    snapshotUnchanged: true, rejected,
  };
}

const cases = { S2: s2, S3: s3, S4: s4 };
await runSpike(SELF, Object.keys(cases), (id, scratch, args) => cases[id](scratch, args), scheduleWorker);
