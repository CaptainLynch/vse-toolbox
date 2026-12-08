# Phase 0 IDC AI Pro spike runner, Windows PowerShell 5.1.
[CmdletBinding()]
param(
    [string]$NodeExe,
    [string]$PythonExe,
    [switch]$AllowSystemNode,
    [switch]$SyntheticOnly,
    [string[]]$Only = @('S1','S2','S3','S4','S5','S6'),
    [string]$OutputDir,
    [string]$IbomSampleXlsx,
    [switch]$LiveAuditMode
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2
$Utf8 = New-Object System.Text.UTF8Encoding($false)
[Console]::OutputEncoding = $Utf8
if ($SyntheticOnly -and $LiveAuditMode) { throw 'SyntheticOnly and LiveAuditMode are mutually exclusive.' }

function Resolve-Executable([string]$LiteralPath) {
    if ($LiteralPath -and (Test-Path -LiteralPath $LiteralPath -PathType Leaf)) {
        return (Get-Item -LiteralPath $LiteralPath).FullName
    }
}

function Get-LocalPath([string]$Value) {
    if ($Value -match '^[\\/]{2}|^[A-Za-z]:[^\\/]|(?:^|[\\/])\.{1,2}(?:[\\/]|$)|["\x00-\x1f]') {
        throw 'E_UNSAFE_PATH'
    }
    if (-not [IO.Path]::IsPathRooted($Value)) { $Value = Join-Path (Get-Location).ProviderPath $Value }
    if ($Value -notmatch '^[A-Za-z]:[\\/]') { throw 'E_UNSAFE_PATH' }
    foreach ($segment in ($Value.Substring(3) -split '[\\/]')) {
        if ($segment) { Assert-PathSegment $segment }
    }
    return [IO.Path]::GetFullPath($Value)
}

function Assert-PathSegment([string]$Value) {
    if ($Value -match '[<>:"|?*\x00-\x1f]|[. ]$|~[0-9]+(?:\.|$)|^(CON|PRN|AUX|NUL|CLOCK\$|CONIN\$|CONOUT\$|COM[1-9]|LPT[1-9]) *(?:\.|$)' -or
        $Value.Length -gt 120) { throw 'E_UNSAFE_PATH' }
}

function Assert-PlainEntry([string]$LiteralPath, [bool]$Directory, [bool]$Create = $false) {
    try {
        $entry = Get-Item -LiteralPath $LiteralPath -Force -ErrorAction Stop
    } catch [System.Management.Automation.ItemNotFoundException] {
        if (-not $Create) { throw }
        # Directory creation is only attempted for a literal, previously checked
        # child whose parent has already passed this check.
        [void][IO.Directory]::CreateDirectory($LiteralPath)
        $entry = Get-Item -LiteralPath $LiteralPath -Force -ErrorAction Stop
    }
    if ($entry.PSProvider.Name -ne 'FileSystem' -or $entry.PSIsContainer -ne $Directory -or
        ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'E_UNSAFE_PATH' }
}

function Confirm-DirectoryChain([string]$FullPath, [bool]$Create = $false) {
    $drive = [IO.Path]::GetPathRoot($FullPath)
    $driveInfo = New-Object System.IO.DriveInfo($drive)
    if ($driveInfo.DriveType -notin @([IO.DriveType]::Fixed, [IO.DriveType]::Removable, [IO.DriveType]::Ram)) {
        throw 'E_UNSAFE_PATH'
    }
    Assert-PlainEntry $drive $true
    $cursor = $drive
    foreach ($segment in ($FullPath.Substring($drive.Length) -split '[\\/]')) {
        if (-not $segment) { continue }
        Assert-PathSegment $segment
        $cursor = Join-Path $cursor $segment
        Assert-PlainEntry $cursor $true $Create
    }
}

function Test-AtOrBelow([string]$Child, [string]$Parent) {
    $base = $Parent.TrimEnd('\')
    return $Child.TrimEnd('\').Equals($base, [StringComparison]::OrdinalIgnoreCase) -or
        $Child.StartsWith($base + '\', [StringComparison]::OrdinalIgnoreCase)
}

$spikeFiles = [ordered]@{
    S1 = 'spike_s1_sqlite_dlp.mjs'
    S2 = 'spike_s2_s3_s4_bridge.mjs'
    S3 = 'spike_s2_s3_s4_bridge.mjs'
    S4 = 'spike_s2_s3_s4_bridge.mjs'
    S5 = 'spike_s5_ui_and_table.mjs'
    S6 = 'spike_s6_scheduler.mjs'
}
$selected = @($Only -split ',' | ForEach-Object { $_.Trim().ToUpperInvariant() } | Select-Object -Unique)
if ($selected.Count -eq 0) { throw 'Only must contain at least one of S1-S6.' }
foreach ($id in $selected) {
    if (-not $spikeFiles.Contains($id)) { throw 'Only must contain S1-S6.' }
}

$knownNodes = @(
    'E:\IDC AI PRO\IDC AI PRO\resources\bin\node.exe'
    'D:\IDC AI PRO\resources\bin\node.exe'
    'C:\Program Files\IDC AI PRO\resources\bin\node.exe'
)
if ($NodeExe) {
    $NodeExe = Resolve-Executable $NodeExe
    if (-not $NodeExe) { throw 'The explicit NodeExe was not found.' }
} else {
    foreach ($candidate in (@($env:IDC_AI_MANAGED_NODE) + $knownNodes)) {
        $NodeExe = Resolve-Executable $candidate
        if ($NodeExe) { break }
    }
    if (-not $NodeExe -and $AllowSystemNode) {
        $nodeCommand = Get-Command node.exe -CommandType Application -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($nodeCommand) { $NodeExe = $nodeCommand.Source }
    }
}
if (-not $NodeExe) { throw 'Node 22 was not found. Supply NodeExe or explicitly allow system Node.' }

function Resolve-ManagedPython([string]$Explicit) {
    if ($Explicit) {
        $resolved = Resolve-Executable $Explicit
        if (-not $resolved) { throw 'The explicit PythonExe was not found.' }
        return $resolved
    }
    $configured = Resolve-Executable $env:IDC_AI_MANAGED_PYTHON
    if ($configured) { return $configured }
    if ($env:LOCALAPPDATA) {
        foreach ($component in @('python-core', 'python')) {
            $base = Join-Path $env:LOCALAPPDATA "idc_ai_pro\runtime\components\$component"
            $direct = Resolve-Executable (Join-Path $base 'python.exe')
            if ($direct) { return $direct }
            if (-not (Test-Path -LiteralPath $base -PathType Container)) { continue }
            foreach ($version in (Get-ChildItem -LiteralPath $base -Directory | Sort-Object Name -Descending)) {
                $candidate = Resolve-Executable (Join-Path $version.FullName 'python.exe')
                if ($candidate) { return $candidate }
            }
        }
    }
}

function Invoke-SpikeNode([string[]]$Arguments, [string]$InputBase64 = '') {
    # All caller-controlled arguments are Windows filenames, each wrapped once.
    # Windows filenames cannot contain a literal quote.
    $quoted = foreach ($argument in $Arguments) {
        if ($argument -match '["\r\n]|\\$') { throw 'E_SPIKE_ARGUMENT' }
        '"' + $argument + '"'
    }
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $NodeExe
    $info.Arguments = $quoted -join ' '
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.RedirectStandardInput = $true
    $info.StandardOutputEncoding = $Utf8
    foreach ($name in @('NODE_OPTIONS','NODE_PATH','NODE_V8_COVERAGE','NODE_COMPILE_CACHE')) {
        $info.EnvironmentVariables.Remove($name)
    }
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $info
    try {
        if (-not $process.Start()) { throw 'E_SPIKE_START' }
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.BaseStream.CopyToAsync([IO.Stream]::Null)
        if ($InputBase64) { $process.StandardInput.Write($InputBase64) }
        $process.StandardInput.Close()
        if (-not $process.WaitForExit(150000)) {
            $process.Kill()
            [void]$process.WaitForExit(5000)
            throw 'E_SPIKE_TIMEOUT'
        }
        if (-not $stdout.Wait(5000) -or -not $stderr.Wait(5000)) { throw 'E_SPIKE_TIMEOUT' }
        return [pscustomobject]@{ ExitCode = $process.ExitCode; Text = $stdout.Result }
    } finally {
        $process.Dispose()
    }
}

$version = Invoke-SpikeNode @('--version')
if ($version.ExitCode -ne 0 -or $version.Text.Trim() -notmatch '^v22\.\d+\.\d+$') {
    throw 'Phase 0 requires Node 22 with node:sqlite.'
}
$PythonExe = Resolve-ManagedPython $PythonExe

if (-not $OutputDir) { $OutputDir = Join-Path ([IO.Path]::GetTempPath()) 'vse-aipro-phase0' }
$outBase = Get-LocalPath $OutputDir
$protected = @(
    'E:\IDC AI PRO'
    'D:\IDC AI PRO'
    'C:\Program Files\IDC AI PRO'
    (Split-Path -Parent $NodeExe)
    (Join-Path (Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))) 'data')
)
if ($env:VSE_DATA_ROOT) { $protected += Get-LocalPath $env:VSE_DATA_ROOT }
foreach ($profileDir in @($env:USERPROFILE, $env:APPDATA, $env:LOCALAPPDATA, [IO.Path]::GetTempPath())) {
    if ($profileDir) { $protected += Join-Path $profileDir 'VSE-Toolbox' }
}
if ($env:USERPROFILE) { $protected += Join-Path $env:USERPROFILE '.idc-ai' }
foreach ($directory in $protected) {
    if ($directory -and (Test-AtOrBelow $outBase $directory)) { throw 'E_UNSAFE_PATH' }
}
if ($IbomSampleXlsx -and $selected -contains 'S2') {
    $IbomSampleXlsx = Get-LocalPath $IbomSampleXlsx
    if ([IO.Path]::GetExtension($IbomSampleXlsx) -ne '.xlsx') { throw 'IbomSampleXlsx must be an XLSX file.' }
    if (($IbomSampleXlsx -split '[\\/]') -contains '.idc-ai') { throw 'E_UNSAFE_PATH' }
    $sampleDir = Split-Path -Parent $IbomSampleXlsx
    if (Test-AtOrBelow $outBase $sampleDir) { throw 'OutputDir must be separate from the input directory.' }
    Confirm-DirectoryChain $sampleDir
    Assert-PlainEntry $IbomSampleXlsx $false
}
Confirm-DirectoryChain $outBase $true
$outRoot = Join-Path $outBase ('run-' + [Guid]::NewGuid().ToString('N'))
if (Test-Path -LiteralPath $outRoot) { throw 'E_UNSAFE_PATH' }
[void][IO.Directory]::CreateDirectory($outRoot)
Confirm-DirectoryChain $outRoot

$results = New-Object 'System.Collections.Generic.List[object]'
$counts = [ordered]@{ PASS = 0; FAIL = 0; SKIP = 0; MANUAL_PENDING = 0 }
function Add-Result([string]$Id, [string]$Status, $Evidence, [string]$Code = '') {
    if (-not $counts.Contains($Status)) { throw 'E_SPIKE_RESULT' }
    $counts[$Status]++
    $results.Add([ordered]@{ id = $Id; status = $Status; code = $Code; evidence = $Evidence })
    Write-Host ('{0} [{1}] {2}' -f $Status, $Id, $Code)
}

foreach ($entry in $spikeFiles.GetEnumerator()) {
    $id = $entry.Key
    $evidence = $null
    if ($id -notin $selected) {
        Add-Result $id 'SKIP' $null 'NOT_SELECTED'
        Add-Result "$id-field" 'SKIP' $null 'NOT_SELECTED'
    } else {
        $arguments = @('--no-warnings', (Join-Path $PSScriptRoot $entry.Value), '--work', $outRoot, '--spike', $id)
        if ($PythonExe -and $id -in @('S1','S2')) { $arguments += @('--python', $PythonExe) }
        if ($IbomSampleXlsx -and $id -eq 'S2') { $arguments += @('--ibom-sample', $IbomSampleXlsx) }
        if ($LiveAuditMode -and $id -eq 'S3') { $arguments += '--live-audit' }
        if (-not $SyntheticOnly -and $id -eq 'S6') { $arguments += '--query-schtasks' }
        try {
            Confirm-DirectoryChain $outRoot
            $raw = Invoke-SpikeNode $arguments
            if ($raw.Text.Length -gt 32768 -or $raw.Text -match 'SYNTH_(TOKEN|COOKIE)_[A-F0-9]+') {
                throw 'E_SPIKE_RESULT'
            }
            $spike = ConvertFrom-Json -InputObject $raw.Text
            if ($spike.id -ne $id) { throw 'E_SPIKE_RESULT' }
            if ($raw.ExitCode -eq 0 -and $spike.status -eq 'PASS') {
                $evidence = $spike.evidence
                Add-Result $id 'PASS' $evidence
            } elseif ($raw.ExitCode -eq 1 -and $spike.status -eq 'FAIL' -and $spike.code -cmatch '^E_[A-Z0-9_]{1,60}$') {
                Add-Result $id 'FAIL' $null $spike.code
            } else {
                throw 'E_SPIKE_RESULT'
            }
        } catch {
            Add-Result $id 'FAIL' $null 'E_SPIKE_RUNNER'
        }
        Add-Result "$id-field" 'MANUAL_PENDING' $null 'FIELD_SIGNOFF_REQUIRED'
    }
    switch ($id) {
        'S2' {
            $sample = if ($evidence) { $evidence.ibomSample } else { $null }
            if ($sample -and $sample.status -eq 'PASS') { Add-Result 'S2-ibom-header' 'PASS' $sample }
            else { Add-Result 'S2-ibom-header' 'SKIP' $null 'NO_SAMPLE_RESULT' }
        }
        'S3' {
            $audit = if ($evidence) { $evidence.audit } else { $null }
            if ($audit -and $audit.status -eq 'MANUAL_PENDING') {
                Add-Result 'S3-live-audit' 'MANUAL_PENDING' $audit
            } else { Add-Result 'S3-live-audit' 'SKIP' $null 'AUDIT_NOT_RUN' }
        }
        'S6' {
            $query = if ($evidence) { $evidence.schtasks } else { $null }
            if ($query -and $query.status -in @('PASS','MANUAL_PENDING')) {
                Add-Result 'S6-schtasks-query' $query.status $query
            } else { Add-Result 'S6-schtasks-query' 'SKIP' $null 'QUERY_NOT_RUN' }
        }
    }
}

$mode = if ($SyntheticOnly) { 'synthetic' } else { 'field-precheck' }
$report = [ordered]@{
    mode = $mode
    nodeVersion = $version.Text.Trim()
    timestampUtc = [DateTime]::UtcNow.ToString('o')
    counts = $counts
    results = $results.ToArray()
}
Confirm-DirectoryChain $outRoot
$json = ConvertTo-Json -InputObject $report -Depth 15
$payload = [Convert]::ToBase64String($Utf8.GetBytes($json))
$written = Invoke-SpikeNode @('--no-warnings', (Join-Path $PSScriptRoot 'common.mjs'), '--report', $outRoot) $payload
if ($written.ExitCode -ne 0) { throw 'E_SPIKE_REPORT' }
Write-Host ('PASS={0} FAIL={1} SKIP={2} MANUAL_PENDING={3}' -f $counts.PASS, $counts.FAIL, $counts.SKIP, $counts.MANUAL_PENDING)
Write-Host ('ReportDirectory: {0}' -f $outRoot)
if ($counts.FAIL) { exit 1 }
exit 0
