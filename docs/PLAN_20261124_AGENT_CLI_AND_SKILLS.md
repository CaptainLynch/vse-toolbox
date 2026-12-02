# 公司 Agent 接入规格 · 签署日报、项目状态与六大交付物

2026-11-24｜设计基线为本地 `refactor/ux-v2@87b1c9f`｜实施对象为 gpt-6.2-sol｜评审对象为 Carbon。当前工作树落后本地记录的上游 21 个提交。实施时先对目标发行分支复核下列符号、数据库字段和测试，尤其是日报持久化格式。本文规定拟实现的 v1 接口。

## 1. 交付边界与调用顺序

公司 Agent 使用部署好的 `VSE-WebUI.exe`，通过 PowerShell 参数数组调用。exe 可在 Agent 工作区外；调用时当前目录必须是经公司 Agent 确认的工作区。每个 Skill 只分发一份 Markdown。系统 Python、Office、浏览器、网络和 Agent 模型均不参与取数、计算、画图。Agent 负责解释结果、登记相对路径 SVG 卡片、调用既有部门主题/Word/PPT/Confluence 技能，或按用户要求存纯文本邮件草稿。飞书催签输出为可审阅数据，不投递。

执行顺序为 **解析并验证参数 → 定位一个数据源 → 单次一致读或内存合成 → 验证项目与门禁 → 业务口径 → 白名单投影与脱敏 → 生成工件 → 发布 JSON**。数据库读取与文件生成分开，渲染时已释放事务。查询默认只写 stdout。所有工件必须由显式参数申请；被阻止的日报在内存投影前即切断所有内容出口。

| 模式 | 可读输入 | 输出边界 |
|---|---|---|
| 日报 archive（默认） | 当前项目库中指定业务日、业务车型已经生成的日报 | 保留生成时的口径、范围和门禁；可生成三图及图文 EML |
| 日报 fixture / txt | 内置虚构记录或工作区内合规的 Unicode TAB 导出，基线可选 | 无 SQLite；标明合成/人工来源和配置来源；可生成三图。fixture 可演练 EML，真实人工 TXT 保留既有手工模式限制 |
| 项目概览 | 选择的项目库、主计划、里程碑、交付物、绑定及分析/表单快照 | 状态、进度、新鲜度、可选风险图 |
| 六表单 | 当前项目库的最新已提交表单快照、科室规则、D5 有效声明 | 确定性统计、重点单件、可选分布图；不发起抓取、刷新或查单 |

## 2. 哨兵、导入图与冻结包

`webui.py` 底部先 `multiprocessing.freeze_support()`，再按 `sys.argv[1]` 分发 Excel worker、日报探针及代读子进程，最后才进 Web 主函数。增加同级精确匹配 `--agent-cli`，转发 `sys.argv[2:]` 到 `services.agent_cli.main`，返回整数退出。将现有模块顶层的 `urllib.request/error`、`webbrowser` 等浏览器探测依赖移进 Web 专用函数。保留普通启动、`--help` 和既有哨兵行为，Agent 自己的帮助独立解析。无需构造 Flask app、空 host 或启动端口。

**装包选择。** `VSE-WebUI.spec` 的 `EXE(console=True)`、`PYZ(a.pure)`、`COLLECT` 与末尾 `_copy_plugins` 要分别看待。core/services 的 Python 模块随冻结导入器提供，`_internal/core/report_headers.json` 是数据文件；`plugins/sign_daily` 在 exe 旁，有相对导入和相对 `__file__` 的 seeds。不能假设 `_MEIPASS/plugins`、CWD、系统 site-packages 能定位它们。不要调用 `host.registry` 或 `backend.register`。独立的业务数据根也绝不能作为 Python 模块搜索路径。

采用**构建时从同一源码收集小型私有包**。spec 在构建临时目录生成普通包 `_vse_agent_sign`（空 `__init__.py`），逐个原样复制 `rules.py/settings.py/service.py/importer.py/mail.py`；相对导入天然落在该包。把临时父目录加入 `Analysis.pathex`，hiddenimports 显式列私有包及五个模块、`services.agent_cli` 各分支和选用的共享 services。将同源 `seeds/{roster.csv,long_cycle.csv,seed.json}` 作为 datas 放到 `_vse_agent_sign/seeds`。保留 `core/report_headers.json` 与 exe 同级插件整树，绝不收集整个插件为 hiddenimports。源码态用仓库确定的 `plugins.sign_daily` 命名空间和同五个叶模块；冻结态只用上述私有包。两个入口都经过一个固定名字的适配器，不接受用户指定模块。源码运行用绝对路径启动仓库 webui.py，源码目录受信；冻结态不加 CWD、可写插件目录或 Skill 目录到 sys.path。测试从另一个 CWD 启动。

发行清单记录五模块、种子、相关业务格式及 chart.js 的 SHA-256，构建时检查原样收集。返回能力字段 `signContractVersion`；归档读取按持久化契约校验。独立签名插件可能先于宿主升级：通过 exe 旁固定插件文件的只读摘要与发行清单比较（只读文件、限大小、不执行），不兼容的日报命令返回 `blocked/sign_version_mismatch`，引导更新匹配宿主；纯内置 fixture 只依赖包内版本。发布新归档格式时兼容受支持旧版本，不能用当前种子重算历史数字。宿主发布 onedir zip，若改生产者则另发匹配的签名 .vsepkg 并约定升级顺序。

模块适配器用 importlib 按上述两套**代码内固定**的包名前缀和叶模块名加载。这样静态分析不会把源码态的另一套插件也塞进 PYZ；产物清单须同时验证私有模块可导入且没有意外打进公开插件 backend。仅 capabilities 和不需日报的命令不能因未装对应插件而失败。

**三个隐蔽入口需要切断。**

1. `core/db_common.py` 模块求值即 `DEFAULT_DB_DIR = app_root() / "data"`。冻结态 `core/runtime_paths._can_write_data_dir` 会 mkdir 并创建再删除 `.write_probe`。`DatabaseManager.__init__` 也会 mkdir。禁止 CLI 的整个导入闭包触达这两个数据库模块和依赖它们的 repo mixin。
2. `core/section_rollup.py`、`services/project_status_analytics.py`、`services/project_status_deliverable_analysis.py` 顶层为类型注解导入 DatabaseManager。改用 `TYPE_CHECKING` + 延迟注解/只读 Protocol。`deliverable_form_analysis._impl` 间接导入 section_rollup，必须连同该路径做子进程导入测试。`@observed` 的普通无 recorder 路径可直达纯函数；禁调后台录制、`default_recorder()`、日志初始化或后台装饰路径。
3. 日报 `scheduled.build_report` 即使不存库也会读偏好/地址簿并预渲染正文，模块还引入调度、通知；`manual_baseline` 有备份文件路径。CLI 不导入它们。`service.compose` 与 `importer.source_from_bytes` 可窄用，绝不调用 load_source、刷新、Excel 代读、设置保存或基线落库。黑名单应检查实际运行导入，spec 为 WebUI 收集 COM/requests 不等于哨兵运行时需要加载。

## 3. 数据定位与 SQLite 一致读

**区分三个身份。** 安装项目（启动器项目 id）决定数据库文件；阶段 id 决定主计划；日报的 `--project` 和表单的 `--vehicle` 是业务车型。启动器把当前项目根作为 `VSE_DATA_ROOT` 传给 Web 子进程，单独从 Agent 启动 exe 未必继承它。`vse_boot/projects.py` 的登记表在安装根 `state/projects.json`，main 数据库为 `<root>/data/vse_toolbox.db`，其它为 `<root>/projects/<已登记id>/data/vse_toolbox.db`。不要调用可能默认建配置的启动器 API。

定位顺序固定。不接受任意 SQL、数据库 URI 或远端地址。

- 部署方可显式给 `--data-root <绝对本地目录>`，也可由可信启动环境提供 `VSE_DATA_ROOT`；前者优先。只打开其现存 `data/vse_toolbox.db`，禁止失败后换库。显式/环境根与 `--workspace-project <id>` 不混用；清楚返回绑定冲突。不要把数据根和 Agent CWD 混为一处。
- v2 标准 `<root>/app/<version>/VSE-WebUI.exe` 按固定结构读登记表，选择显式登记 id 或一次读得的 active，拒绝路径分隔符、未登记 id、越界/reparse 目标及损坏登记表。注册表读取上限 256 KiB；项目切换后本次仍只读原选定库，返回其 id。阶段 `list` 可同时返回登记项目清单（id、脱敏展示名、active）；不扫其它项目库。
- 源码态默认仓库根；便携 onedir 复用 runtime_paths 的候选位置顺序（exe 目录、LOCALAPPDATA/APPDATA 下 VSE-Toolbox、用户目录、临时目录），仅检查**既有**常规数据库。发现多个候选而无权威根时 `db_unavailable/ambiguous_root`，由部署配置选根。单根模式只暴露当前库的阶段与主计划名，安装项目 id 不可知则为 null。输出不带绝对路径。数据库所在卷必须是本机支持 SQLite 锁的文件系统，拒绝 UNC、映射网络盘和设备路径。

