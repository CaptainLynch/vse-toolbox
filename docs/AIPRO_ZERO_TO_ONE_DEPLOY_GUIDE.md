# VSE-Toolbox × IDC AI Pro — 从零开始生产部署与验收操作指引（r7 真实表单直测版）

> **适用版本**：`vse-sign-daily` v0.2.0、`vse-project-deliverables` v0.2.0、`vse-sign-daily-digest` v0.1.0（`r7` 在 `r6` 基础上补齐 6 项真实生产表单核心修复与 5 项运行时/双包门禁加固：桌面单数结论表 `p_sign_daily_long_cycle_conclusion` 只读复用、256 码点项目全称含 `/,[]`、真实业务单号/10 位零件号/日期目录零误遮蔽、`inspect` 摘要绑定只读分页、全量 MD 待签清单与基线未覆盖显式告警、WorkPackage `fullOwnerGroups` 与 BOM 兼容、核验器路径与对账口径统一及全量脱敏扫描）。
> **数据分级与外发边界（P0 必读）**：
> - **内部生产部署包（`vse-aipro-deploy-*-r7.zip`）**：`samples/` 仅含 `DEMO` 纯合成演示样本，内核 `vse_core` **零网络、零公司凭据、零 DPAPI、不写本机数据库**；但内核 `seeds/` 内嵌了公司内部 **784 人责任工程师花名册与规则种子**（离线科室归属计算必需），因此**仅限公司内部授权终端安装，严禁直接外发给外部或未授权第三方**。
> - **产品侧脱敏联调包（`vse-aipro-partner-sanitized-*-r7.zip`）**：由 `python tools/build_aipro_pkgs.py --sanitized --deploy-zip ...` 从独立空暂存目录按白名单组装，彻底替换花名册与契约车型示例并经全量花名册/UTF-16/文档/XLSX-XML 泄漏阻断校验，**仅用于跨团队/产品侧 WorkPackage 与宿主联调，不可用于生产科室归属统计**。

---

## 一、部署包清单

| 路径 | 用途 |
| --- | --- |
| `00_从零开始部署与验收操作指引.md` | 本文档：从清理旧版、全新部署、冷启动验证到 iBOM 连接器前置取证的完整步骤 |
| `01_完整生产验收规范.md` | 完整分项验收基线说明（C1-1 ～ C1-6 详细判据） |
| `run_prod_smoke.ps1` | 一键只读冒烟验收脚本（自动校验受管 Node/Python、9 件产物明文性、SHA-256、TEMP 零残留、工作包自检） |
| `verify_ibom_connector_xlsx.mjs` | **新增**：iBOM 连接器导出 `.xlsx` 只读脱敏核验工具（完整性、表头、来源及去重单数） |
| `skills/vse-sign-daily/` | Skill 发行包：3D 单签署日报（v0.2.0，可直接安装到 AI-pro） |
| `skills/vse-project-deliverables/` | Skill 发行包：项目概览、六大交付物与 TIR 简表定位（v0.2.0，可直接安装到 AI-pro） |
| `workpackages/vse-sign-daily-digest/` | 3 阶段工作包样板（v0.1.0，含 `validate.mjs` + `selftest.mjs`） |
| `samples/` | 合成 47 列 UTF-16 `.txt`、明文 `.xlsx`（含 TDC 与 iBOM 变体）与阶段② AI 催办口径样本（`DEMO-A`） |
| `schemas/agent_cli_aipro_v1.schema.json` | 内嵌入口完整 JSON 响应 Schema |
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

**通过标准**：控制台总结显示 `全部自动检查项通过（0 失败）✓`，且 `daily-demo/` 下 9 件产物全部为明文（`dlpContainer=False`）、`TEMP` 零残留、`vse_toolbox.db` 前后 SHA-256 零变化。

---

### Step 2：全新安装 2 个 Skill 到 IDC AI Pro 并做冷启动验收

1. **安装两个技能包**：
   - 将解压目录下的 `skills\vse-sign-daily` 与 `skills\vse-project-deliverables` 两个文件夹完整导入/复制到 IDC AI Pro「我的技能」（安装器仅会更新 `SKILL.md` 展示元数据，其余 57 个内核与脚本文件应逐字节一致）；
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

- 离线自检已在 Step 1 跑通（`workpackages\vse-sign-daily-digest\`）。
- 将 `workpackages\vse-sign-daily-digest\` 交付 AI-pro 产品侧或导入个人工作包测试区，核对三点：
  1. 宿主是否接受 `workpackage.json` 并按 ①→②→③ 调度；
  2. 宿主在阶段③请求顶层是否传入 `runId`，并在 `priorArtifacts` 中传入 `role=sign_report`、`stageId=extract-sign` 与文件 `sha256`；
  3. 阶段②（Agent）失败时宿主是中止工作流还是继续调度阶段③。

---

### Step 4　受保护输入

输入包含保护容器时，签署日报返回退出码 13 和 `protected_workbook`。使用策略允许直接读取的导出文件继续。

## 三、从 iBOM / TDC 真实生产表单生成日报（Step 5 — 含 r7 分页预检、连续两天基线与完整催办闭环）

r7 内置 iBOM 官方 47 列适配、多行签署冲突阻断、基线同等门禁、256 码点项目全称（支持 `/`、`,`、`[]` 等）、真实业务单号/10 位零件号零误遮蔽、大集合摘要绑定分页预检（`--review-offset` + `--review-digest`）、全量责任人 Markdown 催办清单及基线未覆盖显式告警。将已授权连接器 `downloadArtifact` 落盘到受管本地普通目录的实际相对路径作为输入，保留「序号」表头：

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

## 四、现场部署验收回填表

| 编号 | 步骤 / 检查项 | 结果（Pass / Skip / Fail） | 备注（含首次冷调用是否 1 次过 / 错误码） |
| --- | --- | --- | --- |
| Step 0 | 解压校验 + 清理全部旧版 VSE 重复技能 | | |
| Step 1 | `run_prod_smoke.ps1`（基础 12 项 + 可选 `-TestLocalDb`） | | |
| Step 2 | 全新安装 2 个 Skill + 冷启动 4 条对话验收 + JSONL 脱敏 | | |
| Step 3 | WorkPackage 样板宿主联调（如具备上架通道） | | |
| Step 4 | 可选 `C1-4b` 受保护输入阻断 | | |
| Step 5 | iBOM 连接器二进制落盘 + `verify_ibom_connector_xlsx.mjs` 输出 | | |

**回传材料建议（仅脱敏文本，勿含真实业务表）**：
1. 上表勾选结果；
2. Step 1 的 `smoke-report.txt` 关键结论；
3. Step 2 冷启动首次调用记录；
4. Step 5 `verify_ibom_connector_xlsx.mjs` 的脱敏控制台输出。
