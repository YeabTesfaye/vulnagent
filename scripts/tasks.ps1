<#
.SYNOPSIS
    The Makefile targets, for Windows without make.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts\tasks.ps1 test
#>
param(
    [Parameter(Position = 0)]
    [ValidateSet('help', 'install', 'run', 'run-vulnerable', 'lint', 'test', 'attacks',
        'demo-vulnerable', 'demo-secure', 'demo-ollama')]
    [string]$Task = 'help'
)

if ($Task -eq 'help') {
    'Tasks: install, run, run-vulnerable, lint, test, attacks, demo-vulnerable, demo-secure, demo-ollama'
    exit 0
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host 'uv is not installed. See https://docs.astral.sh/uv/getting-started/installation/'
    exit 1
}

$script:code = 0

# Stop at the first failing command, like make does.
function Invoke-Uv {
    & uv @args
    if ($LASTEXITCODE -ne 0) {
        $script:code = $LASTEXITCODE
        throw 'task failed'
    }
}

# Environment changes must not outlive the script: it runs inside the caller's session.
$oldMode = $env:SECURITY_MODE
$oldHost = $env:HOST
Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    switch ($Task) {
        'install' { Invoke-Uv sync }
        'run' {
            $env:SECURITY_MODE = 'secure'
            Invoke-Uv run python -m app.main
        }
        'run-vulnerable' {
            $env:SECURITY_MODE = 'vulnerable'
            $env:HOST = '127.0.0.1'
            Invoke-Uv run python -m app.main
        }
        'lint' {
            Invoke-Uv run ruff check .
            Invoke-Uv run ruff format --check .
            Invoke-Uv run mypy app attacks
        }
        'test' { Invoke-Uv run pytest }
        'attacks' { Invoke-Uv run python -m attacks.run_all }
        'demo-vulnerable' { Invoke-Uv run python -m attacks.run_all --mode vulnerable --save }
        'demo-secure' { Invoke-Uv run python -m attacks.run_all --mode secure --save }
        'demo-ollama' { Invoke-Uv run python -m attacks.run_all --ollama }
    }
}
catch {
    if ($script:code -eq 0) {
        Write-Host $_
        $script:code = 1
    }
}
finally {
    $env:SECURITY_MODE = $oldMode
    $env:HOST = $oldHost
    Pop-Location
}
exit $script:code
