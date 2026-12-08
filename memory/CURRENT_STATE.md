# Current State

> 本文件受 40KB 上限约束（AGENTS.md 上下文治理）。恢复状态先读「当前前沿」，不要通读全文；更早条目在
> [2026-11-17 归档](archive/CURRENT_STATE_ARCHIVE_20261117.md) 与 [2026-10-23 归档](archive/CURRENT_STATE_ARCHIVE_20261023.md)。

## 当前前沿（2026-12-08 · feat/vse-webui-aipro-bridge → refactor/ux-v2 集成收口 · 保留 VSE-WebUI 主力 + 封存 AI Pro r8.1/P0′）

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
   - `python tools/generate_project_map.py --check` / `flake8`（9 冲突与 TIR 文件，顺手清理 `test_plugin_tir_report.py:103` F541） / `node --check`（9 个 `runtime/*.mjs`）均 exit `0`；`schemas/agent_cli_aipro_v1.schema.json`、`web/app.py`、`core/db_manager.py` 无越界改动。
5. 2026-12-08 确定性双分发包（`aa21a3c` 构建基线；若需携带 `1c47f3d` 的 UTF-8 控制台冒烟修复，重跑 `tools/build_aipro_p0_runtime.py` 即可）：
   - 正式生产包：`dist/aipro-p0/vse-aipro-p0-runtime-20261208.zip`（`451,463` B，SHA-256 `0a49cebddc33716fde0a4e3b66e5633ab4ecdcf714ddb4ba836059b9d778ec7e`）
   - 脱敏联调包：`dist/aipro-p0/vse-aipro-p0-sanitized-20261208.zip`（`446,079` B，SHA-256 `0d53422a3eee859c93147d95d89fea0f4603df4ce9057179d4c39d7ec0f42e99`）

**下一步**：
1. 审阅并合并 `refactor/ux-v2` → `main` PR 后，继续以 `VSE-WebUI` 为主力维护与迭代；
2. 公司授权终端按需分别完成：① iBOM 双源归档真机验收（`tools/ibom_login_check.py` → `VSE_IBOM_DUAL_SOURCE=1` 连续 3 个工作日观察 → 达标后设 `VSE_TDC_DATA_MODEL_RETIRED=1`）；② `vse-aipro-p0-runtime-20261208.zip` 的 `run_p0_smoke.ps1` 与 `bridge-probe` 复测闭环；
3. 后续按独立需求把高价值成果回流至 `VSE-WebUI`（如无头 Pillow 图表 `.eml`、受管 Node 写盘适配器等）。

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

**里程碑状态**：
- **Phase 0 加密终端实机验收（6/6 Go）** 与 **P0′ 单一运行目录底座（M1–M5，历经 R3–R10 八轮双盲只读深审闭环）** 已完成，达成 **G1 全绿（`316/316`，exit `0`）** 与 **Gemini 4 Carbon R10 零缺陷 `PASS`（`P0=0, P1=0, P2=0`）**：
  - 核心产物：`tools/aipro/runtime/` 9 个模块（`io_safe.mjs`、`db.mjs`、`auth_breaker.mjs`、`session_bridge.mjs`、`roster_cas.mjs`、`sign_daily_service.mjs`、`automation_and_collab.mjs`、`wp_adapter.mjs`、`vse_cli.mjs`）、`tools/build_aipro_p0_runtime.py`、`tools/aipro/p0_templates/run_p0_smoke.ps1`、`tests/test_aipro_p0_runtime.py`、`docs/P0_ARCHITECTURE_CONTRACT_20261207.md`、`docs/P0_DEPLOY_AND_ACCEPTANCE_GUIDE.md`；6 个受保护文件（`vse_runtime.mjs`、`schemas/agent_cli_aipro_v1.schema.json`、`services/agent_cli/{aipro,sign_daily}.py`、`web/app.py`、`core/db_manager.py`）零改动。
  - **R7–R10 深度加固闭环要点**：
    - DB 恢复与维护协调（`db.mjs`）：OS 内核级 `.vse_db_coord.sqlite` `BEGIN EXCLUSIVE` 维护锁；即时回滚与启动恢复共用唯一 `executeRollingBackLocked`（写 `rolling_back` 状态失败即停止不搬文件、`hadOriginalMain` 持久化处理无原主库首次恢复回滚、无条件恢复全部暂存侧文件不依赖滞后 `movedFiles`）；彻底消除递归 `rmSync`，改用非递归白名单 `removeKnownRestoreStashDir`（拒绝删除未识别文件/子目录/符号链接）；死 PID 空/临时初始化 stash 自动清理、损坏 `.restore_state.json` 与异名 `targetName` 均 fail-closed 报 `E_DB_CORRUPT`；`openStateDb` 创建连接标记 `{ path, stat }` 后二次扫描 `listRestoreStashNames` 纳入 `try/catch` 防泄露，且可写开库在 `PRAGMA journal_mode = WAL` 前先经 `assertDbSchemaOwnershipOrEmpty`（查全量非 `sqlite_` 对象，覆盖视图/`sqlitex` 表）只读验权不篡改外来库字节；
    - 安全发布与零窗口清理（`io_safe.mjs` + `sign_daily_service.mjs`）：`writeNewFilePinned` 记录 `wx` `fstatSync` 并在异常时按 `(dev, ino)` 清理半成品；`promoteStagedDir` 双向校验 `stageStat`、落盘文件数、逐文件明文/摘要及最终身份，SQLite 提交前复核目录 `(dev, ino)` 与 `.vse_snapshot_owner.json`；`quarantineAndRemoveFlatDir` 先只读预检 `expectedSnapshotId`（零误改名）再 tombstone 隔离重命名、`chdir` 锚定、常规文件逐个 `unlinkSync` + 非递归 `rmdirSync`，删除前任意异常由 `restoreQuarantined` 还原原名，`readOwnerMarkerInCwd` 安全容错返回 `null`；
    - 花名册 XLSX 与 WP 边界（`roster_cas.mjs` / `wp_adapter.mjs`）：编码感知 `xml.parsers.expat` 拦截 UTF-8/UTF-16 等全编码 DTD/ENTITY 并覆盖全部实际解析的关系目标（含非 `.xml` 后缀如 `.bin`），拦截重复 ZIP 归档成员、`casefold()` 工作表重名与大写 `.XML` 公式表，精确区分退出码 7/8/9/10；WP 重放校验全量持久化产物（含归档 `source_input.xlsx`），`validateRequiredRunId` 采用与 Python 3 `str.strip()` 1,114,112 码点零差异的 `PY_STRIP_WS_RE`；
    - 打包器与冒烟脚本（`build_aipro_p0_runtime.py` / `run_p0_smoke.ps1`）：固定无日期 `MANIFEST.sha256.txt` 头与 `ZipInfo(2026,1,1,0,0,0)` 实现跨日确定性构建；跨进程 `sqlite3` `BEGIN EXCLUSIVE` 目标发布锁（位于系统临时目录）覆盖复核/备份/双替换/回滚；拒绝孤立 `.sha256`、`os.replace(tmp_sha, sha_file)` 成功后立即复位 `zip_replaced = False` 且回滚失败保留 `.prev` 备份；`run_p0_smoke.ps1` 通过受管 `$NodeExe` (`fs.realpathSync.native`) 穿透 NTFS Junction/符号链接/SUBST 解析最长存在物理祖先并在 `New-Item` 前后双重阻断目录重叠。
