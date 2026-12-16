# Current State

> 本文件受 40KB 上限约束（AGENTS.md 上下文治理）。恢复状态先读「当前前沿」，不要通读全文；更早条目在
> [2026-12-10 归档](archive/CURRENT_STATE_ARCHIVE_20261210.md)、[2026-11-17 归档](archive/CURRENT_STATE_ARCHIVE_20261117.md) 与 [2026-10-23 归档](archive/CURRENT_STATE_ARCHIVE_20261023.md)。

## 当前前沿（2026-12-16 · PR #9 `refactor/ux-v2` CI 修复与文档收口 + 并行分支状态同步）

**全仓库多线状态（2026-12-16 实测核对）**：
- **主线 PR #9（`refactor/ux-v2` → `main`）**：
  - 已无损合入 iBOM 数模双源并行阶段 1–4（`43bd087`）+ `feat/company-ai-agent`（`aa21a3c`：Phase 0 6/6 Go、AI Pro `r8.1`/`P0′` 单目录运行时与 G3 收尾、TIR 50 列纯内存校验）+ PowerShell 5.1 UTF-8 管道 BOM 修复（`1c47f3d`）；全量回归 `4987 passed, 2 skipped, 0 failed`；
  - 完成主线核心活跃 Markdown 文档全面刷新（2026-12-10）：`README.md`（移除下线 `main.py`、对齐 11 个在库插件版本与最新能力/手册导航）、`docs/API_ENDPOINTS.md`（脚本重生）、`docs/PRODUCTION_OPERATION_GUIDE.md`（第 1–4 节统一为 onedir 单 exe `--excel-worker`/`--agent-cli` 哨兵）、`docs/USER_GUIDE_STANDALONE_EXE.md`（对齐 onedir 与 v2 工作台）、`memory/CONTEXT_MANIFEST.md`（补全 2026-10～12 文档清单）以及本文件归档裁剪（将 2026-11-06～12-03 条目无损迁入 `memory/archive/CURRENT_STATE_ARCHIVE_20261210.md`，严守 40 KB 上限）；
  - 2026-12-16 修复 `.github/workflows/verify-project-map.yml` 在 Ubuntu runner 上缺失 `Flask`/`requests` 导致 `tests/conftest.py` 导入失败的问题，并在 `tests/test_project_map.py` 增加跨平台依赖防回归测试（8/8 通过，含无 Windows 依赖模拟验证）。
- **并行前沿 A（`feat/xiaomo-embed-and-milestone-plan` @ `f755574` + WIP，隔离 worktree，基于 `916e559`）**：
  - 合并**小莫（QwenPaw `1.1.15.9`，兼容 `[1.1.15.9, 1.2.0)`）双回环全页嵌入模式**（`web/embed_{policy,routes,security}.py`、`web/static/embed/`、`vse_boot/embed_control.py`、`integrations/xiaomo/vse-embed-{app,spike}/`）与第 12 个插件 **`plugins/milestone_plan/`（v0.1.0，多轴里程碑主计划）**（Phase 1 多轴画布与级联删轴 UI + Phase 2 PPTX 导出与交付物外键关联）；
  - 已通过 352 项 pytest、地图检查、双嵌入包构建及 Chromium 20 页全页配对/撤销验证（0.766s 恢复覆盖层）；
  - 2026-12-10 23:34 新增未提交的**工作台与项目概览「主计划卡片编辑」重构**（抽取 `web/static/host/milestone-draft.js` 与 `milestone-form.js`，统一 `done`/`current` 状态提交与 409 保草稿，共 16 modified + 4 untracked，含未提交 `VSE-Launcher.spec` 打包依赖补齐）。**待办**：独立复审并提交该未提交重构，在小莫 `1.1.15.9` 真机复验全页控制台与管道撤销后再合回主线。
- **并行前沿 B（`feat/xiaomo-agent-plugin` @ `916e559` + WIP，隔离 worktree）**：
  - 未提交的小莫原生只读驾驶舱插件原型（`docs/XIAOMO_PLUGIN_GUIDE.md`、`integrations/`、`tools/build_xiaomo_plugin.py`、`tests/test_xiaomo_plugin_*.py`），纯只读 `GET /api/vse/*` + 3 个只读 Tool + `/vse` 快捷指令。

