# 3D数模签署日报与催办汇总 `vse-sign-daily-digest` v0.1.0

基于内嵌 VSE 确定性业务内核（`vse_core`）+ 受管 Node 安全落盘包装器构建的 IDC AI Pro 标准三阶段工作包（样板阶段，待现场 C1 真机验收后转正）。

## 阶段结构

1. **阶段① `extract-sign`（`script`）** 调用受管 Node 包装器与 Python `wp-extract`，执行 47 列契约、花名册归属、长周期与数字状态码门禁。产出 `sign_report.json` 和三张 SVG 图。`integrity.payloadSha256` 覆盖包括 `runId`、汇总计数、实际逾期阈值和分页前优先待签项在内的完整台账载荷。
2. **阶段② `draft-nudges`（`agent`）** 基于 `sign_report.json` 拟定待签责任人的优先级和催办话术，产出阶段间传递的 `nudge_plan.json`。
3. **阶段③ `render-deliverables`（`script`）** 要求宿主传入唯一的 `sign_report`、`extract-sign` 阶段标识与文件 SHA-256，核对完整载荷摘要、同一 `runId` 及双门禁。发布 Markdown 汇总、紧急项优先的 `remind.txt`（默认 ≤700 字符与 ≤32 行）和 `nudge_plan_verified.json`。核验后的 JSON 包含 `source` 和清洗后的 `plan`。若已进入阶段③且可选口径缺失或非法，使用确定性规则，`plan` 为 `null`。

两个脚本阶段独占写入候选文件与阶段结果。写入或回读校验失败时，回滚本次创建且文件身份仍匹配的文件。

## 离线自检命令

```powershell
$node = "D:\IDC AI PRO\resources\bin\node.exe"   # 或系统 node
& $node .\scripts\validate.mjs
& $node .\scripts\selftest.mjs --fixture
& $node .\scripts\selftest.mjs --fixture --nudge .\examples\nudge_plan.sample.json --out .\.selftest-ai
```

自检默认使用受管 Python。开发机可显式传入 `--allow-system-python`。默认每次在 `.selftest` 下创建独立目录。若指定的 `--out` 已有文件，自检在其下创建独立运行目录并打印路径。
