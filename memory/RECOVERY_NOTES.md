# Recovery Notes

## 2026-12-08 — P0′ G3 公司加密终端实机签收暴露的 3 项根因与修复记录

- **冒烟脚本 PowerShell `Copy-Item` / `.NET System.IO.File` 写盘在加密终端触发 DLP 1 KB 容器头**：公司加密终端按写进程判定明文放行，`run_p0_smoke.ps1` 用 PowerShell `Copy-Item` 复制运行目录至 `%TEMP%` 导致 51/79 个 `.py`/`.ps1`/`.csv` 文件被套上 `17da5fa0...` 容器头（同文件 5,884 B 变 6,908 B），随后 `init` 忠实 fail-closed 报 `E_DLP_CONTAINER`。已将 `run_p0_smoke.ps1` 内全部目录复制、文件复制与 CSV/JSON 写出统一改由受管 `$NodeExe`（Base64 ASCII stdin 避开 PowerShell 5.1 GBK 管道乱码）落盘并在写后复验前 16 字节非 DLP 头。
- **Windows 8.3 短名 `%TEMP%`（如 `C:\Users\L21500~1\...`）误触发 `E_UNSAFE_PATH`**：`vse_runtime.mjs:createPrivateTempDir` 已返回短名 `.dir` 与 `realpathSync.native` 长名 `.real`，但 `db.mjs`（3 处）与 `sign_daily_service.mjs`（4 处）此前均将 `.dir` 传给 `writePlainAtomicFile` / `safeCopyPlainFile` / `assertSafeDirChain`，导致所有用户名 >8 字符的 Windows 终端默认 `%TEMP%` 报 `E_UNSAFE_PATH`。已将全部 7 处统一切换为 `.real`（不改动受保护的 `vse_runtime.mjs`）。
- **AI Pro 真实 `connectors-user/<site>/credentials.json` 的 `cookies` 为对象形态且可能含明文 `password` 键**：实机探查确认 `ibom-sgmw-com-cn/credentials.json` 使用 `cookies: { ... }` 对象形态并带 `authExpired` 布尔及 `loginId`/`password`，而 `tdc-sgmw-com-cn` 缺失 `credentials.json`。`session_bridge.mjs` 已放宽 `cookie`/`cookies` 兼容非空字符串、非空对象与非空数组（`authExpired === true` 阻断有效判定，严禁把 `password` 当会话凭据或输出任何值），并显式输出 `missingCredentials` / `missingCredentialSites` 及 `unsafePasswordSites` 只读告警。
- **SQLite `BEGIN IMMEDIATE` 在只读句柄上也会通过**：Windows NTFS WAL `-shm` 删除挂起会导致 `new DatabaseSync(..., { readOnly: false })` 静默降级为只读句柄，`openStateDb` 原仅执行 `BEGIN IMMEDIATE; ROLLBACK` 无法拦截，导致随后 `withImmediateTx` 内首次写入持续报 `errcode: 8`；在 `openStateDb` 校验段加入 0 行写入的 `DELETE FROM schema_migrations WHERE 0` 触发 `OP_Transaction(write=1)` 验真并安全关闭重开后，多进程并发压测 3/3 轮稳定通过。
- **IDC AI Pro 客户端完整性边界**：`D:\IDC AI PRO\resources\app\program-manifest.json`（`idc-program-manifest/v1`）对 `.next/` 等程序文件做了逐文件 `size` + `sha256` 锁定且走 `preview` 热更新通道，不可通过修改本机客户端打包文件增加一级侧边栏条目。

## 2026-12-08 — P0′ 单目录运行时 R7–R10 双盲深审根因与防踩坑记录

- **SQLite 恢复状态机禁止双套回滚实现与递归删除**：即时回滚与启动恢复必须共用同一 `executeRollingBackLocked`，写 `rolling_back` 状态失败须立刻停止（绝不搬动文件，避免磁盘仍停在 `installing` 致下次恢复误删已归位主库）；安装前须持久化 `hadOriginalMain` 以区分“首次向空目录恢复失败（须删未提交候选库）”与“有原主库回滚”；清理任何 `.restore-prev-*` 禁用 `rmSync(..., { recursive: true })`，改用非递归白名单 `removeKnownRestoreStashDir`（逐项校验允许常规文件 + `unlinkSync` + `rmdirSync`），并确保 `.restore_state.json` 损坏/超限/DLP 不会静默回落旧版无状态分支，死 PID 空初始化目录会被回收而异名 `targetName` 直接报 `E_DB_CORRUPT`。
- **SQLite 归属预检与 `LIKE` 通配符陷阱**：`PRAGMA journal_mode = WAL` 会直接改写 page 1；可写开库须在其之前先运行只读 `assertDbSchemaOwnershipOrEmpty(db)`，且查 `sqlite_master` 全部非 `sqlite_` 对象（使用 `substr(name, 1, 7) != 'sqlite_'` 而非 `NOT LIKE 'sqlite_%'`，防止 `_` 匹配用户表 `sqlitex` 并覆盖纯视图外来库）。创建连接会话 marker 后再次扫描 `listRestoreStashNames` 时须用 `try/catch` 包裹并在抛错时按 `(dev, ino)` 清理 marker。
- **两阶段目录提升与非递归清理防 TOCTOU**：`promoteStagedDir` 须在 `renameSync` 前后双向比对 `stageStat (dev, ino)` 并复核落盘文件数、明文/摘要与最终目录身份，SQLite 提交前再次校验目录 `(dev, ino)` 与 `.vse_snapshot_owner.json`；目录清理采用“只读预检 `expectedSnapshotId` → 隔离重命名 tombstone → 重命名后 `(dev, ino)` 与归属复核 → `chdir` 锚定 → 逐个常规文件 `unlinkSync` → 非递归 `rmdirSync`”，`readOwnerMarkerInCwd` 须吞错返回 `null` 并在删除前任意异常时还原原名，既消除检查后对可变名递归删除窗口，也不对无关/并发目录产生瞬时改名。
- **OOXML 花名册解析编码感知与关系目标完整性**：ASCII 字节扫描 `b"<!doctype"` 无法拦截 UTF-16LE/BE XML，仅按 `.xml`/`.rels` 后缀触发会漏掉 `Target="worksheets/sheet1.bin"` 关系目标；必须对归档去重（`posixpath.normpath(...).casefold()`）、工作表名 `casefold()` 去重，并对全部 `.xml`/`.rels` 及全部实际解析的 `ws_paths` 关系目标无条件运行 `xml.parsers.expat` 拦截 4 类 DTD/ENTITY 回调。
- **跨进程打包锁、PowerShell Provider CWD 与物理路径穿透**：`build_p0_zip` 最终复核、旧包备份、双替换与回滚须包在跨进程 `sqlite3` `BEGIN EXCLUSIVE` 锁内，`.sha256` 替换成功后立即复位 `zip_replaced = False` 且回滚失败保留 `.prev`；PowerShell 5.1 `[Path]::GetFullPath()` 读进程 CWD 而 `New-Item` 读 PS Provider CWD，且字符串比对无法穿透 NTFS Junction，应先经 `GetUnresolvedProviderPathFromPSPath` 再由受管 `$NodeExe` (`fs.realpathSync.native`) 解析最长存在物理祖先并拼接未创建尾段；JS `.trim()` 会剥离 `U+FEFF` 而 Python `str.strip()` 不会，WP `runId` 校验须使用精确 29 码点正则 `PY_STRIP_WS_RE`。

## 2026-12-08 — P0′ 单目录运行时 R4–R6 双盲审查根因与防踩坑记录

- **SQLite 恢复启动修复不可早于维护锁，且必须有持久化状态机**：若 `openStateDb` 在检查 `.vse_db_maint.lock` 之前扫描 `.restore-prev-*`，并发连接会抢移正在恢复中的旧库/旧 `-wal` 并嫁接到新主库；若 post-commit 删除旧 stash 放在 `catch` 回滚块内，清理抛错会误删已验证新库。正确模式：`.restore-prev-*` 内写原子 `.restore_state.json`（`staging -> installing -> committed / rolling_back`），启动修复必先验维护锁再进 `withMaintenanceLock` + `assertNoActiveConnMarkers`，回滚必先移主库（主库失败立即中止），`committed` 后清旧 stash 移出 `catch`。
- **连接 marker 与维护锁防空文件竞态**：`openSync('wx')` + `writeSync(pid)` 之间扫描到 0 字节文件若按死进程删除会踢掉活连接；连接 marker 将 PID 编码在文件名（`.vse_db_conn_<pid>_<hex>.lock`）并优先按文件名解析，维护锁则先写临时文件并 `fsync` 后通过 `linkSync` 原子落位，删除前核对 `(dev, ino)` 身份。
- **两阶段发布目录清理必须有目录归属标识**：仅凭 DB 中“无 `published` 行引用该 `output_dir`”即递归删除，可能误删用户已存在的同名目录或并发作业目录；在 `.stage-*` 首文件写 `.vse_snapshot_owner.json`（含 `snapshotId`，提升后保留且排除出对外 `artifacts`），恢复与 `catch` 回滚均经 `cleanupOwnedSnapshotDirSafe` 校验 `snapshotId` 匹配。
- **Windows NTFS Junction 绕过 `Path.is_symlink()` 与 `resolve()` 提前解引用**：非管理员即可通过 `mklink /J` 创建 NTFS Junction，Python `Path.is_symlink()` 对其返回 `False`，且 `os.path.abspath()` 会先折叠 `symlink/..`。CLI 入口须在 `.resolve()` 之前先拒绝原始路径中的 `..` 段，并逐段调用 `os.lstat` 同时拦截 `S_ISLNK`、`is_junction()`、`FILE_ATTRIBUTE_REPARSE_POINT` 与 `st_reparse_tag != 0`。
- **WorkPackage 独立安装与单一运行根**：WP 复制到 `~/.idc-ai/agent/workpackages-dev/` 后无同级 `runtime/`，需通过 `await import(pathToFileURL(...).href)` 动态加载，且显式 `--runtime-root` 或 `VSE_AIPRO_RUNTIME_ROOT` 无效时必须立即 exit 70 失败，严禁回退他根造成代码根与状态根分裂；重放时必须逐件校验持久化 `bytes`/`sha256` 防止篡改产物被重新签名交付。
- **PowerShell 5.1 与 `sign-daily inspect --auto-baseline`**：PowerShell 词法器会将 Unicode 花引号（`U+2018..U+201F`）识别为引号分隔符，单引号字面量编码须直接拦截；`sign-daily inspect` 与 `sign-daily run` 必须共用 `loadValidatedBaseline`（含 `--auto-baseline`），否则自第 2 个业务日起 `reviewDigest` 因基线哈希差异 100% 失配。
- **确定性 ZIP 构建与 `quality-gate` 校验工具特性**：`build_p0_zip` 使用固定 `ZipInfo.date_time=(2026,1,1,0,0,0)` 可保证源码不变时双包 SHA-256 逐字节稳定；`mcp_quality-gate_contract_verify` 每条命令硬超时 60s（234 项 `r8.1` 套件约需 215s）且会扫描工作区既有的无关未提交文件，验收时须直接运行长耗时套件并如实呈报。