- **G1 & G2 实测证据（R10 终版）**：
  - `python -B -m pytest -p no:cacheprovider tests/test_aipro_p0_runtime.py tests/test_aipro_phase0_spike.py tests/test_plugin_tir_report.py -q` → **`82 passed`**（93.20s，exit 0）；
  - `python -B -m pytest -p no:cacheprovider tests/test_aipro_packaging.py tests/test_aipro_dual_source.py tests/test_aipro_settings.py tests/test_agent_cli_contract.py tests/test_agent_cli_sign_daily.py tests/test_agent_cli_artifacts.py -q` → **`234 passed`**（221.06s，exit 0，既有 `r8.1` 零回归）；
  - `node --check` 9/9 `.mjs` + `PS1 AST` + `flake8` + `python tools/generate_project_map.py --check` + 6 个受保护文件零 diff + 目标文件静态零占位/跳过标记扫描全部 exit 0。
  - **确定性双分发包（两次连续构建 SHA-256 逐字节一致，78/78 双向清单 100% 匹配，脱敏包零实名/工号/凭据泄漏）**：
    - 正式生产包（仅限公司授权终端）：`dist/aipro-p0/vse-aipro-p0-runtime-20261207.zip`（`445,425` B，SHA-256 `9ca8823e54f5c2e8c589d48eb9c0c7d5a300eebda830de633ca38f1a445a8fa5`）
    - 脱敏联调包（可对外联调）：`dist/aipro-p0/vse-aipro-p0-sanitized-20261207.zip`（`440,039` B，SHA-256 `8f40e6e32b0b06c6019950dd709c30ca9dd8d9d77547a60eb6310e062d047f30`）
  - **G2 独立只读复审结论**：
    - **Gemini 4 Carbon High（R10）**：**`PASS`（`P0=0, P1=0, P2=0`）**，5 项 R10 闭环、双包哈希/双向清单、单份 `vse_core`、脱敏全量防泄漏扫描与 6 个受保护文件全部通过；
    - **GPT 6.2 Astra High（R9/R10）**：因 Codex 工作区额度耗尽中止（`Your workspace is out of credits`），按规则未切换 Provider；其 R8 全部 12 项及 R9 中止前指出的 2 项（非递归白名单 stash 清理 + 二次枚举防连接标记泄露）均已于 R9/R10 全部闭环并经单测与 Carbon R10 复核覆盖；Codex 补充额度后可按需直接追加单轮 Astra 只读终审（无需改码或重打包）。

