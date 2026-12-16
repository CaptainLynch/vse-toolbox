// M3 0 密码提交跨重启熔断器与连接器安全配置校验（白名单站点、数组与模式严格遍历、显式人工解封凭据，P1-6）。
import { appendAudit, appendAuditBestEffort, withImmediateTx } from './db.mjs';
import { fail, gate, redactSensitiveText } from './io_safe.mjs';

export const ALLOWED_SITES = new Set(['ibom', 'tdc', 'aras', 'tir']);
const ALLOWED_AUTH_MODES = new Set(['bearer-token', 'browser-session', 'read-only-probe', 'oauth-readonly', 'none']);
const UNSAFE_CREDENTIAL_KEY_RE = /^(?:password|passwd|pwd|login_?id|login_?password|user_?password|secret_?password)$/i;
const FORBIDDEN_AUTH_VALUE_RE = /\b(?:cookie-login|password|password-login|basic-password|form-login)\b/i;
const LOGIN_REDIRECT_RE = /(?:\/login|\/sso|\/cas|\/oauth\/authorize|auth\/login)/i;
const LOGIN_HTML_RE = /(?:<input[^>]+type=["']password["']|name=["']password["']|统一身份认证|账号密码登录)/i;

export function normalizeSite(site) {
  gate(typeof site === 'string', 'E_INVALID_SITE', 'site must be string');
  const norm = site.trim().toLowerCase();
  gate(ALLOWED_SITES.has(norm), 'E_INVALID_SITE', `Unsupported site: ${redactSensitiveText(norm)}`);
  return norm;
}

// Recursively scan object keys, array elements, string values, and auth mode allowlist (P1-6).
export function validateConnectorConfigNoSecrets(configObj) {
  gate(configObj !== null && typeof configObj === 'object' && !Array.isArray(configObj),
    'E_UNSAFE_CREDENTIAL_MODE', 'Config must be a plain object');
  const seen = new Set();
  function walk(node, parentKey = '') {
    if (node === null || node === undefined) return;
    if (typeof node === 'string') {
      if (FORBIDDEN_AUTH_VALUE_RE.test(node)) {
        fail('E_UNSAFE_CREDENTIAL_MODE', 'Forbidden credential or auth mode value detected');
      }
      if (/^(?:mode|authMode|authType|type)$/i.test(parentKey) && /auth/i.test(parentKey) === false) {
        // Only enforce strict allowlist when parent object is an auth block (handled below).
      }
      return;
    }
    if (typeof node !== 'object') return;
    if (seen.has(node)) return;
    seen.add(node);
    if (Array.isArray(node)) {
      for (const item of node) walk(item, parentKey);
      return;
    }
    for (const [k, v] of Object.entries(node)) {
      if (UNSAFE_CREDENTIAL_KEY_RE.test(k)) {
        fail('E_UNSAFE_CREDENTIAL_MODE', `Forbidden credential field in connector config: ${k}`);
      }
      if ((k === 'mode' || k === 'type' || k === 'authMode' || k === 'authType')
          && (parentKey === 'auth' || /^auth/i.test(k) || k === 'mode')) {
        if (typeof v === 'string') {
          gate(ALLOWED_AUTH_MODES.has(v.trim().toLowerCase()), 'E_UNSAFE_CREDENTIAL_MODE',
            `Auth mode not in allowlist: ${redactSensitiveText(v)}`);
        } else {
          fail('E_UNSAFE_CREDENTIAL_MODE', 'Auth mode must be an allowlisted string');
        }
      }
      walk(v, k);
    }
  }
  walk(configObj, '');
  return { ok: true, passwordSubmissionsAllowed: 0 };
}

export function classifyAuthProbe({ httpStatus, location = '', bodySnippet = '' } = {}) {
  const status = Number(httpStatus);
  gate(Number.isInteger(status) && status >= 100 && status <= 599, 'E_INVALID_PROBE', 'Valid HTTP status code required');
  if (status === 401) return { expired: true, reasonCode: 'HTTP_401' };
  if (status === 403) return { expired: true, reasonCode: 'HTTP_403' };
  if (status >= 300 && status < 400 && LOGIN_REDIRECT_RE.test(String(location))) {
    return { expired: true, reasonCode: `HTTP_${status}_LOGIN_REDIRECT` };
  }
  if (status === 200 && LOGIN_HTML_RE.test(String(bodySnippet))) {
    return { expired: true, reasonCode: 'HTTP_200_LOGIN_PAGE' };
  }
  if (status >= 200 && status < 300) return { expired: false, reasonCode: 'OK' };
  return { expired: true, reasonCode: `HTTP_${status}_UNEXPECTED` };
}

export function getBreakerStatus(db, site) {
  const normalizedSite = normalizeSite(site);
  const row = db.prepare(
    'SELECT site, state, reason_code, http_status, latched_at, last_probe_at, probe_count, password_submissions, last_valid_snapshot_id FROM auth_breakers WHERE site = ?',
  ).get(normalizedSite);
  if (!row) {
    return {
      site: normalizedSite,
      state: 'ok',
      reasonCode: '',
      httpStatus: null,
      latchedAt: null,
      lastProbeAt: null,
      probeCount: 0,
      passwordSubmissions: 0,
      lastValidSnapshotId: null,
    };
  }
  return {
    site: row.site,
    state: row.state,
    reasonCode: row.reason_code,
    httpStatus: row.http_status,
    latchedAt: row.latched_at,
    lastProbeAt: row.last_probe_at,
    probeCount: Number(row.probe_count),
    passwordSubmissions: Number(row.password_submissions),
    lastValidSnapshotId: row.last_valid_snapshot_id,
  };
}

export function assertBreakerReady(db, site) {
  const current = getBreakerStatus(db, site);
  if (current.state === 'needs_reauth') {
    appendAuditBestEffort(db, {
      action: 'auth_breaker.gate_blocked',
      actor: 'runtime',
      target: current.site,
      status: 'blocked',
      code: 'E_AUTH_EXPIRED',
      detail: { reasonCode: current.reasonCode, passwordSubmissions: 0 },
    });
    fail('E_AUTH_EXPIRED', `Site ${current.site} is latched in needs_reauth; manual re-login required`, current);
  }
  return current;
}

export function recordAuthProbe(db, site, probe, { lastValidSnapshotId = null, actor = 'scheduler' } = {}) {
  const normalizedSite = normalizeSite(site);
  const classification = classifyAuthProbe(probe);
  const nowIso = new Date().toISOString();

  return withImmediateTx(db, () => {
    const prev = db.prepare('SELECT * FROM auth_breakers WHERE site = ?').get(normalizedSite);
    const keepSnapshot = lastValidSnapshotId ?? prev?.last_valid_snapshot_id ?? null;

    if (prev && prev.state === 'needs_reauth') {
      db.prepare('UPDATE auth_breakers SET last_probe_at = ?, probe_count = probe_count + 1 WHERE site = ?')
        .run(nowIso, normalizedSite);
      appendAudit(db, {
        action: 'auth_breaker.short_circuit',
        actor,
        target: normalizedSite,
        status: 'blocked',
        code: 'E_AUTH_EXPIRED',
        detail: { reasonCode: prev.reason_code, passwordSubmissions: 0 },
      });
      return {
        ...getBreakerStatus(db, normalizedSite),
        shortCircuited: true,
        alertMessage: `站点 ${normalizedSite} 已处于登录态熔断（${prev.reason_code}），已跳过上游请求且零密码重试，请在 IDC AI Pro 界面人工重新登录后执行 breaker unlock。`,
      };
    }

    if (classification.expired) {
      if (prev) {
        db.prepare(
          `UPDATE auth_breakers
           SET state = 'needs_reauth', reason_code = ?, http_status = ?, latched_at = ?,
               last_probe_at = ?, probe_count = probe_count + 1, password_submissions = 0,
               last_valid_snapshot_id = ?
           WHERE site = ?`,
        ).run(
          classification.reasonCode,
          Number(probe.httpStatus),
          nowIso,
          nowIso,
          keepSnapshot,
          normalizedSite,
        );
      } else {
        db.prepare(
          `INSERT INTO auth_breakers(
             site, state, reason_code, http_status, latched_at, last_probe_at,
             probe_count, password_submissions, last_valid_snapshot_id
           ) VALUES (?, 'needs_reauth', ?, ?, ?, ?, 1, 0, ?)`,
        ).run(
          normalizedSite,
          classification.reasonCode,
          Number(probe.httpStatus),
          nowIso,
          nowIso,
          keepSnapshot,
        );
      }
      appendAudit(db, {
        action: 'auth_breaker.tripped',
        actor,
        target: normalizedSite,
        status: 'blocked',
        code: 'E_AUTH_EXPIRED',
        detail: {
          reasonCode: classification.reasonCode,
          httpStatus: Number(probe.httpStatus),
          location: redactSensitiveText(probe?.location ?? ''),
          passwordSubmissions: 0,
        },
      });
      return {
        ...getBreakerStatus(db, normalizedSite),
        shortCircuited: false,
        alertMessage: `站点 ${normalizedSite} 探测异常（${classification.reasonCode}），已立即持久化熔断并保留最近有效快照，零密码重试。`,
      };
    }

    if (prev) {
      db.prepare(
        `UPDATE auth_breakers
         SET state = 'ok', reason_code = '', http_status = ?, last_probe_at = ?,
             probe_count = probe_count + 1, password_submissions = 0, last_valid_snapshot_id = ?
         WHERE site = ?`,
      ).run(Number(probe.httpStatus), nowIso, keepSnapshot, normalizedSite);
    } else {
      db.prepare(
        `INSERT INTO auth_breakers(
           site, state, reason_code, http_status, latched_at, last_probe_at,
           probe_count, password_submissions, last_valid_snapshot_id
         ) VALUES (?, 'ok', '', ?, NULL, ?, 1, 0, ?)`,
      ).run(normalizedSite, Number(probe.httpStatus), nowIso, keepSnapshot);
    }
    return { ...getBreakerStatus(db, normalizedSite), shortCircuited: false };
  });
}

// Explicit manual re-login flag + explicit read-only probe evidence required (no default 200, P1-6).
export function unlockBreakerAfterManualRelogin(db, site, readOnlyProbeEvidence, { actor = 'human' } = {}) {
  const normalizedSite = normalizeSite(site);
  gate(readOnlyProbeEvidence && typeof readOnlyProbeEvidence === 'object', 'E_UNLOCK_EVIDENCE_REQUIRED',
    'Explicit read-only probe evidence object is required');
  gate(readOnlyProbeEvidence.manualReloginConfirmed === true, 'E_UNLOCK_EVIDENCE_REQUIRED',
    'manualReloginConfirmed=true is required to unlock breaker');
  gate(readOnlyProbeEvidence.httpStatus !== undefined && readOnlyProbeEvidence.httpStatus !== null,
    'E_UNLOCK_EVIDENCE_REQUIRED', 'Explicit httpStatus from read-only probe is required');
  gate(typeof readOnlyProbeEvidence.probeId === 'string' && readOnlyProbeEvidence.probeId.trim().length >= 4,
    'E_UNLOCK_EVIDENCE_REQUIRED', 'Explicit non-empty probeId evidence is required');

  const classification = classifyAuthProbe(readOnlyProbeEvidence);
  if (classification.expired) {
    appendAuditBestEffort(db, {
      action: 'auth_breaker.unlock_rejected',
      actor,
      target: normalizedSite,
      status: 'blocked',
      code: 'E_AUTH_EXPIRED',
      detail: { reasonCode: classification.reasonCode, probeId: readOnlyProbeEvidence.probeId },
    });
    fail('E_AUTH_EXPIRED', `Read-only unlock probe still failed (${classification.reasonCode}); breaker stays latched`);
  }

  const nowIso = new Date().toISOString();
  return withImmediateTx(db, () => {
    const prev = db.prepare('SELECT last_valid_snapshot_id FROM auth_breakers WHERE site = ?').get(normalizedSite);
    const keepSnapshot = prev?.last_valid_snapshot_id ?? null;
    if (prev) {
      db.prepare(
        `UPDATE auth_breakers
         SET state = 'ok', reason_code = '', http_status = ?, latched_at = NULL,
             last_probe_at = ?, probe_count = probe_count + 1, password_submissions = 0
         WHERE site = ?`,
      ).run(Number(readOnlyProbeEvidence.httpStatus), nowIso, normalizedSite);
    } else {
      db.prepare(
        `INSERT INTO auth_breakers(
           site, state, reason_code, http_status, latched_at, last_probe_at,
           probe_count, password_submissions, last_valid_snapshot_id
         ) VALUES (?, 'ok', '', ?, NULL, ?, 1, 0, ?)`,
      ).run(normalizedSite, Number(readOnlyProbeEvidence.httpStatus), nowIso, keepSnapshot);
    }
    appendAudit(db, {
      action: 'auth_breaker.unlocked',
      actor,
      target: normalizedSite,
      status: 'ok',
      code: '',
      detail: {
        passwordSubmissions: 0,
        httpStatus: Number(readOnlyProbeEvidence.httpStatus),
        probeId: readOnlyProbeEvidence.probeId.trim(),
      },
    });
    return getBreakerStatus(db, normalizedSite);
  });
}
