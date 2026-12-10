# Existing Windows startup task action candidate. No task registration or credential changes.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)]
    [ValidatePattern('^[A-Za-z0-9_.-]{1,128}$')]
    [string]$Distribution,
    [switch]$AuditOnly
)
$ErrorActionPreference = 'Stop'
$wsl = Join-Path $env:SystemRoot 'System32\wsl.exe'
if (-not (Test-Path -LiteralPath $wsl -PathType Leaf)) { throw 'WSL_EXECUTABLE_MISSING' }
$registry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss'
$matches = @(Get-ChildItem -LiteralPath $registry -ErrorAction Stop | ForEach-Object {
    Get-ItemProperty -LiteralPath $_.PSPath -ErrorAction Stop
} | Where-Object { $_.DistributionName -ceq $Distribution })
if ($matches.Count -ne 1) { throw 'DISTRIBUTION_NOT_REGISTERED_TO_TASK_ACCOUNT' }
if ($AuditOnly) {
    Write-Output 'GSERVER_KEEPALIVE_PREFLIGHT=PASS;WSL_STARTED=NO'
    exit 0
}
# The existing scheduled task must use the registered distribution owner's account,
# an enabled boot trigger, IgnoreNew, no execution limit, and its established credentials.
# A foreground native WSL process keeps the instance alive; systemd alone does not.
# Task Scheduler cancellation stops this action; never terminate/shutdown another WSL session.

# Run from a Windows-native, owner-controlled local directory, never a WSL share.
$observer = Join-Path $PSScriptRoot 'windows_f01_boot_readonly.ps1'
if (-not (Test-Path -LiteralPath $observer -PathType Leaf)) { throw 'WINDOWS_OBSERVER_MISSING' }
$evidenceDir = Join-Path $PSScriptRoot 'evidence'
$evidence = $null
try {
    if (-not (Test-Path -LiteralPath $evidenceDir)) { New-Item -ItemType Directory -Path $evidenceDir -ErrorAction Stop | Out-Null }
    if ((Get-Item -LiteralPath $evidenceDir).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'UNSAFE_EVIDENCE_DIRECTORY' }
    $evidence = Join-Path $evidenceDir ('boot-attempt-' + [Guid]::NewGuid().ToString('N') + '.jsonl')
    $stream = [IO.File]::Open($evidence,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::Read)
    $stream.Dispose()
} catch {
    $evidence = $null
    Write-Warning 'BOOT_EVIDENCE_UNAVAILABLE'
}
function Save-Observation([string]$Phase) {
    try {
        $record = & $observer -ObserveOnly -Distribution $Distribution | ConvertFrom-Json
        $record | Add-Member -NotePropertyName phase -NotePropertyValue $Phase
        if ($null -ne $evidence) {
            [IO.File]::AppendAllText($evidence,($record | ConvertTo-Json -Depth 6 -Compress)+[Environment]::NewLine,(New-Object Text.UTF8Encoding($false)))
        }
        return $record
    } catch { Write-Warning 'BOOT_OBSERVATION_FAILED'; return $null }
}
$initial = Save-Observation 'before_launch'
$monitor = $true
$until = [DateTime]::UtcNow.AddMinutes(5)
$delay = 15
while ($true) {
    $started = [DateTime]::UtcNow
    $client = $null
    try {
        # Foreground sleep remains the only WSL keepalive; the native Windows
        # process handle lets us observe the boot without another Linux command.
        $psi = New-Object Diagnostics.ProcessStartInfo
        $psi.FileName = $wsl
        $psi.Arguments = '--distribution ' + $Distribution + ' --exec /bin/sleep infinity'
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $client = [Diagnostics.Process]::Start($psi)
        while (-not $client.WaitForExit(5000)) {
            if ($monitor) {
                $sample = Save-Observation 'after_launch'
                if (($null -ne $sample -and $sample.wsl_running -eq $true -and $sample.health_ok -eq $true) -or [DateTime]::UtcNow -ge $until) {
                    $monitor = $false
                }
            }
        }
        $code = $client.ExitCode
    } catch { $code = -1 }
    finally {
        if ($null -ne $client) { $client.Dispose() }
    }
    $elapsed = ([DateTime]::UtcNow - $started).TotalSeconds
    Write-Output ('GSERVER_WSL_KEEPALIVE_EXIT=' + $code + ';ELAPSED_SECONDS=' + [int]$elapsed)
    if ($elapsed -ge 120) { $delay = 15 }
    Start-Sleep -Seconds $delay
    $delay = [Math]::Min(120, $delay * 2)
}