**下一步优先顺序**：
1. **G3 公司真实加密终端现场签收**：将 `vse-aipro-p0-runtime-20261207.zip`（含 `.sha256`）拷入 `D:\vse-aipro-runtime\`，执行 `scripts\run_p0_smoke.ps1` 与真实 47 列 iBOM/TDC 报表 + AI Pro 原生脚本自动化实机签收（核对 0 新会话、0 Token、明文 SQLite/XLSX、Excel 实开与抽屉预览）；如需双模型终签，可在 Codex 补充额度后追加一次 Astra 只读复审。
2. **推进 P1′ / P2′**：六大交付物与 Aras 同步 → 帆软 TIR 归档闭环与并行对账后下线 VSE-WebUI。

---

## 历史前沿（2026-12-07 · Phase 0 加密终端 S1–S6 全量通关记录）

**里程碑状态**：完成双轮产品需求拆解、6.2 Astra (`high`) + Carbon (`high`) 双盲只读方案评审、TIR 50 列纯内存 fail-closed 门禁修复、6.2 Sol 交付 Phase 0 实机验证套件（`tools/aipro/phase0_spike/` + `docs/PHASE0_SPIKE_ACCEPTANCE_20261207.md` + `tests/test_aipro_phase0_spike.py`），并在**公司真实加密终端**完成官方完整基线（20/20 文件 SHA-256 核对一致）的 **S1–S6 全量实机验收（6/6 Go）**：
- **S1（DLP + `node:sqlite`）✅ Go**：真实业务目录 `D:\vse-aipro-runtime` 下 WAL/DELETE 各 100 事务 + 80 并发读 + 10 次三阶段 `SIGKILL` 恢复 `confirmedLost=0`、`integrity=ok`、`busyTimeoutMs=10000`、真库头 `53514c69746520666f726d6174203300`（`isDLP=false`）、托管 Python 只读回读 `PASS`；实证普通进程复制会套 1024 B 加密容器头而受管 `node.exe` 写出全明文 → **全链路写库与产物复制/发布统一锁定受管 `node.exe`**。
- **S2（iBOM 47 列真实原件 + 0 密码重试熔断）✅ Go**：0 登录/0 密码提交跨重启熔断 + 48 列汇总阻断 `PASS`；浏览器直导真实 47 列数模审核报表经 `services.xlsx_preview.read_xlsx_header_row_bytes` 实测 `S2-ibom-header: PASS`（`columns=47, parser=repository`）。
- **S3（Aras 令牌审计 `B-1′`）✅ Go**：`-LiveAuditMode -Only S3` 实测 `ecmTokens` `readable=1, tokenShape=1, encryptedV1=0, rejected=0`、`connectorsUser` `readable=1, encryptedV1=0`，无 `v1:` 加密阻断。
- **S4（TIR 50 列严门禁）✅ Go**：`plugins/tir_report/service.py` 与 `client.py` 已修为纯内存 50 列 fail-closed 校验并纳入同日熔断（40 条 TIR 回归 + 27 条 Phase 0 回归合并 `67 passed`）。
- **S5（看板 / 原生预览 / 批量台账）✅ Go**：`phase0-dashboard.html`（`9,404 B`）在 AI Pro 工作区「预览」渲染与 6 类筛选实机通过，`phase0-details.xlsx`（明文 ZIP 头 `50 4b 03 04`）在宿主标签页与本机 Excel 均正常打开；源码与现场双路证实 `human.table_edit` 在 `preview.133` 无前端网格 UI，**批量台账唯一锁定「受管 Node 导出 `.xlsx`（或 UTF-8 BOM `.csv`）模板 → 本机 Excel 编辑 → `base_revision` CAS Diff 校验入库」**（避开 Windows Excel 双击无 BOM UTF-8 CSV 中文乱码）。
- **S6（零额度调度通道）✅ Go**：实测证实本机安全策略拦死 Windows `schtasks`（仅事件 110/325、无 129/200、零产出），**正式淘汰 `schtasks`**；切换至 **AI Pro 原生脚本型自动化（`Prepare automation` + `script` + `summarizeWithAi=false` + 绝对路径）**，立即运行与定时触发双次实机 `PASS`、明文产出、且用户核对客户端**0 新会话、0 Token**。

**下一步优先顺序**：
1. **启动 P0′ 详细设计与实施（P0）**：
   - 在单一运行目录 `D:\vse-aipro-runtime` 落地受管 `node:sqlite` 单写底座（`vse_state.sqlite`：快照隔离、租约 `sync_leases`、配置 `config_revision` CAS、账号 `needs_reauth` 持久熔断、审计日志）；
   - 打通 **iBOM/TDC 签署日报闭环**（复用 `vse_core` 无状态 Python 内存计算 + 受管 Node 明文落盘/复制 + ≤400 KiB `generative-ui` 看板 + 伴随 `.xlsx` 明文明细 + AI Pro 原生脚本自动化 0 Token 定时出报 + 邮件/飞书确认联动）；
   - 保留 `B-1′` 只读令牌桥接口并在 P0′/P1′ 完成首个真实 Aras SOAP+Vault 单据试跑。
2. **P1′ / P2′ 延续演进**：六大交付物 + 主计划/D5 人工关联/784 行花名册 Excel CAS 台账 + 周报 PPT 联动 → 帆软 TIR 全自动闭环 + 定时归档治理 + ≥14 天并行对账后正式下线 VSE-WebUI。

---

## 历史前沿（2026-12-03 · feat/company-ai-agent · IDC AI Pro r8.1 工作包宿主对齐、OOXML 包根解析与发布原子加固——双包解包冒烟通过，真实 TDC/双源与宿主联调待授权终端签收）

**分支与里程碑状态**：分支 `feat/company-ai-agent`（`r8.1` 源码提交 `87feab2` + Round 8 收口提交，前序 `r8` 基线 `1d0f49f` / `80fbd8f`）。针对官方新建 IDC AI Pro 导出工作包 `digital-model-review-export`（v1.0.0）完成 Codex Astra 架构裁决（采纳**路线 A**松耦合交接 Stage 1 原始 47 列导出件、否决路线 C 兼容 48 列汇总表、暂缓路线 B 直到 `C1-5c` 签收），落地 `r8.1` 小步加固并完成 Astra Round 1–8 八轮独立代码与安全复审；其中全部真实应用层与协议缺陷已闭环，Round 8 最后两条为纯 `node:fs`/POSIX 内核原语物理边界（无 `funlink(fd)`、外部 `SIGKILL` 命中 `open(wx)` 后 1µs 窗口，与同目录/候选文件一致，受管单写工作区威胁模型下由主控显式评估定案并记录至 `DECISIONS.md`）。**当前交付状态（两层诚实签收）**：
- **已验证**：`r8.1` 内部生产包与纯脱敏联调包均完成空目录解包、205/205 文件双向 `SHA256SUMS.txt` 校验、3× `vse_runtime.mjs` / `xlsx_preview.py` 逐字节一致、`verify_sanitized_bundle` 防泄漏全扫描及完整 `run_prod_smoke.ps1` 必测 **19 PASS / 0 FAIL**；前序 `r7`（`474c7f1`）已由用户在生产终端完成真实 iBOM 报表导出、分析与出图验证；
- **待签收**：`r8.1` 真实公司授权终端上的 **TDC 连接器导表核验（`C1-4d`）、真实 TDC+iBOM 双源 8 件套生成、`C1-4b` 真实加密样本与 `C1-5c` WorkPackage 宿主实机联调** 尚待现场授权终端签收。

**`r8.1` 核心落地（`87feab2`，`v1` Schema 零改动；完整保留 `r8` 双源合并/外置配置/零额度手操工具能力）**：
1. **WorkPackage 宿主协议对齐与安全交接**：
   - `tools/aipro/workpackages/vse-sign-daily-digest/workpackage.json`：7 项 `deliverables[].path` 去除 `output/` 前缀与实际落盘文件名严格对齐；`stages[0]` 显式声明 13 项 `inputs` 表单字段（含双源与基线槽位）；
   - `extract_sign_run.mjs` / `render_sign_run.mjs`：通过严格 `buildRoleOutputs()` 核对 role/fileName/bytes/sha256 后写出 `outputs[role] = absPath`、标量迁至 `metrics`、保留 `artifacts`；单次有界读入请求（复用 `readLocalFile` 严格 2 MiB 预算与快照复核）并经 `--request -` stdin 管道传 Python 消除 Node+Python 双读串单 TOCTOU；
   - `services/agent_cli/aipro.py`：支持 `--request -` 有界 2 MiB stdin 与安全 `candidateDir` 相对 `priorArtifacts[].path`（拒绝 `..`/`.`/盘符相对/前导斜杠/符号链接/重解析点，保持 `stageId`/`sha256`/`runId` 严校验且禁止扫目录）；
   - `validate.mjs` / `selftest.mjs` / `run_prod_smoke.ps1`（`C1-5a-st`）与两份指南同步覆盖上述契约与双工作包松耦合交接规范（零涉密/零具体车型代号）。
2. **OOXML 包根关系解析与 48 列汇总表精确识别**：
   - `services/xlsx_preview.py`：`_relationship_target()` 支持 OPC 包根 `/xl/...`（修复标准 `openpyxl` 47/48 列工作簿被误拒为越界），`_read_sheet_names_and_paths()` 对缺省/空 `name`/`r:id`/`Target` fail-closed 返回 `REASON_CORRUPT_ZIP`；新增 `read_xlsx_header_row_bytes(max_columns=48)` 全行扫描首行（含无缓存 `<f>` 公式节点防漏检）；
   - `services/agent_cli/aipro_dual.py`、`verify_ibom_connector_xlsx.mjs`、`vse_local.mjs`：仅在首行严格匹配 48 列汇总表头时保留原 `21 / invalid_table` 错误码并附加定向提示（要求交接 Stage 1 `batch-export` 原始 47 列文件，绝不按文件名猜测）。
3. **双目录发布原子性与异常恢复加固（`tools/aipro/vse_runtime.mjs`）**：
   - 取消磁盘锁文件，主进程通过 OS 进程 CWD 句柄（`process.chdir(candidateDir)` + `lstatSync('.')` 核对）固定 `candidateDir`（Windows NTFS `SetCurrentDirectory` 无 `FILE_SHARE_DELETE`，POSIX `.` 绑定原 inode）；
   - 当 `--result` 位于独立目录时，主进程持续固定 `candidateDir`，子进程（`vse_runtime.mjs --publish-result-pinned`，4 MiB 有界 stdin，移除自杀式 30s 超时以对齐同目录写盘）同时以独立 OS CWD 固定 `result.dir`，直接以 `openSync(req.name, 'wx', 0o600)` 绑定打开 `fd` 写盘与 `fsyncSync`（拒绝覆盖、消除暂存路径 `linkSync` 替换窗口、兼容全文件系统）并提前无缓冲上报 `CREATED_RES:<dev>:<ino>`；常规失败由子进程在 `.` 内确定性回滚，遭外部信号强杀时父进程先清候选目录再按精确 `(dev, ino)` 回收 `result.name`（保留外部进程替换文件，绝不误删）。

**本轮验证证据（2026-12-03，`r8.1` 终版）**：
- **仓库自动化验证**：18 个测试文件全量聚焦回归 **`533 passed, 0 failed`**（283.19s，`.runtime/r8.1-round8-pytest.log`）；`flake8` **0 警告**；`python tools/generate_project_map.py --check` **0 漂移**；`git diff --check` **0 告警**；`git diff -- schemas/agent_cli_aipro_v1.schema.json` **为空**。
- **双 `r8.1` 分发包（均经空目录解包、205/205 文件双向 `SHA256SUMS.txt` 校验、3× 核心文件逐字节一致、`run_prod_smoke.ps1` 必测 19/19 PASS / 0 FAIL / 可选 4 SKIP，临时目录 `.runtime/verify-r8.1` 已清空）**：
  - 内部生产包（**仅限授权终端**）：`dist/aipro-prod-test/vse-aipro-deploy-20261203-r8.1.zip`（`1,152,105` B，SHA-256 `70f14684614d4350a7f3c4e9f3113b5823ed25cc97296937bf80e5f6abac7510`；3 份 `vse_core` `roster.csv` 各 785 行 = 表头 + 784 数据行；冒烟日志 `.runtime/r8.1-smoke-internal.txt`）；
  - 纯脱敏联调包（可交 AI Pro 产品侧）：`dist/aipro-prod-test/vse-aipro-partner-sanitized-20261203-r8.1.zip`（`1,135,922` B，SHA-256 `6fcb8c571cc1bef6c80fa8fd95f7b0afc9b657058da6689bd32cc1785cc784dd`；3 份 `vse_core` `roster.csv` 各 6 行 = 表头 + 5 合成行且通过解包 `verify_sanitized_bundle`；冒烟日志 `.runtime/r8.1-smoke-sanitized.txt`）。
- **前序基线参考**：`r8`（`1d0f49f`）完成双源合并 + 外置只读配置 + 零额度 `vse_local.mjs` / `手操出日报.bat`；`r7`（`474c7f1`）已在用户生产终端实测真实 iBOM 导出、分析与出图可用。

**仍未闭环项（不得写成通过）**：
1. **公司授权终端 `r8.1` 真实 TDC 与双源生产表单实测（`C1-4d` + 双工作包松耦合交接 Stage 1 原件 + 零额度双击 `手操出日报.bat` 8 件套验证）**：待在授权终端签收；
2. **`C1-4b` 真实终端透明加密 `.xlsx` 阻断复测**：仍需现场真实加密样本补验 `exit 13 / protected_workbook`；
3. **WorkPackage 宿主实机调度（`C1-5c`）与宿主不可伪造回执（`IDC_AI_HUMAN_RECEIPT_KEY`）**：需用 `vse-aipro-partner-sanitized-20261203-r8.1.zip` 与 AI Pro 产品侧联调（含实测宿主解析 `outputs[role]` / `deliverables` / `priorArtifacts`）。

**下一步优先顺序**：
1. **公司授权终端直测 `r8.1`（P0）**：解压 `vse-aipro-deploy-20261203-r8.1.zip` 至本地普通目录，先按指南配合官方导出工作包仅交接 Stage 1 原始 47 列文件，执行 `run_prod_smoke.ps1 -TestRealIbomXlsx <真实iBOM.xlsx> -TestRealTdcXlsx <真实TDC.xlsx> -RealProject "<完整项目名>"`，并双击 `手操出日报.bat` 验证零额度 8 件套出报；
2. **对外产品侧联调（P0）**：将 `vse-aipro-partner-sanitized-20261203-r8.1.zip`（含 `.sha256`）交 AI Pro 产品侧完成 `C1-5c` WorkPackage 宿主实机调度与人机回执密钥联调；
3. **合入准备（P1）**：现场补齐 `C1-4b`、`C1-4d` 与 `C1-5c` 实测后，整理合入主干。

---

## 历史前沿（2026-11-17 · refactor/ux-v2 @ 3fccb24，仅作前序基线参考）

**仓库状态（本轮实测）**：分支 `refactor/ux-v2`，HEAD `3fccb24`（`chore(sign-daily): 审计收尾——更新去掉部署授权后过时的注释`，
2026-11-17），upstream `origin/refactor/ux-v2`，**0 ahead / 0 behind**（本轮由 `d4aecc0` 快进 3 条）。
工作树已跟踪改动仅为 memory 下的文档改动，另有若干未跟踪临时路径；两者都是临时状态，不在此逐条记录。
近 7 条提交：`3fccb24` 审计收尾（只改注释口径）→ `4aa3d92` 0.7.1（代读去掉部署授权门槛、加密提示给两条出路）
→ `39fca89` 使用说明 + 22 张截图 → `d4aecc0` 0.7.0 → `6bf6edc` 审计修复（未来数据日期/口径命名/文件日期提醒）
→ `e56337b` 0.6.0（图表配色 + 每日进展）→ `899f560` EWO 回滚静默工具改严格回滚。`a0b0a1b` 四主题集成
（部署自检 / EWO / 签署日报 / 诊断 + 共享路由与 API 契约）仍是 HEAD 祖先；**没有比 `3fccb24` 更新的相关提交**。
0.6.0 / 0.7.0 / 0.7.1 的代码已在 Git；签名包与真实终端部署状态仍需核实，不作为已发布结论。

**本轮同步做法（2026-11-17，可复用）**：本地把本文件整篇重写、上游只加了 4 行，`git merge-file` 必然冲突；
改为保留本地正文、按上游事实语义补写（0.7.1 段 + 版本/证据/下一步/地图指纹）。先把原字节备份到工作树外临时目录，
再把这一个文件临时还原成当前 HEAD 版本后 `git merge --ff-only`，成功后写回候选字节——**不用 stash、不 reset、不暂存**
（此前 stash apply 超时留下的冲突就是这么来的）。

**代码在 Git（已确认，不再标「未提交」）**：此前 2026-11-10～11-12 记为「未提交」的三条签署日报链路（本地报表导入、
TXT 导入 0.4.0、Excel 代读 0.5.x）、EWO 111 列导出批次 1–6、诊断 recording 与部署自检，均已由 `a0b0a1b` 提交进
`refactor/ux-v2`；0.6.0 / 0.7.0 / 0.7.1 依次落在其后。插件清单 `plugins/sign_daily/plugin.json` 现为 `version: 0.7.1`，
描述已含本地导入日变化、指定基线文件、TXT、可选 Excel 代读（页面勾选即可，不再需要部署授权文件）、图表配色。
**「未提交」只应理解为当时的记账口径，不能当作现在的状态**；0.6.0/0.7.0/0.7.1 已进 Git，签名包与真实部署是否完成仍需核实。

**0.6.0 / 0.7.0 / 0.7.1 在代码里的落点**（`plugins/sign_daily/`）：
① 图表配色 `chartColors`（三图各 `bar`/`special`，只认 `#rrggbb`，默认值与 `chart.js` 的 `PALETTES` 由测试钉住一致），
页面四套预设 + 自定义取色，改色只在前端用已加载的 `result.charts` 重画，预览/正文/图片/.eml 共用同一张图；
② 本地导入日变化 `ManualBaselineStore`（迁移版本 5，自有表 `{prefix}manual_baseline_meta` / `_rows`），
优先级「本次指定 > 固定 > 自动」，指定/固定不受最长间隔限制、不可用时不回退自动，`rules.daily_progress` 按流水单号逐单对比
（待签人数 = `required - signed`），进展段仅手工模式渲染；路由 `GET manual-baselines`、`POST manual-baselines/pin|unpin|delete`；
③ 指定基线文件 `BaselineFileStore`（迁移版本 6，单行表 `{prefix}manual_baseline_file`）：上传或粘贴任意本地完整路径
（不限扫描目录；只读 `.xlsx`/`.txt`，有大小上限），当场按官方表头校验，通过后把**原字节**备份到插件数据目录
`baseline-backup/`（服务端生成文件名、原子写、只留一份），对比永远读备份；原文件不在或被改只提示并照常对比，
备份也没了才不显示每日进展且不回退自动；`FileBaselineAdapter` 把备份包装成「那一天的全量快照」，`compose` 未改；
与「固定某天」互斥，本次临时指定日期仍优先；路由 `GET/POST manual-baseline-file`、`POST manual-baseline-file/clear`，
含本机路径的 GET 同样过 `local_guard`，正文（会被复制发出）不带本机路径；审计时去掉了按重解析点属性拒绝
（OneDrive 按需文件会被误挡），只按句柄类型判断；代读开着时读的是备份目录里的那份（有用例断言不是原文件）。
④ 同日审计 `6bf6edc`：`/import-form` 拒绝晚于今天的数据截至日期（钩子 `_import_today`；手填未来日期会触发基线保留期清理
删旧基线，并让之后的导入全判旧数据）；进展首句改称「总签署率（已签/应签）」以区别汇总段的「会签签单率」；
所选文件修改日期与填写日期不同日时页面提醒（`fileDateHint`，只提醒不改日期）。
⑤ **0.7.1（2026-11-17）去掉部署授权文件门槛**：`excel_proxy.py` 不再读运行目录的 `deploy_flags.json`，代读只由页面开关
`excelProxyEnabled`（默认关）加「本机有 Excel 组件」决定；状态枚举改为 `ok` / `disabled` / `excel_unavailable`
（`not_authorized`、`authState`、`deploy_authorization` 全部删除），`static/report.js` 只在 `status === "excel_unavailable"`
时禁用勾选。代价见 `DECISIONS.md` 2026-11-17：原设计把代读与 IT 授权记录绑定（DLP 视角＝借受信进程输出内容），
这层现在不由程序强制，是否合规由使用者负责；代读本身的约束不变（只读扫描目录、不解密、不产生明文文件）。
页面导入遇到受终端加密的 xlsx 且本次没走代读时，`backend.py` 用新文案 `ENCRYPTED_PAGE_TEXT` 给出页面上的两条出路
（Excel 另存为 Unicode 文本再导入 / 勾选代读后把文件放进扫描目录再点「扫描目录」，上传入口不代读）；
共用文案 `IMP.ENCRYPTED_TEXT` 与离线 CLI 不变，代读开着但读失败时保持原文案、由页面补那条原因。
`importer.source_from_excel` 的说明补上「路径也可是插件数据目录里的基线备份」。

