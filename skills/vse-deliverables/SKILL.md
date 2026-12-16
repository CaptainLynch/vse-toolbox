---
name: vse-project-deliverables
displayName: 项目概览与六类交付物
summary: 只读查询项目阶段主计划、六大工程交付物风险/费用/D5归属、已归档 TIR 简表，并联动汇报与查单工具。
description: 当用户要查看项目阶段状态、查询六类交付物（EWO/PAA/NCR进度/NCR明细/D5数模/SOR）的风险或 NCR 费用、定位 TIR 简表、整理单件线索或制作汇报时使用。
license: MIT
metadata:
  builtin_skill_version: "0.2.0"
  short-description: 只读项目主计划与六大交付物分析（内嵌 VSE 内核 + Node 明文落盘）
---

# 项目概览与六类交付物

## 运行方式（推荐内嵌 Node 包装器，兼容外置 EXE）

- **首选（内嵌包）**：使用 Skill 目录内 `scripts/vse_run.mjs`（由 AI-pro 受管 `node.exe` 拉起内嵌 `vse_core` 只读查询本机 `VSE-Toolbox` 数据库并原子落盘图表）。
- **兼容（外置 VSE-WebUI）**：如未装内嵌包，可使用 `$VseExe --agent-cli`；内嵌入口实现 `agent_cli_aipro_v1.schema.json`（兼容 `schemaVersion: "1.0"`），外置 EXE 沿用 `agent_cli_v1.schema.json`。

```powershell
$NodeExe = if ($env:IDC_AI_MANAGED_NODE) { $env:IDC_AI_MANAGED_NODE } else { 'node' }
$VseRunner = Join-Path $SkillDir 'scripts/vse_run.mjs'
```

先调用 `capabilities` 核对 `schemaVersion` 为 `"1.0"`。安装项目、主计划阶段和业务车型由用户或已确认上下文提供。先列出阶段或表单，再读取精确标识。

## 调用示例（PowerShell 参数数组）

```powershell
Set-Location -LiteralPath $AgentWorkspace
$previousEncoding = [Console]::OutputEncoding
try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $vseArgs = @(
        $VseRunner, 'deliverable-forms', 'query',
        '--form', 'aras_ncr_detail', '--vehicle', 'DEMO-A',
        '--chart', 'ncr-cost', '--out-dir', 'ncr-cost-demo'
    )
    # 外置 VSE-WebUI.exe 兼容命令：& $VseExe --agent-cli deliverable-forms query ...
    $vseLine = & $NodeExe @vseArgs
    $vseExit = $LASTEXITCODE
    if (@($vseLine).Count -ne 1) { throw 'Expected one response line' }
    $reply = $vseLine | ConvertFrom-Json
} finally {
    [Console]::OutputEncoding = $previousEncoding
}
```

- **项目概览**：`project-overview list` 列出阶段；`project-overview show --phase ID` 读取选定阶段（可选 `--as-of` 带时区 ISO 时间、`--charts --out-dir RELDIR`）。
- **六类交付物**：`deliverable-forms list` 核对六表快照时间与可用性；`deliverable-forms query --form KEY` 查询单表（可选 `--vehicle`、`--section`、`--status`、`--overdue`、`--limit`、`--chart risk|section|ncr-cost --out-dir RELDIR`）。`tdc_sor` 不支持 `--section` 和 `--chart section`；`ncr-cost` 仅用于 `aras_ncr_detail`。
- **TIR 数据简表定位**：`tir-report show [--project MODEL] [--business-date DATE]` 只读校验已归档的帆软简表完整性与元数据（不触发登录或网络导出）。
- 指定库时在子命令前加 `--workspace-project $WorkspaceProject` 或 `--data-root $DataRoot`。

## 产物目录

所有图表通过 `--out-dir` 发布到工作区目标目录，按返回的相对路径预览。
- `--out-dir` 使用相对工作区的尚不存在末级目录，父目录须提前创建；禁止尾随空格或点。

## 解读与 AI-pro 原生工具协同

1. 每张表分别保留 `snapshotAt`、筛选条件、分母与单位。NCR 费用严格按物理明细，区分 `万元`（投资）与 `元`（单车变更）各自的金额与条数。D5 分开解释实例数、流水单号去重数、声明四态（`matched/source_mismatch/missing/conflict`）及项目归属。
2. **宏观筛选 → 微观查单交棒**：当 `focusItems.handoff.canLookup` 为真且用户要求追查具体单件时，只将准确的 `recordNo` / `partNo` 传入 AI-pro 内置 `ebom_*` 或 `ecm_*` 工具，严禁整表外送或自动创建 ECM 变更。
3. **周报与归档联动**：利用 `meta.lists` 披露截断情况，将 `artifacts` 返回的高清 `.png`/`.svg` 与结构化摘要交由 `present` 卡片或配合 `sgmw-report-theme`（`pptx` / `docx`）生成标准汇报材料；写 Confluence 前须先经用户确认。

| 退出码 | 状态 | 行为 |
| --- | --- | --- |
| 0 | ok | 使用返回的结果及工件 |
| 10 | empty | 明确所选快照零行或筛选零匹配 |
| 11 | no_snapshot | 报告缺快照 |
| 12 | not_found | 重新 list 后选择实际标识 |
| 13 | blocked | 停止报表消费和草稿 |
| 20 | db_unavailable | 仅在 `retryable` 为真时稍后重试一次 |
| 21 | invalid_request | 通过 `help project-overview` 或 `help deliverable-forms` 修正 |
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

退出码和 JSON 状态必须一致。先识别合法错误信封，早期失败允许 `command: null`。成功响应再核对命令，区分真实零值、未知与缺快照。
