# IDC AI Pro 全量迁移 Phase 0 验收与签收

适用方案为修订版方案一 v2（A-1″ + B-2/B-1′）。默认以 B-2 的受支持入口接收官方原件。B-1′ 无人值守导出需由产品侧提供并签收稳定的只读接口。看板只读，台账修改经单写入者和版本校验发布。

现场登记：终端及策略版本 ______　AI Pro 版本 ______　用户角色 ______　验收批次 ______　业务负责人 ______

## 一键执行

在 Windows PowerShell 中进入包含 tools/aipro 和 services 的仓库根目录。需要 Node 22 和 node:sqlite。传入标准 XLSX 真件时使用受管 Python，脚本会自动查找，也可传 -PythonExe。Python 仅用于解包表头和 SQLite 独立读回。

**开发机合成验证**

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools/aipro/phase0_spike/run_phase0_spike.ps1 -SyntheticOnly -NodeExe "E:\IDC AI PRO\IDC AI PRO\resources\bin\node.exe"
~~~

开发机仅有系统 Node 22 时可运行下方命令。Windows PowerShell 的 -File 入口用一个逗号分隔的字符串传递子集。在 PowerShell 会话中直接调用脚本时，也可以传 -Only @('S1','S5')。

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools/aipro/phase0_spike/run_phase0_spike.ps1 -SyntheticOnly -AllowSystemNode -Only "S1,S5"
~~~

**公司加密终端预检**

在目标策略覆盖的本地 NTFS 盘中选独立输出目录。默认示例位于用户本地应用数据目录，可按现场策略替换。使用普通用户和受管 Node，由终端策略负责人记录目标目录的实际 DLP 保护状态。

~~~powershell
$spikeOut = Join-Path $env:LOCALAPPDATA 'VSE-Phase0-Evidence'
powershell -NoProfile -ExecutionPolicy Bypass -File tools/aipro/phase0_spike/run_phase0_spike.ps1 -OutputDir $spikeOut
~~~

仅在核对 S3 存储形态时显式开启元数据审计。审计汇报目录状态、可读项、v1: 项和令牌字段形态计数。iBOM 样本应为浏览器直接导出的 47 列原件，输出目录需位于原件目录之外。

~~~powershell
powershell -NoProfile -ExecutionPolicy Bypass -File tools/aipro/phase0_spike/run_phase0_spike.ps1 -LiveAuditMode -Only S3 -OutputDir $spikeOut
$ibom = Read-Host 'iBOM 47 列 XLSX 原件的绝对路径'
powershell -NoProfile -ExecutionPolicy Bypass -File tools/aipro/phase0_spike/run_phase0_spike.ps1 -Only S2 -IbomSampleXlsx $ibom -OutputDir $spikeOut
~~~

控制台的 ReportDirectory 指向本次 run-ID。默认输出父目录为 %TEMP%\vse-aipro-phase0。证据包括 phase0-report.json、phase0-report.md，以及 S5 通过后生成的 phase0-dashboard.html、phase0-details.xlsx。各次运行结束后清理临时数据库、令牌夹具、状态文件和台账 CSV。

| 结果 | 签收口径 |
| --- | --- |
| PASS | 该条自动断言已通过。现场签收依据本页对应行的责任人和实测证据。 |
| FAIL | 自动门禁失败，进程退出码为 1。记录错误码及复测条件。 |
| SKIP | 此项未选择或未提供该可选探针的输入。 |
| MANUAL_PENDING | 仍需宿主、终端策略、真实业务来源或责任人确认。 |

## S1–S6 现场量化门禁

