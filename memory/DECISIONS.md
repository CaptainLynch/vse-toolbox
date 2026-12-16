# Decision Log

Durable decisions that constrain future work. Append-only: supersede, never
delete. Per-plan rulings stay in their SDD ledger (`.superpowers/sdd/…`, local)
and get promoted here once they prove durable. Newest first. Keep entries
short: decision, why, cost if violated, source pointer.

## 2026-12-08 — 冻结 AI Pro 范围（保留 VSE-WebUI、取消 P1′/P2′ 界面重构）与 P0′ G3 低成本收尾

- **决定 A（立刻冻结范围，进入只维护不扩张稳定态）**：正式取消原定 P1′/P2′「在 IDC AI Pro 内重造整套业务界面并下线 `VSE-WebUI`」计划，同步停止投入 AI Pro 抽屉静态 HTML 看板打磨；`VSE-WebUI` 继续作为完整工程界面主力保留，IDC AI Pro 侧能力维持现有 `r8.1` + `P0′` 离线签署日报、花名册 CAS 维护与 0 Token 脚本自动化成果，只做必要缺陷维护不再扩张新 UI 模块。
- **决定 B（仅收尾 G3 加密终端实测暴露的 3 项小缺陷）**：
  1. `tools/aipro/p0_templates/run_p0_smoke.ps1` 移除全部 PowerShell `Copy-Item` 与 `.NET System.IO.File` 写/复制操作，统一经受管 `$NodeExe` 明文复制/写盘并校验无 16B DLP 容器头（解决加密终端上 51/79 个副本文件被套容器头触发 `E_DLP_CONTAINER`）；
  2. `tools/aipro/runtime/db.mjs` 与 `sign_daily_service.mjs` 全部 7 处 `createPrivateTempDir()` 调用统一切换为规范化真实长路径 `.real`（根治 Windows 8.3 短名 `%TEMP%` 如 `L21500~1` 触发 `E_UNSAFE_PATH`）；
  3. `tools/aipro/runtime/session_bridge.mjs` 兼容真实 `connectors-user/<site>/credentials.json` 中的非空 `cookies` 对象/数组形态（`authExpired === true` 阻断有效判定），显式披露 `missingCredentials` / `missingCredentialSites` 及含非空 `password` 键的只读键名告警 `unsafePasswordSites`（`tokenValuesExposed` 恒为 `0`）。
- **为什么**：IDC AI Pro 客户端经实证存在 `program-manifest.json` 逐文件 SHA-256 锁定且无第三方侧边栏/前端插件挂载口，在抽屉里硬造复杂静态 HTML 看板体验与投入产出比均不如保留成熟 `VSE-WebUI`，同时 G3 实测已证明现有 P0′ 核心计算与明文落盘闭环和 `r8.1` 逐字节一致，低成本清零 3 项环境缺陷即可稳定封板。
- **违反代价**：继续投入 P1′/P2′ 会在受限的客户端预览抽屉里重造脆弱 UI、偏离核心业务收益，且引发额外维护负担。
- **来源**：2026-12-08 用户范围冻结拍板、IDC AI Pro 客户端 `program-manifest.json` 实机只读核验、以及公司加密终端 G3 签收实测报告。

## 2026-12-07 — Phase 0 加密终端实机验证补充裁决（S1/S3/S6 通道定型）

- **决定 A（正式淘汰 Windows `schtasks`，调度主通道锁定为 IDC AI Pro 原生脚本型自动化 Trigger）**：公司授权终端实测证实，Windows 任务计划虽允许注册与 `/Query`，但用户上下文任务动作被终端安全策略静默拦截（事件日志仅有 110 实例启动 / 325 排队，无 129 启动进程 / 200 启动操作，零文件产出）；而同一脚本经 IDC AI Pro 原生 `Prepare automation`（`target.kind = "script"`, `summarizeWithAi = false`）在立即运行与定时触发两次实测中均完整拉起并产出明文 `PASS` 报告，且宿主原生内置 `misfire = "fire_once"` 启动漏跑补偿。后续 P0′–P2′ 定时同步/归档一律采用 AI Pro 原生脚本型自动化作为唯一调度通道，`script.command` 中的路径一律展开为绝对路径（避免 `$env:*` 未展开成字面量目录）。
- **决定 B（锁定 `D:\vse-aipro-runtime` + `node:sqlite` WAL 及全链路受管 Node 落盘）**：真实业务目录 `D:\vse-aipro-runtime` 下 `WAL`/`DELETE` 模式各 100 事务、10 次三阶段 `SIGKILL` 恢复 `confirmedLost=0`、`integrity=ok`、库头为纯明文 `53514c69746520666f726d6174203300`（`isDLP=false`）、托管 Python 只读回读 `PASS`；同时实证普通进程直接复制成品会被套 1024 B 加密容器头而受管 `node.exe` 写出为纯明文，故除写库外，所有产物复制/发布/归档同样强制走受管 `node.exe`。
- **决定 C（`B-1′` 只读令牌桥与 Phase 0 6/6 全面通关）**：公司终端 `-LiveAuditMode -Only S3` 实测 `ecmTokens` 为 `readable=1, tokenShape=1, encryptedV1=0, rejected=0`，`connectorsUser` 为 `readable=1, encryptedV1=0`，确认本机无 `v1:` 密文锁死；随后完成 S5 看板/明文 `.xlsx` 宿主预览实测、`human.table_edit` 无前端 UI 双路淘汰（批量台账锁定 `.xlsx` 或 UTF-8 BOM `.csv` 模板 + `base_revision` CAS Diff）、S6 原生脚本自动化 0 新会话 / 0 Token 确认，以及 S2 浏览器直导真实 47 列 iBOM 数模报表 `S2-ibom-header: PASS`（`columns=47, parser=repository`）。Phase 0 全部 6 项门禁正式签收 `Go`，获准进入 P0′ 实施。
- **为什么**：公司终端 DLP 放行边界与安全策略无法靠开发机模拟推断，必须以真实授权终端的二进制头、事件日志与只读元数据审计为唯一依据。
- **违反代价**：继续押注 `schtasks` 会导致后台同步在生产终端静默零执行；使用非受管进程复制/落盘产物会导致用户双击打不开加密容器文件。
- **来源**：2026-12-07 公司加密终端官方完整基线（20/20 SHA-256 核对一致）实机报告 `S1_business_dir_phase0-report.json`、S3 LiveAudit、S6 原生脚本自动化双次实测与 `E:\IDC AI PRO\...\2049.js` / `2144.js` 源码实证。

## 2026-12-07 — IDC AI Pro 全量迁移架构定案（修订版方案一 v2：`A-1″ + B-2/B-1′`）与 TIR 50 列内存 fail-closed 门禁

- **决定 A（单写受管 Node 权威库 + 无状态 Python 计算，严禁 Python 写 SQLite）**：全面迁移淘汰 VSE-WebUI 时，新建工作区状态库 `vse_state.sqlite` 的建表、迁移、快照写入、台账更新与租约互斥一律由 AI Pro 受管 `node.exe`（Node 22 原生 `node:sqlite` `DatabaseSync`）独占单写；托管 `python.exe` 保持无状态纯内存计算管道，严禁直接写库或落成品文件，避免公司终端 DLP 按进程放行差异触发密文容器头 `17da5fa0...` 损毁 SQLite/WAL。
- **决定 B（0 密码存储 + 跨运行持久熔断，去 `Pi Extension` 强耦合）**：iBOM 连接器严禁使用 `cookie-login` 或保存 `loginId`/`password`（防止 `/api/connectors/status` 10s 缓存轮询在改密 20s 内连撞 3 次触发 `USER_PASSWORD_LOCK_NUMBER=3` 永久锁号）；后台零额度脚本密码提交预算 = `0`，遇 `401`/`403`/`302`/登录页立即持久化 `needs_reauth` 熔断。鉴于受管发行版无 `/api/plugins` 前端 UI 且 WorkPackage 沙箱不识别第三方 `Pi Extension`，统一采用「单一本地目录受管 Node CLI + Skill + WorkPackage」主力载体（消灭 3× `vse_core` 副本分裂）。
- **决定 C（分叉 A 升级 `A-1″` + 分叉 B 采纳 `B-2` 优先/`B-1′` 可拔插只读令牌桥）**：看板严守 `generative-ui` ≤400 KiB 预聚合驾驶舱 + 伴随明文 `.xlsx` 交 AI Pro 原生 10 MiB Office 预览器，否决本地微面板（A-3 被 Electron 导航守卫踢出外部浏览器）；台账维护统一走 `vse_state.sqlite` 唯一真源 + `base_revision` CAS 乐观锁 Diff 提交（支持原生 `human.form`/`human.table_edit` 与 Excel/CSV 模板双入口）。取数层取消“复用内置 `ebom`/`ecm`/`rdplatform` 直拉项目报表”误设，iBOM 走官方导出包/声明式通道（`B-2`），Aras（EWO 51/111 列、PAA、NCR 进度/费用）与帆软 TIR 经 Phase 0 实机验证后可启用隔离的只读令牌桥 `SessionBridgeReader`（`B-1′`，严禁触碰受控 Chrome Profile 与刷新 `refreshToken`，遇 `v1:` 密文自动 fail-closed 退回人工/官方交接）。
- **决定 D（TIR 导出表头门禁先修后迁，先过 Phase 0 Spike 再动工 P0′）**：`plugins/tir_report/service.py` 改为 `read_xlsx_header_row_bytes` 纯内存 50 列校验（零临时文件 `check.xlsx`），表头失配先于写归档与递增 `run_id` 直接 fail-closed 抛 `header_mismatch` 并纳入 `AUTO_STOP_CODES` 当日熔断。全量实施与 VSE-WebUI 退役须先在公司加密终端跑完 `tools/aipro/phase0_spike/run_phase0_spike.ps1` 与 `docs/PHASE0_SPIKE_ACCEPTANCE_20261207.md`（S1–S6 + r8.1 待签项 + iBOM 0A/0B + ≥14 天并行对账）。
- **为什么**：6.2 Astra 与 Carbon 双盲只读评审穿透 `IDC AI Pro 0.0.2-preview.133` 与现仓源码，证实原方案存在内置连接器能力误判、Python 写 WAL 撞 DLP、iBOM 20s 锁号、Chrome Profile 锁死与 TIR 假门禁等阻断风险。
- **违反代价**：SQLite/WAL 遭 DLP 容器化损毁、员工/服务账号永久锁号、大看板触发 HTTP 413、台账双写静默覆盖、错表头 TIR 污染成功缓存。
- **来源**：2026-12-07 6.2 Astra (`high`) 与 Carbon (`high`) 双路只读方案评审、用户拍板冻结方案一 v2，以及 6.2 Sol 交付的 `tools/aipro/phase0_spike/` + `docs/PHASE0_SPIKE_ACCEPTANCE_20261207.md` + `tests/test_aipro_phase0_spike.py`。

## 2026-12-03 — IDC AI Pro r8.1 官方导出工作包协作边界（路线 A 定案）与发布原子加固

- **决定 A（采用路线 A 松耦合交接，否决路线 C 兼容 48 列汇总表，暂缓路线 B）**：官方新建导出工作包 `digital-model-review-export`（v1.0.0）与 `vse-sign-daily-digest` 之间**只交接 Stage 1 原始 47 列导出件**（双源分别挂入 `report_file`=iBOM 与 `tdc_report_file`=TDC 并显式绑定业务日）。永久拒绝直接兼容 Stage 2 的 48 列汇总表（首列被改名“实例号”且手删 48 列会被误认 TDC；三元组首行去重不可逆丢失同单多行字段与原文件哈希）；仅在严格命中 48 列汇总表头时维持 `21 / invalid_table` 并附加定向提示。路线 B（直接内嵌或上游连接器强耦合）延后至 `C1-5c` 宿主真机签收后再评估。
- **决定 B（WorkPackage 宿主协议显式对齐，v1 Schema 继续零改动）**：`workpackage.json` 的 `deliverables[].path` 一律采用裸文件名（无 `output/` 前缀），`stages[0].inputs` 显式列出 13 项表单字段；阶段结果写出 `outputs[role] = absPath`、标量迁至 `metrics` 并保留 `artifacts`；`priorArtifacts[].path` 开放安全 `candidateDir` 相对路径但坚持 `stageId`/`sha256`/`runId` 全核对、禁止扫目录与重解析点逃逸；包装器单次有界读入请求（复用 `readLocalFile` 2 MiB 预算）并经 `--request -` stdin 管道传 Python 消除双读串单。
- **决定 C（双目录 OS CWD 同步固定 + 纯 `fd` 绑定 `wx` 独占发布，显式界定纯 `node:fs` 威胁模型边界）**：`publishStageFiles` 严禁在目标目录创建锁文件；`candidateDir` 由父进程 OS CWD 固定，独立 `result.dir` 由子进程 `--publish-result-pinned` 以独立 OS CWD 同步固定；受企业 DLP 约束必须纯受管 `node.exe`（`node:fs`）落盘，纯 `node:fs` 不提供绑定打开句柄的 `linkat(fd)`/`FileLinkInfo`，因此不采用路径式暂存 `linkSync`，而是统一采用与同目录/候选文件一致的 `openSync(req.name, 'wx', 0o600)` 绑定 `fd` 写盘与 `fsyncSync`、移除自杀式 30s 超时并提前上报 `CREATED_RES:<dev>:<ino>` 供外部异常终止按 `(dev, ino)` 兜底回收。对受管单写阶段目录威胁模型，显式接受纯 `node:fs`/POSIX 两项 OS 原语下界残余风险（无 `funlink(fd)` 致 `lstatSync`→`unlinkSync` 微秒窗口、外部 `SIGKILL` 命中 `open('wx')` 后 1µs 窗口），不在无解的内核原语上无限返工。
- **为什么**：确保与官方导出工作包协作时不破坏 r8 双源冲突核验与行级审计数完整度，同时消除 `openpyxl` 包根关系拒识、请求双读串单、双目录并发改名残件与自杀式超时/暂存路径替换等安全与可靠性缺口。
- **违反代价**：手删 48 列引发来源误判与静默丢单；`openpyxl` 导出的明文 47 列文件无法导入；并发改名或自杀超时留下引用已撤回成品的 `result.json` 并导致重试命中 `output_exists`。
- **来源**：Codex Astra 架构评审与 Round 1–8 独立代码复审（2026-12-03；Round 1–7 全部应用层与协议缺陷闭环，Round 8 两项纯 `node:fs`/POSIX 内核原语边界由主控按 `AGENTS.md` 独立裁决收敛）、`87feab2` + Round 8 源码提交与 533 passed / 双包 205 文件解包冒烟证据。