**验证证据（提交记录口径，本轮未复跑）**：0.6.0 提交时签署日报 10 个测试文件 358 passed / 3 skipped / 1 failed，
审计后 360，0.7.0 后 **386 passed / 3 skipped / 1 failed**，0.7.1 后 **383 passed / 3 skipped / 1 failed**
（去掉授权相关用例、补了加密提示用例）；唯一失败 `test_import_scan_rejects_dir_outside_roots`
在改动前同样失败（Linux 无 `C:/Windows`，得到 `E_DIR_MISSING`）。两轮均在 Linux 容器内用 Chromium 实走
（连续两天导入→自动对比→进展段→预设换色重画；指定基线→对比→原文件改名→备份删除四种状态），无控制台错误；
提交时 `generate_project_map.py --check` 通过、改动文件 flake8 无新增告警。当前工作树已有 15 条基线文件聚焦用例
（`tests/test_plugin_sign_daily.py`，含加密 xlsx 经代读读备份的 monkeypatch 用例）。**这些是历史记录，不是本轮实测**。

**仍未验证（不得写成通过）**：Windows 真机上的 0.6.0/0.7.0/0.7.1 验收（0.7.1 起真机只需在页面勾选代读，
不再需要授权文件）；真实加密终端里 Excel 代读**读插件数据目录备份**是否被
代读路径限制拒绝；UNC 路径与 OneDrive 按需文件；`tools/sign_daily_local_report.py` 的 docstring 仍写「与插件手工导入同一契约」，
但 CLI 不算日变化，**口径待修**；0.6.0/0.7.0 的 `.vsepkg` 打包与全量回归；浏览器真点击。

