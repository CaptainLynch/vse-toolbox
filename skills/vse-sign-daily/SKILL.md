---
name: vse-sign-daily
displayName: 3D单签署日报
summary: 查询或离线生成 3D 单签署日报，产出三张图表、EML 草稿、汇总 Markdown 与 700 字弹窗提醒。
description: 当用户要查询指定车型和业务日期的 3D 单签署日报、离线解析导出的签署明细（.txt / .xlsx）、展示三张图卡、整理待签催办或准备邮件/飞书草稿时使用。
license: MIT
metadata:
  builtin_skill_version: "0.2.0"
  short-description: 确定性 3D 单签署日报（内嵌 VSE 内核 + Node 明文落盘）
---

# 3D 单签署日报

## 运行方式（推荐内嵌 Node 包装器，兼容外置 EXE）

- **首选（内嵌包，免装 VSE 即可运行离线报表）**：使用 Skill 目录内 `scripts/vse_run.mjs`，通过 AI-pro 受管 `node.exe`（`IDC_AI_MANAGED_NODE`）拉起受管 Python 计算，并由 Node 原子落盘成品。
- **兼容（已安装桌面端 VSE-WebUI）**：可沿用 `$VseExe --agent-cli` 读取本机数据库，响应按 `agent_cli_v1.schema.json` 校验。内嵌入口默认使用 `agent_cli_aipro_v1.schema.json`，r8 离线 `inspect` 与 `show` 显式传入 `--response-schema 2.0` 时使用 `agent_cli_aipro_v2.schema.json`。

```powershell
$NodeExe = if ($env:IDC_AI_MANAGED_NODE) { $env:IDC_AI_MANAGED_NODE } else { 'node' }
$VseRunner = Join-Path $SkillDir 'scripts/vse_run.mjs'
# 可选：如本机 VSE 安装在非默认目录，设置 $DataRoot 或 $WorkspaceProject（二选一）
```

询问缺失的车型或业务日期，沿用用户已确认的值。先执行 `capabilities` 核对 `schemaVersion` 为 `"1.0"`、`signContractVersion` 为 `1`。可用 `help sign-daily` 核对参数。

## 调用示例（PowerShell 参数数组）

```powershell
Set-Location -LiteralPath $AgentWorkspace
$previousEncoding = [Console]::OutputEncoding
try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    # 1) 演示 / 归档出全套产物（SVG + 高清中文 PNG + report.eml + 汇总 MD + remind.txt）
    $vseArgs = @(
        $VseRunner, 'sign-daily', 'show',
        '--project', 'DEMO-A', '--business-date', '2026-11-24',
        '--fixture', '--charts', '--eml', '--summary-md', '--remind',
        '--out-dir', 'daily-demo-20261124'
    )
    # 2) 离线文件预检（先发现表内精确项目名与待人工复核的长周期件，只读无产物）
    # $vseArgs = @($VseRunner, 'sign-daily', 'inspect', '--business-date', '2026-12-02',
    #              '--input-file', 'artifacts/ibom-export.xlsx', '--project-filter', 'DEMO')
    # 3) 离线文件出日报（TDC / iBOM 47 列明文文件；如命中待复核长周期件，须先由人工确认并附 --conclusions-file）
    # $vseArgs = @($VseRunner, 'sign-daily', 'show', '--project', 'DEMO-A', '--business-date', '2026-12-02',
    #              '--input-file', '资料/签署明细.xlsx', '--charts', '--summary-md', '--remind', '--out-dir', 'daily-demo-a')
    # 4) 外置 VSE-WebUI.exe 兼容命令：& $VseExe --agent-cli sign-daily show ...
    $vseLine = & $NodeExe @vseArgs
    $vseExit = $LASTEXITCODE
    if (@($vseLine).Count -ne 1) { throw 'Expected one response line' }
    $reply = $vseLine | ConvertFrom-Json
} finally {
    [Console]::OutputEncoding = $previousEncoding
}
```

