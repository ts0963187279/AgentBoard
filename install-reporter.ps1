# AgentBoard reporter installer.  Served by the hub; run on each machine:
#   irm http://<hub>:8787/install.ps1 | iex
# Installs to %LOCALAPPDATA%\AgentBoard and starts at logon as the current user.
$ErrorActionPreference = 'Stop'
$hub   = '__HUB__'
$token = '__TOKEN__'
$dir   = Join-Path $env:LOCALAPPDATA 'AgentBoard'
$task  = 'AgentBoardReporter'

New-Item -ItemType Directory -Force $dir | Out-Null
Invoke-WebRequest "$hub/reporter.py" -OutFile (Join-Path $dir 'reporter.py') -UseBasicParsing
$cfg = @{ hub = $hub; token = $token; interval = 15; hours = 24 } | ConvertTo-Json
[IO.File]::WriteAllText((Join-Path $dir 'reporter.json'), $cfg)

function Find-Python {
    foreach ($name in 'python', 'py') {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        try {
            $exe = & $cmd.Source -c "import sys; print(sys.executable)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $exe -and (Test-Path $exe)) { return $exe.Trim() }
        } catch {}
    }
    $found = Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe", "$env:ProgramFiles\Python3*\python.exe" -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | Select-Object -First 1
    if ($found) { return $found.FullName }
    return $null
}

$python = Find-Python
if (-not $python) {
    Write-Host 'Python not found; installing with winget...'
    winget install -e --id Python.Python.3.13 --scope user --silent --accept-package-agreements --accept-source-agreements
    $python = Find-Python
    if (-not $python) { throw 'Python install failed. Install Python 3 and run this again.' }
}
$pythonw = Join-Path (Split-Path $python) 'pythonw.exe'
if (-not (Test-Path $pythonw)) { $pythonw = $python }

$script   = Join-Path $dir 'reporter.py'
$action   = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`"" -WorkingDirectory $dir
$trigger  = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -MultipleInstances IgnoreNew
Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $task -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $task

Write-Host "AgentBoard reporter installed in $dir, reporting to $hub"
Write-Host "Remove with: Unregister-ScheduledTask -TaskName $task -Confirm:`$false; Remove-Item -Recurse '$dir'"