## 2026-12-07 — Phase 0 加密终端实机踩坑与已验证边界

- **公司终端 `schtasks` "能建能查不能跑"**：用户上下文一次性计划任务可正常 `Register-ScheduledTask`、`/Query` 且 `/Run` 返回 `LastTaskResult=0`，但事件日志仅记录 110/325、永远不会触发 129/200 启动动作（零进程拉起、零产物），与系统自带任务形成对照，属终端安全策略拦截。改用 AI Pro 原生脚本型自动化（`Prepare automation` + `script` + `summarizeWithAi=false`）在宿主受管进程树内执行即可正常拉起并保留明文落盘。
- **AI Pro 脚本型自动化 `script.command` 禁止依赖未展开的 `$env:*` 环境变量**：在 `script.command` 传参时须事先展开为绝对路径，否则可能产生字面量目录名。
- **普通进程复制业务产物会触发 1024 B DLP 加密容器头**：即使原产物是受管 `node.exe` 落出的明文 `.xlsx`/`.html`/`.csv`，若由非受管进程直接复制到用户可见目录仍会被套上 1024 B 容器头致双击打不开；凡面向用户交付/归档的写盘与复制操作必须统一经受管 `node.exe` 执行。
- **独立交付 Phase 0 套件缺件与 PowerShell 5.1 编码误判**：脱离仓库独立运行 `tools/aipro/phase0_spike/` 时必须同步打包 `tools/aipro/vse_runtime.mjs` 及最小 Python 解析链（`services/xlsx_preview.py` + `core/diagnostic_recording.py` + 两个 `__init__.py`），且解压路径须保持短路径（避免 Windows 260 字符 `MAX_PATH` 触发 `E_SPIKE_RUNTIME`）；`.mjs` 源码本身为纯 UTF-8，PowerShell 5.1 `Get-Content` 读中文需显式传 `-Encoding UTF8`。
- **`human.table_edit` 在 `preview.133` 无前端表格编辑 UI**：核查 `IDC AI Pro 0.0.2-preview.133` 服务端（`1590.js`/`7513.js`）与前端（`.next/static` 零匹配）证实，`human.table_edit` 仅为 WorkPackage 阶段执行器，当前版本会被服务端直接降级为 `free_text` +「确认修改并保存 / 取消并终止」按钮，无在线表格网格编辑器；且 Windows Excel 双击无 BOM 的 UTF-8 CSV 会中文乱码。因此批量台账编辑主入口正式锁定为**受管 Node 导出 `.xlsx`（或带 UTF-8 BOM 的 `.csv`）模板 → Excel 编辑 → `base_revision` CAS Diff 校验入库**，仅单条审批/确认走 `human.confirm` / `human.form`。

## 2026-12-03 — IDC AI Pro r8.1 OOXML 包根解析、双目录发布固定与超时强杀恢复根因

- **标准 `openpyxl` 工作簿采用 OPC 包根关系 `/xl/worksheets/sheet1.xml`**：`services/xlsx_preview.py:_relationship_target` 此前仅允许相对 `xl/` 路径（`worksheets/sheet1.xml`），导致 `openpyxl` 生成的标准 47 列 TDC/iBOM 明文工作簿被误判越界返回 `21 / invalid_table`、48 列汇总表丢失定向提示。已改为支持包根 `/xl/` 规范化并校验目标严格留在 ZIP `xl/` 内，同时 `_read_sheet_names_and_paths` 对空 `name`/`r:id`/`Target` fail-closed 抛 `REASON_CORRUPT_ZIP` 防止静默串表。
- **48 列汇总表精确识别不得截断或忽略无缓存公式**：首行表头检测不能依赖 `max_columns=64` 的预览切片（第 65 列非空会漏检）或仅看 `<v>`（无缓存 `<f>` 公式会被误判为空白）。新增 `read_xlsx_header_row_bytes(max_columns=48)` 扫完整个首行，只要第 49+ 列存在非空白文本或 `<f>` 公式节点即标记 `has_extra_nonblank=True`，仅严格 48 列且完全匹配汇总表头时附加 `batch-export` 提示。
- **Windows NTFS 目录固定不得依赖 `openSync`/`opendirSync`/锁文件**：libuv 在 Windows 下打开常规文件与目录句柄均默认携带 `FILE_SHARE_DELETE`，锁文件既可被移走以解锁父目录改名，还存在 `closeSync`→`unlinkSync` 清理窗口。正确做法是**不建任何锁文件**，由 OS 进程 CWD 句柄（`process.chdir` 调用 Win32 `SetCurrentDirectory`，不含 `FILE_SHARE_DELETE`）固定目录，并以裸相对文件名读写与回滚（POSIX 下 `.` 同样绑定原目录 inode）。
- **独立 `--result` 目录并发改名与纯 `node:fs` 边界**：单一进程只有一个 CWD，切到 `result.dir` 会解绑 `candidateDir`。改为父进程始终固定 `candidateDir`，子进程（`vse_runtime.mjs --publish-result-pinned`）以独立 OS CWD 固定 `result.dir`。注意企业 DLP 禁止用 Python/PowerShell 代写明文，而纯 `node:fs` 无绑定 `fd` 的 `linkat(fd)`/`FileLinkInfo`（暂存 `linkSync` 存在路径替换 TOCTOU）亦无 inode 校验型 `funlink(fd)`；因此子进程直接采用 `openSync(req.name, 'wx', 0o600)` 绑定 `fd` 写盘与 `fsyncSync`、移除自杀式 30s 超时（与同目录/候选写盘一致）并提前无缓冲上报 `CREATED_RES:<dev>:<ino>` 供外部强杀按 `(dev, ino)` 兜底回收。
- **单测 ESM preload 陷阱补充**：在 `--import` preload 中拦截目标文件关闭时不可用全局 `fs.closeSync` 固定计数（Node ESM 加载器本身会先调用 `closeSync`）；应钩住 `fs.openSync` 按精确文件名与 flags 记录目标 `fd` 后再精确匹配 `fs.closeSync(fd)`。

## 2026-12-02 — IDC AI Pro r8 双源合并、外置配置与零额度手操工具实测边界

- **v2 协议隔离与防静默降级**：双源参数（`--tdc-*`）、外置配置（`--config-dir`）与严格八件出图门禁（`--require-full-bundle`）一律要求显式 `--response-schema 2.0`；未传时在读取任何文件前即以 v1 `21 / invalid_arguments` + stderr `IDC_INPUT_ERROR: response_schema_required` 阻断，确保 `schemas/agent_cli_aipro_v1.schema.json` 契约零破坏。
- **严格 8 件套高清 PNG 门禁与开发机 Pillow 站点路径**：`vse_local.mjs` 默认启用 `--require-full-bundle`，任何 1 张高清中文 PNG 缺失（缺 Pillow、缺中文字体或渲染失败）即 fail-closed 返回 `13 / rich_png_unavailable` 且成品目录零落地；在开发机（Pillow 位于 user-site）运行解包 `run_prod_smoke.ps1` 时，由于 `vse_runtime.mjs` 以 `python -B -P` + `PYTHONNOUSERSITE=1` 隔离运行，仍须通过 `IDC_AI_EXTRA_SITE_PACKAGES` 传入 Pillow 所在 `site-packages`。
- **零额度手操工具输出目录隔离与冒烟落盘位置**：`vse_local.mjs` 拒绝将输出目录或配置目录放到解压程序包目录内（防止升级删包误删用户配置/日报），因此 `run_prod_smoke.ps1` 已将冒烟验收产物写至解压目录旁的 `<目录名>.prod-smoke-out`；本地验收脚本结束后务必连同该兄弟目录一起清理（置于同一验证父目录如 `.runtime/verify-r8/` 下统一销毁最稳妥）。
- **分发包中 3 份花名册种子的实际文件名**：每个部署包内嵌 3 份 `vse_core`（根目录、Skill 内、WorkPackage 内），花名册种子文件名为 `plugins/sign_daily/seeds/roster.csv`（非 `.json`），内部生产包各 784 行、纯脱敏联调包各 5 行合成种子。

## 2026-12-02 — IDC AI Pro r7 真实生产表单链路审计根因与测试陷阱

- **桌面端长周期结论表名为单数**：`plugins/sign_daily/service.py:82` 建表名为 `p_sign_daily_long_cycle_conclusion`（单数）；`r6` 时 `db_read.py` / `aipro.py` 误写为复数 `p_sign_daily_long_cycle_conclusions`，导致显式传 `--data-root` 读真实 VSE 库时静默查空。`r7` 已改为单数表名并严格校验 `include` 仅接受整数 `0`/`1`（非法值 fail-closed 返回 `20 / db_unavailable`），而人工确认 JSON 文件的 `kind` 契约仍保留复数 `"sign_daily_long_cycle_conclusions"`。
- **过度脱敏误伤真实业务单号/零件号/日期目录**：旧 `contract.display()` 的纯数字/长串正则会把真实 10–12 位日期型流水单号（如 `202612010001`）、零件号与 `--out-dir daily-20261202-01` 误改写成 `[REDACTED]`；`r7` 保持 `display()` 严格红线不变，仅为单号/零件/路径新增字段级 `serial_identifier` / `part_label` / `output_segment_safe`（日期目录须通过真实日历校验）。
- **`inspect` 跨项目去重与 32 KiB / 100 项静默截断陷阱**：`r6` 的 `_sign_inspect` 先按流水单号全局合并再统计项目数，与 `show` 先按项目筛选结果不一致；且候选超过 100 项或 JSON 超 32 KiB 会被外层截断/直接失败。`r7` 改为先按项目分桶去重、`reviewItems` 禁止静默截断，并用 `--review-offset` + `--review-digest` 显式精确按字节装页。
- **Node ESM `spawnSync` 单测拦截陷阱**：在 Node ESM preload 中替换 `child_process.spawnSync` 必须调用 `import { syncBuiltinESMExports } from 'node:module'; syncBuiltinESMExports();`，否则静态 `import { spawnSync } from 'node:child_process'` 绑定到的仍是未替换的原函数。
- **开发机系统 Python 跑解包 `run_prod_smoke.ps1` 的 Pillow 路径**：`vse_runtime.mjs` 以 `python -I` 隔离启动，若开发机 Pillow 装在 `%APPDATA%\Python\Python312\site-packages`（user-site）而非标准库 `Lib\site-packages`，冒烟验收时需设置 `IDC_AI_EXTRA_SITE_PACKAGES` 指向 Pillow 所在 `site-packages` 目录，否则 `C1-2a` 仅出 6 件不含高清 PNG（公司终端 IDC AI Pro 受管 Python 自带站点包不受影响）。