## 2026-12-02 — IDC AI Pro r8 双源离线合并、桌面外配置维护与零额度本地手操工具裁决（Astra 定案）

- **决定 A（v1 零改动 + v2 显式协议隔离）**：`schemas/agent_cli_aipro_v1.schema.json` 严禁修改；双源合并、外置只读配置与严格 8 件套出图门禁全部走 `schemas/agent_cli_aipro_v2.schema.json`（须显式传 `--response-schema 2.0`）。单源旧路径与 r6/r7 台账完全向后兼容。
- **决定 B（双源严格冲突门禁，宁阻断不猜测）**：同项目 TDC + iBOM 离线合并（含 `--tdc-project` 异名映射与对称双基线）先按项目独立隔离再投影合并，四槽共享 15 MiB / 5,000 行预算；同日重叠单做全量 9 类指纹核验（含丢弃侧同单多行与原始行数字状态码扫描），一致时保留 iBOM 整单，任一冲突在 `show` 返回 `13 / dual_source_conflict` 整批零落盘。
- **决定 C（外置配置读写严格分离）**：Agent 侧 `vse_run.mjs` 永远只能以 `--config-dir` 只读加载外置花名册、长周期规则与历史决策预填，严禁暴露任何写配置命令（`config-op` 被入口白名单拒绝），且历史决策永不自动绕过人工长周期复核门禁；编辑/导入/导出（UTF-8 CSV / GBK CSV / UTF-16 TSV）/ 5 份备份恢复仅由本地手操工具在锁内重验预览摘要后原子提交。
- **决定 D（保留唯一零额度本地手操工具且严守全套 8 件高清出图）**：在分发包根目录提供 `tools/aipro/vse_local.mjs` + `tools/aipro/手操出日报.bat`，复用 IDC AI Pro 受管 Node/Python 与内嵌 `vse_core`（0 LLM/Agent 调用、无需安装桌面 VSE-Toolbox），且通过 `--require-full-bundle` 强制产出 3 张高清中文 PNG + 3 张 SVG + 全量 MD + 700 字 `remind.txt` 共 8 件明文成品（缺图即 `13 / rich_png_unavailable` 零落盘），保证 AI-pro 额度耗尽或断网时同事仍能稳定手操出全套带图日报。
- **决定 E（两层诚实签收口径与升级防泄漏扫描）**：`verify_sanitized_bundle()` 覆盖 784 行花名册、`.bat`、GBK 文本与 XLSX 内部 XML，双包一律禁止包含 `settings.json` / `confirmed.json` / `decisions/` / `backups/` 等运行态文件；对外交付口径严格区分「双包解包冒烟通过 + r7 真实 iBOM 已验」与「r8 真实 TDC 及双源待公司授权终端签收」。
- **为什么**：一线同事大多未安装桌面版 VSE-Toolbox，需在 AI-pro 内兼顾新旧两套系统（iBOM + TDC）过渡期合并出报、减少 Agent 改花名册/规则的 token 消耗，并在 Agent 额度耗尽时具备零额度本地出全套高清图日报的兜底能力。
- **违反代价**：重叠单口径静默错算、Agent 误改或绕过长周期人工复核、额度用尽后无法出带图日报，或把含真实人员配置的运行态文件误打包外发。
- **来源**：Codex Astra `r8` 联合评审与实施方案复核（2026-12-02）、`1d0f49f` 源码提交与 511 passed / 双包 205 文件解包冒烟证据。

## 2026-12-02 — IDC AI Pro r7 真实生产表单直测架构裁决（Astra 4-Wave 定案）

- **决定 A（离线 EML 边界保持不变）**：离线单文件模式下 `--eml` 继续 fail-closed 返回 `13 / manual_eml_unavailable`，不在 `r7` 开放离线发信稿。
- **决定 B（Windows 重解析点继续拒绝）**：`r7` 保持拒绝符号链接/重解析点（含 OneDrive 按需占位目录）；云同步文件须先人工复制到本地普通目录后再传入，指引文档明确告知。
- **决定 C（全量 Markdown 责任人与 WP `fullOwnerGroups` 兼容演进）**：日报 Markdown 从 `build_full_owner_groups()` 渲染完整确定性待签台账（不再截断前 10 人，2 MiB 硬上限超限整批拒绝）；WorkPackage `sign_report.json` 新增 `fullOwnerGroups`（8 MiB 硬上限），校验器同时兼容 r6（附加非完整提示）与 r7 完整台账，并强制 `baselineRejected` 告警在 MD 指标前与 120 字催办文本中保底呈现。
- **决定 D（`sign-daily inspect` 摘要绑定显式分页）**：`reviewItems` 划为不可静默截断列表；突破 32 KiB / 100 项时走只读显式参数 `--review-offset` + `--review-digest`（可选返回 `reviewPage`），且 `show --conclusions-file` 施加 `512 KiB` 读取前预算预检并坚持全量 1 对 1 确认覆盖。
- **决定 E（`r8` 范围冻结）**：离线 `--departments` 筛选、TDC+iBOM 跨源多文件合并、自定义花名册覆盖、云盘重解析点原位读取、离线 EML 统一排入 `r8`，不在 `r7` 混入。
- **决定 F（双包升级扫描与诚实交付口径）**：`verify_sanitized_bundle()` 升级为覆盖全部 784 行花名册记录、`.xlsx` 内嵌 XML / `samples/` 全量姓名、UTF-16 `.txt` 与 `.md` 指南且报错不回显泄漏值；未在公司真实终端跑完真实生产 iBOM 表单前，交付状态只能标注「双包解压冒烟通过，生产表单待验」。
- **为什么**：针对真实生产 iBOM 表单深度审计发现桌面端复数表名错配、80 字与 `/[],` 项目名截断、单号/零件号误脱敏、100+ 候选静默截断、Markdown 10 人截断及旧版扫描器仅查前 50 行花名册等真实阻断项，需要一次收敛到位且不破坏 v1/r6 契约兼容性。
- **违反代价**：真实多段车型名或 10+ 位单号在生产现场直接报错/乱码、大项目漏签长周期复核或丢责任人、或对外脱敏包遗漏第 51–784 行员工姓名。
- **来源**：ChatGPT Astra `r7` 统一架构设计（2026-12-02）、`474c7f1` 源码提交与 427 passed / 双包 191 文件解包冒烟证据。

## 2026-12-02 — IDC AI Pro 内嵌离线内核边界、双分发包脱敏门禁与 Phase 2 人工确认闭环

- **决定 1（双分发包物理分离）**：`tools/build_aipro_pkgs.py` 维持默认打**内部授权生产包**（含 784 人 `plugins/sign_daily/seeds/` 花名册与业务规则），同时新增 `--sanitized` 产出**纯脱敏对外联调包**（替换真实花名册与车型/域名示例，并以 fail-closed `verify_sanitized_bundle()` 阻断泄漏）。**内部生产包禁止外发给未授权产品侧/外部团队**。
- **决定 2（纯离线零凭据内核 + 受管 Node 落盘）**：内嵌 `vse_core` 仅移植 iBOM 47 列与 TDC 纯离线解析/聚合/出图能力，**严禁**引入在线爬虫、DPAPI 凭据读写、或 Excel COM 自动化（遇受保护容器严格返回 `exit 13 / protected_workbook`）；成品落盘一律由 AI Pro 受管 `node.exe` 原子写出，避开终端 DLP 对非受信进程写盘套 1024 B 密文头。
- **决定 3（长周期人工复核 fail-closed 绑定）**：`sign-daily inspect` 仅只读输出精确项目名与当日+基线待复核清单；`sign-daily show` 消费 `--conclusions-file` 时必须 1 对 1 绑定 `confirmedByHuman=true`、有效窗 `confirmedAt`、文件/基线 SHA-256、规则/候选集摘要（及宿主配置 `IDC_AI_HUMAN_RECEIPT_KEY` 时的 HMAC-SHA256），禁止模型静默代判或漏项/篡改放行；基线施加同等长周期与数字状态码门禁。
- **决定 4（Schema 向后兼容）**：`schemas/agent_cli_v1.schema.json` 与 `schemas/agent_cli_aipro_v1.schema.json` 保留 `provenance.sourceCounts` 为可选属性以兼容历史 v1 载荷，同时校验 `tdc + ibom == total.flows` 并在 Markdown 显式披露来源/未记录/未核实状态。
- **为什么**：Codex Astra r5 独立复核检出 P0 花名册外泄风险与多处边界漏口，且真实公司终端实测证实 iBOM 报表含多段项目全称与英文后缀门板件，必须把高风险人工判定留在严格摘要绑定的人机闭环内。
- **违反代价**：将 784 人真实员工花名册外泄给非授权方；模型绕过长周期复核产出失真日报；或引入在线凭据/COM 导致沙箱与 DLP 违规。
- **来源**：`docs/PLAN_20261125_AIPRO_EMBEDDING.md`、`docs/AIPRO_ZERO_TO_ONE_DEPLOY_GUIDE.md`、`docs/AIPRO_PROD_ACCEPTANCE_GUIDE.md`、Codex Astra r5 复核结论与 2026-12-02 公司生产终端 `test5` r6 实测闭环。

## 2026-11-19 — 数模设计审核流程 TDC + iBOM 双源并行（用户确认 C1–C6）

- 决定：切换期 `tdc_data_model` 由 TDC 与 iBOM **两侧在一次运行内取数、按流水单号合并**成一份 47 列快照，
  `form_key`/任务键/契约/路由不改名；同一单只取一侧全部行（两边都有时：非废弃优先，都有效取 iBOM 并记双系统单）。
  **任一侧不完整就不发布快照**（运行「需关注」），下游继续用上一份全量快照。iBOM 用**域账号**，与 Aras/TDC
  共用凭据，**TDC 登录成功后才登 iBOM、认证失败不重试**。签署人数沿用 TDC **人次**口径（iBOM 单由角色列自算）。
  `TRA_` 前缀是架构件。保留 iBOM 手工导入（代替本次 iBOM 侧 / 签署日报本地导入）。
- 为什么：业务上老单留 TDC 走完、新单进 iBOM；iBOM DMM 报表与 47 列契约只差第 0 列（`实例号`→`序号`），
  在入口处适配即可让下游零感知；残缺快照若发布，十来处读最新快照的代码漏改一处就会误用。
- 违反代价：把 `序号` 当 `实例号`（污染单记录身份与关注清单）；发布残缺快照（日报把缺失的单当签完/消失）；
  向 iBOM 重试密码（域账号锁定）；按「人」计数（签署率历史断开）。
- 来源：`docs/PLAN_20261119_IBOM_DMM_DUAL_SOURCE.md`（含 §12 开工前架构评审 R1–R11）、
  `docs/IMPACT_20261118_IBOM_SWITCH.md` §11。

## 2026-10-23 — Codex 顾问默认走 Astra（用户选择"多用 astra"）

- 决定：`codex-readonly` 未指定 `--profile` 时，普通决定默认 **`astra-medium`**，任一高风险类别
  （security-sensitive / migration / concurrency / public-protocol / data-loss）默认 **`astra-high`**。
  `sol-high` / `sol-xhigh` 降为**显式兼容档**，只在 `--profile sol-*` 时使用，不再是自动路径。
- 为什么：用户 2026-10-23 明确要求"codex 顾问多用 astra"。此前代码里
  `HIGH_RISK_CODEX_PROFILE = "sol-xhigh"`、`DEFAULT_ADVISOR_PROFILE = "sol-high"`，与 SKILL.md
  档位表（data-loss / security / migration → astra）不一致：只传 `--risk data-loss` **永远拿不到
  astra**，必须显式写 `--profile astra-high`。10-22 的 `DM-RELEASE-STATS-MERGE` 会话就是这样
  在 data-loss 风险下落到 `gpt-6-sol` 的。
