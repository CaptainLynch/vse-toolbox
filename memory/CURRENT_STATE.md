# Current State

> 本文件受 40KB 上限约束（AGENTS.md 上下文治理）。恢复状态先读「当前前沿」，不要通读全文；更早条目在
> [2026-11-17 归档](archive/CURRENT_STATE_ARCHIVE_20261117.md) 与 [2026-10-23 归档](archive/CURRENT_STATE_ARCHIVE_20261023.md)。

## 当前前沿（2026-12-03 · feat/company-ai-agent · IDC AI Pro r8.1 工作包宿主对齐、OOXML 包根解析与发布原子加固——双包解包冒烟通过，真实 TDC/双源与宿主联调待授权终端签收）

**分支与里程碑状态**：分支 `feat/company-ai-agent`（`r8.1` 源码提交 `87feab2`，前序 `r8` 基线 `1d0f49f` / `80fbd8f`）。针对官方新建 IDC AI Pro 导出工作包 `digital-model-review-export`（v1.0.0）完成 Codex Astra 架构裁决（采纳**路线 A**松耦合交接 Stage 1 原始 47 列导出件、否决路线 C 兼容 48 列汇总表、暂缓路线 B 直到 `C1-5c` 签收），落地 `r8.1` 小步加固并完成 Astra Round 1–6 六轮独立代码与安全复审。注：Round 7 仅移除 Round 6 唯一剩余的非原子 `wx` 回退分支并补 `ENOTSUP` 回滚与重试回归，送审时 Codex OpenAI 账户触达使用额度上限（提示 16:17 重置），按 `AGENTS.md` 严禁静默切 provider/profile，主控已完成逐行审计、18 文件全量回归与双包解包冒烟放行。**当前交付状态（两层诚实签收）**：
- **已验证**：`r8.1` 内部生产包与纯脱敏联调包均完成空目录解包、205/205 文件双向 `SHA256SUMS.txt` 校验、3× `vse_runtime.mjs` / `xlsx_preview.py` 逐字节一致、`verify_sanitized_bundle` 防泄漏全扫描及完整 `run_prod_smoke.ps1` 必测 **19 PASS / 0 FAIL**；前序 `r7`（`474c7f1`）已由用户在生产终端完成真实 iBOM 报表导出、分析与出图验证；
- **待签收**：`r8.1` 真实公司授权终端上的 **TDC 连接器导表核验（`C1-4d`）、真实 TDC+iBOM 双源 8 件套生成、`C1-4b` 真实加密样本与 `C1-5c` WorkPackage 宿主实机联调** 尚待现场授权终端签收。

**`r8.1` 核心落地（`87feab2`，`v1` Schema 零改动；完整保留 `r8` 双源合并/外置配置/零额度手操工具能力）**：
1. **WorkPackage 宿主协议对齐与安全交接**：
   - `tools/aipro/workpackages/vse-sign-daily-digest/workpackage.json`：7 项 `deliverables[].path` 去除 `output/` 前缀与实际落盘文件名严格对齐；`stages[0]` 显式声明 13 项 `inputs` 表单字段（含双源与基线槽位）；
   - `extract_sign_run.mjs` / `render_sign_run.mjs`：通过严格 `buildRoleOutputs()` 核对 role/fileName/bytes/sha256 后写出 `outputs[role] = absPath`、标量迁至 `metrics`、保留 `artifacts`；单次有界读入请求（复用 `readLocalFile` 严格 2 MiB 预算与快照复核）并经 `--request -` stdin 管道传 Python 消除 Node+Python 双读串单 TOCTOU；
   - `services/agent_cli/aipro.py`：支持 `--request -` 有界 2 MiB stdin 与安全 `candidateDir` 相对 `priorArtifacts[].path`（拒绝 `..`/`.`/盘符相对/前导斜杠/符号链接/重解析点，保持 `stageId`/`sha256`/`runId` 严校验且禁止扫目录）；
   - `validate.mjs` / `selftest.mjs` / `run_prod_smoke.ps1`（`C1-5a-st`）与两份指南同步覆盖上述契约与双工作包松耦合交接规范（零涉密/零具体车型代号）。