## 2026-12-02 — IDC AI Pro 内嵌包（r4 → r6）与 iBOM 离线 Phase 2 真机踩坑与已验证根因

- **IDC AI Pro「保存技能」不会覆盖同名旧技能**：安装新版时会新建随机 ID 目录（如 `skill-<uuid>`）并重写 `SKILL.md` 的展示元数据，其余 57 个内核/脚本文件逐字节一致。升级前必须先完整备份并手动删除旧技能目录，否则「我的技能」出现两条同名技能导致路由不可控。
- **公司终端透明加密（DLP）与受管 Node 落盘边界**：
  - PowerShell / 普通脚本直接写出或改写的文件（含 `connector.json`）会被终端加密驱动套上 1024 字节容器头（`17da5fa0...`），应用服务端进程读到密文后会静默跳过整个连接器（`unloadedUserConnectors`）；伪造 1024 字节加密头也会被终端驱动改写（实测 4096 B 变为 3072 B），因此 `C1-4b` 只能用真实加密样本测，不能自造容器头。
  - 通过 IDC AI Pro 受管 `node.exe`（`D:\IDC AI PRO\resources\bin\node.exe`）执行的原子落盘（`vse_run.mjs` 的成品目录与脚本回写 `connector.json`）以及连接器配置 `response.downloadArtifact`（须使用双大括号 `{{date}}-{{time}}`、**不要**写 `resultPath`）流式写出的 `.xlsx`，均为纯明文（`dlpContainer=False`）。
- **iBOM 报表项目名精确匹配与长周期英文后缀**：
  - iBOM 连接器按 `PROJECT_NAME LIKE` 筛出的报表，「项目/车型」列实际为含空格的多段项目全称而非简码；`sign-daily show --project` 必须坚守全文精确匹配（传简码返回 `exit 11 / scope_absent`），避免静默合并其他车型。不确定全称时先跑只读 `sign-daily inspect --project-filter`。
  - 真实 iBOM 零件名称中带英文后缀（如中英文混写门板名）会命中长周期分类器“疑似（余部不在白名单）”，不可放宽自动规则或允许模型代判——统一走 `sign-daily inspect` 展示待复核项 → 人工逐项确认 → `--conclusions-file` 严格绑定文件/基线/规则/候选集摘要（及可选宿主 HMAC `IDC_AI_HUMAN_RECEIPT_KEY`）出报。
- **外发脱敏红线（P0）**：内部生产部署包 `vse-aipro-deploy-*.zip` 内嵌 `plugins/sign_daily/seeds/`（含 784 人真实员工花名册与人员变更元数据），`core/project_status_contracts.py` 与 `core/report_headers.json` 也含车型示例；**严禁直接外发给外部或未授权产品侧**。跨团队联调必须用 `python tools/build_aipro_pkgs.py --sanitized` 构建独立脱敏联调包（内置 `verify_sanitized_bundle` 防泄漏断言）。
- **SQLite 只读授权器表列白名单**：`services/agent_cli/db_read.py` 的 `authorizer` 只放行 `COLUMNS` 显式登记的表与列；任何新增只读表查询（如 `p_sign_daily_long_cycle_conclusions`）未先加入 `COLUMNS` 会触发 `SQLITE_DENY` → `exit 70 / unexpected_error`。
- **隔离环境下 Pillow 站点路径**：`tests/test_aipro_packaging.py` 的 `_isolated_env` 会隔离 `APPDATA`，单测需验证高清 PNG 渲染时必须传入 `extra_site=Path(pil.__file__).resolve().parents[1]`；否则 `render_rich_png` 静默回退不产 PNG。

## 2026-11-06 — Windows 权限验收必须核验真实令牌

- 不可用 `process.env.USERNAME` 判断验收身份：只读 Codex 评审实测为 `CodexSandboxOffline`（SID 尾 1003），环境变量仍可能是 Lynch。
- 验收前应通过实际 `WindowsIdentity` / `whoami /user` / `whoami /groups` 核对用户 SID、Medium 完整性与未提升状态；身份不符立即失败，不能把沙箱账户通过当作原用户通过。
- 本次另起独立只读探针，在 PowerShell 与 Node 子进程各自确认真实 Lynch（SID 尾 1001）、Medium、未提升后，全树 304 对象（182 目录、122 文件）访问通过、权限错误 0；父 ACL 哈希仍与原始基线一致。

## 2026-11-06 — .tmp_pytest 两目录全树 ACL 恢复（TASK-ACL-SUBTREES-20261106，已验证）

- **对前条的修正**：前条只验证了根目录；根恢复后 17/95 个直接子目录仍 realpath EPERM，
  其下整棵树都不可访问。根级非继承 Modify 不足以让受保护子目录继承。
- **修复**：一次标准 UAC 提升；仅对两个精确根各加 `*LynchSID:(OI)(CI)M`，再按预检清单自上而下
  对仍无有效 Modify 的 112 个目录补同一可继承 ACE；122 个文件均由目录继承获得，未单独写文件 ACL。
  owner、保护位、其他主体 ACE 均保留；无 takeown、无 reset、无删除/移动/重命名、无内容写入，
  父 ACL SDDL 修复前后字节一致。
- **验证**：全树 304 对象（182 目录/122 文件），原 Medium 令牌逐对象 realpath、逐目录 readdir、
  逐普通文件 `open('r')`+close 全通过，0 EPERM/EACCES；对象类型/大小/lastWrite/nlink/owner
  与预检清单一致；父 SDDL 哈希仍为原始值。证据在非 git 工作区
  `%TEMP%\vse-acl-subtrees-20261106`（预检清单、逐对象 ACL 前后、git 前后哈希、Medium 验证 JSON）。
- **边界**：未跑 GUI 端到端，不能据此宣称整体 DSH 无崩溃；证据只覆盖这两个子树。

## 2026-11-06 — .tmp_pytest 两目录 ACL 拒绝（TASK-ACL-20261106-REPAIR，已验证）

- **现象**：`.tmp_pytest` / `.tmp_pytest_deliverables` 在 Medium 令牌下 stat 成功，但 Node
  `fs.promises.realpath` 与 `readdir` 均 EPERM，`Get-Acl` 未授权，`icacls` exit 5；父目录
  ACL 含 Everyone CI 删除子项 deny，未改动父 ACL。
- **根因/修复**：两目录 owner 为 `CodexSandboxOffline`，DACL 仅 OW/SY/BA；普通令牌无
  WRITE_DAC，一次标准 UAC 提升后对每个精确目标执行 `icacls <target> /grant *LynchSID:M`
  （无 OI/CI），owner 未变、未 takeown、无递归/删除/重置；父 SDDL 修复前后字节一致。
- **验证**：原 Medium 令牌 Node realpath + 非递归 readdir 均成功，`Get-Acl` 成功并见显式
  directory-only Modify；条目计数 17/95，未读取/披露内容。证据
  `.runtime/acl-two-dirs-20261106/`。
- **边界**：只证明该 EPERM 触发已解除；未跑 GUI 端到端，不能宣称整体 DSH 无崩溃。

## 2026-11-03 — pywebview 导入失败分支曾绕过窗口异常脱敏（DSH-V2-03）

- **已验证根因**：`run_window` 先 `pop VSE_WINDOW_BOOT_TICKET`，但 `_load_webview()` 的
  `ImportError` 分支直接 `print(f"...{exc}")`，没有走 `create_window/start` 的 URL/ticket 替换；
  异常文本含旧 `?boot=` URL 或票据就会泄漏到 stderr（退出码仍为 3）。
- **修复**：抽 `_redact_window_error(exc, url, ticket)` 供 ImportError 与 GUI 失败共用；
  保留 0/3/4 与 `ImportError` 类别。回归测试先红后绿：
  `tests/test_vse_boot_window.py::test_run_window_import_error_redacts_legacy_url_and_ticket`。
- **第二层根因（独立评审 + 变异实测确认）**：只替换「整串 URL + 精确 ticket」挡不住两种真实形态——
  异常文本只带 `?boot=<ticket>` 片段，或同一地址少一个尾斜杠（`host:port?boot=`）。旧链路（新启动器 +
  旧 app）下窗口子进程**拿不到** `VSE_WINDOW_BOOT_TICKET`，票据只在 URL 里，`ticket` 参数为 `None`，
  整串替换必然落空。修法：从 `urlsplit(url).query` 里按 `{"boot","token"}` 键反推票据值一并替换
  （只对白名单键做裸值替换，避免过度抹除）。回归：`test_run_window_redacts_bare_boot_query_fragment`、
  `test_run_window_redacts_url_without_trailing_slash`。
- **第三层根因**：`_load_webview()` 只 `except ImportError`，真实形态的 `OSError`（WebView2Loader 缺失）
  会穿透 `run_window` 变成未捕获 traceback，URL 与票据原样进 stderr、退出码 1。改为任何加载失败都脱敏后
  返回 3（等价「pywebview 不可用」，走既有 Edge→浏览器降级）。回归：
  `test_run_window_load_failure_beyond_importerror_is_redacted`。
- **仍未修（超 owned_scope，需批准）**：`vse_boot/__main__.py:113-115` 的 headless 分支
  `show = lambda url, _layout: log(f"就绪：{url}")` 把开窗 URL 写进 `state/launcher.log`；「新启动器 +
  旧 app」时该 URL 带 `?boot=`，票据因此落盘。
- **证据边界**：只证明 stderr 脱敏与既有退出码；未跑原生 pywebview/EXE；旧 `?boot=` 兼容链路
  按契约 §8 保留，不能据此宣称旧版本零暴露；`state/app-last-run.log`（app 子进程 stdout）未证明无泄漏。

## 2026-10-31 — Wave 8/9「迁移」复核纠偏：副本≠迁移（W13-09a 的核心发现）

- **现象**：19c09cf/bd6792b 提交说明声称「TDC/表单目录路由迁入 crawler_boot（三清单冻结法重做）」，
  实际只向 crawler_boot **追加了 1435+304 行副本**——`register_tdc_routes`/`register_form_catalog_routes`
  **零调用者**，app.py 原件从未删除。全量 3637 全绿是因为原件仍在服务（golden 快照对比的是路径，
  不比对在哪注册）。
