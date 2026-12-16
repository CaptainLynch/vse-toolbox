# VSE Toolbox 生产环境独立可执行文件操作与测试指南

> 状态：Active
> 读者：Operator、Developer、Agent（生产部署和排障）
> 权威来源：当前 EXE 构建配置、运行入口和生产验收证据
> 默认读取：按生产运行或打包任务读取

本文档指导在**无需安装 Python 及第三方依赖**的 Windows 生产/预发环境中，部署、运行与测试 VSE Toolbox 的独立可执行文件（`.exe`）。

---

## 1. 交付工件清单与哈希校验

自 2026-10 插件化与单 exe 哨兵改造起，生产构建以 **onedir 文件夹**（由 `tools/build_excel_bundle.ps1` 构建并打成 `VSE-WebUI.zip`）交付，不再分发独立的 `VSE-ExcelWorker.exe` 或已下线的 `VSE-Toolbox.exe`：

| 文件 / 目录 | 架构 / 角色 | 说明 |
|---|---|---|
| `VSE-WebUI.exe` | Web 工作台主进程 + 哨兵入口 | 提供 Flask 本地工作台、REST API、任务调度；通过 `--excel-worker` 哨兵自调起独立 Excel Worker 子进程，并支持 `--agent-cli` 无头只读/离线入口 |
| `_internal/` | PyInstaller 运行时依赖目录 | 内嵌 Python 3.12 运行时与第三方依赖（请勿手动增删内部文件） |
| `plugins/` | 随包功能插件目录 | 内置 11 个插件（工作台、项目概览、签署日报、自动归档、交付物表单、Excel 处理、系统查询、TIR 简表、调度控制、设置、自检） |
| `SHA256SUMS.txt` | 安全校验清单 | 覆盖 onedir 文件夹内全部文件的 SHA-256 哈希指纹 |

> 如需在企业加密终端独立部署 IDC AI Pro 离线单目录运行时（`r8.1` / `P0′`，已冻结为只维护不扩张），请参见 [P0_DEPLOY_AND_ACCEPTANCE_GUIDE.md](P0_DEPLOY_AND_ACCEPTANCE_GUIDE.md)。

### 签名校验方法 (PowerShell)

在目标机器上校验工件完整性：

```powershell
# 进入解压后的 VSE-WebUI 部署目录并比对核心程序哈希
Get-FileHash -Algorithm SHA256 .\VSE-WebUI.exe
# 与同目录 SHA256SUMS.txt 对应条目逐字核对
```

---

## 2. 生产运行架构说明

```
┌────────────────────────────────────────────────────────┐
│                   浏览器 / 客户端                       │
└──────────────────────────┬─────────────────────────────┘
                           │ HTTP (http://127.0.0.1:5000)
┌──────────────────────────▼─────────────────────────────┐
│             VSE-WebUI.exe（插件宿主主进程）              │
│  - v2 工作台 / 11 个功能插件（含签署日报、TIR、自动归档）│
│  - SQLite 数据库状态机 (CAS 租约 & 乐观锁)             │
│  - ExcelWorker 进程控制器 (Loopback 同源保护)          │
└─────────────┬────────────────────────────┬─────────────┘
              │ --excel-worker 自调起子进程 │ 读写任务元数据
┌─────────────▼────────────┐ ┌─────────────▼─────────────┐
│ VSE-WebUI.exe            │ │     vse_toolbox.db        │
│   --excel-worker (子进程) │ │  (阶段/里程碑/任务/审计)  │
│  - 独立运行 / 轮询队列   │ └─────────────────────────┘
│  - 真实 Office COM / xlwings
│  - 白名单目录原子写操作  │
└─────────────┬────────────┘
              │ Headless 操作
┌─────────────▼────────────┐
│ Microsoft Excel (COM)    │
└──────────────────────────┘
```

**关键设计优势**：
- **COM 隔离**：Excel 崩溃或内存泄漏不会导致 WebUI 服务宕机。
- **零依赖运行**：内嵌 Python 3.12 运行时与所有依赖库，目标机无需配置 Python、pip 或环境变量。

---

## 3. 生产测试环境要求

1. **操作系统**：Windows 10 / Windows 11 / Windows Server 2016+ (x64)
2. **Office 环境**：Microsoft Office 2016 / 2019 / 2021 / Office 365（需已激活并可正常启动 Excel）
3. **网络要求**：
   - 本地 Loopback（`127.0.0.1`）访问权限
   - 若测试 Aras 爬虫：需连通企业 Aras ECM 网段
   - 若测试 TDC 爬虫：需连通企业 TDC 认证中心及系统网段
4. **权限要求**：普通用户权限即可（建议具备合规业务工作区目录的读写权限）。

---

## 4. 快速开始与操作流程

### 模式一：Web 桌面工作台模式（推荐）

