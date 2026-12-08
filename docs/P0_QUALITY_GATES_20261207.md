# P0′ 阶段质量目标与验收标准（2026-12-07 冻结基线）

> 状态：已由操作者确认冻结，作为 P0′ 阶段架构设计、实现、子智能体合同、G2 独立复审与 G3 加密终端签收的唯一质量基准。  
> 前置依据：Phase 0 S1–S6 公司加密终端实机全绿（见 `docs/PHASE0_SPIKE_ACCEPTANCE_20261207.md`、`memory/DECISIONS.md`、`memory/RECOVERY_NOTES.md`）。

## 一、P0′ 范围边界

### 纳入范围（M1–M5）
- **M1 单写核心底座**：单一本地运行目录（生产目标 `D:\vse-aipro-runtime\`）下的 AI Pro 受管 `node.exe`（Node 22 原生 `node:sqlite` WAL）单写权威数据库 `vse_state.sqlite`、幂等 Schema 迁移、跨进程 `sync_leases` 租约与幂等发布、`auth_breakers` 持久熔断、`config_revisions` CAS 乐观锁、审计表、统一入口 `vse_cli.mjs` 及全链路受管 Node 原子写盘/复制器。
- **M2 iBOM/TDC 签署日报与花名册台账闭环**：47 列 iBOM 原件（兼容旧 TDC 47 列）严格检验入库、48 列汇总表拦截、复用无状态托管 Python `vse_core` 纯内存计算与既有 8 件套生成、≤400 KiB 预聚合签署看板 HTML（`generative-ui` 合规）+ 伴随明文 `.xlsx` 明细、784 行花名册 `.xlsx`（及 UTF-8 BOM `.csv`）模板导出与 `base_revision` CAS Diff 校验入库及回滚。
- **M3 零额度调度与协作联动**：生成 AI Pro 原生脚本型自动化（`Prepare automation` / `target.kind = "script"`, `summarizeWithAi = false` + 展开绝对路径）配置与自检、0 密码提交跨重启熔断告警产物、消费指定只读快照的邮件/飞书催办草稿与强制人工确认门禁载荷。
- **M4 `B-1′` 只读令牌桥骨架**：隔离模块 `session_bridge.mjs`（`SessionBridgeReader`）与只读探针 `vse_cli.mjs bridge-probe`，为 P1′ Aras SOAP+Vault 铺路。
- **M5 单一运行目录打包与薄包装载体**：单源码构建器产出唯一 `vse_core` 权威副本（消灭 3× 副本漂移）、`MANIFEST.sha256.txt` 双向验真、薄包装 Skill/WorkPackage 转发、脱敏联调包构建与防泄漏校验、仓库外独立空目录一键冒烟脚本。

### 显式排除（推至 P1′ / P2′）
- P1′：Aras SOAP+Vault 业务全量同步（EWO 51/111 列、PAA、NCR 进度与费用）、主计划/D5 人工关联/科室归集与周报 PPT 联动。
- P2′：帆软 TIR 7 步全自动定时归档、定时保留期治理、≥14 天并行对账与 VSE-WebUI 正式下线。

---

## 二、六大不可妥协质量目标（Q1–Q6）

| 编号 | 质量维度 | 量化目标（硬指标） | 违反即判 Fail（阻断条件） |
| :---: | --- | --- | --- |
| **Q1** | **DLP 明文与数据持久性** | 全链路写库、建档、成品发布、文件复制 **100% 由 AI Pro 受管 `node.exe` 执行**；所有 `.sqlite`/`.xlsx`/`.html`/`.csv`/`.json`/`.md` 产物首 16 字节绝不含 `17da5fa01633cd9abc5b6cbf14aa1e33`；WAL 并发 100 事务 + ≥10 次三阶段 `SIGKILL` 强杀恢复后 `integrity_check=ok`、已提交事务丢失 = **`0`** | 托管 Python / PowerShell 直接写业务库或复制交付件；任意产出命中 DLP 容器头；强杀后丢已提交事务或损库 |
| **Q2** | **零锁号与安全边界** | 后台任务密码提交次数 = **`0`**；配置中严禁出现 `cookie-login` 或 `password`；遇 `401`/`403`/`302`/登录页立即持久化 `needs_reauth` 跨重启熔断；`B-1′` 对令牌目录严格只读（`0` 写入、`0` 刷新 `refreshToken`、`0` 触碰受控 Chrome Profile、遇 `v1:` 密文头立即 fail-closed）；跨通道（stdout/stderr/日志/SQLite/报告）敏感标记泄露 = **`0`**；路径穿越/重解析点/符号链接阻断率 = **`100%`** | 存在任何自动重试登录代码路径；重启后熔断失效；令牌原值进入日志或报告；未校验重解析点 |
| **Q3** | **严格零额度运行与外发控权** | 后台定时拉数/入库/算报/刷新看板唯一走 **AI Pro 原生脚本型自动化**（`summarizeWithAi=false` + 展开绝对路径），单次与连续运行模型新会话数 = **`0`**、Token 消耗 = **`0`**；邮件/飞书催办仅生成草稿/待确认载荷，真实外发人工确认率 = **`100%`** | 脚本自动化触发新建 AI 对话或耗 Token；命令串残留未展开 `$env:*`；未经人工确认自动发邮件/飞书 |
| **Q4** | **单一权威与口径确定性** | `D:\vse-aipro-runtime\vse_state.sqlite` 为唯一真源；`snapshots` 按 `source_system` 隔离（iBOM 与 TDC 禁止跨源互算日变化）；100 轮并发调度竞争重复写 = **`0`**、丢更新 = **`0`**、半发布 = **`0`**、同幂等键仅生效 `1` 次；批量台账提交必须校验 `base_revision` CAS（过期版本阻断率 = **`100%`**）并先输出行/字段级 Diff 预览；签署日报统计与 `r8.1` `vse_core` 口径逐单差异 = **`0`** | 出现多份 `vse_core` 副本分裂；跨源误算日变化；台账覆盖过期版本无冲突报错；统计数字与 `r8.1` 偏差 |
| **Q5** | **宿主适配与一线可用性** | 签署看板 HTML 最终 UTF-8 体积 **≤400 KiB**（409,600 B），外链 = `0`、`localStorage`/直下载 = `0`、CSP/SecurityError = `0`；明细伴随输出明文 `.xlsx`；批量台账模板默认导 **`.xlsx`**（若导 `.csv` 强制带 **UTF-8 BOM `EF BB BF`**，防 Windows Excel 中文乱码，入库兼容去 BOM 与含逗号/引号/换行 RFC4180）；动态探测托管 Python 路径（不写死小版本号）；彻底零 `Pi Extension` 依赖 | 看板超 400 KiB 或抽屉报错；Excel 双击台账模板中文乱码；硬编码 `python-core/<固定版本>` 导致 AI Pro 升级断流 |
| **Q6** | **工程卫生、兼容与可回滚** | `schemas/agent_cli_aipro_v1.schema.json` **零改动**；单包自包含且附 `MANIFEST.sha256.txt` 双向验真（脱敏联调包通过 `verify_sanitized_bundle` 零真实员工/业务数据泄露）；支持快照备份与一键回滚上一版运行目录；全量聚焦单测通过率 = **`100%`**、`flake8` = **`0`** 告警、`PROJECT_MAP.md --check` = **`0`** 漂移 | 破坏 v1 协议；脱敏包泄露真实姓名/车型/工号；发布包缺依赖无法在仓库外独立运行 |

---

## 三、分模块交付验收项（M1–M5）

1. **M1 单写核心底座**
   - 冷启动建库 + 重复执行迁移幂等；
   - 100 轮并发写（2 竞争者 + 5 读者）0 冲突/0 半发布，陈旧租约 `fence` 100% 拒写；
   - 10 次三阶段 `SIGKILL` 强杀恢复 `integrity_check=ok`、已提交事务 0 丢失；
   - 全链路写盘/复制经 OS CWD 固定 + `open('wx')` + `fsync`，无锁文件残留。
2. **M2 iBOM/TDC 签署日报与台账闭环**
   - 47 列 iBOM 原件与旧 TDC 原件分别入库且按 `source_system` 隔离，48 列汇总表 100% 拒识并给定向提示；
   - 同样本与 `r8.1` `vse_core` 对账逐单、人数、逾期天数、长周期疑似项差异 = `0`；
   - 看板 HTML ≤400 KiB 且通过无外链/无存储/无直下载静态门禁；
   - 784 行花名册导出 `.xlsx` 与 UTF-8 BOM `.csv` 后改 50 行，Diff 精准命中 50 行，过期 `base_revision` 100% 阻断并支持回滚上一版本。
3. **M3 零额度调度与协作联动**
   - 生成的 AI Pro 脚本自动化配置不含未展开 `$env:*` 或相对路径，显式 `summarizeWithAi=false`；
   - 模拟上游 `401`/`403`/`302`/登录页连续触发 4 次 + 重启 1 次：密码提交 = `0`，第 1 次即锁 `needs_reauth` 并保留上次有效快照与可读告警；
   - 邮件/飞书仅消费指定只读 `snapshot_id`，缺人工确认凭据严禁触发外发动作。
4. **M4 `B-1′` 只读令牌桥骨架**
   - 只读解析明文 `ecmTokens` / `connectorsUser` 元数据，操作前后原文件 mtime/sha256 零变化；
   - 遇 `v1:` AES-GCM 密文头立即返回闭集错误码 `E_TOKEN_ENCRYPTED_UNREADABLE` 并降级提示 `B-2`；
   - 静态扫描零写入、零 `refreshToken` 请求、零受控 Chrome Profile 路径引用。
5. **M5 统一打包与单目录部署**
   - 在仓库外完全独立的空目录解压安装包后，一键冒烟脚本 100% PASS（零缺件、零相对仓库依赖）；
   - 包内仅 1 份权威 `vse_core`（薄包装 Skill/WorkPackage 统一转发至单一 `vse_cli.mjs`）；
   - 脱敏联调包扫描零真实花名册、零个人工号/路径、零业务单号。

---

## 四、三道强制放行门禁（G1–G3）

### G1：开发机自动化门禁（代码合入前必过）
- 新增 P0′ 正/负向自动化测试 100% 通过；
- 既有 `r8.1` + TIR + Phase 0 聚焦回归全量通过（`0 failed`）；
- 仓库外独立短路径空目录解包 + AI Pro 受管 `node.exe` 完整冒烟通过 + `MANIFEST.sha256.txt` 100% 逐文件一致；
- `flake8` = 0 告警、`python tools/generate_project_map.py --check` = 0 漂移、`git diff -- schemas/agent_cli_aipro_v1.schema.json` 为空。

### G2：双视角只读复审门禁（合入后、发往公司终端前必过）
- 独立只读评审子智能体按 Q1–Q6 审查完整 `git diff` 与验证证据；
- P0 与 P1 级别缺陷数清零（`= 0`）；未在开发机实证的宿主行为必须标 `[UNVERIFIED]` 并移交 G3。

### G3：公司真实加密终端现场签收门禁（P0′ 正式验收放行）
1. 官方包解压至 `D:\vse-aipro-runtime`，`MANIFEST.sha256.txt` 100% 校验一致；
2. 真实浏览器直导 iBOM 47 列 `.xlsx` 端到端出报：`vse_state.sqlite` 首 16 字节 `53514c69…`（`isDLP=false`），看板 HTML ≤400 KiB、明文 `.xlsx` 明细（`50 4b 03 04`）及全套图表齐全，与 `r8.1`/VSE-WebUI 同期口径差异 = `0`；
3. AI Pro 工作区「预览」看板筛选正常、`.xlsx` 预览正常；导出 784 行花名册 `.xlsx`/BOM `.csv` 本机 Excel 打开中文零乱码，修改 3–5 行后 CAS Diff 入库与回滚正常；
4. AI Pro 原生脚本型自动化（`summarizeWithAi=false` + 绝对路径）完成立即运行 + 定时触发 + 关闭客户端过点重开 `misfire=fire_once` 补偿，确认新增对话 = `0`、Token 消耗 = `0`；
5. `vse_cli.mjs bridge-probe` 现场实测 `ecmTokens` `readable >= 1 / encryptedV1 = 0`，零改动原文件、零令牌泄露；
6. 邮件/飞书催办草稿产出正确，展示人工确认门禁、未确认前零外发。
