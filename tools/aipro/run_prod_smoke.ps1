# -*- coding: utf-8 -*-
# VSE-Toolbox × IDC AI Pro 生产环境（C1）一键只读冒烟验收脚本
# 说明：
#   1. 全程只读测试（仅在当前目录 .prod-smoke-out 下生成验收产物，不修改本机 VSE 数据库或用户文件）。
#   2. 自动核验：受管 Node/Python、9 件成品明文性与 DLP 密文容器头嗅探、SHA-256、%TEMP% 零残留、
#      合成 .txt/.xlsx 一致性、输出不覆盖/参数边界、WorkPackage validate/selftest。
#   3. 可选追加 -TestLocalDb（本机 VSE 库只读校验）与 -TestEncryptedXlsx（验证受保护容器阻断）。

param(
    [string]$NodeExe = "",
    [string]$PythonExe = "",
    [switch]$AllowSystemNode,
    [switch]$TestLocalDb,
    [string]$VseDataRoot = "",
    [string]$WorkspaceProject = "",
    [string]$TestEncryptedXlsx = "",
    [string]$SignProject = "DEMO-A",
    [string]$BusinessDate = "2026-11-24"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$OutBase = Join-Path $Root ".prod-smoke-out"
if ($TestEncryptedXlsx -and (Test-Path -LiteralPath $TestEncryptedXlsx -PathType Leaf)) {
    $workbookDir = Split-Path -Parent (Resolve-Path -LiteralPath $TestEncryptedXlsx).Path
    $workbookPrefix = $workbookDir.TrimEnd('\') + '\'
    if ($OutBase.StartsWith($workbookPrefix, [StringComparison]::OrdinalIgnoreCase) -or $OutBase -eq $workbookDir) {
        $OutBase = Join-Path ([System.IO.Path]::GetTempPath()) "vse-smoke-reports"
        if ($OutBase.StartsWith($workbookPrefix, [StringComparison]::OrdinalIgnoreCase) -or $OutBase -eq $workbookDir) {
            throw "验收报告目录与工作簿目录重叠"
        }
    }
}
$OutRoot = Join-Path $OutBase ("run-" + [Guid]::NewGuid().ToString("N"))
$ReportPath = Join-Path $OutRoot "smoke-report.txt"
for ($parent = [System.IO.DirectoryInfo]::new($OutBase); $null -ne $parent; $parent = $parent.Parent) {
    $entry = Get-Item -LiteralPath $parent.FullName -Force -ErrorAction SilentlyContinue
    if ($null -ne $entry -and (-not $entry.PSIsContainer -or ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint))) {
        throw "验收报告目录包含不安全路径: $($parent.FullName)"
    }
}
New-Item -ItemType Directory -Path $OutRoot | Out-Null
$RunnerTemp = Join-Path $OutRoot "temp"
New-Item -ItemType Directory -Path $RunnerTemp | Out-Null

$LogLines = New-Object System.Collections.Generic.List[string]
$Failures = New-Object System.Collections.Generic.List[string]

function Log([string]$msg) {
    $ts = Get-Date -Format "HH:mm:ss"
    $line = "[$ts] $msg"
    Write-Host $line
    $LogLines.Add($line)
}

function Pass([string]$id, [string]$detail) {
    Log "PASS [$id] $detail"
}

function Fail([string]$id, [string]$detail) {
    Log "FAIL [$id] $detail"
    $Failures.Add("[$id] $detail")
}

# ── 1. 定位受管 Node 与受管 Python ─────────────────────────────────────

if (-not $NodeExe) {
    $candidates = @(
        $env:IDC_AI_MANAGED_NODE,
        "D:\IDC AI PRO\resources\bin\node.exe",
        "C:\Program Files\IDC AI PRO\resources\bin\node.exe"
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) { $NodeExe = $c; break }
    }
    if (-not $NodeExe -and $AllowSystemNode) {
        $cmd = Get-Command node -ErrorAction SilentlyContinue
        if ($cmd) { $NodeExe = $cmd.Source }
    }
}
if (-not $NodeExe -or -not (Test-Path -LiteralPath $NodeExe)) {
    throw "未找到 IDC AI Pro 受管 node.exe，请通过 -NodeExe 指定受管路径（仅本机开发调试可追加 -AllowSystemNode）"
}

