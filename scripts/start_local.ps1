param(
    [switch]$SetupOnly,
    [switch]$InstallDependencies,
    [switch]$Background
)

$ErrorActionPreference = 'Stop'
if ($SetupOnly -and $Background) { throw 'Choose -SetupOnly or -Background.' }
$taskProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
Push-Location -LiteralPath $taskProjectRoot
try {
    if (!$SetupOnly -and (Get-NetTCPConnection -State Listen -LocalPort 8000 -ErrorAction SilentlyContinue)) {
        throw 'Port 8000 is already in use. For this project background server, run .\scripts\stop_local.ps1 first.'
    }
    $taskPython = Join-Path $taskProjectRoot '.venv-codex\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $taskPython)) {
        $taskPython = Join-Path $taskProjectRoot '.venv\Scripts\python.exe'
        if (!(Test-Path -LiteralPath $taskPython)) {
            & python -m venv .venv
            if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment.' }
            $InstallDependencies = $true
        }
    }

    if ($InstallDependencies) {
        & $taskPython -m pip install -r requirements.txt
        if ($LASTEXITCODE -ne 0) { throw 'Could not install the backend packages.' }
    }

    & $taskPython manage.py check --settings=backend.local_settings
    if ($LASTEXITCODE -ne 0) { throw 'Backend checks failed. Try again with -InstallDependencies.' }
    & $taskPython manage.py migrate --settings=backend.local_settings --noinput
    if ($LASTEXITCODE -ne 0) { throw 'Local database setup failed.' }
    & $taskPython manage.py seed_local_dev --settings=backend.local_settings
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the local test data.' }

    if (!$SetupOnly) {
        if ($Background) {
            $taskServerProcess = Start-Process -FilePath $taskPython `
                -ArgumentList @('-u', 'manage.py', 'runserver', '127.0.0.1:8000', '--settings=backend.local_settings', '--noreload') `
                -WorkingDirectory $taskProjectRoot -WindowStyle Hidden `
                -RedirectStandardOutput (Join-Path $taskProjectRoot '.local\backend.stdout.log') `
                -RedirectStandardError (Join-Path $taskProjectRoot '.local\backend.stderr.log') -PassThru
            Set-Content -LiteralPath (Join-Path $taskProjectRoot '.local\backend.pid') -Value $taskServerProcess.Id
            $taskReady = $false
            for ($taskAttempt = 0; $taskAttempt -lt 20; $taskAttempt++) {
                if ($taskServerProcess.HasExited) { break }
                try {
                    $taskResponse = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8000/api/subscriptions/plan/' -TimeoutSec 1
                    if ($taskResponse.StatusCode -eq 200) { $taskReady = $true; break }
                }
                catch { Start-Sleep -Milliseconds 250 }
            }
            if (!$taskReady) {
                if (!$taskServerProcess.HasExited) { $taskServerProcess.Kill() }
                throw 'Backend startup failed. Check .local\backend.stderr.log.'
            }
            Write-Host "Backend running at http://127.0.0.1:8000/ (PID $($taskServerProcess.Id))."
            Write-Host 'Stop it with .\scripts\stop_local.ps1. Restart it after Python changes.'
            return
        }
        Write-Host 'Backend: http://127.0.0.1:8000/ | Admin: http://127.0.0.1:8000/custom-admin/login/'
        Write-Host 'Keep this terminal open. Press Ctrl+C to stop the backend.'
        & $taskPython manage.py runserver 127.0.0.1:8000 --settings=backend.local_settings
        if ($LASTEXITCODE -ne 0) { throw 'The local server stopped with an error.' }
    }
}
finally {
    Pop-Location
}