2. **OOXML 包根关系解析与 48 列汇总表精确识别**：
   - `services/xlsx_preview.py`：`_relationship_target()` 支持 OPC 包根 `/xl/...`（修复标准 `openpyxl` 47/48 列工作簿被误拒为越界），`_read_sheet_names_and_paths()` 对缺省/空 `name`/`r:id`/`Target` fail-closed 返回 `REASON_CORRUPT_ZIP`；新增 `read_xlsx_header_row_bytes(max_columns=48)` 全行扫描首行（含无缓存 `<f>` 公式节点防漏检）；
   - `services/agent_cli/aipro_dual.py`、`verify_ibom_connector_xlsx.mjs`、`vse_local.mjs`：仅在首行严格匹配 48 列汇总表头时保留原 `21 / invalid_table` 错误码并附加定向提示（要求交接 Stage 1 `batch-export` 原始 47 列文件，绝不按文件名猜测）。
3. **双目录发布原子性与超时强杀恢复加固（`tools/aipro/vse_runtime.mjs`）**：
   - 取消磁盘锁文件，主进程通过 OS 进程 CWD 句柄（`process.chdir(candidateDir)` + `lstatSync('.')` 核对）固定 `candidateDir`（Windows NTFS `SetCurrentDirectory` 无 `FILE_SHARE_DELETE`，POSIX `.` 绑定原 inode）；
   - 当 `--result` 位于独立目录时，主进程持续固定 `candidateDir`，子进程（`vse_runtime.mjs --publish-result-pinned`，4 MiB 有界 stdin）同时以独立 OS CWD 固定 `result.dir`；子进程在唯一 UUID 暂存文件 `.vse-res-<uuid>.tmp` 中写盘并提前无缓冲上报 `CREATED_TMP:<dev>:<ino>`，经唯一原子路径 `linkSync` 转正为 `result.name`（拒绝覆盖、无半截暴露，硬链接不可用直接 fail-closed 回滚）；若子进程遇 30s `ETIMEDOUT` 或异常终止，父进程先回滚候选目录再按 `(dev, ino)` 精准回收 `result.dir`（绝不误删已有 `result.json`），两目录零残留且原请求可直接重试。

**本轮验证证据（2026-12-03，`87feab2`）**：
- **仓库自动化验证**：18 个测试文件全量聚焦回归 **`533 passed, 0 failed`**（286.45s，`.runtime/r8.1-round7-pytest.log`）；`flake8` **0 警告**；`python tools/generate_project_map.py --check` **0 漂移**；`git diff --check` **0 告警**；`git diff -- schemas/agent_cli_aipro_v1.schema.json` **为空**。
- **双 `r8.1` 分发包（均经空目录解包、205/205 文件双向 `SHA256SUMS.txt` 校验、3× 核心文件逐字节一致、`run_prod_smoke.ps1` 必测 19/19 PASS / 0 FAIL / 可选 4 SKIP，临时目录 `.runtime/verify-r8.1` 已清空）**：
  - 内部生产包（**仅限授权终端**）：`dist/aipro-prod-test/vse-aipro-deploy-20261203-r8.1.zip`（`1,153,115` B，SHA-256 `719321b8c2077bb38d6cfb51a35c3d1016b4826fab08f29f9590e1581eb89e3c`；3 份 `vse_core` `roster.csv` 各 785 行 = 表头 + 784 数据行；冒烟日志 `.runtime/r8.1-smoke-internal.txt`）；
  - 纯脱敏联调包（可交 AI Pro 产品侧）：`dist/aipro-prod-test/vse-aipro-partner-sanitized-20261203-r8.1.zip`（`1,136,933` B，SHA-256 `19ff88329021a15a562a4e9f4ee219ac793d64b6967db150b7347dc7b2cff2a6`；3 份 `vse_core` `roster.csv` 各 6 行 = 表头 + 5 合成行且通过解包 `verify_sanitized_bundle`；冒烟日志 `.runtime/r8.1-smoke-sanitized.txt`）。
- **前序基线参考**：`r8`（`1d0f49f`）完成双源合并 + 外置只读配置 + 零额度 `vse_local.mjs` / `手操出日报.bat`；`r7`（`474c7f1`）已在用户生产终端实测真实 iBOM 导出、分析与出图可用。

