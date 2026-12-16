# P0′ 统一架构与接口契约（2026-12-07）

> 依据：`docs/P0_QUALITY_GATES_20261207.md`（Q1–Q6, M1–M5, G1–G3）与 Phase 0 S1–S6 公司加密终端实机裁决。  
> 约束：零改动 `schemas/agent_cli_aipro_v1.schema.json`，不触碰 `web/app.py` / `core/db_manager.py`，完全向后兼容 `r8.1`。

## 1. 单一运行目录拓扑（消灭多副本分裂）

生产目标根目录：`D:\vse-aipro-runtime\`（可由 `--runtime-root` 显式指定短路径本地目录，严禁使用 SMB 共享盘或系统敏感目录）。

```text
<runtime-root>/
  MANIFEST.sha256.txt                 # 发行包全量双向 SHA-256 清单
  vse_runtime.mjs                     # 复用既有受管 Python 探测、路径安全、原子发布（与仓内 ../vse_runtime.mjs 相对路径一致）
  runtime/                            # 受管 Node 22 原生 ESM 运行时（零第三方 npm 依赖）
    io_safe.mjs                       # DLP 头校验、受管 Node 明文复制/发布、纯 Node XLSX & BOM-CSV、脱敏
    db.mjs                            # node:sqlite (WAL) 单写权威库、迁移、单调租约、幂等发布、VACUUM INTO 备份与可回滚恢复
    auth_breaker.mjs                  # 0 密码提交跨重启熔断器、配置递归安全校验
    session_bridge.mjs                # B-1′ 隔离只读令牌桥（对齐 ~/.idc-ai/agent/{ecm-tokens,connectors-user}）
    sign_daily_service.mjs            # iBOM/TDC 47 列入库、vse_core 纯内存计算、<=400KiB 看板 + 全量明文 XLSX
    roster_cas.mjs                    # 花名册模板导出（.xlsx / UTF-8 BOM .csv）+ previewToken CAS Diff 入库/回滚
    automation_and_collab.mjs         # AI Pro 原生脚本自动化 0 Token 规格生成 + 邮件/飞书一次性人工确认载荷
    wp_adapter.mjs                    # 真实 IDC AI Pro WorkPackage 宿主 --request/--result 协议适配器
    vse_cli.mjs                       # 统一单一入口 CLI
  vse_core/                           # 唯一权威无状态 Python 计算内核（消灭 3x 副本分裂）
  data/                               # 运行态数据（永不打包进发行 zip）
    vse_state.sqlite                  # 唯一权威状态库（受管 Node 独占写）
    outputs/                          # 受管 Node 发布的明文日报/看板/明细产物
    backups/                          # 受管 Node 原子明文备份
  skills/vse-sign-daily-p0/           # 薄包装 Skill（指向默认运行根 D:\vse-aipro-runtime\runtime\vse_cli.mjs）
  workpackages/vse-sign-daily-p0/     # 薄包装 WorkPackage（动态解析运行根调用 runtime/wp_adapter.mjs）
  scripts/run_p0_smoke.ps1            # 仓库外独立空目录一键冒烟脚本
  samples/                            # 合成 47 列 iBOM / TDC / 48 列汇总样例
