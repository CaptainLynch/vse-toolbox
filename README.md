# VSE Toolbox

> 状态：Active
> 读者：User
> 权威来源：运行入口、代码和测试；本文件只承担用户向导，不承担 Agent 代码地图
> 默认读取：按用户任务读取

VSE Toolbox 是面向 Windows 的工业/企业项目管理工具箱，以 **VSE-WebUI** 为主力本地工程工作台，提供 Aras/TDC/iBOM/帆软数据查询与导出、交付物状态管理、3D 单签署日报、定时归档、隔离的 Excel 自动化 Worker 以及无头 Agent CLI 能力。

## 运行形态

| 模式 | 启动入口 | 用途 |
|---|---|---|
| Web 工作台（主力） | `python webui.py` / `VSE-WebUI.exe` | 本地 Flask 插件化单页工作台（另支持 `vse_boot/` 双层/托盘启动器） |
| Excel Worker | `python tools/excel_worker_cli.py --help` / `VSE-WebUI.exe --excel-worker ...` | 独立子进程执行 Excel/COM 任务（与 Web 主进程物理隔离） |
| Agent CLI | `python webui.py --agent-cli ...` / `VSE-WebUI.exe --agent-cli ...` | 面向只读查询与离线出报的受控无头 CLI（契约见 `schemas/agent_cli_v1.schema.json`） |
| TDC 契约探测 | `python tdc_probe_main.py --help` | 受控的 TDC 接口诊断 |
| IDC AI Pro 离线运行底座（维护态） | `tools/aipro/runtime/vse_cli.mjs` | 面向企业加密终端的单目录受管 Node 运行时（`r8.1` / `P0′` 已冻结为只维护不扩张，详见 `docs/P0_DEPLOY_AND_ACCEPTANCE_GUIDE.md`） |

> 历史交互式终端 CLI（`main.py` / `VSE-Toolbox.spec`）已随 W15-01 正式下线。

生产环境使用 PyInstaller 打包的 **onedir 文件夹**（`VSE-WebUI.exe` + `_internal/` + `plugins/` + `SHA256SUMS.txt`），整个文件夹打成 `VSE-WebUI.zip` 分发，目标机无需安装 Python。Excel 自动化由同一个 exe 通过 `--excel-worker` 哨兵调起的独立子进程承担（进程边界不变，见 [docs/EXCEL_TASK_WORKER.md](docs/EXCEL_TASK_WORKER.md)）；部署、哈希校验、插件升级与排障步骤见 [docs/PRODUCTION_OPERATION_GUIDE.md](docs/PRODUCTION_OPERATION_GUIDE.md) 与 [docs/USER_GUIDE_STANDALONE_EXE.md](docs/USER_GUIDE_STANDALONE_EXE.md)。

## 插件体系

页面由宿主外壳（`web/static/host/`）加各个功能插件（`plugins/<id>/`）组成。新功能一律做成新插件，不往 `web/app.py` 和 `core/db_manager.py` 添加业务路由或数据代码；插件只通过 `host.context` 访问宿主服务，写接口一律过 `local_guard`。只改某个插件时可发已签名的 `.vsepkg`（`tools/build_plugin_pkg.py`），宿主、`core/`、`services/` 有变化时发整个 onedir 包。详见 [docs/PRODUCTION_OPERATION_GUIDE.md](docs/PRODUCTION_OPERATION_GUIDE.md) 第 7 节。

当前主线分支（`refactor/ux-v2`）内置 **11 个插件**（与各 `plugins/*/plugin.json` 一致）：

