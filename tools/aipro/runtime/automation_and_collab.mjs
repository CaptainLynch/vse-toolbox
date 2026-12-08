// M3 零额度 AI Pro 原生脚本自动化规格（单引号字面量编码 + 逐实参回读校验，P0-3）与一次性人工确认催办草稿（P1-8/P1-9）。
import { randomUUID } from 'node:crypto';
import path from 'node:path';

import { sha256 } from '../vse_runtime.mjs';
import { appendAudit, appendAuditBestEffort, withImmediateTx } from './db.mjs';
import {
  assertExpandedAbsolutePath,
  containsSensitiveCredentialPattern,
  fail,
  gate,
  redactSensitiveText,
} from './io_safe.mjs';
import { extractStrictSignMetrics } from './sign_daily_service.mjs';

const ALLOWED_AUTOMATION_SUBCOMMANDS = [
  ['health'],
  ['bridge-probe'],
  ['sign-daily', 'run'],
  ['backup', 'create'],
];

const PATH_FLAG_RE = /^--(?:input-file|baseline-file|conclusions-file|out-parent|backup-dir|runtime-root|vse-core|ecm-dir|connectors-dir)$/i;
// PowerShell treats Unicode curly/smart single & double quotes as string delimiters (Astra R4 P0-3).
const PS_UNICODE_QUOTE_HOMOGLYPH_RE = /[\u2018\u2019\u201A\u201B\u201C\u201D\u201E\u201F\u2032\u2033\uFF07\uFF02]/;

// PowerShell single-quoted string literal: zero variable expansion, zero backtick escapes, only '' -> '.
export function quotePsSingleLiteral(value) {
  const s = String(value);
  gate(!/[\r\n\x00]/.test(s), 'E_UNSAFE_ARGUMENT', 'Control character not allowed in automation argument');
  gate(!PS_UNICODE_QUOTE_HOMOGLYPH_RE.test(s), 'E_UNSAFE_ARGUMENT', 'Unicode smart quote homoglyph forbidden in PowerShell command');
  gate(!/(?:\$env:[A-Za-z_][A-Za-z0-9_]*|%[A-Za-z_][A-Za-z0-9_]*%|\$\{[^}]+\}|\$\([^)]+\))/i.test(s),
    'E_UNEXPANDED_PATH', 'Unexpanded variable or subexpression forbidden in script.command');
  return `'${s.replace(/'/g, "''")}'`;
}

// Parse `& 'exe' 'arg1' 'arg2'` strictly back into literal tokens and assert round-trip exact match (P0-3).
export function parsePsSingleLiteralCommand(command) {
  gate(typeof command === 'string' && command.startsWith('& '), 'E_UNSAFE_ARGUMENT', 'Invalid launcher prefix');
  const tokens = [];
  let i = 2;
  while (i < command.length) {
    while (i < command.length && command[i] === ' ') i += 1;
    if (i >= command.length) break;
    gate(command[i] === "'", 'E_UNSAFE_ARGUMENT', 'Every argument must be single-quoted literal');
    i += 1;
    let tok = '';
    let closed = false;
    while (i < command.length) {
      if (command[i] === "'") {
        if (command[i + 1] === "'") {
          tok += "'";
          i += 2;
          continue;
        }
        closed = true;
        i += 1;
        break;
      }
      tok += command[i];
      i += 1;
    }
    gate(closed, 'E_UNSAFE_ARGUMENT', 'Unterminated single-quoted literal');
    gate(i === command.length || command[i] === ' ', 'E_UNSAFE_ARGUMENT', 'Unexpected trailing token char');
    tokens.push(tok);
  }
  return tokens;
}

