# VSE-Toolbox 嵌入 IDC AI Pro — 生产环境（C1）验收测试方案与操作指引

> **适用版本**：`vse-sign-daily` v0.2.0、`vse-project-deliverables` v0.2.0、`vse-sign-daily-digest` v0.1.0（`r7` 生产表单直测版，已按 `gpt-6.2-astra` 架构规格完成 W1–W4 全部整改与双包脱敏校验）。
> **安全与数据分级边界**：本规范覆盖两类独立组装的分发包——**内部生产包**（`samples/` 仅含 `DEMO` 合成样本，内核含公司内部 784 人花名册种子，**仅限内部授权终端**）与**产品侧脱敏联调包**（`--sanitized` 构建，已替换全部真实花名册与车型示例并经全量名册/UTF-16/文档/XLSX-XML 泄漏阻断校验，用于外部/跨团队宿主联调）。两类包均**不含任何公司凭据、不触碰 iBOM/Aras/TDC/帆软登录接口、不写本机 VSE 数据库**。

---

## 一、压缩包内容清单

| 路径 | 用途 |
| --- | --- |
| `00_生产环境测试说明与验收清单.md` | 本文档：测试前置、分步操作、通过标准与验收记录表 |
| `run_prod_smoke.ps1` | 一键只读冒烟验收脚本（自动核对受管运行时、DLP 密文头嗅探、SHA-256、临时文件零残留与工作包自检） |
| `skills/vse-sign-daily/` | Skill 发行包：3D 单签署日报（可直接安装到 AI-pro 技能目录） |
| `skills/vse-project-deliverables/` | Skill 发行包：项目概览、六大交付物与 TIR 简表定位 |
| `workpackages/vse-sign-daily-digest/` | 3 阶段工作包样板（`validate.mjs` + `selftest.mjs`） |
| `samples/demo_sign_report_utf16.txt` | 合成 47 列 Unicode UTF-16 TAB 报表样本（`DEMO-A`） |
| `samples/demo_sign_report_plain.xlsx` | 合成 47 列明文 `.xlsx` 报表样本（与 `.txt` 同源数据） |
| `samples/nudge_plan.sample.json` | 合成阶段② AI 催办口径样本 |
| `schemas/agent_cli_aipro_v1.schema.json` | AI-pro 内嵌入口完整 JSON 响应 Schema |
| `SHA256SUMS.txt` | 包内所有文件的逐字节 SHA-256 校验清单 |

---

## 二、测试前置条件

1. **解压方式（重要！）**：
   - 解压到独立**本地普通目录**，保留包内结构。
   - **不要**解压到 `skills/`、`.agents/`、`.codex/`、`VSE-Toolbox` 安装/数据目录内部，以及 OneDrive/云盘同步目录、符号链接/联接点或映射网络盘。
