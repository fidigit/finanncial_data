# In-place upgrade for an existing SQLite deployment. Run after stopping the old service.
param([ValidateRange(1,65535)][int]$Port = 8787)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$python = Join-Path $root '.venv\Scripts\python.exe'
$db = Join-Path $root 'data\app.db'
$csv = Join-Path $root 'data\mysql-buss-reference.csv'
$config = if ($env:BD_MYSQL_CONFIG_PATH) { $env:BD_MYSQL_CONFIG_PATH } else { Join-Path $root 'data\mysql-buss-connection.json' }
foreach ($path in @($python,$db,$config)) {
    if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw "Missing required file: $path" }
}
if ((Get-Item -LiteralPath $db).Length -eq 0) { throw 'Empty database. Check data\app.db.' }
if (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue) { throw "Stop the existing service on port $Port first." }
$url = 'sqlite:///' + $db.Replace('\','/')
if ($env:DATABASE_URL -and $env:DATABASE_URL.Replace('\','/') -notin @($url,'sqlite:///./data/app.db','sqlite:///data/app.db')) {
    throw 'Custom DATABASE_URL detected. Verify the active database before upgrading.'
}
$env:DATABASE_URL = $url
$env:PYTHONUTF8 = '1'
$backup = Join-Path $root ('backups\pre-upgrade-' + (Get-Date -Format yyyyMMdd-HHmmss))
if (Test-Path -LiteralPath $csv) {
    & $python scripts\backup_state.py --output $backup --csv $csv
} else {
    & $python scripts\backup_state.py --output $backup
}
if ($LASTEXITCODE -ne 0) { throw 'Backup failed.' }
if (Test-Path -LiteralPath 'data\mysql-refunds.json') {
    Copy-Item -LiteralPath 'data\mysql-refunds.json' -Destination $backup
}
& $python -m pip install -r backend\requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Python dependencies failed.' }
& pnpm.cmd install --frozen-lockfile
if ($LASTEXITCODE -ne 0) { throw 'Frontend dependencies failed.' }
& pnpm.cmd build
if ($LASTEXITCODE -ne 0) { throw 'Build failed.' }
$env:REFERENCE_CSV_PATH = $csv
$env:BD_AUTO_SYNC = 'true'
$env:BD_SYNC_ON_START = 'true'
Write-Host "Starting on port $Port. Check for 'MySQL sync OK'. Daily sync at 06:00 China time."
& $python -m uvicorn backend.app:app --host 0.0.0.0 --port $Port --workers 1
if ($LASTEXITCODE -ne 0) { throw 'Service stopped with an error.' }