| 项目 | 现场执行与应保留证据 | Go 阈值 | No-Go 动作 | 结果 | 证据文件路径 | 实测数值 | 签收人 | 日期 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| S1 DLP、SQLite、恢复 | 在真实目标策略目录以受管 Node 跑 S1。核对 WAL、SHM、回滚日志和 checkpoint。另做目标备份恢复、Excel 配置导入，并提供受支持读者的业务摘要比对。 | WAL 与 DELETE 各 100 次提交、busy_timeout=10000、读写无冲突；各 ≥10 次分阶段强杀，重启均 integrity_check=ok，已确认事务丢失 0。主库 checkpoint 前后 SQLite 头正确，所有 SQLite 文件检查无 DLP 容器头。恢复和读回摘要差异 0。 | WAL 失败先复测 DELETE 单文件事务锁。仍失败时用同一恢复断言验证不可变快照。快照门禁失败时暂停持久化迁移。 | MANUAL_PENDING |  |  |  |  |
| S2 锁号熔断与双源 | 核验只读入口遇过期、401、403、302、登录页、浏览器忙的状态。连调 4 次并重启一次，人工重认证后只读探针 200 才解锁。分别导出 iBOM/TDC 47 列原件，结合 0A/0B、C1-4b、C1-4d 取证。 | 登录请求、密码提交、Profile 争用、错误快照发布均 0。重启仍标过期且保留旧快照。两源 47 列原件通过，48 列汇总拒绝。行数和状态差异 0，覆盖同单多零件、双源冲突、多签署人，连续成功 3 次。动态参数正确，导出目标耗时 ≤15 s。 | 关闭该站无人值守，保留过期标记和最后成功快照。保留官方或人工原件交接，动态请求格式由产品确认后复测。 | MANUAL_PENDING |  |  |  |  |
| S3 Aras | 执行 S3 元数据探针。用产品支持的只读交接或人工官方原件验证 EWO/PAA/NCR 覆盖，记录 SOAP/Vault 可用性、筛选范围、文件头和 409 次数。 | 明文仅返回结构，v1: 立即阻断。令牌值泄露、刷新和写回均 0。EWO 官方原件 111 列，逐单差异 0，连续成功 3 次，丢失生成响应时重复生成 0。B-1′ 走正式接口，SOAP 200、下载明文、409 为 0。 | 继续 B-2 官方或人工出件。未覆盖的业务范围单独登记并暂缓指标发布。 | MANUAL_PENDING |  |  |  |  |
| S4 TIR | 执行 S4，再通过受支持入口或官方移交核对目标筛选、50 列表头、Excel 行数和帆软分页计数。记录错表头后的游标与最近成功归档。 | 首 4 字节为 50 4B 03 04，筛选及行数差异 0，连续成功 3 次，每次 <60 s。错任一列立即拒绝，游标及快照原样保留。 | 保留官方或人工出件，由用户在宿主重认证并按需重拉。暂停无人值守归档。 | MANUAL_PENDING |  |  |  |  |
| S5 看板与台账 | 在 AI Pro 对话嵌入区及右侧抽屉实测看板、类别筛选、关联工作簿。以约 10 MiB 的 XLSX 补测宿主 Office 预览。通过 human.table_edit 或候选入口确认 50 行 diff，回读 784 行并回退。 | HTML ≤409,600 B，6 类、Top-100，外链、浏览器存储、直下载及 CSP/SecurityError 均 0。抽屉首屏 <500 ms，明细可预览。784 行逐字段一致，50 行 diff 明确，两笔过期版本 100% 冲突且覆盖 0。 | 截断大明细并下沉工作簿。台账保留 CSV/Excel 往返与单权威写入，暂停受影响的编辑入口。 | MANUAL_PENDING |  |  |  |  |
| S6 零额度、租约、日志 | S6 跑 100 轮，每轮 1 持有者、2 竞争者、5 读者。执行下方宿主与计划任务矩阵，检查任务历史、产物、异常和附件名。第二台机器确认权威版本及恢复责任人。 | 重复、丢更新、半发布、覆盖、敏感命中均 0。同幂等键生效 1 次，越界及重解析路径 100% 拒绝。所选调度模式连续 20 次，模型会话及用量均 0，锁屏运行无弹窗和死锁。 | 禁计划任务时改验原生 Trigger 与启动漏跑补偿。仅开放已签收的运行状态与单权威写入。 | MANUAL_PENDING |  |  |  |  |

S1 文件头口径：SQLite 主库前 16 字节为 53514c69746520666f726d6174203300。WAL 有独立文件头，TRUNCATE checkpoint 后可为零字节。SHM 和回滚日志使用各自的格式。所有文件均不得以 17da5fa01633cd9abc5b6cbf14aa1e33 起始。

## S6 调度实机操作