1. **部署文件**：将整个 `VSE-WebUI/` onedir 文件夹解压至可写目录（例如 `D:\VSE-Toolbox\VSE-WebUI\`），请勿单独拷出 `VSE-WebUI.exe`。
2. **启动服务**：
   双击运行 `VSE-WebUI.exe`（或在终端执行）：
   ```cmd
   VSE-WebUI.exe
   ```
3. **访问界面**：
   打开浏览器访问：`http://127.0.0.1:5000`
4. **后台 Worker 联动**：
   在 Web 界面的「Excel 文件处理」模块一键启动/停止 Worker，`VSE-WebUI.exe` 会以 `--excel-worker` 哨兵自调起独立子进程。

---

### 模式二：独立 Worker 命令行运行

适用于批处理作业或受控命令行触发（复用同一 `VSE-WebUI.exe --excel-worker` 哨兵入口）：

1. **单次处理模式（run-once）**：
   ```cmd
   VSE-WebUI.exe --excel-worker run-once --db data\vse_toolbox.db --root business=D:\ApprovedExcel
   ```
2. **常驻轮询模式（run）**：
   ```cmd
   VSE-WebUI.exe --excel-worker run --db data\vse_toolbox.db --root business=D:\ApprovedExcel --poll-interval-seconds 5.0
   ```
3. **优雅停机**：在轮询目录下创建 `--stop-file` 指定的文件，或按下 `Ctrl+C`。

---

### 模式三：无头 Agent CLI 哨兵模式（只读 / 离线）

面向受控自动化或外部只读查询（遵循 `schemas/agent_cli_v1.schema.json`）：

```cmd
VSE-WebUI.exe --agent-cli --help
```

> 说明：历史 Rich 交互式终端 `VSE-Toolbox.exe`（`main.py`）已随 W15-01 下线，所有日常操作统一使用 Web 工作台。

---

## 5. 生产环境测试验收清单

请参照以下 10 项核心测试用例进行测试验收：

| 序号 | 测试场景 | 测试步骤与预期结果 | 状态 |
|---|---|---|---|
| **TC-01** | **独立启动验证** | 在未安装 Python 的干净虚拟机/机器上双击 `VSE-WebUI.exe`，控制台打印端口监听日志，`127.0.0.1:5000` 正常加载 Warm Cream 风格控制台。 | 待测 |
| **TC-02** | **安全目录白名单约束** | 提交源路径位于白名单外的任务，系统应直接拒绝，抛出安全越权异常（防止路径遍历与恶意重解析点攻击）。 | 待测 |
| **TC-03** | **同源双进程通信** | Web 界面点击“启动 Excel Worker”，检查任务管理器中成功以 `--excel-worker` 哨兵拉起第二个 `VSE-WebUI.exe` 子进程，状态卡片由 `stopped` 切换为 `running`。 | 待测 |
| **TC-04** | **Excel 任务 CAS 租约并发** | 同时向 SQLite 插入 3 个任务，Worker 应按顺序原子竞争 `lease_token` 并依序成功执行，无脏写或重复执行。 | 待测 |
| **TC-05** | **工件下载与哈希校验** | 任务执行完成后，在 Web 界面下载生成的 `.xlsx` 文件，对比下载审计日志中的 SHA-256 与文件实际哈希一致。 | 待测 |
| **TC-06** | **超时租约自动回收** | 人工结束 Worker 子进程（保留主进程）模拟 Worker 崩溃，等待租约超时后再次启动 Worker，检查遗留任务被标记为 `stale` 并按重试策略恢复。 | 待测 |
| **TC-07** | **Aras ECM 数据查询** | 在 WebUI 中输入 Aras 凭据，执行 EWO（含 111 列导出）/ PAA / NCR 查询，确认表格正确脱敏并可导出 CSV/XLSX。 | 待测 |
| **TC-08** | **TDC / iBOM 报表抓取与导出** | 执行统一域账号登录，拉取“数模设计审核”或“SOR 报表”（按需启用第 8 节 iBOM 双源开关），验证官方 XLSX 文件完整落盘在数据目录。 | 待测 |
| **TC-09** | **敏感凭据脱敏与 DPAPI** | 检查生成的日志文件、前端网络响应及数据库表，验证密码、Token、Session 等均被脱敏（`[REDACTED]`），凭据存入 Windows DPAPI 保险库。 | 待测 |
| **TC-10** | **优雅停机与资源释放** | 发送优雅停机信号（`POST /api/excel-worker/stop`），检查 Worker 在完成当前 Workbook 处理后正常释放 COM 对象并退出，无残留 `EXCEL.EXE` 僵尸进程。 | 待测 |
| **TC-11** | **WebUI 易用性与操作恢复** | 1. 顶栏实时分别显示 Aras/TDC 会话状态徽章，版本芯片显示真实版本（如 `开发工作区` 或 `独立运行包`）；<br>2. 模拟企业会话失效后执行查询，界面展示包含业务影响、下一步动作及折叠技术详情的错误卡片；<br>3. 点击“重新登录”弹出原位登录浮层，登录后保留原页面草稿与已有数据，显式点击“继续查询”即可恢复；<br>4. 设置页日常业务目录默认展开，低频维护参数安全折叠，保存时不丢失未修改参数。 | 待测 |
| **TC-12** | **第二阶段查询状态与任务反馈** | 1. Aras/TDC 查询返回 0 条记录时，界面展示明确的有效空结果提示卡片（保留筛选草稿，不显示难辨识的空白行）；<br>2. 曾有成功结果的查询若新请求网络失败，结果区保留历史数据并在顶部展示“保留上次查询成功的历史结果”提示条；<br>3. Excel 处理记录无任务或网络加载失败时，提示卡片说明重试操作与创建引导；<br>4. 定时归档记录读取失败时，明确提示“后台已产生的归档文件不受影响”，避免用户误判为归档失败。 | 待测 |