function validateAndNormalizeAllowedSubcommand(cliArgs) {
  gate(Array.isArray(cliArgs) && cliArgs.length > 0, 'E_INVALID_REQUEST', 'cliArgs must be non-empty array');
  const matched = ALLOWED_AUTOMATION_SUBCOMMANDS.some((prefix) => (
    cliArgs.length >= prefix.length && prefix.every((tok, idx) => cliArgs[idx] === tok)
  ));
  gate(matched, 'E_UNSAFE_ARGUMENT', 'Automation subcommand is not in allowlist');
  const normalized = [];
  for (let i = 0; i < cliArgs.length; i++) {
    const arg = String(cliArgs[i]);
    const eq = arg.indexOf('=');
    if (eq > 0 && arg.startsWith('--')) {
      const flagName = arg.slice(0, eq);
      const flagVal = arg.slice(eq + 1);
      if (PATH_FLAG_RE.test(flagName)) {
        const absVal = assertExpandedAbsolutePath(flagVal, 'E_UNEXPANDED_PATH');
        normalized.push(`${flagName}=${absVal}`);
      } else {
        normalized.push(arg);
      }
      continue;
    }
    if (PATH_FLAG_RE.test(arg)) {
      gate(i + 1 < cliArgs.length && !String(cliArgs[i + 1]).startsWith('--'),
        'E_UNSAFE_ARGUMENT', `Path flag ${arg} requires an absolute path argument`);
      const absVal = assertExpandedAbsolutePath(String(cliArgs[i + 1]), 'E_UNEXPANDED_PATH');
      normalized.push(arg, absVal);
      i += 1;
      continue;
    }
    normalized.push(arg);
  }
  return normalized;
}

export function buildScriptAutomationSpec({
  name = 'VSE-签署日报零额度定时同步',
  summary = '零额度运行 VSE 受管 Node 签署日报同步与看板刷新（0 Token）',
  runtimeRoot,
  nodeExe,
  cliArgs = ['health'],
  schedule = { kind: 'daily', hour: 8, minute: 30, weekdaysOnly: true },
} = {}) {
  const absRoot = assertExpandedAbsolutePath(runtimeRoot, 'E_UNEXPANDED_PATH');
  const absNode = assertExpandedAbsolutePath(nodeExe, 'E_UNEXPANDED_PATH');
  const absCli = path.join(absRoot, 'runtime', 'vse_cli.mjs');
  const normalizedArgs = validateAndNormalizeAllowedSubcommand(cliArgs.map((a) => String(a)));

  const expectedArgv = [absNode, '--no-warnings', absCli, '--runtime-root', absRoot, ...normalizedArgs];
  const command = `& ${expectedArgv.map(quotePsSingleLiteral).join(' ')}`;

  // Round-trip verify exact argument equality (P0-3).
  const parsedBack = parsePsSingleLiteralCommand(command);
  gate(
    parsedBack.length === expectedArgv.length && parsedBack.every((tok, idx) => tok === expectedArgv[idx]),
    'E_UNSAFE_ARGUMENT',
    'Round-trip literal verification failed',
  );

  return {
    schema: 'aipro-script-automation/v1',
    name: redactSensitiveText(name),
    schedule,
    policy: {
      misfire: 'fire_once',
      concurrency: 'forbid',
    },
    target: {
      kind: 'script',
      command,
      argv: expectedArgv,
      summary: redactSensitiveText(summary),
      cwd: absRoot,
      summarizeWithAi: false,
    },
    zeroTokenGuarantee: {
      summarizeWithAi: false,
      expectedModelSessions: 0,
      expectedTokenUsage: 0,
    },
  };
}

function computeDraftConfirmationDigest({ draftId, channel, snapshotId, payloadJson }) {
  return sha256(Buffer.from(JSON.stringify({ draftId, channel, snapshotId, payloadJson }), 'utf8'));
}

