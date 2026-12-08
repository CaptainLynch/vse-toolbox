# P0′ 独立运行目录一键冒烟、双向 MANIFEST 与真实 WorkPackage 验真脚本（PowerShell 5.1 兼容）
[CmdletBinding()]
param(
    [string]$RuntimeRoot = '',
    [string]$NodeExe = '',
    [string]$WorkDir = '',
    [string]$ZipPath = '',
    [switch]$AllowSystemPython,
    [switch]$AllowPathFallback,
    [switch]$AllowDegraded,
    [switch]$AllowExistingState
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

if (-not $RuntimeRoot) {
    $RuntimeRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
} else {
    $RuntimeRoot = (Resolve-Path -LiteralPath $RuntimeRoot).Path
}

# Discover verifiable IDC AI PRO managed node.exe from canonical install roots + machine-level HKLM Uninstall hives ONLY (never user-writable HKCU, Astra R11 #10 / Carbon R11 P2-1).
function Extract-InstallRootFromRegValue([string]$RawVal) {
    if ([string]::IsNullOrWhiteSpace($RawVal)) { return '' }
    $clean = $RawVal.Trim()
    if ($clean.StartsWith('"')) {
        $endQ = $clean.IndexOf('"', 1)
        if ($endQ -gt 1) { $clean = $clean.Substring(1, $endQ - 1) }
    }
    $clean = ($clean -replace ',\s*-?\d+\s*$', '').Trim()
    if ($clean -match '\.exe$') {
        return [System.IO.Path]::GetDirectoryName($clean)
    }
    return $clean
}

$trustedManagedRoots = [System.Collections.Generic.List[string]]::new()
if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
    [void]$trustedManagedRoots.Add((Join-Path $env:LOCALAPPDATA 'Programs\IDC AI PRO'))
}
foreach ($fixedRoot in @(
    'C:\Program Files\IDC AI PRO',
    'D:\IDC AI PRO',
    'E:\IDC AI PRO\IDC AI PRO'
)) {
    [void]$trustedManagedRoots.Add($fixedRoot)
}
foreach ($regRoot in @(
    'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
)) {
    try {
        Get-ItemProperty -Path $regRoot -ErrorAction SilentlyContinue | ForEach-Object {
            $dn = if ($_.PSObject.Properties['DisplayName']) { [string]$_.DisplayName } else { '' }
            if ($dn -match '^IDC\s*AI\s*Pro(?:\s|$)') {
                $loc = if ($_.PSObject.Properties['InstallLocation']) { [string]$_.InstallLocation } else { '' }
                if ([string]::IsNullOrWhiteSpace($loc) -and $_.PSObject.Properties['DisplayIcon']) {
                    $loc = Extract-InstallRootFromRegValue ([string]$_.DisplayIcon)
                }
                if ([string]::IsNullOrWhiteSpace($loc) -and $_.PSObject.Properties['UninstallString']) {
                    $loc = Extract-InstallRootFromRegValue ([string]$_.UninstallString)
                }
                if (-not [string]::IsNullOrWhiteSpace($loc)) { [void]$trustedManagedRoots.Add($loc.Trim()) }
            }
        }
    } catch {
        # Ignore inaccessible registry hives in restricted corporate profiles
        $null = $_
    }
}

# Require complete IDC AI Pro installation layout (IDC AI Pro.exe + resources\app.asar + signed resources\bin\node.exe) before trusting any candidate (Astra R11 #10).
$existingManagedNodes = @()
foreach ($instRoot in $trustedManagedRoots) {
    if ([string]::IsNullOrWhiteSpace($instRoot)) { continue }
    $candNode = Join-Path $instRoot 'resources\bin\node.exe'
    $candApp = Join-Path $instRoot 'IDC AI Pro.exe'
    $candAsar = Join-Path $instRoot 'resources\app.asar'
    if (
        (Test-Path -LiteralPath $candNode -PathType Leaf) -and
        (Test-Path -LiteralPath $candApp -PathType Leaf) -and
        (Test-Path -LiteralPath $candAsar -PathType Leaf)
    ) {
        $sig = Get-AuthenticodeSignature -LiteralPath $candNode -ErrorAction SilentlyContinue
        if ($null -ne $sig -and $null -ne $sig.SignerCertificate -and $sig.Status -ne 'HashMismatch') {
            $existingManagedNodes += (Resolve-Path -LiteralPath $candNode).Path
        }
    }
}

$trustedPhysicalMap = @{}
$trustedPhysicalList = @()
if ($existingManagedNodes.Count -gt 0) {
    $verifierNode = $existingManagedNodes[0]
    $canonJs = @'
const fs = require('node:fs');
const out = [];
for (const p of process.argv.slice(1)) {
  try { out.push(fs.realpathSync.native(p)); } catch { out.push(''); }
}
process.stdout.write(JSON.stringify(out));
'@
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $canonJson = (& $verifierNode '--no-warnings' '-e' $canonJs '--' @existingManagedNodes 2>$null | Out-String).Trim()
        $canonRc = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($canonRc -eq 0 -and $canonJson) {
        foreach ($phys in ($canonJson | ConvertFrom-Json)) {
            if ($phys) {
                $key = $phys.ToLowerInvariant()
                if (-not $trustedPhysicalMap.ContainsKey($key)) {
                    $trustedPhysicalMap[$key] = $phys
                    $trustedPhysicalList += $phys
                }
            }
        }
    }
}