2. **确认 IDC AI Pro 环境**：
   - 默认路径：`D:\IDC AI PRO\resources\bin\node.exe`（若安装路径不同，在脚本命令中通过 `-NodeExe` 指定）；
   - 受管 Python 组件目录：`%LOCALAPPDATA%\idc_ai_pro\runtime\components\python-core\`（兼容旧路径 `python\`，以及 `python-graphics`、`python-office-com`）。
3. **可选准备（用于真实业务项 C1-3 / C1-4）**：
   - 本机已安装并同步过数据的 `VSE-Toolbox`（v2 安装版或便携版）；
   - 一份用于阻断测试的合成保护容器样本。

---

## 三、分项测试要求与执行步骤

### Step 1：一键基础冒烟验收（覆盖 C1-1 / C1-2 / C1-5 离线 / C1-6）

打开 PowerShell，进入解压后的目录执行：

```powershell
Set-Location D:\vse-aipro-test
powershell -ExecutionPolicy Bypass -File .\run_prod_smoke.ps1
```

> 如 IDC AI Pro 不在 `D:\IDC AI PRO`，追加 `-NodeExe "实际路径\node.exe"`（生产验收默认拒绝静默回退到系统 PATH `node`，仅本机开发调试可追加 `-AllowSystemNode`）；若需指定受管 Python，追加 `-PythonExe "实际路径\python.exe"`。

脚本默认在 `.\.prod-smoke-out\run-<id>\` 下生成本次验收产物和 `smoke-report.txt`，并在控制台打印报告路径。受管进程使用该次运行的 `temp` 子目录。

| 验收编号 | 检查内容 | 通过标准 |
| --- | --- | --- |
| **C1-1a** | 受管运行时与模块闭包 | `vse_run.mjs` 使用 AI-pro 受管 `node.exe` + 受管 `python.exe`，`capabilities` 与 `help` 均返回 `exit 0`、单行 JSON、`schema == "agent_cli_aipro_v1.schema.json"`。 |
| **C1-1b** | 模块防劫持与 Fail-Closed | 即使在工作区目录放同名假包或外来 `PYTHONPATH`，均不生效；错误受管 Python 路径返回 `exit 70` / `managed_python_missing`。 |
| **C1-2a** | **受管 Node 落盘明文性（DLP 核心门禁）** | `sign-daily show --fixture --charts --eml --summary-md --remind` 产出全部 9 件文件（3×SVG、3×高清中文 PNG、`report.eml`、`3D单签署进展汇总.md`、`remind.txt`）；脚本逐件核对 SHA-256 且**前 16 字节嗅探均非 DLP 加密容器头**；人工双击打开 `external.png`、`report.eml`、`3D单签署进展汇总.md`、`remind.txt` 确认中文显示清晰、无乱码/打不开。 |
| **C1-2b** | 临时交接文件零残留 | 成功与失败调用结束后，脚本为子进程指定的 `TEMP` 目录为空。 |
| **C1-4a** | 合成 `.txt` 与明文 `.xlsx` 一致性 | `samples/demo_sign_report_utf16.txt` 与 `samples/demo_sign_report_plain.xlsx` 计算出的 `summary` 与 `ownerGroups` 逐字段完全一致。 |
| **C1-5a** | WorkPackage 离线校验与自检 | `validate.mjs` 输出 `结构自检通过 ✓`；`selftest.mjs` 的规则兜底模式与 AI 口径样本模式均通过，且 `remind.txt` ≤ 700 字符 / ≤ 32 行。 |
| **C1-6** | 输出边界与错误规范 | 重复 `--out-dir` 返回 `exit 21` / `output_exists` 且既有文件字节不变；冲突参数返回 `exit 21` / `artifact_options`（非 `70`）且 stderr 以 `IDC_INPUT_ERROR:` 开头、无 Python Traceback。 |

---

### Step 2：本机 VSE 归档库只读对接验收（C1-3）

若该终端已装有 `VSE-Toolbox` 并有历史归档数据，追加 `-TestLocalDb` 运行（如需指定项目代号/日期或数据目录，可加参数）：

```powershell
powershell -ExecutionPolicy Bypass -File .\run_prod_smoke.ps1 -TestLocalDb
# 若安装在非默认目录，例如 D:\VSE-Toolbox：
# powershell -ExecutionPolicy Bypass -File .\run_prod_smoke.ps1 -TestLocalDb -VseDataRoot "D:\VSE-Toolbox"
# 若为 v2 多项目安装（可选 main / p1）：
# powershell -ExecutionPolicy Bypass -File .\run_prod_smoke.ps1 -TestLocalDb -WorkspaceProject "main"
```

**通过标准**：
1. `project-overview list`、`deliverable-forms list`、`tir-report show`（若有 TIR 归档）正常返回结构化 JSON；
2. `producer_unverified` 告警仅适用于 **`sign-daily show` 归档模式读取纯数据目录便携库**（目录内无 `MANIFEST.json` 与 `plugins/sign_daily/`）：
   - `project-overview` / `deliverable-forms` / `tir-report` 直接读取核心表，不触发此告警；
   - 完整 `VSE-WebUI` onedir 目录（含 `MANIFEST.json` 与 `plugins/sign_daily/`）或 v2 安装布局（含 `state/projects.json` + `state/boot.json` + `app/<ver>/MANIFEST.json`）在校验通过时亦**无** `producer_unverified` 告警；
3. 脚本在运行前后对比 `vse_toolbox.db` 的文件大小与 SHA-256，确认**逐字节零修改**。

---

### Step 3　明文边界（C1-4b）

用无业务数据的受保护格式样本执行 `run_prod_smoke.ps1 -TestEncryptedXlsx <路径>`。期望 `C1-4b-block` 通过，查询返回退出码 13、`protected_workbook`，且没有生成日报。TDC 和 iBOM 的正常验收均使用获准直接读取的明文导出。

### Step 4：AI-pro 客户端内真实对话与卡片验收（C1-5b）

1. **安装两个 Skill**：
   - 将本包中的 `skills\vse-sign-daily` 与 `skills\vse-project-deliverables` 两个文件夹整体复制到 AI-pro 的自定义/用户 Skill 目录（以本机 AI-pro 实际扫描目录为准），重启或刷新技能列表。
2. **在 AI-pro 对话框执行 4 条实测提示词**：
   - 提示词 1（离线演示 + 全套卡片）：
     > 用 `vse-sign-daily` 技能跑一次 `DEMO-A` 在 `2026-11-24` 的 `--fixture` 演示，生成三张图卡、EML 草稿、汇总 MD 和弹窗提醒，并用卡片把三张 PNG 图展示给我看。
   - 提示词 2（本机六表交付物查询）：
     > 用 `vse-project-deliverables` 技能列出本机 VSE 的项目阶段主计划和六类交付物快照状态。
   - 提示词 3（TIR 归档定位）：
     > 用 `vse-project-deliverables` 技能查看最近一次已归档的 TIR 数据简表状态与完整性。
   - 提示词 4（边界错误停止重试）：
     > 用 `vse-sign-daily` 技能查一下不存在的车型 `NO-SUCH-MODEL` 在 `2026-11-24` 的 `--fixture` 数据。
3. **重点核查项**：
   - AI-pro `present` 交付卡片能否直接预览 `external.png` / `sections.png` / `approval.png`（确认无 DLP 导致的图片裂图）；
   - 下载/打开 `report.eml`、`3D单签署进展汇总.md`、`remind.txt` 均为正常可读内容；
   - 提示词 4 触发 `fixture_project` / `IDC_INPUT_ERROR:` 后，AI 立即停止盲目重试并准确转述原因；
   - 检查本次对话落盘的 AI-pro 会话 JSONL 日志：确认无密码/Cookie/域账号、无原始 Python Traceback、无敏感文件路径泄漏。
4. **WorkPackage 样板上架核对（向 AI-pro 侧确认）**：
   - 将 `workpackages/vse-sign-daily-digest/` 交给 AI-pro 产品侧或导入个人工作包测试区，核对：
     1. 宿主是否接受该 `workpackage.json` 结构并完整跑通 ①→②→③；
     2. 宿主在阶段③请求顶层传递 `runId`，并在 `priorArtifacts` 中传递 `role=sign_report`、`stageId=extract-sign` 与文件 `sha256`；
     3. 若阶段②（Agent）失败，宿主是中止工作流还是继续调度阶段③。

---

## 四、现场验收结果记录表（测完后直接回填）

| 编号 | 测试项 | 结果（Pass / Fail / N/A） | 现象备注 / 异常码 / 截图文件名 |
| --- | --- | --- | --- |
| C1-1 | 受管 Node + Python 启动、Schema 与防劫持 | | |
| C1-2a | 9 件产物明文落盘（DLP 容器头嗅探全为明文 + AI-pro 卡片可预览） | | |
| C1-2b | `%TEMP%` 无 `vse-*` / `.pyout` 临时文件残留 | | |
| C1-3 | 本机 VSE 数据库只读对接（DB SHA-256 零变化 + 生产者门禁状态） | | |
| C1-4a | 合成 `.txt` 与明文 `.xlsx` 结果一致 | | |
| C1-4b | 受保护工作簿返回退出码 13，无日报产物 | | |
| C1-5a | WorkPackage `validate.mjs` & `selftest.mjs` 双模式通过 | | |
| C1-5b | AI-pro 客户端对话实测（4 条提示词 + 会话 JSONL 脱敏检查） | | |
| C1-5c | WorkPackage 宿主实机调度确认（如具备上架通道） | | |
| C1-6 | 禁止覆盖、非法参数 `exit 21`、跨阶段防篡改门禁 | | |

**需回传的诊断材料**（不含真实业务文件，仅脱敏摘要）：
1. 控制台打印的 `smoke-report.txt` 路径；
2. 上表勾选结果；
3. 若任意项 Fail：附上该项对应脱敏日志、终端 IDC AI Pro 版本号与 DLP 客户端行为说明。