export function createCollabDraft(db, {
  channel,
  snapshotId,
  recipients = [],
  note = '',
  actor = 'human',
} = {}) {
  const ch = String(channel || '').toLowerCase();
  gate(ch === 'mail' || ch === 'feishu', 'E_INVALID_CHANNEL', 'Channel must be mail or feishu');
  gate(typeof snapshotId === 'string' && snapshotId.trim().length > 0, 'E_SNAPSHOT_NOT_FOUND');

  // Reject credentials in persisted recipient/note fields or redact strictly (P1-9).
  const cleanRecipients = (Array.isArray(recipients) ? recipients : [recipients])
    .map((r) => String(r ?? '').trim())
    .filter(Boolean);
  gate(cleanRecipients.length > 0, 'E_INVALID_REQUEST', 'At least one recipient is required');
  for (const r of cleanRecipients) {
    gate(!containsSensitiveCredentialPattern(r), 'E_SENSITIVE_INPUT', 'Credential pattern forbidden in recipient');
  }
  const safeNote = redactSensitiveText(note ?? '');
  const safeActor = redactSensitiveText(actor ?? 'human');

  const snap = db.prepare(
    `SELECT id, source_system, project, business_date, baseline_date, summary_json, artifacts_json, output_dir, status
     FROM snapshots WHERE id = ? AND status = 'published'`,
  ).get(snapshotId.trim());
  gate(snap, 'E_SNAPSHOT_NOT_FOUND', `Published snapshot ${snapshotId} not found`);

  const summary = JSON.parse(snap.summary_json);
  const artifacts = JSON.parse(snap.artifacts_json);
  const pubRow = db.prepare('SELECT result_json FROM published_jobs WHERE snapshot_id = ? LIMIT 1').get(snap.id);
  const pubResult = pubRow?.result_json ? JSON.parse(pubRow.result_json) : null;
  const overdueHint = Number.isInteger(pubResult?.metrics?.overdueCount)
    ? pubResult.metrics.overdueCount
    : (Number.isInteger(pubResult?.overdueCount) ? pubResult.overdueCount : 0);
  const m = extractStrictSignMetrics(
    { summary, overdueItems: Array.from({ length: overdueHint }) },
    null,
  );

  const fmtRate = (v) => (v === null ? '-' : `${v}%`);
  const subject = `[3D单签署日报] ${snap.project} (${snap.business_date} · ${String(snap.source_system).toUpperCase()})`;
  const lines = [
    `项目/车型：${snap.project}`,
    `业务日期：${snap.business_date}（来源：${String(snap.source_system).toUpperCase()}）`,
    `进度概览：总单 ${m.totalFlows}（零件 ${m.totalParts}）｜已完成 ${m.totalComplete}｜待签 ${m.totalPending}｜逾期 ${m.overdueCount}｜总完成率 ${fmtRate(m.totalRate)}｜会签率 ${fmtRate(m.countersignRate)}｜T2 ${fmtRate(m.t2Rate)}`,
    `明文产物目录：${snap.output_dir}`,
    safeNote ? `补充说明：${safeNote}` : null,
  ].filter(Boolean);

  const payload = ch === 'mail'
    ? {
      channel: 'mail',
      to: cleanRecipients,
      subject,
      bodyText: lines.join('\n'),
      attachmentNames: artifacts.map((a) => a.fileName).filter((n) => /\.(?:png|md|xlsx|html)$/i.test(n)),
      snapshotId: snap.id,
      requiresHumanConfirm: true,
      autoSendForbidden: true,
    }
    : {
      channel: 'feishu',
      targets: cleanRecipients,
      title: subject,
      markdownText: lines.join('\n'),
      snapshotId: snap.id,
      requiresHumanConfirm: true,
      autoSendForbidden: true,
    };

  const draftId = `draft_${ch}_${randomUUID().slice(0, 8)}`;
  const payloadJson = JSON.stringify(payload);
  const confirmationDigest = computeDraftConfirmationDigest({
    draftId,
    channel: ch,
    snapshotId: snap.id,
    payloadJson,
  });
  const nowIso = new Date().toISOString();

  withImmediateTx(db, () => {
    db.prepare(
      `INSERT INTO collab_drafts(
         draft_id, channel, snapshot_id, status, recipient_summary,
         payload_json, confirmation_digest, created_at, confirmed_at, confirmed_by
       ) VALUES (?, ?, ?, 'draft_pending_confirm', ?, ?, ?, ?, NULL, '')`,
    ).run(
      draftId,
      ch,
      snap.id,
      cleanRecipients.join(', '),
      payloadJson,
      confirmationDigest,
      nowIso,
    );
    appendAudit(db, {
      action: 'collab.draft_created',
      actor: safeActor,
      target: draftId,
      status: 'ok',
      detail: { channel: ch, snapshotId: snap.id, recipientCount: cleanRecipients.length },
    });
  });

  return {
    draftId,
    channel: ch,
    snapshotId: snap.id,
    status: 'draft_pending_confirm',
    sent: false,
    confirmationDigest,
    payload,
  };
}