**AI Pro 原生 Trigger**

普通成员安装、重启、升级与回退各做一次。通过产品侧入口新建验收用脚本型工作包，在原生 Trigger 绑定唯一的 script 阶段。以下为脚本阶段等价命令。宿主中分别填写可执行文件 powershell.exe 及其参数，使用脚本和输出目录的绝对路径。由宿主计量证明连续 20 次模型会话、模型用量均为 0。

~~~powershell
$spike = (Resolve-Path -LiteralPath tools/aipro/phase0_spike/run_phase0_spike.ps1).Path
$spikeOut = Join-Path $env:LOCALAPPDATA 'VSE-Phase0-Evidence'
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $spike -SyntheticOnly -Only S6 -OutputDir $spikeOut
~~~

**Windows 任务计划**

自动脚本只运行 schtasks.exe /Query。现场人员确认可以建临时任务后，在同一 PowerShell 会话执行下方命令。任务名称自带唯一后缀。先锁屏，等待计划触发。检查报告后删除本次任务。手动 /Run 可提前核对任务配置。

~~~powershell
schtasks.exe /Query
$task = 'VSE-Phase0-' + [Guid]::NewGuid().ToString('N').Substring(0,8)
$when = (Get-Date).AddMinutes(3)
$taskArgs = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{0}" -SyntheticOnly -Only S6 -OutputDir "{1}"' -f $spike, $spikeOut
$action = New-ScheduledTaskAction -Execute (Get-Command powershell.exe).Source -Argument $taskArgs
$trigger = New-ScheduledTaskTrigger -Once -At $when
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Principal $principal -ErrorAction Stop
schtasks.exe /Query /TN $task /FO LIST
# 可选的手动试跑
# schtasks.exe /Run /TN $task
# 计划触发、取证和签收后执行
# schtasks.exe /Delete /TN $task /F
~~~

| 宿主/会话状态 | 选定入口与支持状态 | 完成次数 / 失败次数 | 模型会话 / 模型用量 | 证据路径 | 签收人 / 日期 |
| --- | --- | --- | --- | --- | --- |
| 宿主前台 |  |  |  |  |  |
| 宿主后台或锁屏 |  |  |  |  |  |
| 宿主退出 |  |  |  |  |  |
| Windows 无交互登录 |  |  |  |  |  |
| 重启后漏跑补偿 |  |  |  |  |  |

## r8.1 待签收项

按 [r8.1 零到一部署指南](AIPRO_ZERO_TO_ONE_DEPLOY_GUIDE.md) 与 [生产验收指引](AIPRO_PROD_ACCEPTANCE_GUIDE.md) 执行。真实样本及业务输出在现场留存。签收表登记报告路径、计数与校验摘要。

在 r8.1 部署包解压根目录运行以下命令，依次提供三份原件的绝对路径、对账项目全称和两源上游总数。

~~~powershell
$protectedXlsx = Read-Host '受保护 XLSX'
$tdcXlsx = Read-Host 'TDC 47 列原件'
$ibomXlsx = Read-Host 'iBOM 47 列原件'
$project = Read-Host '真实项目全称'
$ibomCount = [int](Read-Host 'iBOM 上游总数')
$tdcCount = [int](Read-Host 'TDC 上游总数')
powershell -NoProfile -ExecutionPolicy Bypass -File .\run_prod_smoke.ps1 -TestEncryptedXlsx $protectedXlsx -TestRealTdcXlsx $tdcXlsx -TestRealIbomXlsx $ibomXlsx -RealProject $project -RealUpstreamTotal $ibomCount -RealTdcUpstreamTotal $tdcCount
~~~

