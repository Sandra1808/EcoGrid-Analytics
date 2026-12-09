"""
Punto de entrada principal de la aplicación FastAPI EcoGrid Analytics.
Expone la interfaz web Jinja2, endpoints REST de ingesta y módulo planificador (APScheduler).
"""

from pathlib import Path
from typing import Optional, Dict, Any, List
from fastapi import FastAPI, Request, HTTPException, Query, BackgroundTasks
from fastapi.responses import HTMLResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
import logging
import os
import time
from datetime import date, datetime, timezone
from threading import Lock
from uuid import uuid4

from src.config.settings import BASE_DIR, DATA_RAW_DIR, HOST, PORT, ESIOS_API_TOKEN
from src.services.ingestion_service import IngestionService
from src.services.scheduler_service import SchedulerService
from src.services.backfill_service import BackfillService

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("EcoGrid.API")

EXECUTION_METRICS: Dict[str, Any] = {
    "started_at": datetime.now(timezone.utc).isoformat(),
    "requests": 0,
    "executions": 0,
    "execution_failures": 0,
}

app = FastAPI(
    title="EcoGrid Analytics API",
    description="Panel y API gestora de ingesta de datos meteorológicos y energéticos (Open-Meteo, OMIE, REE/ESIOS) con Automatizador de Tareas",
    version="1.1.0"
)

# Configuración de rutas estáticas y plantillas Jinja2
STATIC_DIR = BASE_DIR / "src" / "static"
TEMPLATES_DIR = BASE_DIR / "src" / "templates"

STATIC_DIR.mkdir(parents=True, exist_ok=True)
TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# Instancias globales de servicios
ingestion_service = IngestionService(raw_dir=DATA_RAW_DIR)
scheduler_service = SchedulerService(
    config_path=BASE_DIR / "config" / "tasks.yaml",
    raw_dir=DATA_RAW_DIR
)

# Modelos Pydantic para peticiones
class ToggleSourceRequest(BaseModel):
    active: Optional[bool] = None

class ToggleTaskRequest(BaseModel):
    enabled: Optional[bool] = None

class UpdateTaskRequest(BaseModel):
    interval_minutes: int

class BackfillRequest(BaseModel):
    start_date: Optional[date] = None
    save_raw: Optional[bool] = None

BACKFILL_JOBS: Dict[str, Dict[str, Any]] = {}
BACKFILL_LOCK = Lock()
ACTIVE_BACKFILL_JOB: Optional[str] = None


def _run_backfill_job(job_id: str, start_date: Optional[date], save_raw: Optional[bool]) -> None:
    """Ejecuta el backfill fuera de la petición HTTP y conserva su estado."""
    global ACTIVE_BACKFILL_JOB
    with BACKFILL_LOCK:
        BACKFILL_JOBS[job_id]["status"] = "running"
        BACKFILL_JOBS[job_id]["started_at"] = datetime.now(timezone.utc).isoformat()

    def update_progress(progress: Dict[str, Any]) -> None:
        with BACKFILL_LOCK:
            BACKFILL_JOBS[job_id].update(progress)

    try:
        summary = BackfillService().run(
            start_date=start_date,
            save_raw=save_raw,
            progress_callback=update_progress,
        )
        with BACKFILL_LOCK:
            BACKFILL_JOBS[job_id].update(summary)
            BACKFILL_JOBS[job_id]["status"] = summary["status"]
    except Exception as exc:
        logger.exception("Falló el trabajo de backfill %s", job_id)
        with BACKFILL_LOCK:
            BACKFILL_JOBS[job_id].update(
                {
                    "status": "failed",
                    "error": str(exc)[:500],
                }
            )
    finally:
        with BACKFILL_LOCK:
            if ACTIVE_BACKFILL_JOB == job_id:
                ACTIVE_BACKFILL_JOB = None


# Ciclo de vida del planificador en segundo plano
@app.on_event("startup")
async def startup_event():
    """Inicia el motor planificador en segundo plano al arrancar la app."""
    scheduler_service.start()

@app.on_event("shutdown")
async def shutdown_event():
    """Detiene el motor planificador limpiamente al detener la app."""
    scheduler_service.stop()

# --- Rutas de Vista HTML ---