- 实现：`advisor_core.py` 两个常量改为 astra；`expert_advisor.py` 帮助文本、`SKILL.md` 档位表、
  `CONTRACT.md` 三处说明、本仓库 `AGENTS.md` 的顾问路由条目同步。技能自带测试 **170 passed**。
- 验证：`--status` 显示 `default_profile=astra-medium`；dry-run 不带 `--profile` 时
  `--risk concurrency` → `astra-high / gpt-6-astra / high`，`--risk ordinary` →
  `astra-medium / gpt-6-astra / medium`；显式 `--profile sol-xhigh` 仍解析为
  `sol-xhigh / gpt-6-sol / xhigh`（兼容档可用）。
- 代价/风险：astra 超时档更长（180s / 240s），codex 回复目标字数更短（2500 / 3000 字）；
  若 Astra 通道不可用，**不会**自动降级到 sol（遵守"不换 provider、不重试"），需显式重发
  `--profile sol-*`。跨仓库生效：改的是本机技能目录，不是本仓库代码。

## 2026-10-23 — 恢复成本优先：`CURRENT_STATE.md` 上限 40KB，历史进归档，180k 只是评估点

- 决定：`memory/CURRENT_STATE.md` 保持 **≤ 40KB**，只放「当前前沿」+ 最近条目；更早条目原样移入
  `memory/archive/CURRENT_STATE_ARCHIVE_<date>.md`，并在文件头写归档指针。裁剪只搬不改。
- 决定：恢复状态时**先读当前前沿，再按需查归档**；禁止再"通读全文"式恢复。
- 决定：`180k` 是**交接评估点**而不是自动交接；`150k` 起外置证据、`200k` 前停止接新任务并收尾。
  是否交接按经济性判定：预计剩余调用数 × 延迟节省 > 打包 + 重建 + 验证耗时。
- 为什么：2026-10-23 实测——按旧规则"读 AGENTS.md + 全套 memory"的重建下限约 **120k token**
  （其中 `CURRENT_STATE.md` 270KB 独占大头），而只读一份 2,536B 交接包的重建实验 4/4 控制问题答对、
  成本约 1k token；继续执行的反事实成本仅约 +70s（≥180k 的 18 次调用，步中位 8.4s vs 4.5s）。
  即：交接包本身很便宜，贵的是恢复规则把整个 memory 拖进来。
  **裁剪后实测**（冷启动子代理，只读 `AGENTS.md` + `CURRENT_STATE.md` + `PROJECT_MAP.md`，
  808 行 / 约 70k 字符）：峰值上下文 **49,501 token**（其中文件内容约 31k，其余为系统提示），
  满足"实际输入 < 50k"的验收线，但只差 500 token——所以 40KB 上限不能再放宽。
- 违反代价：不裁剪就交接 = 刚开新会话就吃掉 60k+ 预算，等于把 200k 硬闸的一半交给历史；反之
  裁剪过度会丢约束（重建实验里接手者已指出"未给裁剪目标大小"这类缺口）。
- 来源：顾问 run `06a4881714794980a7e9cc7bc2b59239`（astra-high，决定 2 = partial）；
  `docs/AGENT_DISPATCH_PROTOCOL_20261022.md` §9.5.1 与 §10。

## 2026-10-23 — 并行度按观测区间报告，不报单点；机制损耗与争用要分开记

- 决定：调度并行度对外只报**观测区间**（本轮 1.19–1.75×，n=2 组），不再引用 1.37× 作为单点预测；
  引用 1.37× 时必须同时给区间与样本量。
- 决定：标定必须分开记两个量——**协调开销**（并行墙钟 − max(单元)）与**争用系数**
  （并行单元时长 / 串行同类单元时长）。只报总比值会把两者混在一起。
- 决定：计时端点必须统一（派发消息 → 最后交付文件落盘；单元 = 成员自报开始 → 该单元最后文件），
  禁止把"派发→落盘"和"自报→自报结束"混用。
- 为什么：本轮实测协调开销只有 7.8–9.7s（重叠近乎完美），比值差异几乎全来自单元本身快慢
  （c ∈ [0.88, 1.74]，g3 的并行单元甚至比串行同类单元快 12%）。混算会得出"并行有损耗"的错误结论。
- 违反代价：用单点 1.37× 排期会系统性高估；不分开记协调/争用则无法判断该加通道还是该均衡负载。
- 来源：顾问 run `06a4881714794980a7e9cc7bc2b59239`（决定 1 = partial，判"证据不足、不可确认"）；
  `docs/AGENT_DISPATCH_PROTOCOL_20261022.md` §9.5.1。

## 2026-10-23 — 顾问调用必须后台发出并并行做"结论无关"工作，禁止发出后自堵

- 决定：顾问（Expert Advisor）调用一律后台发出；发出后**禁止**立即用带 wait 的
  `job_output` 堵住。等待期只做落在「结论可能改变的范围」**之外**的工作：已有证据索引、
  需求已稳定的文档骨架、与待决方向无关的已授权成员任务、与待决方向无关的定向门禁。
- 决定：禁止在等待期启动依赖结论的实现、接口定稿、集成，以及按假定结论启动的下游任务。
- 决定：每次调用必须记三个数——`hidden_wait_s`（顾问耗时）、`coord_s`（并行带来的额外协调）、
  `discarded_s`（结论推翻后废弃的工作量）；净收益 = hidden_wait − (coord + discarded)。
  连续 3 次净收益 ≤ 0 即撤销该做法，回到阻塞等待。只记 hidden_wait 不算并行化。
- 为什么：会话 `9a9119bd` 实测两次顾问调用纯阻塞 4.8 min，占该会话活跃时间 15%；
  同会话 100 个后台 job 合计仅 514s，说明瓶颈不是"没后台化"，而是"后台化后立刻自堵"。
- 违反代价：把等待时间继续当墙钟成本付；或反向出错——并行做了依赖结论的工作，
  结论一改就白做，比等待更贵（最强反例：顾问改写需求本身，连骨架都报废）。
- 来源：顾问 run `94ca423fbd434d07b5f243f72c74c6be`（astra-high）决定 1=adopted；
  `docs/AGENT_DISPATCH_PROTOCOL_20261022.md` §10。

## 2026-10-23 — D5 方案 B：车型合计可含"人工声明的关联架构件"

- 决定：允许在车型下**显式声明**架构件单号（`data_model_vehicle_arch_links`），
  已匹配的声明并入该车型合计（方案 B）；同时必须保留"仅项目件"数字作对照。
  声明是人工口径，记录 车型/单号/依据/操作者/记录时间/生效期/revision，撤销保留历史。
- 决定：声明与 `watchlist`（落库范围）**分开存储**。后者的语义是"抓取时保留哪些单"，
  若复用会让同步范围与统计范围绑死，两者都无法单独解释。
- 决定：失配必须分四态披露——已匹配 / 来源不符 / 快照缺失 / 键冲突；
  只有"已匹配"计入合计。`来源不符` 指声明写的是项目件单号，`快照缺失` 指上游剔除或未同步。
- 决定：同一架构单被多车型声明时，各车型视图各计一次（称关联覆盖），
  跨车型合计按单号去重（`linkedInstanceCount`），禁止把车型数字直接相加。
- 为什么：报表内没有可靠字段可自动关联（SOR/前缀/台账均已被否），
  唯一可信来源是用户逐单声明；不设四态就会把"写错单号"和"还没同步"静默算成 0。
- 违反代价：把不匹配的声明计入合计会制造虚假完成率；复用 watchlist 会让改统计范围时
  误改同步范围。
- 来源：用户 2026-10-23 选择方案 B；顾问 run `b039a80…`（astra-medium）三项建议。

## 2026-10-23 — D5 分组方案定稿：架构件按平台单列，禁止再引入任何"推断归属"

- 决定：D5（`tdc_data_model`）分组口径定稿——项目件按车型统计并计入车型合计；
  架构件按架构平台（`Ar-L` / `Ar-L+`）单列，不并入任何车型合计。**这是终态，不是临时折中。**
- 决定：**不得**用 `EWO/SOR号`、`流水单号` 前缀、IA 号前缀或 TDC 按车型查询结果
  去推断"平台单属于哪个车型"。已用测试锁死：`dimension_fields()` 签名里只有
  `项目/车型`，出现 `ewo`/`document`/`ledger_vehicle` 即视为回流。
- 决定：项目派单台账一项**关闭**。用户 2026-10-23 确认台账不存在——所谓台账就是
  TDC 按车型查询的结果，而该查询结构上不返回 `Ar-` 行（两份导出交集为空）。
  若将来出现独立于 TDC 的派单关系来源，须开新决策、显式加参数、先补口径评审。
- 为什么：报表 47 列内没有能表达"平台单 ↔ 车型"的字段。SOR 是零件定点文档编号
  （实测 3 例 F620S 发布单 SOR 写 F710S 即为反证），流水单号前缀在 2026 年批次已消失。
  任何推断都会得到"看起来对"但语义错误的完成率。
- 违反代价：把架构件硬算进车型，会产出一个既非车型口径也非平台口径的数字，
  且错误是静默的——不报错、数字合理、事后难发现。
- 来源：用户 2026-10-23 两轮澄清；`docs/DM_RELEASE_STATS_MERGE_PLAN_20261022.md` 第〇、二节。

## 2026-10-23 — 架构件按平台单列，SOR 不得作归属证据（推翻 2026-10-22 归集口径）

- 决定：**推翻** 2026-10-22 那条"SOR 号车型码 > 流水单号前缀 > 平台池"的归集口径。
  架构件一律按架构平台（`Ar-L` / `Ar-L+`）单列统计，不归属单一车型、不并入任何车型合计。
  项目件按车型统计并计入车型合计。
- 决定：`EWO/SOR号` 与 `流水单号` 前缀**都不是**归属证据，代码里不得再引入。
  `dimension_fields()` 只接受 `项目/车型`（与可选台账车型）。
- 决定：车型归属的唯一权威来源是**外部项目派单台账**；台账接入前 `vehicle` 留空，
  台账命中时归属方式记为「台账归属」并单独标注，不与平台口径混算。
- 为什么：SOR 是零件的定点文档编号，属于零件，不属于数模审批单。实测反证——项目件
  228 实例中 35 个带车型 SOR，其中 3 个发布车型 `F620S` 而 SOR 写 `F710S`；若 SOR 是
  发布归属，该数应为 0。早期实现据 SOR 把架构件 94 单中的 34 单错误归到车型。
- 违反代价：把架构件硬算进车型，会产出一个既非车型口径也非平台口径的完成率；
  用 SOR 归属会让"看起来对"的数字（32/35 巧合一致）掩盖语义错误。
- 来源：用户 2026-10-23 澄清与 `docs/DM_RELEASE_STATS_MERGE_PLAN_20261022.md` 第〇、二节。

## 2026-10-23 — 展示标签与筛选值必须分离（D5 复合分组教训）

- 决定：阶段图/图表下发的分组 label 只作**展示**；凡是 label 由多个维度合成的，
  必须同时提供机器可读的筛选路径，或在筛选层识别并改写该 label。
  D5 采用后者：`_split_data_model_group_filters` 把含 ` · ` 的复合标签从 `stage`
  下推里剔除，改在读取侧用同一个 `group_label` 原语过滤（原始 `项目/车型` 值仍下推 SQL）。
- 决定：同一份统计若有多个入口（交付物详情页 / 独立表单页），**两个入口都要接同一套
  归集原语**，不得只在其中一个入口生效后在文档里声称"已呈现"。
- 决定：读取侧遇到缺维度键的旧快照，用保留的 `values` 重算（`_enrich_data_model_dimensions`），
  已有键不覆盖；不做批量回填，也不让新旧快照在同一图表里按不同口径混算。
- 为什么：评审 R1–R4 实测证明——合成 label 直接回灌 `stage` 筛选会让明细归零（用户可见回归）；
  只改一个入口会造成两个页面数字打架；只按 `stage` 兜底会让历史架构件全被读成平台池。
- 违反代价：静默的"图表有数、点开为零"或"两个页面分组不同"，都属于用户无法自行察觉的口径错误。
- 来源：`docs/CODE_REVIEW_D5_20261023.md`、`docs/DM_RELEASE_STATS_MERGE_PLAN_20261022.md`。

## 2026-10-22 — D5 项目件/架构件归集口径（仅 tdc_data_model）

- 决定：架构件（`项目/车型` 以 `Ar-` 开头）按「SOR 号车型码 > 流水单号车型前缀 > 平台池」
  归集到车型；**平台池不并入任何车型合计**；实例内多行证据不一致时按「证据优先 → 行数多数 →
  SOR 号优先 → 车型码最小」统一；同一实例 `项目/车型` 原值不一致时不做归并。
- 决定：归集结果只写进 D5 的 `dimensions_json`（新增 `dataSource/vehicle/attribution/archPlatform`），
  **不改写 `stage`**，不新增 `deliverable_form_rows` 索引列；旧快照由 `resolve_dimensions`
  用同一套纯函数兜底，免回填。