| 插件 ID | 名称 | 版本 | 作用 |
|---|---|---|---|
| `workbench` | 工作台 | `0.2.0` | v2 日常入口：今天 / 项目 / 报告 / 工具；旧技术向页面收进专家模式 |
| `project-overview` | 项目概览 | `0.1.4` | 项目状态概览、交付物明细、主计划维护、交付物详情、关注清单与自动同步向导 |
| `sign-daily` | 签署日报 | `0.8.0` | 3D 单签署进展「三图一表」日报：TDC/iBOM 双源、花名册归属、长周期复核、日变化、指定基线、本地报表/TXT/可选 Excel 代读、图表配色、复制正文与 `.eml` 草稿 |
| `scheduled-archive` | 自动归档 | `0.2.0` | 自动下载与留存（定时归档任务管理），支持数模 TDC+iBOM 双源与本地 iBOM 报表手工同步 |
| `deliverable-forms` | 交付物表单 | `0.2.1` | 六张交付物表单分析页（专家模式保留，日常入口收敛至交付物详情） |
| `excel-tasks` | Excel 文件处理 | `0.1.1` | Excel 批处理任务队列、白名单目录校验、Worker 启停与产物下载 |
| `system-query` | 系统查询 | `0.1.0` | Aras EWO（含 111 列官方工作簿导出）/ PAA / NCR 与 TDC 数模 / SOR / A 面交互查询 |
| `tir-report` | TIR数据简表 | `0.1.1` | 从帆软报表平台导出 TIR 数据简表，纯内存 50 列严格表头校验与当日熔断 |
| `sync-control` | 调度控制 | `0.2.0` | C4 执行槽持久化与租约边界、调度时刻与暂停设置 |
| `settings` | 设置 | `0.1.2` | 本地业务目录、高级维护参数、统一域账号会话与凭据保护、插件更新与版本状态 |
| `diagnostics` | 自检 | `0.1.0` | 专家模式只读系统状态自检与脱敏诊断包录制/导出 |

> 说明：并行演进分支 `feat/xiaomo-embed-and-milestone-plan` 正在开发第 12 个插件 `milestone_plan`（`0.1.0`，多轴里程碑主计划）与小莫（QwenPaw `1.1.15.9`）双回环全页嵌入模式，尚未合入主线，最新进度见 [memory/CURRENT_STATE.md](memory/CURRENT_STATE.md)。

## 能力概览

- **本地 Web 工作台（VSE-WebUI 主力）**：Flask + 原生 JavaScript 插件化外壳，日常视图与专家模式分层，内置统一任务中心与安全诊断录制；
- **SQLite 本地状态底座**：运行记录、CAS 乐观锁租约、配置变更审计与原子本地归档存储；
- **Aras ECM 集成**：EWO（含 111 列官方工作簿门禁异步导出）、PAA、NCR 审批进度/明细与费用归集解析；
- **TDC 与 iBOM 数模双源并行**：TDC 数模/SOR/A 面查询导出与契约探测，支持通过 `VSE_IBOM_DUAL_SOURCE` / `VSE_TDC_DATA_MODEL_RETIRED` 开关平滑叠加或切换至 iBOM 数模双源及本地 iBOM 报表手工导入（见 [docs/PRODUCTION_OPERATION_GUIDE.md](docs/PRODUCTION_OPERATION_GUIDE.md) 第 8 节）；
- **3D 单签署日报（`sign-daily 0.8.0`）**：支持在线快照与本地报表（`.xlsx` / `.txt` / 可选本机 Excel 代读），兼容 TDC 与 iBOM 47 列口径、花名册归属、长周期人工复核、多模式日变化基线（含指定本地基线备份）、自定义图表配色与 `.eml` 草稿；
- **帆软 TIR 数据简表（`tir-report 0.1.1`）**：原件导出与同日复用，内置纯内存 50 列 fail-closed 表头门禁与自动熔断；
- **隔离的 Office/Excel 自动化**：经独立子进程 `--excel-worker` 与 `pywin32`/`xlwings` 调用本机 Office，白名单目录防路径穿越；
- **Agent CLI 与 IDC AI Pro 维护态底座**：提供只读/离线无头 `--agent-cli` 与受管 Node 单目录离线运行时（`r8.1` / `P0′`，已冻结为只维护不扩张，VSE-WebUI 继续作为完整工程界面主力）；
- **凭据与安全边界**：Windows Credential Manager / DPAPI 凭据保护库、统一日志/接口脱敏及本机回环写保护（`local_guard`）。