- **为什么当时没暴露**：① 副本是死代码，AST 相似、import 成功、golden 零差异全部「通过」；
  ② 闭包审计只覆盖了 register 子树自由名，没覆盖**模块级函数**的自由名——副本缺
  `_DEFAULT_TDC_ALLOWED_HOSTS` 等 4 个名字，只在真实调用路径执行到才 NameError。
- **AST 相同 ≠ 环境相同**：同一份 `_build_tdc_client_from_payload` 在 app.py 里能解析
  `_DEFAULT_TDC_ALLOWED_HOSTS`（app.py 模块级有定义），复制到 crawler_boot 后自由名环境变了。
  逐字复制必须连同**全部自由名的定义**一起走，或改成从单源模块导入。
- **正确姿势（W13-09a 落地）**：① `grep register_* 调用者` 验证接线；② 全模块自由名审计
  （对每个顶层 def 收 Load 名，减局部 Store/参数/内建/模块符号）；③ 单源化：定义只留一份
  （boot 模块），旧宿主用 `from ... import` 别名再导出（tests 的 `web_app.X` 属性访问靠它）。

## 2026-10-31 — 补丁目标对齐的三种漏网形态（W13-09b）

- 单行正则 `setattr(web_app, "SYM")` 只覆盖单行形态；**多行 setattr（setattr\( 换行 web_app,）**、
  **字符串形式** `setattr("web.app.SYM")`（pytest 会校验属性存在，漏改直接 setup 报错）、
  **参数化动态目标** `setattr(web_app, builder_name, ...)` 三种都要扫。tripwire：
  `monkeypatch.setattr` 目标模块 = 被测路由现属模块；消费调用点在 create_app 体内的仍指 web_app。
- 别名再导出只保住「原地变更/直接调用」类测试（dict.clear()/["k"]=v/getattr 读）；凡
  **patch-then-exercise**（打补丁后跑路由）必须把补丁打到路由所在的模块。

## 2026-10-31 — git add -A 差点带入无关用户文件

- 仓库根有用户自己的未跟踪文件（.dsh/、pelican-*.html、dsh-remote-bridge.mjs、
  VSE-WebUI-compact.spec、.claude/launch.json、docs/dsh-remote-control/）。`git add -A` 会把它们
  全部暂存进提交。**规则：只按路径显式 `git add <path>`；提交前 `git status --porcelain` 逐行核对
  staged 清单**。已发生一次，soft reset + 按路径重加后重交（60eaf6b）。


## 2026-10-31 — W13-07 手工迁移失败与止损（TDC 路由迁移回退全程）

- **经过**：用 W13-06 的"闭包脚本+分段提取"迁移 11 条 /api/tdc 路由 + 52 个成员，删除 1254 行后
  连锁暴露 6+ 层缺名（_json_error/_local_web_mutation_error/_DEFAULT_TDC_ALLOWED_HOSTS/
  _loopback_hostname/_TDC_SOR_FIELDS/COMPLETE_RESULT_STOP_REASONS/flatten_sor_value…），
  每层修完暴露下一层，5+ 轮不收敛 → **整体回退**（stash web/app.py+crawler_boot.py，
  checkout 五个测试文件到 HEAD），全量即刻恢复 3612/6/0。
- **与 W13-06 的本质差异**：Aras 路由的 40 成员闭包只含模块级函数，自包含；TDC 闭包 52 成员
  传递依赖直通 create_app 局部符号（_json_ok/_json_error/_local_web_mutation_error 在模块级
  有定义但 TDC 成员还引用 _loopback_hostname/_DEFAULT_TDC_ALLOWED_HOSTS/AFACE_CONTRACT_BLOCKER
  等局部/导入符号），闭包脚本只算模块级 def 的自由名，**看不见 create_app 函数体内的局部符号图**。
- **教训**：① 大路由域迁移前必须先做"闭包完整性证明"——把拟迁移集合在独立模块里 mock 出
  create_app 依赖（deps 显式列出）并能 import + 全量路由快照零差异，才允许动 app.py；
  ② 修 NameError 的迭代循环只测 `import web.app` 不够（函数体执行期才炸），要以路由快照
  测试 + 关键域聚焦测试为准；③ 逐名补 import 的旋涡超过 3 层即止损回退，把闭包完整性分析
  作为独立前置任务。
- **W13-07 重做前置**：先静态提取 TDC 路由段全部自由名（含 create_app 局部名）分类为
  [已迁入 boot / 需随迁成员 / 需 deps 注入的局部名] 三清单，冻结后再动手。

## 2026-10-31 — ZCode worker 运行时对新版 GLM zcode.cjs 的协议适配（实测取证）

- **症状**：supervisor 派发一律 `preflight-blocked`。逐层错误与修复（按顺序，每层修掉才见下一层）：
  1. `Invalid params — (root): Unrecognized key: "runtimeModel"`：新版 session/create 不认识该键（旧版经它上行运行时元数据）→ 停发。
  2. `Reasoning level is required for <provider>/<model>`（create 期）：模型引用对象要求 `{providerId, modelId, options:{reasoningLevel}}`。CLI 内字符串形式的分隔符常量 `VDe="$"`（即 `provider/model$level`）。
  3. 同错误但发生在 session/send 后（`turnPhase: model_creation`）：回合级模型创建读**会话级顶层** `thoughtLevel`（create schema 有 `thoughtLevel` 可选键）；与第 2 条并存、缺一不可。
  4. `Preflight model/permission mismatch`：回显 `settings.permission.mode` 恒为 `'build'`（CLI 内 `permission:{mode:this.config.mode??"build"}`，create 的 mode 不落到该回显字段）→ 回读校验只锁 providerId/modelId。工具安全不依赖 mode：预检 toolDenylist 全禁 + 审计零调用；正式会话 toolAllowlist（readonly 仅读）+ VSE_ZCODE_CONTRACT 守卫独立强制。
- **doctor**：`validate_codex_lead_policy` 硬编码 gpt-5.6-luna 对 zcode-app-server 路线不适用（既有已知问题）→ doctor 仅在显式设置 `VSE_CODEX_CONFIG` 时校验 Codex lead；guard/runtime/Node 检查不变。
- **安装副本同步**：`tools/agents/zcode_worker.py` 需 cp 到 `~/.zcode/worker-runtime/tools/agents/`（改两处时容易漏），备份 `zcode_worker.py.bak-20261031`。测试反转为协议锁：session 参数断言无 runtimeModel。
- **排查手法**：CLI 是压缩 bundle——`rg -o -N ".{80}关键词.{120}"` 抓上下文；探针脚本放 `.runtime/`（probe_session_create.py / probe_network_preflight.py），用 spy 包住 host_rpc_response 与 RpcProcess.request 观察回显与反向 RPC（新版会发 `session/requestRuntimePreferences` scope=runtime-materialization 与 `interaction/requestOfficialMcpAuthHeaders`）。
- **教训**：worker 运行时是独立安装副本，CLI 更新（此处 D:/zcode/resources/glm 换成 GLM 资源包）后必须先跑一次最小任务冒烟，不能假设 9 月验收过的协议仍成立。

## 2026-10-09 — 帆软 FineReport（report.sgmw.com.cn）TIR数据简表 协议事实

- Chrome 导出的 HAR 是「脱敏 HAR」：没有 Cookie/Authorization 头不代表请求不带鉴权。登录响应 `data.accessToken`，
  前端写 `fine_auth_token` cookie + `Authorization: Bearer`。
- `__parameters__` = encodeURIComponent(cjkEncode(JSON))，cjkEncode 同时编码 `[`、`]`（`[5b]`/`[5d]`）；浏览器提交全部
  44 个键（22 个 LABEL*）。实现与 HAR 逐字节一致。多选值以 `','` 连接。
- `read_w_content` 的 html：第 0 行是标题、第 1 行表头；第 14 列是隐藏空列；有不闭合的 `<td/>`——用 `.*?</td>`
  会吞掉下一格（首行第 0 列丢失），要截到下一个 `<td`/`</tr`。`reportTotalPage=0` 表示未分页。响应里的 watermark
  含登录用户名，HAR/日志一律不记正文。
- 新报表 `tdc/TIR/TIR数据简表.cpt`（entry 3770a19c-…）没有地区参数；`REGION_NAME` 属旧报表 `旧TIR/整车-简表.cpt`。
- 真实下载端点（`op=export&format=excel&extype=simple`）、登录公钥位置、sessionID 页面模式仍是假设，待 `tools/tir_probe.py`。

## 2026-10-03 — 签署日报 v2 / 数模关注清单：已核实的坑

- **TDC 数模没有按流水单号查询的参数**：`incident` 是第 0 列「实例号」，流水单号是 `documentNo`（`core/report_contracts.py`）。
  接口行用 `documentNo`、官方导出行用表头「流水单号」。
- **`get_latest_deliverable_form_snapshot` 按 `snapshot_at` 取最新**，不是按发布顺序；要「最近一次全量」用
  `services/data_model_watchlist.latest_full_snapshot`。
- **归档任务 filters_json 上限 16 KB**（`core/repos/archive_jobs.py`）：关注清单限 500 个且另做字节预算。
- **`ArchiveJobNotReadyError.REASONS` 是闭集**，新原因不登记就变成 `unknown`；同时要登记 runner 的 `_REMEDY_BY_REASON`
  和前端 `archive_data.js` 的 REMEDY_TEXT。
- **交付物绑定 `interval_minutes` 为 NULL = 跟随调度器频率**（`_is_fresh`），不是 60；部分 PATCH 不能补默认值。
- **Preact（本仓库 vendor 版）`<option>` 不写 value 会渲染成 `value=""`**：受控 select 选中后拿到空串。所有 option 都要显式 value。
- **长周期记忆键必须幂等**：前端回传的是已规范化的键，后端会再规范化一次；L1 要先去标点再去 LH/RH 并循环到不变。
## 2026-10-03 — onedir 生产包构建/冒烟的接口与工具事实

- 插件化宿主 `/api/host/manifest` 返回的插件 id 是 `manifest.id`（连字符，如
  `deliverable-forms`、`sign-daily`），与插件**目录名**（下划线 `sign_daily`）不同；
  插件 API 前缀为 `/api/p/<manifest.id>/...`。按目录名拼 URL 会得到 404。
- `/api/version` 响应是 `{"ok": true, "data": {...}}` 包装，`rawVersion`/`channel`/
  `buildId`/`isFrozen` 都在 `data` 内，不在顶层。
- 冻结模式下 Excel Worker 的查找规则：`services/excel_worker_process_controller.py`
  要求 `VSE-ExcelWorker.exe` 与 `VSE-WebUI.exe` **同目录**（`Path(sys.executable).parent`），
  缺失即 FileNotFoundError；官方 `VSE-WebUI.spec`（onedir）只构建宿主，
  Worker 需另行 `VSE-ExcelWorker.spec`（onefile）构建后复制进 `dist/VSE-WebUI/`。
- `taskkill`/`tasklist` 输出是 OEM（cp936）编码：`subprocess.run(..., text=True)`
  在中文 Windows 上会 UnicodeDecodeError（stdout 变 None）；用字节 capture 再
  `decode(..., errors="replace")`（只匹配 ASCII 子串时安全）。
- 工作区未跟踪的 `VSE-WebUI-compact.spec` 是旧 onefile 方案：缺
  `('host/trusted_keys.json', 'host')` datas，也没有 plugins 复制逻辑，
  **勿再用于现架构**；官方 `VSE-WebUI.spec` 自 2026-10-01 起为 onedir 且自带
  `_copy_plugins`（仓库 plugins/ 源码复制到 dist/VSE-WebUI/plugins/）。
- main 上的 `.github/workflows/build-windows-exe.yml` 已过时：仍
  `node --check web/static/app.js`（该文件已删），在 main 上必然失败——
  与产品无关；有效的 CI 门禁是 build.yml（测试+构建）与 verify-project-map。

## 2026-09-25 — 诊断披露：`emit` 事件名留存不等于载荷可读

- **症状**：`emit("ncr_department_filter", {"kept": 2, "dropped": 4, ...})` 调用成功、事件名在
  `events.jsonl` 里也在，但事件 `data` 是 `{}` —— 运维读不到任何数字，等同于没有披露。
- **根因**：`core/diagnostic_recording.safe_metadata()` 只做**白名单投影**：
  - 数字键必须在 `_NUMBER_FIELDS`；
  - 文本键必须在 `_TEXT_FIELDS` **且**取值在闭集 `_VALUES` 内（否则退化成 `ref:<hash>` 指纹，不可读）；
  - 布尔只允许 `ok/hit/reasonAvailable/cancelled`；其余键一律丢弃。
  验证一行：`python -c "from core.diagnostic_recording import safe_metadata as s; print(s({'kept':2},'x'))"` → `{}`。
- **正确做法**：新增诊断时先用 `safe_metadata(payload, 'salt')` 自测非空；键用白名单名
  （数字：`kept_count`/`dropped_count`/`row_count`/`record_count`…；文本：`report_type`/`remedy`…），
  文本值若是产品词条，按既有做法加入 `_VALUES`。并配一个经 `Recorder` 录制 → 导出 → 读 `events.jsonl`
  的端到端测试（`tests/test_diagnostic_recording.py::test_product_disclosure_payloads_survive_recording`）。
- **另一条同轮教训**：**"读旧数据时告警"不可用**——`normalize_form_rows` 只在发布路径被调用，
  快照读取路径不重新归一化。凡是想靠"读时诊断"提示历史数据问题的设计都要先确认那条读取链真的会重新归一化。

## 2026-09-25 — 审计修复轮：行形状变更的连带面与记忆文件读取

- **给快照行加键会打破 exact-equality 断言**：本轮 `named_row()` 增带 `values` 后，命中两处硬断言
  （`tests/test_scheduled_archive_connectors.py` 的 `collection.form_rows == (...)`、
  `tests/test_project_status_connectors.py` 用合成 `NcrWorkbookRow(values=())` 构造的夹具）。
  下次改行形状前先 `rg -n "form_rows ==|named_row\(\)" tests services`，并注意合成夹具的
  `values` 长度不等于契约宽度（不能断言 `len(row["values"]) == 64`）。
- **用 `Get-Content` 看 `memory/*.md` 会显示乱码**：本机 PS 5.1 默认按 ANSI 读 UTF-8 无 BOM 文件，
  中文全成 `鈥?` 之类。判读记忆文档必须用文件读取工具；`Get-Content -Encoding UTF8` 或
  `-Raw -Encoding UTF8` 也可，但不要据此判断文件是否损坏。
- **重建单文件包用新目录**：`--workpath .runtime/pyinstaller-webui-<新标签>` +
  `--distpath dist/<新标签>`，避免覆盖上一个已交付工件；版本靠 `VSE_TOOLBOX_VERSION/CHANNEL/BUILD_ID`
  环境变量注入 spec，冒烟脚本里的 `rawVersion`/`buildId` 断言必须同步改（否则误报失败）。
- **中文 smoke 脚本**：写完后用 `python -c "...write(b'\xef\xbb\xbf'+...)"` 补 BOM，
  否则 PS 5.1 解析中文 here-string/字符串会崩（同 2026-09-25 首轮记录）。

## 2026-09-25 — 单文件 EXE 构建与出厂冒烟：三个 Windows 侧坑

- **本机 PowerShell 是 5.1（不是 pwsh 7）**：`.ps1` 脚本含中文且**无 BOM** 时按 ANSI 解码，
  会出现莫名其妙的语法错（本轮报 `The Try statement is missing its Catch or Finally block`）。
  写含中文的脚本后必须转成 UTF-8 **with BOM**：
  `[IO.File]::WriteAllText($p, (Get-Content $p -Raw), (New-Object Text.UTF8Encoding $true))`
  或 `Path.write_text(text, encoding='utf-8-sig')`。
- **PyInstaller onefile 会派生真正的子进程**：`$proc.Kill()` 只杀引导进程，应用子进程继续占用端口，
  并且因为子进程仍持有 stdout 管道，`StandardOutput.ReadToEnd()` 会**永久阻塞**（本轮工具调用因此超时）。
  正确做法：用 `taskkill /F /T /PID <pid>` 杀整棵树，再轮询 `Get-NetTCPConnection -LocalPort <p> -State Listen`
  确认释放；冒烟脚本不要重定向 stdout（继承控制台即可）。
- **`Start-Process` 在本机会直接抛异常**：环境里同时存在 `no_proxy` 与 `NO_PROXY`，
  5.1 重建环境块时大小写不敏感字典冲突（`Item has already been added. Key in dictionary: 'no_proxy'`）。
  改用 `System.Diagnostics.ProcessStartInfo`（`UseShellExecute=$false`）启动。
- **`/api/version` 的字段名是 `rawVersion` / `displayVersion`**，没有 `version` 键；
  冒烟断言写成 `data.version` 会得到空串并误判为"版本丢失"（本轮踩过，EXE 本身没问题）。

## 2026-09-25 — 看板过滤不能改变「payload 下标」语义（本轮已修，勿再退化）

- **症状**：把交付物明细表改成 `rows.filter(deliverableBoardVisible)` 后，
  `renderDeliverableDetails` 的 `forEach((rawRow, index))` 收到的是**过滤后下标**，
  而 `toggleDeliverableDetail` / `expandOverviewDetail` / `startDeliverableEdit`
  全都用 `overviewSavedState.deliverables[index]` 回查交付物 →
  点「查看明细」会打开**错误的交付物**（D1/D4 被隐藏后整体错位一格）。
- **正确做法**：过滤只跳过渲染，**下标必须保持 payload 下标**：
  `rows.forEach((rawRow, index) => { if (!deliverableBoardVisible(rawRow)) return; ... })`，
  同时把下标写进 DOM（`row.dataset.deliverableIndex = String(index)`），
  `overviewDetailsRow(index)` 优先按该属性定位（`querySelectorAll("tr")[index]` 在过滤后不再等价）。
- **回归护栏**：`tests/test_overview_web.py::test_board_visibility_contract_hides_d1_d4_and_removes_snapshot_panel`
  已 pin 上述四点；改动看板渲染时先跑它。
- **同类风险**：任何"为了隐藏某些项"而 `.filter()` 数组后仍用位置下标的地方
  （卡片区用 `deliverables.forEach` + `shouldShowDeliverable` 早退，因此天然安全）。

## 2026-09-25 — NCR/ARAS 结构统一轮：四个已踩过的坑

- **`core/report_headers.json` 的 `ncr_detail.dataHeaderRow` 曾是 4（错位）**：`headerRows[0]`
  才是稳定的 17 个命名列（状态/提交日期/项目/区域/NCR编号/当前节点…）+ 车型矩阵列；
  `headerRows[4]` 是矩阵带（TBD/车型号）。`_column_specs` 用 `dataHeaderRow` 取标签，
  于是按标签取值（`_positional_value` / `dimension` 归一化）全部落空。官方工作簿解析
  （`_official_form_rows` → 现 `parse_ncr_workbook`）一直用 `headerRows[0]`。
  **改动前先确认 `dataHeaderRow` 与解析用的表头行是同一行**；`ncr_progress` 是 1，`ncr_detail` 现为 0。
- **`_WorkbookPreviewTruncatedError` 不是 NCR 专属**：TDC 官方工作簿投影
  （`_official_workbook_rows`）与 TDC collector 仍在用它。删 NCR 旧解析时若连类一起删，
  会得到 `F821 undefined name`。NCR 已迁移到「簿记事实 + 准入停机原因」，TDC 保留原类。
- **`_official_form_rows` 曾被同步路径跨模块调用**（`project_status_connectors` → `scheduled_archive_connectors`）。
  重构时必须新建共享模块（`services/aras_ncr_workbook.py`）而不是在其中一侧保留私有函数，
  否则又出现两套解析。`parse_ncr_workbook` 在同步路径是**函数内 import**，
  因此测试打桩要 patch `services.aras_ncr_workbook.parse_ncr_workbook`，
  归档路径是模块级 import，打桩要 patch `services.scheduled_archive_connectors.parse_ncr_workbook`。
- **大块 JS 删除会让行号整体漂移**：本轮 `web/static/app.js` 删了首页快照面板与死快照卡共约 340 行，
  所有用行号/切片标记的测试（`_js_slice(js)`）会一起失效。删除顺序建议：先用 python 按
  「起始函数签名 + 下一个函数签名」定位整块删除，再全域 grep 残留符号，最后修
  `tests/**` 中以被删函数为切片端点的用例（本轮改了 `test_overview_web.py`、
  `test_deliverable_statistics.py`、`test_overview_external_deliverables_ui.py`、
  `test_deliverable_sync_wizard_enhanced.py`）。

## 2026-09-25 — 声明式契约要通过"单键探针"测试才能算一致

- 只断言「filterKeys ⊆ matchKeys」不足以发现漂移。本轮有效的判定法是：
  ① 每个声明键**单独**出现时必须让过滤器结果发生变化（证明真的进入查询）；
  ② 未声明的探针键不得改变过滤器（证明连接器不偷读未声明键）。
  该测试当场暴露了 D6 声明了从不消费的 `sectionCode`、D7/D8 缺 4 个实际消费的键。
- 同理，命名行归一化要断言「按已批准表头标签取值」而不是「字典位置」：
  `table_payload('ncr_progress'|'ncr_detail', [命名行])` 现在通过
  `_LABEL_KEYED_REPORTS` + `_label_source_fields()` 派生 index→标签 映射，
  新增报表只需加进 `_LABEL_KEYED_REPORTS`（如仍按列序号维护字段表，就留在
  `_SOURCE_FIELDS_BY_REPORT` 显式声明）。

## 2026-09-22 — 「不完整」类失败必须自带完整性事实（本轮已修，勿再退化）

- **症状**：D5 数模一键启用报 HTTP 422 `mapping discovery query was incomplete`，
  但原因（`stop_reason`、去重后条数、重复数、声明总数/页数）**在错误响应里被丢弃**，
  两轮修复都只能靠猜（ZCode 归因 `duplicate_records`、我归因待证）。
- **修法**：`web/app.py:_require_complete_mapping_result` 失败时下发
  `error.diagnostic = {stopReason,rowCount,uniqueCount,duplicateCount,declaredTotal,declaredPages,fetchedPages}`；
  `_json_error` 是唯一错误出口；前端 `ewoPolicyPaginationDiagnosticText()` 渲染为可读尾注。
- **更省事的取证路径（无需开诊断记录器）**：`POST /api/tdc/data-model/crawl-all` 是异步任务，
  其结果工件由 `_tdc_result_data()` 生成（`web/app.py:1456-1478` + `:2767`），
  **本身就含 `stop_reason/unique_count/duplicate_count/total/pages/fetched_pages`**，
  经 `GET /api/tasks/<task_id>/result` 可取；与 mapping discovery 同爬虫、同
  `page_size=50`、同 `max_pages=100`，因此 stop_reason 等价。
- **另一个坑**：`GET /api/diagnostics/bundles/<identity>` 的诊断包只有先
  `POST /api/diagnostics/start`（或开页面右下角诊断浮窗）才会记录；
  `TDCHttpDiagnosticEvent(stage="pagination")` 里有同样的字段。

## 2026-09-22 — Node VM 行为测试按「源码切片 + 固定子节点索引」断言，改动布局即假红

- `tests/test_deliverable_sync_wizard_enhanced.py` 从 `function renderSnapshotSyncCard`
  切到 `async function loadDeliverablePolicy` 求值，并按
  `card.children[3]`（actions）、`actions.children[0|2]`（同步按钮/状态文本）取值。
- **因此**：① 与卡片配套的新函数/常量必须放在这两个函数**之间**，否则沙箱里 undefined；
  ② actions 内前三位的顺序是契约，新增控件只能 `append` 到末尾；
  ③ 沙箱里要用 `globalThis.xxx` 暴露状态，`let/const` 声明的变量从外部不可见（`sandbox.xxx` 为 undefined）。

## 2026-09-22 — 归档 sync-now 的「假成功」链路（已验证根因，勿再踩）

- **现象**：交付物详情页点【立即同步快照】提示「快照同步成功，已刷新最新明细与图表。」，
  但交付物依旧「暂无表单快照数据」。
- **链路**：`ArchiveSyncRunner.run_once` 使用 `list_archive_jobs(enabled_only=True)`
  （`services/scheduled_archive_runner.py:533`）→ 任务停用时返回
  `outcome="not_ready" / errorType="missing_job" / errorMessage="enabled archive job was not found"`
  → `ScheduledArchiveAdminService.sync_now` 原样包装、不抛异常 → `web/app.py:4081` 返回
  **HTTP 200 + `ok:true`** → 前端只校验 `resp.ok/body.ok`（`web/static/app.js:2933`）→ 判定成功。
- **默认状态必现**：新库 6 个内置归档任务全部 `enabled=0`、`credential_configured=False`
  （`core/db_manager.py` DDL `enabled INTEGER NOT NULL DEFAULT 0`）。
- **复现脚本**：`.runtime/repro_snapshot_sync.py`（临时库、无副作用）→ 输出 `.runtime/repro_out.txt`。
- **排查提示 1**：`tags`/`exitCode` 非零（本次 `exitCode=2`）也是失败信号，前端不得忽略。
- **排查提示 2**：本机 `scheduled_archive_runs` 为空**不等于**归档任务从未跑过——
  `deliverable_form_snapshots` 中可能存在 `source_run_id` 指向已轮换/清理的 run（如 101-103）。
- **排查提示 3**：PowerShell 控制台 `Get-Content` 会把 UTF-8 中文显示成乱码（GBK 控制台），
  判断文件是否损坏必须用 read 工具而非控制台输出；据此误判会导致无谓的"修复"。

## 2026-09-22 — ProjectStatusSyncScheduler 全量同步 trigger_type 契约违背与 Mock 假绿排查

- **Mock 对象掩盖契约违背陷阱**：在 `ProjectStatusSyncScheduler.trigger_sync_all` 与 `web/app.py` 中，曾传入 `trigger_type="manual_all"`。底层 `ProjectStatusSyncRunner.run_once` 与数据库表约束（`CHECK (trigger_type IN ('sync_now', 'scheduled'))`）会 100% 拒绝该类型并抛出 `ValueError`。但由于单元测试 `tests/test_project_status_scheduler.py` 使用了无校验的 `FakeRunner` Mock，且在测试中断言了 `c["trigger_type"] == "manual_all"`，导致测试不仅全部绿灯，甚至将非法契约反向固定。**防范规则**：对于跨层传递的枚举/状态值，必须至少编写一个接入严格契约校验桩（如 `ContractEnforcingRunner`）或真实底层 Runner 的用例，确保 mock 测试不脱离底层真实契约。
- **Safe DOM 违规检测**：新增 UI 特性时严禁使用动态字符串插值 `innerHTML = \`...\``。即便需要渲染带格式（如 `<strong>`、emoji）的提示条，也应通过 `overviewEl` 与 `document.createTextNode` 组合构建安全树，确保全项目 Safe DOM 零动态 `innerHTML` 的红线不被突破。

## 2026-09-16 — 非 UI 严格审计修复与 PyInstaller 版本元数据打包边界

- **测试数据库隔离陷阱**：`DatabaseManager` 默认使用 `core.config.DB_PATH`，不读取 `VSE_TOOLBOX_DATABASE_PATH` 环境变量。在编写涉及 Web API / settings 的测试时，必须通过 `monkeypatch.setattr(web_app, "DatabaseManager", lambda *a, **kw: db_instance)` 显式传入基于 `tmp_path` 构造的实例；仅设置环境变量会导致测试悄悄修改真实 `data/vse_toolbox.db`。
- **PowerShell UTF-8 BOM 与 Python json 解析**：`.NET` / PowerShell 的 `[System.Text.Encoding]::UTF8` 默认输出带有 `0xEF 0xBB 0xBF` 的 UTF-8 BOM。Python 标准 `encoding="utf-8"` 在 `json.loads` 时会抛出 `JSONDecodeError: Unexpected UTF-8 BOM`。修复策略为双向加固：写侧使用 `New-Object System.Text.UTF8Encoding $false` 强制无 BOM，读侧（`core/version.py`）统一采用 `encoding="utf-8-sig"`，保证对无 BOM 及历史带 BOM 格式皆能安全兼容。
- **PyInstaller spec 动态 datas 陷阱**：若 spec 的 `datas` 列表中硬编码了当前不存在的文件（如 `('version.json', '.')`），PyInstaller 在无环境变量且无对应文件时会直接退出（exit 1）。正确方式是仅在确定存在有效元数据时动态将临时文件加入 datas（`*version_datas`），且临时文件生成在独立系统临时目录并在退出时通过 `atexit` 清理，严禁在仓库根目录留下脏文件，亦不可把工作区残留的历史旧 `version.json` 意外打包。
- **映射编辑权限的控制字符与超长防绕过**：规则字符串、映射字段与外部稳定键必须使用 `_has_control_chars()`（检测 ASCII < 32 及 127-159 范围）与 `_TEXT_LIMITS` 检查。如 `{"incident": "FM-1\u0000"}` 这类包含控制字符或超长 JSON 必须 fail-closed 判定为 `manualEditable=False, PROJECT_STATUS_INVALID_MAPPING_READ_ONLY_REASON`；且在 `apply_project_status_manual_update` 与 `update_project_status_deliverable` 事务开启后立即检查，拒绝时不得对业务行、阶段、字段归属或审计记录产生任何写副作用。

## 2026-09-14 — 生产测试双 EXE 已构建并完成离线冒烟

- 使用 canonical `tools/build_excel_bundle.ps1` 生成 `dist/VSE-Production-Test-20260914/`，包含 `VSE-WebUI.exe`、`VSE-ExcelWorker.exe` 与 `SHA256SUMS.txt`；清单哈希已用独立 `Get-FileHash` 重新核对。
- 依赖隔离验证从 `.runtime/production_exe_smoke_20260914` 工作目录完成：Worker `--help` 返回 0；WebUI 本机 `/` 和 `/api/overview` 返回 200。one-file WebUI 启动链曾留下实际监听进程，已按端口核对其精确可执行路径后终止，端口复核已释放。
- 全量回归为 **1997 passed, 3 skipped / 183.89s**，项目地图检查通过。构建日志中的 `xlwings.pro` LicenseError 仅影响可选 pro 子模块收集，不影响标准 Worker 打包；后续目标机仍需真实 Excel/Office 验收。

## 2026-09-14 — 第四轮分页缺陷已修复并全量验证
## 2026-09-14 — 第四轮分页缺陷已修复并全量验证

- `services/tdc_crawler.py` 增加严格分页整数解析，size 与请求不一致时不合并且不授权；显式无效页号不会再被默认值掩盖。缺失字段与 nullable total/pages 按旧兼容处理；零总数/零页数的空结果合法。
- `services/aras_crawler.py` 校验 Result 和全部 EWO Item 页号；错页、重复 Item ID 在合并前拒绝。只比较整页内容无法拦截缺 ID 的局部重叠，因此采用行内容哈希并跟踪有/无 ID 切换；有明确不同 Item ID 的相同业务内容仍允许。
- 两处旧测试需按新合同处理：数模 max_records 夹具应明确 size=3，不能靠默认 size=2；EWO page=unknown 的旧容忍测试应改为拒绝。最终持久分页用例 62 项，爬虫相关 154 passed，全量 1997 passed / 3 skipped。
- 原审计复现脚本断言漏洞存在，修复后不应继续以其 exit 0 为验收目标；使用 `tests/test_crawler_pagination_integrity.py` 与文档中的最终验证记录。

## 2026-09-14 — 第四轮审计新增未修复分页边界

- 已用真实 JSON/SOAP 解析加合成 HTTP session 证明：TDC 请求 size=100 而响应 size=2、无 total/pages 时，两条满页被当 short_page；current=0/invalid 在解析器中变成请求页号；Aras EWO 请求第二页返回 page=1 的短页，或连续重复 Item ID 后空页，仍返回 complete=true。两侧完整性门禁均接受。
- 防止误判：仅检查 `_crawl_all` 的 result.page 不足以证明协议校验可靠，必须检查解析器是否已把显式错误默认成请求值；尾页判断必须考虑有效分页大小；Aras 不能假定 TDC 的修复自动覆盖自身路径。
- 本轮未修产品代码。完整复现输入、影响、方案与验收合同在 `docs/AGGREGATE_SYNC_AUDIT_20260914_ROUND4.md`；403 项既有相关测试通过不代表上述新增边界通过。

## 2026-09-14 — TDC 分页完整性再次审计与修复

- 根因：`_crawl_all` 使用未去重的 `accumulated_count` 作为 `total_end` 证明，且没有验证 `TDCPagedResult.page` 是否等于请求页；因此重复页或矛盾的 `total/pages` 元数据可以被完整性门禁接受。
- 修复：请求页号错配时不合并该响应并返回 `inconsistent_page`；达到 total 但声明仍有后续页时返回 `inconsistent_metadata`；去重后的结果不足声明 total 或出现重复身份时不返回完整态，并以 `duplicate_records` 拒绝。
- 回归：`tests/test_tdc_crawler.py` 新增三项红绿测试；原审计合成脚本验证连接器与映射发现两侧均拒绝修复后的结果。相关套件 **270 passed**，全量 **1935 passed, 3 skipped**；地图、编译、Node 契约与差异检查均通过。

## 2026-09-14 — 聚合同步第二轮审计修复闭环

- 请求级 discovery 证据必须由请求开始时冻结的规范化规则签名；不能在外部请求返回后从当前 binding 回读规则。合法的未保存筛选仍可先形成证据，之后再保存/启用；请求身份不含凭据。
- 完整性不是 `rows` 非空或 `len(rows) == limit` 的推测。TDC 只有 `reported_pages`、`reported_total`、无矛盾的 `empty_page`/`short_page` 等明确停止证据才能 complete；页间 total/pages 矛盾要以 `inconsistent_metadata` fail-closed。Aras/TDC discovery 与同步执行共享完成态白名单。
- 历史计数需要从当前 binding 推导签名，并在有有效规则时归一化比较当前稳定键；聚合绑定的稳定键是 NULL。请求局部签名不能强行受旧 binding 稳定键限制，否则会破坏“先发现、后保存”的流程。
- 完整候选缓存是有界脱敏行集合，不是展示样本；展示可以截断到 200，候选写入口径仍可到 1000。mapping signature 用于记录缓存身份，mapping 改变时必须从完整缓存重算，不能继续读取旧聚合字符串。
- 旧测试夹具缺失 `config_signature` 时应迁移夹具生成合法当前签名，不能放宽生产校验。最终全量回归固定为 1932 passed / 3 skipped；证据日志位于 `.runtime/review2_repro_final.log` 和 `.runtime/review2_full_final3.log`。事务回归的并发侧应直接尝试换绑，才能验证产品写事务保护而不只是验证任意 SQLite 锁。

Environment pitfalls, failed attempts (do-not-retry), and verified root
causes. Rewritable wholesale at checkpoints — but never delete *why* a failed
attempt failed; prune only entries that no longer apply. Root causes that are
locked by regression tests are noted here for orientation; the tests in the
repo are the authoritative record.

## 2026-09-02 — 数模 tdc_data_model track (ZCode session 2)

- **No openpyxl/pandas on this host's Pythons** (venv 3.11 and system Python
  both lack them; the product ships xlsx via Win32 COM instead). Do-not-retry:
  `pip install` into the user env. Read-only xlsx structure inspection works
  with stdlib only (`zipfile` + `xml.etree`, sharedStrings + sheet XML) —
  kept at `.runtime/sm-review-inspect-xlsx-stdlib.py`.