- 决定：D5 的阶段图走专属 `_data_model_group_status`（提前返回），`tdc_sor` 及其余报表
  继续走原 `_stage_rows` 分支。归集维度标签只登记在 `tdc_data_model` 的 FormSpec，
  不放进 `DEFAULT_DIMENSION_LABELS`（否则外溢到所有交付物）。
- 为什么：两份导出的零件号交集仅 3 个，不能按零件合并；且报表车型 ≠ 数据真实服务车型
  （架构件报表 34 个实例 SOR 指向 F710S、仅 2 个指向 F620S）。
- 违反代价：改写 `stage` 或把维度标签放进全局默认值会污染其他交付物的分组与展示；
  平台池并入车型合计会静默错算完成率。
- 来源：`docs/DM_RELEASE_STATS_MERGE_PLAN_20261022.md`；顾问 run `e634b47c…` / `1812448a…`。
## 2026-10-22 — 多任务批次默认走 DSH Team（spawn_teammate + wait_agent + team_task_*），标记文件等待降为兜底

- **决策**：多任务批次用共享任务板 + 持久成员：`team_task_create`（`blocked_by` 依赖、
  `write_scopes`）→ `spawn_teammate(context=fresh)` → 有本地活就不等待（完成消息随下一轮到达）
  → 真正空闲时 `wait_agent` 单次 300–600s 长等待 → 唤醒后 `list_agents` + `team_task_list` 对账。
  **修复轮用 `send_message` 续跑原实现者**，不新开"Fix round N"代理；评审角色另开 fresh 成员。
  上一条"标记文件 + 自建等待器"降级为不启用 Team 时的兜底。
- **为什么**：本机实测（同日两轮探针）——两名成员同时 `running`、标记写入同一秒（真并行）；
  `wait_agent` 靠活动唤醒返回 `{"timedOut":false}`（事件订阅，非轮询）；普通 `subagent` 的结束消息
  也会自动推入主上下文；`send_message` 唤醒 inactive 成员后它能逐字复述上一轮内容（持久上下文）。
  旧会话 27 次 300s 轮询与 `wait_agent` 报 `no-active-peer` 的根因是当时用 `subagent` 而非 team 成员。
- **违反代价**：继续用 `subagent` + shell 轮询会把同类批次锁在 6.8h，并让修复者每轮从零重读；
  把 `write_scopes` 当互斥会静默覆盖（它只给 `writeScopeWarnings`，不阻断），
  路径级互斥仍须过 `dispatch_wait_protocol plan`。
- **来源**：`docs/AGENT_DISPATCH_PROTOCOL_20261022.md` §6（含探针表）；探针证据
  `.runtime/team-probe/a.json`、`b.json`（本地，不入库）。

## 2026-10-22 — 多任务批次：标记文件等待 + 写入清单互斥并行 + 门禁分级

- **决策**：子代理完成以 `<repo>/.agent/status/<task_id>.<role>.json` 标记文件为准，主代理用
  `tools/agents/dispatch_wait_protocol.py` 的多路等待器一次监视全部在途标记（任一终态即返回，
  stall 600s、硬上限 1800s）；禁止再用固定 300s `Start-Sleep` shell 轮询。并行只从"只读评审 ×
  下一任务实现"开始，写通道默认上限 2，派发前必须通过 `plan` 校验（写入清单两两互斥、
  禁全仓副作用命令、子代理不 commit）。
- **为什么**：2026-10-21/22 长会话实测——子代理串行关键路径 19,296s 占墙钟 79%，
  固定 300s 轮询 48 次中 27 次撞满上限；顾问仅占 1.9%。模型步时延与上下文长度无显著相关
  （中位 9.5s vs 15.4s），所以墙钟只能靠并行与减少回合，上下文治理只服务于成本与质量。
- **违反代价**：串行派发继续让同类批次停在 6.8h；并行写同一文件会产生静默覆盖与
  `index.lock` 冲突，因此写入清单互斥与 git 串行不可省；迭代期跑全量会把约 6 分钟/次的
  等待乘上 12 次。
- **来源**：`docs/AGENT_DISPATCH_PROTOCOL_20261022.md`；顾问 run `8af70612-9fc2-423c-ae51-7b167f599990`
  （claude-opus-5-5 / xhigh / `--risk concurrency`，裁决 1=adopted、2=partial、3=adopted）。

## 2026-10-03 — 签署日报 v2.0 与数模关注清单的几条长期约定

- 插件 id 保持 `sign-daily`（规格叫 signing_report）：改名会让 v1 的配置表成孤表。表前缀 `p_sign_daily_`。
- 日报口径只在 `plugins/sign_daily/rules.py`；基线不存汇总数，存零件级原始行并按今天口径重算（规格 D3）。
- 关注清单的唯一存放处是 tdc_data_model 归档任务的 filters_json（`syncScope`、`watchlist`），两条同步路径都读它；
  TDC 不能按流水单号查，所以抓全量、落库前过滤；快照在 `schema.coverage` 记覆盖范围，「最近一次全量」只认 kind=all。
- 花名册本地层按规范化姓名做主键（同名不同科室导入时就拦下），种子只放姓名和科室，不放工号。
- 同步设置列的写入一律走宿主既有接口（update-policy、scheduled-archive jobs），不在插件里另开写路径；
  绑定设置改动记到关联归档任务的 scheduled_archive_config_audit。
- 来源：`docs/SIGN_DAILY_V2_AUDIT_20261003.md`。

## 2026-10-01 — 插件化重构立项：宿主 + 功能插件 + Schema 视图 + onedir 签名插件包

1. **方向**：保留 `services/` 能力层，把 Web 层、数据归属和打包分发重建为 CTFd 式 Flask 插件目录（`register(host)`）+ `plugin.json` 声明式清单 + calibre 式签名 `.vsepkg` 导入；前端为无构建的 Preact + htm（用户确认）。
2. **迁移纪律**：绞杀者方式分 4 个 Sprint；重构期间新需求一律写成插件，不再往 `app.js`、`web/app.py`、`core/db_manager.py` 加代码；插件不得互相 import 或直接写公共表。
3. **基线**：重构前代码点为分支 `checkpoint/pre-plugin-refactor-20261001`（d15d0f2）；重构分支 `refactor/plugin-host`。
4. **表单定义单一来源暂放 `core/form_registry.py`**：onedir 包里插件以源码放在 exe 旁、不进 PYZ，旧 services/core 在冻结运行时无法 import 插件目录；旧调用方迁完后再移入插件。
5. **S1 门槛演练（Claude 执行，2026-10-01）**：用 `tools/new_plugin.py` 新建只读“归档任务看板”插件，只改了插件自己的 `backend.py`（约 30 行）和 `static/pages/jobs.json`，宿主与旧文件改动为 0；浏览器验证通过后删除（只是演练，不上线）。演练暴露的 UI Kit 缺口（图例文字写死）已补上 `labels`。容器时钟不能当真实耗时，“新增展示页 ≤45 分钟”仍需开发者本人实测一次。
6. **签名插件包（S2）**：`.vsepkg` 用 Ed25519 签名（`cryptography`），私钥只在打包机，用 `tools/plugin_keys.py init` 生成并把公钥写入 `host/trusted_keys.json`；导入只暂存，重启时生效，新版本加载失败自动回滚到上一版或随包内置版本。用户在“设置 → 插件更新”页操作，不会强制更新。
7. **表单 form_key 不再用 SQL CHECK（S2）**：合法性由写入前按 `core/form_registry.py` 校验；旧库检测到 CHECK 时整表重建一次。`CURRENT_SCHEMA_VERSION` 保持 14，这样回退旧版 exe 仍能打开数据库。
8. **数据库按域拆分（S3）**：`DatabaseManager` 变成门面，方法按领域放在 `core/repos/`（项目状态、表单快照、自动同步、定时归档、crawl 任务、插件迁移），共用常量和辅助函数在 `core/db_common.py`；对外接口不变。插件自己的表用 `p_<id>_` 前缀，由 `host.migrate([(版本, fn)])` 做只加不减的迁移，版本记在 `plugin_schema_versions`，数据库版本高于插件时跳过不报错（保证插件包可回滚）。
Cost if violated: 新功能继续散落到共享巨型文件，增量发布无法实现。
Source: `docs/PLUGIN_REFACTOR_PROPOSAL_20261001.md`、`docs/PLUGIN_REFACTOR_PLAN_20261001.md`。

## 2026-09-25 — NCR 命名行：位置视图是权威值来源，标签字典只是有损投影

1. **`NcrWorkbookRow.named_row()` 必须携带契约顺序的 `values`**。官方 NCR 进度数据表头有 11 个
   角色标签各出现两次（列 37..47 办理时间 / 列 52..62 执行人），标签字典按「后写覆盖先写」构建，
   是**有损**投影：按标签重建位置视图必然丢掉一个同名列。因此位置数组是权威值来源，
   读取侧位置优先，标签键只供按标签取值的消费者使用。
   代价：命名行多一个数组键；任何对快照行做 exact-equality 的断言都必须同步更新。
   违反代价：11 个办理时间日期被静默覆盖 → 所有节点被误判逾期（2026-09-25 审计 Major）。
   来源：`docs/PLAN_20260925_BOARD_TRIM_AND_ARAS_UNIFY.md`（审计修复轮）+ Codex `sol-high` 咨询裁决。
2. **不采用「父表头消歧」改标签键**。那会改变命名行形状、破坏与 Aras 命名行一致的约定，
   并要求所有按角色标签取值的代码同步改；收益小于风险。
3. **行身份语义不得因行形状改变而变**：`_ncr_row_identity()` 优先 `NCR编号` 标签、否则前 10 列拼接，
   使同一行带不带位置视图得到相同 `rowKey`（修复不产生新身份键）。
4. **历史有损快照不回填、也不假装已修**：只带标签键的行保持原读取边界，并 emit
   `forms.ambiguous_header_labels`（有界、非敏感）+ `remedy=reproject_from_archived_workbook`；
   补救路径是重新同步（归档路径保留官方 XLSX 原件）。禁止把历史行当作修复后的正确数据。
5. **重复表头标签是契约事实，必须由守护测试钉住**（重复标签集合、索引、父表头语义、
   阶段日期命中第一组）。上游表头一变即失败提醒重评读取口径；**禁止改契约文件规避**重复标签。
6. **EWO 分析缓存来源标签写作 `aras_ewo`**：所有 Aras 报表写入侧都用限定标签，
   裸 `"aras"` 仅保留为历史缓存读兼容（`is_ewo_source_type` 对两者皆真，读取语义不变）。
7. **披露事件的载荷必须落在录制白名单内**：`core/diagnostic_recording.safe_metadata` 只转发
   `_NUMBER_FIELDS` 数字键与 `_TEXT_FIELDS` + 闭集 `_VALUES` 的文本键，其余键在落盘时被整体丢弃
   （事件名仍留存，`data` 变 `{}`）。产品新增诊断必须用白名单内的键名，或按既有做法把词条加入 `_VALUES`；
   新增披露必须配一个"经 `Recorder` 录制导出后 `data` 可读"的回归测试。
   违反代价：告警看起来存在，运维实际读不到任何数字（2026-09-25 两处 NCR 披露同时踩坑）。
8. **历史快照不回填、读时不诊断**：`normalize_form_rows` 的生产唯一调用点是发布路径
   `build_form_snapshot`；快照读取路径不重新归一化。因此纠正历史错误数据的唯一路径是重新同步
   （归档保留官方 XLSX）。**禁止**把库里历史行的 `values` 当权威去"重投影"——那是被覆盖值还原出的污染数据。
9. **同名表头标签的列一律不还原**：`_ncr_header_mapping_values()` 对重复标签（NCR 进度 11 组）不填任何位置，
   宁可"未判定"也不让执行人姓名落进办理时间列；带位置视图的行不走该分支。

## 2026-09-25 — PAA/NCR 与 EWO 同构：单一解析口径、工作簿准入门、来源标签限定、元数据取代硬编码

1. **NCR 官方工作簿只有一个解析口径**：`services/aras_ncr_workbook.parse_ncr_workbook()`。
   同步路径（`project_status_connectors`）与归档路径（`scheduled_archive_connectors`）都必须
   消费它，行形状统一为「按已批准表头标签命名的字典 + `sheetName`」。禁止任一路径再自建解析
   或发布位置行——读取按 `snapshot_at DESC` 取最新，双形状会让同一交付物的明细/图表口径
   随"最后写入者"翻转。
2. **完备性词表仍由 `services/pagination_integrity.py` 单点拥有**：官方工作簿准入新增
   `WorkbookBookkeeping` + `decide_workbook_outcome()`，`COMPLETE_STOP_REASONS` 增加
   `workbook_rows`。判定只消费簿记事实（读取/解析/空行/表头/未归类行、表头契约、截断），
   不消费业务字段语义。**`complete` 只表示"满足准入策略"，不等于"证明源端零丢失"**；
   官方工作簿没有声明总数，不得宣称与分页报表同等的源端全量保证。
3. **NCR 准入 fail-closed 的分支优先级即契约**：不可读 → 表头不符 → 截断 → 行被拒 →
   簿记不平 → 存在未归类行 → 空表 → 通过。同步路径 `require_complete_workbook()` 抛错；
   归档路径保留官方产物，以 `projection_error` + manifest 簿记事实披露并转 attention。
