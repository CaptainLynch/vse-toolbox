// P0′ 单一入口受管 Node CLI（结构化参数、白名单站点熔断、一次性确认、闭集脱敏报错）。
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  assertSafeDirChain,
  ensureLocalDirectory,
  resolveManagedPython,
} from '../vse_runtime.mjs';
import {
  getBreakerStatus,
  recordAuthProbe,
  unlockBreakerAfterManualRelogin,
  validateConnectorConfigNoSecrets,
} from './auth_breaker.mjs';
import {
  buildScriptAutomationSpec,
  confirmCollabDraft,
  createCollabDraft,
} from './automation_and_collab.mjs';
import {
  checkDbIntegrity,
  createPlainDbBackup,
  openStateDb,
  resolveStateDbPath,
  restorePlainDbBackup,
} from './db.mjs';
import {
  VseRuntimeError,
  fail,
  gate,
  normalizeExternalErrorCode,
  readExistingFileUtf8Safe,
  redactSensitiveText,
  resolveVseCoreDir,
  sanitizeForJson,
} from './io_safe.mjs';
import {
  commitRosterChanges,
  exportRosterTemplate,
  getCurrentRosterState,
  previewRosterDiff,
  rollbackRosterToRevision,
  seedRosterIfEmpty,
} from './roster_cas.mjs';
import { SessionBridgeReader } from './session_bridge.mjs';
import {
  inspectSignDailyInput,
  runSignDailyPipeline,
} from './sign_daily_service.mjs';

const THIS_DIR = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_RUNTIME_ROOT = path.resolve(THIS_DIR, '..');

const KNOWN_COMMANDS = new Set([
  'help', 'init', 'health', 'bridge-probe',
  'sign-daily.run', 'sign-daily.inspect',
  'roster.status', 'roster.export', 'roster.diff', 'roster.commit', 'roster.rollback',
  'breaker.status', 'breaker.check-config', 'breaker.probe', 'breaker.unlock',
  'automation.render-spec',
  'collab.draft', 'collab.confirm',
  'backup.create', 'backup.restore',
]);

function parseStrictRevisionFlag(raw, { required = false, flagName = '--base-revision' } = {}) {
  if (raw === undefined) {
    if (required) fail('E_CAS_CONFLICT', `${flagName} is required`);
    return null;
  }
  gate(typeof raw === 'string' && /^[1-9]\d*$/.test(raw.trim()),
    'E_CAS_CONFLICT', `${flagName} must be a positive integer`);
  return Number(raw.trim());
}

function parseCli(argv) {
  const positionals = [];
  // Null-prototype maps prevent prototype collisions like --toString / --constructor (Astra R6 P2-6).
  const flags = Object.create(null);
  const multiFlags = Object.create(null);
  for (let i = 0; i < argv.length; i++) {
    const tok = String(argv[i]);
    if (tok.startsWith('--')) {
      const eq = tok.indexOf('=');
      let key;
      let val;
      if (eq > 0) {
        key = tok.slice(2, eq);
        val = tok.slice(eq + 1);
      } else if (i + 1 < argv.length && !String(argv[i + 1]).startsWith('--')) {
        key = tok.slice(2);
        val = String(argv[++i]);
      } else {
        key = tok.slice(2);
        val = true;
      }
      flags[key] = val;
      if (!multiFlags[key]) multiFlags[key] = [];
      multiFlags[key].push(val);
    } else {
      positionals.push(tok);
    }
  }
  return { positionals, flags, multiFlags };
}

function resolveRuntimeRoot(flags) {
  const target = typeof flags['runtime-root'] === 'string'
    ? path.resolve(flags['runtime-root'])
    : DEFAULT_RUNTIME_ROOT;
  ensureLocalDirectory(target);
  return assertSafeDirChain(target).resolved;
}