$nodeSource = 'explicit'
if (-not $NodeExe) {
    if ($trustedPhysicalList.Count -gt 0) {
        $NodeExe = $trustedPhysicalList[0]
        $nodeSource = 'managed'
    } elseif ($AllowPathFallback) {
        $cmd = Get-Command node.exe -ErrorAction SilentlyContinue
        if ($cmd) {
            $NodeExe = $cmd.Source
            $nodeSource = 'path-fallback'
        }
    }
} else {
    $NodeExe = (Resolve-Path -LiteralPath $NodeExe).Path
    # Verify explicit -NodeExe resolves to a trusted physical managed binary using the verified verifier node, and ALWAYS execute the verified physical binary directly (Astra R11 #10).
    $matchedPhys = $null
    if ($trustedPhysicalList.Count -gt 0) {
        $verifierNode = $trustedPhysicalList[0]
        $resolveExplicitJs = "const fs = require('node:fs'); process.stdout.write(fs.realpathSync.native(process.argv[1]));"
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $explicitPhys = (& $verifierNode '--no-warnings' '-e' $resolveExplicitJs '--' $NodeExe 2>$null | Out-String).Trim()
            $resRc = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevEap
        }
        if ($resRc -eq 0 -and $explicitPhys) {
            $lookupKey = $explicitPhys.ToLowerInvariant()
            if ($trustedPhysicalMap.ContainsKey($lookupKey)) {
                $matchedPhys = $trustedPhysicalMap[$lookupKey]
            }
        }
    }
    if ($matchedPhys) {
        $NodeExe = $matchedPhys
        $nodeSource = 'managed-explicit'
    } else {
        $nodeSource = 'unmanaged-explicit'
    }
}

if (-not $NodeExe -or -not (Test-Path -LiteralPath $NodeExe -PathType Leaf)) {
    throw 'SMOKE_ASSERT_FAILED: Managed AI Pro node.exe not found (pass -NodeExe or -AllowPathFallback for non-official dev check).'
}
if (-not $AllowPathFallback -and $nodeSource -notin @('managed', 'managed-explicit')) {
    throw "SMOKE_ASSERT_FAILED: Refusing non-managed node.exe ($nodeSource) in official sign-off mode; pass -AllowPathFallback only for dev."
}

$nodeVer = (& $NodeExe '-v').Trim()
if ($nodeVer -notmatch '^v(\d+)\.' -or [int]$Matches[1] -lt 22) {
    throw "SMOKE_ASSERT_FAILED: Node.js >= 22 is required for node:sqlite (got $nodeVer)"
}
Write-Host ("INFO [RUNTIME] node={0} ({1}, source={2}) systemPythonFallback={3} degradedMode={4}" -f $NodeExe, $nodeVer, $nodeSource, [bool]$AllowSystemPython, [bool]$AllowDegraded)

$prevAllowSysPy = $env:VSE_AIPRO_ALLOW_SYSTEM_PYTHON
$prevAllowBridge = $env:VSE_AIPRO_ALLOW_CUSTOM_BRIDGE_ROOTS
$cleanupScratch = $false
$smokeBase = $null

function Assert-True([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw "SMOKE_ASSERT_FAILED: $Message" }
}

function Invoke-VseCli([string]$TargetRoot, [string[]]$CliArgs, [switch]$AllowFailure) {
    $cliPath = Join-Path $TargetRoot 'runtime\vse_cli.mjs'
    $cmdLabel = ($CliArgs | Select-Object -First 2) -join ' '
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $raw = & $NodeExe '--no-warnings' $cliPath @CliArgs 2>$null
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    $text = ($raw | Out-String).Trim()
    $parsed = $null
    if ($text) {
        try { $parsed = $text | ConvertFrom-Json } catch { $parsed = $null }
    }
    if (-not $AllowFailure -and $code -ne 0) {
        $errCode = if ($parsed -and $parsed.PSObject.Properties['code']) { $parsed.code } else { 'E_CLI_FAILED' }
        throw "CLI failed (cmd=$cmdLabel exit=$code code=$errCode)"
    }
    Assert-True ($null -ne $parsed) "Invalid or empty JSON response for cmd=$cmdLabel (exit=$code)"
    return [pscustomobject]@{ ExitCode = $code; Json = $parsed }
}

function Invoke-WpStage([string]$TargetRoot, [string[]]$StageArgs) {
    $stagePath = Join-Path $TargetRoot 'workpackages\vse-sign-daily-p0\scripts\run_p0_stage.mjs'
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $raw = & $NodeExe '--no-warnings' $stagePath @StageArgs 2>$null
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    return [pscustomobject]@{ ExitCode = $code; Output = ($raw | Out-String).Trim() }
}

function Resolve-PhysicalPathNoCreate([string]$RawPath) {
    $providerPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($RawPath)
    $js = @'
const fs = require('node:fs');
const path = require('node:path');
let cur = path.resolve(process.argv[1]);
const tail = [];
while (true) {
  try {
    fs.lstatSync(cur);
    break;
  } catch (e) {
    if (e && (e.code === 'ENOENT' || e.code === 'ENOTDIR')) {
      const parent = path.dirname(cur);
      if (parent === cur) break;
      tail.unshift(path.basename(cur));
      cur = parent;
    } else {
      throw e;
    }
  }
}
const base = fs.realpathSync.native(cur);
process.stdout.write(path.join(base, ...tail));
'@
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $resolved = & $NodeExe '--no-warnings' '-e' $js '--' $providerPath 2>$null
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    Assert-True ($code -eq 0 -and -not [string]::IsNullOrWhiteSpace(($resolved | Out-String))) ("Failed to resolve physical path for: $RawPath")
    return (($resolved | Out-String).Trim())
}