4. **EWO 阶段机只适用于 EWO**：分析缓存写入侧必须用 `analysis_source_type()` 产出的限定标签
   （`aras_ewo` / `aras_paa` / `aras_ncr`）。裸 `"aras"` 仅保留为历史缓存读兼容，
   禁止在新写入路径使用（否则 PAA/NCR 会被按 EWO 语义归一化与评分）。
5. **能力注册表是同步契约的唯一来源**：`supportsRecordSet` / `completenessPolicy` /
   `defaultDepartment` / `filterKeys` / `boardVisible` 一律从
   `core/project_status_contracts.py` 派生。禁止在连接器、路由、前端再写
   `deliverable_id == "VPI-T2-D3"` 之类的行为分支，也禁止把默认责任部门硬编码在连接器里。
   `filterKeys` 必须与连接器实际消费的查询键一致（由测试守护），`matchKeys` 必须包含
   `filterKeys`（PATCH 校验与连接器同源）。
6. **看板可见性与统计参与解耦**：`boardVisible=False`（当前 D1/D4）只影响首页卡片区与
   交付物明细表的渲染，不改变交付物存在性、详情页、分析接口、审计与完成度统计分母。
   `countsTowardCompletion` 仍单独控制分母参与。
Cost if violated: 同一交付物两种快照形状导致明细/图表忽多忽少；NCR 少行被当完整写入（静默丢数）；
PAA/NCR 被 EWO 语义误判逾期；新增交付物仍需改多处 id 分支（结构继续漂移）。
Source: 2026-09-25 用户批准 `docs/PLAN_20260925_BOARD_TRIM_AND_ARAS_UNIFY.md`（外部顾问 `sol-xhigh`
第二意见已采纳：P1/P2/语义隔离同次上线、服务端看板投影、工作簿准入 (a)、双写者同形、不断言源端全量）。

## 2026-09-25 — 分页完整性容忍度契约修订（方案 1-A 的 95% 阈值不得定案，方向改为有界放行 + 显式披露）

1. **方案 1-A 的 95% 相对覆盖率阈值不得作为长期安全阈值**：该阈值只约束 `declared_total − unique_count`，不约束实际折叠条数（809 行可少 40 条、10 万行可少 5,000 条仍判 complete）。在拿到生产身份/抓取证据前，任何非零容忍度不得定案。
2. **长期方向（外部顾问裁决，lead 采纳）**：终局放行采用有界容忍 + 显式披露——容忍度为调用方显式传入的策略参数（默认严格；TDC data_model/sor 显式选有界容忍，Aras 保持严格，完整性模块不识别来源业务语义）；放行终局须携带独立 stop_reason（`reported_pages_with_duplicates`，待消费方审计后纳入 `COMPLETE_STOP_REASONS`）与折叠数/声明总数/去重数诊断；`complete=True` 语义为"满足准入策略"，不得表述为"证明零丢失"。
3. **临时护栏（Phase 1）**：`allowance = 0（declared_total < 20）；否则 min(1, floor(0.01 × declared_total))`；折叠数与 `max(0, final_total − unique_count)` 均不得超过 allowance；簿记一致性核对（原始读取数 = 去重数 + 折叠数）须对 `overflowed` 豁免。上限如需提高（例如至 3 条）必须用 `min` 形态并以生产证据校准。
4. **禁止**：仅凭相对比例放行；在 `services/pagination_integrity.py` 内识别 TDC/Aras 业务来源或字段语义（容忍度只经调用方参数进入）。
Cost if violated: 行键缺陷或上游重发造成的成规模误折叠被判 complete → 静默数据丢失并污染聚合统计与完成度分母；或回退到第 1 页 1 条业务重复即熔断的 HTTP 422 产线阻断。
Source: 2026-09-25 外部专家顾问裁决（脱敏咨询包：分页完整性方案 1-A 安全边界定案）；关键主张已由 lead 在当前代码上核验（`services/pagination_integrity.py:67-76,120-131`、`services/tdc_crawler.py` 去重循环与溢出豁免、词表消费方清单）。

## 2026-09-23 — SOR 聚合字段映射容错、数模状态全链路闭环与 PAA/NCR 白名单补齐

1. **聚合向导 note 字段映射容错与清洗**：
   - 前端向导在聚合模式下，禁止硬编码 note 映射列，必须与最新脱敏字段报告（`fieldReport.fields`）做动态交集；
   - 后端在 `_mapping_evidence_error` 校验中，对列表型 `note` 字段只要候选列与 `observed_fields` 交集非空即可放行，并将清洗后的交集列表写入数据库，严格保证存库 `mapping ⊆ observed_fields`。
2. **数模状态筛选（8 点契约闭环）与严格全等完成态**：
   - `TDCDataModelFilters` 及相关 8 处注册表完整闭环支持 `status` 字段；
   - 完成态枚举扩充支持 `{"4", "已完成", "完成", "审批完成", "审批通过", "已归档", "归档", "已发布", "流程结束", "已生效"}`，禁止使用子串匹配以防“审核不通过”误判；
   - 严禁将快照完成时间反写进数据库业务表的 `actual_date`，维持 Field Authority 人工隔离。
3. **PAA / NCR 映射发现白名单覆盖**：
   - `web/app.py` 的 `_MAPPING_DISCOVERY_RULE_FIELDS` 必须完整注册 `("aras", "paa")`, `("aras", "ncr_progress")`, `("aras", "ncr_detail")`，且必须包含 `department` 字段与单号别名（`serial_number` 与 `ncr_no` / `paa_no`）。
Cost if violated: SOR 向导因局部字段缺失抛 HTTP 422 阻断启用；数模状态无法按需筛选且完成度始终为 0%；PAA/NCR 映射发现抛 HTTP 400 filters contains unsupported fields。
Source: 2026-09-23 生产实测与子智能体 code-reviewer 架构审计。

## 2026-09-23 — 分页完整性翻页熔断放宽 (方案 1-A) 与 PAA/NCR 交付物同步向导全量同构化 (方案 2-A)

1. **分页翻页熔断放宽（方案 1-A）**：
   - 爬虫翻页中途（`page < reported_pages`），单页出现轻微重复时不提前熔断，爬虫必须继续翻页抓取后续页（返回 `continue`）；
   - 在翻满声明页数（`page >= reported_pages`）且总记录数较多（>= 20）时，允许极轻微业务重复（去重行数覆盖率 >= 95% 时判定为 `"reported_pages"` 完整）；
   - 少量记录样本（< 20）或去重行数严重不足（< 95%）时，依然 fail-closed 判为 `duplicate_records`（防大批量漏数据）。
2. **PAA/NCR 交付物同步向导全面同构化解耦（方案 2-A）**：
   - 彻底废除 D6-D8（PAA、NCR 进度、NCR 明细）必须跳页面至「自动归档」配置的割裂链路；
   - 将 D6-D8 全面升级为 `syncCapable=True`，注册各自的标准字段映射（`defaultMapping`）与字段别名推导词表（`fieldAliases`）；
   - 前端详情页统一呈现【数据同步向导】（凭据默认统一域账号、车型项目输入、责任部门预填 `技术中心_车体工程`、定时周期下拉），点一次即可一键配置并首次同步，常驻【立即同步】与【修改同步配置】；
   - 后端连接器与运行器在同步执行后全自动构造并持久化表单快照（`publish_deliverable_form_snapshot`），无缝保持表单视图与统计图表的实时更新。
Cost if violated: TDC 多页抓取在第 1 页因 1 条业务重复即中断失败（HTTP 422）；PAA/NCR 交付物同步体验与 EWO 割裂，必须跳出页面去配置归档。
Source: 2026-09-23 用户生产测试确认方案 1-A 与方案 2-A。

## 2026-09-22 — TDC 数模爬虫零件级粒度标识与责任部门解耦规范

1. **TDC 数模 (D5) 零件级（part_detail）行唯一性标识规范**：
   - TDC UWF 数模设计审核流程报表粒度为 `part_detail`（同一流程客观存在多行同零件号、同模号、同名称记录，如左/右侧第二排锁扣组件等）；
   - `_row_identity` **必须优先使用行记录级主键/实例键**（`id`, `recordId`, `rowId`, `detailId`, `partId`, `subId`）；
   - **禁止**将流程级标识（`processInstanceId`, `instanceId`）作为行级主键使用（它们代表流程/审批单，会导致同流程全部零件被误折叠为 1 行并误杀为 `duplicate_records`）；
   - 流程级标识必须归入 `workflow_key`（与 `incident`, `documentNo`, `formId` 等同属流程级）。
2. **向导责任部门多系统命名空间解耦与容错**：
   - 向导禁止硬编码单一系统部门默认值；读取时禁止使用 `|| 默认值` 剥夺用户清空部门参数的权利；
   - Aras 默认 `技术中心_车体工程`，TDC 默认 `车体工程`（提示可留空）；
   - 提供 `normalizeTdcDepartment` 自动剥离 `技术中心_` / `技术中心-` 前缀；聚合取证若遇 `not_found` 支持自动尝试不带部门参数重试一次。
Cost if violated: TDC 数模多页抓取时同名合法零件被误杀致第 1 页自杀式中断（HTTP 422）；或将 Aras 部门误注入 TDC 导致 0 命中。
Source: 2026-09-22 生产实测取证与 code-reviewer 架构交叉审计结论。

## 2026-09-22 — 分页完整性契约单一拥有者 + 错误出口统一 + 失败指引闭集化

1. **`complete/stop_reason` 判定只有一个拥有者**：`services/pagination_integrity.py`
   （叶子模块，无第三方依赖、不 import 上层、**不消费业务字段语义**）拥有 `stop_reason` 词表
   （`COMPLETE_STOP_REASONS` / `is_complete()`）与元数据驱动的终局判定
   （`decide_page_outcome()`，分支顺序即契约）。TDC 与 Aras 两个生产者都必须经它派生 `complete`；
   **禁止**任一爬虫再立字面集合（`tests/test_pagination_integrity.py` 有反向守护）。
   `services/project_status_records.COMPLETE_RESULT_STOP_REASONS` 仅为兼容别名（同一对象）。
   Why：此前同一语义在两个爬虫各自实现，改一处必漏另一处（D3/EWO 迟早同类失败）。
2. **分页完整性只管簿记，不管业务身份**：`complete` 只由页号/大小/声明总数与页数/去重计数决定；
   业务身份永远只属 `services/project_status_records`。
3. **错误出口唯一**：`web/app.py:_json_error` 是唯一错误出口，`diagnostic` 只承载**有界、非敏感**的
   枚举与计数（如 `stopReason/uniqueCount/duplicateCount/declaredTotal/declaredPages/fetchedPages`）；
   禁止放入上游原文、凭据或业务行内容。抓取类失败**必须**携带完整性事实，否则线上无法定案。
4. **失败指引闭集化**：`ArchiveJobNotReadyError.reason`（credential_not_configured / job_disabled /
   contract_mismatch / filters_invalid / retry_policy_invalid / unknown）与
   `remedy` 指引码（bind_domain_credential / save_domain_credential / …）均为闭集；
   前端只匹配闭集码，**严禁**匹配英文原文文案。
5. **热路径禁止 vault I/O**：`/api/project-status` 只能透出 `credentialConfigured`（既有布尔列）；
   「凭据是否真的可用」留给点击时的 `sync-now` 结果。
Cost if violated: 语义再次分裂并第三次返工；错误响应缺失事实导致又一轮盲猜；
前端匹配英文串在文案变化时静默失效；热路径凭据探测拖慢项目状态接口。
Source: `docs/ARCH_REVIEW_20260922_SYNC_FIX_FEASIBILITY.md`（架构评估）+
本轮实施与门禁证据（全量 2346 passed）。

## 2026-09-22 — 归档同步的「用户显式触发」与「调度」门控必须分离，且前端禁止假成功

1. **门控分离**：`ArchiveSyncRunner.run_once` 的 `enabled_only=True` 是**调度**语义的正确门控，
   但**用户显式点击的同步**（交付物详情页【立即同步快照】→ `POST /api/scheduled-archive/jobs/<key>/sync-now`）
   在默认（新库 6 个内置归档任务全 `enabled=0`）状态下会得到
   `outcome=not_ready / errorType=missing_job`，而端点仍返回 HTTP 200 + `ok:true`。
   若产品口径要求「用户无需先启用定时任务也能同步一次」（形态 A，用户已选），
   必须新增**仅对 `trigger_type="sync_now"` 生效**的显式通道，**调度路径始终保持 `enabled_only=True`**。
2. **前端禁止假成功**：任何 `sync-now` 类调用必须解析
   `results[0].outcome/finalState/errorType/errorMessage`；`not_ready`/`failed`/非零 `exitCode`
   一律按失败展示（脱敏）并给出可操作指引（去自动归档启用 / 保存统一域账号凭据）。
   仅校验 HTTP 状态与 `body.ok` 即为缺陷。
Cost if violated: 用户看到"同步成功"但交付物依旧无数据，比"没有按钮"更具误导性；
调度门控被误放开又会让未启用的任务在后台自动运行。
Source: 2026-09-22 主 Agent 独立代码审计（`docs/CODE_AUDIT_20260922_DELIVERABLE_SYNC_ZCODE.md`）
+ 复现证据 `.runtime/repro_out.txt`。