| 项目 | 现场证据与通过标准 | 结果 | 证据文件路径 | 实测数值 | 签收人 | 日期 |
| --- | --- | --- | --- | --- | --- | --- |
| C1-4b 加密样本 | 将真实受保护样本传给部署包 run_prod_smoke.ps1 -TestEncryptedXlsx。记录真实 DLP 头、退出码 13 / protected_workbook、临时文件残留 0。 | MANUAL_PENDING |  |  |  |  |
| C1-4d 真实 TDC 与双源 | 部署包 run_prod_smoke.ps1 同时提供 -TestRealTdcXlsx、-TestRealIbomXlsx、两源上游总数及真实项目。核对两份 47 列原件及双源明细、48 列汇总拒绝、数字状态码 0、同单多零件及待签状态。 | MANUAL_PENDING |  |  |  |  |
| C1-5c WorkPackage 宿主 | 在真实宿主运行 vse-sign-daily-digest 三阶段，确认 outputs[role]、artifacts、metrics、priorArtifacts 的 role/stageId/SHA-256 及顶层 runId。7 项交付物可打开，记录阶段②失败行为。单独登记纯脚本 Trigger 的额度。 | MANUAL_PENDING |  |  |  |  |

## iBOM 阶段 0A / 0B 取证清单

| 阶段 | 证据及核对项 | 结果 | 证据文件路径 | 实测数值 | 签收人 | 日期 |
| --- | --- | --- | --- | --- | --- | --- |
| 0A DMM 状态 | 草稿、会签中、已发布各 1 张详情。记录顶部卡片、零件数模、内部签署和审批流程的接口路径、请求/响应形状及样本。核对 6 节点、签署矩阵列数及逐人 FINISHED / PENDING owners 语义。 | MANUAL_PENDING |  |  |  |  |
| 0A 文件与动态参数 | 浏览器直接另存原始报表，核对 47 列和行数。用两个项目参数对照导出范围与 x-content-md5 校验结果。记录同单多零件和汇总表拒绝结果。 | MANUAL_PENDING |  |  |  |  |
| 0A SSO、账号范围与交集 | 记录直到 ssoAuth/login.api 的主机和路径、两角色的 totalCount、iBOM 3D- 单号与 TDC 快照交集、TDC 是否仍接收新单。补取 A 面、PAA、EWO 有数据详情。 | MANUAL_PENDING |  |  |  |  |
| 0B 组织确认 | 确认 SOR 归属、Aras EWO/PAA/NCR 是否同期下线、iBOM 本地服务账号和权限、切换及并行期、旧数据保留期。 | MANUAL_PENDING |  |  |  |  |

## VSE-WebUI 退役下线准入

Phase 0 冻结五项能力的业务负责人和对账口径。全部准入行签收后才安排退役。

| 门禁 | Go 条件 | 结果 | 证据文件路径 | 实测数值 | 签收人 | 日期 |
| --- | --- | --- | --- | --- | --- | --- |
| 能力 1 项目阶段主计划 | 现有项目、节点、状态和更新时间可回读，关键口径未解释差异 0。 | MANUAL_PENDING |  |  |  |  |
| 能力 2 六类交付物 | SOR、数模、A 面、EWO、PAA 和 NCR 均有确认的来源与权威快照，关键口径未解释差异 0。 | MANUAL_PENDING |  |  |  |  |
| 能力 3 3D 签署日报及配置 | 双源与名单归属可对账。台账发布、冲突、回退和收件确认均已验证。 | MANUAL_PENDING |  |  |  |  |
| 能力 4 TIR 数据简表 | 50 列官方原件、筛选、行数、游标及归档回读通过。 | MANUAL_PENDING |  |  |  |  |
| 能力 5 定时归档与产物分发 | 日常归档、邮件、飞书、PPT 等必办交付均有宿主入口、权限、责任人和幂等记录。 | MANUAL_PENDING |  |  |  |  |
| ≥14 天并行对账 | 两端并行至少 14 个自然日，逐日留证，关键口径未解释差异 0。 | MANUAL_PENDING |  |  |  |  |
| 备份恢复演练 | 至少一次从备份恢复。记录恢复点、耗时、完整性与关键摘要对账。 | MANUAL_PENDING |  |  |  |  |
| 回退演练 | 至少一次回到上一稳定快照与入口，验证游标、业务产物和后续重跑。 | MANUAL_PENDING |  |  |  |  |
| 低频任务回放 | 至少一次月度任务实跑或等价回放，核对数据窗口、归档及接收范围。 | MANUAL_PENDING |  |  |  |  |
| 最终业务签收 | 业务确认旧客户端承担的必办事项已清零，记录权威工作区、告警接收方及恢复责任人。 | MANUAL_PENDING |  |  |  |  |
