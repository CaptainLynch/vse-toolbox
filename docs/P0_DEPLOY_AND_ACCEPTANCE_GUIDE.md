# VSE → IDC AI Pro P0′ 单目录部署与 G3 加密终端签收指南

> 适用包：`vse-aipro-p0-runtime-<date>.zip`（生产包，仅限公司授权终端）或 `vse-aipro-p0-sanitized-<date>.zip`（脱敏联调包）。  
> 质量门禁基线：`docs/P0_QUALITY_GATES_20261207.md`。  
> **范围冻结口径（2026-12-08）**：原定 P1′/P2′「在 AI Pro 内重造整套业务界面并下线 `VSE-WebUI`」已正式冻结取消，`VSE-WebUI` 继续保留；本 P0′ 运行时与 `r8.1` 能力在完成 G3 三项小缺陷收尾后进入**只维护不扩张**稳定态。

## 一、部署步骤（单一权威运行目录，零副本分裂）

1. 解压官方 zip 至本地短路径固定目录（严禁放 SMB 共享盘或强加密桌面目录）：
   - 推荐目录：`D:\vse-aipro-runtime`
2. 在公司终端先运行独立冒烟与双向 `MANIFEST.sha256.txt` 验真：
   ```powershell
   $node = "<IDC AI Pro 安装目录>\resources\bin\node.exe"
   powershell -NoProfile -ExecutionPolicy Bypass -File "D:\vse-aipro-runtime\scripts\run_p0_smoke.ps1" -RuntimeRoot "D:\vse-aipro-runtime" -NodeExe $node
   ```
3. 初始化生产权威库 `D:\vse-aipro-runtime\data\vse_state.sqlite`：
   ```powershell
   & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" init --runtime-root "D:\vse-aipro-runtime"
   & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" health --runtime-root "D:\vse-aipro-runtime"
   ```

## 二、日常操作命令（统一单入口 `runtime/vse_cli.mjs`）

- **导入真实 iBOM 47 列原件生成日报 + ≤400 KiB 看板 + 明文 `details.xlsx`**（命中长周期疑似件先跑 `sign-daily inspect --auto-baseline` 获取与 `run --auto-baseline` 逐字节一致的 `reviewDigest`）：
  ```powershell
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" sign-daily inspect --runtime-root "D:\vse-aipro-runtime" --project "<项目全称>" --business-date "2026-12-07" --input-file "<浏览器直导47列.xlsx绝对路径>" --auto-baseline
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" sign-daily run --runtime-root "D:\vse-aipro-runtime" --project "<项目全称>" --business-date "2026-12-07" --input-file "<浏览器直导47列.xlsx绝对路径>" --auto-baseline
  ```
- **花名册模板导出（默认 `.xlsx`，可选 UTF-8 BOM `.csv`）、Diff 预览（获取必填 `previewToken`）、CAS 提交与回滚**：
  ```powershell
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" roster export --runtime-root "D:\vse-aipro-runtime" --format xlsx
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" roster diff --runtime-root "D:\vse-aipro-runtime" --input "<编辑后文件>"
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" roster commit --runtime-root "D:\vse-aipro-runtime" --input "<编辑后文件>" --base-revision 1 --preview-token "<diff返回的previewToken>" --note "更新科室"
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" roster rollback --runtime-root "D:\vse-aipro-runtime" --target-revision 1 --base-revision 2
  ```
- **认证熔断人工重登录解封**（0 密码自动提交，必须人工重登录并携带显式探测凭据）：
  ```powershell
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" breaker unlock --runtime-root "D:\vse-aipro-runtime" --site ibom --manual-relogin-confirmed --http-status 200 --probe-id "relogin-001"
  ```
- **生成 AI Pro 原生 0 Token 脚本型自动化规格**（禁止 Windows `schtasks`，使用结构化 `--arg` / `--args-json`）：
  ```powershell
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" automation render-spec --runtime-root "D:\vse-aipro-runtime" --node-exe $node --arg health
  ```
- **邮件 / 飞书只读快照催办草稿与强制一次性人工确认**：
  ```powershell
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" collab draft --runtime-root "D:\vse-aipro-runtime" --channel feishu --snapshot-id "<snapshotId>" --recipients "车身科群"
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" collab confirm --runtime-root "D:\vse-aipro-runtime" --draft-id "<draftId>" --digest "<confirmationDigest>" --human-confirmed --confirmed-by "<审批人>"
  ```
- **B-1′ 只读令牌桥自检**：
  ```powershell
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" bridge-probe
  ```
- **数据库明文备份与恢复**：
  ```powershell
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" backup create --runtime-root "D:\vse-aipro-runtime" --label "pre-upgrade"
  & $node "D:\vse-aipro-runtime\runtime\vse_cli.mjs" backup restore --runtime-root "D:\vse-aipro-runtime" --file "<备份.sqlite>"
  ```

## 三、G3 公司加密终端签收清单

| # | 签收项 | 量化判据 | 实测结论 |
| :---: | --- | --- | :---: |
| 1 | `MANIFEST.sha256.txt` + `run_p0_smoke.ps1` | 100% 匹配，`P0_SMOKE_ALL_PASS` | ☐ |
| 2 | 真实 iBOM 47 列端到端出报 | 库头 `53514c69…`，`dashboard.html` ≤400 KiB，`details.xlsx` 头 `50 4b 03 04`，与 `r8.1` 逐单差异 = 0 | ☐ |
| 3 | AI Pro 界面预览 + 花名册 Excel 往返 | 看板抽屉筛选 0 报错；`.xlsx`/BOM `.csv` 本机 Excel 双击中文零乱码；CAS 过期版本 100% 阻断、可回滚 | ☐ |
| 4 | AI Pro 原生脚本自动化 0 Token | 立即运行 + 定时触发 + 退出重开 `misfire=fire_once` 补偿，新增对话 = 0，Token = 0 | ☐ |
| 5 | `bridge-probe` 现场核验 | `ecmTokens` `readable >= 1 / encryptedV1 = 0`，原文件零修改，令牌零泄露 | ☐ |
| 6 | 邮件 / 飞书人工确认门禁 | 未确认拒绝外发（`E_HUMAN_CONFIRM_REQUIRED`），确认后仅出只读载荷 | ☐ |
