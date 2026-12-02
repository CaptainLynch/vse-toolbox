# IDC AI Pro 业务嵌入技术方案（2026-11-25 实证修订版）

> 基线：基于 `2026-11-25 Agent底座结构盘点`（`IDC AI Pro 0.0.2-preview.127` / `@earendil-works/pi-coding-agent 0.84.3` / 内嵌 Node 22 + 托管便携 Python 3.12.14）与 `vse-toolbox`（`refactor/ux-v2`）。

---

## 一、对 11-24 原方案的核心修正

| 维度 | 11-24 盲测假设 | 11-25 盘点实证事实 | 实施修正 |
| --- | --- | --- | --- |
| **1. 透明加密与落盘主体（P0）** | 假定须由 `VSE-WebUI.exe` 直接写入最终产物，禁止外层脚本写文件 | 公司终端透明加密按进程放行，`python.exe`/外部进程落盘可能生成密文；AI-pro 官方工作包（`problem-stat-report` / `mail-brief-digest`）均采用 **Python 计算写 `.pyout` → 受管 `node.exe`（`IDC_AI_MANAGED_NODE`）调 `writeFileSync` 落明文** | 计算与落盘彻底解耦：`services.agent_cli.aipro` 通过 `--pyout` 输出内容与 SHA-256，由 `vse_run.mjs` / `*_sign_run.mjs` 统一落明文并校验 |
| **2. 运行时与分发方式** | 假设只能发单文件 `SKILL.md`，用户需另装 50MB 的 `VSE-WebUI.exe` | AI-pro 支持 `SKILL.md + scripts/ + assets/` 完整技能包，且自带 Node 22 与托管 Python 3.12.14（含 `sqlite3` / `Pillow` / `pywin32` / `pandas`） | 通过 `tools/build_aipro_pkgs.py` 将 40+ 个纯业务模块抽取为内嵌 `vse_core/`，实现**未装 VSE 的机器装包即跑离线报表，已装 VSE 的机器自动只读直连本地 `vse_toolbox.db`** |
| **3. 图表清晰度与下游生态** | 因无图形库，被迫手写 `3×5` 像素数字点阵 PNG 配数字图例 | 托管 Python 自带 `Pillow`；宿主自带 `present` 交付卡片、`sgmw-report-theme`、`pptx`/`docx`、`mail_draft`、`feishu_write` | 优先调用受管 `Pillow` + 系统微软雅黑按同套 `Layout` 几何绘制 2× 超采样抗锯齿中文 PNG（无库自动回退点阵），无缝接入汇报与催办工具 |
| **4. 载体演进路径** | 仅考虑外挂 EXE + `SKILL.md` | Skill 立即可装；WorkPackage 契约已完整摸清（待厂商补 `workpackage.schema.json` 与私有源）；`pi.extensions` 缺 `.d.ts` 且受 IT 扩展策略约束 | 一期落地 **2 个内嵌版 Skill + 1 个标准 WorkPackage 样板**；二期再补薄 `pi.extensions` TS 包装 |

---

## 二、业务嵌入可行性与安全边界矩阵

| 业务模块 | 嵌入策略 | 说明与边界 |
| --- | --- | --- |
| **3D 单签署日报** | ✅ **P0 全量嵌入** | 离线文件（Unicode `.txt` / 明文 `.xlsx` / 可选 `--allow-excel-com` 内存提取）+ 本机 SQLite 归档双路径；支持三图（SVG + 高清中文 PNG）、`.eml`、汇总 MD、700 字符 `remind.txt` |
| **项目状态与主计划** | ✅ **P0 只读嵌入** | 只读本机 `vse_toolbox.db`（`?mode=ro&cache=private` + `set_authorizer`），输出里程碑进度、完成度与 24h 新鲜度，配合 `sgmw-report-theme` 出汇报 |
| **六大交付物表单** | ✅ **P0 只读 + 交棒** | EWO / PAA / NCR 进度 / NCR 物理明细费用 / D5 项目件与 `Ar-` 架构件四态关联 / SOR；通过 `focusItems.handoff` 仅把精确单号/零件号交棒给内置 `ebom_*`/`ecm_*` |
| **TIR 数据简表** | 🟡 **P2 只读定位** | `tir-report show` 校验本地已归档 `.xlsx` 与 `manifest` 完整性，不碰帆软在线登录 |
| **在线抓取/凭据/DPAPI** | ⛔ **严禁嵌入** | iBOM `USER_PASSWORD_LOCK_NUMBER=3` 错 3 次永久锁号；Aras/TDC/帆软会话与 DPAPI 凭据严格留在 `VSE-WebUI` 内守护 |
| **通用 Excel 批处理** | ⚪ **不嵌入** | 直接使用 AI-pro 原生 `xlsx` / `office-agent` 工具链 |

---

## 三、目录与构建产物