function withDb(runtimeRoot, flags, fn) {
  const dbPath = resolveStateDbPath(runtimeRoot);
  const journalMode = flags['journal-mode'] === 'DELETE' ? 'DELETE' : 'WAL';
  const db = openStateDb(dbPath, { journalMode });
  try {
    return fn(db, dbPath);
  } finally {
    db.close();
  }
}

function handleCommand(positionals, flags, multiFlags) {
  const [group, action] = positionals;
  const cmdName = action ? `${group}.${action}` : (group || 'help');
  const coreDir = typeof flags['vse-core'] === 'string' ? flags['vse-core'] : null;

  // Never silently return exit 0 help if caller passed unknown host flags like --request/--result (P0-4).
  if (!group && Object.keys(flags).length > 0 && flags.help !== true) {
    fail('E_UNKNOWN_COMMAND', 'Missing subcommand; use explicit command or workpackage entrypoint');
  }

  if (!group || group === 'help' || flags.help === true) {
    return {
      command: 'help',
      data: {
        commands: [
          'init', 'health', 'bridge-probe',
          'sign-daily run', 'sign-daily inspect',
          'roster status', 'roster export', 'roster diff', 'roster commit', 'roster rollback',
          'breaker status', 'breaker check-config', 'breaker probe', 'breaker unlock',
          'automation render-spec',
          'collab draft', 'collab confirm',
          'backup create', 'backup restore',
        ],
      },
    };
  }

  if (group === 'bridge-probe') {
    const hasCustomEcm = typeof flags['ecm-dir'] === 'string' && flags['ecm-dir'].trim().length > 0;
    const hasCustomConn = typeof flags['connectors-dir'] === 'string' && flags['connectors-dir'].trim().length > 0;
    if (hasCustomEcm || hasCustomConn) {
      gate(
        process.env.VSE_AIPRO_ALLOW_CUSTOM_BRIDGE_ROOTS === '1',
        'E_UNSAFE_BRIDGE_ROOT',
        'Custom bridge roots are disabled in production mode; use AI Pro default token directories',
      );
    }
    const roots = {
      ecmTokens: hasCustomEcm ? flags['ecm-dir'].trim() : undefined,
      connectorsUser: hasCustomConn ? flags['connectors-dir'].trim() : undefined,
    };
    const reader = new SessionBridgeReader(roots);
    return { command: 'bridge-probe', data: reader.probeMetadata() };
  }

  if (group === 'automation' && action === 'render-spec') {
    const runtimeRoot = typeof flags['runtime-root'] === 'string' ? flags['runtime-root'] : DEFAULT_RUNTIME_ROOT;
    const nodeExe = typeof flags['node-exe'] === 'string' ? flags['node-exe'] : process.execPath;
    let cliArgs;
    if (typeof flags['args-json'] === 'string') {
      let parsed;
      try { parsed = JSON.parse(flags['args-json']); } catch { fail('E_INVALID_REQUEST', '--args-json must be valid JSON array'); }
      gate(Array.isArray(parsed) && parsed.length > 0 && parsed.every((x) => typeof x === 'string'),
        'E_INVALID_REQUEST', '--args-json must be non-empty string array');
      cliArgs = parsed;
    } else if (Array.isArray(multiFlags.arg) && multiFlags.arg.length > 0) {
      cliArgs = multiFlags.arg.map((x) => String(x));
    } else if (typeof flags.subcommand === 'string') {
      gate(!/\s/.test(flags.subcommand.trim()), 'E_UNSAFE_ARGUMENT',
        'Whitespace-delimited --subcommand is deprecated; pass --args-json or repeated --arg');
      cliArgs = [flags.subcommand.trim()];
    } else {
      cliArgs = ['health'];
    }
    const spec = buildScriptAutomationSpec({
      name: typeof flags.name === 'string' ? flags.name : undefined,
      summary: typeof flags.summary === 'string' ? flags.summary : undefined,
      runtimeRoot,
      nodeExe,
      cliArgs,
    });
    return { command: 'automation.render-spec', data: spec };
  }

  const runtimeRoot = resolveRuntimeRoot(flags);

  if (group === 'init') {
    return {
      command: 'init',
      data: withDb(runtimeRoot, flags, (db, dbPath) => {
        const seed = seedRosterIfEmpty(db, {
          vseCoreDir: coreDir,
          seedFilePath: typeof flags['seed-file'] === 'string' ? flags['seed-file'] : null,
        });
        const integrity = checkDbIntegrity(db, dbPath);
        return {
          runtimeRoot,
          dbPath,
          integrity,
          roster: { seeded: seed.seeded, revision: seed.revision, rowCount: seed.rowCount, sha256: seed.sha256 },
        };
      }),
    };
  }

  if (group === 'health') {
    return {
      command: 'health',
      data: withDb(runtimeRoot, flags, (db, dbPath) => {
        const integrity = checkDbIntegrity(db, dbPath);
        let managedPython = null;
        let pythonStatus = 'ok';
        try {
          managedPython = resolveManagedPython();
        } catch (err) {
          pythonStatus = err?.code || 'missing';
        }
        const roster = getCurrentRosterState(db);
        const breakers = db.prepare('SELECT site, state, reason_code, password_submissions FROM auth_breakers ORDER BY site').all();
        return {
          runtimeRoot,
          nodeVersion: process.version,
          vseCoreDir: resolveVseCoreDir(coreDir),
          managedPython,
          pythonStatus,
          integrity,
          roster: { revision: roster.revision, rowCount: roster.rowCount },
          breakers,
        };
      }),
    };
  }

  if (group === 'sign-daily' && action === 'inspect') {
    return {
      command: 'sign-daily.inspect',
      data: withDb(runtimeRoot, flags, (db) => {
        seedRosterIfEmpty(db, { vseCoreDir: coreDir });
        return inspectSignDailyInput({
          db,
          inputFile: flags['input-file'],
          businessDate: flags['business-date'],
          project: typeof flags.project === 'string' ? flags.project : null,
          projectFilter: typeof flags['project-filter'] === 'string' ? flags['project-filter'] : null,
          baselineFile: typeof flags['baseline-file'] === 'string' ? flags['baseline-file'] : null,
          baselineDate: typeof flags['baseline-date'] === 'string' ? flags['baseline-date'] : null,
          autoBaseline: flags['auto-baseline'] === true || flags['auto-baseline'] === 'true',
          reviewOffset: typeof flags['review-offset'] === 'string' ? flags['review-offset'] : null,
          reviewDigest: typeof flags['review-digest'] === 'string' ? flags['review-digest'] : null,
          vseCoreDir: coreDir,
        });
      }),
    };
  }

  if (group === 'sign-daily' && action === 'run') {
    return {
      command: 'sign-daily.run',
      data: withDb(runtimeRoot, flags, (db) => {
        seedRosterIfEmpty(db, { vseCoreDir: coreDir });
        const allowDegraded = flags['allow-degraded'] === true || flags['allow-degraded'] === 'true';
        return runSignDailyPipeline(db, {
          runtimeRoot,
          inputFile: flags['input-file'],
          project: flags.project,
          businessDate: flags['business-date'],
          baselineFile: typeof flags['baseline-file'] === 'string' ? flags['baseline-file'] : null,
          baselineDate: typeof flags['baseline-date'] === 'string' ? flags['baseline-date'] : null,
          autoBaseline: flags['auto-baseline'] === true || flags['auto-baseline'] === 'true',
          conclusionsFile: typeof flags['conclusions-file'] === 'string' ? flags['conclusions-file'] : null,
          outputParentDir: typeof flags['out-parent'] === 'string' ? flags['out-parent'] : null,
          outputFolderName: typeof flags['out-name'] === 'string' ? flags['out-name'] : null,
          idempotencyKey: typeof flags['idempotency-key'] === 'string' ? flags['idempotency-key'] : null,
          site: typeof flags.site === 'string' ? flags.site : null,
          allowDegraded,
          richPng: flags['no-rich-png'] !== true && flags['no-rich-png'] !== 'true',
          vseCoreDir: coreDir,
        });
      }),
    };
  }

  if (group === 'roster') {
    return {
      command: cmdName,
      data: withDb(runtimeRoot, flags, (db) => {
        seedRosterIfEmpty(db, { vseCoreDir: coreDir });
        if (action === 'status') {
          const st = getCurrentRosterState(db);
          return { dataset: st.dataset, revision: st.revision, rowCount: st.rowCount, sha256: st.sha256, createdAt: st.createdAt };
        }
        if (action === 'export') {
          return exportRosterTemplate(db, {
            format: typeof flags.format === 'string' ? flags.format : 'xlsx',
            outDir: typeof flags['out-dir'] === 'string' ? flags['out-dir'] : path.join(runtimeRoot, 'data', 'exports'),
            fileName: typeof flags['file-name'] === 'string' ? flags['file-name'] : null,
          });
        }
        if (action === 'diff') {
          return previewRosterDiff(db, {
            inputPath: flags.input,
            baseRevision: parseStrictRevisionFlag(flags['base-revision'], { required: false, flagName: '--base-revision' }),
            vseCoreDir: coreDir,
          });
        }
        if (action === 'commit') {
          return commitRosterChanges(db, {
            inputPath: flags.input,
            baseRevision: parseStrictRevisionFlag(flags['base-revision'], { required: false, flagName: '--base-revision' }),
            previewToken: typeof flags['preview-token'] === 'string' ? flags['preview-token'] : null,
            allowEmpty: flags['allow-empty'] === true || flags['allow-empty'] === 'true',
            actor: typeof flags.actor === 'string' ? flags.actor : 'human',
            note: typeof flags.note === 'string' ? flags.note : '',
            vseCoreDir: coreDir,
          });
        }
        if (action === 'rollback') {
          return rollbackRosterToRevision(db, {
            targetRevision: parseStrictRevisionFlag(flags['target-revision'], { required: true, flagName: '--target-revision' }),
            baseRevision: parseStrictRevisionFlag(flags['base-revision'], { required: true, flagName: '--base-revision' }),
            actor: typeof flags.actor === 'string' ? flags.actor : 'human',
            note: typeof flags.note === 'string' ? flags.note : '',
            vseCoreDir: coreDir,
          });
        }
        fail('E_UNKNOWN_COMMAND', 'Unsupported roster subcommand');
      }),
    };
  }

  if (group === 'breaker') {
    if (action === 'check-config') {
      const cfgFile = typeof flags.file === 'string'
        ? flags.file
        : (typeof flags['config-file'] === 'string' ? flags['config-file'] : null);
      gate(typeof cfgFile === 'string' && cfgFile.trim().length > 0, 'E_INVALID_REQUEST', '--file or --config-file required');
      const obj = JSON.parse(readExistingFileUtf8Safe(cfgFile, 512 * 1024));
      return { command: cmdName, data: validateConnectorConfigNoSecrets(obj) };
    }
    return {
      command: cmdName,
      data: withDb(runtimeRoot, flags, (db) => {
        gate(typeof flags.site === 'string' && flags.site.trim().length > 0, 'E_INVALID_SITE', '--site required');
        const site = flags.site.trim();
        if (action === 'status') return getBreakerStatus(db, site);
        if (action === 'probe') {
          gate(flags['http-status'] !== undefined, 'E_INVALID_PROBE', '--http-status is required');
          return recordAuthProbe(db, site, {
            httpStatus: Number(flags['http-status']),
            location: typeof flags.location === 'string' ? flags.location : '',
            bodySnippet: typeof flags['body-snippet'] === 'string' ? flags['body-snippet'] : '',
          }, {
            lastValidSnapshotId: typeof flags['last-snapshot'] === 'string' ? flags['last-snapshot'] : null,
          });
        }
        if (action === 'unlock') {
          return unlockBreakerAfterManualRelogin(db, site, {
            httpStatus: flags['http-status'] !== undefined ? Number(flags['http-status']) : null,
            location: typeof flags.location === 'string' ? flags.location : '',
            bodySnippet: typeof flags['body-snippet'] === 'string' ? flags['body-snippet'] : '',
            manualReloginConfirmed: flags['manual-relogin-confirmed'] === true || flags['manual-relogin-confirmed'] === 'true',
            probeId: typeof flags['probe-id'] === 'string' ? flags['probe-id'] : '',
          });
        }
        fail('E_UNKNOWN_COMMAND', 'Unsupported breaker subcommand');
      }),
    };
  }

  if (group === 'collab') {
    return {
      command: cmdName,
      data: withDb(runtimeRoot, flags, (db) => {
        if (action === 'draft') {
          const recips = typeof flags.recipients === 'string'
            ? flags.recipients.split(',').map((s) => s.trim()).filter(Boolean)
            : [];
          return createCollabDraft(db, {
            channel: flags.channel,
            snapshotId: flags['snapshot-id'],
            recipients: recips,
            note: typeof flags.note === 'string' ? flags.note : '',
          });
        }
        if (action === 'confirm') {
          return confirmCollabDraft(db, {
            draftId: flags['draft-id'],
            confirmationDigest: flags.digest,
            humanConfirmed: flags['human-confirmed'] === true || flags['human-confirmed'] === 'true',
            confirmedBy: typeof flags['confirmed-by'] === 'string' ? flags['confirmed-by'] : 'human',
          });
        }
        fail('E_UNKNOWN_COMMAND', 'Unsupported collab subcommand');
      }),
    };
  }

  if (group === 'backup') {
    const dbPath = resolveStateDbPath(runtimeRoot);
    if (action === 'create') {
      return {
        command: cmdName,
        data: withDb(runtimeRoot, flags, (db, p) => createPlainDbBackup(
          db,
          p,
          typeof flags['backup-dir'] === 'string' ? flags['backup-dir'] : path.join(runtimeRoot, 'data', 'backups'),
          typeof flags.label === 'string' ? flags.label : 'manual',
        )),
      };
    }
    if (action === 'restore') {
      gate(typeof flags.file === 'string', 'E_INVALID_REQUEST', '--file required');
      return {
        command: cmdName,
        data: restorePlainDbBackup(flags.file, dbPath),
      };
    }
  }

  fail('E_UNKNOWN_COMMAND', 'Unsupported command');
}

