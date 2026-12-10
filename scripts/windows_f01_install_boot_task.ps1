# F01 source candidate. Default is read-only. Apply requires separate owner
# approval, elevated Windows owner context, and a local credential prompt.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9_.-]{1,128}$')][string]$Distribution,
    [switch]$Apply,
    [ValidateSet('Password','S4U')][string]$LogonMode='Password'
)
$ErrorActionPreference = 'Stop'
$name = 'Gserver-F01-Boot'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
$admin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$registry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss'
$distros = @(Get-ChildItem -LiteralPath $registry -ErrorAction Stop | ForEach-Object {
    Get-ItemProperty -LiteralPath $_.PSPath -ErrorAction Stop
} | Where-Object { $_.DistributionName -ceq $Distribution })
if ($distros.Count -ne 1) { throw 'OWNER_DISTRIBUTION_NOT_UNIQUE' }
$root = [IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'Gserver-F01-Boot'))
$drive = New-Object IO.DriveInfo([IO.Path]::GetPathRoot($root))
if ($drive.DriveType -ne [IO.DriveType]::Fixed -or $drive.DriveFormat -ne 'NTFS') { throw 'WINDOWS_NATIVE_LOCAL_NTFS_REQUIRED' }
$parent = Get-Item -LiteralPath (Split-Path -Parent $root)
while ($null -ne $parent) {
    if ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'UNSAFE_INSTALL_PARENT' }
    $parent = $parent.Parent
}
if (Test-Path -LiteralPath $root) { throw 'EXISTING_INSTALL_DIRECTORY_REVIEW_REQUIRED' }
$tasks = @(Get-ScheduledTask -ErrorAction Stop)
$conflicts = @($tasks | Where-Object {
    $_.TaskName -ceq $name -or $_.TaskName -match '(?i)gserver.*boot|wsl.*boot' -or
    @($_.Actions | Where-Object { ([string]$_.Execute+' '+[string]$_.Arguments) -match '(?i)\bwsl(\.exe)?\b|windows_f01_boot_keepalive' }).Count -gt 0
})
if ($conflicts.Count -ne 0) { throw 'EXISTING_STARTUP_TASK_REVIEW_REQUIRED' }
$channel = Get-WinEvent -ListLog 'Microsoft-Windows-TaskScheduler/Operational'
$policy = Get-ExecutionPolicy
$sourceNames = @('windows_f01_boot_keepalive.ps1','windows_f01_boot_readonly.ps1')
foreach ($file in $sourceNames) {
    $source = Join-Path $PSScriptRoot $file
    $tokens = $null; $parseErrors = $null
    [System.Management.Automation.Language.Parser]::ParseFile($source,[ref]$tokens,[ref]$parseErrors) | Out-Null
    if (@($parseErrors).Count -ne 0) { throw 'SOURCE_PARSE_FAILED' }
    if ($policy -eq 'AllSigned' -and (Get-AuthenticodeSignature -FilePath $source).Status -ne 'Valid') { throw 'EXISTING_EXECUTION_POLICY_REQUIRES_SIGNATURE' }
}
[pscustomobject]@{
    owner_distribution_verified=$true; duplicate_task_count=0
    elevated=$admin; history_enabled=[bool]$channel.IsEnabled
    execution_policy=[string]$policy; task_registered=$false
} | ConvertTo-Json -Compress
if (-not $Apply) { return }
if (-not $admin) { throw 'OWNER_ELEVATION_REQUIRED' }
if ($policy -eq 'Restricted' -or $policy -eq 'Undefined') { throw 'EXISTING_EXECUTION_POLICY_BLOCKS_SCRIPT' }
# Never use SYSTEM, another user's SID or an elevated task principal.
# S4U is a standard limited Task Scheduler logon mode, but must first pass
# the same-owner, no-trigger local capability probe. No rights are granted.
$credential = $null
if ($LogonMode -eq 'Password') {
    $credential = Get-Credential -UserName $identity.Name -Message 'Existing WINDOWS account password (not a Gserver password).'
    if ($null -eq $credential) { throw 'OWNER_CREDENTIAL_REQUIRED' }
} else {
    $probe = Join-Path $PSScriptRoot 'windows_f01_probe_s4u.ps1'
    $output = @(& $probe -Distribution $Distribution)
    $json = @($output | Where-Object {$_ -is [string] -and $_.StartsWith('{')})
    if ($json.Count -ne 1 -or $output -notcontains 'S4U_PROBE_CLEANUP=PASS') {throw 'S4U_CAPABILITY_PROBE_INCOMPLETE'}
    $capability=$json[0]|ConvertFrom-Json
    if ($capability.s4u_owner_probe -ne $true -or $capability.noninteractive_session -ne $true -or
        $capability.production_task_registered -ne $false) {throw 'S4U_CAPABILITY_NOT_ESTABLISHED'}
    # Local current-state evidence does not prove pre-login cold startup.
    Write-Host 'S4U_CURRENT_LOCAL_CAPABILITY=PASS;COLD_BOOT=NOT_VERIFIED'
}
function Resolve-AccountSid([string]$Account) {
    if ($Account -match '^S-\d(-\d+)+$') { return (New-Object Security.Principal.SecurityIdentifier($Account)) }
    return (New-Object Security.Principal.NTAccount($Account)).Translate([Security.Principal.SecurityIdentifier])
}
if ($LogonMode -eq 'Password') {
    $credentialSid = Resolve-AccountSid $credential.UserName
    if ($credentialSid.Value -cne $identity.User.Value) { throw 'OWNER_CREDENTIAL_MISMATCH' }
}
$created = $false
$registered = $false
$historyEnabledHere = $false
try {
    New-Item -ItemType Directory -Path $root -ErrorAction Stop | Out-Null
    $created = $true
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetOwner($identity.User)
    $acl.SetAccessRuleProtection($true,$false)
    foreach ($sid in @($identity.User,(New-Object Security.Principal.SecurityIdentifier('S-1-5-18')),(New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')))) {
        $rule = New-Object Security.AccessControl.FileSystemAccessRule($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')
        $acl.AddAccessRule($rule)
    }
    Set-Acl -LiteralPath $root -AclObject $acl
    foreach ($file in $sourceNames) {
        $dest = Join-Path $root $file
        $bytes = [IO.File]::ReadAllBytes((Join-Path $PSScriptRoot $file))
        $stream = [IO.File]::Open($dest,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
        try { $stream.Write($bytes,0,$bytes.Length); $stream.Flush() } finally { $stream.Dispose() }
        if ((Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash -cne (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $file) -Algorithm SHA256).Hash) { throw 'COPY_HASH_MISMATCH' }
    }
    $powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $actionScript = Join-Path $root 'windows_f01_boot_keepalive.ps1'
    $arguments = '-NoLogo -NoProfile -NonInteractive -File "'+$actionScript+'" -Distribution "'+$Distribution+'"'
    $action = New-ScheduledTaskAction -Execute $powershell -Argument $arguments -WorkingDirectory $root
    $trigger = New-ScheduledTaskTrigger -AtStartup
    $settings = New-ScheduledTaskSettingsSet -Disable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    if ($LogonMode -eq 'Password') {
        $password = $credential.GetNetworkCredential().Password
        try {
            Register-ScheduledTask -TaskPath '\' -TaskName $name -Action $action -Trigger $trigger -Settings $settings -User $identity.Name -Password $password -RunLevel Limited -ErrorAction Stop | Out-Null
            $registered = $true
        } finally { $password = $null; $credential = $null }
    } else {
        $taskPrincipal = New-ScheduledTaskPrincipal -UserId $identity.User.Value -LogonType S4U -RunLevel Limited
        Register-ScheduledTask -TaskPath '\' -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Principal $taskPrincipal -ErrorAction Stop | Out-Null
        $registered = $true
    }
    $task = Get-ScheduledTask -TaskName $name -TaskPath '\'
    $readbackSid = Resolve-AccountSid $task.Principal.UserId
    if ($readbackSid.Value -cne $identity.User.Value -or [string]$task.Principal.LogonType -ne $LogonMode -or
        [string]$task.Principal.RunLevel -ne 'Limited' -or @($task.Triggers).Count -ne 1 -or
        $task.Triggers[0].CimClass.CimClassName -ne 'MSFT_TaskBootTrigger' -or -not $task.Triggers[0].Enabled -or
        @($task.Actions).Count -ne 1 -or $task.Actions[0].Execute -cne $powershell -or $task.Actions[0].Arguments -cne $arguments -or
        $task.Settings.Enabled -or [string]$task.Settings.MultipleInstances -ne 'IgnoreNew' -or
        $task.Settings.ExecutionTimeLimit -ne 'PT0S' -or $task.Settings.DisallowStartIfOnBatteries -or
        $task.Settings.StopIfGoingOnBatteries -or $task.Settings.RunOnlyIfIdle -or $task.Settings.RunOnlyIfNetworkAvailable -or -not $task.Settings.StartWhenAvailable -or
        $task.Settings.RestartCount -ne 999 -or $task.Settings.RestartInterval -ne 'PT1M' -or $task.Actions[0].WorkingDirectory -cne $root) {
        throw 'TASK_READBACK_MISMATCH'
    }
    # Enable history only after successful credential-backed disabled registration.
    # This is standard Windows administration, not a security policy bypass.
    if (-not (Get-WinEvent -ListLog 'Microsoft-Windows-TaskScheduler/Operational').IsEnabled) {
        $eventUtility = Join-Path $env:SystemRoot 'System32\wevtutil.exe'
        & $eventUtility sl 'Microsoft-Windows-TaskScheduler/Operational' /e:true
        if ($LASTEXITCODE -ne 0) { throw 'TASK_HISTORY_ENABLE_FAILED' }
        $historyEnabledHere = $true
        if (-not (Get-WinEvent -ListLog 'Microsoft-Windows-TaskScheduler/Operational').IsEnabled) { throw 'TASK_HISTORY_READBACK_FAILED' }
    }
    # Enable only after reading back the disabled task's full contract.
    Enable-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction Stop | Out-Null
    $enabled = Get-ScheduledTask -TaskName $name -TaskPath '\'
    if (-not $enabled.Settings.Enabled) { throw 'TASK_ENABLE_READBACK_MISMATCH' }
    Write-Output 'TASK_REGISTRATION_READBACK=PASS;WINDOWS_REBOOT_RECOVERY=NOT_VERIFIED'
} catch {
    # Preserve a running task and every pre-existing file; never stop WSL.
    # If registration might have succeeded, retain the directory and report
    # incomplete installation rather than deleting its action files.
    if ($registered) {
        # The task name did not exist at preflight. Still verify the exact
        # owner/action before touching the candidate, and never stop a running task.
        try {
            $candidate = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction Stop
            $candidateSid = Resolve-AccountSid $candidate.Principal.UserId
            if ($candidateSid.Value -ceq $identity.User.Value -and @($candidate.Actions).Count -eq 1 -and
                $candidate.Actions[0].Execute -ceq $powershell -and $candidate.Actions[0].Arguments -ceq $arguments) {
                if ($candidate.Settings.Enabled) {
                    Disable-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction Stop | Out-Null
                }
                $candidate = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction Stop
                if (-not $candidate.Settings.Enabled -and [string]$candidate.State -ne 'Running') {
                    Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false -ErrorAction Stop
                    $registered = $false
                }
            }
        } catch { Write-Warning 'OWNER_REVIEW_REQUIRED_FOR_PARTIAL_TASK' }
    }
    if ($created -and -not $registered) {
        $unexpected = @(Get-ScheduledTask -ErrorAction Stop | Where-Object { $_.TaskName -ceq $name })
        if ($unexpected.Count -eq 0) {
            foreach ($file in $sourceNames) {
                $dest = Join-Path $root $file
                if (Test-Path -LiteralPath $dest -PathType Leaf) { Remove-Item -LiteralPath $dest }
            }
            if (@(Get-ChildItem -LiteralPath $root -Force).Count -eq 0) { Remove-Item -LiteralPath $root }
        }
    }
    # Preserve the audit channel if registration remains ambiguous or enabled.
    if ($historyEnabledHere -and -not $registered) {
        try {
            $remaining = @(Get-ScheduledTask -ErrorAction Stop | Where-Object { $_.TaskName -ceq $name })
            if ($remaining.Count -eq 0) {
                & (Join-Path $env:SystemRoot 'System32\wevtutil.exe') sl 'Microsoft-Windows-TaskScheduler/Operational' /e:false
                if ($LASTEXITCODE -ne 0 -or (Get-WinEvent -ListLog 'Microsoft-Windows-TaskScheduler/Operational').IsEnabled) {
                    Write-Warning 'TASK_HISTORY_ROLLBACK_REVIEW_REQUIRED'
                }
            }
        } catch { Write-Warning 'TASK_HISTORY_ROLLBACK_REVIEW_REQUIRED' }
    }
    throw
}