if (-not $PythonExe) {
    if ($env:IDC_AI_MANAGED_PYTHON -and (Test-Path -LiteralPath $env:IDC_AI_MANAGED_PYTHON)) {
        $PythonExe = $env:IDC_AI_MANAGED_PYTHON
    } elseif ($env:LOCALAPPDATA) {
        foreach ($comp in @("python-core", "python")) {
            $pyBase = Join-Path $env:LOCALAPPDATA "idc_ai_pro\runtime\components\$comp"
            if (-not (Test-Path -LiteralPath $pyBase)) { continue }
            $directPy = Join-Path $pyBase "python.exe"
            if (Test-Path -LiteralPath $directPy) { $PythonExe = $directPy; break }
            $verDir = Get-ChildItem -LiteralPath $pyBase -Directory | Sort-Object Name -Descending | Select-Object -First 1
            if ($verDir) {
                $candPy = Join-Path $verDir.FullName "python.exe"
                if (Test-Path -LiteralPath $candPy) { $PythonExe = $candPy; break }
            }
        }
    }
}

Log "=== VSE-Toolbox x IDC AI Pro 生产环境（C1）冒烟验收 ==="
Log "TestBundleRoot : $Root"
Log "NodeExe        : $NodeExe"
Log "ManagedPython  : $(if ($PythonExe) { $PythonExe } else { '<未显式指定，将由包装器自动探测>' })"
Log "OS             : $([System.Environment]::OSVersion.VersionString)"

$prevManagedPy = $env:IDC_AI_MANAGED_PYTHON
$prevOutEnc = [Console]::OutputEncoding
if ($PythonExe) { $env:IDC_AI_MANAGED_PYTHON = $PythonExe }

# 公司终端透明加密容器头魔数（与 services/xlsx_preview.py 对齐，仅做只读前缀嗅探）
function Test-DlpEncryptedHeader([string]$filePath) {
    $bytes = [System.IO.File]::ReadAllBytes($filePath)
    if ($bytes.Length -lt 16) { return $false }
    $hex = ($bytes[0..15] | ForEach-Object { $_.ToString("x2") }) -join ""
    $known = @(
        "17da5fa01633cd9abc5b6cbf14aa1e33",  # 公司终端 DLP 1024 字节容器头
        "d0cf11e0a1b11ae1"                   # OLE2 EncryptedPackage（对 SVG/PNG/MD/TXT/EML 绝不应出现）
    )
    foreach ($sig in $known) {
        if ($hex.StartsWith($sig)) { return $true }
    }
    return $false
}

