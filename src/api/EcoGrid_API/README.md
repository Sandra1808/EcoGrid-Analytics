# EcoGrid Analytics API

API FastAPI para ingesta de datos meteorológicos y eléctricos, persistencia en Oracle y coordinación de predicción con Spring Boot.

## Requisitos

- Windows 10/11
- Python 3.11 o 3.12
- Spring Boot opcional en el puerto 8080
- Oracle Autonomous Database y wallet propios solo para persistencia real

## Arranque desde cero

Desde la raíz del repositorio:

```powershell
cd src\api\EcoGrid_API
python -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Configura `.env` localmente. Para operar sin Oracle:

```dotenv
ORACLE_ENABLED=false
HOST=127.0.0.1
PORT=8000
DATA_DIR=data/raw
```

Arranca la API:

```powershell
uvicorn src.main:app --host 127.0.0.1 --port 8000 --reload
```

## Comprobaciones

- Panel: `http://127.0.0.1:8000/`
- Estado: `http://127.0.0.1:8000/health`
- OpenAPI: `http://127.0.0.1:8000/docs`
- Métricas básicas: `http://127.0.0.1:8000/api/metrics`
- Fuentes: `http://127.0.0.1:8000/api/sources`
- Tareas: `http://127.0.0.1:8000/api/scheduler/tasks`
- Previsualización backfill: `http://127.0.0.1:8000/api/backfill/preview`

Ejemplo PowerShell:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod -Method Post http://127.0.0.1:8000/api/sources/open_meteo/execute
```

## Backfill histórico

El botón **Obtener datos desde el último registro** del panel consulta, en modo solo lectura,
la última marca temporal histórica (hasta hoy) y el conteo horario local de REE, OMIE y
Open-Meteo. Detecta días vacíos o incompletos dentro de la ventana revisada, incluidos los
días de 23/25 horas por cambios de horario, y propone únicamente esas fechas. De forma
predeterminada revisa los últimos 30 días; se puede ampliar o acotar la ventana con la fecha
inicial del panel. Si no hay días pendientes, muestra explícitamente que la fuente está al día.
La previsualización detalla las fechas del lote, peticiones, volumen estimado y límite antes de
confirmar.

Al confirmar, FastAPI procesa los días en secuencia, aplica una pausa entre peticiones y usa
los `MERGE` idempotentes del repositorio Oracle. Los errores se registran por fuente y día y
no impiden continuar con los demás tramos. El trabajo se consulta en
`GET /api/backfill/jobs/{job_id}`. Oracle debe estar configurado y habilitado; la previsualización
no escribe en la base de datos. Por defecto no se conservan los JSON intermedios.

Variables opcionales en `.env`:

- `BACKFILL_LOOKBACK_DAYS`: días de inspección por defecto cuando no se especifica fecha inicial
  (1–3650; predeterminado 30). La fecha inicial del panel reemplaza este inicio predeterminado.
- `BACKFILL_MAX_DAYS`: días máximos por fuente en una ejecución (1–60; predeterminado 30).
- `BACKFILL_REQUEST_DELAY_SECONDS`: pausa entre peticiones (0–10 segundos; predeterminado 0.5).
- `BACKFILL_SAVE_RAW`: conserva los JSON descargados en `data/raw/` (predeterminado `false`).

Los endpoints de inicio y persistencia escriben en la Oracle configurada. No los ejecutes
contra la base compartida sin autorización y verificación previa de rango.

## Coordinación

- FastAPI usa el puerto 8000 y gestiona conectores, JSON bruto, scheduler y modelo XGBoost.
- Spring Boot usa el puerto 8080 (`SPRING_PORT` en `.env`) y expone demanda histórica y recepción de predicciones.
- Oracle persiste datos fuente y predicciones; el wallet nunca debe copiarse al repositorio.
- El modelo consulta `GET /api/demanda/historica`, genera 24 horas y envía el lote a `POST /api/predicciones/lote` con `X-API-Key`.

Arranque de Spring Boot desde PowerShell usando `src\api\EcoGrid_API\.env` (sin modificar `src\api\backend`):

```powershell
# Desde src\api\EcoGrid_API:
.\scripts\start_spring_boot.ps1 -DryRun   # Valida variables requeridas sin imprimir secretos
.\scripts\start_spring_boot.ps1           # Carga .env (mapeando SPRING_PORT -> PORT) y ejecuta .\mvnw.cmd spring-boot:run
```

Comandos Oracle seguros:

```powershell
python -m oracle_store.cli --file data\raw\archivo.json --dry-run
python -m oracle_store.cli --file data\raw\archivo.json --raise-on-error
python -m oracle_store.backfill --start-date 2026-10-29 --end-date 2026-11-12
python -m oracle_store.verify --since 2026-10-28T23:00:00
```

## Seguridad operativa

No subir `.env`, wallet, certificados, contraseñas ni claves API. `FastAPI` se considera local salvo que se añada autenticación y TLS delante. El login `admin/admin` se ha eliminado porque no proporcionaba autenticación real.

Consulte `DOCUMENTACION_FINAL_API.md` y `MEJORAS_NF4.md` para arquitectura, recorrido de datos y MLOps.