外部系统查询需要企业内网和有效会话/凭据；离线测试仅使用本地合成数据，严禁将生产 Cookie、Token、密码或原始响应写入仓库。

## 快速开始

```powershell
# 安装依赖（Windows，Python 3.12 推荐，最低 3.9+）
python -m pip install -r requirements.txt

# 首次使用 pywin32 时按本机环境完成 COM 注册
python Scripts/pywin32_postinstall.py -install

# 启动 Web 工作台
python webui.py
```

默认 Web 地址为 `http://127.0.0.1:5000/`。写操作仅接受本机回环访问；不要把本地服务直接暴露到不受信任的网络。

### 免安装包构建（Windows onedir）

仓库带有 Windows 构建流水线 `.github/workflows/build-webui-bundle.yml`：使用 `tools/build_excel_bundle.ps1` 构建 onedir 包并做启动冒烟检查（版本接口、插件加载、`--excel-worker --help` 哨兵等），产出 `VSE-WebUI.zip` 上传至 GitHub Actions Artifacts。本机打包可执行：

```powershell
powershell -File tools\build_excel_bundle.ps1 -OutputDir dist\<标签>
```

## 代码与文档导航

- **Agent 代码地图**：[PROJECT_MAP.md](PROJECT_MAP.md)（生成文档，`python tools/generate_project_map.py --check` 校验）
- **Agent 协作与检索规则**：[AGENTS.md](AGENTS.md)
- **持久化记忆与当前前沿**：[memory/CONTEXT_MANIFEST.md](memory/CONTEXT_MANIFEST.md) · [memory/CURRENT_STATE.md](memory/CURRENT_STATE.md) · [memory/DECISIONS.md](memory/DECISIONS.md)
- **Web API 端点清单（生成文档）**：[docs/API_ENDPOINTS.md](docs/API_ENDPOINTS.md)
- **生产部署、插件升级与 iBOM 双源运维**：[docs/PRODUCTION_OPERATION_GUIDE.md](docs/PRODUCTION_OPERATION_GUIDE.md)
- **独立 EXE 用户手册**：[docs/USER_GUIDE_STANDALONE_EXE.md](docs/USER_GUIDE_STANDALONE_EXE.md)
- **签署日报使用手册**：[每日进展与配色使用说明](docs/manual/签署日报_每日进展与配色使用说明.md) · [本地表单生成流程](docs/manual/签署日报_本地表单生成流程.md) · [v2 审计与口径说明](docs/SIGN_DAILY_V2_AUDIT_20261003.md)
- **iBOM 切换评估与双源方案**：[docs/IMPACT_20261118_IBOM_SWITCH.md](docs/IMPACT_20261118_IBOM_SWITCH.md) · [docs/PLAN_20261119_IBOM_DMM_DUAL_SOURCE.md](docs/PLAN_20261119_IBOM_DMM_DUAL_SOURCE.md)
- **IDC AI Pro 离线部署与验收（维护态）**：[docs/P0_DEPLOY_AND_ACCEPTANCE_GUIDE.md](docs/P0_DEPLOY_AND_ACCEPTANCE_GUIDE.md) · [docs/AIPRO_ZERO_TO_ONE_DEPLOY_GUIDE.md](docs/AIPRO_ZERO_TO_ONE_DEPLOY_GUIDE.md)
- **核心架构参考**：[Excel Worker 契约](docs/EXCEL_TASK_WORKER.md) · [定时归档架构](docs/SCHEDULED_ARCHIVE_RUNNER_ARCHITECTURE.md) · [交付物同步架构](docs/SCHEDULED_DELIVERABLES_ARCHITECTURE.md)

目录结构、任务路由、生产模块职责和默认拒绝路径以 [PROJECT_MAP.md](PROJECT_MAP.md) 为准；不要通过扫描仓库根目录来替代地图导航。

## 协作说明

多 Agent 协作、Worker 运行时和持久化记忆规则以 [AGENTS.md](AGENTS.md) 为准。历史计划、会话交接稿和外部上下文快照仅用于特定任务，不是当前代码事实来源。
