# Read-only Windows-side F01 boot path audit. No task creation, WSL config, or service changes.
$ErrorActionPreference = 'Stop'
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
