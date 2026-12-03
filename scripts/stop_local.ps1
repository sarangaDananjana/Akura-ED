$ErrorActionPreference = 'Stop'
$taskProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$taskPidFile = Join-Path $taskProjectRoot '.local\backend.pid'
if (!(Test-Path -LiteralPath $taskPidFile)) {
    Write-Host 'No background backend PID file. Stop a foreground backend with Ctrl+C.'
    return
}

$taskBackendPid = [int](Get-Content -LiteralPath $taskPidFile -Raw).Trim()
$taskBackendProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $taskBackendPid"
if (!$taskBackendProcess) {
    Write-Host 'The background backend has already stopped.'
    return
}

$taskCommand = $taskBackendProcess.CommandLine
if ($taskBackendProcess.Name -ne 'python.exe' -or
    $taskBackendProcess.ExecutablePath -notlike "$taskProjectRoot\*" -or
    $taskCommand -notmatch 'manage\.py\s+runserver\s+127\.0\.0\.1:8000' -or
    $taskCommand -notmatch '--settings=backend\.local_settings') {
    throw 'The saved process no longer matches this local backend; it was left running.'
}

Stop-Process -Id $taskBackendPid
Write-Host 'Stopped the background local backend. You can now run .\scripts\start_local.ps1.'