function Invoke-ManagedNodeHelper([string]$Script, [string[]]$ScriptArgs, [string]$StdinAscii = $null) {
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if ($null -ne $StdinAscii) {
            $out = ($StdinAscii | & $NodeExe '--no-warnings' '-e' $Script '--' @ScriptArgs 2>&1 | Out-String)
        } else {
            $out = (& $NodeExe '--no-warnings' '-e' $Script '--' @ScriptArgs 2>&1 | Out-String)
        }
        $rc = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($rc -ne 0) {
        throw "SMOKE_ASSERT_FAILED: Managed node helper failed (exit=$rc): $($out.Trim())"
    }
    return $out
}

function Copy-RuntimeTreeManagedNode([string]$SrcDir, [string]$DstDir) {
    $js = @'
const fs = require('node:fs');
const path = require('node:path');
const srcRoot = path.resolve(process.argv[1]);
const dstRoot = path.resolve(process.argv[2]);
const dlp = Buffer.from('17da5fa01633cd9abc5b6cbf14aa1e33', 'hex');
fs.mkdirSync(dstRoot, { recursive: true });
function walk(src, dst, topLevel) {
  for (const ent of fs.readdirSync(src, { withFileTypes: true })) {
    if (topLevel && ent.name.toLowerCase() === 'data') continue;
    const s = path.join(src, ent.name);
    const d = path.join(dst, ent.name);
    if (ent.isSymbolicLink()) {
      throw new Error('symlink forbidden in runtime tree: ' + s);
    }
    if (ent.isDirectory()) {
      fs.mkdirSync(d, { recursive: true });
      walk(s, d, false);
    } else if (ent.isFile()) {
      fs.copyFileSync(s, d);
      const fd = fs.openSync(d, 'r');
      try {
        const head = Buffer.alloc(16);
        const n = fs.readSync(fd, head, 0, 16, 0);
        if (n >= 16 && head.equals(dlp)) {
          throw new Error('DLP container header detected after managed node copy: ' + d);
        }
      } finally {
        fs.closeSync(fd);
      }
    }
  }
}
walk(srcRoot, dstRoot, true);
'@
    $null = Invoke-ManagedNodeHelper $js @($SrcDir, $DstDir)
}

function Copy-FileManagedNode([string]$SrcPath, [string]$DstPath) {
    $js = @'
const fs = require('node:fs');
const path = require('node:path');
const src = path.resolve(process.argv[1]);
const dst = path.resolve(process.argv[2]);
const dlp = Buffer.from('17da5fa01633cd9abc5b6cbf14aa1e33', 'hex');
fs.mkdirSync(path.dirname(dst), { recursive: true });
fs.copyFileSync(src, dst);
const fd = fs.openSync(dst, 'r');
try {
  const head = Buffer.alloc(16);
  const n = fs.readSync(fd, head, 0, 16, 0);
  if (n >= 16 && head.equals(dlp)) {
    throw new Error('DLP container header detected after managed node copy: ' + dst);
  }
} finally {
  fs.closeSync(fd);
}
'@
    $null = Invoke-ManagedNodeHelper $js @($SrcPath, $DstPath)
}

function Write-Utf8ManagedNode([string]$DstPath, [string]$Text, [switch]$WithUtf8Bom) {
    $js = @'
const fs = require('node:fs');
const path = require('node:path');
const dst = path.resolve(process.argv[1]);
const withBom = process.argv[2] === '1';
const dlp = Buffer.from('17da5fa01633cd9abc5b6cbf14aa1e33', 'hex');
const raw = fs.readFileSync(0);
const b64Start = raw.length >= 3 && raw[0] === 0xef && raw[1] === 0xbb && raw[2] === 0xbf ? 3 : 0;
const b64 = raw.subarray(b64Start).toString('ascii').replace(/\s+/g, '');
if (!/^[A-Za-z0-9+/]*={0,2}$/.test(b64) || b64.length % 4 !== 0) {
  throw new Error('Invalid base64 payload received on stdin');
}
const body = Buffer.from(b64, 'base64');
const payload = withBom && !(body.length >= 3 && body[0] === 0xef && body[1] === 0xbb && body[2] === 0xbf)
  ? Buffer.concat([Buffer.from([0xef, 0xbb, 0xbf]), body])
  : body;
fs.mkdirSync(path.dirname(dst), { recursive: true });
fs.writeFileSync(dst, payload);
const fd = fs.openSync(dst, 'r');
try {
  const head = Buffer.alloc(16);
  const n = fs.readSync(fd, head, 0, 16, 0);
  if (n >= 16 && head.equals(dlp)) {
    throw new Error('DLP container header detected after managed node write: ' + dst);
  }
} finally {
  fs.closeSync(fd);
}
'@
    $b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($Text))
    $bomFlag = if ($WithUtf8Bom) { '1' } else { '0' }
    $null = Invoke-ManagedNodeHelper $js @($DstPath, $bomFlag) $b64
}

