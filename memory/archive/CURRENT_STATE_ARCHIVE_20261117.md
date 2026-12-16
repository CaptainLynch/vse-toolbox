# Current State Archive (2026-11-01 ～ 2026-11-17)

> 从 `memory/CURRENT_STATE.md` 归档的历史波次、基线与平台记录（2026-12-02 里程碑检查点时移入，用于维持 `CURRENT_STATE.md` < 40KB 预算）。

## 平台/启动器与 DSH 波次（压缩；历史证据，勿当现状）

- **DSH-V2-03（2026-11-03，tip `a18b2c3`，已快进合入）**：主体替换链路（env 注入 → pywebview 桥 → 浏览器 claim → `window.request` 重开 → `session-recover`）早在 `f51c76c` 集成；本轮补真实泄漏与证据：`run_window` 的 pywebview `ImportError` 分支不再打印原始异常（走 `_redact_window_error`）；脱敏三层（整串 URL → 查询串白名单取值 → 键锚定正则兜底，裸值 16 字符门槛）；`_load_webview` 非 ImportError 失败脱敏后返回 3（走 Edge→浏览器降级），非预期类型保留**脱敏后** traceback；用户批准扩 scope：`vse_boot/__main__.py` headless 只记基地址（原先 `?boot=` 票据会落盘 `state/launcher.log`）。证据：基线 196 passed，聚焦 208 passed / exit 0，**全量 4216 passed / 7 skipped / 792.88s**，变异检验变红后文件 sha256 还原一致。限制：未做原生 EXE/pywebview/浏览器/打包；`state/app-last-run.log` 无泄漏未端到端证明；旧启动器兼容 `?boot=` 按契约 §8 保留；`PROJECT_MAP.md --check` 当时仍 exit 1（`vse_boot/`、`tests/` 不在指纹范围）。
- **波次数字**：W1 3556 → W1b 3582 → W13-09 3637 → W3 3947 → W4 4038 → W5 4104 → W6 4164 → W7 **4203 passed / 7 skipped**。关键实现：V2-47 pywebview 独立子进程（`--window URL --profile DIR`，退出码 0/3/4，非 0 在 15s 宽限期内降级 Edge→浏览器，端口冲突换端口 ≤3 次）；V2-27b OOM 根因（Excel Worker 空闲退出由宿主控制器驱动，宿主退出后 `excel_worker_cli run` 永不退出，修复＝控制器传 `--parent-pid` + Worker 持父进程句柄判活）；第 6 波 23 日报 08:30 生成（只生成不发送，按槽 `INSERT OR IGNORE`）；28 托盘通知账本去重；40 真实 DOM 文案门禁；34 release 门禁。
- **已知遗留**：`session_recovery.classify` 未读 aras_auth 的 `recovery_code`；connectors 经模块级 `bind_session_renewal`；lease_lost / 乐观锁冲突失败不发托盘通知；TDC xlsx 写入失败被连接器吞掉；`#p/deliverable-forms/*` 仍可直开专家页；`sign_daily/chart.js` 由宿主按 URL 动态载入。
- **第 8–10 波需真实环境**：35 真实 exe 端到端、36 用户文档、37 真实办公室用户试用；真实内网 Aras/TDC 登录与续期仍「待验证」。

## 历史波次与基线证据（2026-11-01 ～ 11-04，压缩；历史数字勿当现状）

- **第 1 波（`7cfa1a4`）/ 第 1 波收尾（`18beeb0`）**：全量 3556 / 3582 passed / 7 skipped；V2-46 交付物详情表格列身份、V2-44 测试安装输出根可配置、V2-45 产物过期清理、V2-01 本机安全真实 HTTP 集成测试。
- **DSH-V2-00 基线（HEAD `7798997`）**：全量 3530 passed / 6 skipped / 2 warnings。
- **第 3/4/5/6/7 波**：3947 → 4038 → 4104 → 4164 → 4203 passed；含 TDC 恢复链与统一退出、固定时刻槽（`services/schedule_slots.py`）、原件留存核实、自检连接器/调度两项、两个更新页用户可见记录。
- **Wave 梗概（W1–W8，2026-10-31）**：W1 路由契约快照 golden / `core/time_rules.py`；W2 `host_boot` / 开机自启；W3 `tasks_boot` / 路径安全 / 诊断白名单；W4 `excel_boot`；W5 `archive_boot`；W6 Aras 路由迁 `crawler_boot`；W7/W8 纠偏（W13-09a 才完成真实迁移）。

## 发布口径、诊断与环境（历史事实）

- **W16-03（`b781066`）——已提交、待集成验收**：`web/security.py`、`web/static/host/boot-exchange.js`、`vse_boot/supervisor.py`、`tests/test_local_security.py`。
- **门禁口径**：`wave_gate` 的 `package_sign` 恒为 SKIP、`overall_passed` 只判「无 FAIL」、`--focus` 隐式 `skip_full`，故 PASS ≠ 发布通过。
- **重构基线**：`a85a875` 后 `web/app.py` 5330→736 行；`60eaf6b` 删旧 `main.py`、旧 `plugins/deliverables`、`services/feishu_imap.py`；迁移教训：`git add -A` 禁止，按路径显式暂存。
- **诊断自检 DSH-V2-31（2026-11-04）**：修复 `plugins/diagnostics/backend.py::_today_fixed_slot_counts` 重复计数。
- **Windows ACL 两目录全树恢复（2026-11-06）**：`.tmp_pytest` / `.tmp_pytest_deliverables` 全树 304 对象恢复 Medium 访问权限。
- **EWO 生产无依赖测试包（2026-11-07）**：`dist/VSE-EWO-TestKit-20261107.zip`（50.7 MB，解包自检 6/6 OK）。
- **部署自检（随 `a0b0a1b` 入 Git）**：`core/deploy_manifest.py` + `tools/build_deploy_manifest.py` 校验 `MANIFEST.json`。