## 2026-09-22 — 外部快照驱动交付物（D6-D8）同步入口形态：直接可点「立即同步快照」

1. **D6/D7/D8（PAA / NCR 审批进度 / NCR 审批明细）** 虽为 `syncCapable=False`
   的外部快照驱动交付物（`formSnapshotDriven=True`、`countsTowardCompletion=False`），
   但**必须在交付物详情页提供可点的同步入口**，且 **不要求用户先到「自动归档」启用定时任务**：
   入口直接调用对应归档任务的 `POST /api/scheduled-archive/jobs/<jobKey>/sync-now`
   （后端 `ScheduledArchiveAdminService.sync_now` 本就不校验 `enabled`），
   另附「查看同步任务」跳转 `#archive-deliverable/<jobKey>`；任务未启用时给
   「去自动归档启用」的明确指引，**禁止**再渲染永久 `disabled` 的死按钮。
2. **关联键单一来源**：归档任务键必须由 `DELIVERABLE_LINK_REGISTRY` 派生并随
   `/api/project-status` 的 `sourceInfo` 下发（`archiveJobKey`），前端禁止硬编码映射。
3. **TDC 与 Aras 部门命名空间严格分离**：`技术中心_车体工程` 是 **Aras** 口径
   （`_rsp_department` / PAA `department` / EWO `responsibleDepartment`），
   **禁止**作为 TDC（SOR `deptName`、数模 `superDepartment`）筛选默认值；
   TDC 域值形如 `车体工程`（部门级）/ `外饰科`（科室级）。
4. **实施与验证状态**：已完整落地实施并通过自动化测试、Node VM 契约核验与 code-reviewer 严格交叉代码审计（PASS）。
Cost if violated: 用户面对不可用的灰按钮或「没有同步按钮」；再次把 Aras 部门默认值
灌入 TDC 查询导致 D2/D5 一键同步必然失败（回归重演）；关联键硬编码使注册表漂移。
Source: 2026-09-22 生产测试反馈 3 张截图 + 代码/契约/本地库取证实证 +
`docs/PROD_TEST_20260922_DELIVERABLE_SYNC_ISSUES.md`。

## 2026-09-19 — HCI 与系统架构审计决策：统一任务模型、冻结重试语义与桌面/导航重构架构约束

1. **统一任务模型与 Schema 纪律**：复用 `core/excel_tasks.py` 经审计的持久化范式（状态机、租约管理、不存凭据与 Token、幂等性），提供全局统一的任务抽屉 UI 与 `/api/tasks` 外观（facade），严格维持 Schema v14 兼容基线，`crawl_tasks` 采用增量式 DDL，禁止新建平行分裂的任务子系统。
2. **冻结重试语义与 EWO 防重**：端点按外部副作用严格分类——纯读类查询与普通导出（EWO/PAA/NCR query/crawl-all、TDC query/crawl-all）允许重试；带外部写/生成副作用的 EWO 流程增强任务（`/api/aras/ewo/enrichment/jobs`）严禁盲目自动重试，`generation_unknown` 态仅允许通过状态复核（state check）探查，复用既有 durable ownership 模型。
3. **工件统一生命周期**：产物统一落盘至 `data/downloads/`，执行 7 天自动归档清理淘汰策略（7-day pruning），避免单机环境磁盘膨胀。
4. **进程内线程池与同源互斥**：采用进程内 `ThreadPoolExecutor(max_workers=2)`，明确否决 Celery/Redis 等外部重型依赖；针对同一数据源施加并发互斥锁（per-source mutual exclusion），避免共享 Cookie/Session 互踩；抓取支持在分页边界进行协作式取消（cooperative cancellation，<= 2s 响应延迟）。
5. **Fail-closed 启动清理机制**：桌面 EXE 进程退出将终止运行中 daemon 线程；服务启动或重启时执行自检（startup sweep），将孤儿 `running` / `leased` 状态的抓取任务标记为 `interrupted`，彻底杜绝僵尸运行态与虚假进度。
6. **桌面启动与就绪探测**：`webui.py` 新增端口连通性 readiness probe，仅在 HTTP 服务真正监听就绪后通过标准库 `webbrowser` 打开 `http://127.0.0.1:<port>`；提供 `--no-browser` 命令行标志以适配批处理与无头测试环境。
7. **分期推进与测试解耦纪律**：Phase 1 优先落地 Hash 深链路由与测试套件解耦，明确约束「抽屉先行、未建任务抽屉前禁止移除 Excel 顶栏入口」——在统一任务抽屉与 `/api/tasks` 真正落地上线前，严格保留顶栏 6 大导航入口（包括交付物与 Excel 任务），禁止过早收拢或隐藏；专项重构测试套件中脆弱的字符串切片与位置断言（`tests/test_overview_web.py` 等），提升为语义化断言；全流程确保既有测试全绿且地图无漂移。
Cost if violated: 任务语义分裂与重复建设；EWO 盲目重发引发服务端重复记录污染；磁盘空间泄露；僵尸任务混淆用户；UI 结构调整引发大规模陈旧测试假红。
Source: `docs/HCI_BLUEPRINT_ARCHITECTURE_AUDIT_20260919.md` 架构审计与统一决策评审。

## 2026-09-16 — WebUI 第一阶段易用性：原位登录现场保护、显式继续查询与设置分层

1. **版本探测与环境退化**：建立 `core/version.py` 与 `GET /api/version`，优先读取注入环境变量与版本元数据文件，开发环境安全退化为「开发工作区」，冻结环境在无元数据时退化为「独立运行包」，严禁每次请求调用外部 Git 进程或泄漏物理路径。
2. **顶栏独立指示与原位登录**：顶栏独立分别展示 Aras 与 TDC 会话状态；查询未认证或过期时提供原位登录模态浮层，登录取消或失败不刷新页面、不清空表单输入；登录成功后关闭浮层并提供显式【继续查询】按钮，禁止自动重放有副作用或未确认草稿的业务请求。
3. **共享结构化错误与防重**：前端统一封装 `renderStructuredErrorCard`，包含业务影响说明、下一步明确动作与折叠技术详情；保存成功但刷新失败场景下明确告知「已保存」，仅提供刷新显示按钮，禁止诱导重复保存；EWO 未知生成状态严格禁止重发。
4. **设置分层与兼容性保护**：日常业务目录默认展开，低频临时/诊断目录与重试、保留参数收纳在高级维护折叠区；标签清除底层代码字段名，保持 input id/name/类型完全兼容，确保折叠时保存不重置未编辑字段；明确重试次数仅控制实时在线抓取，不越界覆盖定时任务。
Cost if violated: 页面跳转导致工程师填写的条件丢失；错误诱导重复提交业务写操作；设置保存误清空高级参数。
Source: ZCode 会话 2026-09-16 WebUI 第一阶段易用性优化实施合同。

## 2026-09-06 — 环图"按节点状态自动显示"规则口径

auto 模式下，交付物若已完成（完成态取快照换算口径，回退手工值）且主计划中
存在"名称分词后包含其关联节点关键字、且日期已过"的节点，则不再展示；隐藏
数量在 band-head 提示。映射常量 DELIVERABLE_AUTO_HIDE_NODE_KEYWORDS
（app.js）：D1→VDR、D2→VPI、D3→T2、D4→VDR、D5→T2，属产品口径可调整。
节点匹配必须用分词精确匹配且连字符不分词——子串或按连字符分词会把
「VPI-T2 Gate」误判为 VPI 节点。空日期（待排期）节点永不触发隐藏。
Cost if violated: 关键交付物在总览被误隐藏或该隐藏的不隐藏。
Source: ZCode 会话 2026-09-06 用户示例（到了 VDR 阶段隐藏已完成的子系统
开发策略）+ code-reviewer 审计轮。

## 2026-09-06 — SOR 定点流程 (tdc_sor) 注册为第 6 个统一表单

`tdc_sor`（TDC SOR 定点流程，官方 15 列导出，headers 见
report_contracts()['tdc_sor']）按 tdc_data_model 同款机制注册：DDL CHECK
白名单 + 检测式重建迁移（迁移检测条件为存储 DDL 缺任一新 form_key）；
维度口径 stage←车型项目 / section←科室 / department←部门（入库不上图）/
model←类型（仅筛选）；审批状态 API 中英文混合，`_normalize_sor_status`
归一（Completed→已完成）；已完成/Completed 计为完成；已终止/已作废/
Terminated/Cancelled 为终态（不计完成、不计未完成、不判逾期）；逾期沿用
审批中滞留 7 天口径（申请日期起）；“当前待办人”列（索引 14）加入
_CONTACT_INDEXES 脱敏；deliverable VPI-T2-D2 经
DELIVERABLE_FORM_LINKS/DELIVERABLE_FORM_KEY_BY_ITEM 双侧映射到 tdc_sor。
后续新增 TDC 表单照此配方：DDL 白名单+重建检测 → 分析服务四映射+维度/
逾期/状态归一 → runner job→form map → DELIVERABLE_FORM_LINKS → app.js
（键/tabs/筛选标签/图表标题）→ 四层测试。Cost if violated: 位置行错位、
联系人泄漏或状态口径不一致。Source: ZCode 会话 2026-09-06，SOR 官方 15 列
合同与 report_contracts 源字段映射为既定事实。

## 2026-09-06 — 主计划默认里程碑模板与空日期语义

默认里程碑模板为 11 个空日期节点（VPI → 内饰模型评审 → 外饰模型评审 →
LLP VDR → 100% VDR → LLP T2 → 100% T2 → OTS → 验证阀 → 内部体验阀 → 用户
体验阀），milestone_date=NULL 表示"待排期"（schema v13 里程碑列可空）。空
日期仅允许"未开始"节点；种子修复采用**全字段元组比对**：与旧 6 节点种子
完全一致才替换为模板，任何差异（哪怕只调换顺序或改一天日期）都视为用户
数据保留。current_stage_label 必须跳过空日期节点，否则 /api/project-status
500。未来新增"创建项目"接口时必须挂同一模板。Cost if violated: 用户手工
排期数据被静默覆盖，或空日期导致总览接口崩溃。Source: ZCode 会话
2026-09-06（用户确认方案 A + 架构审核修正版）。

## 2026-09-06 — 交付物状态图表读侧联动表单快照，不写库

除 VPI-T2-D1（子系统开发策略，纯手动）外，交付物"当前状态图表"与总览环图
在渲染时从 DELIVERABLE_FORM_LINKS（web/app.py 后端单源）指向的最新表单快照
换算：progress=round(completed/total*100)，状态三态（全部完成→已完成/
overdue>0→已逾期/否则→进行中）；无快照回退手工值；手工进度保留为详细明细
参考值。不向 project_status_deliverables 写回任何字段，字段权威规则不受影
响。快照→交付物映射只允许在后端维护（formLink payload 下发），前端
DELIVERABLE_FORM_KEY_BY_ITEM 仅作归档详情页回退。D2(SOR) 需业务口径确认后
注册表单；D4(造型VDR) 等 A 面契约解锁。Cost if violated: 双源映射漂移、或
自动写库与手工锁定字段冲突。Source: ZCode 会话 2026-09-06 用户确认。

## 2026-09-02 — 数模设计审核流程 (tdc_data_model) unified detail view contract

`tdc_data_model` (数模设计审核流程, TDC UWF `procuwfpe3ddigitalmodeldesignreview`,
47-column export) is now the 5th unified deliverable form. Approved口径:
chart tabs = 项目状态 (stage ← 项目/车型, observed values not fixed list) /
部门状态 (section ← 部门) / 数量趋势; 发布属性 only a filter (model dimension);
department dimension unused (empty select is hidden in UI). Overdue = 审批中
dwell > 7 days from 申请日期 (`_OVERDUE_RULES["tdc_data_model"]`); 已完成 and
已废弃 are not_applicable. Summary incomplete excludes 已废弃 (but in charts
已废弃 falls into the blue "unknown" bucket by design). Detail table hides
columns 12/13 (重量（单件）, 零件合计) everywhere in the view via
`_TDC_HIDDEN_COLUMN_INDEXES`, default visible 15 ending at EWO/SOR号; raw
values stay in stored rows. form_key is `tdc_data_model` (job-key aligned,
auto-links archive cards); project-status deliverable VPI-T2-D5 maps to it in
`DELIVERABLE_FORM_KEY_BY_ITEM`. Why: matches production test product (808 rows,
headers identical to the contract) and user-confirmed preview. Cost if
violated: the detail view diverges from the approved preview and EWO/PAA/NCR
structure. Source: this session's preview confirmation + implementation.

## 2026-09-02 — SQLite form_key CHECK 白名单扩展必须走表重建迁移

SQLite cannot alter a CHECK constraint; `_migrate_schema` rebuilds
`deliverable_form_snapshots` when its stored DDL lacks a newly allowed
form_key (foreign_keys=OFF outside any transaction → rebuild → commit →
foreign_keys=ON; leftover rebuild tables are dropped on next init). Adding a
future form key requires: DDL template + detection-based rebuild + the four
analysis-service maps + runner job→form map + connector form_rows + app.js
maps. Source: tdc_data_model registration, schema v11→v12.