**仍未闭环项（不得写成通过）**：
1. **公司授权终端 `r8.1` 真实 TDC 与双源生产表单实测（`C1-4d` + 双工作包松耦合交接 Stage 1 原件 + 零额度双击 `手操出日报.bat` 8 件套验证）**：待在授权终端签收；
2. **`C1-4b` 真实终端透明加密 `.xlsx` 阻断复测**：仍需现场真实加密样本补验 `exit 13 / protected_workbook`；
3. **WorkPackage 宿主实机调度（`C1-5c`）与宿主不可伪造回执（`IDC_AI_HUMAN_RECEIPT_KEY`）**：需用 `vse-aipro-partner-sanitized-20261203-r8.1.zip` 与 AI Pro 产品侧联调（含实测宿主解析 `outputs[role]` / `deliverables` / `priorArtifacts`）；
4. **可选补签**：Codex Astra Round 7 终审于 14:01 遇 OpenAI 额度上限（16:17 重置），16:17 后如用户需要可只读补跑一轮正式 `VERDICT: PASS` 留档（无需改代码）。

**下一步优先顺序**：
1. **公司授权终端直测 `r8.1`（P0）**：解压 `vse-aipro-deploy-20261203-r8.1.zip` 至本地普通目录，先按指南配合官方导出工作包仅交接 Stage 1 原始 47 列文件，执行 `run_prod_smoke.ps1 -TestRealIbomXlsx <真实iBOM.xlsx> -TestRealTdcXlsx <真实TDC.xlsx> -RealProject "<完整项目名>"`，并双击 `手操出日报.bat` 验证零额度 8 件套出报；
2. **对外产品侧联调（P0）**：将 `vse-aipro-partner-sanitized-20261203-r8.1.zip`（含 `.sha256`）交 AI Pro 产品侧完成 `C1-5c` WorkPackage 宿主实机调度与人机回执密钥联调；
3. **合入准备（P1）**：现场补齐 `C1-4b`、`C1-4d` 与 `C1-5c` 实测后，整理合入主干。

---

## 历史前沿（2026-11-17 · refactor/ux-v2 @ 3fccb24，仅作前序基线参考）

**仓库状态（本轮实测）**：分支 `refactor/ux-v2`，HEAD `3fccb24`（`chore(sign-daily): 审计收尾——更新去掉部署授权后过时的注释`，
2026-11-17），upstream `origin/refactor/ux-v2`，**0 ahead / 0 behind**（本轮由 `d4aecc0` 快进 3 条）。
工作树已跟踪改动仅为 memory 下的文档改动，另有若干未跟踪临时路径；两者都是临时状态，不在此逐条记录。
近 7 条提交：`3fccb24` 审计收尾（只改注释口径）→ `4aa3d92` 0.7.1（代读去掉部署授权门槛、加密提示给两条出路）
→ `39fca89` 使用说明 + 22 张截图 → `d4aecc0` 0.7.0 → `6bf6edc` 审计修复（未来数据日期/口径命名/文件日期提醒）
→ `e56337b` 0.6.0（图表配色 + 每日进展）→ `899f560` EWO 回滚静默工具改严格回滚。`a0b0a1b` 四主题集成
（部署自检 / EWO / 签署日报 / 诊断 + 共享路由与 API 契约）仍是 HEAD 祖先；**没有比 `3fccb24` 更新的相关提交**。
0.6.0 / 0.7.0 / 0.7.1 的代码已在 Git；签名包与真实终端部署状态仍需核实，不作为已发布结论。

**本轮同步做法（2026-11-17，可复用）**：本地把本文件整篇重写、上游只加了 4 行，`git merge-file` 必然冲突；
改为保留本地正文、按上游事实语义补写（0.7.1 段 + 版本/证据/下一步/地图指纹）。先把原字节备份到工作树外临时目录，
再把这一个文件临时还原成当前 HEAD 版本后 `git merge --ff-only`，成功后写回候选字节——**不用 stash、不 reset、不暂存**
（此前 stash apply 超时留下的冲突就是这么来的）。

**代码在 Git（已确认，不再标「未提交」）**：此前 2026-11-10～11-12 记为「未提交」的三条签署日报链路（本地报表导入、
TXT 导入 0.4.0、Excel 代读 0.5.x）、EWO 111 列导出批次 1–6、诊断 recording 与部署自检，均已由 `a0b0a1b` 提交进
`refactor/ux-v2`；0.6.0 / 0.7.0 / 0.7.1 依次落在其后。插件清单 `plugins/sign_daily/plugin.json` 现为 `version: 0.7.1`，
描述已含本地导入日变化、指定基线文件、TXT、可选 Excel 代读（页面勾选即可，不再需要部署授权文件）、图表配色。
**「未提交」只应理解为当时的记账口径，不能当作现在的状态**；0.6.0/0.7.0/0.7.1 已进 Git，签名包与真实部署是否完成仍需核实。