- **`python -c` with multi-line/multi-arg quoting swallows output** in this
  cmd-compatible shell (exit 0, no stdout). Write a script file under
  `.runtime/` and run it instead.
- **summarize dead-code trap**: when adding a per-report `incomplete`
  computation above the result dict, the dict still returned the old
  `total - completed` expression — caught because the test-first contract
  asserted the contracted value (general-purpose agent reported it as a
  production-bug stop instead of patching). Lesson: per-report summary
  branches must be paired with a same-commit assertion on the summary key.
- **classify_overdue guard ordering**: the generic
  `if not stage or stage == CLOSE: not_applicable` runs before per-report
  branches; any report whose `stage` dimension is NOT an approval stage
  (数模 stage = 项目/车型) must be classified BEFORE that guard or empty/
  conflicting values silently bypass its overdue rule. Locked by
  `test_tdc_overdue_does_not_depend_on_project_value`.
- **SQLite CHECK whitelist extension** requires table rebuild; recipe and
  recovery (leftover `*_rebuild` table is dropped on next init) locked by
  `test_form_snapshot_check_constraint_rebuild_allows_tdc_data_model`.
  `PRAGMA foreign_keys=OFF` is a silent no-op inside a transaction — the
  rebuild must run before any DML opens the implicit transaction in
  `init_database`, then commit and re-enable FK inside `_migrate_schema`.