## 2026-09-02 — Accept existing lint/type baseline for this migration

Treat the full pytest result (`1629 passed, 2 skipped`) and scoped flake8 over
the hardening files as the migration gates. Accept the repository-wide flake8
scan-boundary diagnostics and 69 existing mypy errors as out of scope; fixing
them requires a separate quality task. Source: verification after commits
`82827f5`, `86238b9`, and `785c650`.

## 2026-09-02 — Retired the 2026-06 four-role agent subsystem

Deleted `.codex.yaml` (explorer/architect/worker/reviewer role prompts; no
code consumer left) and the related historical docs (`docs/agents/`:
`project_state`, `task`, `review_feedback`, `role_*`, `SOP_worker_coding`,
`implementation_plan`) plus the consumed sprint plans (`PROJECT_OVERVIEW_*`,
`FRONTEND_REDESIGN_EXECUTION_PLAN`). Current collaboration rules: `AGENTS.md`
+ the supervisor harness (`tools/agents/`, `.agents/config.json`) +
`memory/`. Kept on purpose: `docs/PHASE0/PHASE1_*` (refactor rationale),
`DELIVERABLE_UPDATE_MODES_*` (implemented architecture), and
`GPT_WEB_PROJECT_CONTEXT.md` (external-LLM context). Recover via Git history.

## Established ≤ 2026-08-20 — Web/scheduling architecture constraints (promoted from GPT_WEB_PROJECT_CONTEXT.md §6)

- No permanent scheduler thread inside Flask: scheduled work runs as a
  standalone `run_once` runner invoked by Windows Task Scheduler
  (`services/scheduled_archive_runner.py`, `services/project_status_sync_runner.py`).
- External connectors return normalized candidate updates; they never write
  project-status tables directly — the shared update service owns validation,
  field authority, audit, and writes.
- Manual values win by default; scheduled sync respects field authority and
  never silently overwrites manually locked fields.
- A failed run keeps the last successful data and records a sanitized
  failure; it must not clear the dashboard or claim success.
- Preserve the existing `/api/overview` contract; add dedicated APIs rather
  than changing unrelated public endpoints.
- Unattended authentication requires a separately approved credential-reference
  design; plaintext credentials are never persisted to make scheduling work.
Source: `GPT_WEB_PROJECT_CONTEXT.md` §6 (capability claims elsewhere in that
file are partially stale — see CONTEXT_MANIFEST).

## 2026-09-02 — `memory/` is the shared Codex+ZCode memory layer

Four git-tracked agent-neutral files (`CONTEXT_MANIFEST`, `CURRENT_STATE`,
`DECISIONS`, `RECOVERY_NOTES`); protocol in `AGENTS.md`. Chosen because the
only durable cross-agent state was git history plus design docs: SDD ledgers
and `.agents/runs/` are local-only. Cost if violated: state loss on
clone/machine change/session switch, repeated investigation.

## 2026-09-01 — Headless AGY permission denial is a blocked result, never a reason to weaken the sandbox

Reaffirmed after 6 lost AGY runs (see RECOVERY_NOTES). The fix belongs in
detection/classification (`tools/agents/agy_cli.py`), not in disabling
`--sandbox` or granting blanket permissions. Source: `AGENTS.md` → Local AGY
CLI Delegation.

## 2026-09-01 — Form snapshot service stays additive to the existing EWO analysis cache

Existing EWO endpoints and legacy chart-label behavior must remain
compatible. Cost if violated: duplicate EWO storage and an extra migration
surface. Source: SDD ledger ruling 2026-09-01.

## 2026-09-01 — EWO PROC period uses one natural calendar-month boundary, not a fixed 30-day approximation

Requirement says "one month" and month boundaries are user-visible. Cost if
violated: one-day classification differences around short/long months.
Source: SDD ledger ruling 2026-09-01.

## Long-standing — Credential boundaries

- TDC: OIDC login via enterprise account center; passwords, tokens, and
  session data are never written to config, logs, or diagnostics.
- Aras/EWO: reuse the browser session Cookie/Authorization; no local
  credential persistence; expired sessions prompt re-capture, not storage.
- Secrets live only in the Windows DPAPI vault
  (`core/credential_provider.py`, `data/domain-credential.dpapi`, gitignored).
- Redaction (`core/redaction.py`) scrubs tokens/cookies/authorization
  headers from logs, exports, and diagnostics.
Source: README, `docs/PROD_DATA_MODEL_SOR_CAPTURE_GUIDE.md`, code.

## Long-standing — Excel automation is out-of-process for DLP compatibility

Office COM work runs in a dedicated worker process
(`tools/excel_worker_cli.py` / `core/excel_worker.py`), not in-process,
because enterprise DLP transparent encryption breaks in-process COM file
access. Source: `docs/EXCEL_TASK_WORKER.md`.

## 2026-09-02 — NCR/EWO relationship and detail aggregation

- Treat the cross-form relationship as `EWO 1:N NCR`; every NCR must map to
  exactly one EWO, while one EWO may map to multiple NCRs. NCR detail rows
  remain a separate `NCR 1:N detail-row` grain.
- Count NCR progress and NCR detail status/trend metrics by distinct NCR
  number. Sum NCR detail cost values at detail-row grain, aggregate the
  department as the all-region total, and use `区域` as the section
  dimension. Source: user confirmation on 2026-09-02 and the supplied
  workbook cardinality audit.

## 2026-09-02 — Scheduled EWO/PAA default department uses connector-specific keys

The built-in EWO archive filter stores and sends
`responsibleDepartment=技术中心_车体工程`; PAA stores and sends
`department=技术中心_车体工程`. The runner keeps a runtime fallback and the
schema seed repairs the exact early EWO typo without overwriting other user
filters. Why: the two ARAS connector contracts use different field names;
using `department` for EWO causes connector validation failure.

## 2026-09-02 — NCR form status metrics are entity-grain, costs are row-grain

`ncr_progress` and `ncr_detail` summary/status/overdue metrics collapse rows by
the sanitized `NCR编号`, using a stable representative for each NCR. NCR
detail cost charts and detail-table pagination continue to use every physical
detail row. Why: one NCR can have many detail rows; mixing grains inflates
status counts or loses cost values.

## 2026-09-02 — TDC official exports normalize by approved Chinese headers

TDC official XLSX rows are returned by the connector as header-keyed mappings,
but the form analysis layer recognizes approved Chinese headers and restores
the positional 47-column contract before extracting dimensions and dates. Why:
the API dictionary keys and official workbook labels are different contracts;
mapping the latter as API keys silently produces empty snapshot rows.

## 2026-09-02 — Legacy form snapshots use read-side compatibility

Existing installations are not rewritten just to add current schema metadata or
change NCR metric grain. The view service serves the current allowlisted schema
and re-summarizes legacy NCR history from preserved positional rows when the
stored schema lacks the entity-grain marker; status completion is normalized in
the read-side metric projection. Why: this preserves historical rows and keeps
the migration additive while removing mixed-grain dashboard results.

## 2026-09-02 — Form projection completeness is part of archive run acceptance

An archive run with an unreadable/invalid/truncated official form or a failed
form snapshot projection cannot finalize as `success`. The connector returns a
stable projection error code; the runner stores collected artifacts and marks
the same run `needs_attention`, preserving the last good snapshot. Why: a
successful source archive without a trustworthy form projection is not an
auditable successful sync.

## 2026-09-02 — NCR progress export records are identified by Result/_file

The NCR progress parser must not require one server-side `Item type` spelling.
It accepts only a non-empty `_file` child under an `Item` within the top-level
`Result` subtree, retaining the outer record ID and `_file` keyed name. It does
not use `Message` nodes as a fallback. Why: live ARAS returned a valid export
record with a different type value; the scoped relation is the stable contract
while arbitrary XML fallback would risk accepting error metadata.

## 2026-09-02 — Production WebUI package uses an explicit slim build profile

The WebUI PyInstaller spec excludes CLI-only integrations and development
helpers that are not reachable from the WebUI runtime (Selenium, IMAP, Rich,
xlwings, PythonWin browsers, and Flask test/debug modules). It retains the
explicit WinHTTP/pywin32 hidden imports required by the packaging contract.
The size-compliant delivery build uses Python 3.11, PyInstaller 6.22.2, and
UPX 5.2.1, then creates a standard Deflate ZIP containing only
`VSE-WebUI.exe`. Why: the default Python 3.14 build remains above the strict
15,000,000-byte mail limit; dropping Tk or the required COM hidden imports
would trade away WebUI functionality or violate the existing contract.


## 2026-09-08 — Primary local delegation runtime

Supersedes earlier default AGY-only Codex delegation for this project. User explicitly chose Codex lead + local ZCode Gemini bounded worker; optional free-GLM periods use one interactive ZCode GLM lead. Gemini is subscription/fixed quota, so optimize Codex allowance and acceptance success rather than minimizing Gemini reasoning at the expense of retries. Keep Flash High initially.

Reuse supervisor contracts/worktrees/checks, select zcode-app-server explicitly, and return high-risk/unclassified work to the current lead without another Codex planner call. Do not silently fallback to paid providers. Keep AGY/DeepSeek as explicit opt-in only. Native-tool guard, process-tree cleanup, model preflight and final diff/check review are required. New worker branches use codex/ prefix.


## 2026-09-09 — SOR identity and failure contract

- Resolve SOR project number/name to a unique internal ID with exact trimmed matching; reject missing/ambiguous/stale/mismatched identities. Do not reuse display text as carTypeProjectAll[0]. Blank filters remain unfiltered without a project-list request; cache only within one client.
- Retain query_failed compatibility while preserving allowlisted diagnostic stage/status/code/request identifier in archival messages. Arbitrary upstream prose stays out of persisted history. Do not mark workflow-list fallback as successful official XLSX export.

## 2026-09-10 — Gemini dual-tier and 272K worker policy

- Codex is the sole control-plane authority: use `gpt-5.6-luna` with `max` reasoning for architecture, security, public contracts, task decomposition and final integration; preserve its native context window.
- All non-Codex workers use an effective 272,000-token context ceiling. Gemini total usage is not cost-capped; output, waterline, wall-clock and loop limits exist for protocol stability, side-effect safety and context overflow prevention.
- Use Flash for bounded exploration, mechanical implementation, tests and ordinary UI work. Use Pro for complex implementation, root-cause analysis and deep read-only review. High-risk tasks remain Codex-controlled with Pro as an advisory reviewer only.
- The default worker path is ZCode app-server with explicit model slots and no automatic GLM/provider fallback. GLM is an explicit optional probe whose failure skips the side path.
- Worker-to-lead communication uses bounded `handoff.v1.json`; raw tool output, screenshots, credentials and provider diagnostics remain local evidence. The runtime must preflight model identity, protocol fields, scope policy and transport before a formal worker run.

## 2026-09-10 — Generated project map and Markdown lifecycle policy

`PROJECT_MAP.md` is the default Agent-facing code-navigation entrypoint. Its
volatile file, symbol, route and source-fingerprint sections are generated by
`tools/generate_project_map.py` from an explicit production allowlist; raw
crawler evidence, build artifacts, runtime state, historical root scripts and
session documents remain default-deny. `AGENTS.md` requires map-first,
scope-limited searches and `memory/CONTEXT_MANIFEST.md` remains the memory
navigation layer rather than duplicating the code map.

Markdown is classified as Active, Generated, Historical, Reference/Evidence or
Scratch. Active documents point to code/tests/decisions, generated documents
are refreshed by their named generator, and historical or scratch material is
not default Agent input. Why: the repository contains a large tracked crawler
sample pool and many dated planning artifacts; a manually maintained directory
tree or README cannot reliably distinguish production code from evidence.

## 2026-09-11 — safe diagnostic capture scope

User approved the complete observable WebUI/Aras/TDC/sync/archive/storage chain, excluding Office/Excel Worker/API. Use local cross-process recording with structural metadata and stable per-recording fingerprints, not raw payload capture or external telemetry. The operator guide states capacity, retention and evidence limitations. A matching CLI shares the application data root; existing Windows Task Scheduler definitions are not modified automatically.

## 2026-09-12 — main context governance and weekend worker profile

- Keep Codex on its native context window, but enforce orchestration watermarks of 150K (bounded-read monitoring), 180K (phase Handoff) and 200K (new micro-session). Trigger Handoff early for a phase boundary above 150K, a 20K uncached increment, an 8K tool return, or browser image payload.
- Keep the normal ZCode Gemini Flash/Pro route unchanged. Use the explicit project profile `weekend-5.3flash` only when the weekend allowance is selected; it maps to the configured `GLM-5.3-Flash` Provider and retains the 272K non-Codex worker cap.
- ZCode runtime accepts only explicit provider kinds and formats: `openai-compatible`/`openai-chat-completions` and `anthropic`/`anthropic-messages`. Provider/model/allowlist/preflight failures stop the route; no silent fallback.
- Parent Handoffs remain bounded to changed files, diff summary, verification, risks and next action. Full logs, diffs and screenshots remain local evidence.
- Treat `weekend-5.3flash` as an interactive-only ZCode gifted-card profile: static `anthropic-messages` setup passes, but the headless path must stop before preflight because the card requires interactive runtime headers/CAPTCHA. Do not route it through the bounded headless Worker or silently fall back.

