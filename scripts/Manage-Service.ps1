param(
    [ValidateSet('Install','Uninstall','Start','Stop','Status','SyncNow')]
    [string]$Action = 'Status'
)
$ErrorActionPreference = 'Stop'
$serviceRoot = [IO.Path]::GetFullPath((Split-Path -Parent $PSScriptRoot))
$taskName = 'LINE Message Archive'
$python = Join-Path $serviceRoot 'runtime\python\python.exe'
$pythonw = Join-Path $serviceRoot 'runtime\python\pythonw.exe'
$worker = Join-Path $serviceRoot 'src\local_archive.py'
switch ($Action) {
    'Install' {
        if (-not (Test-Path -LiteralPath $pythonw) -or -not (Test-Path -LiteralPath $worker)) {
            throw 'Service runtime or source is missing.'
        }
        $existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        if ($existing -and $existing.Actions.Execute -ne $pythonw) {
            throw 'An unrelated task uses this name. Inspect it before replacing.'
        }
        $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
        $taskAction = New-ScheduledTaskAction -Execute $pythonw -Argument ('-X utf8 "' + $worker + '"') -WorkingDirectory $serviceRoot
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity
        $principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Hours 1)
        Register-ScheduledTask -TaskName $taskName -Action $taskAction -Trigger $trigger -Principal $principal -Settings $settings -Description 'Local LINE message and picture archive' -Force | Select-Object TaskName,State
    }
    'Uninstall' {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    }
    'Start' { Start-ScheduledTask -TaskName $taskName }
    'Stop' { Stop-ScheduledTask -TaskName $taskName }
    'Status' {
        Get-ScheduledTask -TaskName $taskName | Select-Object TaskName,State
        $statusPath = Join-Path $serviceRoot 'logs\status.json'
        if (Test-Path -LiteralPath $statusPath) { Get-Content -LiteralPath $statusPath -Encoding UTF8 }
    }
    'SyncNow' {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        for ($i = 0; $i -lt 20; $i++) {
            if ((Get-ScheduledTask -TaskName $taskName).State -ne 'Running') { break }
            Start-Sleep -Milliseconds 250
        }
        try {
            & $python -X utf8 $worker --once
            if ($LASTEXITCODE -ne 0) { throw 'Manual sync failed; inspect logs/status.json.' }
        } finally { Start-ScheduledTask -TaskName $taskName }
    }
}
