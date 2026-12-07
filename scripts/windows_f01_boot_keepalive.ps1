# Existing Windows startup task action candidate. No task registration or credential changes.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)]
    [ValidateLength(1, 128)]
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
$delay = 15
while ($true) {
    $started = [DateTime]::UtcNow
    try {
        & $wsl --distribution $Distribution --exec /bin/sleep infinity 2>&1 | Out-Null
        $code = $LASTEXITCODE
    } catch {
        $code = -1
    }
    $elapsed = ([DateTime]::UtcNow - $started).TotalSeconds
    Write-Output ('GSERVER_WSL_KEEPALIVE_EXIT=' + $code + ';ELAPSED_SECONDS=' + [int]$elapsed)
    if ($elapsed -ge 120) { $delay = 15 }
    Start-Sleep -Seconds $delay
    $delay = [Math]::Min(120, $delay * 2)
}