// Recompute digest from current stored payload + enforce one-shot draft_pending_confirm -> confirmed_ready (P1-8).
export function confirmCollabDraft(db, {
  draftId,
  confirmationDigest,
  humanConfirmed = false,
  confirmedBy = '',
  actor = 'human',
} = {}) {
  const safeActor = redactSensitiveText(confirmedBy || actor || 'human');
  const safeId = typeof draftId === 'string' ? draftId.trim() : '';

  if (humanConfirmed !== true) {
    appendAuditBestEffort(db, {
      action: 'collab.confirm_rejected',
      actor: safeActor,
      target: safeId,
      status: 'blocked',
      code: 'E_HUMAN_CONFIRM_REQUIRED',
      detail: { reason: 'missing_human_flag' },
    });
    fail('E_HUMAN_CONFIRM_REQUIRED', 'Explicit human confirmation flag is required before external dispatch');
  }
  gate(safeId.length > 0, 'E_DRAFT_NOT_FOUND');
  if (typeof confirmationDigest !== 'string' || !/^[0-9a-f]{64}$/.test(confirmationDigest)) {
    appendAuditBestEffort(db, {
      action: 'collab.confirm_rejected',
      actor: safeActor,
      target: safeId,
      status: 'blocked',
      code: 'E_INVALID_CONFIRM_DIGEST',
      detail: { reason: 'invalid_digest_format' },
    });
    fail('E_INVALID_CONFIRM_DIGEST', 'Valid 64-hex confirmationDigest is required');
  }

  let rejectionReason = null;
  let rejectionCode = null;
  const result = withImmediateTx(db, () => {
    const row = db.prepare(
      'SELECT draft_id, channel, snapshot_id, status, payload_json, confirmation_digest FROM collab_drafts WHERE draft_id = ?',
    ).get(safeId);
    if (!row) {
      rejectionCode = 'E_DRAFT_NOT_FOUND';
      rejectionReason = 'missing_draft';
      return null;
    }
    if (row.status !== 'draft_pending_confirm') {
      rejectionCode = 'E_DRAFT_ALREADY_FINALIZED';
      rejectionReason = `status_${row.status}`;
      return null;
    }
    const recomputed = computeDraftConfirmationDigest({
      draftId: row.draft_id,
      channel: row.channel,
      snapshotId: row.snapshot_id,
      payloadJson: row.payload_json,
    });
    if (recomputed !== row.confirmation_digest || recomputed !== confirmationDigest) {
      rejectionCode = 'E_CONFIRM_DIGEST_MISMATCH';
      rejectionReason = 'digest_mismatch';
      return null;
    }
    const nowIso = new Date().toISOString();
    const upd = db.prepare(
      `UPDATE collab_drafts
       SET status = 'confirmed_ready', confirmed_at = ?, confirmed_by = ?
       WHERE draft_id = ? AND status = 'draft_pending_confirm'`,
    ).run(nowIso, safeActor, row.draft_id);
    if (Number(upd.changes ?? 0) !== 1) {
      rejectionCode = 'E_DRAFT_ALREADY_FINALIZED';
      rejectionReason = 'concurrent_finalization';
      return null;
    }
    appendAudit(db, {
      action: 'collab.confirmed_ready',
      actor: safeActor,
      target: row.draft_id,
      status: 'ok',
      detail: { channel: row.channel, snapshotId: row.snapshot_id },
    });
    return {
      draftId: row.draft_id,
      channel: row.channel,
      snapshotId: row.snapshot_id,
      status: 'confirmed_ready',
      confirmedAt: nowIso,
      confirmedBy: safeActor,
      oneShot: true,
      dispatchPayload: JSON.parse(row.payload_json),
    };
  });

  if (!result) {
    appendAuditBestEffort(db, {
      action: 'collab.confirm_rejected',
      actor: safeActor,
      target: safeId,
      status: 'blocked',
      code: rejectionCode || 'E_HUMAN_CONFIRM_REQUIRED',
      detail: { reason: rejectionReason || 'rejected' },
    });
    fail(rejectionCode || 'E_HUMAN_CONFIRM_REQUIRED', `Collab draft confirmation rejected (${rejectionReason})`);
  }
  return result;
}
