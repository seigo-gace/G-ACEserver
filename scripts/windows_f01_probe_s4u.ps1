# F01 S4U capability test. No startup trigger, no Linux command, no credentials.
# Run as the registered Windows owner; Windows policy determines whether the
# ordinary limited own-account test task is allowed. Never grant logon rights.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9_.-]{1,128}$')][string]$Distribution)
$ErrorActionPreference='Stop'
$identity=[Security.Principal.WindowsIdentity]::GetCurrent()
$owner=$identity.User.Value
$existing=@(Get-ScheduledTask -TaskName 'Gserver-F01-Boot' -ErrorAction SilentlyContinue)
if ($existing.Count -ne 0) { throw 'PRODUCTION_TASK_EXISTS_NO_PROBE' }
$registry='HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss'
$distros=@(Get-ChildItem -LiteralPath $registry | ForEach-Object {Get-ItemProperty -LiteralPath $_.PSPath} | Where-Object {$_.DistributionName -ceq $Distribution})
if ($distros.Count -ne 1) {throw 'OWNER_DISTRIBUTION_NOT_UNIQUE'}
$base=Join-Path $env:LOCALAPPDATA 'Gserver-F01-Preparation'
if (-not (Test-Path -LiteralPath $base -PathType Container)) {throw 'EXISTING_PRIVATE_PREPARATION_REQUIRED'}
$acl=Get-Acl -LiteralPath $base
$allowed=@($owner,'S-1-5-18','S-1-5-32-544')
if ((Get-Item -LiteralPath $base).Attributes -band [IO.FileAttributes]::ReparsePoint -or -not $acl.AreAccessRulesProtected -or
    @($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])|Where-Object {$_.AccessControlType -eq 'Allow' -and $allowed -notcontains $_.IdentityReference.Value}).Count -ne 0) {throw 'PRIVATE_PREPARATION_ACL_MISMATCH'}