**下一步优先顺序**：
1. 推送本轮 CI 修复与文档刷新至 `origin/refactor/ux-v2`，确认 PR #9 GitHub Actions `Project map` 转绿后合并至 `main`，继续以 **VSE-WebUI** 为主力维护迭代；
2. 独立复审并收口 `feat/xiaomo-embed-and-milestone-plan` worktree 中 2026-12-10 23:34 的未提交主计划卡片编辑重构，并清理已合入的 `t3/ce646f5b`；
3. 公司授权终端按需推进三项现场签收：① iBOM 双源归档真机验收（`tools/ibom_login_check.py` → `VSE_IBOM_DUAL_SOURCE=1` 连续 3 工作日观察 → `VSE_TDC_DATA_MODEL_RETIRED=1`）；② `vse-aipro-p0-runtime-20261208.zip` 的 `run_p0_smoke.ps1` 与 `bridge-probe` 复测；③ 小莫 `1.1.15.9` 全页嵌入与管道撤销实机复验，闭环后将 `feat/xiaomo-embed-and-milestone-plan` 合入主线。

---

## 历史前沿（2026-12-08 · feat/vse-webui-aipro-bridge → refactor/ux-v2 集成收口 · 保留 VSE-WebUI 主力 + 封存 AI Pro r8.1/P0′）

**战略与分支集成状态（2026-12-08）**：
- **范围冻结结论（见 `DECISIONS.md`）**：正式取消原定 P1′/P2′「在 IDC AI Pro 内重造整套业务界面并下线 `VSE-WebUI`」计划，停止 AI Pro 抽屉静态 HTML 看板扩张；**保留 `VSE-WebUI` 作为完整工程界面主力**，IDC AI Pro 侧 `r8.1` 与 `P0′` 进入「只维护不扩张」稳定态。
- **双线收口与合并**：
  - `feat/company-ai-agent` 已收口提交 `aa21a3c` 并推送远端（Phase 0 6/6 Go 套件、P0′ 单一运行目录 R4–R10 + G3 三项现场缺陷修复、TIR 50 列纯内存 fail-closed 校验修复）；
  - 基于 `origin/refactor/ux-v2`（`43bd087`，iBOM 数模双源并行阶段 1–4 与评审闭环）切出集成新分支 `feat/vse-webui-aipro-bridge` 并无损合入 `feat/company-ai-agent`（5 个代码/测试冲突 + 3 个文档/地图冲突全部按两侧更严口径语义合并，零回退）。
- **合并关键口径保留清单**：
  - `plugins/sign_daily/importer.py`：保留 `resolve_scan_dir` 先判允许范围再判存在的安全边界 + 单次矩阵读入与 `_header_variant`（47 列 TDC/iBOM 逐字严格校验）；
  - `plugins/sign_daily/rules.py`：保留按来源隔离的 iBOM 状态词（`已发布`/`取消`/`草稿`/`退回` 仅对 `SOURCE_IBOM` 生效）与顺序无关同单多行签署冲突检测（`signers_conflict`）；
  - `plugins/sign_daily/service.py`：同时保留双源 `sourceCounts`、基线长周期/数字状态码门禁、`ibomSignerConflict` 导出阻断与 `scopeProof`；
  - `services/deliverable_form_analysis/`：保留 `TDC_SYNC_EXCLUDED_STATUSES`（不含「取消」，SOR 口径不变）与 `DATA_MODEL_SYNC_EXCLUDED_STATUSES`（数模剔除「取消」）分离定义，并保留 `physical_cost_metrics` / `project_read_rows` / `links.instance_key`；
  - `tests/test_sign_daily_ibom_source.py`：并集保留 `refactor/ux-v2`（一键生成双源计数、目录防探测）与 `feat/company-ai-agent`（iBOM 多行签署冲突、基线长周期/数字状态门禁、`sourceSystem` 往返）全部用例。