**0.6.0 / 0.7.0 / 0.7.1 在代码里的落点**（`plugins/sign_daily/`）：
① 图表配色 `chartColors`（三图各 `bar`/`special`，只认 `#rrggbb`，默认值与 `chart.js` 的 `PALETTES` 由测试钉住一致），
页面四套预设 + 自定义取色，改色只在前端用已加载的 `result.charts` 重画，预览/正文/图片/.eml 共用同一张图；
② 本地导入日变化 `ManualBaselineStore`（迁移版本 5，自有表 `{prefix}manual_baseline_meta` / `_rows`），
优先级「本次指定 > 固定 > 自动」，指定/固定不受最长间隔限制、不可用时不回退自动，`rules.daily_progress` 按流水单号逐单对比
（待签人数 = `required - signed`），进展段仅手工模式渲染；路由 `GET manual-baselines`、`POST manual-baselines/pin|unpin|delete`；
③ 指定基线文件 `BaselineFileStore`（迁移版本 6，单行表 `{prefix}manual_baseline_file`）：上传或粘贴任意本地完整路径
（不限扫描目录；只读 `.xlsx`/`.txt`，有大小上限），当场按官方表头校验，通过后把**原字节**备份到插件数据目录
`baseline-backup/`（服务端生成文件名、原子写、只留一份），对比永远读备份；原文件不在或被改只提示并照常对比，
备份也没了才不显示每日进展且不回退自动；`FileBaselineAdapter` 把备份包装成「那一天的全量快照」，`compose` 未改；
与「固定某天」互斥，本次临时指定日期仍优先；路由 `GET/POST manual-baseline-file`、`POST manual-baseline-file/clear`，
含本机路径的 GET 同样过 `local_guard`，正文（会被复制发出）不带本机路径；审计时去掉了按重解析点属性拒绝
（OneDrive 按需文件会被误挡），只按句柄类型判断；代读开着时读的是备份目录里的那份（有用例断言不是原文件）。
④ 同日审计 `6bf6edc`：`/import-form` 拒绝晚于今天的数据截至日期（钩子 `_import_today`；手填未来日期会触发基线保留期清理
删旧基线，并让之后的导入全判旧数据）；进展首句改称「总签署率（已签/应签）」以区别汇总段的「会签签单率」；
所选文件修改日期与填写日期不同日时页面提醒（`fileDateHint`，只提醒不改日期）。
⑤ **0.7.1（2026-11-17）去掉部署授权文件门槛**：`excel_proxy.py` 不再读运行目录的 `deploy_flags.json`，代读只由页面开关
`excelProxyEnabled`（默认关）加「本机有 Excel 组件」决定；状态枚举改为 `ok` / `disabled` / `excel_unavailable`
（`not_authorized`、`authState`、`deploy_authorization` 全部删除），`static/report.js` 只在 `status === "excel_unavailable"`
时禁用勾选。代价见 `DECISIONS.md` 2026-11-17：原设计把代读与 IT 授权记录绑定（DLP 视角＝借受信进程输出内容），
这层现在不由程序强制，是否合规由使用者负责；代读本身的约束不变（只读扫描目录、不解密、不产生明文文件）。
页面导入遇到受终端加密的 xlsx 且本次没走代读时，`backend.py` 用新文案 `ENCRYPTED_PAGE_TEXT` 给出页面上的两条出路
（Excel 另存为 Unicode 文本再导入 / 勾选代读后把文件放进扫描目录再点「扫描目录」，上传入口不代读）；
共用文案 `IMP.ENCRYPTED_TEXT` 与离线 CLI 不变，代读开着但读失败时保持原文案、由页面补那条原因。
`importer.source_from_excel` 的说明补上「路径也可是插件数据目录里的基线备份」。