## Environment & tooling pitfalls

- Host is Windows with **no bash and no WSL**. SDD/workspace scripts that
  require bash fail; create the equivalent files manually (observed
  2026-09-01). Shell is cmd-compatible; `head`/`tail` etc. do not exist.
- **AGY CLI headless permission denials.** The local AGY worker
  (gemini-3.7-flash, sandboxed) cannot prompt for tool permissions in
  headless mode. Symptom: exit code 0 with stderr
  `jetski: no output produced — a tool required the "command" permission that
  headless mode cannot prompt for, so it was auto-denied.`
  FAILED ATTEMPT (do not repeat): delegating UI implementation to AGY on this
  host lost 6 runs on 2026-09-01 (TASK-20260901-DELIVERABLE-UI R1–R5, each
  ending `codex-takeover-required`, zero diffs produced). Until the
  permission flow is resolved, the lead/Main session implements UI and
  command-heavy work directly and reserves AGY for tasks whose required
  commands are pre-authorized in the sandbox. Fix in progress: `agy_cli.py`
  now classifies zero-exit denials as `blocked` (committed in `785c650`).
- `.agents/runs/`, `.runtime/`, `.superpowers/sdd/` are gitignored and
  local-only. Never treat their contents as recoverable state.
- Git CRLF warnings on this working tree are benign (autocrlf conversion
  notices), not corruption.
