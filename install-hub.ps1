# Run once on the machine that hosts the hub (as Administrator, for the firewall rule).
# Starts hub.py at logon and lets other Tailscale machines reach TCP 8787.
param([int]$Port = 8787, [switch]$NoFirewall)
$ErrorActionPreference = 'Stop'
$dir  = $PSScriptRoot
$task = 'AgentBoardHub'

$python = (& python -c "import sys; print(sys.executable)").Trim()
$pythonw = Join-Path (Split-Path $python) 'pythonw.exe'
if (-not (Test-Path $pythonw)) { $pythonw = $python }

$action   = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$dir\hub.py`" --port $Port" -WorkingDirectory $dir
$trigger  = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $task

if (-not $NoFirewall) {
    Remove-NetFirewallRule -DisplayName 'AgentBoard hub' -ErrorAction SilentlyContinue
    # Tailscale addresses only (100.64.0.0/10)
    New-NetFirewallRule -DisplayName 'AgentBoard hub' -Direction Inbound -Action Allow -Protocol TCP `
        -LocalPort $Port -RemoteAddress '100.64.0.0/10' | Out-Null
}
Write-Host "AgentBoard hub running on port $Port."
