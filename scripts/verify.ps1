$ErrorActionPreference = "Stop"

$repoRoot = Split-Path -Parent $PSScriptRoot
$venvScripts = Join-Path $repoRoot ".venv\Scripts"
if (Test-Path -LiteralPath $venvScripts) {
    $env:Path = "$venvScripts;$env:Path"
}

function Invoke-Check {
    param([scriptblock]$Command)
    & $Command
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

Push-Location -LiteralPath $repoRoot
try {
    Invoke-Check { ruff check . }
    Invoke-Check { ruff format --check . }
    Invoke-Check { mypy app }
    Invoke-Check { pytest -m "not integration and not live" }
}
finally {
    Pop-Location
}