**验证证据（提交记录口径，本轮未复跑）**：0.6.0 提交时签署日报 10 个测试文件 358 passed / 3 skipped / 1 failed，
审计后 360，0.7.0 后 **386 passed / 3 skipped / 1 failed**，0.7.1 后 **383 passed / 3 skipped / 1 failed**
（去掉授权相关用例、补了加密提示用例）；唯一失败 `test_import_scan_rejects_dir_outside_roots`
在改动前同样失败（Linux 无 `C:/Windows`，得到 `E_DIR_MISSING`）。两轮均在 Linux 容器内用 Chromium 实走
（连续两天导入→自动对比→进展段→预设换色重画；指定基线→对比→原文件改名→备份删除四种状态），无控制台错误；
提交时 `generate_project_map.py --check` 通过、改动文件 flake8 无新增告警。当前工作树已有 15 条基线文件聚焦用例
（`tests/test_plugin_sign_daily.py`，含加密 xlsx 经代读读备份的 monkeypatch 用例）。**这些是历史记录，不是本轮实测**。

**仍未验证（不得写成通过）**：Windows 真机上的 0.6.0/0.7.0/0.7.1 验收（0.7.1 起真机只需在页面勾选代读，
不再需要授权文件）；真实加密终端里 Excel 代读**读插件数据目录备份**是否被
代读路径限制拒绝；UNC 路径与 OneDrive 按需文件；`tools/sign_daily_local_report.py` 的 docstring 仍写「与插件手工导入同一契约」，
但 CLI 不算日变化，**口径待修**；0.6.0/0.7.0 的 `.vsepkg` 打包与全量回归；浏览器真点击。

**下一步（唯一优先，Windows 真机）**：① 全量回归 `python -B -m pytest -p no:cacheprovider tests -q -rs`（历史耗时约 680–790s）；
② `python tools/build_plugin_pkg.py plugins/sign_daily --key <Ed25519 私钥 PEM>` 出 0.7.1 签名包（该工具必须给 `--key`，
私钥由 `tools/plugin_keys.py init` 生成；`dist/plugins` 为默认输出）；③ 部署到真实终端，按顺序验：指定基线文件（路径 + 上传两种）、
加密 xlsx 代读读备份、TXT 与代读两条老路、浏览器点击；④ 通过后再打 host onedir zip 并跑 `tools/build_deploy_manifest.py`。
失败时带回 reason / colIndex / 页面显示的扫描路径，不要只报「找不到文件」。

## iBOM 新系统切换影响评估（2026-11-18，只评估未实施；已过一轮独立评审）

**产物**：[`docs/IMPACT_20261118_IBOM_SWITCH.md`](../docs/IMPACT_20261118_IBOM_SWITCH.md)（DSH 初稿 + Claude 独立评审修订，
§10 为 14 条勘误）；证据在本地 `.runtime/ibom-impact/`（不入库）。**原始 HAR 不止含有效 `usertoken`，
`fwPlatform/parameter/findAll.api` 的响应还有 SFTP 口令、数据仓 appSecret/appKey 等集成配置值——该文件禁止入库/外发。**
本轮未改任何生产代码。

**输入**：iBOM《工程领域》与《数模设计审核流程》两本手册 + 实网 HAR（2026-11-18 11:48–12:04Z，242 条 / 59 接口 / 单账号）。

**已确证**：① 数模审核是变更单 `DMM`（单号 `3D-xxxxxxxx` = PDM `styNumber`），列表 `change/smartQuery`（实测 35 行 / 34 字段，
`projectName` 实测 `E262S`/`F620S`/`CF810P`）与导出 `partDigitalModelChange/exportReport.api` 传输可用，但**导出 xlsx 在 HAR 里
已被文本化损坏、不可恢复，列未见**；② 平台契约与 TDC 完全不同（`state` 字符串信封 + `x-g-process-result` 头、偏移分页、
行容器 `data.content`、`x-content-md5`）；③ EWO（`ECO`）全链路 12 接口实测；④ **PAA 存在**（MBOM 模块，权限点含查询/新增/维护/发布/导出）；
⑤ 当前账号**无 SOR**（440 权限点 / 212 菜单 / 1893 字典 / 59 接口均无）——单账号结论，不能外推为"系统没有"。