@app.get("/", response_class=HTMLResponse)
async def dashboard_page(request: Request):
    """Renderiza el panel de control web principal de EcoGrid."""
    sources = ingestion_service.get_sources()
    raw_files = ingestion_service.list_raw_files()
    total_size = sum(f["size_bytes"] for f in raw_files)
    scheduled_tasks = scheduler_service.get_tasks()
    scheduler_status = scheduler_service.get_scheduler_status()
    
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "sources": sources,
            "raw_files": raw_files,
            "total_files": len(raw_files),
            "total_size_formatted": ingestion_service._format_size(total_size),
            "esios_token_configured": bool(ESIOS_API_TOKEN and ESIOS_API_TOKEN != "tu_token_aqui"),
            "scheduled_tasks": scheduled_tasks,
            "scheduler_status": scheduler_status
        }
    )

# --- Endpoints REST API de Ingesta Manual (Existentes e Intactos) ---

@app.get("/api/sources")
async def get_sources():
    """Retorna el catálogo completo de fuentes y su estado actual."""
    return {"sources": ingestion_service.get_sources()}

@app.post("/api/sources/{source_id}/toggle")
async def toggle_source(source_id: str, payload: Optional[ToggleSourceRequest] = None):
    """Activa o desactiva dinámicamente un origen de datos."""
    try:
        active_val = payload.active if payload else None
        updated = ingestion_service.toggle_source(source_id, active_val)
        return {
            "success": True,
            "message": f"Fuente '{source_id}' {'activada' if updated['active'] else 'desactivada'}",
            "source": updated
        }
    except ValueError:
        raise HTTPException(status_code=404, detail="Origen de datos no encontrado")

@app.post("/api/sources/{source_id}/execute")
async def execute_source(source_id: str):
    """Ejecuta la ingesta manual de una fuente específica y guarda el archivo bruto."""
    EXECUTION_METRICS["executions"] += 1
    try:
        result = ingestion_service.execute_source(source_id)
        if not result.get("success"):
            EXECUTION_METRICS["execution_failures"] += 1
            logger.warning("Ingesta fallida para %s: %s", source_id, result.get("error", "sin detalle")[:300])
        return {"success": result["success"], "result": result}
    except ValueError:
        raise HTTPException(status_code=404, detail="Origen de datos no encontrado")
    except Exception:
        EXECUTION_METRICS["execution_failures"] += 1
        logger.exception("Error interno ejecutando la fuente %s", source_id)
        raise HTTPException(status_code=500, detail="No se pudo completar la ingesta")

@app.post("/api/ingestion/execute-active")
async def execute_active_sources():
    """Ejecuta simultáneamente los orígenes marcados como activos."""
    EXECUTION_METRICS["executions"] += 1
    try:
        results = ingestion_service.execute_active_sources()
        success_count = sum(1 for r in results if r.get("success"))
        EXECUTION_METRICS["execution_failures"] += len(results) - success_count
        return {"success": True, "total_executed": len(results), "total_success": success_count, "results": results}
    except Exception:
        EXECUTION_METRICS["execution_failures"] += 1
        logger.exception("Error interno ejecutando las fuentes activas")
        raise HTTPException(status_code=500, detail="No se pudo completar la ingesta activa")

@app.get("/api/backfill/preview")
async def preview_backfill(
    desde: Optional[date] = Query(None),
    save_raw: Optional[bool] = Query(None),
):
    """Previsualiza rangos y estimaciones; solo consulta Oracle."""
    try:
        return BackfillService().preview(start_date=desde, save_raw=save_raw)
    except Exception:
        logger.exception("No se pudo previsualizar el backfill")
        raise HTTPException(status_code=503, detail="No se pudo consultar el estado de Oracle")

