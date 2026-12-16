# VSE-Toolbox × IDC AI Pro — 从零开始生产部署与验收操作指引（r8.1 双源、离线手操与工作包宿主对齐）

> r8.1 适用于 `vse-sign-daily` v0.2.0、`vse-project-deliverables` v0.2.0 和 `vse-sign-daily-digest` v0.2.0。支持 TDC 与 iBOM 双源对比、外置配置、离线零额度手操（精确 8 件含 3 张高清 PNG），以及工作包宿主 `outputs[role]` / `metrics` / `deliverables` 根目录路径对齐。
> **数据分级与外发边界（P0 必读）**：
> - **内部生产部署包（`vse-aipro-deploy-*-r8.1.zip`）**含生产科室归属所需的 784 行内部花名册和规则种子，仅限公司内部授权终端。
> - **产品侧脱敏联调包（`vse-aipro-partner-sanitized-*-r8.1.zip`）**采用合成花名册与车型示例，供产品侧 WorkPackage 与宿主联调。构建时检查全部花名册记录、样本、工作簿 XML 和 UTF-8、UTF-16、GBK 文本。
> - 两包的 `samples/` 都是纯合成演示数据。外置配置、项目历史决策、备份和人工确认件须留在各自的本地授权目录。

---

## 一、部署包清单

| 路径 | 用途 |
| --- | --- |
| `00_从零开始部署与验收操作指引.md` | 本文档：从清理旧版、全新部署、冷启动验证到 iBOM 连接器前置取证的完整步骤 |
| `01_完整生产验收规范.md` | 完整分项验收基线说明（C1-1 ～ C1-6 详细判据） |
| `run_prod_smoke.ps1` | 一键冒烟，校验受管运行时、双源、外置配置、8 件手操产物、旧版 9 件产物、临时目录及工作包 |
| `verify_ibom_connector_xlsx.mjs` | 只读核验 iBOM 或 TDC 明文导出的 47 列表头、去重单数和可选上游对账 |
| `手操出日报.bat`、`vse_local.mjs` | 部署根目录的交互菜单与本地命令，复用签署日报 Skill 的内核 |
| `skills/vse-sign-daily/` | Skill 发行包：3D 单签署日报（v0.2.0，可直接安装到 AI-pro） |
| `skills/vse-project-deliverables/` | Skill 发行包：项目概览、六大交付物与 TIR 简表定位（v0.2.0，可直接安装到 AI-pro） |
| `workpackages/vse-sign-daily-digest/` | 3 阶段工作包（v0.2.0，已对齐宿主 `outputs[role]` / `metrics` / 根目录 `deliverables` 契约，含 `validate.mjs` + `selftest.mjs`） |
| `samples/` | 合成 47 列 TXT/XLSX、`demo_sign_report_ibom_realistic_d{1,2}.xlsx`、`demo_sign_report_tdc_realistic_d{1,2}.xlsx` 与 AI 催办示例 |
| `schemas/agent_cli_aipro_v1.schema.json`、`schemas/agent_cli_aipro_v2.schema.json` | 既有内嵌响应契约与 r8 离线双源、外置配置契约 |
| `SHA256SUMS.txt` | 包内所有文件的逐字节 SHA-256 校验清单 |

---

## 二、从零开始全新部署步骤（Step 0 ～ Step 4）

### Step 0：解压校验与清理旧版重复技能（强烈建议先做）