export function main(argv = process.argv.slice(2)) {
  let safeCmdName = 'unknown';
  try {
    const { positionals, flags, multiFlags } = parseCli(argv);
    const candidateCmd = positionals.slice(0, 2).join('.');
    safeCmdName = KNOWN_COMMANDS.has(candidateCmd) ? candidateCmd : 'unknown';
    const out = handleCommand(positionals, flags, multiFlags);
    process.stdout.write(JSON.stringify(sanitizeForJson({
      ok: true,
      command: out.command,
      code: '',
      data: out.data,
      warnings: [],
    })) + '\n');
    return 0;
  } catch (err) {
    const isKnown = err instanceof VseRuntimeError;
    const code = normalizeExternalErrorCode(err?.code, 'E_UNEXPECTED');
    const message = isKnown
      ? redactSensitiveText(err.message)
      : (code !== 'E_UNEXPECTED' ? `Runtime boundary rejected operation (${code})` : 'Internal runtime failure');
    const detail = isKnown && err.detail !== undefined
      ? sanitizeForJson(err.detail)
      : null;
    process.stdout.write(JSON.stringify({
      ok: false,
      command: safeCmdName,
      code,
      message,
      detail,
    }) + '\n');
    return 1;
  }
}

const selfPath = path.resolve(fileURLToPath(import.meta.url));
const invokedPath = process.argv[1] ? path.resolve(process.argv[1]) : '';
if (
  invokedPath &&
  (process.platform === 'win32'
    ? invokedPath.toLowerCase() === selfPath.toLowerCase()
    : invokedPath === selfPath)
) {
  process.exitCode = main();
}
