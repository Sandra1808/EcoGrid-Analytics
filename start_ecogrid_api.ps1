[CmdletBinding()]
param(
    [switch]$RecreateVenv,
    [switch]$Reload
)

$ErrorActionPreference = 'Stop'

# Siempre partimos de la carpeta donde está este script (la raíz del repo)
$RepoRoot = $PSScriptRoot
$ApiRelPath = '.\src\api\EcoGrid_API'
$ApiPath = Join-Path $RepoRoot $ApiRelPath

if (-not (Test-Path $ApiPath)) {
    throw "No se encuentra '$ApiRelPath' desde '$RepoRoot'."
}

Set-Location $ApiPath

$venvDir = '.\.venv'
$venvPython = '.\.venv\Scripts\python.exe'
$activateScript = '.\.venv\Scripts\Activate.ps1'

# Borra .venv anterior solo si se pide con -RecreateVenv o si no existe aún
if ($RecreateVenv -and (Test-Path $venvDir)) {
    Write-Host "Eliminando entorno virtual anterior (.venv)..." -ForegroundColor Yellow
    Remove-Item -Recurse -Force $venvDir
}

if (-not (Test-Path $venvPython)) {
    if (Test-Path $venvDir) {
        throw "Existe .venv, pero falta su python.exe. Revisalo antes de continuar."
    }

    Write-Host "Creando entorno virtual (.venv)..." -ForegroundColor Cyan
    python -m venv .venv

    if ($LASTEXITCODE -ne 0) {
        throw "No se pudo crear el entorno virtual."
    }

    Write-Host "Instalando dependencias..." -ForegroundColor Cyan
    & $venvPython -m pip install -r .\requirements.txt

    if ($LASTEXITCODE -ne 0) {
        throw "No se pudieron instalar las dependencias."
    }
}

Write-Host "Levantando Uvicorn (EcoGrid_API) en http://127.0.0.1:8000 ..." -ForegroundColor Green

$uvicornArgs = @('-m', 'uvicorn', 'src.main:app', '--host', '127.0.0.1', '--port', '8000')
if ($Reload) {
    $uvicornArgs += '--reload'
}

& $venvPython @uvicornArgs