**连接契约。** SQLite ≥3.22 可在活动 WAL 上只读，首个实际读取确定事务视图，之后写者可以继续提交。只读打开可能使用或创建 SQLite 自身协调用的 WAL/SHM 文件；这是与 WAL 写者协作的机制。业务零写的验收对象是主库业务、schema、配置、日志/探针、主动 checkpoint 等，不把 SHM 锁字节或 sidecar 的时间戳当作违例。只读目录已有可读有效 sidecars 也应实际尝试打开。没有权限建立缺失索引、需要恢复或被独占时，以 SQLite 的实际错误为准。禁止通过 WAL 大小、WebUI 进程或写测试判定不可用。[SQLite WAL §5](https://sqlite.org/wal.html#read_only_databases) · [事务语义](https://sqlite.org/lang_transaction.html) · [URI](https://sqlite.org/uri.html)

```python
# 每次调用一条连接。固定 SQL 由私有 reader 执行，业务层只拿 DTO。
uri = existing_local_db.resolve(strict=True).as_uri() + "?mode=ro&cache=private"
conn = sqlite3.connect(uri, uri=True, timeout=0.75,
                       isolation_level=None, cached_statements=0)
try:
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA trusted_schema=OFF")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.execute("PRAGMA busy_timeout=750")
    conn.execute("BEGIN DEFERRED")
    conn.set_authorizer(allow_for_command)
    # 第一个 SELECT 检查 main.sqlite_master 中所需实际表，钉住本次快照。
    dto = read_one_request(conn)
finally:
    try:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
    finally:
        conn.close()
```

authorizer 默认 SQLITE_DENY，只放行 SQLITE_SELECT、已登记 main 表/列的 SQLITE_READ（含固定元数据检查、必要的 rowid 与 count 的空列名），精确枚举用到的纯内建 SQLITE_FUNCTION；事务仅许 ROLLBACK。拒绝来自 view/trigger 的间接访问、所有 PRAGMA（包括关 query_only）、DDL、DML、ATTACH/DETACH、临时对象、扩展加载和其它事务控制；不暴露底层连接。固定预配置 SQL 是唯一例外，早于 authorizer，没有用户输入。使用参数绑定；每个查询有表/列白名单。目录权限失败不改 ACL，不切 `rw`，不设 `immutable=1`、`nolock`，不复制主库、不手工搬运/删除 sidecars、不执行 journal_mode 或 wal_checkpoint。只依赖本机实际 SQLite，capabilities 报版本，受支持版本随 onedir 锁定。[SQLite authorizer](https://sqlite.org/c3ref/set_authorizer.html)

限定每次 DB 读取总时限 4 s（monotonic + progress handler + 分批取数时检查），遇 BUSY/LOCKED 可在剩余预算内完整重开一次。不能在半份结果中续读新事务。超时返回 `db_unavailable/busy` 或 `read_timeout` 可重试。只读目录冷 WAL 缺 sidecars 且 SQLite 报 READONLY/CANTOPEN → `db_unavailable/wal_access`（原因不能确认时用 `open_failed`）；主库缺失 → `db_missing`；必需表/列缺失 → `schema_missing`；损坏 → `invalid_database`，均属 db_unavailable。旧库可选列/表按命令明确声明，缺证据只显示 unknown；可选 D5 人工表缺失须披露 `linksAvailable:false`，人工部分为 null。真正不存在的快照只在相应存储**存在且成功查询**时返回 no_snapshot。

本次在 Windows 本地临时库验证了连接机制：SQLite 3.49.1、WAL 16512 字节、写连接保持打开。读事务看见 [1]，另一连接提交 2 后同事务仍是 [1]，结束事务后再读是 [1,2]，写入请求被 authorizer 拒绝。此证据限于合成库；冻结包及 ACL 矩阵属于发布验收。

## 4. 公共 CLI v1

以下为完整语法。大写词是类型，方括号是可选项，竖线为互斥。根选项一律在子命令之前；选项不允许缩写、重复、隐式布尔或透传。日期严格往返 ISO 日历日期，拒绝时间戳。ID/文本非空、保留精确值、上限 80 个字符（显示名 120），拒绝控制符、通配符和含混的多值；`main|p[0-9]{1,4}` 还须命中登记表。CLI 不接收凭据、邮箱、SQL、JSON 过滤表达式。

```text
VSE-WebUI.exe --agent-cli help [sign-daily|project-overview|deliverable-forms]
VSE-WebUI.exe --agent-cli capabilities
VSE-WebUI.exe --agent-cli [--data-root DIR | --workspace-project ID] COMMAND ...

sign-daily show --project MODEL --business-date DATE
    [--fixture | --input-txt RELTXT [--baseline-txt RELTXT --baseline-date DATE]]
    [--limit N] [--charts] [--eml] [--out-dir RELDIR]
project-overview list
project-overview show --phase ID [--as-of TIMESTAMP] [--limit N] [--charts --out-dir RELDIR]
deliverable-forms list
deliverable-forms query --form FORM [--vehicle MODEL] [--section ROLLUP]
    [--status STATUS] [--overdue overdue|on_time|unknown|not_applicable]
    [--limit N] [--chart risk|section|ncr-cost --out-dir RELDIR]
```

`--fixture` 固定虚构车型 `DEMO-A`，`--business-date` 锚定本日、基线前一天；示例日期 2026-11-24。`--input-txt` 的业务日为人确认的数据日期，基线文件与基线日期须成对且更早。离线模式不能显式选库，不解析部署数据库；将来的日期按业务时区拒绝。archive 不接受基线覆盖。输出类型开关出现才需要且必须有 out-dir，反向组合无效。日报可同时请求图和 EML；TXT 请求 EML 返回 blocked/manual_eml_unavailable，整次不发布工件，可重新只请求三图。`--as-of` 是带偏移的 ISO 时间，统一计算新鲜度和北京业务日；未给则启动时获取一次 aware UTC。`N` 为十进制整数 1..50，默认 10，限制明细、不限制统计。FORM 仅取 §6 六个固定键；`--status` 在该表已支持的规范化筛选值中精确匹配，区别自定义合法状态与非法字段；未知有效文本筛后可为 empty。SOR 不接受归集筛选/科室图；ncr-cost 仅 NCR 明细。对特定表真正不可用的维度返回 invalid_request/unsupported_filter。help（以及 Agent 哨兵内的 --help 别名）和 capabilities 在无库、无插件配置时均可用，返回 schema 版本、命令、互斥关系、formKeys、状态/单位、预算、支持的工件/模式和依赖版本，不遍历数据。

**信封。** UTF-8 无 BOM、一个 JSON 对象加一个 LF；Windows 重定向使用 stdout.buffer 写 bytes；不用 print 受控制台编码影响。stdout 不含进度、日志、usage 或 traceback。解析异常由自定义 argparse error/exit 转成同一信封。辅助诊断默认不写 stderr。每个响应必有以下键，v1 用 JSON Schema Draft 2020-12 的 discriminated oneOf（command + status），additionalProperties:false 校验。下面是合法的无快照响应。

```json
{"schemaVersion":"1.0","command":"sign-daily.show","status":"no_snapshot","data":null,"error":{"code":"report_absent","retryable":false},"meta":{"source":"archive","redaction":"business-minimal-v1","truncated":false,"lists":{},"warnings":[]},"artifacts":[]}
```

| status / 退出码 | 判定及消费 |
|---|---|
| ok / 0 | 有效结果。list 存在六个表单状态，即使其中某张无快照也返回六项的状态 |
| empty / 10 | 已验证有快照但真实零行/筛后为零；返回正常数据结构，适用的计数为 0。有效日报有签完的单、当前无人待办仍为 ok |
| no_snapshot / 11 | 存储就绪但没有所求时日/范围的合格报告，或表单从未发布；data:null，不合成 0 |
| not_found / 12 | 明确寻址的安装项目或阶段不存在；库部署缺失另判 db_unavailable |
| blocked / 13 | 业务门禁、范围/版本无法证明、工件不可合规生成或完整计算超资源限额；data:null，有限枚举原因，可含安全计数，artifacts:[] |
| db_unavailable / 20 | 无法打开/读取一个一致、兼容的库；仅瞬时忙/超时 retryable:true |
| invalid_request / 21 | 参数、组合、输入文件格式/日期、工作区路径或现有目标冲突；error.code 可机械处理，不回显原值 |
| internal_error / 70 | 未分类实现/渲染/发布错误；短固定错误码，不泄漏异常消息；工件集合不发布 |

成功及 empty 的 error 为 null。meta.source 为 archive、fixture、txt、sqlite、static 或解析失败时 null；warnings 为最多 8 个枚举。artifacts 每项为 `{kind,relativePath,mime,bytes,sha256}`；只承认已完整发布的文件。body、SQL、原始 JSON、绝对路径、用户/机器名、stderr 字符串不在公共信封。capabilities 描述每个分支的 data schema，Skill 以退出码和 status 双校验。

**体量约束。** stdout 含换行硬上限 32 KiB，目标常态 ≤8 KiB。列表附 `meta.lists[name]={total,returned,truncated}`，ownerGroups 同时计分组与所列待办，嵌套列表同样截断；按稳定业务排序先取 limit，再逐尾删减以满足 UTF-8 字节预算，最后重测序列化大小。永不剪 JSON 字节或 UTF-8 字符。元数据自身有界（按列表类型统计，嵌套组内用 total/returned）；优先保留门禁、来源、单位、摘要、四态计数和截断提示。文本显示 80 字，备注不出；关键标识不能截半冒充可查询，过长或被脱敏就置 null 并禁交棒。全量计算有单独资源上限：每命令最多读 50,000 行，解码投影总输入 ≤64 MiB；长字段/大 JSON 在解码前限额，逐批加载并加时限。超限 blocked/input_budget_exceeded，没有可信全量统计就不给结果；不以 20,000 行的 repo 默认截断或 stdout limit 做分母。三图每文件 ≤1 MiB，EML ≤5 MiB，工件组 ≤8 MiB；超限整组退出 blocked/artifact_budget_exceeded，不把部分草稿当完整草稿。

## 5. sign-daily 算法与数据契约

### 5.1 定时归档的选择与证明

`core/repos/plugin_schema.plugin_table_prefix` → `p_sign_daily_`。常量在轻依赖 reader 内固定，勿调用可能建 plugin_schema_versions 的方法。`scheduled.ScheduledReportStore.latest()` 是全表按生成时间取一条；`report_row()` 还会覆盖 payload 中的门禁并返回原始 html/text。CLI 不调用两者。第一层候选语句如下，取列和大小预检可拆成同事务内两次查询。

```sql
SELECT rowid, generated_at, data_date, export_blocked, status_gate_json, result_json
FROM p_sign_daily_scheduled_reports
WHERE project_id = ? AND job_id = ? AND business_date = ?
ORDER BY generated_at DESC, rowid DESC
```

绑定 `('sign-daily','daily_report',businessDate)`；遍历同日候选再取首个合格范围，不能先 LIMIT 1。result_json 的 scopeKey 是 **JSON 字符串**，解析后 `projects` 必须精确为 `[requestedModel]`，且 `projectLabel` 相符。空数组、全项目、多车型以及模糊包含不合格。departments 和 watchlistOnly 保留到 scope；有范围收窄的日报必须标明所选科室/关注清单，不宣称全车型全量。已知仅属其他项目的候选无声跳过，只有其它范围时给统一 report_absent；对可能是本项目但格式坏/范围不明、或命中的最新记录损坏/被挡，一律阻止导出，不能回退较早的放行报告。businessDate 来自行，dataDate 和 snapshotAt 是来源数据时间，两者可以不同。输出 stale 及覆盖标记。

**同号跨项目边界。** `rules.build_flows` 用 serial 作字典键；现行 `service.compose` 先聚单再按车型过滤。`flows[]` 输出并无逐行 project，凭同名单标题或对聚合后的 flows 再筛选无法恢复隔离。前向修复限于**显式单车型**，在共享 compose 输入侧按官方“项目/车型”精确投影本日和基线记录，再走原聚单/规则；生成时在 result_json 加 `scopeProof={version:1,project,preGrouped:true}`，保留 watchlist/selectedWithoutData 的既有语义及其它调用兼容。多车型路径不对 CLI 开放。验证所有带 project 的嵌套项（progress.flows、longCycle 各桶等），只白名单投影本项目字段，绝不输出原始 notices/anomalies。旧归档没有证明时，如同事务内保留了**生成时同一份**完整当日及适用基线的来源（可核验不可变标识/内容、时间、覆盖），验证所计入单号不会跨车型碰撞后可读；无可靠来源证据则 `blocked/scope_unverified`，不拿今天的最新表单反证昨天。升级后下一个正常日报直接可读，无需 CLI 修历史库。此兼容限制应出现在发布说明和 capabilities。

**门禁优先于内容。** 校验行 export_blocked(0/1)、status_gate_json.blocked 和 payload 的 exportBlocked/statusGate.blocked（强 bool）。任一为真即 blocked，缺失、矛盾、非法类型或 review 非空却声称放行也 fail closed；只给 long_cycle_review、status_code_unmapped、gate_unverified 等固定原因及安全计数。绝不返回正文、摘要句、原始 HTML、飞书文案、图或 EML，不创建 out-dir；没有 force/proceed 选项。已归档正文即使存在也不读独立 html/text 列，result_json 内同名字段不反序列化到输出 DTO。门禁已关但有数字状态码时 CLI 保守给 blocked/status_code_unmapped。只在安全通过后从结构化数据重建草稿。

### 5.2 无库验收

- `--fixture` 包内构造虚构花名册、长周期规则/结论、两天虚构行（含已签完、新增、退回及加签），标 `synthetic:true`；不能读生产花名册、地址簿、基线或写快照。所有业务数由真实 `compose` 产生。异常夹具由测试注入，量产 CLI 无任意 fixture 路径参数。
- `--input-txt` 与基线只读工作区相对常规 .txt；Excel “Unicode 文本”带 UTF-16 BOM 或 UTF-8 BOM 的制表文本。沿用 `tdc_text_rows.text_encoding_label` 与 `importer.source_from_bytes(bytes,confirmedDate,name="input.txt")` → 官方列严格校验，15 MiB/文件、5000 数据行（表头另计）；拒绝 ANSI/无 BOM、ZIP/Office 容器、坏表头、二进制、无数据、未来日期。已有 TXT 解析器还支持 GBK，CLI 入口有意收窄。只从通过路径校验的同一打开句柄一次限量读，不扫描、备份、转存或回显。人工声明数据日，snapshotAt:null。
- TXT 采用 `Effective.seeds()` 的发行种子及缺省词表/阈值；fixture 注入虚构 Effective。明确 `settingsSource:release_seed|synthetic`；本模式没有本地人工覆盖/确认，不代表某台生产机的配置。使用仅内存 baseline port，提供 `snapshot_dates/snapshot_scope/snapshot_rows/conclusions`，数据与基线先按指定项目选行，`save_snapshot=False,status_gate_enabled=True`。指定基线不同项目、无覆盖或被拒时显示 `baselineRejected:true`、变化 null，绝不偷偷另选日期。输入确属别的项目时返回 no_snapshot/scope_absent，不生成其它车型报告。现有手工导入 /eml 拒绝重算归档；v1 保留真实 TXT 的边界，供 Agent 使用纯文本草稿与 SVG 附件。

### 5.3 放行时的 data

| 字段 | 类型及取值规则 |
|---|---|
| project, businessDate, dataDate, snapshotAt, stale, scope | 单车型、纯日期、可空时间、布尔；scope 含 projects、departments、watchlistOnly、coverage |
| summary, baseline, delta | 取 compose 同名字段，后两项可 null；各含 total、longCycle，每组含 flows、parts、complete、locked、countersignDone（整数），countersignRate、totalRate、t2Rate（百分数十进制字符串或 null，沿用单源一位小数/零分母）；delta 保留正负值 |
| progress | null 或 {baseDate,remainingBefore,remainingNow,remainingChange,newlyCompletedCount,newCount,removedCount,regressCount,items[]}；取 rules.daily_progress 的 totals 和 flows，items 为 serial、kind、remainingBefore/Now、change。共同单变化与新增/消失分别统计，不把离开范围当签完 |
| overdueItems, regressItems | [{serial,stage,days}]、[{serial,remainingBefore,remainingNow,change}]；前者取在途 flows.days 走 mail.day_level 及该报告 thresholds，非停滞天数；后者仅 kind=regress。分别按天数/增量降序、serial 升序 |
| ownerGroups | [{owner,area,flowCount,total,returned,items:[{serial,stage,days,addSign,returned,external}]}]；仅取 rules.flow_rows 生成的 flows[].todo，以 (name,area) 分组、组内按 serial 去重。外区、加签、退回保留，notCurrent、无当前待办不生成接收人。多人同单各有一项；跨组不求总单数。组按份数降序、owner/area 稳定排序；只是待办责任人标识，不补飞书账号或邮箱 |
| longCycle, gates, provenance | {reviewCount,excludedCount,missCount}；{exportBlocked:false,statusBlocked:false}；{synthetic,settingsSource,baselineDate,baselineRejected,scopeProofVersion,seedVersion}，缺失的可选证据为 null。archive 的 settingsSource=stored_report；旧报告无 progress 时给 null + progress_unavailable，不能伪造“无变化” |

归属调用 `rules.flow_department/attribute/current_todo/owed_charts` 的既有结果，申请人、待签人、非当前未签人是三个角色。长周期按当日 Effective 和按车型确认的结论，对基线和当日使用同一口径；待复核看 `service._long_cycle` 生成的 review；比率不从截断列表反算。ownerGroups 只保留业务上必要姓名，fixture 固定假名。交付物卡片同样受脱敏约束。

## 6. 项目状态及六表单的读取契约

### 6.1 project-overview

`list` 返回 `{workspaceProjectId,projects:[{id,name,active}],phases:[{phaseId,displayName,startDate,endDate,updatedAt}]}`。一库的 `project_status_phases` 有 id、display_name 等字段，没有跨库外键；主计划 display_name 在 Web 还可作车型锚点。不能凭计划名拼安装项目路径或把 `VPI-T2` 当车型。项目只来自可信登记表，未知显式说明；阶段以本库实际行排序。限制按 §4 的列表预算（无 limit 参数取默认值）。

`show` 在一笔读事务中按 phase_id 取 `project_status_phases/milestones/deliverables`、现有绑定的安全投影、相关分析/表单的最新快照。沿用 `core/repos/project_status.get_project_status` 的 sort_order,id 顺序。复用 `project_status_contracts` 的 `milestone_display_status/current_stage_label/deliverable_display_state/derive_effective_progress/project_status_board_visible` 与 form/deliverable 关联注册表。以 `web/project_status_boot.py` 既有 serializer 为对照，不导入 web。将其需要的汇总选择及可见项计数条件抽成轻依赖共用函数，避免两份“完成”规则。主计划总体/计划进度取保存值，里程碑日期可 null（待排期）。使用注入时钟的北京业务日，纯日期走 `time_rules.pure_date`，带时区时间归 UTC，旧 naive 值按该来源约定解释并标记，不猜时区。

`project_status_analytics.ProjectStatusAnalyticsService.overview()` 输入/输出均硬编码 VPI-T2，且逐项调 `get_project_status_update_policy`；后者在 repo 中会 `_ensure_project_status_policy`。本 CLI 只需要新鲜度，将解析 last_success_at 与 `unknown / stale / fresh` 抽为纯函数，原 overview 与 CLI 共用，默认 24 h、**严格大于**才 stale。绑定缺失返回 unknown，不创建默认绑定。现存 `read_project_status_update_policy_snapshot` 可作 SQL 语义参考，亦不能把实际 DatabaseManager 接给 CLI。`project_status_deliverable_analysis._deliverable` 同样固定 VPI-T2，`publish` 写缓存。沿用 `latest_link_summary` 的只读结果解释，抽取其纯解析/摘要分支让 CLI 拿已按阶段校验的 deliverableId 和 DTO 调用；有适用明细时用 `summarize_analysis_items`。不可把其它阶段的同名交付物绑定到试点六表。无绑定/分析的合法阶段仍可看主计划，缺证据只影响相应字段。仓库未给某阶段建立表单关系时不推断。

show 的 data 为 `{workspaceProjectId,asOf,phase:{id,displayName,status,startDate,endDate,overallProgress,plannedProgress,currentStage,updatedAt},milestones:[{id,name,date,status,type}],deliverables:[{id,name,source,displayState,effectiveStatus,effectiveProgress,progressSource,boardVisible,snapshotState,snapshotAt,lastSuccessAt,freshness}],counts:{visible,completed,risk}}`。时间/比例/无证据字段可 null。snapshotState 独立为 absent、empty、present 或 unavailable，绑定执行成功时间与快照时间分开。既有 formSnapshotDriven 在零总量时显示 pending_first_sync；保留显示状态，并用 snapshotState=empty 传递真实的“存在且为零”。只公布本阶段白名单字段，不回显 mapping 规则、绑定凭据、审计差异原文或 last_error_message。

### 6.2 deliverable-forms

以 `core/form_registry.FORMS` 的顺序及 `form_definition(formKey)` 的表头/原始来源为准。只开放下表 6 个键；将来 registry 增项需要显式升契约。按 `snapshot_at DESC,id DESC` 选 form_key 的快照，读取同一个 snapshot_id 的归一化明细，保留稳定行序。实现只读 reader 复用或抽取 `core/repos/form_snapshots._decode_form_snapshot_row` 的 JSON 解码语义；当前 repo 导入 db_common，且 `list_deliverable_form_snapshot_rows` 最多 20,000 行；不要继承 repo 或把该上限视作完整数据。按主键分批、计数核实，与存档 row_count 不一致须报 evidence_incomplete，不能计算看似精确的总额。

| formKey | 业务与交棒标识 | 车型、科室、费用边界 |
|---|---|---|
| VPI-T2-D3 | EWO 进度，EWO编号 | model=车型信息，责任工程师专业科室归集；状态/阶段按 EWO 规则 |
| aras_paa | PAA 进度，PAA编号，可附正式 EWO 关联编号 | model=车型，专业科室归集；使用 PAA 自己的阶段期限 |
| aras_ncr_progress | NCR 进度，NCR编号 | model=项目、section=区域；同 NCR 的多行按现有代表行统计状态 |
| aras_ncr_detail | NCR 明细，NCR编号 + 可用的真实零件号 | 状态类指标按 NCR；费用需保留物理明细行；逾期为 not_applicable |
| tdc_data_model | D5 数模，流水单号与实例号分字段 | stage 含原始项目/车型，model 是发布属性。车型按项目件归属及确认关联；section 来自部门 |
| tdc_sor | SOR 定点流程，流水单号 | stage=车型项目，model=类型；无归集维度。逾期、完成及终止/作废由 SOR 规则决定 |

1. **确定输入。** `list` 返回 `{forms:[{formKey,reportType,snapshotState,snapshotAt,rowCount}]}`，逐项区分 absent（日期、计数 null）、empty（有日期、计数 0）、present。只读元数据；整个存储表不存在是 schema_missing。query 对 absent 返回 no_snapshot；已选快照确实 0 行或业务筛选后 0 行返回 empty，给 `emptyReason=source_empty|no_match`。快照有值并无任何异常的查询仍为 ok。
2. **同一筛选流。** 实现分析包的纯读投影（按需提升现有私有函数为共享入口），使用 `normalize_form_filters`、`_metric_rows` 等现行归一逻辑、`normalize_tdc_report_status` 和已存 snapshotAt；按相同业务口径重算/兼容旧行。先解出全快照关联及 D5 归属，再按车型、科室、状态/阶段、逾期取交集。状态筛选保留原 repo 同时匹配 status_key/stage_key 的别名行为。留意 NCR 等不同表的车型列，禁止统一用 model_key；SOR 的 stage 按业务车型精确相等。对旧列缺失只在有权威映射时补维度；新字段缺失且不能证明时显示 unknown。禁止 current-date 漂移，`compute_form_statistics(form_key,rows,snapshot_at=...,today=快照业务日)`；rowCount、metricCount、inFlightCount 分开。v1 不提供跨历史方差，history 不传，不能输出虚构历史趋势。
3. **科室。** `SectionRollupStore.get()` 使用 get_app_settings，数据库通用实现会把全设置读进来。抽出 `effective_section_rules(raw)` 共享默认、strict=False 容错、旧默认内存升级的全部分支，由 Store.get 和 CLI 共用。固定参数只读 `SELECT value_json FROM app_settings WHERE setting_key=?`（ROLLUP_SETTINGS_KEY），再 `build_rollup_index/resolve_section/unassigned_label/rollup_targets_in_order`。未匹配、空值和规范化别名冲突入“未归集”。统计、筛选和图使用同一目标；遵守分析包 SECTION_ROLLUP_FORM_KEYS 的五表白名单；SOR 输出 sectionDistribution:null。不要用筛选选项的前若干 raw alias 去展开“未归集”。
4. **NCR 费用。** 复用 `core/report_cost_values.COST_METRIC_LABELS/parse_cost_value/sum_cost_metrics`。把归一行 cost 的 investment/vehicleChange × estimate/approved 投影回**精确的标签键**，按筛后全部物理明细分组或合计，再调同一原语。四键为 investmentEstimate、investmentApproved（万元）、vehicleChangeEstimate、vehicleChangeApproved（元）。每项 `{amount:number|null,count:int,unit}`，count=0 时 amount=null，正负实加，实际零可有正 count，不跨单位求和。已有 `_section_costs` 默认零且 summary 会传已去重 metric_rows；当前 `_cost_summary(rows,...)` 才见原始物理行。CLI 四指标不要直接转发前者；将共用“物理行 → 四项”适配放分析包，保留原 Web 字段与 golden 的历史语义，新增输出明确成本粒度。非有限值禁止写入 JSON，损坏数据给固定告警和缺失值，保留有效 count。
5. **D5 归属与两种去重。** 调用 `data_model_attribution.resolve_dimensions/classify_source/normalize_vehicle`，平台件单列，车型仅来自自身字段或 `data_model_vehicle_arch_links` 中 active 的人工声明。无 SOR 号/流水号前缀推断。用完整未过滤的同一快照 + 定义运行 `data_model_vehicle_links.resolve_links`（流水单号匹配、实例号消歧），然后按范围投影；先筛车型/状态会把真实 matched 错判成 missing。不得在共享行上依次覆盖一个 linkedVehicle 来代表多车型：维护每车型 matched 成员集合，一个声明可多车型覆盖。保留 `summarize` 的 projectOnly/linkedArchitecture/combined 与 `countUnit:"instance"`；跨车型 linkedInstanceCount 当前实现是**实例集合**，另显式加 `linkedDistinctSerialCount` 与 `combinedDistinctSerialCount`，分别取匹配架构单的 serial 并集、和项目件真实 serial 的并集，空号计为 missingSerialCount，永不把 row:index 当单号。新增串号聚合在 links 模块一次实现。各车型可各计同一单，全局不得相加。匹配关系先在全快照定性，再以筛后成员算数；披露 `declarationsScope:"snapshot"` 及四态数/有限明细，与 filtered totals 分开。无人工表时仅项目件明确，人工及 combined 总数 unknown；有表但零声明则为真实零。
6. **异常与交棒。** 从同一批规范化行取逾期、停留、未知状态、D5 声明异常，按逾期优先、停留天数降序（null 在末）、业务号、行号排序。逐项 `{recordNo,instanceNo,partNo,owner,vehicle,section,status,overdueState,stagnationDays,cost,reasonCodes,handoff}`。按 form_definition 的列名及可信 source metadata 显式映射（零件名称不能当零件号，D5 实例号不能充流水号），缺字段返回 null。stagnationDays 与 statistics 的活动日期/终态规则共用，必要时提升其单行原语。D5 声明异常的 reasonCodes 为 source_mismatch/missing/conflict；不得作为确认关联交棒。handoff 为 `{formKey,recordNo,partNo,canLookup}`；仅有一个准确标识且可披露时才可查单件；无权威记录映射则表明需人工选 EBOM/ECM。Agent 只把明确的单件字段带入内置查询，不整表外送或自动生成 ECM。

query 的 data 固定为 `{formKey,snapshot:{at,rowCount},filters,emptyReason,physicalRowCount,metricCount,statistics:{inFlightCount,statusDistribution,stagnation,invalidActivityDateCount},overdueDistribution,sectionDistribution,costMetrics,sectionCosts,d5,focusItems}`。分布项是 `{label,count}`；stagnation 为 null 或 {sampleCount,mean,median,stdDev,max}；非 NCR 的两项费用、非 D5 的 d5 为 null。d5 字段包括 linksAvailable、declarationsScope、四态计数、逐车型实例计数、全局实例/单号计数、有限长四态明细；互异阶段/项目不混合。状态和科室用 `summarize_form_rows` 的定义，金额图与异常项的金额投影使用相同四指标。重点列表仅是结果摘录。

**主计划特例。** `latest_link_summary` 对 EWO 的逾期/临期会按当前业务日从缓存 items 重算，其它交付物沿用已存摘要。CLI 把同一个 asOf 派生的北京日期传入 EWO 纯计算；不要将六表查询的“以快照日为准”套到阶段概览。对 D5，业务项目筛选是在完整快照上解析，返回四态明细只限所选车型的声明；不能把其他车型的单件信息混入结果。

## 7. SVG、图文 EML 与安全落盘

**SVG。** 共享一个标准库 chart model（groups、bars、顺序、count、special、group 人次/份数/人数、标题/图例）。日报直接消费持久化的 `charts.external/sections/approval` 或 compose 结果。外区默认 #3370ff；内部 #8f959e、特殊组 #c9cdd4；审批 #8f959e。仅采纳归档中有契约的合法 #RRGGBB 覆盖；旧结果无颜色用 chart.js 默认，在 meta 标 paletteSource=default，不猜浏览器保存的偏好。以 chart.js 的 720 显示宽度、组边界/每行最多 30 柱、超长组续行、整数 y 刻度、柱顶份数为几何 golden；空图返回带“本阶段无未签”的有效 SVG。固定字体回退与 viewBox、固定小数格式、排序、属性顺序、XML 转义和控制字符净化，同样输入字节一致。只用 svg/g/title/desc/rect/line/text 等允许元素；禁脚本、事件、外部资源、foreignObject、data URI。文件固定名 external.svg、sections.svg、approval.svg。场景二同一渲染器产 risk.svg（按已定义风险/逾期状态）、section.svg（含未归集）、ncr-cost.svg（单位分面、有符号零轴、null 显示无值），全部消费筛选后的精确摘要。

**邮件图像可落地的边界。** 现行 `mail.render_html` 对非空图产生 `cid:sd-external/sections/approval`，空图用文案；Web 的 `renderChartPng` 靠浏览器 canvas。`mail.build_eml(...,images:Mapping[str,bytes])` 遍历传入的 bytes 并标记 image/png，不能把 SVG 字节塞进去，也不能对有图 HTML 简单传空字典。requirements 有 pywin32/xlwings/requests/Flask/cryptography 等，没有 matplotlib/Pillow。v1 明确实现**标准库索引色 PNG**，无需系统字体库：

- 复用 SVG 的 bar/整数刻度/颜色/顺序，在限定像素网格栅格化柱、基线、数字。使用内置 0–9 点阵给每根柱一个索引与数值；HTML 紧邻该图插入完整转义的“编号—分组—人员—份数”文字图例，解决纯 Python 中文字体缺失。SVG 卡片仍有直接可读中文。PNG 使用 PNG 签名、IHDR（indexed 8 bit）、PLTE、以 filter=0 的扫描线 + zlib 压缩的 IDAT、IEND，每块用 struct 与 crc32。先算像素/尺寸预算（宽 720、每图 ≤2M 像素）；超限整次 blocked，不静默缺图。用同一 chart model 测颜色、柱高、图例双射。
- 扩展 `mail.render_html` 一个默认关闭的可选安全图例参数，沿用原 mail.render_text / build_eml。只从已脱敏的白名单 report DTO 重新组装模板所需的 summaryLines、flows、charts、thresholds；固定无链接称呼、无自由备注，清空 `to/cc`，主题去 CR/LF，不用历史地址簿。正常 archive 草稿注明业务日期、数据日期、范围，fixture 在主题和两种正文标“合成演示”。日期/基线按 M.progress_html/progress_text 有证据才加。检查 HTML 引用 CID 集合与 PNG 附件逐一相等；签名、尺寸、CRC、解压长度及单文件限制均通过后才调用 `build_eml`。结果有 X-Unsent:1、text/plain+text/html、CRLF、内嵌 related PNG；全空图允许 alternative 无 related。文件 report.eml 可本地打开审核，MIME 边界由 email 库生成，不承诺 EML 字节稳定。
- 内置邮件草稿工具只接受纯文本正文和工作区相对附件。Skill 用白名单指标/已授权的责任人数据生成短纯文本，可附 SVG；要求保留图文时向用户交付 .eml 文件。绝不把 HTML 粘到纯文本正文，绝不自动发送或触发 SMTP、Outlook/COM。命中任一门禁连草稿工具都不调用。

**路径、脱敏和批量原子性。** 工作区根取 Agent 启动时可信 CWD 的已解析本地目录，在调用示例明确 Set-Location 到工作区，不能由命令中的 out-dir 自证。只接受分段安全的相对路径。拒绝 ..、绝对、UNC/设备、盘符相对、ADS、保留设备名、尾随点/空格、NUL、符号链接、junction 及其它 reparse point；输入需是现存普通 .txt。拒绝把安装树/数据树、Skill 目录或其子路径用作产物目录；源开发的工作区与仓库相同时仅允许显式的独立输出子树，避开源码/数据/配置路径。独立部署的输入、输出都不跟随链接跨根。

out-dir 指**尚不存在的最终工件目录**；父目录必须已存在且可验证。由 CLI 在同父新建独占随机 staging 目录；文件名来自固定清单，独占创建、flush/fsync、校验尺寸/摘要。Windows 持有从可信根到目标父目录的目录句柄（不共享 DELETE、核验 final path/属性及文件身份）直到发布，防止检查后替换为 junction；输入用已验证的同一文件句柄读。staging 可仅本用户访问；失败只清理自己创建且身份仍相同的对象。整组通过后一次同卷目录 rename，Windows 使用不覆盖已存在目标的语义，遇并发碰撞返回 output_exists；禁用可替换已有目录的发布方式。先在内存完成含最终相对路径的 JSON 字节预算验证，再发布、最后写 stdout。中断可能留下无声明 staging 或已完整但未回执目录；重试用新目录，绝不覆盖既有工件。CLI 不清扫其它运行残留。输出相对路径统一正斜杠。

`core/redaction.redact_sensitive_text` 是凭据/令牌等模式脱敏，不会自动替代姓名、路径、电话或商业单号。出口先按 schema 白名单，再递归净化字符串并额外屏蔽邮箱、电话、绝对路径、URL 查询值和控制字符，最后做 HTML/XML/MIME 上下文编码。截断在净化之后。真实姓名和业务号仅保留完成当前查询、催签/单件交棒所需的最小字段，`business-minimal-v1` 不宣称匿名；演示用 fixture，或由数据所有者预先脱敏的 Unicode 导出。meta 明示输出用途及来源，拒绝原始 rows、附件路径、自由备注、财务之外任意动态列、地址簿、cookie、工号/联系信息。不把凭据或业务行写 stderr/诊断记录。stdout、图例、SVG title/desc、EML 解码后的明文/HTML 和文件名需一起做泄漏检查。

## 8. 两个薄 Skill 的交付内容

发布 `skills/vse-sign-daily/SKILL.md` 和 `skills/vse-deliverables/SKILL.md`，目录各自只有 SKILL.md。头部写 name、description 和真实触发条件，正文固定“所需参数、精确命令、响应分支、交付方式”。部署人员提供可信 exe 路径和适用数据根/安装项目。脚本、运行时、SQL、口径表、客户数据与凭据均不随 Skill 分发；不建议 Agent 重写脚本或转抄明文。工作区必须是可信本地路径，输出父目录以现存的工作区根为例。

```powershell
# $VseExe 由部署配置提供，已是绝对路径；当前目录由 Agent 设为本次工作区。
$vseArgs = @('--agent-cli', 'sign-daily', 'show', '--project', 'DEMO-A',
             '--business-date', '2026-11-24', '--fixture', '--charts', '--eml',
             '--out-dir', 'daily-demo-20261124')
$vseLine = & $VseExe @vseArgs
$vseExit = $LASTEXITCODE
$reply = $vseLine | ConvertFrom-Json
```

Windows PowerShell 5.1 在能力探测前用 `[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)` 设置捕获编码，保留并在 finally 恢复原值；PowerShell 7 同样验证中文回读。禁止 Invoke-Expression、拼接命令字符串及将 stderr 合并到 JSON。exe 外置部署与可执行权限已由现场验证；业务命令、打包和真实 Agent 消费属于本规格的待实施部分。

| 用户要做的事 | Skill 采取的动作 |
|---|---|
| 查询某日、某车型日报 | 两个参数都须来自用户/已确认上下文；少任一项才询问该项。先 capabilities 判断版本，再 sign-daily show。无报告明确说未生成，不换日期/车型或改走 latest |
| 生成飞书催签/日报邮件 | 有门禁即止。按 ownerGroups 逐人列本人的单号、阶段和天数，披露截断。合成/TXT 必带来源，真实 TXT 不生成 EML。需要邮件时仅存纯文本草稿或交付 EML，收件人由用户指定，卡片/附件只用 artifacts 中的相对路径 |
| 项目状态汇报 | 先 `project-overview list` 选真实 phaseId，再 `project-overview show --phase VPI-T2`（只在列表中有该 id 时）。保留数据日期、分母、缺数和停更提示，可用内置部门主题制作 Word/PPT；Confluence 写入须有用户意图 |
| 某车型/科室六表单异常 | 先 `deliverable-forms list`，再如 `deliverable-forms query --form aras_ncr_detail --vehicle DEMO-A --chart ncr-cost --out-dir demo-cost`。一个 query 一张表；跨表汇报标明各自 snapshotAt、单位及粒度。需查某件时只使用 focusItems 中真实单号/零件号调用内置 EBOM/ECM 草稿查询 |
| 处理机器返回 | empty 可汇报“已查、为零”，no_snapshot 汇报“缺快照”，not_found 只回 list 选实体。blocked 禁正文、工件和草稿；db_unavailable 仅 retryable 时可隔片刻重试一次；invalid_request 读取 help 改参数；internal_error 停止。JSON/退出码不一致或多行输出不登记工件。根据 lists 披露“展示 X / 总计 Y”，不可外推 |

## 9. 实施顺序、改动清单与检查命令

以下是实施阶段的预期文件，当前交付仅为本规格。每步先将本节相应断言写成失败测试，再实现并跑最小回归。模块名是拟新增的内部路径，公开契约始终为 §4。

| 步骤 | 新增 / 修改的文件和接口 | 可独立验收的结果 |
|---|---|---|
| 1 · 参数与边界 | 新增 `services/agent_cli/{__init__,__main__,contract}.py`、`schemas/agent_cli_v1.schema.json`、`tests/test_agent_cli_contract.py`；修改 webui.py。根 main(argv)->int；parse_request(argv) 产封闭类型联合；encode_response(response)->bytes 执行预算/编码。静态 help/capabilities 不导入业务 handler | 从任意 CWD 调源码入口；无库可读帮助，坏参数只输出一条合法 JSON；普通 Web 和 worker 原路分发 |
| 2 · 只读会话 | 新增 `services/agent_cli/{db_read,paths}.py`、`tests/test_agent_cli_readonly.py`；resolve_data_source(request)、read_snapshot(source,command,reader)；使用固定领域 SQL、只读 DTO 及 §3 authorizer。按命令固定表/列，绝无用户提供表名 | 两个独立连接并发、策略行缺失、无权限及旧库矩阵通过；仅在临时库由测试造 schema。生产 CLI 无建表分支 |
| 3 · 日报 | 新增 `services/agent_cli/{sign_daily,sign_modules,sign_fixture}.py`、`tests/test_agent_cli_sign_daily.py`。read_report(tx,project,date)、compose_offline(request)、project_sign_report(checked_report)。窄改 `plugins/sign_daily/service.py` 的显式单范围预过滤，`plugins/sign_daily/scheduled.py` 在生产者持久化 scopeProof，不改调度槽、模式和表结构；归档选择器与生产者共享纯契约常量 | A/B 同号不合并，基线同样隔离；已归档 gate 与 TXT/fixture 一致拒绝输出；旧归档有证据可读，无证据明确返回原因 |
| 4 · 主计划与表单 | 新增 `services/agent_cli/{overview,forms}.py`、`tests/test_agent_cli_overview.py`、`tests/test_agent_cli_forms.py`；实现 §6 的 list/show/query，SQL 放 db_read 或按域固定 reader。按 §2、§6 修改 `core/section_rollup.py`、`services/project_status_{analytics,deliverable_analysis}.py`、`services/deliverable_form_analysis/{__init__,_impl}.py`、`services/deliverable_statistics.py`、`services/data_model_vehicle_links.py`；把 Web 用到的纯共用选择逻辑归回 `core/project_status_contracts.py` 并让 `web/project_status_boot.py` 原调用改为委托。若须共享行解码，把纯函数抽到 core 下独立无 IO 模块，原 `core/repos/form_snapshots.py` 仅调用 | 不再因注解导入 db_common；phaseId 参数化，六表各自刷新日期；去重、四态、费用和 SOR 例外通过；保留既有 Web 输出契约 |
| 5 · 图表/邮件/文件 | 新增 `services/agent_cli/{charts,artifacts}.py`、`tests/test_agent_cli_artifacts.py`，修改 `plugins/sign_daily/mail.py` 可选图例。chart_model→SVG、chart_model→PNG+legend，publish_bundle(validated_dir,files)→manifest，源 DTO 先净化、再渲染 | 解析 SVG/MIME/PNG、二次生成比较、Unicode/路径竞态、原子性和内容门禁全部通过 |
| 6 · 冻结及分发 | 修改 `VSE-WebUI.spec`，私有包临时 staging 生命周期覆盖 Analysis/COLLECT，不改用户 plugins 布局；新增两份 SKILL.md 和 `tests/test_agent_cli_packaging.py`。更新 `tools/generate_project_map.py` 的产品表、Task Router、入口清单，重新生成 PROJECT_MAP.md；若本次共享日报插件变更，更新其 manifest 版本并走插件签名构建 | 干净 Windows onedir 在无系统 Python 环境、工作区外 exe 下通过 §10 烟测；交付 host zip、匹配插件包及纯 Markdown Skill |

**禁止触碰的接口与数据。** 不向 `web/app.py` 加路由，不改 DatabaseManager 初始化、业务库 schema、seed 内容、迁移、调度时间、认证授权、系统环境/软件安装或邮件发送；不新增 Excel/网络回退，不重写 chart.js 业务规则，不把敏感原始证据纳入测试。新增主机哨兵是 headless 入口，现存插件继续向 host.context 注册。保留用户已有改动。

实施验证命令（均在开发/干净构建环境执行，参数分组可独立跑）：

```powershell
python -m pytest -q tests/test_agent_cli_contract.py tests/test_agent_cli_readonly.py tests/test_webui_entry.py
python -m pytest -q tests/test_agent_cli_sign_daily.py tests/test_sign_daily_rules.py tests/test_sign_daily_schedule.py tests/test_sign_daily_txt_import.py
python -m pytest -q tests/test_agent_cli_overview.py tests/test_agent_cli_forms.py tests/test_project_status_analytics.py tests/test_deliverable_form_analysis_golden.py tests/test_section_rollup.py tests/test_report_cost_values.py tests/test_data_model_vehicle_links.py tests/test_time_rules.py
python -m pytest -q tests/test_agent_cli_artifacts.py tests/test_sign_daily_mail.py tests/test_sign_daily_frontend_logic.py
python -m pytest -q tests/test_agent_cli_packaging.py tests/test_excel_worker_packaging.py tests/test_webui_winhttp_packaging.py
python tools/generate_project_map.py --write
python tools/generate_project_map.py --check
python -m PyInstaller --noconfirm VSE-WebUI.spec
```

构建使用临时干净输出目录。冻结包验收从另一个真实工作区启动产物，分别运行 capabilities、合成日报三图+EML、Unicode TXT 双日、临时项目库的 list/show/query 以及原有 Web/worker 烟测。用与生产相同的普通用户和目录权限，不使用生产记录。记录 exe 与包指纹、Python/SQLite 版本、退出码和解析结果。PyInstaller 自动 runtime hooks 早于 webui.py，构建侧审计 Analysis.scripts 并在冻结子进程检查 sys.modules/文件和网络事件；若某个 hook 在哨兵前会加载禁止模块，应在 spec 针对该 hook 做 argv 分支，Web 路径保留原行为，不能仅靠源码延迟 import 宣称通过。

## 10. 金标准验收矩阵

在测试临时目录造最小合法 schema 与两套去标识项目数据。正常样本 A/B 刻意共享相似车型名、业务日期及流水号；每个用例指定期望输出或不变量，禁止使用生产 dump、原始 Excel/HAR 或真实通讯录。

| # | 输入 / 动作 | 必须观察到的结果 |
|---|---|---|
| 01 | 无库运行 help/capabilities；漏车型、错日期、重复参数、拼错子命令 | JSON Schema 通过且只有一行；前者 0 后者 21；无文件/网络副作用 |
| 02 | 写者持 WAL、未 checkpoint；A 已提交，B 写入未提交；读事务首查后写者提交 B | 第一次读到 A，看不到未提交 B；同事务第二个 SELECT 仍 A，下次调用见 B；两连接均能按时完成 |
| 03 | WAL 有/无 sidecars × 目录读写/只读；正常 rollback-journal 库、活跃写者、独占恢复、主库不存在 | 热 WAL 可读；允许建立协调文件的冷 WAL 由 SQLite 正常打开；确实不可读才 code 20，不创建主库或更改 ACL，受限 ACL 用实际 Windows 令牌验证 |
| 04 | reader 单测测试写入、DDL、事务提升、ATTACH、PRAGMA、temp 表、扩展；观察主库执行日志和业务快照 | 未授权操作全部拒绝；无 COMMIT、checkpoint、探针/迁移/默认值写入；本次 SQL 只有内部固定配置/BEGIN/SELECT/ROLLBACK |
| 05 | 路径含空格、#、%、中文；两个便携候选；v2 的 main/p1 使用同一 phaseId | URI 正确转义；无权威根时拒绝歧义，显式根不回退。选择 p1 不见 main，并发切项目不改变已选库 |
| 06 | 同日 A、B、A+B、空范围、科室限定 A、另一天、同时间多条；调度 project_id 恒 sign-daily | 筛日与精确项目在挑最新前生效；同时间 rowid 决胜；subset 标真实覆盖，无跨车型/日期内容 |
| 07 | A/B 同流水号，本日及基线人员、件数不同；旧归档无逐行项目或 scope 损坏 | 前向生产者和 TXT 只计 A；legacy 有完整隔离证据才放行；无法证明为 blocked，新 blocked 不回退到旧 ok |
| 08 | 仅 exportBlocked、仅 statusGate.blocked、两者、列/JSON 分歧、缺 gate、不合法类型、数字状态 | code 13，data:null，stdout/磁盘无正文、卡片、催签、EML；断言 render_html/build_eml/publish 从未调用 |
| 09 | 已完结项目无在途；无归档；有完整零行表单；无表/空快照表；命中 0 行过滤 | 分别是 ok+空待办、no_snapshot、empty+0、db_unavailable/no_snapshot、empty+no_match，分母语义明确 |
| 10 | 双日 fixture 有新增、消失、新签完、倒退、签署率零分母，远基线/错车型/日期反序 | 重用 daily_progress，变化只对共同项；null 与 0 分离；无覆盖不比，日期反序 21 |
| 11 | 虚构花名册同名不同区域、加签、退回、非当前、跨角色重复、长周期边界 | 与 rules 的归属/三图一致；同 owner+area 同单只一次，不误催非当前；需人工复核时阻止 |
| 12 | 官方列的 UTF-16/UTF-8 BOM TXT、BOM 缺失、密文/改名 XLSX、超限、坏表头 | 合规输入与同数据 fixture 的业务指标一致（Effective 对齐）；非法输入拒绝；不扫描目录、无基线文件/DB/Excel 代读 |
| 13 | 两阶段计划，一阶段无绑定、空日期里程碑、手工进度、快照空/非空、D1/D4 受限 | 显示状态、有效进度、当前阶段同核心函数；不向 VPI-T2 借数，缺策略不补写；绑定成功、未知和过期时间清楚区分 |
| 14 | 固定 asOf 与 lastSuccessAt 差 24h、24h+1s、NULL；UTC 跨北京零点、纯 date | fresh/stale/unknown 分别正确；日期不偷偷加一天，snapshotAt 不替代同步成功时间 |
| 15 | 六种最新快照，时间相同但 id 不同；旧列缺失，正常化状态别名，多于 20,000 行 | 稳定选最新，同一 snapshot_id 计算/取明细。20,001 行仍算全量；超硬限明确 blocked，不能把截断汇总当全量 |
| 16 | 归集目标/别名、空值、多目标冲突、旧默认和自定义规则；归集后筛“未归集” | 与 SectionRollupStore/resolve_section 对照一致，未归集桶总数与筛出行吻合，读设置前后逻辑值不变 |
| 17 | 同一 NCR 两物理明细、空号、负数/千分位、全空、零和正负抵消，按部门筛 | 状态代表行与明细金额分开。四键带单位，count=0 → null，count>0 且合计 0 → 0，分组之和与全量同单位核对 |
| 18 | D5 含 620S/项目后缀、Ar- 平台、未声明架构件；SOR/流水前缀像车型 | 依归属原语规范化，仅声明命中才能并入；D5 不按发布属性筛车型，SOR 按车型项目筛，拒绝 SOR 科室图/筛选 |
| 19 | 显式声明分别对应架构件、项目件、缺失单号、一号多实例；含筛选后被排除的正常行 | 披露 matched/source_mismatch/missing/conflict，只有 matched 计入；先定性再筛选，合法匹配不漂移成 missing |
| 20 | 两车型声明同架构单，同单多行，另有两单号同实例；缺声明表与存在但空各一库 | 车型各有覆盖，全局 serial 并集与 instance 并集可不同；缺表 unknown，空表为 0，杜绝相加/重标覆盖 |
| 21 | 同快照重复跑并改变系统日期、同 rank、缺活动日、缺正式单号/零件号、已废弃/终止 | 统计与排序可重放；重点单号能回指来源，未知字段 null，不凭零件名称或内部 row key 交棒 |
| 22 | 三图：空组、31 柱、含 special、自定义色、恶意 XML 文本、超长中文 | 3 个合法 SVG，可离线打开，几何/排序/色与 chart.js golden 对齐，同输入 SHA 相同；无活动内容和外部资源 |
| 23 | 有图与零图 EML、含中文图例，模拟无 PIL/matplotlib、TXT 请求 EML | email.parser 验证 X-Unsent:1、两种正文、无收件人、每个 CID 恰好一个真实 PNG 可解码、图例与柱一一对应。TXT 请求返回 13 且无文件 |
| 24 | 相对逃逸、绝对/UNC/ADS/设备路径、输入 TXT 或输出父目录重解析点、并发同名、模拟第二张图写失败 | 输入拒绝或整组失败；目录外及已有目标未动，无半套可见工件。再用新目录完整成功 |
| 25 | 合成敏感标记植入标题/单元格/备注/错误/路径/邮件；数据量足以超字节预算 | 对 stdout/stderr、所有 SVG、解码后 MIME 和 manifest 检查无泄漏；中文单行可解析，32 KiB 含换行、总计与截断计数仍正确 |
| 26 | 对 help/fixture/txt/archive/overview/forms 各起全新 Python 子进程；禁止 import/网络/写探针；另构建真实 onedir | sys.modules 和导入钩子无 flask、web、host、core.db_common/db_manager、凭据/DPAPI、COM、requests、调度/通知、iBOM 认证、Excel、PIL/matplotlib；无任何 socket 连接/子进程。Web/Excel 旧哨兵回归通过，冻结包中程序外 CWD 不遮蔽模块 |
| 27 | 公司 Agent 两个模型各运行“帮助→合成日报→三张卡片→草稿”、“六表状态→筛选→重点单件” | 参数均可由 Skill/help 找到，exit/status 可区分、路径可登记、Word/PPT 可消费 SVG；测试账号只存草稿，无投递。缺参/blocked/无快照时模型不猜答案 |

## 11. Carbon 评审裁决点

1. 是否在真正的常驻写者和普通 Windows 用户权限下验证到最新已提交 WAL？只读连接、事务快照、缺策略、导入钩子有没有一处会探写或降级到旧库？
2. 日报候选、同号跨项目、基线与旧归档的证据是否闭合？在最新记录损坏或门禁为真时，正文、责任人列表、图和 EML 是否全部不可达？
3. 是否分别验过项目状态与表单的真实零值、无快照、停更、SOR 例外、NCR 物理行金额与 D5 的流水号/实例双粒度？筛选会不会改变声明四态？
4. 是否使用与发行插件同源的规则、实际 onedir 和合规 TXT 做离线烟测？Windows 路径/截断/编码下 Agent 能否直接登记三个 SVG，并在标准库 PNG 图例与 EML 中读到同一组数据？

## 12. Carbon 评审收口决议（APPROVED_WITH_MINOR_NOTES）

独立评审裁决为 **通过（0 P0，7 P1 收口约束，4 P2 工程建议）**，实施阶段（`gpt-6.2-sol`）必须同步吸收以下 8 条强制约束：

1. **切断 `core/version.py` 隐式写探针（P1-1）**：`capabilities` 读取宿主版本禁止触发 `core.runtime_paths.app_root()` / `_can_write_data_dir()`；为 `core/version.py:get_app_version_info` 增加 `probe_writable_root: bool = True`（CLI 传 `False`，只读探测 `_MEIPASS`/exe 目录/显式 `VSE_DATA_ROOT`/源码根），并在 #26 子进程测试中断言 `_can_write_data_dir` 零调用。
2. **SQLite 3.49.1 `set_authorizer` 实测契约（P1-2）**：
   - `SQLITE_READ` 列白名单必须同时包含 `"ROWID"`, `"rowid"`, `"_rowid_"`, `"oid"`, `""`（仅限 `source is None and dbname == "main"`）；
   - `SQLITE_FUNCTION` 从 **`arg2`**（`arg1 is None`）取小写函数名匹配纯内建函数白名单；
   - `SQLITE_TRANSACTION` 仅允许 `source is None and arg1 == "ROLLBACK"`；
   - 禁止调 `PRAGMA table_info` / `pragma_table_info`：先查 `main.sqlite_master` 验表并钉住快照，缺列由固定列参数化 `SELECT` 的 `sqlite3.OperationalError("no such column")` 映射为 `db_unavailable/schema_missing`。
3. **`.vsepkg` 独立热升级摘要校验路径（P1-3）**：`sign-daily show`（archive 模式）检查版本漂移时，先只读读取 `<data_root>/data/plugin-updates/active.json`（上限 64 KiB、普通文件/非 reparse）；若已激活 `sign-daily` 版本高于随包版本，校验 `installed/sign-daily/<ver>/` 下核心契约文件（`rules.py`, `service.py`, `scheduled.py`, `mail.py`, `seeds/{roster.csv,long_cycle.csv,seed.json}`）SHA-256；否则若冻结态 `exe_dir/MANIFEST.json` 存在则校验 `exe_dir/plugins/sign_daily/` 同组核心文件。不一致返回 `blocked/sign_version_mismatch`。`--fixture` 与 `--input-txt` 只依赖包内 `_vse_agent_sign`。
4. **双源前向兼容与基线保留（P1-4）**：当前工作区位于 `87b1c9f` 且存在未提交的 `memory/` 改动，本轮在当前工作区就地实施并完整保留未提交改动（不做 merge/reset）；同时前向兼容上游 `origin/refactor/ux-v2`（`43bd087`）的 TDC + iBOM 双源字段——`sign-daily.show` Schema 的 `provenance` 包含 `sourceCounts: {"tdc": int, "ibom": int} | null`（存在即透传、缺省置 `null`），`--input-txt` 直接复用 `importer.source_from_bytes`，且对 `plugins/sign_daily/` 与 `services/deliverable_form_analysis/_impl.py` 的改动保持最小外科手术式以便后续快进合入。
5. **日报单车型预过滤与旧归档回查边界（P1-5、P2-2）**：`plugins/sign_daily/service.py:compose()` 仅当有效 `scope.projects` 精确为单车型 `[target]` 时，对当日 `source.records` **及**基线 `store.snapshot_rows` 同时按 `项目/车型 == target` 预过滤，并写入 `scopeProof={"version": 1, "project": target, "preGrouped": True}`；旧归档无 `scopeProof` 时**严禁**用 `p_sign_daily_snapshot_rows` 反证，仅在同事务 `deliverable_form_snapshots` 精确命中不可变 `snapshot_at` 全量源且证实零跨车型同号碰撞时放行，否则返回 `blocked/scope_unverified`；同步将 `plugins/sign_daily/plugin.json` 版本号由 `0.7.1` 递增至 `0.8.0`。
6. **D5 状态归一顺序与空实例号去重（P1-6）**：`deliverable-forms query` 对全快照先执行 `_enrich_data_model_dimensions` + `_metric_rows("tdc_data_model", all_rows)` 再进入 `data_model_vehicle_links` 定性四态，最后按筛选投影；在 `services/data_model_vehicle_links.py` 中对 `instance` 为空但 `serial` 非空的匹配行使用 `f"serial:{serial}"` 作为内部实例去重键防止多单坍缩为 1，并新增 `linkedDistinctSerialCount` / `combinedDistinctSerialCount` / `missingSerialCount`（仅计真实非空流水单号）。
7. **`evidence_incomplete` 归属与北京业务日（P1-7、P2-3）**：实际读出行数与 `row_count` 不符统一映射为 `status="db_unavailable"`、`error.code="evidence_incomplete"`（退出码 `20`、`retryable=false`）；`compute_form_statistics` 的 `today` 参数与 EML `render_html` 的 `snapshotAt` 展示统一经 `core.time_rules.to_beijing`（无时区旧值先 `interpret_naive`）派生，不取 UTC `.date()` 或宿主机本地时区；单图超像素预算统一返回 `blocked/artifact_budget_exceeded`。
8. **Windows 非覆盖发布与临时包隔离（P2-1、P2-4）**：最终目录发布使用非覆盖语义 `os.rename(staging_dir, out_dir)`（禁用 `os.replace`），父目录锁定句柄必须在 `finally` 及时关闭并验证不自锁；`VSE-WebUI.spec` 的 `_vse_agent_sign` 仅建在系统 `tempfile.mkdtemp(prefix="vse_agent_sign_")` 并注册 `atexit` 清理，确保 `python tools/generate_project_map.py --check` 零漂移通过。
