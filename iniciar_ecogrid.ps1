[CmdletBinding()]
param()

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$root = $PSScriptRoot
$apiDir = Join-Path $root 'src\api\EcoGrid_API'
$envFile = Join-Path $apiDir '.env'
$python = Join-Path $apiDir '.venv\Scripts\python.exe'
$spring = Join-Path $apiDir 'scripts\start_spring_boot.ps1'
$fastapi = Join-Path $root 'start_ecogrid_api.ps1'
$dashboard = Join-Path $root 'src\script\start_dashboard.py'
$dashboardIndex = Join-Path $root 'src\dashboard\index.html'
$started = New-Object System.Collections.Generic.List[string]

function Start-Console {
    param([string]$Command)
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($Command))
    Start-Process -FilePath 'powershell.exe' -ArgumentList @(
        '-NoExit', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', $encoded
    ) | Out-Null
}

function Quote-PS {
    param([string]$Text)
    return "'" + $Text.Replace("'", "''") + "'"
}

function Wait-Http {
    param([string]$Name, [string]$Url, [int]$TimeoutSeconds)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        try {
            $response = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 3
            if ($response.StatusCode -eq 200) {
                if ($Name -eq 'Spring') {
                    $body = $response.Content | ConvertFrom-Json
                    if ($body.status -ne 'UP') { throw 'Respuesta inesperada de Spring.' }
                }
                if ($Name -eq 'FastAPI') {
                    $body = $response.Content | ConvertFrom-Json
                    if ($body.status -ne 'ok' -or $body.service -ne 'EcoGrid-Analytics-FastAPI') {
                        throw 'Respuesta inesperada de FastAPI.'
                    }
                }
                return
            }
        } catch {
            # La aplicacion puede tardar en empezar a escuchar.
        }
        Start-Sleep -Seconds 2
    } while ((Get-Date) -lt $deadline)
    throw "$Name no ha respondido en $TimeoutSeconds segundos. Revisa su ventana."
}

try {
    foreach ($path in @($envFile, $python, $spring, $fastapi, $dashboard, $dashboardIndex)) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw "Falta un archivo necesario: $path"
        }
    }

    if ([string]::IsNullOrWhiteSpace($env:JAVA_HOME) -or
        -not (Test-Path -LiteralPath (Join-Path $env:JAVA_HOME 'bin\javac.exe') -PathType Leaf)) {
        throw 'JAVA_HOME debe apuntar a la carpeta de un JDK instalado.'
    }

    $springPort = 8080
    foreach ($line in Get-Content -LiteralPath $envFile -Encoding UTF8) {
        if ($line -match '^\s*(?:export\s+)?SPRING_PORT\s*=\s*(.*?)\s*$') {
            $value = $Matches[1].Trim().Trim('"').Trim("'")
            if ($value -ne '') {
                $parsed = 0
                if (-not [int]::TryParse($value, [ref]$parsed) -or $parsed -lt 1 -or $parsed -gt 65535) {
                    throw 'SPRING_PORT no es un puerto valido.'
                }
                $springPort = $parsed
            } else {
                $springPort = 8080
            }
        }
    }

    $ports = @($springPort, 8000, 5500)
    if (($ports | Select-Object -Unique).Count -ne 3) {
        throw 'Los puertos de Spring, FastAPI y dashboard deben ser distintos.'
    }
    $listeners = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
    foreach ($port in $ports) {
        if (@($listeners | Where-Object { $_.Port -eq $port }).Count -gt 0) {
            throw "El puerto $port ya esta ocupado. Cierra el servicio que lo usa antes de continuar."
        }
    }

    Write-Host 'Comprobando configuracion de Spring...'
    & $spring -DryRun
    if ($LASTEXITCODE -ne 0) { throw 'La configuracion de Spring no ha superado la comprobacion.' }

    Write-Host 'Comprobando dependencias principales de Python...'
    & $python -c 'import fastapi, uvicorn, pandas, oracledb, apscheduler, dotenv'
    if ($LASTEXITCODE -ne 0) { throw 'Faltan dependencias de Python o no se pueden cargar.' }

    Write-Host 'Iniciando Spring...'
    Start-Console ("Set-Location {0}; & {1}" -f (Quote-PS $root), (Quote-PS $spring))
    $started.Add('Spring')
    Wait-Http 'Spring' "http://localhost:$springPort/api/health" 180
    Write-Host 'Spring responde.'

    Write-Host 'Iniciando FastAPI; sus tareas automaticas se activaran...'
    Start-Console ("Set-Location {0}; & {1}" -f (Quote-PS $root), (Quote-PS $fastapi))
    $started.Add('FastAPI')
    Wait-Http 'FastAPI' 'http://127.0.0.1:8000/health' 180
    Write-Host 'FastAPI responde.'

    Write-Host 'Iniciando dashboard...'
    Start-Console ("Set-Location {0}; & {1} {2} --no-browser" -f (Quote-PS $root), (Quote-PS $python), (Quote-PS $dashboard))
    $started.Add('Dashboard')
    Wait-Http 'Dashboard' 'http://localhost:5500/index.html' 60
    Write-Host 'Dashboard disponible en http://localhost:5500/index.html'
    Start-Process 'http://localhost:5500/index.html'
    Write-Host 'Para detenerlos, pulsa Ctrl+C en cada una de las tres ventanas.'
} catch {
    Write-Error $_.Exception.Message -ErrorAction Continue
    if ($started.Count -gt 0) {
        Write-Host ("Ventanas iniciadas: {0}. Cierralas manualmente antes de volver a intentarlo." -f ($started -join ', '))
    }
    exit 1
}