- The repository-wide `python -m flake8` command recursively scans
  `.agents/worktrees` and `.venv` because they are not in `setup.cfg`'s
  exclusions; it therefore returns baseline diagnostics unrelated to the
  migration. Scoped flake8 over the eight hardening Python files passes.
- UTF-8 mypy under both the system Python 3.14 and repository `.venv` Python
  3.11 reports the same 69 existing errors in 13 files. Do not attribute
  those errors to the hardening batch without a new, line-specific diff.
- Full validation of Aras/TDC endpoints requires domain authentication or
  local mock fixtures; production-network acceptance is only claimed when
  production credentials are actually used (so far: never — offline synthetic
  verification is the norm).

## Verified root causes (locked by tests — repo is truth)

- XLSX WebUI preview rejected official workbooks whose single sheet XML
  exceeded the old 32 MB member cap → caps rebalanced to 64 MB per member /
  96 MB total (committed in `785c650`; `tests/test_xlsx_preview.py`).
- NCR progress/vault-download timed out under the default receive timeout →
  240 s receive timeout on those paths (committed in `785c650`;
  `tests/test_aras_crawler.py`).
- DPAPI vault `resolve()` context swallowed consumer exceptions (e.g.
  connector failures raised inside the context) as `CredentialVaultError` →
  consumer exceptions now propagate untouched (committed in `785c650`;
  `tests/test_settings_security.py`).
- AGY `blocked` classification missed headless denials that exit 0 →
  stderr/stdout denial markers now checked before exit-code logic
  (committed in `785c650`; `tests/test_agy_cli.py`).

## Stale-doc warnings

- `README.md`: claims CLI-only/"zero web framework", contains a stray
  `ACCEPTANCE_TEST` line, and its directory table predates `web/`, `tools/`,
  and the scheduler services. The real interfaces are the Flask WebUI
  (`webui.py`) plus the CLI (`main.py`).
- The 2026-06 four-role agent subsystem was retired and deleted on
  2026-09-02: `.codex.yaml` plus `docs/agents/project_state.md`, `task.md`,
  `review_feedback.md`, `role_*.md`, `SOP_worker_coding.md`,
  `implementation_plan.md`, and the consumed sprint plans
  (`PROJECT_OVERVIEW_*`, `FRONTEND_REDESIGN_EXECUTION_PLAN`). Recover from
  Git history if ever needed. Current rules: `AGENTS.md`,
  `tools/agents/README.md`, `.agents/config.json`.

## Hypotheses (clearly labeled; promote only after verification)

- (2026-09-02, unconfirmed) The uncommitted hardening batch is post-release
  fallout from SDD Task 6 verification. Confirm with commit history or the
  user before treating as fact.

## 2026-09-02 — deliverable UI redesign checkpoint

- The UI redesign is paused at the preview gate. Architecture and the NCR
  aggregation grain are confirmed by the user; no production code was changed
  for this redesign.
- Read-only analysis of the supplied workbooks verified the relationship
  `EWO 1:N NCR 1:N NCR detail rows`: 387 unique NCRs, each with one EWO; the
  NCR detail workbook has 3768 rows and 366 NCRs with multiple detail rows.
  Use `.runtime/ncr-ewo-cardinality-20260902.json` only as local evidence;
  it contains field-level counts and no business identifiers.
- Confirmed aggregation: NCR progress status/trend counts distinct
  `NCR编号`; NCR detail status/trend also counts distinct `NCR编号`; NCR
  detail cost charts sum detail rows; department is the all-region total and
  section is `区域`.
- The prior preview regeneration was interrupted after the old ignored
  `.runtime/deliverable-forms-preview.html` was removed. Recreate it before
  any production-code edit; this is not source-code loss.
- Do not include workbook rows, credentials, cookies, tokens, or passwords in
  the preview, memory, ZCode handoff, logs, or tests. Use real headers and
  synthetic/redacted rows only.