$id=[Guid]::NewGuid().ToString('N')
$name='Gserver-F01-S4U-Probe-'+$id
$dir=Join-Path $base ('probe-'+$id)
New-Item -ItemType Directory -Path $dir -ErrorAction Stop|Out-Null
$worker=Join-Path $dir 'probe.ps1'
$receipt=Join-Path $dir 'receipt.json'
$observer=Join-Path $dir 'observer.ps1'
$source=Join-Path $PSScriptRoot 'windows_f01_boot_readonly.ps1'
$workerSource=@'
param([string]$Distribution,[string]$Nonce)
$ErrorActionPreference='Stop'
$id=[Security.Principal.WindowsIdentity]::GetCurrent()
$o=& (Join-Path $PSScriptRoot 'observer.ps1') -ObserveOnly -Distribution $Distribution | ConvertFrom-Json
$g=$false
try {
 $d=@(Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='G:'" -OperationTimeoutSec 5)
 $g=($d.Count -eq 1 -and $d[0].DriveType -eq 3 -and (Test-Path -LiteralPath 'G:\GserverStorage\files' -PathType Container))
} catch {}
$result=[ordered]@{nonce=$Nonce;sid=$id.User.Value;session_id=(Get-Process -Id $PID).SessionId;wsl_running=$o.wsl_running;health_ok=$o.health_ok;g_storage_readable=$g}
[IO.File]::WriteAllText((Join-Path $PSScriptRoot 'receipt.json'),($result|ConvertTo-Json -Compress),(New-Object Text.UTF8Encoding($false)))
'@
$registered=$false
$started=$false
$verifiedTask=$false
try {
    [IO.File]::WriteAllText($worker,$workerSource,(New-Object Text.UTF8Encoding($false)))
    Copy-Item -LiteralPath $source -Destination $observer
    if ((Get-FileHash -LiteralPath $source).Hash -cne (Get-FileHash -LiteralPath $observer).Hash) {throw 'OBSERVER_HASH_MISMATCH'}
    foreach($p in @($worker,$observer)) {
      $tokens=$null;$errors=$null
      [System.Management.Automation.Language.Parser]::ParseFile($p,[ref]$tokens,[ref]$errors)|Out-Null
      if (@($errors).Count -ne 0) {throw 'PROBE_PARSE_FAILED'}
    }
    $exe=Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $args='-NoLogo -NoProfile -NonInteractive -File "'+$worker+'" -Distribution "'+$Distribution+'" -Nonce "'+$id+'"'
    $action=New-ScheduledTaskAction -Execute $exe -Argument $args -WorkingDirectory $dir
    $principal=New-ScheduledTaskPrincipal -UserId $owner -LogonType S4U -RunLevel Limited
    $settings=New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
    Register-ScheduledTask -TaskName $name -TaskPath '\' -Action $action -Principal $principal -Settings $settings -ErrorAction Stop|Out-Null
    $registered=$true
    $task=Get-ScheduledTask -TaskName $name -TaskPath '\'
    $sid=$task.Principal.UserId
    if ($sid -notmatch '^S-\d(-\d+)+$') {$sid=(New-Object Security.Principal.NTAccount($sid)).Translate([Security.Principal.SecurityIdentifier]).Value}
    if ($sid -cne $owner -or [string]$task.Principal.LogonType -ne 'S4U' -or [string]$task.Principal.RunLevel -ne 'Limited' -or
        @($task.Triggers | Where-Object {$null -ne $_}).Count -ne 0 -or @($task.Actions).Count -ne 1 -or -not [string]::Equals($task.Actions[0].Execute,$exe,[StringComparison]::OrdinalIgnoreCase) -or $task.Actions[0].Arguments -cne $args) {throw 'PROBE_TASK_READBACK_MISMATCH'}
    $verifiedTask=$true
    Start-ScheduledTask -TaskName $name -TaskPath '\'
    $started=$true
    $deadline=[DateTime]::UtcNow.AddSeconds(45)
    $record=$null
    while ([DateTime]::UtcNow -lt $deadline) {
      if (Test-Path -LiteralPath $receipt -PathType Leaf) {
        try {$record=Get-Content -LiteralPath $receipt -Raw|ConvertFrom-Json;break} catch {}
      }
      Start-Sleep -Milliseconds 500
    }
    if ($null -eq $record -or $record.nonce -cne $id -or $record.sid -cne $owner) {throw 'PROBE_RECEIPT_NOT_VERIFIED'}
    $success=($record.wsl_running -eq $true -and $record.health_ok -eq $true -and $record.g_storage_readable -eq $true)
    [ordered]@{s4u_owner_probe=$success;wsl_running=$record.wsl_running;health_ok=$record.health_ok;g_storage_readable=$record.g_storage_readable;noninteractive_session=($record.session_id -eq 0);cold_boot_verified=$false;external_network_verified=$false;production_task_registered=$false}|ConvertTo-Json -Compress
} finally {
    if ($registered -and $verifiedTask) {
        $until=[DateTime]::UtcNow.AddSeconds(15)
        do {
            $task=Get-ScheduledTask -TaskName $name -TaskPath '\'
            if ([string]$task.State -ne 'Running') {break}
            Start-Sleep -Milliseconds 500
        } while ([DateTime]::UtcNow -lt $until)
        if ([string]$task.State -ne 'Running') {
            Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false -ErrorAction Stop
            $registered=$false
        } else {Write-Warning 'PROBE_TASK_RUNNING_CLEANUP_PENDING'}
    }
    if (-not $registered) {
        foreach($p in @($worker,$observer,$receipt)) {
            if(Test-Path -LiteralPath $p -PathType Leaf){Remove-Item -LiteralPath $p}
        }
        if(@(Get-ChildItem -LiteralPath $dir -Force).Count -eq 0){Remove-Item -LiteralPath $dir}
        'S4U_PROBE_CLEANUP=PASS'
    }
}
