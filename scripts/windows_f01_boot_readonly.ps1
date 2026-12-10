# Read-only Windows-side F01 boot path audit. No task creation, WSL config, or service changes.
[CmdletBinding()]
param([switch]$ObserveOnly,[string]$Distribution,[switch]$IncludeTaskHistory,[switch]$CollectBootEvidence)
$ErrorActionPreference = 'Stop'

# The observer never runs a Linux command. Output is private Windows-local evidence.
function Get-F01Observation {
    $boot = (Get-CimInstance Win32_OperatingSystem -OperationTimeoutSec 5).LastBootUpTime.ToUniversalTime()
    function Read-WslNames([string]$Arguments) {
        $query = $null
        try {
            $psi = New-Object System.Diagnostics.ProcessStartInfo
            $psi.FileName = Join-Path $env:SystemRoot 'System32\wsl.exe'
            $psi.Arguments = $Arguments
            $psi.UseShellExecute = $false
            $psi.CreateNoWindow = $true
            $psi.RedirectStandardOutput = $true
            $psi.RedirectStandardError = $true
            $psi.StandardOutputEncoding = [Text.Encoding]::Unicode
            $query = [Diagnostics.Process]::Start($psi)
            $out = $query.StandardOutput.ReadToEndAsync()
            $err = $query.StandardError.ReadToEndAsync()
            if ($query.WaitForExit(5000) -and $query.ExitCode -eq 0 -and $out.Wait(1000) -and $err.Wait(1000)) {
                return @{ok=$true;names=@(($out.Result -replace '\x00','') -split '\r?\n' | ForEach-Object { $_.Trim() })}
            }
        } catch {}
        finally {
            if ($null -ne $query) {
                # Cancel only the list-query client if it hangs.
                if (-not $query.HasExited) { try { $query.Kill() } catch {} }
                $query.Dispose()
            }
        }
        return @{ok=$false;names=@()}
    }
    $running = $null
    $all = Read-WslNames '--list --quiet'
    $active = Read-WslNames '--list --running --quiet'
    # A blank/broken redirected WSL listing cannot establish a stopped distro.
    if ($all.ok -and ($all.names -ccontains $Distribution) -and $active.ok) {
        $running = $active.names -ccontains $Distribution
    }
    $health = $false
    try {
        $request = [Net.HttpWebRequest]::Create('http://127.0.0.1:18765/health')
        $request.Proxy = $null
        $request.Timeout = 2000
        $request.ReadWriteTimeout = 2000
        $request.AllowAutoRedirect = $false
        $response = $request.GetResponse()
        try {
            $reader = New-Object IO.StreamReader($response.GetResponseStream())
            try {
                $buffer = New-Object char[] 4097
                $n = $reader.ReadBlock($buffer,0,4097)
                if ($n -gt 0 -and $n -lt 4097) {
                    $body = (-join $buffer[0..($n-1)]) | ConvertFrom-Json
                    $health = ([int]$response.StatusCode -eq 200 -and $body.status -ceq 'ok' -and $body.service -ceq 'gserver')
                }
            } finally { $reader.Dispose() }
        } finally { $response.Dispose() }
    } catch { $health = $false }
    $history = $false
    $events = @()
    if ($IncludeTaskHistory) {
        try {
            $channel = 'Microsoft-Windows-TaskScheduler/Operational'
            $log = Get-WinEvent -ListLog $channel -ErrorAction Stop
            if ($log.IsEnabled) {
                $records = @(Get-WinEvent -FilterHashtable @{LogName=$channel;Id=@(118,110,100,200,101,102,111,201,202,203);StartTime=$boot.ToLocalTime()} -ErrorAction Stop)
                foreach ($record in $records) {
                    $xml = [xml]$record.ToXml()
                    $data = @{}
                    foreach ($d in $xml.Event.EventData.Data) { $data[[string]$d.Name] = [string]$d.'#text' }
                    if ($data['TaskName'] -ceq '\Gserver-F01-Boot') {
                        $instance = $data['InstanceId']
                        if (-not $instance) { $instance = $data['TaskInstanceId'] }
                        $events += @{id=[int]$record.Id;at=$record.TimeCreated.ToUniversalTime().ToString('o');instance=$instance;record_id=[long]$record.RecordId}
                    }
                }
                $history = $true
            }
        } catch { $history = $false }
    }
    return [ordered]@{
        schema='gserver.windows-native-observation.v1'
        boot_id=$boot.ToString('o')
        observed_at=[DateTime]::UtcNow.ToString('o')
        probe_mode='windows_native_no_distro_launch'
        wsl_running=$running
        health_ok=$health
        development_tools_present=(@(Get-Process -Name 'Code','Cursor','Codex' -ErrorAction SilentlyContinue).Count -gt 0)
        history_readable=$history
        task_events=@($events)
    }
}
if ($CollectBootEvidence) {
    if ($ObserveOnly -or -not $Distribution) { throw 'COLLECT_MODE_REQUIRES_DISTRIBUTION' }
    # The independent observation always comes FIRST; no distro execution.
    $IncludeTaskHistory = $true
    $independent = Get-F01Observation
    if (-not $independent.history_readable) { throw 'TASK_HISTORY_UNAVAILABLE' }
    $folder = Join-Path $PSScriptRoot 'evidence'
    if (-not (Test-Path -LiteralPath $folder -PathType Container) -or
        ((Get-Item -LiteralPath $folder).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'BOOT_EVIDENCE_DIRECTORY_UNAVAILABLE'
    }
    $candidates = @()
    $bootTime = [DateTimeOffset]::Parse($independent.boot_id).UtcDateTime
    foreach ($file in @(Get-ChildItem -LiteralPath $folder -Filter 'boot-attempt-*.jsonl' -File | Where-Object { $_.LastWriteTimeUtc -ge $bootTime })) {
        if ($file.Length -gt 2MB -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'UNSAFE_BOOT_EVIDENCE' }
        $rows = @(Get-Content -LiteralPath $file.FullName -Encoding UTF8 | ForEach-Object { $_ | ConvertFrom-Json })
        if ($rows.Count -eq 0) { continue }
        if ($rows[0].boot_id -cne $independent.boot_id) { continue }
        if (@($rows | Where-Object { $_.boot_id -cne $independent.boot_id }).Count -ne 0) { throw 'MIXED_BOOT_EVIDENCE' }
        $candidates += ,$rows
    }
    if ($candidates.Count -ne 1) { throw 'BOOT_EVIDENCE_NOT_UNIQUE' }
    $rows = @($candidates[0])
    if ($rows[0].phase -cne 'before_launch' -or @($rows | Where-Object {$_.phase -ceq 'before_launch'}).Count -ne 1) { throw 'PRELAUNCH_EVIDENCE_INVALID' }
    $previous = $null
    $first = $null
    $confirmed = $null
    foreach ($sample in $rows | Select-Object -Skip 1) {
        if ($sample.phase -ceq 'after_launch' -and $sample.wsl_running -eq $true -and $sample.health_ok -eq $true) {
            if ($null -ne $previous) { $first = $previous; $confirmed = $sample; break }
            $previous = $sample
        } else { $previous = $null }
    }
    if ($null -eq $first -or $null -eq $confirmed) { throw 'STABLE_WINDOWS_HEALTH_NOT_OBSERVED' }
    [ordered]@{before_launch=$rows[0];first_ready=$first;confirmed_ready=$confirmed;independent=$independent} | ConvertTo-Json -Depth 8 -Compress
    return
}
if ($ObserveOnly) {
    if (-not $Distribution) { throw 'DISTRIBUTION_REQUIRED' }
    Get-F01Observation | ConvertTo-Json -Depth 6 -Compress
    return
}

Write-Output '========== GACE_RESULT_BEGIN =========='
Write-Output 'PROJECT=Gserver'
Write-Output 'ACTION=F01_WINDOWS_BOOT_READ_ONLY_AUDIT'
try {
    $wslTasks = @()
    $details = @()
    foreach ($task in Get-ScheduledTask -ErrorAction Stop) {
        foreach ($action in $task.Actions) {
            $exe = [string]$action.Execute
            $args = [string]$action.Arguments
            if ($exe -match '(?i)wsl' -or $args -match '(?i)\bwsl(\.exe)?\b' -or $task.TaskName -match '(?i)gserver|gace|wsl|cloudflared') {
                $wslTasks += $task.TaskName
                $info = Get-ScheduledTaskInfo -TaskName $task.TaskName -TaskPath $task.TaskPath -ErrorAction Stop
                $details += [pscustomobject]@{
                    name = $task.TaskName
                    state = [string]$task.State
                    enabled = $task.Settings.Enabled
                    logonType = [string]$task.Principal.LogonType
                    triggers = @($task.Triggers | ForEach-Object { [pscustomobject]@{ type = $_.CimClass.CimClassName; enabled = $_.Enabled } })
                    restartCount = $task.Settings.RestartCount
                    restartInterval = $task.Settings.RestartInterval
                    executionTimeLimit = $task.Settings.ExecutionTimeLimit
                    startWhenAvailable = $task.Settings.StartWhenAvailable
                    disallowStartIfOnBatteries = $task.Settings.DisallowStartIfOnBatteries
                    stopIfGoingOnBatteries = $task.Settings.StopIfGoingOnBatteries
                    runOnlyIfIdle = $task.Settings.RunOnlyIfIdle
                    multipleInstances = [string]$task.Settings.MultipleInstances
                    lastRunTime = $info.LastRunTime.ToUniversalTime().ToString('o')
                    lastTaskResult = $info.LastTaskResult
                    executables = @($task.Actions | ForEach-Object { [IO.Path]::GetFileName($_.Execute) })
                }
                break
            }
        }
    }
    $unique = $wslTasks | Sort-Object -Unique
    Write-Output ('WSL_DIRECT_SCHEDULED_TASK_COUNT=' + $unique.Count)
    if ($unique.Count -gt 0) {
        Write-Output ('WSL_DIRECT_SCHEDULED_TASKS=' + ($unique -join ';'))
    }
    Write-Output ('WINDOWS_BOOT_ID=' + (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString('o'))
    Write-Output ('WINDOWS_TASK_AUDIT_JSON=' + (ConvertTo-Json -InputObject @($details) -Depth 5 -Compress))
    Write-Output 'WSL_DISTRIBUTION_AUTOSTART=NOT_VERIFIED'
    Write-Output 'WINDOWS_REBOOT_RECOVERY=NOT_VERIFIED'
    Write-Output 'CHANGES=NONE'
    Write-Output 'VERIFY=PASS'
    exit 0
}
catch {
    Write-Output ('AUDIT_ERROR=' + $_.Exception.GetType().FullName)
    Write-Output 'CHANGES=NONE'
    Write-Output 'VERIFY=FAIL'
    exit 1
}
finally {
    Write-Output 'PROJECT_END=Gserver'
    Write-Output '========== GACE_RESULT_END =========='
}
