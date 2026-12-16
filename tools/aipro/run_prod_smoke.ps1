# -*- coding: utf-8 -*-
# VSE-Toolbox × IDC AI Pro 生产环境（C1）一键只读冒烟验收脚本
# 说明：
#   1. 验收产物写入解压目录旁的 <目录名>.prod-smoke-out，本机 VSE 数据库和用户文件均为只读输入。
#   2. 自动核验：受管 Node/Python、9 件成品明文性与 DLP 密文容器头嗅探、SHA-256、%TEMP% 零残留、
#      合成 .txt/.xlsx 一致性、双源对比、外置配置、8 件手操成品、输出边界及 WorkPackage 自检。
#   3. 可选附加本机 VSE 库、受保护容器、真实 iBOM 或真实 TDC 工作簿的只读核验。

param(
    [string]$NodeExe = "",
    [string]$PythonExe = "",
    [switch]$AllowSystemNode,
    [switch]$TestLocalDb,
    [string]$VseDataRoot = "",
    [string]$WorkspaceProject = "",
    [string]$TestEncryptedXlsx = "",
    [string]$TestRealIbomXlsx = "",
    [string]$TestRealTdcXlsx = "",
    [string]$RealProject = "",
    [int]$RealUpstreamTotal = -1,
    [int]$RealTdcUpstreamTotal = -1,
    [string]$SignProject = "DEMO-A",
    [string]$BusinessDate = "2026-11-24"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$BundleParent = Split-Path -Parent $Root
$BundleName = Split-Path -Leaf $Root
$OutBase = Join-Path $BundleParent "$BundleName.prod-smoke-out"
if ($TestEncryptedXlsx -and (Test-Path -LiteralPath $TestEncryptedXlsx -PathType Leaf)) {
    $workbookDir = Split-Path -Parent (Resolve-Path -LiteralPath $TestEncryptedXlsx).Path
    $workbookPrefix = $workbookDir.TrimEnd('\') + '\'
    if ($OutBase.StartsWith($workbookPrefix, [StringComparison]::OrdinalIgnoreCase) -or $OutBase -eq $workbookDir) {
        throw "验收报告目录与工作簿目录重叠，请将解压包放到工作簿目录之外"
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
$MandatoryPass = 0
$MandatoryFail = 0
$OptionalPass = 0
$OptionalFail = 0
$OptionalSkip = 0

function Log([string]$msg) {
    $ts = Get-Date -Format "HH:mm:ss"
    $line = "[$ts] $msg"
    Write-Host $line
    $LogLines.Add($line)
}

function Pass([string]$id, [string]$detail, [switch]$Optional) {
    Log "PASS [$id] $detail"
    if ($Optional) { $script:OptionalPass++ } else { $script:MandatoryPass++ }
}

function Fail([string]$id, [string]$detail, [switch]$Optional) {
    Log "FAIL [$id] $detail"
    $Failures.Add("[$id] $detail")
    if ($Optional) { $script:OptionalFail++ } else { $script:MandatoryFail++ }
}

function SkipOpt([string]$id, [string]$detail) {
    Log "SKIP [$id] $detail"
    $script:OptionalSkip++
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
$NodeExe = (Resolve-Path -LiteralPath $NodeExe).Path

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
if ($PythonExe -and (Test-Path -LiteralPath $PythonExe -PathType Leaf)) {
    $PythonExe = (Resolve-Path -LiteralPath $PythonExe).Path
}

Log "=== VSE-Toolbox x IDC AI Pro 生产环境（C1）冒烟验收 ==="
Log "TestBundleRoot : $Root"
Log "NodeExe        : $NodeExe"
Log "ManagedPython  : $(if ($PythonExe) { $PythonExe } else { '<未显式指定，将由包装器自动探测>' })"
Log "OS             : $([System.Environment]::OSVersion.VersionString)"

$prevManagedPy = $env:IDC_AI_MANAGED_PYTHON
$prevManagedNode = $env:IDC_AI_MANAGED_NODE
$prevOutEnc = [Console]::OutputEncoding

# 公司终端透明加密容器头魔数（与 services/xlsx_preview.py 对齐，仅做只读前缀嗅探）
function Test-DlpEncryptedHeader([string]$filePath) {
    $bytes = [System.IO.File]::ReadAllBytes($filePath)
    $hex = [BitConverter]::ToString($bytes, 0, [Math]::Min($bytes.Length, 16)).Replace("-", "").ToLowerInvariant()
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

function Assert-NoTempLeak([string]$tag, [switch]$Optional) {
    $leaked = @(Get-ChildItem -LiteralPath $RunnerTemp -Force)
    if ($leaked.Count -gt 0) {
        Fail $tag "检测到子进程 TEMP 残留（$($leaked.Count) 项）" -Optional:$Optional
    } else {
        Pass $tag "子进程 TEMP 无残留" -Optional:$Optional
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

function Get-SafeStderrTag([string]$stderrText) {
    if (-not $stderrText) { return "stderr=empty" }
    $first = ($stderrText -split "`r?`n" | Where-Object { $_ -ne "" } | Select-Object -First 1)
    if ($first -match '^(IDC_INPUT_ERROR:|runtime_error:)\s*([A-Za-z0-9_/-]{1,80})$') {
        return "stderr=$($Matches[1])$($Matches[2])"
    }
    return "stderr=redacted"
}

function Read-SmokeJson($result) {
    if ($result.ExitCode -ne 0) { return $null }
    try { return ($result.Stdout | ConvertFrom-Json -ErrorAction Stop) }
    catch { return $null }
}

function Test-TdcVerification($reply, [int]$upstreamTotal) {
    return (
        $reply.ok -eq $true -and $reply.sourceVariant -ceq "tdc" -and
        $reply.columns -eq 47 -and $reply.numericStatusRows -eq 0 -and
        ($upstreamTotal -lt 0 -or $reply.reconciledWithUpstream -eq $true)
    )
}

function Invoke-SmokeConfigEdit([string]$entry, [string]$config, [string]$dataset, [string]$changeJson) {
    $changeFile = Join-Path $OutRoot "r8-$dataset.json"
    [IO.File]::WriteAllText($changeFile, $changeJson, [Text.UTF8Encoding]::new($false))
    $edit = @("config", "edit", "--config-dir", $config, "--dataset", $dataset, "--mode", "overlay", "--changes", $changeFile)
    $preview = Read-SmokeJson (Invoke-Runner $entry $edit $Root)
    if ($preview.previewDigest -cnotmatch '^[0-9a-f]{64}$') { return $null }
    return (Read-SmokeJson (Invoke-Runner $entry ($edit + @("--commit", $preview.previewDigest)) $Root))
}

try {
    $env:IDC_AI_MANAGED_NODE = $NodeExe
    if ($PythonExe) { $env:IDC_AI_MANAGED_PYTHON = $PythonExe }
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

    # ── C1-4a-r7: 真实形态合成 iBOM（含 /[], 项目名、日期单号、12人完整MD、连续两天基线与错基线告警） ─
    $r7D1 = Join-Path $samplesDir "demo_sign_report_ibom_realistic_d1.xlsx"
    $r7D2 = Join-Path $samplesDir "demo_sign_report_ibom_realistic_d2.xlsx"
    $r7Wrong = Join-Path $samplesDir "demo_sign_report_ibom_wrong_proj.xlsx"
    $realisticProject = "DEMO/A [CKD], 总成"
    $ibomD1Rel = "$BundleName/samples/demo_sign_report_ibom_realistic_d1.xlsx"
    $ibomD2Rel = "$BundleName/samples/demo_sign_report_ibom_realistic_d2.xlsx"
    $reportsRel = (Split-Path -Leaf $OutBase) + "/" + (Split-Path -Leaf $OutRoot)
    if ((Test-Path -LiteralPath $r7D1) -and (Test-Path -LiteralPath $r7D2) -and (Test-Path -LiteralPath $r7Wrong)) {
        $r7OkOut = "$reportsRel/daily-20261202-01"
        $r7RejOut = "$reportsRel/daily-20261202-02"
        $r7Run = Invoke-Runner $SignRunner @(
            "sign-daily", "show", "--project", $realisticProject, "--business-date", "2026-11-24",
            "--input-file", $ibomD2Rel, "--baseline-file", $ibomD1Rel, "--baseline-date", "2026-11-23",
            "--summary-md", "--remind", "--out-dir", $r7OkOut
        ) $BundleParent
        $r7RejRun = Invoke-Runner $SignRunner @(
            "sign-daily", "show", "--project", $realisticProject, "--business-date", "2026-11-24",
            "--input-file", $ibomD2Rel,
            "--baseline-file", "$BundleName/samples/demo_sign_report_ibom_wrong_proj.xlsx", "--baseline-date", "2026-11-23",
            "--summary-md", "--remind", "--remind-limit", "120", "--out-dir", $r7RejOut
        ) $BundleParent
        if ($r7Run.ExitCode -eq 0 -and $r7RejRun.ExitCode -eq 0) {
            $jR7 = ($r7Run.Stdout.Trim() | ConvertFrom-Json).data
            $jR7Rej = ($r7RejRun.Stdout.Trim() | ConvertFrom-Json).data
            $mdOk = [System.IO.File]::ReadAllText((Join-Path $OutRoot "daily-20261202-01\3D单签署进展汇总.md"), [Text.UTF8Encoding]::new($false))
            $mdRej = [System.IO.File]::ReadAllText((Join-Path $OutRoot "daily-20261202-02\3D单签署进展汇总.md"), [Text.UTF8Encoding]::new($false))
            $remRej = [System.IO.File]::ReadAllText((Join-Path $OutRoot "daily-20261202-02\remind.txt"), [Text.UTF8Encoding]::new($false)).TrimEnd("`r", "`n")
            $r7Checks = (
                $jR7.project -eq $realisticProject -and
                $jR7.progress.newlyCompletedCount -eq 1 -and
                $mdOk.Contains("IBOM-20261202-001") -and
                $mdOk.Contains("202612010001") -and
                $mdOk.Contains("演示甲12") -and
                (-not $mdOk.Contains("当前展示前")) -and
                $jR7Rej.provenance.baselineRejected -eq $true -and
                $mdRej.Contains("指定基线未覆盖本项目，本次仅展示当日数据。") -and
                $remRej.Length -le 120 -and
                $remRej.Contains("指定基线未覆盖本项目，本次仅展示当日数据。")
            )
            if ($r7Checks) {
                Pass "C1-4a-r7-realshape" "r7 真实形态合成 iBOM 闭环通过（/[], 项目名、3 类业务单号、12 人完整 MD、D1→D2 进展、错基线 120 字告警）"
            } else {
                Fail "C1-4a-r7-realshape" "r7 真实形态合成 iBOM 断言未全满足"
            }
        } else {
            Fail "C1-4a-r7-realshape" "r7 真实形态合成 iBOM 运行失败 okExit=$($r7Run.ExitCode)/$(Get-ReplySummaryTag $r7Run.Stdout) rejExit=$($r7RejRun.ExitCode)/$(Get-ReplySummaryTag $r7RejRun.Stdout)"
        }
    } else {
        Fail "C1-4a-r7-realshape" "缺失 r7 真实形态合成 iBOM 样本（samples/demo_sign_report_ibom_realistic_*.xlsx）"
    }

    # ── r8 双源、外置配置与零额度出件 ────────────────────────────────────
    $tdcD1Name = "demo_sign_report_tdc_realistic_d1.xlsx"
    $tdcD2Name = "demo_sign_report_tdc_realistic_d2.xlsx"
    $tdcD2 = Join-Path $samplesDir $tdcD2Name
    $tdcSampleTotal = 3
    $tdcVer = Invoke-Runner $ibomVerifier @(
        "--file", $tdcD2, "--expected-variant", "tdc", "--smart-query-total", "$tdcSampleTotal", "--json"
    ) $Root
    if (Test-TdcVerification (Read-SmokeJson $tdcVer) $tdcSampleTotal) {
        Pass "C1-4a-tdc-verify" "合成 TDC 核验通过（47 列，$tdcSampleTotal 去重单，数字状态码为 0，已对账）"
    } else {
        Fail "C1-4a-tdc-verify" "合成 TDC 核验失败或统计不符 exit=$($tdcVer.ExitCode)"
    }

    $dualScope = @(
        "--project", $realisticProject, "--tdc-project", "DEMO-TDC-OLD",
        "--business-date", "2026-11-24", "--baseline-date", "2026-11-23"
    )
    $dualArgs = @("--response-schema", "2.0") + $dualScope + @(
        "--input-file", $ibomD2Rel, "--baseline-file", $ibomD1Rel,
        "--tdc-input-file", "$BundleName/samples/$tdcD2Name", "--tdc-baseline-file", "$BundleName/samples/$tdcD1Name"
    )
    $summaryName = "3D单签署进展汇总.md"
    $dualInspect = Invoke-Runner $SignRunner (@("sign-daily", "inspect") + $dualArgs) $BundleParent
    $dualShow = Invoke-Runner $SignRunner (
        @("sign-daily", "show", "--summary-md", "--out-dir", "$reportsRel/r8-dual") + $dualArgs
    ) $BundleParent
    $dualInspectReply = Read-SmokeJson $dualInspect
    $dualShowReply = Read-SmokeJson $dualShow
    $dual = $dualInspectReply.data
    $shown = $dualShowReply.data
    $dualMd = Join-Path $OutRoot "r8-dual\$summaryName"
    if ($dualInspectReply.schemaVersion -ceq "2.0" -and $dualShowReply.schemaVersion -ceq "2.0" -and
        $dual.sourceVariant -ceq "dual" -and $shown.provenance.sourceVariant -ceq "dual" -and
        $dual.readyToShow -eq $true -and $dual.sourceCounts.ibom -eq 13 -and $dual.sourceCounts.tdc -eq 2 -and
        $shown.provenance.sourceCounts.ibom -eq 13 -and $shown.provenance.sourceCounts.tdc -eq 2 -and
        $dual.dualSource.conflictCount -eq 0 -and $shown.provenance.dualSource.conflictCount -eq 0 -and
        $dual.dualSource.overlapFlows -eq 2 -and $shown.provenance.dualSource.overlapFlows -eq 2 -and
        $shown.progress.baseDate -ceq "2026-11-23" -and $shown.progress.newlyCompletedCount -eq 1 -and
        (Test-Path -LiteralPath $dualMd -PathType Leaf) -and
        ([IO.File]::ReadAllText($dualMd).Contains("TDC 2 份 + iBOM 13 份"))) {
        Pass "C1-4a-r8-dual" "双源预检与出件通过（连续两天重叠各 1 单、零冲突、双源独有单与基线进展均计入）"
    } else {
        Fail "C1-4a-r8-dual" "双源预检、出件或来源披露校验失败 inspectExit=$($dualInspect.ExitCode) showExit=$($dualShow.ExitCode)"
    }

    $localEntry = Join-Path $Root "vse_local.mjs"
    $configDir = Join-Path $OutRoot "r8-cfg"
    $configOk = $false
    $init = Read-SmokeJson (Invoke-Runner $localEntry @("config", "init", "--config-dir", $configDir) $Root)
    if ($init.revision -eq 0) {
        $rosterEdit = Invoke-SmokeConfigEdit $localEntry $configDir "roster" (
            '[{"name":"演示甲02","department":"车身科","deleted":false}]'
        )
        $ruleEdit = Invoke-SmokeConfigEdit $localEntry $configDir "rules" (
            '[{"id":"DEMO-R8","name":"演示专用规则","remark":"","aliases":"","enabled":true,"deleted":false}]'
        )
        $cfgShow = Read-SmokeJson (Invoke-Runner $SignRunner (
            @("sign-daily", "show", "--config-dir", $configDir, "--summary-md", "--out-dir", "$reportsRel/r8-config-show") + $dualArgs
        ) $BundleParent)
        $configMd = Join-Path $OutRoot "r8-config-show\$summaryName"
        if ($rosterEdit.revision -eq 1 -and $ruleEdit.revision -eq 2 -and
            $cfgShow.schemaVersion -ceq "2.0" -and $cfgShow.data.provenance.settingsSource -ceq "external_config" -and
            $cfgShow.data.provenance.configRevision -eq $ruleEdit.revision -and
            $cfgShow.data.provenance.rosterMode -ceq "overlay" -and $cfgShow.data.provenance.rulesMode -ceq "overlay" -and
            (Test-Path -LiteralPath $configMd -PathType Leaf)) {
            $configText = [IO.File]::ReadAllText($configMd)
            $configOk = (($configText -split '\r?\n', 4)[2] -clike "*配置来源*本地覆盖*") -and
                $configText.IndexOf($OutRoot, [StringComparison]::OrdinalIgnoreCase) -lt 0
        }
    }
    if ($configOk) {
        Pass "C1-4a-r8-config" "外置花名册与规则的预览、提交和只读加载通过（revision=2，MD 顶部披露覆盖且不含本地路径）"
    } else {
        Fail "C1-4a-r8-config" "外置配置初始化、预览提交、只读加载或来源披露校验失败"
    }

    $localOut = Join-Path $OutRoot "r8-local-out"
    $local = Invoke-Runner $localEntry (@("report") + $dualScope + @(
        "--input-file", $r7D2, "--baseline-file", $r7D1,
        "--tdc-input-file", $tdcD2, "--tdc-baseline-file", (Join-Path $samplesDir $tdcD1Name),
        "--config-dir", $configDir, "--out-dir", $localOut
    )) $Root
    $localReply = Read-SmokeJson $local
    $localNames = @("external.svg", "sections.svg", "approval.svg", "external.png", "sections.png", "approval.png", $summaryName, "remind.txt")
    $localFiles = @(Get-ChildItem -LiteralPath $localOut -Force -ErrorAction SilentlyContinue)
    $localOk = $localReply.status -ceq "ok" -and @($localReply.artifacts).Count -eq 8 -and $localFiles.Count -eq 8 -and
        (($localFiles | ForEach-Object Name | Sort-Object) -join "|") -ceq (($localNames | Sort-Object) -join "|")
    if ($localOk) {
        foreach ($file in $localFiles) {
            if ($file.PSIsContainer -or !$file.Length -or (Test-DlpEncryptedHeader $file.FullName)) {
                $localOk = $false
                break
            }
            if ($file.Extension -ceq ".png") {
                $png = [IO.File]::ReadAllBytes($file.FullName)
                if ($png.Length -lt 8 -or [BitConverter]::ToString($png, 0, 8) -cne "89-50-4E-47-0D-0A-1A-0A") {
                    $localOk = $false
                    break
                }
            }
        }
    }
    if ($localOk) {
        Pass "C1-4a-r8-local" "零 Agent 调用双源出件通过（精确 8 件明文成品，3 张 PNG 文件签名正确）"
    } else {
        Fail "C1-4a-r8-local" "手操出件、文件清单或明文校验失败 exit=$($local.ExitCode)"
    }
    Assert-NoTempLeak "C1-4a-r8-tmp"

    # ── C1-6: 输出不覆盖与非法参数边界 ───────────────────────────────────
    $resDup = Invoke-Runner $SignRunner @(
        "sign-daily", "show", "--project", "DEMO-A", "--business-date", "2026-11-24",
        "--fixture", "--remind", "--out-dir", "daily-demo"
    ) $WorkDir
    $dupJson = $resDup.Stdout.Trim() | ConvertFrom-Json
    if ($resDup.ExitCode -eq 21 -and $dupJson.error.code -eq "output_exists") {
        Pass "C1-6a" "已有目标目录正确拒绝覆盖（exit 21 / output_exists）"
    } else {
        Fail "C1-6a" "预期 exit 21/output_exists，实际 exit=$($resDup.ExitCode) $(Get-ReplySummaryTag $resDup.Stdout)"
    }

    $resBadFlag = Invoke-Runner $SignRunner @(
        "sign-daily", "show", "--project", "DEMO-A", "--business-date", "2026-11-24",
        "--fixture", "--rich-png", "--no-rich-png"
    ) $WorkDir
    $badJson = $resBadFlag.Stdout.Trim() | ConvertFrom-Json
    if ($resBadFlag.ExitCode -eq 21 -and $badJson.error.code -eq "artifact_options" -and $resBadFlag.Stderr.StartsWith("IDC_INPUT_ERROR:")) {
        Pass "C1-6b" "冲突扩展参数正确返回 exit 21 + IDC_INPUT_ERROR: 且无堆栈泄露"
    } else {
        Fail "C1-6b" "冲突参数返回异常 exit=$($resBadFlag.ExitCode) $(Get-ReplySummaryTag $resBadFlag.Stdout) $(Get-SafeStderrTag $resBadFlag.Stderr)"
    }
    Assert-NoTempLeak "C1-6c"

    # ── C1-5a: WorkPackage validate & selftest ──────────────────────────
    $valRes = Invoke-Runner (Join-Path $WpDir "scripts\validate.mjs") @() $WpDir
    if ($valRes.ExitCode -eq 0 -and $valRes.Stdout -match "结构自检通过") {
        Pass "C1-5a-val" "WorkPackage validate.mjs 通过"
    } else {
        Fail "C1-5a-val" "validate.mjs 失败 exit=$($valRes.ExitCode) $(Get-SafeStderrTag $valRes.Stderr)"
    }

    $wpOutA = Join-Path $OutRoot "wp-selftest-rule"
    $stA = Invoke-Runner (Join-Path $WpDir "scripts\selftest.mjs") @("--fixture", "--out", $wpOutA) $WpDir
    $wpOutB = Join-Path $OutRoot "wp-selftest-ai"
    $stB = Invoke-Runner (Join-Path $WpDir "scripts\selftest.mjs") @(
        "--fixture", "--nudge", (Join-Path $Root "samples\nudge_plan.sample.json"), "--out", $wpOutB
    ) $WpDir
    $wpContractOk = $false
    try {
        $extRes = Get-Content -LiteralPath (Join-Path $wpOutA "extract.result.json") -Raw -Encoding UTF8 | ConvertFrom-Json
        $renRes = Get-Content -LiteralPath (Join-Path $wpOutA "render.result.json") -Raw -Encoding UTF8 | ConvertFrom-Json
        $extRoles = @("sign_report", "chart_external", "chart_sections", "chart_approval")
        $renRoles = @("summary_md", "remind_txt", "nudge_plan_verified")
        $extPathsOk = ($extRoles | ForEach-Object { $p = $extRes.outputs.$_; $p -and [System.IO.Path]::IsPathRooted($p) -and (Test-Path -LiteralPath $p) }) -notcontains $false
        $renPathsOk = ($renRoles | ForEach-Object { $p = $renRes.outputs.$_; $p -and [System.IO.Path]::IsPathRooted($p) -and (Test-Path -LiteralPath $p) }) -notcontains $false
        $wpContractOk = $extPathsOk -and $renPathsOk -and ($null -ne $extRes.metrics) -and ($null -ne $renRes.metrics)
    } catch { $wpContractOk = $false }
    if ($stA.ExitCode -eq 0 -and $stB.ExitCode -eq 0 -and $stB.Stdout -match "AI 催办口径" -and $wpContractOk) {
        Pass "C1-5a-st" "WorkPackage selftest 双模式（规则兜底 + AI 口径样本）及 outputs[role]/metrics 契约均通过"
    } else {
        Fail "C1-5a-st" "selftest 失败 ruleExit=$($stA.ExitCode) aiExit=$($stB.ExitCode) contractOk=$wpContractOk"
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
            Pass "C1-3-read" "本机 VSE 只读查询全部通过（overview=$($ovRes.ExitCode), forms=$($fmRes.ExitCode), tir=$($tirRes.ExitCode)）" -Optional
        } else {
            Fail "C1-3-read" "本机 VSE 数据库读取存在失败（overview=$($ovRes.ExitCode)/$(Get-ReplySummaryTag $ovRes.Stdout), forms=$($fmRes.ExitCode)/$(Get-ReplySummaryTag $fmRes.Stdout), tir=$($tirRes.ExitCode)/$(Get-ReplySummaryTag $tirRes.Stdout)）" -Optional
        }
        if ($dbFile -and $dbHashBefore) {
            $dbHashAfter = (Get-FileHash -LiteralPath $dbFile -Algorithm SHA256).Hash
            if ($dbHashBefore -eq $dbHashAfter) {
                Pass "C1-3-ro" "vse_toolbox.db SHA-256 前后完全一致（严格零写入）" -Optional
            } else {
                Fail "C1-3-ro" "警告：vse_toolbox.db 哈希发生变化（请核对是否同时有桌面端在写入）" -Optional
            }
        } else {
            SkipOpt "C1-3-ro" "未指定 -VseDataRoot 或未定位到 vse_toolbox.db，跳过哈希对比"
        }
    } else {
        SkipOpt "C1-3" "未传 -TestLocalDb，跳过本机 VSE 库只读对接"
    }

    # 可选 C1-4b：受保护的输入应停止，诊断仅记录状态。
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
            Pass "C1-4b-block" "受保护文件已阻断（exit 13 / protected_workbook）" -Optional
        } else {
            Fail "C1-4b-block" "未观察到预期阻断（exit=$($rNoCom.ExitCode) $(Get-ReplySummaryTag $rNoCom.Stdout)）" -Optional
        }
        Assert-NoTempLeak "C1-4b-tmp" -Optional
    } else {
        SkipOpt "C1-4b" "未传 -TestEncryptedXlsx，跳过受保护工作簿阻断验证"
    }

    # 可选 C1-4c：真实授权明文 iBOM 报表只读核验与 inspect 预检（零业务明细落盘）
    if ($TestRealIbomXlsx) {
        $realFull = (Resolve-Path -LiteralPath $TestRealIbomXlsx).Path
        $realDir = Split-Path -Parent $realFull
        $realName = Split-Path -Leaf $realFull
        $verArgs = @("--file", $realFull, "--json")
        if ($RealUpstreamTotal -ge 0) { $verArgs += @("--smart-query-total", "$RealUpstreamTotal") }
        $rRealVer = Invoke-Runner $ibomVerifier $verArgs $Root
        if ($rRealVer.ExitCode -eq 0) {
            $jRv = $rRealVer.Stdout.Trim() | ConvertFrom-Json
            Pass "C1-4c-verify" "真实 iBOM 核验通过（columns=$($jRv.columns), rows=$($jRv.rows), serials=$($jRv.distinctNonEmptySerialCount), reconciled=$($jRv.reconciledWithUpstream)）" -Optional
        } else {
            Fail "C1-4c-verify" "真实 iBOM 核验失败 exit=$($rRealVer.ExitCode)" -Optional
        }
        $inspArgs = @("sign-daily", "inspect", "--business-date", $BusinessDate, "--input-file", $realName)
        if ($RealProject) { $inspArgs += @("--project", $RealProject, "--review-offset", "0") }
        $rRealInsp = Invoke-Runner $SignRunner $inspArgs $realDir
        if ($rRealInsp.ExitCode -eq 0) {
            $jRi = ($rRealInsp.Stdout.Trim() | ConvertFrom-Json).data
            $revTotal = if ($jRi.reviewPage) { $jRi.reviewPage.total } else { @($jRi.reviewItems).Count }
            Pass "C1-4c-inspect" "真实表单只读预检通过（variant=$($jRi.sourceVariant), projects=$(@($jRi.projects).Count), reviewTotal=$revTotal, ready=$($jRi.readyToShow)）" -Optional
        } else {
            Fail "C1-4c-inspect" "真实表单预检失败 exit=$($rRealInsp.ExitCode) $(Get-ReplySummaryTag $rRealInsp.Stdout)" -Optional
        }
        Assert-NoTempLeak "C1-4c-tmp" -Optional
    } else {
        SkipOpt "C1-4c" "未传 -TestRealIbomXlsx，跳过真实生产表单核验（生产签收须在公司终端实测为 PASS）"
    }

    # 可选 C1-4d：真实授权明文 TDC 工作簿只读核验。
    if (!$TestRealTdcXlsx) {
        SkipOpt "C1-4d" "未传 -TestRealTdcXlsx，真实 TDC 与 iBOM 双源生产可用须在公司授权终端实测签收"
    } elseif (!(Test-Path -LiteralPath $TestRealTdcXlsx -PathType Leaf)) {
        Fail "C1-4d" "无法定位 TDC 样本文件" -Optional
    } else {
        $tdcFull = (Resolve-Path -LiteralPath $TestRealTdcXlsx).Path
        $tdcVerArgs = @("--file", $tdcFull, "--expected-variant", "tdc", "--json")
        if ($RealTdcUpstreamTotal -ge 0) { $tdcVerArgs += @("--smart-query-total", "$RealTdcUpstreamTotal") }
        $realTdcVer = Invoke-Runner $ibomVerifier $tdcVerArgs $Root
        $tdcStats = Read-SmokeJson $realTdcVer
        if (Test-TdcVerification $tdcStats $RealTdcUpstreamTotal) {
            Pass "C1-4d-verify" "真实 TDC 核验通过（列数=47，去重单数=$([int]$tdcStats.distinctNonEmptySerialCount)，数字状态码=0，对账=$($tdcStats.reconciledWithUpstream -eq $true)）" -Optional
        } else {
            Fail "C1-4d-verify" "真实 TDC 核验失败 exit=$($realTdcVer.ExitCode)" -Optional
        }
        $realTdcInspect = Invoke-Runner $SignRunner @(
            "sign-daily", "inspect", "--response-schema", "2.0", "--business-date", $BusinessDate,
            "--input-file", (Split-Path -Leaf $tdcFull)
        ) (Split-Path -Parent $tdcFull)
        $tdcInspect = Read-SmokeJson $realTdcInspect
        if ($tdcInspect.schemaVersion -ceq "2.0" -and $tdcInspect.data.sourceVariant -ceq "tdc") {
            $projectCount = [int]$tdcInspect.meta.lists.projects.total
            $gateBlocked = $tdcInspect.data.statusGateBlocked -eq $true
            Pass "C1-4d-inspect" "真实 TDC 只读预检通过（项目数=$projectCount，状态门禁阻断=$gateBlocked）" -Optional
        } else {
            Fail "C1-4d-inspect" "真实 TDC 只读预检失败 exit=$($realTdcInspect.ExitCode)" -Optional
        }
        Assert-NoTempLeak "C1-4d-tmp" -Optional
    }
} finally {
    if ($null -eq $prevManagedPy) { Remove-Item Env:IDC_AI_MANAGED_PYTHON -ErrorAction SilentlyContinue }
    else { $env:IDC_AI_MANAGED_PYTHON = $prevManagedPy }
    if ($null -eq $prevManagedNode) { Remove-Item Env:IDC_AI_MANAGED_NODE -ErrorAction SilentlyContinue }
    else { $env:IDC_AI_MANAGED_NODE = $prevManagedNode }
    [Console]::OutputEncoding = $prevOutEnc
}

Log ""
Log "必测检查项统计：PASS=$MandatoryPass, FAIL=$MandatoryFail"
Log "可选环境项统计：PASS=$OptionalPass, FAIL=$OptionalFail, SKIP=$OptionalSkip"
if ($Failures.Count -eq 0) {
    if ($OptionalSkip -gt 0) {
        Log "=== 验收总结：必测项全部通过（0 失败），另有 $OptionalSkip 项环境/真实表单项待现场实测 ==="
    } else {
        Log "=== 验收总结：全部必测及可选检查项通过（0 失败）✓ ==="
    }
} else {
    Log "=== 验收总结：存在 $($Failures.Count) 项失败 ==="
    foreach ($f in $Failures) { Log "  - $f" }
}
[System.IO.File]::WriteAllLines($ReportPath, $LogLines, [Text.UTF8Encoding]::new($false))
Write-Host ""
Write-Host "验收报告已保存：$ReportPath"
if ($Failures.Count -gt 0) { exit 1 }
exit 0