**2026-12-08 P0′ G3 与集成验证收尾摘要**：
1. `tools/aipro/p0_templates/run_p0_smoke.ps1`：移除 PowerShell `Copy-Item` / `.NET System.IO.File` 写盘，统一由受管 `$NodeExe` 明文复制/写盘并校验无 16B DLP 容器头；集成回归进一步捕获并修复 UTF-8 控制台（`chcp 65001`）下 PowerShell 5.1 管道向 Node stdin 注入 3 字节 BOM 导致 Base64 位移的缺陷（`1c47f3d`，剥离 BOM 并严校验 Base64 格式）；
2. `tools/aipro/runtime/{db,sign_daily_service}.mjs`：7 处 `createPrivateTempDir()` 切换规范化长路径 `.real`（根治 Windows 8.3 短名 `%TEMP%` 误报 `E_UNSAFE_PATH`），并修复 Windows WAL 并发开库只读降级；
3. `tools/aipro/runtime/session_bridge.mjs`：兼容 `connectors-user/<site>/credentials.json` 非空 `cookies` 对象/数组形态（`authExpired === true` 判无效），披露 `missingCredentials` / `missingCredentialSites` / `unsafePasswordSites`（`tokenValuesExposed` 恒为 `0`）；
4. **集成全量验证证据（干净隔离 worktree，提交 `1c47f3d`）**：
   - 合并焦点回归（7 文件）：`378 passed, 0 failed`（exit `0`）；AI Pro / Agent CLI 套件（8 文件）：`281 passed, 0 failed`（exit `0`）；
   - 全量仓库回归（`python -B -m pytest -p no:cacheprovider tests/ -q`）：**`4987 passed, 2 skipped, 0 failed`**（20m54s，exit `0`，日志 `.runtime/integration-full-pytest-1c47f3d.log`）；
   - `python tools/generate_project_map.py --check` / `flake8`（9 冲突与 TIR 文件） / `node --check`（9 个 `runtime/*.mjs`）均 exit `0`；`schemas/agent_cli_aipro_v1.schema.json`、`web/app.py`、`core/db_manager.py` 无越界改动。
5. 2026-12-08 确定性双分发包（`aa21a3c` 构建基线；若需携带 `1c47f3d` 的 UTF-8 控制台冒烟修复，重跑 `tools/build_aipro_p0_runtime.py` 即可）：
   - 正式生产包：`dist/aipro-p0/vse-aipro-p0-runtime-20261208.zip`（`451,463` B，SHA-256 `0a49cebddc33716fde0a4e3b66e5633ab4ecdcf714ddb4ba836059b9d778ec7e`）
   - 脱敏联调包：`dist/aipro-p0/vse-aipro-p0-sanitized-20261208.zip`（`446,079` B，SHA-256 `0d53422a3eee859c93147d95d89fea0f4603df4ce9057179d4c39d7ec0f42e99`）

---

## 历史前沿（2026-11-20 · refactor/ux-v2 @ 43bd087 · iBOM 数模双源并行阶段 1–4 与两轮评审闭环）

- **阶段 0A/0B 与 SSO 链路取证**：实测 iBOM DMM 报表（`partDigitalModelChange/exportReport.api`）与 `tdc_data_model` 47 列只差第 0 列（`实例号`→`序号`），`NORMAL_LOGIN` 密码错 3 次锁号不自动解锁；SSO 跳转链取证完成（`/fwPlatform/ssoAuth/login.api` 302 → Keycloak `common`/`ibom-front` → `/fwSecurity/ssoAuth/login.api`）；方案与决策见 `docs/PLAN_20261119_IBOM_DMM_DUAL_SOURCE.md` 与 `memory/DECISIONS.md`。
- **阶段 1–4 实施与评审收口**：
  - 阶段 1：`services/ibom_auth.py`（五步登录、密码只发一次不重试、逐跳校验主机）、`services/ibom_client.py`（MD5 头、`checkToken` 重试一次、报表内存返回）、`tools/ibom_login_check.py`；
  - 阶段 2：`services/data_model_dual_source.py`（双源合并、任一侧不完整不发布快照 `dual_source_incomplete`）、`dimensions.sourceSystem`、开关 `VSE_IBOM_DUAL_SOURCE`（默认关）；
  - 阶段 3–4：数模专属剔除集 `DATA_MODEL_SYNC_EXCLUDED_STATUSES`（含「取消」，SOR 不变）、签署日报 iBOM 状态词/人次重算/本地导入、归档手工导入（`services/ibom_manual_feed.py` 30 分钟单次暂存 + `POST /api/p/scheduled-archive/ibom-manual-feed`）、退出开关 `VSE_TDC_DATA_MODEL_RETIRED`、运维指南 §8；
  - 评审与既有失败清零：10 条初审 + 8 条复审 + 1 条终审闭环；修清 `test_glossary_terms_gate` 与 `resolve_scan_dir` 防探测（`test_import_scan_rejects_dir_outside_roots`）；路由契约快照补登 iBOM 手工导入 2 条与签署日报手工基线 7 条。
- **阶段 5 待用户真机验收**：内网运行 `tools/ibom_login_check.py` → `VSE_IBOM_DUAL_SOURCE=1` 连续 3 工作日观察并抽核 → 达标后再设 `VSE_TDC_DATA_MODEL_RETIRED=1`；需 Windows 打包 onedir zip 与自动归档插件 `0.2.0` / 签署日报插件 `.vsepkg`。