1. **完整解压（普通本地目录，避开云盘与网盘）**：
   - 将本压缩包完整解压到全新独立的**本地普通目录**（例如 `D:\vse-aipro-deploy-20261202\`）；
   - **禁止**解压到 `skills/`、`.agents/`、`.codex/`、`VSE-Toolbox` 安装/数据目录内部，以及 OneDrive/云盘同步目录、Windows 符号链接/联接点或映射网络盘（受安全路径策略保护，重解析点与网盘会被 `exit 21 / unsafe_path` 拒绝）。
2. **清理旧版重复技能（避免 AI-pro 路由到旧版 — 重要实测提示）**：
   - **实测坑点**：IDC AI Pro 工作台的「保存技能」**不会**覆盖同名技能，而是会新建一个随机 ID 目录（如 `skill-df54cd40…`，界面显示名仍为「3D单签署日报」「项目概览与六类交付物」）。
   - 若本机「我的技能」中已装过旧版 `vse-sign-daily` / `vse-deliverables` / `vse-project-deliverables`，必须先完整备份旧目录，再彻底删除全部旧目录；装完新版后按技能名称、版本号及实际 `vse_run.mjs` 路径确认仅保留这 **2 个** v0.2.0 技能、无重复条目。

---

### Step 1：安装前本机一键只读冒烟预检（覆盖 C1-1 / C1-2 / C1-4a / C1-5a / C1-6 / 可选 C1-3）

打开 PowerShell，进入解压根目录执行：

```powershell
Set-Location D:\vse-aipro-deploy-20261201
powershell -ExecutionPolicy Bypass -File .\run_prod_smoke.ps1
```

> - 若 IDC AI Pro 不在默认 `D:\IDC AI PRO`，追加 `-NodeExe "实际路径\node.exe"`（生产验收默认拒绝静默回退到系统 PATH `node`）；
> - 若本机已安装 `VSE-Toolbox` 且有历史归档库，追加 `-TestLocalDb`（非默认安装目录加 `-VseDataRoot "D:\VSE-Toolbox"`，v2 多项目可加 `-WorkspaceProject "main"`）一并核验数据库只读 SHA-256 零修改：
>   ```powershell
>   powershell -ExecutionPolicy Bypass -File .\run_prod_smoke.ps1 -TestLocalDb
>   ```

控制台应显示「必测检查项统计：PASS=19, FAIL=0」。验收报告与产物写入解压目录旁的 `<解压目录名>.prod-smoke-out\run-<id>\`，其父目录需可写。检查 `ws/daily-demo/` 的 9 件产物和 `r8-local-out/` 的 8 件手操产物均为明文，子进程 `TEMP` 为空。选跑 `-TestLocalDb` 时另核对数据库 SHA-256。

---

### Step 2：全新安装 2 个 Skill 到 IDC AI Pro 并做冷启动验收

1. **安装两个技能包**：
   - 将解压目录下的 `skills\vse-sign-daily` 与 `skills\vse-project-deliverables` 完整导入 IDC AI Pro「我的技能」。使用包内清单核对内核与脚本文件。
   - 刷新或重启 AI-pro 技能列表，确认仅有这 **2 个** v0.2.0 技能，无重复条目。
2. **冷启动首次调用观察（重要：请勿提前手工预热）**：
   - 装完后立即在 AI-pro 新对话依次执行以下 **4 条验收提示词**，重点观察首次调用表现：
     - **提示词 ①（冷启动纯 JSON 查询）**：
       > 请用 `vse-sign-daily` 技能执行一次 `capabilities` 并查 `DEMO-A` 在 `2026-11-24` 的 `--fixture` 纯 JSON 结果（不产出文件）。请如实记录调用次数、退出码、`status` 与 `error.code`。
     - **提示词 ②（全套 9 件产物 + 图卡预览）**：
       > 请用 `vse-sign-daily` 技能跑一次 `DEMO-A` 在 `2026-11-24` 的 `--fixture` 完整演示，生成三张图卡、EML 草稿、汇总 MD 和弹窗提醒，并用交付卡片把三张 PNG 图展示给我看。
     - **提示词 ③（本机六类交付物 + TIR 只读查询）**：
       > 请用 `vse-project-deliverables` 技能列出本机 VSE 的项目阶段主计划、六类交付物快照状态，以及最近一次已归档的 TIR 简表状态。
     - **提示词 ④（边界错误不重试）**：
       > 请用 `vse-sign-daily` 技能查一下不存在的车型 `NO-SUCH-MODEL` 在 `2026-11-24` 的 `--fixture` 数据。
3. **冷启动预期行为（r4 加固项核对）**：
   - 理想情况首次即 `exit 0`；若安装瞬间受终端杀软/DLP 扫描锁触发了 `exit 70`：
     - **节点内防锁退避**：对成品目录 `renameSync` 瞬态锁自动退避重试（50/150/300ms，上限 1 秒）无感自愈；
     - **技能层中文提示与分流**：`managed_python_missing` / `vse_core_missing` / `chart_cid_mismatch` 立即停并报中文原因；`publish_failed` / `python_exec_failed` / `empty_pyout` / `unexpected_error` 在刚安装/首次调用且确认原 `--out-dir` 未占用时允许原参数重调 1 次（若第 2 次成功请如实记为“首次失败后恢复”）。
   - 三张 PNG 图卡中文清晰无重叠无裂图；提示词 ④ 命中 `fixture_project` 立即停止不重试；会话 JSONL 日志无 Cookie/令牌/密码/Python 堆栈。

---

### Step 3：WorkPackage 样板交付与宿主联调（C1-5c，具备上架通道时执行）

- 离线自检已在 Step 1 跑通（`workpackages\vse-sign-daily-digest\`，v0.2.0）。
- 将 `workpackages\vse-sign-daily-digest\` 交付 AI-pro 产品侧或放入 `~/.idc-ai/agent/workpackages-dev/`，实机核对四点：
  1. 宿主是否接受 `workpackage.json`（含首阶段显式 `inputs` 与 `candidateDir` 根目录 `deliverables[].path`）并按 ①→②→③ 调度，且最终能按角色打开全部 7 项交付物（含阶段①的 3 张 SVG）；
  2. 宿主在阶段①/③是否正确消费脚本写入的 `result.outputs[role]`（绝对路径）、`result.artifacts` 与 `result.metrics`；
  3. 宿主在阶段③请求顶层是否传入 `runId`，并在 `priorArtifacts` 中传入 `role=sign_report`、`stageId=extract-sign` 与文件 `sha256`（绝对路径或位于已核实 `candidateDir` 内的安全相对路径均支持，禁止目录扫描兜底）；
  4. 阶段②（Agent）失败时宿主是中止工作流还是继续调度阶段③。
- 注：含 3 张高清中文 PNG 的 8 件成品由 Skill 与根目录零额度手操入口（`手操出日报.bat`）交付；`vse-sign-daily-digest` 当前声明的是 7 件交付物（图表为 SVG）。在 `C1-5c` 真机通过前，以 Skill 与零额度本地手操为主力交付入口。

---

### Step 4　受保护输入

输入包含保护容器时，签署日报返回退出码 13 和 `protected_workbook`。使用策略允许直接读取的导出文件继续。

## 三、真实导出与日报签收（Step 5）

在公司授权终端分别使用 iBOM 与 TDC 连接器导出同一业务日的 47 列明文文件，获取可选的上游去重总数。保留原始表头，iBOM 的首列为「序号」，TDC 为「实例号」。将 `downloadArtifact` 返回的实际工作区相对路径传给 Skill。下面的单源示例也适用于原有流程。

```powershell
$NodeExe = if ($env:IDC_AI_MANAGED_NODE) { $env:IDC_AI_MANAGED_NODE } else { 'D:\IDC AI PRO\resources\bin\node.exe' }
$runner = (Resolve-Path .\skills\vse-sign-daily\scripts\vse_run.mjs).Path
Set-Location -LiteralPath $AgentWorkspace