@app.post("/api/backfill", status_code=202)
async def start_backfill(payload: BackfillRequest, background_tasks: BackgroundTasks):
    """Valida la previsualización y programa un único backfill secuencial."""
    global ACTIVE_BACKFILL_JOB
    service = BackfillService()
    try:
        preview = service.preview(
            start_date=payload.start_date,
            save_raw=payload.save_raw,
        )
    except Exception:
        logger.exception("No se pudo validar el backfill")
        raise HTTPException(status_code=503, detail="No se pudo consultar el estado de Oracle")

    if not preview.get("ready"):
        raise HTTPException(status_code=422, detail=preview.get("message", "Backfill no disponible"))
    if not preview.get("estimated_requests"):
        raise HTTPException(status_code=409, detail="No hay días pendientes para descargar")

    with BACKFILL_LOCK:
        if ACTIVE_BACKFILL_JOB is not None:
            raise HTTPException(status_code=409, detail="Ya hay un backfill en ejecución")
        job_id = uuid4().hex
        ACTIVE_BACKFILL_JOB = job_id
        BACKFILL_JOBS[job_id] = {
            "job_id": job_id,
            "status": "queued",
            "processed_chunks": 0,
            "total_chunks": preview["estimated_requests"],
            "current_source": None,
            "current_date": None,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        background_tasks.add_task(
            _run_backfill_job,
            job_id,
            payload.start_date,
            payload.save_raw,
        )
    return {"job_id": job_id, "status": "queued", "total_chunks": preview["estimated_requests"]}

@app.get("/api/backfill/jobs/{job_id}")
async def get_backfill_job(job_id: str):
    """Devuelve estado y resumen de un trabajo de backfill."""
    with BACKFILL_LOCK:
        job = BACKFILL_JOBS.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Trabajo de backfill no encontrado")
        return dict(job)

@app.get("/api/raw-files")
async def list_raw_files():
    """Lista todos los archivos guardados en data/raw/ con sus metadatos."""
    files = ingestion_service.list_raw_files()
    total_size = sum(f["size_bytes"] for f in files)
    return {
        "total_files": len(files),
        "total_size_bytes": total_size,
        "total_size_formatted": ingestion_service._format_size(total_size),
        "files": files
    }

@app.get("/api/raw-files/{filename}")
async def get_raw_file(filename: str):
    """Obtiene el contenido y resumen del archivo bruto para previsualización."""
    try:
        data = ingestion_service.get_raw_file_content(filename)
        return data
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Archivo no encontrado")
    except Exception:
        logger.exception("Error interno leyendo un archivo bruto")
        raise HTTPException(status_code=500, detail="No se pudo leer el archivo")

@app.get("/api/raw-files/{filename}/download")
async def download_raw_file(filename: str):
    """Descarga el archivo físico en bruto."""
    safe_name = Path(filename).name
    file_path = DATA_RAW_DIR / safe_name
    if not file_path.exists() or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Archivo no encontrado")
    
    media_type = "application/json" if safe_name.endswith(".json") else "text/plain"
    return FileResponse(path=str(file_path), filename=safe_name, media_type=media_type)

@app.delete("/api/raw-files/{filename}")
async def delete_raw_file(filename: str):
    """Elimina un archivo bruto de data/raw/."""
    try:
        deleted = ingestion_service.delete_raw_file(filename)
        if not deleted:
            raise HTTPException(status_code=404, detail="Archivo no encontrado")
        return {"success": True, "message": f"Archivo '{filename}' eliminado"}
    except HTTPException:
        raise
    except Exception:
        logger.exception("Error interno eliminando un archivo bruto")
        raise HTTPException(status_code=500, detail="No se pudo eliminar el archivo")

@app.get("/api/stats")
async def get_stats():
    """Retorna estadísticas globales para el panel."""
    sources = ingestion_service.get_sources()
    raw_files = ingestion_service.list_raw_files()
    total_size = sum(f["size_bytes"] for f in raw_files)
    active_sources_count = sum(1 for s in sources if s["active"])
    
    return {
        "total_sources": len(sources),
        "active_sources": active_sources_count,
        "total_raw_files": len(raw_files),
        "total_size_bytes": total_size,
        "total_size_formatted": ingestion_service._format_size(total_size),
        "esios_token_configured": bool(ESIOS_API_TOKEN and ESIOS_API_TOKEN != "tu_token_aqui"),
        "scheduler": scheduler_service.get_scheduler_status()
    }

# --- Nuevos Endpoints Complementarios del Automatizador (APScheduler) ---

@app.get("/api/scheduler/tasks")
async def get_scheduled_tasks():
    """Retorna la lista completa de tareas programadas con sus intervalos y próximas ejecuciones."""
    return {
        "status": scheduler_service.get_scheduler_status(),
        "tasks": scheduler_service.get_tasks()
    }

@app.post("/api/scheduler/tasks/{task_id}/toggle")
async def toggle_scheduled_task(task_id: str, payload: Optional[ToggleTaskRequest] = None):
    """Activa o desactiva dinámicamente una tarea programada."""
    try:
        enabled_val = payload.enabled if payload else None
        updated = scheduler_service.toggle_task(task_id, enabled_val)
        return {"success": True, "message": f"Tarea '{task_id}' {'activada' if updated['enabled'] else 'desactivada'}", "task": updated}
    except ValueError:
        raise HTTPException(status_code=404, detail="Tarea programada no encontrada")
    except Exception:
        logger.exception("Error interno cambiando una tarea programada")
        raise HTTPException(status_code=500, detail="No se pudo cambiar el estado de la tarea")

@app.post("/api/scheduler/tasks/{task_id}/update")
async def update_scheduled_task(task_id: str, payload: UpdateTaskRequest):
    """Modifica la frecuencia en minutos de una tarea programada."""
    if payload.interval_minutes < 1:
        raise HTTPException(status_code=400, detail="El intervalo debe ser mayor que cero")
    try:
        updated = scheduler_service.update_task_interval(task_id, payload.interval_minutes)
        return {"success": True, "message": f"Frecuencia de '{task_id}' actualizada", "task": updated}
    except ValueError:
        raise HTTPException(status_code=404, detail="Tarea programada no encontrada")
    except Exception:
        logger.exception("Error interno actualizando una tarea programada")
        raise HTTPException(status_code=500, detail="No se pudo actualizar la tarea")

@app.post("/api/scheduler/tasks/{task_id}/execute")
async def execute_scheduled_task_now(task_id: str):
    """Dispara inmediatamente la ejecución manual de una tarea programada."""
    EXECUTION_METRICS["executions"] += 1
    try:
        result = scheduler_service.execute_task_now(task_id)
        if not result.get("success"):
            EXECUTION_METRICS["execution_failures"] += 1
        return {"success": result["success"], "result": result}
    except ValueError:
        raise HTTPException(status_code=404, detail="Tarea programada no encontrada")
    except Exception:
        EXECUTION_METRICS["execution_failures"] += 1
        logger.exception("Error interno ejecutando una tarea programada")
        raise HTTPException(status_code=500, detail="No se pudo ejecutar la tarea")

@app.get("/api/scheduler/config-yaml")
async def get_scheduler_config_yaml():
    """Retorna el contenido en bruto de tasks.yaml para inspección técnica."""
    yaml_path = BASE_DIR / "config" / "tasks.yaml"
    if yaml_path.exists():
        return {"content": yaml_path.read_text(encoding="utf-8")}
    return {"content": ""}

@app.middleware("http")
async def log_requests(request: Request, call_next):
    EXECUTION_METRICS["requests"] += 1
    started = time.perf_counter()
    try:
        response = await call_next(request)
        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        logger.info("%s %s -> %s (%.2f ms)", request.method, request.url.path, response.status_code, elapsed_ms)
        return response
    except Exception:
        logger.exception("Excepción no controlada en %s %s", request.method, request.url.path)
        raise

@app.get("/health")
async def health():
    """Estado básico operativo de FastAPI y del scheduler."""
    return {
        "status": "ok",
        "service": "EcoGrid-Analytics-FastAPI",
        "version": app.version,
        "utc": datetime.now(timezone.utc).isoformat(),
        "scheduler": scheduler_service.get_scheduler_status(),
        "oracle_enabled": os.getenv("ORACLE_ENABLED", "false").strip().lower() in {"1", "true", "yes", "si", "on"},
    }

@app.get("/api/health")
async def api_health():
    """Alias explícito para comprobaciones automáticas y documentación."""
    return await health()

@app.get("/api/metrics")
async def metrics():
    """Métricas básicas en memoria; se reinician al reiniciar el proceso."""
    return {**EXECUTION_METRICS, "utc": datetime.now(timezone.utc).isoformat()}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("src.main:app", host=HOST, port=PORT, reload=True)
