// M4 B-1′ 隔离只读令牌桥骨架（对齐 Phase 0 实机目录 ~/.idc-ai/agent/{ecm-tokens,connectors-user}、零写入、零网络、不吞错、v1:/混合/无凭据结构阻断就绪）。
import { readdirSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';

import { assertSafeDirChain, assertSameDirectory, readLocalFile } from '../vse_runtime.mjs';
import {
  assertPlainBytes,
  fail,
  gate,
  resolveSafeChildPath,
} from './io_safe.mjs';

const MAX_TOKEN_FILE_BYTES = 128 * 1024;
const MAX_DIR_ENTRIES = 128;
const CONNECTOR_TOP_STRING_AUTH_KEYS = [
  'accessToken', 'access_token', 'token', 'authorization', 'apiKey', 'api_key',
];
const CONNECTOR_COOKIE_KEYS = ['cookie', 'cookies'];
const CONNECTOR_AUTH_HEADER_RE = /^(?:authorization|cookie|x-auth-token|x-access-token|x-api-key|x-csrf-token|x-session-token|token)$/i;
const PASSWORD_KEY_RE = /^(?:password|passwd|pwd)$/i;

function hasNonEmptyCookieValue(value) {
  if (typeof value === 'string') {
    return value.trim().length > 0;
  }
  if (Array.isArray(value)) {
    for (const item of value) {
      if (typeof item === 'string' && item.trim().length > 0) return true;
      if (item !== null && typeof item === 'object' && !Array.isArray(item)) {
        if (typeof item.value === 'string' && item.value.trim().length > 0) return true;
      }
    }
    return false;
  }
  if (value !== null && typeof value === 'object') {
    for (const [k, v] of Object.entries(value)) {
      if (!k || k.trim().length === 0) continue;
      if (typeof v === 'string' && v.trim().length > 0) return true;
      if (v !== null && typeof v === 'object' && !Array.isArray(v)) {
        if (typeof v.value === 'string' && v.value.trim().length > 0) return true;
      }
    }
  }
  return false;
}

function hasNonEmptyPasswordField(data) {
  for (const [k, v] of Object.entries(data)) {
    if (PASSWORD_KEY_RE.test(k) && typeof v === 'string' && v.trim().length > 0) {
      return true;
    }
  }
  return false;
}

function hasNonEmptyConnectorCredentials(data) {
  if (data.authExpired === true) return false;
  for (const key of CONNECTOR_TOP_STRING_AUTH_KEYS) {
    if (typeof data[key] === 'string' && data[key].trim().length > 0) return true;
  }
  for (const key of CONNECTOR_COOKIE_KEYS) {
    if (hasNonEmptyCookieValue(data[key])) return true;
  }
  if (data.headers !== null && typeof data.headers === 'object' && !Array.isArray(data.headers)) {
    for (const [hdrKey, hdrVal] of Object.entries(data.headers)) {
      if (CONNECTOR_AUTH_HEADER_RE.test(hdrKey) && typeof hdrVal === 'string' && hdrVal.trim().length > 0) {
        return true;
      }
    }
  }
  return false;
}

// Exact parity with Phase 0 live terminal audit (tools/aipro/phase0_spike/spike_s2_s3_s4_bridge.mjs).
export function defaultAiProTokenRoots(env = process.env) {
  const home = env.USERPROFILE || env.HOME || os.homedir();
  const agentBase = path.join(home, '.idc-ai', 'agent');
  return {
    ecmTokens: path.join(agentBase, 'ecm-tokens'),
    connectorsUser: path.join(agentBase, 'connectors-user'),
  };
}

export class SessionBridgeReader {
  constructor(roots = null) {
    const defaults = defaultAiProTokenRoots();
    const ecm = typeof roots?.ecmTokens === 'string' && roots.ecmTokens.trim().length > 0
      ? path.resolve(roots.ecmTokens.trim())
      : defaults.ecmTokens;
    const conn = typeof roots?.connectorsUser === 'string' && roots.connectorsUser.trim().length > 0
      ? path.resolve(roots.connectorsUser.trim())
      : defaults.connectorsUser;
    this.roots = { ecmTokens: ecm, connectorsUser: conn };
  }

  #parsePlainJsonObject(filePath) {
    const { bytes } = readLocalFile(filePath, MAX_TOKEN_FILE_BYTES);
    try {
      assertPlainBytes(bytes);
      const text = bytes.toString('utf8').replace(/^\uFEFF/, '').trimStart();
      if (text.startsWith('v1:')) {
        fail('E_TOKEN_ENCRYPTED_UNREADABLE', 'Token file uses encrypted v1 envelope; fall back to B-2', {
          fallbackMode: 'B-2',
        });
      }
      let data;
      try {
        data = JSON.parse(text);
      } catch {
        fail('E_TOKEN_METADATA', 'Token file is not valid JSON');
      }
      gate(data !== null && typeof data === 'object' && !Array.isArray(data), 'E_TOKEN_METADATA');
      return data;
    } finally {
      bytes.fill(0);
    }
  }

  readTokenFileMetadata(filePath) {
    const data = this.#parsePlainJsonObject(filePath);
    const hasAccessToken = typeof data.accessToken === 'string' && data.accessToken.trim().length > 0;
    const expiresAt = typeof data.expiresAt === 'number' || typeof data.expiresAt === 'string' ? data.expiresAt : null;
    return {
      readable: true,
      encryptedV1: false,
      hasAccessToken,
      hasExpiry: expiresAt !== null,
    };
  }

  readReadOnlyAccessToken(filePath) {
    const data = this.#parsePlainJsonObject(filePath);
    gate(typeof data.accessToken === 'string' && data.accessToken.trim().length > 0, 'E_TOKEN_METADATA');
    return {
      accessToken: data.accessToken.trim(),
      expiresAt: data.expiresAt ?? null,
      readOnly: true,
    };
  }

  #auditDirectory(dirPath, kind) {
    const summary = {
      directory: 'missing',
      readable: 0,
      encryptedV1: 0,
      tokenShape: 0,
      rejected: 0,
      errorCodes: [],
      ...(kind === 'connectors' ? {
        missingCredentials: 0,
        missingCredentialSites: [],
        unsafePasswordSites: [],
      } : {}),
    };
    let rootInfo;
    try {
      rootInfo = assertSafeDirChain(dirPath);
    } catch (err) {
      summary.directory = err?.code === 'ENOENT' ? 'missing' : 'unavailable';
      if (summary.directory === 'unavailable') summary.errorCodes.push(String(err?.code || 'E_UNSAFE_PATH'));
      return summary;
    }

    let entries;
    try {
      entries = readdirSync(rootInfo.resolved, { withFileTypes: true }).filter((entry) => (
        kind === 'ecm' ? /\.(?:enc|json)$/i.test(entry.name) : entry.isDirectory()
      ));
      gate(entries.length <= MAX_DIR_ENTRIES, 'E_TOKEN_METADATA');
    } catch (err) {
      summary.directory = 'unavailable';
      summary.errorCodes.push(String(err?.code || 'E_TOKEN_METADATA'));
      return summary;
    }

    for (const entry of entries) {
      try {
        const candidate = resolveSafeChildPath(rootInfo, entry.name);
        if (kind === 'ecm') {
          const meta = this.readTokenFileMetadata(candidate);
          if (!meta.hasAccessToken) {
            fail('E_TOKEN_METADATA', 'Token JSON missing non-empty accessToken field');
          }
          summary.readable += 1;
          summary.tokenShape += 1;
        } else {
          const subInfo = assertSafeDirChain(candidate);
          const credFile = resolveSafeChildPath(subInfo, 'credentials.json');
          const data = this.#parsePlainJsonObject(credFile);
          if (hasNonEmptyPasswordField(data)) {
            summary.unsafePasswordSites.push(entry.name);
          }
          if (!hasNonEmptyConnectorCredentials(data)) {
            fail('E_TOKEN_METADATA', 'Connector credentials JSON missing non-empty authentication fields');
          }
          summary.readable += 1;
          summary.tokenShape += 1;
        }
      } catch (err) {
        const code = String(err?.code || 'E_TOKEN_METADATA');
        if (code === 'E_TOKEN_ENCRYPTED_UNREADABLE') {
          summary.encryptedV1 += 1;
        } else if (code === 'ENOENT' && kind === 'connectors') {
          summary.missingCredentials += 1;
          summary.missingCredentialSites.push(entry.name);
          continue;
        } else {
          summary.rejected += 1;
        }
        if (!summary.errorCodes.includes(code)) summary.errorCodes.push(code);
      }
    }

    try {
      assertSameDirectory(rootInfo);
      summary.directory = 'readable';
    } catch (err) {
      summary.directory = 'unavailable';
      summary.errorCodes.push(String(err?.code || 'E_UNSAFE_PATH'));
    }
    if (kind === 'connectors') {
      summary.missingCredentialSites.sort();
      summary.unsafePasswordSites.sort();
    }
    return summary;
  }

  probeMetadata() {
    const ecmTokens = this.#auditDirectory(this.roots.ecmTokens, 'ecm');
    const connectorsUser = this.#auditDirectory(this.roots.connectorsUser, 'connectors');
    const anyEncrypted = ecmTokens.encryptedV1 > 0 || connectorsUser.encryptedV1 > 0;
    const anyRejected = ecmTokens.rejected > 0 || connectorsUser.rejected > 0;
    const anyUnavailable = ecmTokens.directory === 'unavailable' || connectorsUser.directory === 'unavailable';
    const bridgeReady = !anyEncrypted && !anyRejected && !anyUnavailable
      && ecmTokens.directory === 'readable'
      && ecmTokens.readable > 0
      && ecmTokens.tokenShape > 0;
    return {
      bridgeReady,
      recommendedMode: bridgeReady ? 'B-1-prime' : 'B-2',
      fallbackRequired: !bridgeReady,
      blockingCode: anyEncrypted ? 'E_TOKEN_ENCRYPTED_UNREADABLE' : (anyRejected || anyUnavailable ? 'E_TOKEN_METADATA' : ''),
      readOnly: true,
      tokenValuesExposed: 0,
      ecmTokens,
      connectorsUser,
    };
  }
}
