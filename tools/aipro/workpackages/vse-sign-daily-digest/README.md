# 3D数模签署日报与催办汇总 `vse-sign-daily-digest` v0.2.0

基于内嵌 VSE 确定性业务内核（`vse_core`）+ 受管 Node 安全落盘包装器构建的 IDC AI Pro 标准三阶段工作包（r8.1 已对齐宿主 `outputs[role]` / `metrics` / `deliverables` 根目录契约与首阶段显式 `inputs`，待现场 C1-5c 真机验收后转正）。

## 阶段结构

1. **阶段① `extract-sign`（`script`）** 显式声明全部 13 项顶层输入，调用受管 Node 包装器与 Python `wp-extract`，执行 47 列契约、花名册归属、长周期与数字状态码门禁。在 `candidateDir` 根目录落盘 `sign_report.json` 和三张 SVG 图，并向 `--result` 输出 `outputs[role] = 实际绝对路径`、`artifacts`（相对文件名/字节数/SHA-256）与 `metrics`。`integrity.payloadSha256` 覆盖包括 `runId`、汇总计数、实际逾期阈值和分页前优先待签项在内的完整台账载荷。
2. **阶段② `draft-nudges`（`agent`）** 基于 `sign_report.json` 拟定待签责任人的优先级和催办话术，产出阶段间传递的 `nudge_plan.json`。
3. **阶段③ `render-deliverables`（`script`）** 要求宿主传入唯一的 `sign_report`、`extract-sign` 阶段标识与文件 SHA-256（支持绝对路径或位于已核实 `candidateDir` 内的安全相对路径，拒绝越界与符号链接逃逸，禁止目录扫描兜底），核对完整载荷摘要、同一 `runId` 及双门禁。在 `candidateDir` 根目录发布 Markdown 汇总、紧急项优先的 `remind.txt`（默认 ≤700 字符与 ≤32 行）和 `nudge_plan_verified.json`，同样输出 `outputs[role]`、`artifacts` 与 `metrics`。若已进入阶段③且可选口径缺失或非法，使用确定性规则，`plan` 为 `null`。

两个脚本阶段独占写入候选文件与阶段结果。写入或回读校验失败时，回滚本次创建且文件身份仍匹配的文件。

## 与上游 `digital-model-review-export` 工作包的交接规范

- **只交接 Stage 1（`batch-export`）产出的原始 47 列导出件**：双源模式将 iBOM 原始表填入 `report_file`、TDC 原始表填入 `tdc_report_file` 并显式填写 `business_date`；连续两天对比须配齐同一基线日的两份原件。
- **严禁传入 Stage 2 产出的 48 列 `数模审批单汇总表.xlsx`**（或其手删列版本）：该汇总表已将首列统一改为「实例号」并做有损去重，无法还原 iBOM 口径、原文件哈希与同单跨源冲突证据。

## 离线自检命令

```powershell
$node = "D:\IDC AI PRO\resources\bin\node.exe"   # 或系统 node
& $node .\scripts\validate.mjs
& $node .\scripts\selftest.mjs --fixture
& $node .\scripts\selftest.mjs --fixture --nudge .\examples\nudge_plan.sample.json --out .\.selftest-ai
```

自检默认使用受管 Python。开发机可显式传入 `--allow-system-python`。默认每次在 `.selftest` 下创建独立目录。若指定的 `--out` 已有文件，自检在其下创建独立运行目录并打印路径。
