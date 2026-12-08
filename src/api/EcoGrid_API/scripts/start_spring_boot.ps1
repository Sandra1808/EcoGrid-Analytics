<#
.SYNOPSIS
    Carga variables desde src\api\EcoGrid_API\.env sin exponer secretos y arranca el backend Spring Boot.
.DESCRIPTION
    Spring Boot no carga archivos .env de forma nativa. Este script lee EcoGrid_API\.env,
    aplica respaldos seguros desde las variables equivalentes de EcoGrid_API cuando procede
    (ORACLE_USER -> DB_USERNAME, ORACLE_PASSWORD -> DB_PASSWORD, ORACLE_WALLET_DIR -> TNS_ADMIN,
    ORACLE_DSN -> DB_URL, SPRING_PREDICTIONS_API_KEY -> PREDICTIONS_API_KEY), evita que el
    PORT=8000 de FastAPI colisione con Spring Boot usando SPRING_PORT (por defecto 8080),
    y ejecuta .\mvnw.cmd spring-boot:run en src\api\backend sin modificar dicho directorio.
.PARAMETER EnvFile
    Ruta al archivo .env de EcoGrid_API (por defecto: ..\.env respecto a este script).
.PARAMETER BackendDir
    Ruta al directorio del backend Spring Boot (por defecto: ..\..\backend).
.PARAMETER DryRun
    Valida la presencia de variables requeridas sin imprimir valores secretos ni arrancar Spring Boot.
#>
[CmdletBinding()]
param(
    [string]$EnvFile = "",
    [string]$BackendDir = "",
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$apiRoot = Split-Path -Parent $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($EnvFile)) {
    $EnvFile = Join-Path $apiRoot ".env"
}
if ([string]::IsNullOrWhiteSpace($BackendDir)) {
    $BackendDir = Join-Path (Split-Path -Parent $apiRoot) "backend"
}

function Test-IsPlaceholder {
    param([string]$Value)
    if ([string]::IsNullOrWhiteSpace($Value)) {
        return $true
    }
    $trimmed = $Value.Trim()
    return ($trimmed -match '^<[^>]+>$' -or $trimmed -match 'jdbc:oracle:thin:@<[^>]+>$')
}