- 普通归档模式省略 `--fixture` 与 `--input-file`，自动只读定位本机 `VSE-Toolbox` 归档库；需要指定库时在 `sign-daily` 前加 `--workspace-project $WorkspaceProject` 或 `--data-root $DataRoot`。
- `--input-file` 与 `--baseline-file` 接受工作区内的 TDC 或 iBOM 官方 47 列明文 `.xlsx`、带 BOM 的 Unicode TAB `.txt`。iBOM 第 0 列为「序号」，后续 46 列须逐字逐序匹配。保留原始表头。`--project` 须与报表「项目/车型」列全文精确一致（含空格等多段项目名，不自动按前缀合并）。基线另附更早的 `--baseline-date`。
- **r8 双源日报**。在 `inspect` 和 `show` 上同时使用 `--response-schema 2.0 --input-file <iBOM当日文件> --tdc-input-file <TDC当日文件> --project <iBOM完整项目名>`。TDC 的第一列为「实例号」，项目名不同时显式加 `--tdc-project <TDC完整项目名>`。比较两天时，同传 `--baseline-file <iBOM基线> --tdc-baseline-file <TDC基线> --baseline-date <更早的日期>`。先核对预检中的 `sourceVariant`、`sourceCounts`、`dualSource.conflictCount` 与 `readyToShow`。同单号且签署字段一致的记录只计一次。出现 `dual_source_conflict`、`dual_scope_incomplete` 或 `status_code_unmapped` 时，修正导出再重新预检。
- **与上游导表工作包 / 连接器联动边界（r8.1）**：若使用上游 `digital-model-review-export` 工作包或已配置的 TDC / iBOM 导出连接器（`*.export_digital_model_design_review` / `*.export_part_digital_model_change_report`），**只交接 Stage 1（`batch-export`）落盘的原始 47 列 `.xlsx`**（`tdc-dataModelDesign-*.xlsx` 与 `ibom-dataModelChange-*.xlsx`）。**严禁**传入 Stage 2 产出的 48 列 `数模审批单汇总表.xlsx`（或其手删列版本）——汇总表已改写首列并做有损去重，无法还原 iBOM 口径、原文件哈希与同单跨源冲突证据（会被 `21 / invalid_table` 拒绝）。TDC 强制按项目导出且大批量车型可能超 5 分钟超时；超时或缺源必须显式记录，严禁沿用旧件或冒充双源成功。
- **r8 外置配置**。离线 `inspect` 与 `show` 在 `--response-schema 2.0` 下可指定 `--config-dir <本地配置目录>`，只读取其中的 `settings.json`。配置由部署包手操菜单维护。MD 顶部披露规则和花名册来源。历史决策只在手操菜单中预填，本次仍须由人工逐项确认。带外置配置或双源的 v2 确认须绑定本次预检的项目映射、花名册摘要及输入、规则与复核摘要。
- **离线预检与人工长周期复核（Phase 2）**：不确定表内完整项目名、或 `show` 返回 `11 / scope_absent` / `13 / long_cycle_review` 时，先运行只读 `sign-daily inspect --business-date DATE --input-file RELFILE [--baseline-file RELFILE --baseline-date DATE] [--project-filter TEXT | --project MODEL] [--review-offset N [--review-digest SHA256]] [--data-root DIR | --workspace-project ID]`。
  - 若需选项目：展示 `projects` 中所有完整项目名与单数，请用户明确确认完整原值后再运行。
  - 若 `inspect --project ...` 因候选过多返回 `13 / output_budget_exceeded`，改用 `--review-offset 0` 显式分页拉取，后续页依次携带 `--review-offset <reviewPage.nextOffset> --review-digest <reviewDigest>` 直至 `nextOffset` 为 `null` 集齐全部候选；若返回 `13 / review_digest_mismatch` 说明输入文件或规则已变，必须从 `--review-offset 0` 重来。
  - 若 `reviewItems` 非空：逐项向用户展示 `key`、`names`、`autoResult`、`defaultInclude`、`todayFlows`/`baselineFlows`（及可选 `desktopConclusion`），**严禁模型代用户自行判断或补齐结论**；必须获得用户逐项明确答复（纳入/排除）后，再按 `inspect` 返回的 `inputSha256`、`baselineSha256`、`seedVersion`、`rulesDigest`、`reviewDigest`、`candidateId` 写出确认 JSON 并通过 `--conclusions-file RELJSON` 传入 `sign-daily show`（宿主若配置 `IDC_AI_HUMAN_RECEIPT_KEY`，须携带宿主签发回执）。
- 已获准导出的连接器文件可直接使用 `downloadArtifact` 返回的 `artifacts/*.xlsx` 实际相对路径。对于受保护或不可读的文件，停止本次导入。
- 报告来源取自 `data.provenance.sourceCounts`。只有 iBOM 单时写「单源 iBOM」，只有 TDC 单时写「单源 TDC」；有两种来源时分别列单数，历史结果缺该字段时注明来源未记录。iBOM 签署指标按角色列及加签人次统计。
- 仅查询 JSON 时省略 `--charts`、`--eml`、`--summary-md`、`--remind` 和 `--out-dir`。保持 stderr 独立，禁止 `Invoke-Expression`。

