# Context Manifest — VSE Toolbox

Navigation map for the shared Codex + ZCode long-term memory. Any agent in a
new session, after compaction, or after a Codex/ZCode/model switch restores
state from here instead of re-investigating the repository. Memory is
navigation, not proof: the repository is always the source of truth.

## Read order (non-trivial tasks)

1. `AGENTS.md` — collaboration and runtime rules (who may do what).
2. `memory/CURRENT_STATE.md` — current objective, execution frontier,
   exact next action, completion criteria.
3. `memory/RECOVERY_NOTES.md` — required when debugging, or when touching the
   agent harness, crawlers, DPAPI/credentials, Excel COM, or packaging;
   otherwise skim the "do not retry" section.
4. `memory/DECISIONS.md` — when a choice touches something already decided.
5. `PROJECT_MAP.md` — map-first code navigation, task routing, and default-deny
   evidence boundaries.
6. Verify against the repository before working: `git status`, `git diff`,
   `git log --oneline -10`, relevant code and tests.

## Files and update rules

| File | Role | Update policy |
| --- | --- | --- |
| `CURRENT_STATE.md` | Execution frontier; the only file that must always answer "what now?" | Replace wholesale at every milestone checkpoint |
| `RECOVERY_NOTES.md` | Environment pitfalls, failed attempts (do-not-retry), verified root causes | Append + prune; wholesale rewrite allowed; never delete *why* an attempt failed |
| `DECISIONS.md` | Durable decisions that constrain future work | Append-only; supersede, never delete |
| `CONTEXT_MANIFEST.md` | This map: read order, doc freshness, fact priority | Edit only when memory layout or doc inventory changes |

The repository-level `PROJECT_MAP.md` is the Agent-facing code map. It is
generated from an explicit production allowlist and must be checked with
`python tools/generate_project_map.py --check`; it is not part of the memory
layer and does not override source code or tests.

Checkpoint triggers and mechanics are defined in `AGENTS.md` → "Persistent
Project Memory Protocol". A default milestone updates `CURRENT_STATE.md`
only; the other files gain entries only for their corresponding events.

## Local-only state (do not rely on it after a clone or machine change)

- `.superpowers/sdd/<date>-<plan>/progress.md` — SDD ledgers (rulings, task
  progress, AGY audit). Gitignored by design (`.superpowers/sdd/.gitignore`).
- `.agents/runs/TASK-*/` — AGY worker handoffs and evidence. Gitignored.
- `.runtime/` — logs, diagnostics, test output. Gitignored.

Consequence: anything from these that must survive a new clone, a machine
change, or a session loss has to be promoted into `memory/` (committed) at
the checkpoint that produces it.

## Document inventory (freshness)

Tracked documentation, grouped by status:

| Location | Status |
| --- | --- |
| `docs/superpowers/specs/` (dated) | Active convention: per-feature design spec; task-scoped after implementation |
| `docs/superpowers/plans/` (dated) | Consumed execution plans; historical/task-scoped after completion, not default Agent input |
| `docs/API_ENDPOINTS.md` | Generated Web API endpoint inventory (run `tools/generate_api_endpoints.py` to refresh; route behavior remains in code/tests) |
| `docs/*.md` (SCHEDULED_*, EXCEL_*, PRODUCTION_*, USER_GUIDE_*, PROD_DATA_MODEL_*) | Active architecture docs and runbooks (`PRODUCTION_OPERATION_GUIDE.md` §7 covers `.vsepkg`/onedir upgrades, §8 covers TDC+iBOM dual-source) |
| `docs/manual/*.md` | Active user manuals & verification checklists (`签署日报_每日进展与配色使用说明.md`, `签署日报_本地表单生成流程.md`, `新用户验收脚本.md`, `真机核对清单.md`, `验收记录表.md`) |
| `docs/IMPACT_20261118_IBOM_SWITCH.md`, `docs/PLAN_20261119_IBOM_DMM_DUAL_SOURCE.md`, `docs/IBOM_PHASE0A_EVIDENCE_CHECKLIST_20261119.md` | Active iBOM migration assessment, dual-source architecture plan, and Phase 0A evidence record |
| `docs/AIPRO_ZERO_TO_ONE_DEPLOY_GUIDE.md`, `docs/AIPRO_PROD_ACCEPTANCE_GUIDE.md`, `docs/P0_ARCHITECTURE_CONTRACT_20261207.md`, `docs/P0_QUALITY_GATES_20261207.md`, `docs/P0_DEPLOY_AND_ACCEPTANCE_GUIDE.md`, `docs/PHASE0_SPIKE_ACCEPTANCE_20261207.md` | Maintain-only IDC AI Pro (`r8.1` / `P0′`) contracts, deployment guides, and Phase 0 acceptance records (frozen 2026-12-08; VSE-WebUI remains primary UI) |
| `docs/SIGN_DAILY_V2_AUDIT_20261003.md`, `docs/TIR_REPORT_PLUGIN_DESIGN_20261009.md`, `docs/PLUGIN_REFACTOR_PLAN_20261001.md` | Active plugin architecture/audit references (`sign-daily`, `tir-report`, plugin host) |
| `docs/ZCODE_WORKER_RUNTIME.md`, `docs/AGENT_DISPATCH_PROTOCOL_20261022.md` | Active multi-agent worker runtime & dispatch governance docs |
| `memory/archive/CURRENT_STATE_ARCHIVE_{20261023,20261117,20261210}.md` | Read-only historical archives split off from `memory/CURRENT_STATE.md` to enforce the 40KB cap |
| `docs/agents/crawl_source_index.md`, `paa_har_snapshot.md`, `crawler_contract.md` | Reference/evidence summaries for crawler work; raw samples remain default-deny |
| `docs/agents/research_notes.md` | Scratch exploration notes; durable findings must be promoted to memory or active docs |
| `DELIVERABLE_UPDATE_MODES_PILOT_ARCHITECTURE.md` | Active architecture reference for the implemented dual-mode (interactive/background) deliverable sync |
| `DELIVERABLE_UPDATE_MODES_IMPLEMENTATION_PLAN.md` | Consumed sprint plan; historical (kept because the PILOT_ARCHITECTURE doc references it) |
| `PROJECT_OVERVIEW_*.md`, `FRONTEND_REDESIGN_EXECUTION_PLAN.md`, `.codex.yaml`, `docs/agents/{project_state,task,review_feedback,role_*,SOP_worker_coding,implementation_plan}.md` | Deleted 2026-09-02: retired 2026-06 sprint artifacts + four-role agent subsystem (see DECISIONS). Recover via Git history if ever needed |
| `DESIGN.md` | Active UI design-token document (warm cream / coral system adopted by the current dashboard) |
| `GPT_WEB_PROJECT_CONTEXT.md` | External-LLM context snapshot (2026-08-20). Its §6 design constraints are durable (promoted into `DECISIONS.md`), but capability/branch claims are stale (Web Excel tasks and scheduled sync now exist; Python-version claim conflicts with `requirements.txt`). Refresh before reusing it for an external LLM session |
| `docs/PHASE0_*`, `docs/PHASE1_*` | Historical refactor baseline (2026-06) |
| `docs/DELIVERABLE_CONSOLE_AUDIT_20260916.md` | 已实施控制台八项修复的口径、审计及后端验证证据 |
| `docs/DELIVERABLE_CONSOLE_UI_TODO_20260916.md` | 受影响 UI 与用户手工验收清单；尚未验收 |
| `docs/EWO_IMPLEMENTATION_20260915.md` | EWO v2 实施记录及 2026-09-16 控制台补充；历史评审通过链接保留 |
| `README.md` | Active user entrypoint for VSE-WebUI (11 plugins), onedir/Worker/Agent CLI sentinels, and doc navigation; code structure is delegated to `PROJECT_MAP.md` |
| `PROJECT_MAP.md` | Agent-facing generated code map; default navigation entrypoint, allowlist-driven and checked by `tools/generate_project_map.py` |

Document lifecycle rules:

- `Active` documents describe current behavior and must link to their code,
  tests, or memory authority.
- `Generated` documents are refreshed by their named generator and are not
  hand-edited.
- `Historical` plans, snapshots, and consumed designs remain available for
  context but are not default Agent input.
- `Scratch` and session handoff material belongs in `.runtime/` or an explicit
  history area; only durable conclusions are promoted to memory.

## Fact priority on conflict

1. Actual code / runtime behavior
2. Tests / logs
3. Git diff / git history
4. Current configuration (`setup.cfg`, `.agents/config.json`, requirements)
5. `memory/` files (this shared long-term memory)
6. ZCode native project memory (auxiliary)
7. Chat context
8. Model speculation

If memory says "done" but tests fail, tests win — fix the memory at the next
checkpoint, never the evidence.

## Hygiene

- Never store secrets in memory files (no API keys, tokens, passwords,
  cookies, DPAPI payloads). Record only env var names and config locations.
  Secrets live in the DPAPI vault (`core/credential_provider.py`,
  `data/domain-credential.dpapi`, both outside version control).
- Memory files are Markdown, git-tracked, agent-neutral: no session IDs, no
  runtime-private context, nothing only one model can interpret.
- Keep the memory layer lean (currently four files). Adding a file requires
  updating this manifest and the AGENTS.md protocol.