**评审改正的四处（原 DSH 判断已被推翻，勿再沿用）**：
- **粒度**：不再说"旧零件级 / 新单据级是最大口径风险"。新系统有零件数模列表页签，关联后可还原同形状行；风险降级为"接口未抓到"。
- **签署矩阵**：手册的人员列与 `plugins/sign_daily/rules.py` 的 `COUNTERSIGN_COLUMNS`（18 个）**逐字一致**，
  审批角色 4 列对应 `APPROVAL_COLUMNS`，只是「主任工程师」改称「申请人组长确认」。要重写的是阶段判定、加签与计数自算，不是整列重定义。
  残留未定：手册 §6.2 文字写"21 个人员列"却列了 22 个名字（26×22 的口径），**以界面为准**。
- **签署状态**：签署栏设计上**只存人不存状态**；状态在「会签校对」节点的任务上（已完成拆逐人 `FINISHED`，进行中为单个 `PENDING` 挂多 owners）。
  "已签=FINISHED / 未签=PENDING owners"是 EWO 样本上的推论，对 DMM 未验证。
- **鉴权**：不再说"SSO-only、可能只能半自动"。平台参数 `CHOOSE_LOGIN_METHOD=NORMAL_LOGIN`（存在本地账号）、
  `SSO_CHECK_URL=/fwPlatform/ssoAuth/login.api`、`USER_SESSION_MAX_INACTIVE=1440`；无人值守正路是**申请 iBOM 本地服务账号**。
  **硬约束：`USER_PASSWORD_LOCK_NUMBER=3`、`USER_PASSWORD_UNLOCK_INTERVAL=0`——密码错 3 次锁号且不自动解锁，登录逻辑绝不重试。**
  另：HAR 里"0 Cookie"不成立（Chrome 脱敏导出把 Cookie/Set-Cookie 剥掉了，且首个成功的 `checkToken` 未带 `usertoken` 仍换到 token）。

**已否定的路线**：用 `relationProcId`（14 位、PDM 侧 ID）查 iBOM 流程；假设 iBOM 报表能出 47 列同序工作簿并直接复用
`tdc_official_rows` 门禁（表头未见前不算复用前提）；从 HAR 恢复导出 xlsx。

**我这边补充的一条**：`E262S` / `CF810P` 这类 `projectName` **不会被** `services/data_model_attribution.normalize_vehicle` 归一
（只认 `^F\d{3}S` 与 `^\d{3}S`），会原样落进 `vehicle` 维度——项目件/架构件二分不会错，但车型维度与历史 F 系列不同构，切源前要扩正则或改取值口径。

**代码边界**：只换 3 处（`services/tdc_crawler.py`、`services/tdc_auth.py`、两个连接器的 TDC 分支）+ 前端 2 处硬编码主机；
契约层、`pagination_integrity`、TXT 导入、导出缓存、三个 `data_model_*` 本地语义模块可留。波及 11 条 `/api/tdc/*` 路由、26 个测试文件、4 个 spec。

**下一步**：阶段 0A 技术取证（草稿/审批中/已发布三张 DMM 详情抓包、直接另存报表 xlsx、SSO 跳转链、两账号 `totalCount`、
iBOM 单号与 TDC 快照交集）；阶段 0B 向 IT 确认服务账号、SOR 去向、Aras（EWO/PAA/NCR）是否同期下线、切换日期与并行期。

## 签署日报累积事实（2026-11-10 ～ 11-16，均为已入 Git 的设计口径）

- **本地报表导入（2026-11-10）**：`POST /import-form`、`/import-scan` + `importer.py`（NullStore + ReadOnlyStore，零写库）；
  扫描目录只认 mtime 最新的一份，不合格/并列/隐藏/写入中一律人工处理**不退回**；令牌绑内容 sha256；
  手工模式 `.eml` 409，正文首行带来源声明（经 HTML 转义后才进正文）；CLI `tools/sign_daily_local_report.py`（`--file/--dir`）。
  两轮子智能体 + 3 轮 astra-high 审计，P0/P1 全修；当时全量 4298 passed / 689s。