## 2026-09-02 — Codex takeover repairs after ZCode quota exhaustion

- **EWO default filter key mismatch.** Stage B initially persisted and injected
  `department` for both EWO and PAA. `ArasArchiveConnector._ewo_filters()`
  accepts only `responsibleDepartment`; fake runner connectors did not expose
  the error. Fixed the seed migration and runtime fallback, including cleanup
  for the exact early incorrect built-in value. Locked by archive seed/admin
  and runner contract tests.
- **NCR entity/row grain mix-up.** Form summaries counted every physical row,
  inflating NCR progress duplicates and NCR detail status metrics. Added the
  sanitized `ncrNumber` dimension and a stable representative-row projection
  for status metrics only. Costs and table rows remain physical-row grain.
  Locked by duplicate progress/detail tests.
- **TDC official export mapping gap.** Official TDC XLSX rows use Chinese
  contract headers while the list API uses English keys. The old dictionary
  path therefore produced empty dimensions and values in snapshots. Added a
  header-detection path that restores positional values before normalizing.
  Locked by synthetic official-header regression coverage.
- **Frontend filter transport gap.** Stage B rendered overdue/relation-EWO
  controls but omitted both keys from the query builder, and multi-select
  reloads discarded newly selected values. Both are fixed and covered by UI
  static contract tests.
- Final offline validation after these repairs: `1658 passed, 2 skipped`,
  compileall/Node check/build passed; mypy remains the known 69-error baseline
  and scoped flake8 retains only the known `core/db_manager.py:37 E305`.

## 2026-09-02 — Codex read-only audit findings

- **NCR missing-identity collapse:** `_safe_text(None)` returns the literal
  `"None"`; the new NCR representative projection consequently treats blank
  `ncrNumber` values as one shared NCR. A synthetic two-row case returns
  `summary.total == 1`. The untouched local database reproduces the same
  symptom: NCR progress has 17,055 stored rows but the current view matches 1,
  and NCR detail has 74 stored rows but the current view matches 1.
- **Legacy snapshot incompatibility:** the local database is still schema v11
  and its existing form snapshots have no `keyColumns` or `overdueRules`.
  Startup migration upgrades the table constraint but does not rewrite the
  stored schema, dimensions, or historical summaries. `view()` serves the
  stored schema and unfiltered trend summaries, so an existing installation
  can show a current summary and historical trend at different grains.
- **NCR source aliases:** the existing snapshot contains a `完成` status which
  the current aliases do not classify as `CLOSE`; `LEADER审核` and
  `财务高级总监批准` are also not in the current node aliases. Their exact
  mapping to approved nodes needs business confirmation before production
  acceptance.
- **Sync observability/completeness:** an unreadable NCR workbook returns
  `form_rows=None` and record count zero, while the archive runner finalizes
  the source run as success. Form projection exceptions are likewise logged
  and hidden behind a successful run. TDC/NCR workbook parser truncation flags
  are not propagated, so bounded partial form snapshots can also look like
  complete successful syncs.
- Focused form/runner/connector tests: `162 passed`; full suite:
  `1658 passed, 2 skipped`. These tests do not cover the above legacy, blank
  identity, source-code status, parser-truncation, or projection-failure cases.

## 2026-09-02 — Codex repair and bounded ZCode cross-audit

- Added regression coverage and fixes for blank NCR identity handling, legacy
  schema/trend/status compatibility, NCR `完成`, TDC status code `4`, numeric
  and short contact masking, independent filter-option discovery, and archive
  form-projection/truncation observability.
- Archive projection is now checked before source-run success is finalized. A
  projection or verified-completeness failure finalizes the same run as
  `needs_attention` with the collected artifacts, preserving the last good
  form snapshot.
- Verification completed with `1671 passed, 2 skipped`, clean repair-scope
  flake8, clean target-service mypy under UTF-8/import-skip mode, and a passing
  isolated dual PyInstaller build. Full mypy remains the documented 69-error
  repository baseline.
- The configured local AGY worker was invoked in an isolated worktree for the
  requested cross-audit. A corrected bounded retry still hit the same
  headless `escalate_admin` denial and produced no findings or edits. Never
  weaken sandbox permissions or use `--dangerously-skip-permissions` to retry;
  treat this as an environment-blocked cross-audit and rely on Codex evidence
  until the exact project-level permission is approved.

## 2026-09-02 — NCR progress live response compatibility

- The built WebUI reached ARAS successfully, but the initial parser rejected an
  HTTP 200 response because the `<Result>/<Item>` type value was not the fixed
  `sgmw_outputFileRecord` spelling. A sanitized live-shape probe confirmed a
  valid `<Result>` item with a non-empty `_file` relation.
- `ArasCrawlerClient.parse_ncr_progress_response()` now scopes discovery to the
  `Result` subtree and accepts an `Item` only when it has a non-empty direct
  `_file` child. It still rejects empty/malformed results and never falls back
  to `Message` content.
- Regression and real validation passed: parser/Web routes `126 passed`, full
  suite `1673 passed, 2 skipped`, fresh dual build passed, and the fresh EXE
  returned 500 NCR progress rows with no browser console errors. No raw XML or
  credential value was persisted.

## 2026-09-02 — ZCode audit and Antigravity repair boundary

- ZCode was verified independently before the AGY repair attempt. Session
  `sess_8471cad2-b3f8-49d9-a956-7f9f22546a1c` used the configured
  `gemini-3.7-flash-high` provider, completed the requested read-only audit,
  ran the exact focused pytest command (`151 passed in 6.43s`), and ran
  `python -m compileall -q services core web` successfully. The model report

- **终审加密容器第 0 期落地后的实测事实（2026-11-11，本轮确认）**：
  ① `services/xlsx_preview.read_xlsx_workbook_preview` 在打开 `ZipFile` **之前**按 16 字节前缀嗅探；容器 → `XLSXEncryptedContent(reason="encrypted_container")`，
  不探测偏移 1024、不剥头。② `official rows` 的表头不符现在带 `col_index`（少列给缺失位、多列给多余位），可用于诊断但**不得**回显列值。
  ③ 部署自检端到端实测：把冻结包复制一份后容器化 `plugins/sign_daily/importer.py` 并改动一个静态文件，
  宿主 `/api/version` 报 `manifest_ok=false` /「2 个文件被容器化或被改动（其中 1 个是加密容器）」，
  该插件状态 `failed` 且错误文案是「部署文件被容器化…用解压工具重新解压」，其余插件照常加载 —— 不要再用「代码 bug」解释这类启动失败。
  ④ 第 1 期探针在**冻结包**里实测通过：`VSE-WebUI.exe --sign-daily-probe <明文样本>` → `headerMatch=true`、`rows=810/cols=47`、
  `lineage.parentImage=VSE-WebUI.exe`、`frozen=true`，即"VSE 拉起的子进程里 Excel 仍读到解密视图"在这个样本上成立。
  **仍未证明**：真机（那台加密终端）上的容器样本、无控制台形态下的句柄行为、超时后是否残留 `EXCEL.EXE`（本机超时测试确有一个残留，已按 PID 清理）。
  ⑤ Excel 由 DCOM 启动、不在 worker 进程树里，杀树杀不到它：探针只保证自己创建的实例 `quit`，真机超时后要人工确认。

- **签署日报 TXT 导入的实测坑（2026-11-11 夜）**：
  ① **Werkzeug 默认把 multipart 里超过 500KB 的文件部分 spool 到临时文件**（`SpooledTemporaryFile`）——只删掉代码里显式的
  `TemporaryDirectory` 并不等于零落盘。`/import-form` 现在用 `FormDataParser(stream_factory=内存流)` 自己解析，
  路由里**不能再碰** `request.form` / `request.files`（一碰就走默认工厂）。
  ② 验证「零临时文件」要同时 spy `tempfile._mkstemp_inner` 与 `tempfile.mkdtemp`；Flask 测试客户端自己也会把大请求体写临时文件，
  所以大文件用例必须手工拼 multipart 字节再 `post(data=bytes)`，否则是测试端在落盘。
  ③ Excel 的 TAB 文本会给含逗号的字段加引号，必须 `csv.reader(delimiter=TAB, strict=True)`；无 BOM 且含 NUL 的输入要先拒绝，
  否则无 BOM 的 UTF-16 会被 GBK「解成功」。`UnicodeDecodeError` / `csv.Error` 的原文不外传（前者带字节值）。
  ④ `@observed` 会把入参与返回的 dataclass 字段记进诊断录制：读内存字节的新入口 `read_xlsx_preview_bytes` 故意不挂它。
  ⑤ `tools/generate_api_endpoints.py` **没有 `--check`**，带任何参数都会重写 `docs/API_ENDPOINTS.md`（本轮误触发过一次，内容只变了生成时间）。
  ⑥ 本机 Claude Code 的 Bash 工具里，heredoc 中的反斜杠会被吃掉一层（`\\x00` 变成真的 NUL、`\\r\\n` 变成真换行）：
  含反斜杠的补丁脚本先用文件写入工具落盘再执行，不要走 heredoc。
  ⑦ 用真实样本走业务入口的本地脚本要照 `tests/conftest.py` 装已认证测试客户端，否则所有写请求都是 401 `SessionRequired`。

- **签署日报 Excel 代读的实测事实（2026-11-12）**：
  ① 冻结的无控制台 `VSE-WebUI.exe` 作为子进程时，`stdout=PIPE` + `os.write(1, …)` 回传帧可用（真 Excel、明文样本，约 2 秒）；
  子进程里要 `msvcrt.setmode(1, O_BINARY)`，否则长度前缀里的 0x0A 会被文本模式改写。
  ② Excel 由 DCOM 启动：子进程在「Excel 进程已创建、hello 帧未发出」之间被杀，会留下命令行为 `/automation -Embedding` 的隐藏 EXCEL.EXE，
  父进程无从认领。不要改成「按进程名 / 新出现的 Excel」去杀：本产品的 Excel 任务 worker 也这样起 Excel。
  ③ venv 的 `python.exe` 是转发器，真正的解释器是它的子进程：hello 里的 PID 不等于 `Popen.pid`，协议校验不能要求相等。
  ④ B 样本经 Excel `Value2` 取回时只有三个计数列是 float，其余全是 str/None；规范化后与 zip 读取 38023 格全等。
  ⑤ 授权文件在加密终端上不能用记事本新建（会被容器化、程序读不到），只能随 zip 用解压工具落盘。
  ⑥ 本会话的自动权限分类器拒绝了 `taskkill` 结束 EXCEL.EXE（即使是测试自己留下的实例）；需要用户手动结束或放行。