```

## 2. `vse_state.sqlite` 单写 Schema 契约（v3）

- **唯一写入者**：AI Pro 受管 `node.exe`（Node 22 `node:sqlite` `DatabaseSync`）。
- **连接参数**：`PRAGMA journal_mode = WAL`（支持显式 `DELETE` 回退）、`PRAGMA busy_timeout = 10000`、`PRAGMA synchronous = FULL`、`PRAGMA foreign_keys = ON`。
- **打开前门禁**：使用 `lstatSync` 检查主库及 `-wal`/`-shm`/`-journal` 旁文件（拒绝悬空符号链接），校验非 DLP 容器头 `17da5fa01633cd9abc5b6cbf14aa1e33` 且主库以 `SQLite format 3\0` 开头。

| 表名 | 核心列与约束 | 职责 |
| --- | --- | --- |
| `schema_migrations` | `version INTEGER PK`, `applied_at TEXT` | 幂等版本迁移（当前 v3） |
| `snapshots` | `id TEXT PK`, `source_system CHECK IN ('ibom','tdc','dual')`, `project TEXT`, `tdc_project TEXT`, `business_date TEXT`, `baseline_date TEXT`, `input_sha256 TEXT`, `baseline_sha256 TEXT`, `source_file_name TEXT`, `row_count INT`, `summary_json TEXT`, `artifacts_json TEXT`, `output_dir TEXT`, `stage_dir TEXT`, `idempotency_key TEXT UNIQUE`, `request_fingerprint TEXT`, `allow_degraded INT`, `degraded INT`, `lease_name TEXT`, `lease_owner TEXT`, `lease_fence INT`, `status CHECK IN ('publishing','published','failed','superseded')`, `created_at TEXT` | 按 `source_system` + `(lease_name, lease_fence)` 严格隔离的两阶段签署快照 |
| `sync_leases` | `name TEXT PK`, `owner TEXT`, `fence INTEGER NOT NULL`, `acquired_at TEXT`, `expires_at INTEGER NOT NULL` | 跨进程互斥租约与单调 `fence` 栅栏 |
| `published_jobs` | `idempotency_key TEXT PK`, `request_fingerprint TEXT`, `lease_name TEXT`, `fence INTEGER`, `snapshot_id TEXT`, `result_json TEXT`, `published_at TEXT` | 幂等发布表，同键严格仅生效 1 次 |
| `auth_breakers` | `site TEXT PK`, `state CHECK IN ('ok','needs_reauth')`, `reason_code TEXT`, `http_status INT`, `latched_at TEXT`, `last_probe_at TEXT`, `probe_count INT`, `password_submissions INT DEFAULT 0 CHECK (password_submissions = 0)`, `last_valid_snapshot_id TEXT` | 跨重启持久熔断，DB 约束级锁定密码提交 = 0 |
| `config_revisions` | `dataset TEXT`, `revision INT`, `sha256 TEXT`, `row_count INT`, `payload_json TEXT`, `diff_json TEXT`, `actor TEXT`, `note TEXT`, `created_at TEXT`, `PK(dataset, revision)` | 台账版本历史与 CAS 唯一真源 |
| `roster_entries` | `name TEXT PK`, `department TEXT NOT NULL`, `team TEXT`, `responsibility TEXT`, `updated_revision INT NOT NULL` | 当前生效花名册（与 `config_revisions` 同事务原子更新） |
| `collab_drafts` | `draft_id TEXT PK`, `channel CHECK IN ('mail','feishu')`, `snapshot_id TEXT NOT NULL`, `status CHECK IN ('draft_pending_confirm','confirmed_ready','cancelled')`, `recipient_summary TEXT`, `payload_json TEXT`, `confirmation_digest TEXT`, `created_at TEXT`, `confirmed_at TEXT`, `confirmed_by TEXT` | 只读快照催办草稿与强制人工确认门禁 |
| `audit_log` | `id INTEGER PK AUTOINCREMENT`, `ts TEXT`, `action TEXT`, `actor TEXT`, `target TEXT`, `status TEXT`, `code TEXT`, `detail_json TEXT` | 脱敏审计流水 |

## 3. `vse_cli.mjs` 公共 CLI 契约

- 所有命令输出单行/格式化 UTF-8 JSON Envelope：`{ ok, command, code, data, warnings }`，所有错误码闭集且经过敏感信息脱敏。
- 关键闭集错误码：`E_DLP_CONTAINER`、`E_UNSAFE_PATH`、`E_DB_CORRUPT`、`E_DB_BUSY`、`E_LEASE_BUSY`、`E_STALE_LEASE`、`E_UNSAFE_CREDENTIAL_MODE`、`E_AUTH_EXPIRED`、`E_TOKEN_ENCRYPTED_UNREADABLE`、`E_TOKEN_METADATA`、`E_MERGED_SUMMARY`、`E_WORKBOOK_HEADERS`、`E_CROSS_SOURCE_BASELINE`、`E_BASELINE_PAIR_REQUIRED`、`E_ARTIFACT_TAMPERED`、`E_CAS_CONFLICT`、`E_ROSTER_INVALID`、`E_ROSTER_BUDGET`、`E_DASHBOARD_BUDGET`、`E_DASHBOARD_POLICY`、`E_UNEXPANDED_PATH`、`E_SNAPSHOT_NOT_FOUND`、`E_HUMAN_CONFIRM_REQUIRED`、`E_INVALID_CONFIRM_DIGEST`、`E_CONFIRM_DIGEST_MISMATCH`。
- 看板静默约束（`sign_daily_service.mjs` 落盘前硬断言）：UTF-8 字节数 `<= 409600`、零 `https?://` 外链、零 `localStorage`/`sessionStorage`/`indexedDB`、零 `download=`/`URL.createObjectURL`、零 `fetch(`/`XMLHttpRequest`。
- 自动化规格硬约束（`automation_and_collab.mjs`）：`target.kind === 'script'`、`summarizeWithAi === false`、`policy.misfire === 'fire_once'`、`policy.concurrency === 'forbid'`，拒绝任何含 `$env:` / `%VAR%` 或非绝对路径的命令。