# 1) 只读预检：列出表内精确项目名与单数（可用 --project-filter 按关键字筛选，但不自动代选）
& $NodeExe $runner sign-daily inspect --business-date 2026-12-02 `
  --input-file artifacts/ibom-export.xlsx --project-filter DEMO

# 2) 选中用户确认后的完整项目名，查询待人工复核的长周期件清单（可选加 --data-root 只读复用桌面 VSE 既有结论）
#    若候选过多返回 13 / output_budget_exceeded，追加 --review-offset 0 分页拉取，后续页带 --review-digest <reviewDigest>
& $NodeExe $runner sign-daily inspect --business-date 2026-12-02 `
  --input-file artifacts/ibom-export.xlsx --project "<表内「项目/车型」列完整原值>"

# 3) 若 readyToShow=true 直接出日报；若 reviewItems 非空，由用户逐项确认纳入/排除并保存确认 JSON 后带 --conclusions-file 出日报
& $NodeExe $runner sign-daily show --project "<表内「项目/车型」列完整原值>" --business-date 2026-12-02 `
  --input-file artifacts/ibom-export.xlsx --conclusions-file review-confirmed.json `
  --charts --summary-md --remind --out-dir daily-20261202-01
```

> **三项 fail-closed 门禁说明**：① `--project` 须与报表「项目/车型」列**全文精确一致**（支持 256 码点含 `/`、`,`、`[]`，仅填简码返回 `exit 11 / scope_absent`）；② 未经确认的候选长周期件（含参与对比的基线文件）一律返回 `exit 13 / blocked / long_cycle_review`，确认文件缺项、多出项、重复项、换文件/换基线/换规则或缺失宿主回执（若配置 `IDC_AI_HUMAN_RECEIPT_KEY`）一律返回 `exit 13 / blocked / conclusions_unverified`；③ 同单多行 iBOM 签署状态冲突或数字状态码（含基线）一律阻断导出。

成功返回的 `data.provenance.sourceCounts` 给出进入统计范围的去重单数（单源导入结果仅统计本次文件内的单据，不代表历史 TDC 侧无在途单）。iBOM 以角色列和加签人次计算签署指标，`3D单签署进展汇总.md` 始终展示**全部待签责任人与明细**（不受 JSON `--limit` 截断）并在顶部标注数据来源；若指定 `--baseline-file` 未覆盖当前项目，MD 与 `remind.txt` 均会显式提示「指定基线未覆盖本项目，本次仅展示当日数据。」。输出目录含三张 SVG、三张 PNG、汇总 Markdown 和提醒文本（离线导入不产出 `report.eml`）。需要连续两天日变化时，同一命令追加 `--baseline-file artifacts/previous.xlsx --baseline-date 2026-12-01`。

可选核验：`& $NodeExe .\verify_ibom_connector_xlsx.mjs --file <获准直接读取的本地明文文件路径> --smart-query-total <上游总单数> --json`（复用受管本地路径策略，严格校验 `sourceVariant == "ibom"` 且去重单号数 > 0，仅在对账一致时输出 `reconciledWithUpstream: true`）。

也可在 `run_prod_smoke.ps1` 中直接附加 `-TestRealIbomXlsx "<获准本地明文文件路径>"`（可选配 `-RealProject`、`-RealUpstreamTotal`）对真实生产表单做只读冒烟核验（只输出脱敏计数与门禁状态，不落盘业务明细）。

将两份真实导出交给现场冒烟时，同时传入 `-TestRealIbomXlsx <路径> -TestRealTdcXlsx <路径> -BusinessDate <业务日>`。可附 `-RealUpstreamTotal <iBOM去重总数> -RealTdcUpstreamTotal <TDC去重总数>`。TDC 的 `C1-4d` 先核验表头、数字状态码与传入的上游总数，再执行 v2 只读预检。记录仅含脱敏计数与门禁状态。

### 无桌面端零额度手操

1. 双击部署包根的 `手操出日报.bat`，选择「生成日报」。录入 iBOM 和 TDC 的当日明文路径，按提示核对两个来源的完整项目名。若比较两天，提供两份同日基线与更早的基线日期。
2. 选择独立的本地配置目录与一个新的成品目录，两者均在解压目录之外。可在「维护花名册与长周期规则/词表」中初始化配置，新增、撤销覆盖或恢复。先预览再确认提交，配置、历史决策与备份保存在本地授权目录。历史决定只用于预填，遇到长周期候选仍需逐项确认。
3. 验收 3 个 SVG、3 个 PNG、`3D单签署进展汇总.md` 和 `remind.txt`。双源报告应披露两种来源与基线进展，使用覆盖时应披露配置来源。

通过 Skill 运行双源时，在预检和出件命令上都加 `--response-schema 2.0 --tdc-input-file <TDC当日相对路径> --tdc-project <TDC完整项目名>`，并保留原 iBOM 参数。对比时同时指定两个基线文件和同一个 `--baseline-date`。指定 `--config-dir <本地配置目录>` 时，Skill 只读加载配置。双源冲突、状态码未映射或人工复核未完成时须先解决对应门禁。

### 与上游导表工作包（`digital-model-review-export`）及连接器的交接规范

1. **只交接 Stage 1（`batch-export`）原始 47 列文件**：使用已配置的 TDC / iBOM 导出连接器能力（`*.export_digital_model_design_review` 与 `*.export_part_digital_model_change_report`，或上游 `digital-model-review-export` 工作包的 Stage 1）导出的原始 `tdc-dataModelDesign-*.xlsx` 与 `ibom-dataModelChange-*.xlsx` 交给本包。双源时主槽放 iBOM、TDC 放 `tdc` 专槽并显式填写业务日；连续对比须配齐同一基线日的两源原件。
2. **严禁传入 Stage 2 的 48 列 `数模审批单汇总表.xlsx`（或其手删列版本）**：汇总表已将首列统一改为「实例号」并按三元组做有损去重，既会被 47 列契约拒绝（`21 / invalid_table`，核验器与手操工具将定向提示回选 `batch-export` 原件），即便手删第 48 列也会导致 iBOM 行被误判为 TDC 且丢失跨源冲突与废弃证据。
3. **逐项目隔离与超时/缺源口径**：每项目、每次运行使用独立目录并记录文件哈希与行数；iBOM 采用 `PROJECT_NAME LIKE` 模糊查询，导出后须在 `inspect` 中复核完整「项目/车型」原值；TDC 强制必填项目且大批量车型可能超过 5 分钟超时——超时或缺源须显式标记，**禁止沿用旧件或冒充双源成功**（仅在显式改为单源时才出单源日报）。
4. **DLP 写盘重开核验与脱敏模板边界**：在透明加密终端上，Python `openpyxl.save()` 成功**不能**证明下游宿主可读；须用受管运行时原位落盘并由实际消费者重开核验表头、行数与哈希，遇保护容器按 `protected_workbook` 停止。若要对外共享连接器配置，必须从字段白名单重建模板，彻底清除录制样例、员工工号、`sessionId` 与 `requestIds` 并扫描最终压缩包。

### 两层发布签收

- **分发包签收**要求内部包和脱敏包分别空目录解压，双向核对 `SHA256SUMS.txt`，合成冒烟 19 项全通过。真实表单项可记 `SKIP`。
- **生产可用签收**要求公司授权终端完成真实 iBOM 与 TDC 只读核验（`C1-4c`、`C1-4d`），再用真实双源和双基线验证报告来源、冲突门禁、人工复核与 8 件明文成品。记录终端和运行时版本及脱敏结果。

## 四、现场部署验收回填表

| 编号 | 步骤 / 检查项 | 结果（Pass / Skip / Fail） | 备注（含首次冷调用是否 1 次过 / 错误码） |
| --- | --- | --- | --- |
| Step 0 | 解压校验 + 清理全部旧版 VSE 重复技能 | | |
| Step 1 | 双包 `run_prod_smoke.ps1` 19 项必测与 SHA-256 | | |
| Step 2 | 全新安装 2 个 Skill + 冷启动 4 条对话验收 + JSONL 脱敏 | | |
| Step 3 | WorkPackage 样板宿主联调（如具备上架通道） | | |
| Step 4 | 可选 `C1-4b` 受保护输入阻断 | | |
| Step 5 | 真实 iBOM / TDC 核验与双源手操签收 | | |

**回传材料建议（仅脱敏文本，勿含真实业务表）**：
1. 上表勾选结果；
2. Step 1 的 `smoke-report.txt` 关键结论；
3. Step 2 冷启动首次调用记录；
4. Step 5 `verify_ibom_connector_xlsx.mjs` 的脱敏控制台输出。