- **TXT 导入（2026-11-11，插件 0.4.0）**：页面上传 / 扫描目录 / CLI 三处都认 `.txt`（UTF-16、UTF-8 带 BOM、无 BOM 的 GBK；
  严格解码 + `csv.reader(delimiter=TAB, strict=True)`）。xlsx 与 TXT 在签署日报里共用**逐字表头**（不 strip、不归一，
  缺列/多列/错位都拒绝；只有行尾整格为空不算一列），其他调用方的 `read_official_tdc_rows` 默认行为不变。
  上传与扫描全程内存解析、零临时文件（`FormDataParser` + 内存流工厂，绕开 Werkzeug 500KB spool）。
  新码 `E_TEXT_INVALID`，新 reason `text_encoding` / `text_malformed`。当时证据：新增 `tests/test_sign_daily_txt_import.py`
  58 passed；全量 4395 passed / 7 skipped / 719s；B 真实样本经 `POST /import-form` 的 xlsx / Unicode TXT / ANSI TXT
  三份响应 32 个顶层字段（含最终 html、text）全等，CLI 三份 Markdown 各 63 行同哈希；A 仅两份 TXT 互比一致
  （源字节按设计仍被拒）。发布物 `dist/signdaily-txt-20261111/VSE-WebUI-2.5.0-signdaily-txt.zip`（43.1 MB，
  sha256 `f4972e07…164b`，MANIFEST 168 文件；冻结 exe 实测 `manifest_ok=true`、11 个插件 loaded）。
  未做：真机确认「TXT 对 VSE-WebUI.exe 是明文」、冻结包内 HTTP 导入端到端、CLI onefile 重打、独立评审
  （DSH 工作流 `wf-ded9f3dd…` 仍 blocked，当时只有实现者自查）。
- **Excel 代读＝第 1 期（2026-11-12，插件 0.5.x）**：加密 `.xlsx` 放进扫描目录，由一次性子进程
  （`VSE-WebUI.exe --sign-daily-read-child`）让独立 Excel 只读取数，经 stdout 帧管道回内存；不解密、不剥头、不落文件。
  两层开关（运行目录 `deploy_flags.json` + 插件配置 `excelProxyEnabled`）**不许改**（历史口径；0.7.1 于 2026-11-17 按所有者要求
  去掉授权文件那层，见上「0.7.1 在代码里的落点」与 `DECISIONS.md`）。**授权口径（用户 2026-11-12 交接文档）**：
  IT 口头允许用本地 Excel 并允许自动化调用，`authRef` 已填，**不要再向用户要授权流程**（同日较早消息曾说 IT 不同意，
  以后到的这条为准；有疑问先问用户）。真机事实：探针 375×47 `headerMatch=true` 8.2 秒；Unicode TXT 上传可出日报；
  `status=ok`；扫描返回 `E_NO_FILE`。复核结论：扫描目录是 `<数据根>\data\plugins\sign-daily\import`——目录名是插件 id
  （连字符），交接文档写的 `sign_daily` 是程序包里的代码目录名，这是比「数据根不在 exe 同级」更直接的嫌疑，
  两者远程无法区分，所以改为让页面直接显示完整路径。**0.5.2**：`GET state.importDir`、扫描响应 `dirPath`/`rootPaths`，
  点扫描前就显示完整路径，`E_NO_FILE` 时再提示；代读已开启时上传加密 xlsx 的文案改 `ENCRYPTED_UPLOAD_TEXT`（指向扫描目录）；
  上传入口仍不代读。0.5.1 的正文指纹 `importMeta.reportDigest` 用于核对代读与 TXT 两条路。当时证据：聚焦 170 passed、
  全量 4462 passed / 7 skipped；发布物 `dist/signdaily-excel-20261112/VSE-WebUI-2.5.0-signdaily-excel-r3.zip`
  （sha256 `5c7baa18…2051`，冒烟 `manifest_ok=true`）。已知缺口：hello 前超时会残留隐藏 `EXCEL.EXE`。
- **0.7.1 使用说明（2026-11-17，`39fca89`）**：`docs/manual/签署日报_每日进展与配色使用说明.md`（158 行，只讲三件事：
  每日进展 / 指定基线文件 / 图表配色），配 22 张截图 `docs/images/sign-daily-guide/01-import-first.png` …
  `22-colors-custom-light.png`（覆盖导入首屏、二次导入横幅、进度、对比选日、四种基线状态、配色与三图换色）。
  截图取自 **Linux 测试机样例数据**，不是 Windows 真机画面，不能当验收证据。
- **历史失败/口径教训**：不要把「扫描目录找不到文件」当成数据根问题的结论——先看页面显示的完整路径；
  0.5.x 之前的发布包（2.5.0-signdaily-txt / -excel-r3）只覆盖到 0.5.2，**不能代表 0.6.0/0.7.0/0.7.1**。