> **版本与测试状态说明**：当前主线已采用插件化 onedir 包（`VSE-WebUI.zip`，由 `tools/build_excel_bundle.ps1` 构建）；上述条目结合第 7 节插件更新与第 8 节 iBOM 双源运维作为生产真机验收基准。

---

## 6. 常见问题排查 (FAQ)

### Q1: 运行 `VSE-WebUI.exe` 提示端口被占用？
- **原因**：默认 `5000` 端口被其他本地服务占用。
- **解决**：启动时使用环境变量指定端口，或使用命令行参数调整。

### Q2: Excel Worker 执行任务时提示 COM 错误或未响应？
- **原因**：Excel 弹出了授权激活对话框、正在编辑模式中或有模态对话框阻塞。
- **解决**：
  1. 手动打开一次 Excel 软件，确保许可已激活并关闭所有“首次运行配置”提示；
  2. 检查任务管理器中是否有卡死的 `EXCEL.EXE`，使用 `taskkill /F /IM EXCEL.EXE` 进行清理。

### Q3: 提示 `Approved root directory not found`？
- **原因**：安全白名单机制要求任务文件必须位于预先批准的根目录映射下。
- **解决**：启动 Worker 时通过 `--root ID=PATH` 传入正确的目录映射，且确保路径在物理磁盘上真实存在。

---

## 7. 插件更新与宿主升级（2026-10 插件化之后）

自插件化重构起，WebUI 以 **onedir 文件夹** 交付（`VSE-WebUI/` 内含 `VSE-WebUI.exe`、`_internal/`、`plugins/`），同时打包成 `VSE-WebUI.zip`，经飞书分发。数据目录 `data/` 位于 exe 旁边（数据库、`plugin-updates/` 都在里面）。

更新分两种：

| 场景 | 交付物 | 谁来做 | 生效方式 |
|---|---|---|---|
| 只改了某个功能插件 | `<插件id>-<版本>.vsepkg`（已签名） | 同事在「设置 → 插件更新」导入 | 下次重启生效，失败自动回滚 |
| 宿主（`host/`、`core/`、`services/`、依赖）有变化 | 整个 `VSE-WebUI.zip` | 同事手工替换文件夹 | 替换后启动即生效 |

### 7.1 打包机：一次性准备签名密钥

```powershell
python tools/plugin_keys.py init D:\keys\vse-plugin-signing.pem --label "打包机 2026"
```

- 私钥只留在打包机（命令拒绝写到仓库内），**不得** 提交、不得通过飞书发送。
- 命令会把公钥追加到 `host/trusted_keys.json`；提交这个文件并重新构建一次宿主，此后的宿主才信任该密钥。
- 换密钥：先用新私钥 `init` 追加新公钥并发一版宿主，等所有同事升级后，再从 `trusted_keys.json` 删掉旧公钥。

### 7.2 发布插件包

1. 修改插件代码，并把 `plugins/<目录>/plugin.json` 的 `version` 调高（必须高于同事当前版本，否则导入会被拒绝）。
2. 打包：`python tools/build_plugin_pkg.py plugins/<目录> --key D:\keys\vse-plugin-signing.pem`，产物在 `dist/plugins/<id>-<version>.vsepkg`。
3. 把 `.vsepkg` 发到飞书群，并说明改了什么。

同事侧：打开「设置 → 插件更新」，选择文件，点「校验并导入」。导入时会校验签名、文件哈希、宿主接口版本；通过后显示“重启后生效”。重启 VSE Toolbox 后生效；不想要可以在重启前点「撤销」。若新版本启动失败，程序会自动切回上一版本（或随包版本），并在「最近操作」里记录原因。也可以随时点「回滚」，重启后切回。

