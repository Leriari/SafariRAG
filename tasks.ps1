<#
.SYNOPSIS
    PowerShell equivalent of the Makefile, for Windows without `make`.
.EXAMPLE
    .\tasks.ps1 install                               # create .venv and install deps
    .\tasks.ps1 install -Python C:\path\to\python.exe  # use a specific interpreter (3.12+)
    .\tasks.ps1 dev -Port 8001                         # if port 8000 is taken
.NOTES
    Tasks: install | migrate | seed | dev | run | test | lint | format | help
    If scripts are blocked: powershell -ExecutionPolicy Bypass -File .\tasks.ps1 dev
#>
param(
    [Parameter(Position = 0)]
    [ValidateSet("install", "migrate", "seed", "dev", "run", "test", "lint", "format", "help")]
    [string]$Task = "dev",
    [string]$Python = "",
    [ValidateRange(1, 65535)][int]$Port = 8000
)

Set-StrictMode -Version Latest
# Native tools (alembic, uvicorn) log to stderr, so failures are detected via $LASTEXITCODE, not stderr.
$ErrorActionPreference = "Stop"

$Bin = Join-Path $PSScriptRoot ".venv\Scripts"
$Py = Join-Path $Bin "python.exe"
$MinPython = [version]"3.12"

function Invoke-Step([string]$Exe, [string[]]$Arguments = @()) {
    Write-Host "> $(Split-Path $Exe -Leaf) $($Arguments -join ' ')" -ForegroundColor DarkGray
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "'$Exe $($Arguments -join ' ')' failed with exit code $LASTEXITCODE" }
}

function Get-VenvTool([string]$Name) {
    $path = Join-Path $Bin "$Name.exe"
    if (-not (Test-Path $path)) { throw "$path not found. Run '.\tasks.ps1 install' first." }
    return $path
}

# Returns the interpreter as an array: the command, then any leading arguments (e.g. "py", "-3.12").
function Get-BasePython {
    $candidates = @(@("py", "-3.12"), @("py", "-3"), @("python3.12"), @("python3"), @("python"))
    if ($Python) { $candidates = , @($Python) }
    foreach ($candidate in $candidates) {
        $exe = $candidate[0]
        $prefix = @($candidate | Select-Object -Skip 1)
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) {
            if ($Python) { throw "'$Python' not found." }
            continue
        }
        # The Microsoft Store "python" stub exits non-zero; ignore it and keep looking.
        $ver = & $exe @prefix -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $ver -and [version]"$ver" -ge $MinPython) { return , $candidate }
        if ($Python) { throw "'$Python' is Python $ver; $MinPython or newer is required." }
    }
    throw "Python $MinPython+ not found. Re-run with: .\tasks.ps1 install -Python C:\path\to\python.exe"
}

function Assert-PortFree {
    $busy = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($busy) {
        $name = (Get-Process -Id $busy.OwningProcess -ErrorAction SilentlyContinue).ProcessName
        throw ("Port $Port is already used by '$name' (PID $($busy.OwningProcess)). " +
            "Use another port, e.g. .\tasks.ps1 $Task -Port $($Port + 1), " +
            "or stop that process with: Stop-Process -Id $($busy.OwningProcess)")
    }
}

Push-Location $PSScriptRoot
try {
    switch ($Task) {
        "help" {
            Write-Host @"
Usage: .\tasks.ps1 <task> [-Python <path>] [-Port <n>]

  install   create .venv (Python $MinPython+) and install the app with dev extras
  migrate   alembic upgrade head
  seed      migrate, then load seed data
  dev       run with --reload on 127.0.0.1:$Port (default task)
  run       run without reload on 0.0.0.0:$Port
  test      pytest -q
  lint      ruff check + ruff format --check
  format    ruff format + ruff check --fix
"@
        }
        "install" {
            $base = @(Get-BasePython)
            Invoke-Step $base[0] (@($base | Select-Object -Skip 1) + @("-m", "venv", ".venv"))
            Invoke-Step $Py @("-m", "pip", "install", "-U", "pip")
            Invoke-Step $Py @("-m", "pip", "install", "-e", ".[dev]")
            if (-not (Test-Path ".env")) {
                Write-Host "No .env yet. Create one with: copy .env.example .env" -ForegroundColor Yellow
            }
        }
        "migrate" { Invoke-Step (Get-VenvTool "alembic") @("upgrade", "head") }
        "seed" {
            Invoke-Step (Get-VenvTool "alembic") @("upgrade", "head")
            Invoke-Step (Get-VenvTool "python") @("-m", "app.seed")
        }
        { $_ -in "dev", "run" } {
            $null = Get-VenvTool "python"
            Assert-PortFree
            $serverArgs = if ($Task -eq "dev") { @("--reload", "--host", "127.0.0.1") } else { @("--host", "0.0.0.0") }
            Write-Host "Starting on http://127.0.0.1:$Port/login" -ForegroundColor Green
            Invoke-Step $Py (@("-m", "uvicorn", "app.main:app") + $serverArgs + @("--port", "$Port"))
        }
        "test" { Invoke-Step (Get-VenvTool "python") @("-m", "pytest", "-q") }
        "lint" {
            $ruff = Get-VenvTool "ruff"
            Invoke-Step $ruff @("check", ".")
            Invoke-Step $ruff @("format", "--check", ".")
        }
        "format" {
            $ruff = Get-VenvTool "ruff"
            Invoke-Step $ruff @("format", ".")
            Invoke-Step $ruff @("check", "--fix", ".")
        }
    }
}
catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}
finally {
    Pop-Location
}