**下一步（唯一优先，Windows 真机）**：① 全量回归 `python -B -m pytest -p no:cacheprovider tests -q -rs`（历史耗时约 680–790s）；
② `python tools/build_plugin_pkg.py plugins/sign_daily --key <Ed25519 私钥 PEM>` 出 0.7.1 签名包（该工具必须给 `--key`，
私钥由 `tools/plugin_keys.py init` 生成；`dist/plugins` 为默认输出）；③ 部署到真实终端，按顺序验：指定基线文件（路径 + 上传两种）、
加密 xlsx 代读读备份、TXT 与代读两条老路、浏览器点击；④ 通过后再打 host onedir zip 并跑 `tools/build_deploy_manifest.py`。
失败时带回 reason / colIndex / 页面显示的扫描路径，不要只报「找不到文件」。

## iBOM 新系统切换影响评估（2026-11-18，只评估未实施；已过一轮独立评审）

**产物**：[`docs/IMPACT_20261118_IBOM_SWITCH.md`](../docs/IMPACT_20261118_IBOM_SWITCH.md)（DSH 初稿 + Claude 独立评审修订，
§10 为 14 条勘误）；证据在本地 `.runtime/ibom-impact/`（不入库）。**原始 HAR 不止含有效 `usertoken`，
`fwPlatform/parameter/findAll.api` 的响应还有 SFTP 口令、数据仓 appSecret/appKey 等集成配置值——该文件禁止入库/外发。**
本轮未改任何生产代码。