## 2026-09-13 — Gemini Worker 1M context override

- The user explicitly overrides the previous non-Codex 272K Worker cap. Keep the Astra main-controller policy independent, but allow the configured Gemini Flash/Pro Worker to use up to 1,000,000 context tokens when the provider advertises that capacity.
- Preserve the 32,768 output allowance and 16,384 safety reserve, yielding a 950,848-token per-request input budget. Derive Worker waterlines from that budget at 80%/95%/100% instead of retaining the old 272K absolute thresholds.
- The repository config, installed runtime, handoff schema, installer defaults and operator docs must agree on 1,000,000. Provider/model preflight remains authoritative; no model/provider fallback is introduced.

## 2026-09-13 — Astra main-controller effective context 272K

- The user explicitly chooses a 272,000-token effective context window for the Astra Codex client, while keeping the Gemini Flash/Pro Worker at 1,000,000.
- Set `C:\Users\Lynch\.codex\config.toml:model_context_window` to `272000`; preserve `model_max_output_tokens=128000`, model selection and reasoning settings. This is a local client limit; it does not change Astra's provider-side native context capability.
- New Codex sessions must be used to observe the updated UI context total. The existing 150K/180K/200K orchestration watermarks remain inside this client window and are not replaced by the config edit.

## 2026-09-13 — 交付物同步聚合模式与映射模板（用户确认）

- 按车型模糊搜索默认**聚合全部匹配记录**（F610S 会命中低规出口/右舵/出口巴西等多个变体，
  全部计入同一交付物的完成度），不再要求唯一稳定键；单记录匹配保留为聚合的特例。
- 字段回写规则（用户确认的映射模板 + 聚合规则）：
  - EWO 流程：负责人←「责任工程师名称」；计划完成日期←「要求完成时间」；
    风险备注←「当前阶段未签署的角色&人员」。
  - SOR 定点流程：负责人←「申请人」；计划完成日期**取消自动更新**（报表无对应列，保持手工）；
    风险备注←「最新完成节点」+「审批状态」组合。
  - 数模设计审核流程报表：负责人←「申请人」；计划完成日期**取消自动更新**；风险备注←「待审批人员」。
  - 聚合多条记录时：负责人/计划完成日期**不自动写**（多记录写单值必然出错）；
    风险备注聚合写入（逐条"标识：卡点信息"，未完成优先、超长截断）。
    同步从不写 status/progress（既有口径不变）。
- 映射模板按"来源/报表版本"显式维护并需业务确认；来源字段名以真实证据抓取的
  字段报告为准（mapping ⊆ 最新报告校验兜底），TDC 行键为英文字段名（如
  incident/currentApprover），部分列名需生产证据确认。
- NCR **纳入同步范围**：排在聚合引擎之后接入（新增交付物行 + Aras 连接器 NCR
  报表支持 + 能力注册表契约 + NCR 列映射确认）。接入前维持归档留存 + 外部同步行展示。
- 交互形态（design-previews/sync-quick-config-demo.html 已确认方向）：
  车型关键词搜索 → 聚合记录预览 → 确认启用；服务端凭据抓取证据（复用统一域账号
  账密）；专家表单折叠为逃生门。TDC password 模式要求 HTTPS（生产地址待确认）；
  browser 模式无 Cookie 时已自动复用统一域会话（app.py _shared_domain_session）。
- 前置未决：单记录 vs 聚合的业务语义已由本决策定为**聚合**；若后续需要
  "单条流程精确定位"，专家表单的匹配键仍可收窄到单条。

## 2026-09-15 EWO v2持久兼容边界

EWO新版合同使用字符串contractVersion=2和显式single_record/record_set；旧规则不自动迁移。内部sourceItemId只固定当前记录版本，不能跟随同号新修订。集合负责人/计划日期永远手工。迁移先停用保存，新签名两次取证后启用；旧HTTP客户端缺版本确认拒绝修改，并在事务内比较配置修订号。数据库schema14同时阻止旧EXE打开新版库，回退必须恢复旧库备份。

官方导出为独立只读增强，不进入自动字段映射。账号+来源+筛选签名控制恢复；unknown生成结果禁止重发；基础与增强分别记时间；空号不按位置猜测关联。用户可以在prepare后查看真实基础内部ID，prepare无生成副作用。

## 2026-09-16 交付物控制台首期范围（用户授权实施）

- 已配置外部目标、集合或 EWO v2 映射时，整项禁止新的手工保存；默认 automatic 但无目标仍可编辑，异常配置拒绝。人工字段归属只约束同步写入，不绕过整项编辑限制。此规则覆盖旧文档的映射后人工覆盖入口。
- PAA/NCR 首期使用两张快照参考进度卡；2026-09-13 的正式 NCR 交付物接入为后续规划，本期不登记、不计入节点分母；NCR 明细不重复统计。
- 无节点隶属规则时隐藏交付物/风险占位，保留节点时间与主计划维护，不推断隶属关系。官方 EWO 增强仍只读。
- 本次仅后端自动测试；UI 由用户按 docs/DELIVERABLE_CONSOLE_UI_TODO_20260916.md 手工验收，工程审计完成不代表 UI 已验收。

## 2026-09-25 Expert Advisor 自主路由阈值

DSH 与 ZCode 的交互主代理可在用户未指定场景时自行决定是否咨询 Codex：先本地取证，仅当高影响决策有真实方案取舍，或高影响故障两轮聚焦排查后证据仍冲突时触发；用户明确要求第二意见也触发。普通实现、测试、文档和已定案问题跳过。每个决策最多咨询一次，重要新证据出现才可重新评估；顾问只提供意见，主代理保留最终裁决和验证责任，worker 不得调用。统一入口继续执行脱敏、隔离、额度和失败即停止的现有门禁。
## 2026-09-25 Expert Advisor 顾问模型与自主触发（取代同日旧高影响双方案阈值）

DSH DeepSeek Harness + v4.1 Flash 主代理和 ZCode Gemini 3.8 Flash 交互主代理，在非琐碎的架构设计与实施方案定案前自主寻求 Codex 第二意见，不要求用户点名或先有两个候选方案；普通执行和已定案事项跳过。选档：sol-high 为一般方案，sol-xhigh 为复杂多模块公共契约/并发/回滚，astra-medium 为边界较清楚的难回退安全、静默丢数、破坏性迁移决策，astra-high 为同类决策且有证据冲突或多处耦合。Codex 只提供意见，主代理独立裁决和负责实施；worker 不得调用。

四档经受控只读官方 CLI 的固定白名单传递，所有档位共用 provider 账本、额度、隔离与失败即停守卫。新增滚动 5 小时 2 次、7 日 8 次，Astra 另限日 1/7 日 2；从 2026-09-25 16:22 +08:00 前向生效，旧启动仍计入原自然日和每任务额度。旧受控只读模式的请求前零工具不可达缺口仍在，用户此前已接受该剩余风险。

## 2026-09-25 Expert Advisor 本地额度重置与验证

用户明确允许重置本机 Expert Advisor 配额。采用策略中的 local_quota_reset_at 前向计数，而非删除或改写账本；重置前的启动和结果继续留存，重置后的所有 Sol/Astra 档位仍共享原本地上限。此操作不触碰 ChatGPT Plus 的服务端用量或信用额度。用户授权后，DSH sol-high 与 ZCode astra-medium 各一次纯合成 live 已通过；验证后再次设置本地计数起点，为真实项目保留额度。项目中的自动路由规则与角色责任不变。

## 2026-09-25 Expert Advisor 共享 7 日额度改为 30（取代先前 8 次）

用户明确要求把前一轮讨论的本地滚动 7 日上限直接设为 30 次。codex-readonly 的 Sol/high、Sol/xhigh、Astra/medium、Astra/high 四档继续共用一个 provider 账本，weekly_cap=30。其他护栏保持：滚动 5 小时 2 次、自然日 10 次、每任务 2 次；Astra 另限自然日 1 次、滚动 7 日 2 次。此变更不重置 ChatGPT Plus 服务端额度或历史账本，也不自动扩大顾问触发场景。

## 2026-10-02 恢复策略：移植而非合并，行为测试取代源码文本测试

- 决定：旧业务分支遗漏行为**按条目移植**到插件架构（后端取参考顶端文件、前端按插件重写），不整条 merge/cherry-pick，
  不恢复 `web/static/app.js` 与旧全局样式；旧 `app.js` 源码文本断言一律不恢复，业务断言迁为 API / Node 纯逻辑 / 真浏览器行为测试。
- 决定：映射取证请求通道集中在 `deliverable/discovery.js`（向导与高级设置共用），可变 `discoveryLimits` 供测试压缩时限；
  终态文案用按交付物限定的待显示槽（面板卸载后写、重新挂载时取走）。
- 决定：候选预览与执行共用同一报表类型（预览必须逐字节等于执行写入）；NCR 科室范围只是绑定上的声明（`sectionScope`），不是查询键，
  不发送 `seccode`；取消端点不要求 `base_url`。
- 决定：不保留“表单明细用户列偏好”概念（现有表单明细表无该存储；系统查询网格的列偏好键不变）。


## 2026-10-28 v2 增量更新内核放在运行时层（vse_boot）

- 决定：负责校验/安装/试用/回滚的 `vse_boot/` 只依赖标准库与 `cryptography`，不 import 任何 app 代码，随运行时（L1）发布，不随 app 包更新——坏的 app 包不能弄坏更新链路。
- 决定：监督进程 + app 子进程；试用版健康检查（`/api/version`、`/api/host/manifest` 均 200）失败或进程崩溃即回滚；**每次试用前都做数据库快照**（不依赖发布者声明迁移），回滚时恢复；Windows Job Object 保证结束启动器时 app 子进程同时退出。
- 决定：app 包一律全量（实测约 1 MB），包内 `requires.runtime` 用 `TARGET_RUNTIME_TAG`（cp312），`VSE-Launcher.spec` 断言构建 Python 与之相同。
- 决定：冻结启动器默认安装根为 `%LOCALAPPDATA%\VSE-Toolbox`；只有 exe 旁有 `portable.flag` 或已有 `state/boot.json` 才用 exe 所在目录（避免在「下载」里落数据）。app 子进程以源码方式运行（清除 `sys.frozen`），数据根由 `VSE_DATA_ROOT` 指定。
- 证据：`tests/test_vse_boot_*.py` 等 36 项单测；`tools/e2e_v2_test_install.py` 对真实 exe 14/14（首次安装、单实例、更新、坏包回滚、无孤儿进程、手动回滚、篡改包拒绝）。插件级更新仍走 `host/updates.py`（format 1）。

## 2026-10-28 多项目 = 每个项目一个数据文件夹（不改表结构）

- **决定**：v2 多项目不给表加项目维度，而是由启动器（`vse_boot/projects.py`）按当前项目选定
  `VSE_DATA_ROOT`，切换项目 = 保存选择 + 重启 app 子进程。
- **原因**：项目阶段 `VPI-T2` 与交付物 `VPI-T2-D1..D8` 在约 130 处源码和 1300+ 处测试里是字面量，
  且契约注册表按交付物 id 键控；改主键的爆炸半径与回归风险远大于收益。数据文件夹方案复用已验证的重启/快照/回滚链路，
  公司账号在 Windows 凭据管理器里天然共享。
- **代价**：只有当前项目在后台自动同步（切换进来时补跑）；各项目的签署日报等设置各存一份。
- **取消交付物**：用 `PROJECT_STATUS_RETIRED_DELIVERABLES` + 载荷 `retired` 隐藏，不做破坏性删除。

## 2026-11-16 签署日报手工导入改为计算日变化（推翻「零写库、不算日变化」）

- **决定**：页面的本地报表导入与此前的手工导入互相比较，写入插件自有的 `manual_baseline_*` 两张表；
  TDC 共享快照、配置、长周期结论仍然不读不写。基线优先级「本次指定 > 固定 > 自动」，指定/固定的基线不可用时
  不显示日变化并说明原因，不回退自动。
- **原因**：用户明确要求本地导入也给出每日进展（签署率增减、每单待签人数减少、签完单数变化），并要求可约定某份文件为基线。
- **代价**：两侧日期都是用户确认、未经系统核验，来源声明里写明；基线按全量对待，前后两天的导出筛选条件必须一致，
  否则少导出的单显示为「消失」。离线 CLI 保持旧契约。

## 2026-11-17 签署日报 Excel 代读去掉部署授权文件这层门槛

- **决定**：`plugins/sign_daily/excel_proxy.py` 不再读 `deploy_flags.json`；代读只由页面开关
  `excelProxyEnabled`（默认关）加「本机有 Excel 组件」决定。状态枚举去掉 `not_authorized`。
- **原因**：项目所有者明确要求（软件自用，新安装目录没有授权文件导致开关点不开、加密报表读不了）。
- **代价**：原设计把代读与 IT 授权记录绑定（DLP 视角是借受信进程输出内容），这层绑定不再由程序强制，
  是否符合公司规定由使用者自行负责。代读本身的约束不变：只读扫描目录里的文件、不解密、不产生明文文件。

