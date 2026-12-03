$ErrorActionPreference = 'Stop'
$taskFlutterArguments = @($args)
$taskProjectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$taskFrontendRoot = Join-Path (Split-Path -Parent $taskProjectRoot) 'Akura ED Front end\exam_podda'
$taskLauncher = Join-Path $taskFrontendRoot 'scripts\run_android.ps1'
if (!(Test-Path -LiteralPath $taskLauncher)) {
    throw "Could not find the Flutter app at $taskFrontendRoot. See LOCAL_DEVELOPMENT.md for manual commands."
}

try {
    $taskResponse = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8000/api/subscriptions/plan/' -TimeoutSec 5
    if ($taskResponse.StatusCode -ne 200) { throw 'The local backend did not respond successfully.' }
}
catch {
    throw 'Start the backend in another terminal first: .\scripts\start_local.ps1'
}

& $taskLauncher --debug --dart-define=APP_PREVIEW=false `
    --dart-define=API_BASE_URL=http://10.0.2.2:8000/api/ `
    --dart-define=PRIVACY_URL=http://10.0.2.2:8000/privacy-policy/ `
    --dart-define=TERMS_URL=http://10.0.2.2:8000/subscription-terms/ `
    --dart-define=SUPPORT_URL=http://10.0.2.2:8000/ @taskFlutterArguments
if ($LASTEXITCODE -ne 0) { throw 'The Android app launcher stopped with an error.' }