## 产物目录

- `--out-dir` 必须是相对于工作区的尚不存在的末级目录（父目录须预先存在），禁止尾随空格或点。
- **离线零额度手操**。无桌面端时，可在完整部署包根目录双击 `手操出日报.bat`，选择「生成日报」「维护花名册与长周期规则/词表」或「核验导出件」。菜单使用 IDC AI Pro 受管 Node 和 Python，零 Agent 调用。配置与成品目录均选在解压目录之外。日报成功生成 3 个 SVG、3 个 PNG、汇总 MD 和 `remind.txt`。

## 解读与 AI-pro 原生工具协同

1. 先核对退出码和 `status` 并识别合法错误信封，早期失败允许 `command: null`。成功响应再校验 `command` 为 `sign-daily.show`。按 `meta.lists` 披露截断，使用原始汇总和单位解读，注明业务日、数据日、科室/关注清单范围、过期标记及来源。
2. **展示图卡（`present`）**：优先登记 `artifacts` 返回的 `external.png` / `sections.png` / `approval.png`（含完整中文标注）或 `.svg` 相对路径到交付物卡片。
3. **催签与草稿（`feishu_write` / `mail_draft` / `report.eml`）**：按 `ownerGroups` 逐人整理待签单号、阶段、天数及退回/加签标注；邮件交人工确认收件人后可交付 `report.eml` 或调用 `mail_draft` 存纯文本草稿；飞书催办内容须交用户审阅后才可发往 `feishu_write`。

| 退出码 | 状态 | 行为 |
| --- | --- | --- |
| 0 | ok | 展示报告、来源及已返回工件 |
| 10 | empty | 使用返回的结构化零值 |
| 11 | no_snapshot | 告知指定日和车型没有合格归档 |
| 12 | not_found | 重新确认已登记的安装项目 |
| 13 | blocked | 停止正文、图、催办和草稿；`protected_workbook` 表示输入受保护，需提供获准直接读取的明文导出；`long_cycle_review` 表示离线文件（含基线）命中待复核长周期件，须先跑 `sign-daily inspect` 交用户逐项确认后再带 `--conclusions-file` 运行（或改读已复核的桌面归档库）；`conclusions_unverified` 表示人工确认文件缺失项/多出项/重复项或与当前文件/基线/规则不匹配，须重新预检并由用户确认；`gate_unverified` 含 iBOM 同单多行签署状态冲突等安全阻断；TXT/离线文件的 `manual_eml_unavailable` 可重试不带 `--eml` |
| 20 | db_unavailable | 仅在 `retryable` 为真时稍后重试一次 |
| 21 | invalid_request | 用 help 修正参数或输入文件 |
| 70 | internal_error | 内嵌入口按 `error.code` 执行下文指引。外置 `--agent-cli` 直接停止并报告固定错误码 |

`internal_error` 在契约中恒为 `retryable: false`。下述单次重调只由内嵌技能在指定条件下发起一次新调用。`20 / db_unavailable` 仍按 `retryable` 判定，外置 EXE 仍直接停止并报告固定码。回复用户须包含中文原因、原始 `error.code` 和下一步动作。若未收到合法 JSON 响应行，只能报告“未收到有效的结构化错误码”，不得猜测固定码。

- `managed_python_missing`：未找到可用的受管 Python。请检查 AI Pro 的 Python 组件及已配置的解释器路径。**立即停止，不重试。**
- `vse_core_missing`：未找到技能内嵌内核。请核对技能包是否完整安装。**立即停止，不重试。**
- `chart_cid_mismatch`：签署日报邮件正文引用的图表与内嵌图片不一致。请核对日报组件版本并暂停交付邮件。**立即停止，不重试。**
- `publish_failed`：成品校验或发布失败，无法确认完整交付。
- `python_exec_failed`：受管 Python 未正常完成结果交接。
- `empty_pyout`：无法读取或验证计算结果。
- `unexpected_error`：运行时出现未分类的内部错误，无法生成可信结果。

后四码仅在技能刚安装或会话首次调用时，允许使用原参数重新调用一次。带 `--out-dir` 时，须先确认原目标目录确实不存在。若目标已存在、无法确认、属于常规调用失败或第二次仍失败，立即停止并报告原始固定码。严禁换目录绕开冲突、循环重试、展示未确认工件或编造业务数据。

响应不符契约时停止。所有指标以确定性返回值为准，严禁模型改动数字、单号或人名。