**输入**：iBOM《工程领域》与《数模设计审核流程》两本手册 + 实网 HAR（2026-11-18 11:48–12:04Z，242 条 / 59 接口 / 单账号）。

**已确证**：① 数模审核是变更单 `DMM`（单号 `3D-xxxxxxxx` = PDM `styNumber`），列表 `change/smartQuery`（实测 35 行 / 34 字段，
`projectName` 实测 `E262S`/`F620S`/`CF810P`）与导出 `partDigitalModelChange/exportReport.api` 传输可用，但**导出 xlsx 在 HAR 里
已被文本化损坏、不可恢复，列未见**；② 平台契约与 TDC 完全不同（`state` 字符串信封 + `x-g-process-result` 头、偏移分页、
行容器 `data.content`、`x-content-md5`）；③ EWO（`ECO`）全链路 12 接口实测；④ **PAA 存在**（MBOM 模块，权限点含查询/新增/维护/发布/导出）；
⑤ 当前账号**无 SOR**（440 权限点 / 212 菜单 / 1893 字典 / 59 接口均无）——单账号结论，不能外推为"系统没有"。

**评审改正的四处（原 DSH 判断已被推翻，勿再沿用）**：
- **粒度**：不再说"旧零件级 / 新单据级是最大口径风险"。新系统有零件数模列表页签，关联后可还原同形状行；风险降级为"接口未抓到"。
- **签署矩阵**：手册的人员列与 `plugins/sign_daily/rules.py` 的 `COUNTERSIGN_COLUMNS`（18 个）**逐字一致**，
  审批角色 4 列对应 `APPROVAL_COLUMNS`，只是「主任工程师」改称「申请人组长确认」。要重写的是阶段判定、加签与计数自算，不是整列重定义。
  残留未定：手册 §6.2 文字写"21 个人员列"却列了 22 个名字（26×22 的口径），**以界面为准**。