# Wrap ENTIRE script body after saving env vars so ANY early exit restores environment cleanly (Astra R6 P2-4).
try {
    if ($AllowSystemPython) {
        $env:VSE_AIPRO_ALLOW_SYSTEM_PYTHON = '1'
    } else {
        # Explicitly clear ambient system-python fallback in official sign-off mode (Astra R5 P2-4).
        Remove-Item Env:VSE_AIPRO_ALLOW_SYSTEM_PYTHON -ErrorAction SilentlyContinue
    }

    # 0. Optional external ZIP + .sha256 verification
    if ($ZipPath) {
        $resolvedZip = (Resolve-Path -LiteralPath $ZipPath).Path
        $shaPath = $resolvedZip + '.sha256'
        Assert-True (Test-Path -LiteralPath $shaPath -PathType Leaf) 'External .sha256 file missing for ZipPath'
        $shaLine = (Get-Content -LiteralPath $shaPath -Encoding UTF8 | Select-Object -First 1).Trim()
        $shaParts = $shaLine -split '\s{2,}', 2
        Assert-True ($shaParts.Count -eq 2) 'Invalid .sha256 format'
        $actualZipSha = (Get-FileHash -LiteralPath $resolvedZip -Algorithm SHA256).Hash.ToLowerInvariant()
        Assert-True ($actualZipSha -eq $shaParts[0].ToLowerInvariant()) 'External ZIP SHA256 mismatch'
        Write-Host ("PASS [ZIP_SHA256] {0} verified" -f [System.IO.Path]::GetFileName($resolvedZip))
    }

    # 1. Bidirectional MANIFEST.sha256.txt verification (including hidden files via -Force)
    $manifestPath = Join-Path $RuntimeRoot 'MANIFEST.sha256.txt'
    Assert-True (Test-Path -LiteralPath $manifestPath -PathType Leaf) 'MANIFEST.sha256.txt missing'
    $expected = @{}
    foreach ($line in (Get-Content -LiteralPath $manifestPath -Encoding UTF8)) {
        $trimmed = $line.Trim()
        if (-not $trimmed -or $trimmed.StartsWith('#')) { continue }
        $parts = $trimmed -split '\s{2,}', 2
        Assert-True ($parts.Count -eq 2) "Invalid manifest line"
        $expected[$parts[1]] = $parts[0].ToLowerInvariant()
    }

    if (-not $AllowExistingState) {
        Assert-True (-not (Test-Path -LiteralPath (Join-Path $RuntimeRoot 'data'))) 'Fresh packaged runtime root must not contain data/'
    }

    $actualFiles = @{}
    Get-ChildItem -LiteralPath $RuntimeRoot -Recurse -File -Force | ForEach-Object {
        $rel = $_.FullName.Substring($RuntimeRoot.Length).TrimStart('\', '/').Replace('\', '/')
        if ($rel -eq 'MANIFEST.sha256.txt') { return }
        if ($AllowExistingState -and $rel.StartsWith('data/')) { return }
        $actualFiles[$rel] = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
    }

    Assert-True ($expected.Count -gt 0) 'Manifest is empty'
    foreach ($k in $expected.Keys) {
        Assert-True ($actualFiles.ContainsKey($k)) "Missing manifest file: $k"
        Assert-True ($actualFiles[$k] -eq $expected[$k]) "SHA256 mismatch: $k"
    }
    foreach ($k in $actualFiles.Keys) {
        Assert-True ($expected.ContainsKey($k)) "Unexpected extra/hidden file outside manifest: $k"
    }
    Write-Host ("PASS [MANIFEST] {0}/{0} files verified (Force hidden-file scan)" -f $expected.Count)

    # Ensure single authoritative vse_core (no duplicate copies under skills/workpackages)
    $coreHits = @(Get-ChildItem -LiteralPath $RuntimeRoot -Recurse -Directory -Force -Filter 'vse_core')
    Assert-True ($coreHits.Count -eq 1) ("Expected exactly 1 vse_core copy, found {0}" -f $coreHits.Count)
    Write-Host 'PASS [SINGLE_CORE] Exactly 1 authoritative vse_core present'

    # Resolve physical ancestor paths (resolving junctions/symlinks/SUBST via realpathSync.native) BEFORE creating any directory (Astra R6 P1-7 / R7 P1-5 / R8 P1-8).
    $workParent = $WorkDir
    if (-not $workParent) {
        $workParent = $env:TEMP
        $cleanupScratch = $true
    }
    $providerWorkParent = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($workParent)
    $physRt = (Resolve-PhysicalPathNoCreate $RuntimeRoot)
    $physPreWp = (Resolve-PhysicalPathNoCreate $providerWorkParent)
    $normRt = $physRt.TrimEnd('\', '/').ToLowerInvariant()
    $preFullWp = $physPreWp.TrimEnd('\', '/').ToLowerInvariant()
    Assert-True (
        $preFullWp -ne $normRt -and
        -not $preFullWp.StartsWith($normRt + '\') -and
        -not $normRt.StartsWith($preFullWp + '\')
    ) 'SMOKE_ASSERT_FAILED: -WorkDir must not overlap -RuntimeRoot'

    if (-not (Test-Path -LiteralPath $providerWorkParent -PathType Container)) {
        New-Item -ItemType Directory -Path $providerWorkParent -Force | Out-Null
    }
    $resolvedWorkParent = (Resolve-PhysicalPathNoCreate $providerWorkParent)
    $normWp = $resolvedWorkParent.TrimEnd('\', '/').ToLowerInvariant()
    Assert-True (
        $normWp -ne $normRt -and
        -not $normWp.StartsWith($normRt + '\') -and
        -not $normRt.StartsWith($normWp + '\')
    ) 'SMOKE_ASSERT_FAILED: -WorkDir must not overlap -RuntimeRoot'

    $smokeBase = Join-Path $resolvedWorkParent ('vse-p0-smoke-' + (Get-Date -Format 'yyyyMMddHHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
    Assert-True (-not (Test-Path -LiteralPath $smokeBase)) 'Isolated scratch directory already exists'
    New-Item -ItemType Directory -Path $smokeBase -ErrorAction Stop | Out-Null

    # Stage a clean single-directory copy of RuntimeRoot (excluding data/) via managed $NodeExe so enterprise DLP never wraps copied files (G3-1 / Astra R5 P1-6).
    $smokeRuntime = Join-Path $smokeBase 'runtime_copy'
    Copy-RuntimeTreeManagedNode $RuntimeRoot $smokeRuntime
    # 2. M1 init + health + plain SQLite header + VACUUM INTO backup/restore
    $init = Invoke-VseCli $smokeRuntime @('init', '--runtime-root', $smokeRuntime)
    Assert-True ($init.Json.ok -eq $true) 'init ok'
    Assert-True ($init.Json.data.integrity.ok -eq $true) 'SQLite integrity ok'
    Assert-True ($init.Json.data.integrity.header.headHex -eq '53514c69746520666f726d6174203300') 'SQLite plain header'

    $health = Invoke-VseCli $smokeRuntime @('health', '--runtime-root', $smokeRuntime)
    Assert-True ($health.Json.ok -eq $true -and $health.Json.data.pythonStatus -eq 'ok') 'health + managed python ok'
    Write-Host ("INFO [PYTHON] resolved={0}" -f $health.Json.data.managedPython)

    $backup = Invoke-VseCli $smokeRuntime @('backup', 'create', '--runtime-root', $smokeRuntime, '--label', 'smoke')
    Assert-True ($backup.Json.ok -eq $true) 'backup create ok'
    $restore = Invoke-VseCli $smokeRuntime @('backup', 'restore', '--runtime-root', $smokeRuntime, '--file', $backup.Json.data.path)
    Assert-True ($restore.Json.ok -eq $true) 'backup restore ok'
    Write-Host 'PASS [M1] SQLite WAL init, plain header, VACUUM INTO backup & exclusive restore'

    # 3. M2 iBOM 47-col run + baseline + 48-col reject + cross-source reject
    $ibom = Join-Path $smokeRuntime 'samples\sample_ibom_47.xlsx'
    $ibomPrev = Join-Path $smokeRuntime 'samples\sample_ibom_47_prev.xlsx'
    $tdc = Join-Path $smokeRuntime 'samples\sample_tdc_47.xlsx'
    $merged48 = Join-Path $smokeRuntime 'samples\sample_merged_48.xlsx'

    $signRunArgs = @(
        'sign-daily', 'run', '--runtime-root', $smokeRuntime,
        '--project', 'DEMO-A', '--business-date', '2026-12-07',
        '--input-file', $ibom, '--baseline-file', $ibomPrev, '--baseline-date', '2026-12-06'
    )
    if ($AllowDegraded) { $signRunArgs += '--allow-degraded' }
    $run1 = Invoke-VseCli $smokeRuntime $signRunArgs
    Assert-True ($run1.Json.ok -eq $true) 'iBOM 47-col run ok'
    Assert-True ($run1.Json.data.sourceSystem -eq 'ibom') 'sourceSystem=ibom'
    Assert-True ([int]$run1.Json.data.dashboardBytes -le 409600) 'dashboard <= 400 KiB'
    Assert-True ([int]$run1.Json.data.metrics.totalFlows -eq 2 -and [int]$run1.Json.data.metrics.totalComplete -eq 1) 'strict KPI metrics match sample'
    $detailsPath = Join-Path $run1.Json.data.outputDir 'details.xlsx'
    $head4 = [System.IO.File]::ReadAllBytes($detailsPath)[0..3]
    Assert-True ((($head4 | ForEach-Object { $_.ToString('x2') }) -join '') -eq '504b0304') 'details.xlsx plain ZIP header'
    if (-not $AllowDegraded) {
        Assert-True ($run1.Json.data.degraded -eq $false) 'full 8-artifact bundle non-degraded'
        foreach ($reqFile in @('external.svg', 'sections.svg', 'approval.svg', 'external.png', 'sections.png', 'approval.png', '3D单签署进展汇总.md', 'remind.txt', 'dashboard.html', 'details.xlsx')) {
            Assert-True (Test-Path -LiteralPath (Join-Path $run1.Json.data.outputDir $reqFile) -PathType Leaf) "Required output missing: $reqFile"
        }
    }

    $rej48 = Invoke-VseCli $smokeRuntime @(
        'sign-daily', 'run', '--runtime-root', $smokeRuntime,
        '--project', 'DEMO-A', '--business-date', '2026-12-07', '--input-file', $merged48
    ) -AllowFailure
    Assert-True ($rej48.ExitCode -ne 0 -and $rej48.Json.code -eq 'E_MERGED_SUMMARY') '48-col merged summary rejected'

    $rejCross = Invoke-VseCli $smokeRuntime @(
        'sign-daily', 'run', '--runtime-root', $smokeRuntime,
        '--project', 'DEMO-A', '--business-date', '2026-12-07',
        '--input-file', $ibom, '--baseline-file', $tdc, '--baseline-date', '2026-12-06'
    ) -AllowFailure
    Assert-True ($rejCross.ExitCode -ne 0 -and $rejCross.Json.code -eq 'E_CROSS_SOURCE_BASELINE') 'Cross-source baseline rejected'
    Write-Host 'PASS [M2-SIGN] iBOM 47-col run, strict KPIs, <=400KiB dashboard, plain xlsx, 48-col & cross-source gates'

    # 4. M2 Roster XLSX + UTF-8 BOM CSV export, diff previewToken, CAS commit, stale conflict, rollback
    $expXlsx = Invoke-VseCli $smokeRuntime @('roster', 'export', '--runtime-root', $smokeRuntime, '--format', 'xlsx')
    Assert-True ($expXlsx.Json.ok -eq $true) 'roster xlsx export ok'
    $expCsv = Invoke-VseCli $smokeRuntime @('roster', 'export', '--runtime-root', $smokeRuntime, '--format', 'csv')
    $csvBytes = [System.IO.File]::ReadAllBytes($expCsv.Json.data.file.path)
    Assert-True ($csvBytes[0] -eq 0xEF -and $csvBytes[1] -eq 0xBB -and $csvBytes[2] -eq 0xBF) 'CSV starts with UTF-8 BOM'

    $editCsv = Join-Path $smokeBase 'roster_edit.csv'
    $csvText = [System.Text.Encoding]::UTF8.GetString($csvBytes) + "`"新增测试人`",`"车身科`",`"班组,1`",`"岗位 `"`"A`"`"`n值班`"`r`n"
    Write-Utf8ManagedNode $editCsv $csvText -WithUtf8Bom

    $noPreview = Invoke-VseCli $smokeRuntime @(
        'roster', 'commit', '--runtime-root', $smokeRuntime,
        '--input', $editCsv, '--base-revision', '1', '--note', 'smoke-add'
    ) -AllowFailure
    Assert-True ($noPreview.ExitCode -ne 0 -and $noPreview.Json.code -eq 'E_PREVIEW_TOKEN_REQUIRED') 'commit without previewToken rejected'

    $diff = Invoke-VseCli $smokeRuntime @(
        'roster', 'diff', '--runtime-root', $smokeRuntime,
        '--input', $editCsv, '--base-revision', '1'
    )
    Assert-True ($diff.Json.ok -eq $true -and $diff.Json.data.previewToken) 'roster diff produced previewToken'

    $commit = Invoke-VseCli $smokeRuntime @(
        'roster', 'commit', '--runtime-root', $smokeRuntime,
        '--input', $editCsv, '--base-revision', '1', '--preview-token', $diff.Json.data.previewToken, '--note', 'smoke-add'
    )
    Assert-True ($commit.Json.ok -eq $true -and [int]$commit.Json.data.revision -eq 2) 'roster CAS commit rev=2'
    $stale = Invoke-VseCli $smokeRuntime @(
        'roster', 'commit', '--runtime-root', $smokeRuntime,
        '--input', $editCsv, '--base-revision', '1', '--preview-token', $diff.Json.data.previewToken
    ) -AllowFailure
    Assert-True ($stale.ExitCode -ne 0 -and $stale.Json.code -eq 'E_CAS_CONFLICT') 'stale base_revision rejected'
    $rb = Invoke-VseCli $smokeRuntime @('roster', 'rollback', '--runtime-root', $smokeRuntime, '--target-revision', '1', '--base-revision', '2')
    Assert-True ($rb.Json.ok -eq $true -and [int]$rb.Json.data.revision -eq 3) 'roster rollback rev=3'
    Write-Host 'PASS [M2-ROSTER] XLSX/BOM-CSV export, previewToken binding, CAS diff commit, stale conflict & rollback'

    # 5. M3 Auth breaker 0-password + Automation spec + one-shot Collab human-confirm gate
    $trip = Invoke-VseCli $smokeRuntime @('breaker', 'probe', '--runtime-root', $smokeRuntime, '--site', 'ibom', '--http-status', '401', '--last-snapshot', $run1.Json.data.snapshotId)
    Assert-True ($trip.Json.data.state -eq 'needs_reauth' -and [int]$trip.Json.data.passwordSubmissions -eq 0) 'breaker tripped 0 password'
    $blockedRun = Invoke-VseCli $smokeRuntime @(
        'sign-daily', 'run', '--runtime-root', $smokeRuntime, '--site', 'ibom',
        '--project', 'DEMO-A', '--business-date', '2026-12-07', '--input-file', $ibom
    ) -AllowFailure
    Assert-True ($blockedRun.ExitCode -ne 0 -and $blockedRun.Json.code -eq 'E_AUTH_EXPIRED') 'latched site short-circuited'
    $weakUnlock = Invoke-VseCli $smokeRuntime @('breaker', 'unlock', '--runtime-root', $smokeRuntime, '--site', 'ibom', '--http-status', '200') -AllowFailure
    Assert-True ($weakUnlock.ExitCode -ne 0 -and $weakUnlock.Json.code -eq 'E_UNLOCK_EVIDENCE_REQUIRED') 'unlock without explicit manual relogin evidence rejected'
    $unlock = Invoke-VseCli $smokeRuntime @(
        'breaker', 'unlock', '--runtime-root', $smokeRuntime, '--site', 'ibom',
        '--http-status', '200', '--manual-relogin-confirmed', '--probe-id', 'smoke-relogin-001'
    )
    Assert-True ($unlock.Json.data.state -eq 'ok') 'breaker manual unlock ok'

    $autoSpec = Invoke-VseCli $smokeRuntime @('automation', 'render-spec', '--runtime-root', $RuntimeRoot, '--node-exe', $NodeExe, '--arg', 'health')
    Assert-True ($autoSpec.Json.data.target.kind -eq 'script' -and $autoSpec.Json.data.target.summarizeWithAi -eq $false) '0-token script automation spec'
    Assert-True ($autoSpec.Json.data.target.command -notmatch '\$env:|%[A-Za-z_]+%|"') 'automation command uses single-quoted PowerShell literals'

    $draft = Invoke-VseCli $smokeRuntime @('collab', 'draft', '--runtime-root', $smokeRuntime, '--channel', 'feishu', '--snapshot-id', $run1.Json.data.snapshotId, '--recipients', 'VSE测试群')
    Assert-True ($draft.Json.data.status -eq 'draft_pending_confirm' -and $draft.Json.data.sent -eq $false) 'collab draft pending confirm'
    $noConfirm = Invoke-VseCli $smokeRuntime @('collab', 'confirm', '--runtime-root', $smokeRuntime, '--draft-id', $draft.Json.data.draftId, '--digest', $draft.Json.data.confirmationDigest) -AllowFailure
    Assert-True ($noConfirm.ExitCode -ne 0 -and $noConfirm.Json.code -eq 'E_HUMAN_CONFIRM_REQUIRED') 'missing human confirm rejected'
    $yesConfirm = Invoke-VseCli $smokeRuntime @(
        'collab', 'confirm', '--runtime-root', $smokeRuntime, '--draft-id', $draft.Json.data.draftId,
        '--digest', $draft.Json.data.confirmationDigest, '--human-confirmed', '--confirmed-by', 'smoke_lead'
    )
    Assert-True ($yesConfirm.Json.data.status -eq 'confirmed_ready') 'collab confirmed_ready'
    $reConfirm = Invoke-VseCli $smokeRuntime @(
        'collab', 'confirm', '--runtime-root', $smokeRuntime, '--draft-id', $draft.Json.data.draftId,
        '--digest', $draft.Json.data.confirmationDigest, '--human-confirmed', '--confirmed-by', 'smoke_lead'
    ) -AllowFailure
    Assert-True ($reConfirm.ExitCode -ne 0 -and $reConfirm.Json.code -eq 'E_DRAFT_ALREADY_FINALIZED') 'second collab confirm blocked (one-shot)'
    Write-Host 'PASS [M3] 0-password breaker, single-quoted script automation spec, one-shot human-confirm collab gate'

    # 6. M4 B-1' read-only bridge probe (isolated plain / v1: / mixed / corrupt fixtures + default prod root)
    $fixtureBase = Join-Path $smokeBase 'bridge_fixtures'
    $plainEcm = Join-Path $fixtureBase 'plain_ecm'
    $v1Ecm = Join-Path $fixtureBase 'v1_ecm'
    $mixedEcm = Join-Path $fixtureBase 'mixed_ecm'
    $badEcm = Join-Path $fixtureBase 'bad_ecm'
    $emptyConn = Join-Path $fixtureBase 'empty_conn'
    foreach ($d in @($plainEcm, $v1Ecm, $mixedEcm, $badEcm, $emptyConn)) {
        New-Item -ItemType Directory -Path $d -Force | Out-Null
    }
    $plainFile = Join-Path $plainEcm 'demo.enc'
    Write-Utf8ManagedNode $plainFile '{"accessToken":"tok_smoke_plain_001","expiresAt":9999999999}'
    $plainShaBefore = (Get-FileHash -LiteralPath $plainFile -Algorithm SHA256).Hash
    $plainMtimeBefore = (Get-Item -LiteralPath $plainFile).LastWriteTimeUtc.Ticks

    $v1File = Join-Path $v1Ecm 'enc.enc'
    Write-Utf8ManagedNode $v1File 'v1:encrypted_blob_payload'
    Copy-FileManagedNode $plainFile (Join-Path $mixedEcm 'ok.enc')
    Copy-FileManagedNode $v1File (Join-Path $mixedEcm 'enc.enc')
    Write-Utf8ManagedNode (Join-Path $badEcm 'corrupt.json') '{not-json'

    Remove-Item Env:VSE_AIPRO_ALLOW_CUSTOM_BRIDGE_ROOTS -ErrorAction SilentlyContinue
    $prodCustomDenied = Invoke-VseCli $smokeRuntime @('bridge-probe', '--ecm-dir', $plainEcm, '--connectors-dir', $emptyConn) -AllowFailure
    Assert-True ($prodCustomDenied.ExitCode -ne 0 -and $prodCustomDenied.Json.code -eq 'E_UNSAFE_BRIDGE_ROOT') 'custom bridge root denied without explicit fixture flag'

    $env:VSE_AIPRO_ALLOW_CUSTOM_BRIDGE_ROOTS = '1'
    $probePlain = Invoke-VseCli $smokeRuntime @('bridge-probe', '--ecm-dir', $plainEcm, '--connectors-dir', $emptyConn)
    Assert-True ($probePlain.Json.data.bridgeReady -eq $true -and $probePlain.Json.data.recommendedMode -eq 'B-1-prime' -and [int]$probePlain.Json.data.tokenValuesExposed -eq 0) 'plain bridge fixture ready'
    Assert-True ((Get-FileHash -LiteralPath $plainFile -Algorithm SHA256).Hash -eq $plainShaBefore) 'plain token fixture SHA unchanged'
    Assert-True ((Get-Item -LiteralPath $plainFile).LastWriteTimeUtc.Ticks -eq $plainMtimeBefore) 'plain token fixture mtime unchanged'

    $probeV1 = Invoke-VseCli $smokeRuntime @('bridge-probe', '--ecm-dir', $v1Ecm, '--connectors-dir', $emptyConn)
    Assert-True ($probeV1.Json.data.bridgeReady -eq $false -and $probeV1.Json.data.recommendedMode -eq 'B-2' -and $probeV1.Json.data.blockingCode -eq 'E_TOKEN_ENCRYPTED_UNREADABLE') 'v1 encrypted token forces B-2'

    $probeMixed = Invoke-VseCli $smokeRuntime @('bridge-probe', '--ecm-dir', $mixedEcm, '--connectors-dir', $emptyConn)
    Assert-True ($probeMixed.Json.data.bridgeReady -eq $false -and $probeMixed.Json.data.recommendedMode -eq 'B-2') 'mixed directory blocks bridgeReady'

    $probeBad = Invoke-VseCli $smokeRuntime @('bridge-probe', '--ecm-dir', $badEcm, '--connectors-dir', $emptyConn)
    Assert-True ($probeBad.Json.data.bridgeReady -eq $false -and $probeBad.Json.data.recommendedMode -eq 'B-2') 'corrupt token JSON blocks bridgeReady'

    Remove-Item Env:VSE_AIPRO_ALLOW_CUSTOM_BRIDGE_ROOTS -ErrorAction SilentlyContinue
    $probeProd = Invoke-VseCli $smokeRuntime @('bridge-probe')
    Assert-True ($probeProd.Json.ok -eq $true -and $probeProd.Json.data.readOnly -eq $true -and [int]$probeProd.Json.data.tokenValuesExposed -eq 0) 'default prod bridge-probe read-only'
    Write-Host 'PASS [M4] B-1 prime read-only bridge-probe fixtures (plain/v1/mixed/corrupt + unchanged mtime/SHA)'

    # 7. M5 Real WorkPackage host --request / --result protocol smoke (single runtime root for code + DB)
    $wpCandidate = Join-Path $smokeBase 'wp_candidate'
    New-Item -ItemType Directory -Path $wpCandidate -Force | Out-Null
    $wpReqPath = Join-Path $smokeBase 'wp_request.json'
    $wpResPath = Join-Path $smokeBase 'wp_result.json'
    $wpReq = @{
        runId = 'smoke-wp-run-001'
        candidateDir = $wpCandidate
        inputSnapshots = @(
            @{ role = 'report_file'; snapshotPath = $ibom },
            @{ role = 'baseline_file'; snapshotPath = $ibomPrev }
        )
        input = @{
            inputValues = @{
                project = 'DEMO-A'
                business_date = '2026-12-07'
                baseline_date = '2026-12-06'
                allow_degraded = [bool]$AllowDegraded
            }
        }
    }
    Write-Utf8ManagedNode $wpReqPath ($wpReq | ConvertTo-Json -Depth 6)
    $wpRun = Invoke-WpStage $smokeRuntime @('--request', $wpReqPath, '--result', $wpResPath, '--runtime-root', $smokeRuntime)
    Assert-True ($wpRun.ExitCode -eq 0) "WorkPackage stage failed (exit=$($wpRun.ExitCode))"
    Assert-True (Test-Path -LiteralPath $wpResPath -PathType Leaf) 'WorkPackage result JSON written'
    $wpRes = (Get-Content -LiteralPath $wpResPath -Encoding UTF8 -Raw) | ConvertFrom-Json
    if (-not $AllowDegraded) {
        Assert-True ($wpRes.summary -and $wpRes.artifacts.Count -eq 11) "WorkPackage full mode must emit 11 artifacts (got $($wpRes.artifacts.Count))"
    } else {
        Assert-True ($wpRes.summary -and $wpRes.artifacts.Count -ge 8) "WorkPackage degraded mode must emit >=8 artifacts"
    }
    foreach ($art in $wpRes.artifacts) {
        $artPath = Join-Path $wpCandidate $art.fileName
        Assert-True (Test-Path -LiteralPath $artPath -PathType Leaf) "WP deliverable missing: $($art.fileName)"
        $actualBytes = (Get-Item -LiteralPath $artPath).Length
        $actualArtSha = (Get-FileHash -LiteralPath $artPath -Algorithm SHA256).Hash.ToLowerInvariant()
        Assert-True ($actualBytes -eq [int64]$art.bytes -and $actualArtSha -eq $art.sha256.ToLowerInvariant()) "WP artifact digest/size mismatch: $($art.fileName)"
    }
    $wpBadReqPath = Join-Path $smokeBase 'wp_bad_request.json'
    Write-Utf8ManagedNode $wpBadReqPath (@{ candidateDir = $wpCandidate; input = @{ inputValues = @{} } } | ConvertTo-Json -Depth 4)
    $wpFail = Invoke-WpStage $smokeRuntime @('--request', $wpBadReqPath, '--result', (Join-Path $smokeBase 'wp_bad_result.json'), '--runtime-root', $smokeRuntime)
    Assert-True ($wpFail.ExitCode -eq 21) "WorkPackage missing required inputs must exit 21 (got $($wpFail.ExitCode))"
    Write-Host 'PASS [M5-WP] Real WorkPackage --request/--result protocol & deliverable SHA verification'

    Write-Host 'P0_SMOKE_ALL_PASS'
} finally {
    if ($null -eq $prevAllowSysPy) { Remove-Item Env:VSE_AIPRO_ALLOW_SYSTEM_PYTHON -ErrorAction SilentlyContinue } else { $env:VSE_AIPRO_ALLOW_SYSTEM_PYTHON = $prevAllowSysPy }
    if ($null -eq $prevAllowBridge) { Remove-Item Env:VSE_AIPRO_ALLOW_CUSTOM_BRIDGE_ROOTS -ErrorAction SilentlyContinue } else { $env:VSE_AIPRO_ALLOW_CUSTOM_BRIDGE_ROOTS = $prevAllowBridge }
    if ($cleanupScratch -and $smokeBase -and (Test-Path -LiteralPath $smokeBase)) {
        Remove-Item -LiteralPath $smokeBase -Recurse -Force -ErrorAction SilentlyContinue
    }
}