function Read-DotEnvMap {
    param([string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
        throw "No se encuentra el archivo .env en '$Path'. Copia .env.example a .env y configúralo localmente."
    }

    $map = @{}
    foreach ($rawLine in Get-Content -LiteralPath $Path -Encoding UTF8) {
        $line = $rawLine.Trim()
        if ([string]::IsNullOrWhiteSpace($line) -or $line.StartsWith("#")) {
            continue
        }
        if ($line.StartsWith("export ")) {
            $line = $line.Substring(7).TrimStart()
        }
        $eqIndex = $line.IndexOf("=")
        if ($eqIndex -lt 1) {
            continue
        }

        $key = $line.Substring(0, $eqIndex).Trim()
        $val = $line.Substring($eqIndex + 1).Trim()
        if ($val.Length -ge 2) {
            if (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'"))) {
                $val = $val.Substring(1, $val.Length - 2)
            }
        }
        $map[$key] = $val
    }
    return $map
}

$envMap = Read-DotEnvMap -Path $EnvFile

# Respaldos automáticos desde variables equivalentes de EcoGrid_API si las de Spring Boot están vacías
if ((Test-IsPlaceholder ($envMap["DB_USERNAME"])) -and -not (Test-IsPlaceholder ($envMap["ORACLE_USER"]))) {
    $envMap["DB_USERNAME"] = $envMap["ORACLE_USER"]
}
if ((Test-IsPlaceholder ($envMap["DB_PASSWORD"])) -and -not (Test-IsPlaceholder ($envMap["ORACLE_PASSWORD"]))) {
    $envMap["DB_PASSWORD"] = $envMap["ORACLE_PASSWORD"]
}
if ((Test-IsPlaceholder ($envMap["TNS_ADMIN"])) -and -not (Test-IsPlaceholder ($envMap["ORACLE_WALLET_DIR"]))) {
    $envMap["TNS_ADMIN"] = $envMap["ORACLE_WALLET_DIR"]
}
if ((Test-IsPlaceholder ($envMap["DB_URL"])) -and -not (Test-IsPlaceholder ($envMap["ORACLE_DSN"]))) {
    $envMap["DB_URL"] = "jdbc:oracle:thin:@" + $envMap["ORACLE_DSN"].Trim()
}
if ((Test-IsPlaceholder ($envMap["PREDICTIONS_API_KEY"])) -and -not (Test-IsPlaceholder ($envMap["SPRING_PREDICTIONS_API_KEY"]))) {
    $envMap["PREDICTIONS_API_KEY"] = $envMap["SPRING_PREDICTIONS_API_KEY"]
}

$springPortRaw = $envMap["SPRING_PORT"]
if ([string]::IsNullOrWhiteSpace($springPortRaw)) {
    $springPortRaw = "8080"
}
$springPort = 0
if (-not [int]::TryParse($springPortRaw, [ref]$springPort) -or $springPort -lt 1 -or $springPort -gt 65535) {
    throw "SPRING_PORT debe ser un puerto válido entre 1 y 65535."
}

$requiredVars = @(
    "DB_URL",
    "DB_USERNAME",
    "DB_PASSWORD",
    "TNS_ADMIN",
    "PREDICTIONS_API_KEY",
    "TENANT_CIF"
)

$missingOrPlaceholder = @()
foreach ($varName in $requiredVars) {
    $val = $envMap[$varName]
    if (Test-IsPlaceholder $val) {
        $missingOrPlaceholder += $varName
    }
}

$walletDirExists = $false
if (-not (Test-IsPlaceholder ($envMap["TNS_ADMIN"]))) {
    $walletDirExists = Test-Path -LiteralPath $envMap["TNS_ADMIN"] -PathType Container
}

$apiKeysAligned = $false
if (-not (Test-IsPlaceholder ($envMap["PREDICTIONS_API_KEY"])) -and -not (Test-IsPlaceholder ($envMap["SPRING_PREDICTIONS_API_KEY"]))) {
    $apiKeysAligned = ($envMap["PREDICTIONS_API_KEY"] -ceq $envMap["SPRING_PREDICTIONS_API_KEY"])
}

if ($DryRun) {
    Write-Host "Comprobación sin secretos (DryRun) para Spring Boot:"
    Write-Host ("  SPRING_PORT -> {0} (se exportará como PORT solo para Spring Boot)" -f $springPort)
    foreach ($varName in $requiredVars) {
        $status = if (Test-IsPlaceholder ($envMap[$varName])) { "FALTA/PLACEHOLDER" } else { "OK" }
        Write-Host ("  {0}: {1}" -f $varName, $status)
    }
    Write-Host ("  TNS_ADMIN directorio existente: {0}" -f ($(if ($walletDirExists) { "OK" } else { "NO" })))
    Write-Host ("  PREDICTIONS_API_KEY == SPRING_PREDICTIONS_API_KEY: {0}" -f ($(if ($apiKeysAligned) { "OK" } else { "NO/INCOMPLETA" })))
    if ($missingOrPlaceholder.Count -gt 0 -or -not $walletDirExists) {
        exit 1
    }
    exit 0
}

if ($missingOrPlaceholder.Count -gt 0) {
    throw ("Faltan variables obligatorias (o siguen con placeholder) en .env: " + ($missingOrPlaceholder -join ", "))
}
if (-not $walletDirExists) {
    throw "TNS_ADMIN no apunta a un directorio de wallet existente."
}
if (-not $apiKeysAligned) {
    Write-Warning "PREDICTIONS_API_KEY y SPRING_PREDICTIONS_API_KEY no coinciden o una está vacía."
}

$mvnwPath = Join-Path $BackendDir "mvnw.cmd"
if (-not (Test-Path -LiteralPath $mvnwPath -PathType Leaf)) {
    throw "No se encuentra mvnw.cmd en '$BackendDir'."
}

$previousEnv = @{}
$keysToExport = @("DB_URL", "DB_USERNAME", "DB_PASSWORD", "TNS_ADMIN", "PREDICTIONS_API_KEY", "TENANT_CIF", "PORT")

foreach ($key in $keysToExport) {
    $existing = Get-Item -Path ("Env:" + $key) -ErrorAction SilentlyContinue
    if ($null -ne $existing) {
        $previousEnv[$key] = $existing.Value
    } else {
        $previousEnv[$key] = $null
    }
}

try {
    Set-Item -Path "Env:DB_URL" -Value $envMap["DB_URL"]
    Set-Item -Path "Env:DB_USERNAME" -Value $envMap["DB_USERNAME"]
    Set-Item -Path "Env:DB_PASSWORD" -Value $envMap["DB_PASSWORD"]
    Set-Item -Path "Env:TNS_ADMIN" -Value $envMap["TNS_ADMIN"]
    Set-Item -Path "Env:PREDICTIONS_API_KEY" -Value $envMap["PREDICTIONS_API_KEY"]
    Set-Item -Path "Env:TENANT_CIF" -Value $envMap["TENANT_CIF"]
    # Evita que PORT=8000 de FastAPI colisione con Spring Boot
    Set-Item -Path "Env:PORT" -Value ([string]$springPort)

    Write-Host ("Iniciando Spring Boot en el puerto {0} usando credenciales de EcoGrid_API\.env..." -f $springPort)
    Push-Location $BackendDir
    try {
        & $mvnwPath spring-boot:run
        exit $LASTEXITCODE
    } finally {
        Pop-Location
    }
} finally {
    foreach ($key in $keysToExport) {
        if ($null -eq $previousEnv[$key]) {
            Remove-Item -Path ("Env:" + $key) -ErrorAction SilentlyContinue
        } else {
            Set-Item -Path ("Env:" + $key) -Value $previousEnv[$key]
        }
    }
}