- **签署状态**：签署栏设计上**只存人不存状态**；状态在「会签校对」节点的任务上（已完成拆逐人 `FINISHED`，进行中为单个 `PENDING` 挂多 owners）。
  "已签=FINISHED / 未签=PENDING owners"是 EWO 样本上的推论，对 DMM 未验证。
- **鉴权**：不再说"SSO-only、可能只能半自动"。平台参数 `CHOOSE_LOGIN_METHOD=NORMAL_LOGIN`（存在本地账号）、
  `SSO_CHECK_URL=/fwPlatform/ssoAuth/login.api`、`USER_SESSION_MAX_INACTIVE=1440`；无人值守正路是**申请 iBOM 本地服务账号**。
  **硬约束：`USER_PASSWORD_LOCK_NUMBER=3`、`USER_PASSWORD_UNLOCK_INTERVAL=0`——密码错 3 次锁号且不自动解锁，登录逻辑绝不重试。**
  另：HAR 里"0 Cookie"不成立（Chrome 脱敏导出把 Cookie/Set-Cookie 剥掉了，且首个成功的 `checkToken` 未带 `usertoken` 仍换到 token）。

**已否定的路线**：用 `relationProcId`（14 位、PDM 侧 ID）查 iBOM 流程；假设 iBOM 报表能出 47 列同序工作簿并直接复用
`tdc_official_rows` 门禁（表头未见前不算复用前提）；从 HAR 恢复导出 xlsx。