### 7.3 宿主升级（手工替换 onedir）

1. 退出 VSE Toolbox（关闭浏览器页面和 `VSE-WebUI.exe` 窗口），确认任务管理器里没有残留的 `VSE-WebUI.exe` 主进程或 `--excel-worker` 子进程。
2. 把旧文件夹改名为 `VSE-WebUI.old`（不要删）。
3. 解压新的 `VSE-WebUI.zip`，得到新的 `VSE-WebUI/`。
4. 把 `VSE-WebUI.old\data` 整个移动到新的 `VSE-WebUI\data`。
5. 启动新的 `VSE-WebUI.exe`，检查：顶栏版本号已变；「设置 → 插件更新」里各插件为“运行中”；概览数据与升级前一致。
6. 运行一周无问题后再删除 `VSE-WebUI.old`。

说明：
- 若新宿主自带的某插件版本 **不低于** 之前通过插件包安装的版本，启动时自动改用随包版本，并在「最近操作」记录“程序升级后改用随包版本”。
- 数据库 schema 版本保持 14，新增的表与列都是增量的；回退到旧宿主不会因版本号被拒绝。

**回退**：退出程序，把新文件夹改名为 `VSE-WebUI.bad`，把 `VSE-WebUI.old` 改回 `VSE-WebUI`，再把 `data` 移回去，然后启动。

> 演练状态：上述流程尚未在公司电脑上实测。首次正式升级前请按 7.3 完整演练一次，并在此处记录日期和结果。是否引入 tufup 做自动更新，等演练后再决定。

## 8. 数模设计审核流程 TDC + iBOM 双源（2026-11）

背景与设计见 `docs/PLAN_20261119_IBOM_DMM_DUAL_SOURCE.md`。切换期老单在 TDC 走完、新单进 iBOM；
定时归档「数模设计审核报表」（`tdc_data_model`）可以同时取两边，按流水单号合并成一份快照。

### 8.1 开关（Windows 用户环境变量，改完需重启 VSE Toolbox）

| 环境变量 | 取值 | 作用 |
|---|---|---|
| `VSE_IBOM_DUAL_SOURCE` | `1` 开启 / 不设或 `0` 关闭（缺省关闭） | 开启后，数模归档在 TDC 取数完整之后，用同一份域账号登录 iBOM、导出「数模设计审核流程报表」并合并。关闭时行为与改动前完全相同 |
| `VSE_TDC_DATA_MODEL_RETIRED` | `1` 退出 TDC（仅在上一项已开启时生效） | 数模归档不再登录 TDC，只取 iBOM。退出条件：TDC 不再接收新单，且 TDC 在途单全部已完成或已废弃 |

设置方法（PowerShell，当前用户）：

```
setx VSE_IBOM_DUAL_SOURCE 1
```

关闭：`setx VSE_IBOM_DUAL_SOURCE 0`，然后重启 VSE Toolbox。

**开启前**：先在有 Python 的内网电脑运行 `python tools/ibom_login_check.py`，用真实域账号确认 iBOM 登录、计数和报表导出都通过（只登录一次、失败不重试）。

### 8.2 运行规则

- 任何一侧取数失败或不完整（iBOM 登录失败、报表表头不符、报表单据数与 iBOM 总数不一致、筛选条件在 iBOM 侧无法等价套用）：**本次不发布快照**，归档运行显示「需关注」，签署日报等页面继续使用上一份完整快照。
- iBOM 登录失败**不会重试**（统一身份认证错 3 次锁号）。
- iBOM 侧只能等价套用这些归档筛选：科室（`section`）、项目车型（`projectModel`，忽略大小写）、申请日期、实例号（iBOM 单没有实例号，取 0 张）。其他筛选键有值时 iBOM 侧判为不完整。
- 每张单只取一边的全部行；两边都有同号单时优先取未废弃的一边，都有效取 iBOM，并记入快照来源报告与诊断。
- iBOM 报表原件随每次运行归档（类型 `ibom_official_xlsx`；手工导入为 `ibom_manual_report`）。

### 8.3 iBOM 自动抓取不可用时：手工导入

「自动归档 → 数模设计审核报表」任务卡片 →「用本地 iBOM 报表同步」：选择 iBOM 导出的「数模设计审核流程报表」，填数据日期，点「上传并同步」。

- 文件受终端加密时，用 Excel 打开后「另存为 → Unicode 文本 (*.txt)」再上传。
- 上传即校验；通过后立即同步一次（这次用上传的文件代替 iBOM 自动抓取，TDC 侧照常在线抓取）。
- 暂存的文件 30 分钟内有效、只用一次。

签署日报的「本地导入」也接受 iBOM 报表（.xlsx / .txt；第一列为「序号」）；iBOM 单的应签/已签/未签按角色列人次计算，与 TDC 口径一致。
