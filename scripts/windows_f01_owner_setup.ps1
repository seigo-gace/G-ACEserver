# Owner-local, visible setup. No passwords are collected or reset.
# Invoke only from the registered Windows owner's desktop; normal UAC applies.
[CmdletBinding()]
param([switch]$Apply,[switch]$Elevated)
$ErrorActionPreference='Stop'
$m=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'setup-manifest.json') -Raw|ConvertFrom-Json
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
if ($identity.User.Value -cne $m.owner_sid) {throw 'ORIGINAL_WINDOWS_OWNER_REQUIRED'}
foreach ($p in $m.files.PSObject.Properties) {
    $target=Join-Path $PSScriptRoot $p.Name
    if ((Get-Item -LiteralPath $target).Attributes -band [IO.FileAttributes]::ReparsePoint -or
        (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -cne $p.Value) {throw 'SOURCE_HASH_MISMATCH'}
}
$admin=(New-Object Security.Principal.WindowsPrincipal($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$session=(Get-Process -Id $PID).SessionId
$desktop=@(Get-Process -Name explorer -ErrorAction SilentlyContinue|Where-Object {$_.SessionId -eq $session -and $session -ne 0})
if (-not $Apply) {
    'OWNER_LOCAL_SETUP_AUDIT=PASS;NO_CHANGES'
    return
}
if (-not [Environment]::UserInteractive -or $desktop.Count -eq 0) {throw 'INTERACTIVE_WINDOWS_OWNER_REQUIRED'}
if (-not $admin) {
    if ($Elevated) {throw 'WINDOWS_OWNER_ELEVATION_REQUIRED'}
    $exe=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $args='-NoLogo -NoProfile -File "'+$PSCommandPath+'" -Apply -Elevated'
    $p=Start-Process -FilePath $exe -ArgumentList $args -Verb RunAs -Wait -PassThru
    exit $p.ExitCode
}
Write-Host 'Gserver setup: Windows administrator consent only. No Gserver password or reboot.'
$observer=Join-Path $PSScriptRoot 'windows_f01_boot_readonly.ps1'
function Confirm-CurrentHealth {
    $o=& $observer -ObserveOnly -Distribution Ubuntu|ConvertFrom-Json
    if ($o.wsl_running -ne $true -or $o.health_ok -ne $true) {throw 'CURRENT_GSERVER_MUST_BE_RUNNING'}
}
$windowsOk=$false;$engineOk=$false
try {
    Confirm-CurrentHealth
    & (Join-Path $PSScriptRoot 'windows_f01_install_boot_task.ps1') -Distribution Ubuntu -LogonMode S4U -Apply
    $windowsOk=$true
} catch {Write-Warning ('WINDOWS_SETUP_NOT_COMPLETE: '+$_.Exception.Message)}
try {
    Confirm-CurrentHealth
    $wsl=Join-Path $env:SystemRoot 'System32\wsl.exe'
    $engine=[string]$m.engine_path
    if ($engine -notmatch '^/home/[A-Za-z0-9_.-]+/\.local/state/gserver/f01-preparation/[0-9a-f]{40}/install_gserver_engine_recovery\.py$') {throw 'UNEXPECTED_ENGINE_PATH'}
    # The registered Windows owner has already completed normal local UAC.
    # WSL's standard owner-admin entry selects root only for these two
    # exact reviewed configuration commands. No root default-user change,
    # sudo policy change, password reset, daemon restart or remote elevation.
    $sum=& $wsl --distribution Ubuntu --exec /usr/bin/sha256sum $engine
    if ($LASTEXITCODE -ne 0 -or (($sum -join '') -split '\s+')[0] -cne $m.engine_sha256) {throw 'ENGINE_HASH_MISMATCH'}
    & $wsl --distribution Ubuntu --user root --exec /usr/bin/python3 -I -B $engine --apply-bolt-next-boot
    if ($LASTEXITCODE -ne 0) {throw 'BOLT_CONFIG_NOT_APPLIED'}
    & $wsl --distribution Ubuntu --user root --exec /usr/bin/python3 -I -B $engine --apply
    if ($LASTEXITCODE -ne 0) {throw 'DOCKER_POLICY_NOT_APPLIED'}
    $engineOk=$true
} catch {Write-Warning ('ENGINE_SETUP_NOT_COMPLETE: '+$_.Exception.Message)}
Write-Host ('WINDOWS_SETUP='+$windowsOk+';ENGINE_NEXT_BOOT_SETUP='+$engineOk+';REBOOT=NOT_VERIFIED')
Write-Host 'No Windows, WSL, or Docker restart was performed.'
Read-Host 'Press Enter to close'|Out-Null
if (-not ($windowsOk -and $engineOk)) {exit 1}