## EWO 111 列导出（2026-11-06 批次 1–6，已随 a0b0a1b 入 Git）

- **根因**：用户报「BF 列起无值」——列表接口来源下 111 列中 60 列无映射（57..110 连续 54 列 + 7/11/27/29/54/55），
  官方工作簿才是这些列的唯一来源。方案与两轮顾问评审定稿在 `.runtime/EWO_EXPORT_CHANGEPLAN_20261106.md`（A–F 结构 +
  「不补不能实施」清单）。真实官方件取证 `.runtime/ewo-u1-evidence.md`：2026-06 导出件 111/111 表头逐字一致、2000 行、
  编号全文本唯一、值全文本、官方也全空 3 列（第 12/30/51）；本机读取 0.43s、关联 2000:2000。
- **落地**：`core/ewo_export_jobs.py`（cancel_requested / purpose 默认 enrichment / error_code / artifact_* 列；取消不再把
  在途任务写成 interrupted，queued→cancelled，生成中只置标记；取消后 `generated()` 直接落 cancelled 保留 file_id，
  `claim()` 遇取消请求先落 cancelled 再抛；`decide_retry()` 三值裁决；recover 扩到 listing/projecting/writing，
  listing 超期→export_failed + `E_LIST_TIMEOUT`；`quiesce(for_rollback=)` 回滚静默化，活跃租约时拒绝；唯一索引按
  `(scope, purpose, selection_hash)` 重建，迁移前重复预检、失败整体回滚）、`services/ewo_official_rows.py`（表头逐字门禁、
  契约外列有值即失败、标签投影、行数/编号对账）、`services/ewo_csv_export.py` 编排器（listing → 先提交 generating 再调用生成
  → 下载 → 门禁/对账 → 原子写盘 → exported；列表失败 export_failed、生成失败 generation_unknown、下载/写盘失败回 generated
  可续）、`web/ewo_export_dispatch.py`（`build_export_resume_runner` 校验同 scope 域会话后起 daemon 线程）、
  `web/tasks_boot.py`（取消/重试走裁决、can_retry/can_resume 与裁决一致、新状态映射）、`tools/ewo_export_quiesce.py`
  （默认预览，`--apply` 执行）。主路由 `/api/aras/ewo/export` 改为同步列表预检（不完整/截断→422 `IncompleteSelection`，
  不建任务不生成）+ `csv_export` 任务 + 202 返回 `ewo_<jobId>` + daemon 执行；`recover_startup()` 启动收敛，
  `recover(purpose=)` 限定作用域；`count_active_jobs(purpose=)` 按子系统计数、新路由并发上限 2（第 3 个 409 `ExportBusy`）。
  列表列导出独立成契约：`services/aras_export.export_ewo_list_columns_csv`（未映射列表头加「（列表导出未提供）」、
  文件名 `_列表列`，111 列位置不变，实测 60 列带后缀）+ `POST /api/aras/ewo/export-list-columns`（任务类型 `ewo_export_list`）
  + 前端三处接线（modes.js / query.js / lib.js `isExportLike`）+ 路由金样重生成。
- **证据与口径**：批次 3 **4239 passed / 7 skipped**（`.runtime/ewo-batch3/full2.txt`）、批次 4 4245（1 条
  `test_dsh_v2_43` 是浏览器 boot-claim 409 端口冲突，单独复跑 6 passed）、批次 6a 4255、批次 7 **4263 passed / 7 skipped /
  682.41s**（`.runtime/ewo-batch7/full.txt`）；`docs/API_ENDPOINTS.md` 已重生成（105 端点）。首轮 1 条路由快照失败是
  **测试运行中改文件**导致 `inspect.getsource` 行号错位，非回归。`899f560` 之后回滚静默工具使用严格回滚模式。
- **未做**：真实内网 generate 耗时与总量、真实 exe 端到端、一次性回滚演练；合并/交付前需用户确认行为变更
  （202 异步、`ewo_` 任务前缀）与是否打包。

> 更早的平台/启动器、DSH 波次（W1–W8）、W16-03 与 2026-11-01～11-07 历史记录已移入
> [2026-11-17 归档](archive/CURRENT_STATE_ARCHIVE_20261117.md)；2026-10-29 及更早条目在
> [2026-10-23 归档](archive/CURRENT_STATE_ARCHIVE_20261023.md)。