function ConvertTo-NativeArgument([string]$value) {
    # Windows CRT parsing doubles backslashes before a quote and before the closing quote.
    $escaped = ($value -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1'
    return '"' + $escaped + '"'
}

function Invoke-Runner([string]$runnerPath, [string[]]$cliArgs, [string]$workDir) {
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $NodeExe
    $info.Arguments = ((@($runnerPath) + $cliArgs) | ForEach-Object { ConvertTo-NativeArgument $_ }) -join " "
    $info.WorkingDirectory = $workDir
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = [Text.UTF8Encoding]::new($false)
    $info.StandardErrorEncoding = $info.StandardOutputEncoding
    $info.EnvironmentVariables["TEMP"] = $RunnerTemp
    $info.EnvironmentVariables["TMP"] = $RunnerTemp
    $proc = [System.Diagnostics.Process]::Start($info)
    try {
        $stdoutTask = $proc.StandardOutput.ReadToEndAsync()
        $stderrTask = $proc.StandardError.ReadToEndAsync()
        $proc.WaitForExit()
        return [PSCustomObject]@{
            ExitCode = $proc.ExitCode
            Stdout   = $stdoutTask.GetAwaiter().GetResult()
            Stderr   = $stderrTask.GetAwaiter().GetResult()
        }
    } finally {
        $proc.Dispose()
    }
}

function Assert-NoTempLeak([string]$tag) {
    $leaked = @(Get-ChildItem -LiteralPath $RunnerTemp -Force)
    if ($leaked.Count -gt 0) {
        Fail $tag "检测到子进程 TEMP 残留: $(($leaked | ForEach-Object Name) -join ', ')"
    } else {
        Pass $tag "子进程 TEMP 无残留"
    }
}

function Get-ReplySummaryTag([string]$stdoutText) {
    try {
        $obj = $stdoutText.Trim() | ConvertFrom-Json
        $st = if ($obj.status) { $obj.status } else { "unknown" }
        $ec = if ($obj.error -and $obj.error.code) { $obj.error.code } else { "-" }
        return "status=$st error=$ec"
    } catch {
        return "status=non_json error=-"
    }
}

try {
    $SignRunner = Join-Path $Root "skills\vse-sign-daily\scripts\vse_run.mjs"
    $DelivRunner = Join-Path $Root "skills\vse-project-deliverables\scripts\vse_run.mjs"
    $WpDir = Join-Path $Root "workpackages\vse-sign-daily-digest"
    $WorkDir = Join-Path $OutRoot "ws"
    New-Item -ItemType Directory -Path $WorkDir -Force | Out-Null

    # ── C1-1: capabilities & help ───────────────────────────────────────
    $resCap = Invoke-Runner $SignRunner @("capabilities") $WorkDir
    if ($resCap.ExitCode -eq 0) {
        $cap = $resCap.Stdout.Trim() | ConvertFrom-Json
        if ($cap.schemaVersion -eq "1.0" -and $cap.data.schema -eq "agent_cli_aipro_v1.schema.json") {
            Pass "C1-1a" "capabilities 正常（Python=$($cap.data.pythonVersion), SQLite=$($cap.data.sqliteVersion)）"
        } else {
            Fail "C1-1a" "capabilities schema 不符预期: $($cap.data.schema)"
        }
    } else {
        Fail "C1-1a" "capabilities 失败 exit=$($resCap.ExitCode) $(Get-ReplySummaryTag $resCap.Stdout)"
    }

    # ── C1-2: 9 件产物落盘 + SHA-256 + DLP 明文头嗅探 ────────────────────
    $res9 = Invoke-Runner $SignRunner @(
        "sign-daily", "show", "--project", "DEMO-A", "--business-date", "2026-11-24",
        "--fixture", "--charts", "--eml", "--summary-md", "--remind", "--out-dir", "daily-demo"
    ) $WorkDir
    if ($res9.ExitCode -eq 0) {
        $r9 = $res9.Stdout.Trim() | ConvertFrom-Json
        $artCount = @($r9.artifacts | Where-Object { $null -ne $_ }).Count
        $expected = @("external.svg", "sections.svg", "approval.svg", "external.png", "sections.png",
            "approval.png", "report.eml", "3D单签署进展汇总.md", "remind.txt")
        $listed = @($r9.artifacts | ForEach-Object { $_.relativePath })
        $expectedPaths = @($expected | ForEach-Object { "daily-demo/$_" })
        $actual = @(Get-ChildItem -LiteralPath (Join-Path $WorkDir "daily-demo") -Force -ErrorAction SilentlyContinue)
        $namesOk = $artCount -eq 9 -and (($listed | Sort-Object) -join "|") -ceq (($expectedPaths | Sort-Object) -join "|") -and
            $actual.Count -eq 9 -and (($actual | Where-Object { -not $_.PSIsContainer } | ForEach-Object Name | Sort-Object) -join "|") -ceq (($expected | Sort-Object) -join "|")
        Log "  产出工件数: $artCount"
        $allPlain = $true
        $allHashOk = $true
        foreach ($art in $r9.artifacts) {
            if ($expectedPaths -cnotcontains $art.relativePath) { continue }
            $fp = Join-Path $WorkDir ($art.relativePath -replace '/', '\')
            if (-not (Test-Path -LiteralPath $fp)) {
                Fail "C1-2a" "声明工件缺失: $($art.relativePath)"
                $allHashOk = $false
                continue
            }
            $actualHash = (Get-FileHash -LiteralPath $fp -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($actualHash -ne $art.sha256) {
                Fail "C1-2a" "SHA-256 不匹配: $($art.relativePath)"
                $allHashOk = $false
            }
            $isEnc = Test-DlpEncryptedHeader $fp
            $rawHead = [System.IO.File]::ReadAllBytes($fp)
            $headHex = (($rawHead[0..([Math]::Min(7, $rawHead.Length - 1))] | ForEach-Object { $_.ToString("x2") }) -join " ")
            Log "  工件 $($art.relativePath) ($($art.bytes) B) head=[$headHex] dlpContainer=$isEnc"
            if ($isEnc) { $allPlain = $false }
        }
        if ($allPlain -and $allHashOk -and $namesOk) {
            Pass "C1-2a" "全部 $artCount 件产物落盘成功、SHA-256 一致且头部无 DLP 容器魔数（请人工双击验证预览）"
        } else {
            Fail "C1-2a" "文件名、明文性或完整性校验未全通过（namesOk=$namesOk, allPlain=$allPlain, allHashOk=$allHashOk, count=$artCount）"
        }
    } else {
        Fail "C1-2a" "全套出件失败 exit=$($res9.ExitCode) $(Get-ReplySummaryTag $res9.Stdout)"
    }
    Assert-NoTempLeak "C1-2b"

    # ── C1-4a: 合成 .txt 与明文 .xlsx 对比一致性（直接读解压原件，禁止 Copy-Item 触发 DLP 加密） ─
    $samplesDir = Join-Path $Root "samples"
    $sampleTxt = Join-Path $samplesDir "demo_sign_report_utf16.txt"
    $sampleXlsx = Join-Path $samplesDir "demo_sign_report_plain.xlsx"
    if ((Test-Path -LiteralPath $sampleTxt) -and (Test-Path -LiteralPath $sampleXlsx)) {
        $rTxt = Invoke-Runner $SignRunner @("sign-daily", "show", "--project", "DEMO-A", "--business-date", "2026-11-24", "--input-file", "demo_sign_report_utf16.txt") $samplesDir
        $rXls = Invoke-Runner $SignRunner @("sign-daily", "show", "--project", "DEMO-A", "--business-date", "2026-11-24", "--input-file", "demo_sign_report_plain.xlsx") $samplesDir
        if ($rTxt.ExitCode -eq 0 -and $rXls.ExitCode -eq 0) {
            $jTxt = ($rTxt.Stdout.Trim() | ConvertFrom-Json).data
            $jXls = ($rXls.Stdout.Trim() | ConvertFrom-Json).data
            $summaryMatch = $null -ne $jTxt.summary -and $null -ne $jXls.summary -and
                (ConvertTo-Json -InputObject $jTxt.summary -Depth 10 -Compress) -ceq (ConvertTo-Json -InputObject $jXls.summary -Depth 10 -Compress)
            $ownersMatch = $null -ne $jTxt.ownerGroups -and $null -ne $jXls.ownerGroups -and
                (ConvertTo-Json -InputObject $jTxt.ownerGroups -Depth 10 -Compress) -ceq (ConvertTo-Json -InputObject $jXls.ownerGroups -Depth 10 -Compress)
            if ($summaryMatch -and $ownersMatch) {
                Pass "C1-4a" "合成 UTF-16 .txt 与明文 .xlsx 计算结果完全一致（直读 samples 原件）"
            } else {
                Fail "C1-4a" "合成 .txt 与 .xlsx 汇总或待签分组不一致"
            }
        } else {
            Fail "C1-4a" "合成离线导入失败 txtExit=$($rTxt.ExitCode) xlsxExit=$($rXls.ExitCode)"
        }
    } else {
        Fail "C1-4a" "缺失合成 UTF-16 .txt 或明文 .xlsx 样本"
    }

    $sampleIbomXlsx = Join-Path $samplesDir "demo_sign_report_ibom_plain.xlsx"
    if (Test-Path -LiteralPath $sampleIbomXlsx) {
        $rIbom = Invoke-Runner $SignRunner @(
            "sign-daily", "show", "--project", "DEMO-A", "--business-date", "2026-11-24",
            "--input-file", "demo_sign_report_ibom_plain.xlsx"
        ) $samplesDir
        if ($rIbom.ExitCode -eq 0) {
            $jIbom = ($rIbom.Stdout.Trim() | ConvertFrom-Json).data
            $sc = $jIbom.provenance.sourceCounts
            $rateNum = if ($null -ne $jIbom.summary.total.totalRate) { [double]$jIbom.summary.total.totalRate } else { -1 }
            if ($null -ne $sc -and $sc.tdc -eq 0 -and $sc.ibom -eq 4 -and $jIbom.summary.total.flows -eq 4 -and $rateNum -eq 75.0 -and $jIbom.gates.statusBlocked -eq $false) {
                Pass "C1-4a-ibom" "合成 iBOM 47 列明文 .xlsx 解析与人次重算通过（sourceCounts=tdc:0/ibom:4, totalRate=75.0%）"
            } else {
                Fail "C1-4a-ibom" "合成 iBOM 统计结果不符预期（flows=$($jIbom.summary.total.flows), rate=$rateNum）"
            }
        } else {
            Fail "C1-4a-ibom" "合成 iBOM 离线导入失败 exit=$($rIbom.ExitCode) $(Get-ReplySummaryTag $rIbom.Stdout)"
        }
        $rInsp = Invoke-Runner $SignRunner @(
            "sign-daily", "inspect", "--business-date", "2026-11-24",
            "--input-file", "demo_sign_report_ibom_plain.xlsx", "--project", "DEMO-A"
        ) $samplesDir
        if ($rInsp.ExitCode -eq 0) {
            $jInsp = ($rInsp.Stdout.Trim() | ConvertFrom-Json).data
            if ($jInsp.sourceVariant -eq "ibom" -and $jInsp.selectedProject -eq "DEMO-A" -and $jInsp.readyToShow -eq $true -and $jInsp.reviewItems.Count -eq 0) {
                Pass "C1-4a-ibom-inspect" "sign-daily inspect 离线只读预检通过（variant=ibom, readyToShow=true）"
            } else {
                Fail "C1-4a-ibom-inspect" "sign-daily inspect 输出不符预期（variant=$($jInsp.sourceVariant), ready=$($jInsp.readyToShow)）"
            }
        } else {
            Fail "C1-4a-ibom-inspect" "sign-daily inspect 失败 exit=$($rInsp.ExitCode) $(Get-ReplySummaryTag $rInsp.Stdout)"
        }
    } else {
        Fail "C1-4a-ibom" "缺失合成 iBOM 明文样本（samples/demo_sign_report_ibom_plain.xlsx）"
    }

    $ibomVerifier = Join-Path $Root "verify_ibom_connector_xlsx.mjs"
    if ((Test-Path -LiteralPath $ibomVerifier) -and (Test-Path -LiteralPath $sampleIbomXlsx)) {
        $rVer = Invoke-Runner $ibomVerifier @("--file", $sampleIbomXlsx, "--smart-query-total", "5", "--json") $Root
        if ($rVer.ExitCode -eq 0) {
            $jVer = $rVer.Stdout.Trim() | ConvertFrom-Json
            if ($jVer.ok -eq $true -and $jVer.sourceVariant -eq "ibom" -and $jVer.columns -eq 47 -and $jVer.distinctNonEmptySerialCount -eq 5 -and $jVer.reconciledWithUpstream -eq $true) {
                Pass "C1-4a-ibom-verify" "verify_ibom_connector_xlsx.mjs 脱敏核验通过（variant=ibom, 47列, 5去重单, 已对账）"
            } else {
                Fail "C1-4a-ibom-verify" "verify_ibom_connector_xlsx.mjs 输出不符预期（ok=$($jVer.ok), variant=$($jVer.sourceVariant)）"
            }
        } else {
            Fail "C1-4a-ibom-verify" "verify_ibom_connector_xlsx.mjs 失败 exit=$($rVer.ExitCode)"
        }
    } else {
        Fail "C1-4a-ibom-verify" "缺失核验脚本（verify_ibom_connector_xlsx.mjs）或合成 iBOM 样本"
    }

    # ── C1-6: 输出不覆盖与非法参数边界 ───────────────────────────────────
    $resDup = Invoke-Runner $SignRunner @(
        "sign-daily", "show", "--project", "DEMO-A", "--business-date", "2026-11-24",
        "--fixture", "--remind", "--out-dir", "daily-demo"
    ) $WorkDir
    $dupJson = $resDup.Stdout.Trim() | ConvertFrom-Json
    if ($resDup.ExitCode -eq 21 -and $dupJson.error.code -eq "output_exists") {
        Pass "C1-6a" "已有目标目录正确拒绝覆盖（exit 21 / output_exists）"
    } else {
        Fail "C1-6a" "预期 exit 21/output_exists，实际 exit=$($resDup.ExitCode)"
    }

    $resBadFlag = Invoke-Runner $SignRunner @(
        "sign-daily", "show", "--project", "DEMO-A", "--business-date", "2026-11-24",
        "--fixture", "--rich-png", "--no-rich-png"
    ) $WorkDir
    $badJson = $resBadFlag.Stdout.Trim() | ConvertFrom-Json
    if ($resBadFlag.ExitCode -eq 21 -and $badJson.error.code -eq "artifact_options" -and $resBadFlag.Stderr.StartsWith("IDC_INPUT_ERROR:")) {
        Pass "C1-6b" "冲突扩展参数正确返回 exit 21 + IDC_INPUT_ERROR: 且无堆栈泄露"
    } else {
        Fail "C1-6b" "冲突参数返回异常 exit=$($resBadFlag.ExitCode) stderr=$($resBadFlag.Stderr.Trim())"
    }
    Assert-NoTempLeak "C1-6c"

    # ── C1-5a: WorkPackage validate & selftest ──────────────────────────
    $valRes = Invoke-Runner (Join-Path $WpDir "scripts\validate.mjs") @() $WpDir
    if ($valRes.ExitCode -eq 0 -and $valRes.Stdout -match "结构自检通过") {
        Pass "C1-5a-val" "WorkPackage validate.mjs 通过"
    } else {
        Fail "C1-5a-val" "validate.mjs 失败 exit=$($valRes.ExitCode) $($valRes.Stdout)"
    }

    $wpOutA = Join-Path $OutRoot "wp-selftest-rule"
    $stA = Invoke-Runner (Join-Path $WpDir "scripts\selftest.mjs") @("--fixture", "--out", $wpOutA) $WpDir
    $wpOutB = Join-Path $OutRoot "wp-selftest-ai"
    $stB = Invoke-Runner (Join-Path $WpDir "scripts\selftest.mjs") @(
        "--fixture", "--nudge", (Join-Path $Root "samples\nudge_plan.sample.json"), "--out", $wpOutB
    ) $WpDir
    if ($stA.ExitCode -eq 0 -and $stB.ExitCode -eq 0 -and $stB.Stdout -match "AI 催办口径") {
        Pass "C1-5a-st" "WorkPackage selftest 双模式（规则兜底 + AI 口径样本）均通过"
    } else {
        Fail "C1-5a-st" "selftest 失败 ruleExit=$($stA.ExitCode) aiExit=$($stB.ExitCode)"
    }
    Assert-NoTempLeak "C1-5a-tmp"

    # ── 可选 C1-3: 本机 VSE 数据库只读验收 ───────────────────────────────
    if ($TestLocalDb) {
        $rootArgs = @()
        if ($VseDataRoot) { $rootArgs = @("--data-root", $VseDataRoot) }
        elseif ($WorkspaceProject) { $rootArgs = @("--workspace-project", $WorkspaceProject) }

        # 尽量记录 DB 哈希（若指定了 VseDataRoot）
        $dbFile = $null
        $dbHashBefore = $null
        if ($VseDataRoot) {
            $candDb = Join-Path $VseDataRoot "data\vse_toolbox.db"
            if (Test-Path -LiteralPath $candDb) {
                $dbFile = $candDb
                $dbHashBefore = (Get-FileHash -LiteralPath $dbFile -Algorithm SHA256).Hash
            }
        }

        $ovRes = Invoke-Runner $DelivRunner ($rootArgs + @("project-overview", "list")) $WorkDir
        $fmRes = Invoke-Runner $DelivRunner ($rootArgs + @("deliverable-forms", "list")) $WorkDir
        $tirRes = Invoke-Runner $DelivRunner ($rootArgs + @("tir-report", "show")) $WorkDir
        Log "  [C1-3] project-overview list -> exit=$($ovRes.ExitCode)"
        Log "  [C1-3] deliverable-forms list -> exit=$($fmRes.ExitCode)"
        Log "  [C1-3] tir-report show -> exit=$($tirRes.ExitCode)"
        $jTir = $null
        try { $jTir = $tirRes.Stdout.Trim() | ConvertFrom-Json } catch { $jTir = $null }
        $ovOk = @(@(0, 10) -contains $ovRes.ExitCode)[0]
        $fmOk = @(@(0, 10) -contains $fmRes.ExitCode)[0]
        $tirOk = ($tirRes.ExitCode -eq 0) -or ($tirRes.ExitCode -eq 11 -and $null -ne $jTir -and $jTir.error.code -eq "tir_report_absent")
        if ($ovOk -and $fmOk -and $tirOk) {
            Pass "C1-3-read" "本机 VSE 只读查询全部通过（overview=$($ovRes.ExitCode), forms=$($fmRes.ExitCode), tir=$($tirRes.ExitCode)）"
        } else {
            Fail "C1-3-read" "本机 VSE 数据库读取存在失败（overview=$($ovRes.ExitCode)/$(Get-ReplySummaryTag $ovRes.Stdout), forms=$($fmRes.ExitCode)/$(Get-ReplySummaryTag $fmRes.Stdout), tir=$($tirRes.ExitCode)/$(Get-ReplySummaryTag $tirRes.Stdout)）"
        }
        if ($dbFile -and $dbHashBefore) {
            $dbHashAfter = (Get-FileHash -LiteralPath $dbFile -Algorithm SHA256).Hash
            if ($dbHashBefore -eq $dbHashAfter) {
                Pass "C1-3-ro" "vse_toolbox.db SHA-256 前后完全一致（严格零写入）"
            } else {
                Fail "C1-3-ro" "警告：vse_toolbox.db 哈希发生变化（请核对是否同时有桌面端在写入）"
            }
        } else {
            Log "SKIP [C1-3-ro] 未指定 -VseDataRoot 或未定位到 vse_toolbox.db，跳过哈希对比"
        }
    }

    # 可选：受保护的输入应停止，诊断仅记录状态。
    if ($TestEncryptedXlsx) {
        $encFull = (Resolve-Path -LiteralPath $TestEncryptedXlsx).Path
        $encDir = Split-Path -Parent $encFull
        $encName = Split-Path -Leaf $encFull
        $rNoCom = Invoke-Runner $SignRunner @(
            "sign-daily", "show", "--project", $SignProject, "--business-date", $BusinessDate,
            "--input-file", $encName
        ) $encDir
        $reply = $rNoCom.Stdout.Trim() | ConvertFrom-Json
        if ($rNoCom.ExitCode -eq 13 -and $reply.error.code -eq "protected_workbook") {
            Pass "C1-4b-block" "受保护文件已阻断"
        } else {
            Fail "C1-4b-block" "未观察到预期阻断（exit=$($rNoCom.ExitCode)）"
        }
        Assert-NoTempLeak "C1-4b-tmp"
    }
} finally {
    if ($null -eq $prevManagedPy) { Remove-Item Env:IDC_AI_MANAGED_PYTHON -ErrorAction SilentlyContinue }
    else { $env:IDC_AI_MANAGED_PYTHON = $prevManagedPy }
    [Console]::OutputEncoding = $prevOutEnc
}

Log ""
if ($Failures.Count -eq 0) {
    Log "=== 验收总结：全部自动检查项通过（0 失败）✓ ==="
} else {
    Log "=== 验收总结：存在 $($Failures.Count) 项失败 ==="
    foreach ($f in $Failures) { Log "  - $f" }
}
[System.IO.File]::WriteAllLines($ReportPath, $LogLines, [Text.UTF8Encoding]::new($false))
Write-Host ""
Write-Host "验收报告已保存：$ReportPath"
if ($Failures.Count -gt 0) { exit 1 }
exit 0