---

## 历史前沿（2026-12-08 · P0′ 单一运行目录 R4–R10 全面闭环 + G1 316/316 全绿 + Gemini 4 Carbon R10 G2 零缺陷 PASS）

- **里程碑状态**：**Phase 0 加密终端实机验收（6/6 Go）** 与 **P0′ 单一运行目录底座（M1–M5，历经 R3–R10 八轮双盲只读深审闭环）** 已完成，达成 **G1 全绿（`316/316`，exit `0`）** 与 **Gemini 4 Carbon R10 零缺陷 `PASS`（`P0=0, P1=0, P2=0`）**：
  - 核心产物：`tools/aipro/runtime/` 9 个模块（`io_safe.mjs`、`db.mjs`、`auth_breaker.mjs`、`session_bridge.mjs`、`roster_cas.mjs`、`sign_daily_service.mjs`、`automation_and_collab.mjs`、`wp_adapter.mjs`、`vse_cli.mjs`）、`tools/build_aipro_p0_runtime.py`、`tools/aipro/p0_templates/run_p0_smoke.ps1`、`tests/test_aipro_p0_runtime.py`、`docs/P0_ARCHITECTURE_CONTRACT_20261207.md`、`docs/P0_DEPLOY_AND_ACCEPTANCE_GUIDE.md`；6 个受保护文件（`vse_runtime.mjs`、`schemas/agent_cli_aipro_v1.schema.json`、`services/agent_cli/{aipro,sign_daily}.py`、`web/app.py`、`core/db_manager.py`）零改动。
  - **R7–R10 深度加固闭环要点**：DB 恢复与维护协调（OS 内核级 `.vse_db_coord.sqlite` 维护锁、非递归白名单 stash 清理、开库前只读 schema 验权）；安全发布与零窗口清理（`wx` `fstatSync` + `(dev, ino)` 校验、tombstone 隔离清理）；花名册 XLSX 编码感知 `expat` DTD/ENTITY 拦截与 WP 全产物校验；跨日确定性构建与 NTFS Junction 阻断。
  - **G2 独立只读复审结论**：Gemini 4 Carbon High（R10）`PASS`（`P0=0, P1=0, P2=0`）；GPT 6.2 Astra High R8 全部 12 项与 R9 前 2 项均已闭环并经单测与 Carbon R10 复核覆盖。

---

## 历史前沿（2026-12-07 · Phase 0 加密终端 S1–S6 全量通关记录）

- 在**公司真实加密终端**完成官方完整基线（20/20 文件 SHA-256 核对一致）的 **S1–S6 全量实机验收（6/6 Go）**：
  - **S1（DLP + `node:sqlite`）✅ Go**：真实业务目录 `D:\vse-aipro-runtime` 下 WAL/DELETE 压测与 10 次 `SIGKILL` 恢复 `confirmedLost=0`、`isDLP=false`，全链路写库与产物发布统一锁定受管 `node.exe`；
  - **S2（iBOM 47 列真实原件 + 0 密码重试熔断）✅ Go**：0 密码提交跨重启熔断 + 48 列汇总阻断 + 真实 47 列报表 `S2-ibom-header: PASS`；
  - **S3（Aras 令牌审计 `B-1′`）✅ Go**：`-LiveAuditMode -Only S3` 实测无 `v1:` 密文锁死；
  - **S4（TIR 50 列严门禁）✅ Go**：`plugins/tir_report/service.py` 与 `client.py` 纯内存 50 列校验并入当日熔断（`67 passed`）；
  - **S5（看板 / 原生预览 / 批量台账）✅ Go**：`phase0-dashboard.html` 与明文 `.xlsx` 宿主预览通过；批量台账锁定 Excel/UTF-8 BOM CSV + `base_revision` CAS Diff；
  - **S6（零额度调度通道）✅ Go**：正式淘汰受安全策略拦截的 Windows `schtasks`，锁定 AI Pro 原生脚本型自动化（`summarizeWithAi=false`，0 新会话、0 Token）。

> 更早条目已无损迁入 [2026-12-10 归档](archive/CURRENT_STATE_ARCHIVE_20261210.md)（2026-11-06～12-03）、
> [2026-11-17 归档](archive/CURRENT_STATE_ARCHIVE_20261117.md)（2026-11-01～11-07 与 W1–W8）及
> [2026-10-23 归档](archive/CURRENT_STATE_ARCHIVE_20261023.md)（2026-10-29 及更早）。