- 共享内核增强：`services/agent_cli/aipro.py`、`paths.py`（`is_bundled()` 便携根/v2 登记表只读发现与 `--data-root` 反推 `install_root`）、`sign_modules.py`（按 `host/registry.py` 选版规则核验 v2 `boot.json` / `MANIFEST.json` / 补丁包，纯数据便携库标记 `producer_unverified`）、`artifacts.py`、`charts.py`（SVG/PNG 共用完整 `bundle.groups`）、`VSE-WebUI.spec`。
- 契约与包装器：`schemas/agent_cli_aipro_v1.schema.json`、`tools/aipro/vse_runtime.mjs`（共享 `-P` 隔离启动、独占 `wx` 落盘与 `finally` 临时文件清理）、`tools/aipro/vse_run.mjs`、`tools/aipro/run_prod_smoke.ps1`、`tools/aipro/workpackages/vse-sign-daily-digest/`。
- 同源打包脚本：`tools/build_aipro_pkgs.py`（源码重叠防误删、暂存原子替换与严格模块/符号 AST 隔离检查）。
- 构建产物目录（`dist/aipro/`）：
  - `skills/vse-sign-daily/`
  - `skills/vse-project-deliverables/`
  - `workpackages/vse-sign-daily-digest/`
  - `SHA256SUMS.txt`

---

## 四、评审整改与生产环境（C1）验收清单

1. **已完成 `gpt-6.2-astra` 三轮独立评审整改（r1-r3 全部 P0/P1/P2 项闭环）**：
   - 修复 Node `process.exit()` 跳过 `finally` 导致 `.pyout` 残留的问题，统一以 `process.exitCode` 自然退出；私有临时目录、暂存目录与候选文件均按 `(dev, ino)` 文件身份核验后再提交或清理；
   - 强化最终写入者边界（非重解析点目录链校验、白名单文件名、`wx` 独占创建、写后字节数+SHA-256 回读核验、阶段结果落盘前全集二次复核与按身份精准回滚）；受管组件目录探测遇异常条目自动跳过，并严格输出 Schema 合法错误码；
   - `wp-render` 校验唯一的 `sign_report` 引用、宿主显式 `stageId=extract-sign` 与文件 SHA-256、原样保留的 `runId`、完整载荷的 `integrity.payloadSha256` 和双门禁。面向用户的催办留痕使用清洗后的 `nudge_plan_verified.json`。
   - 分页前从完整流程提取优先待签项，并使用归档阈值排序。脚本阶段的候选文件和结果 JSON 在同一事务中独占写入，失败时按文件身份回滚。
   - AI-pro 归档读取按宿主规则选择已安装补丁，补丁缺少 `plugin.json` 时使用部署随包版本，补丁清单与 `active.json` 的版本不一致时阻断。外置 `--agent-cli` 继续核验旧式无清单补丁的文件哈希。
   - 补齐 `agent_cli_aipro_v1.schema.json`、`empty` 状态图表发布、v2 子项目生产者门禁、TIR 严格 5 键筛选与关联完整性及嵌套脱敏、受监督 Excel COM 进程生命周期与超时控制（`--allow-excel-com` 显式授权，采用线程监督 + `cancelled` 取消信号与 PID 精准清理；极端早期 `DispatchEx` 挂死随进程退出回收）、去重人数/紧急优先提醒排序、以及打包器 AST 真实绑定检查与防误删。
2. **离线生成构建包**：
   ```powershell
   python tools/build_aipro_pkgs.py
   ```
3. **生产终端（C1）验收实测结论（2026-11-26 已完成真机验证）**：
   - **已实证通过**：AI-pro 受管 Node（`D:\IDC AI PRO\resources\bin\node.exe`）+ 受管 Python `3.12.14` + SQLite `3.53.1` 落盘 9 件日报产物与 `tdc-risk` 图卡**全部为 100% 明文**（无公司终端 DLP 1024 字节密文容器头 `17da5fa0...`）；`%TEMP%` 零残留；本机 `vse_toolbox.db` 前后 SHA-256 零变化；Excel 进程隔离无僵尸/不误关既有窗口；两份 v0.2.0 技能已装入 AI-pro；WorkPackage `validate.mjs` / `selftest.mjs` 双模式通过。
   - **已顺手闭环的 C1 实机发现**：
     1. `vse_runtime.mjs` / `run_prod_smoke.ps1` 补齐 `components\python-core\<ver>\python.exe` 自动探测（与实机目录一致）；
     2. `services/agent_cli/charts.py` 补齐相邻窄分组标题防重叠排版（修复 `external.png` / `external.svg` 相邻 1 柱分组标题重叠）；
     3. `run_prod_smoke.ps1` 的 `C1-4a` 改为直读解压 `samples/` 原件（避免 PowerShell `Copy-Item` 触发终端 DLP 容器化误报）并内置精确 DLP 魔数 `17da5fa01633cd9abc5b6cbf14aa1e33`。
   - **待业务/产品侧闭环项**：① 真实业务加密 47 列 `.xlsx` 下的 `--allow-excel-com` 实测；② WorkPackage `vse-sign-daily-digest` 交 AI-pro 产品侧上架确认；③ AI-pro 内清理旧版仅含 `SKILL.md` 的 v1.0.0 重复技能目录。
   - 详见 [AIPRO_PROD_ACCEPTANCE_GUIDE.md](AIPRO_PROD_ACCEPTANCE_GUIDE.md) 及一键冒烟脚本 `tools/aipro/run_prod_smoke.ps1`。