**我这边补充的一条**：`E262S` / `CF810P` 这类 `projectName` **不会被** `services/data_model_attribution.normalize_vehicle` 归一
（只认 `^F\d{3}S` 与 `^\d{3}S`），会原样落进 `vehicle` 维度——项目件/架构件二分不会错，但车型维度与历史 F 系列不同构，切源前要扩正则或改取值口径。

**代码边界**：只换 3 处（`services/tdc_crawler.py`、`services/tdc_auth.py`、两个连接器的 TDC 分支）+ 前端 2 处硬编码主机；
契约层、`pagination_integrity`、TXT 导入、导出缓存、三个 `data_model_*` 本地语义模块可留。波及 11 条 `/api/tdc/*` 路由、26 个测试文件、4 个 spec。

**下一步**：阶段 0A 技术取证（草稿/审批中/已发布三张 DMM 详情抓包、直接另存报表 xlsx、SSO 跳转链、两账号 `totalCount`、
iBOM 单号与 TDC 快照交集）；阶段 0B 向 IT 确认服务账号、SOR 去向、Aras（EWO/PAA/NCR）是否同期下线、切换日期与并行期。

## 签署日报与 EWO 历史累积事实（2026-11-06 ～ 11-17，均已随 `a0b0a1b`～`3fccb24` 入 Git）

- **签署日报（0.4.0～0.7.1）**：本地报表导入（`POST /import-form`、`/import-scan` + `importer.py` 零写库）、TXT 导入（UTF-16 / UTF-8 BOM / GBK 严格解码 + 逐字表头）、Excel 代读（0.7.1 起去掉 `deploy_flags.json` 门槛）、图表配色与指定基线文件备份均已合入 Git，使用说明见 `docs/manual/签署日报_每日进展与配色使用说明.md`（历史扫描目录为 `<数据根>\data\plugins\sign-daily\import`）。
- **EWO 111 列导出（批次 1–6）**：官方工作簿 111 列逐字门禁与异步导出（`core/ewo_export_jobs.py`、`services/ewo_official_rows.py`、`services/ewo_csv_export.py`、`web/ewo_export_dispatch.py`、`tools/ewo_export_quiesce.py`、`POST /api/aras/ewo/export` 202 异步 + `POST /api/aras/ewo/export-list-columns` 列表列导出）均已入 Git（批次 7 实测 4263 passed / 7 skipped）。

> 更早的平台/启动器、DSH 波次（W1–W8）、W16-03 与 2026-11-01～11-07 历史记录已移入
> [2026-11-17 归档](archive/CURRENT_STATE_ARCHIVE_20261117.md)；2026-10-29 及更早条目在
> [2026-10-23 归档](archive/CURRENT_STATE_ARCHIVE_20261023.md)。
