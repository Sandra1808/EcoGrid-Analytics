"""Previsualización y ejecución controlada del backfill de las tres fuentes."""

from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Callable, Dict, Optional
import json
import os
import time as time_module
import uuid

from oracle_store.config import OracleConfig
from oracle_store.connection import connect_oracle, verify_schema
from oracle_store.service import persist_to_oracle
from src.config.settings import DATA_RAW_DIR
from src.connectors.meteo_client import OpenMeteoClient
from src.connectors.omie_client import OMIEClient
from src.connectors.ree_client import REEClient
from oracle_store.transformers import SOURCE_OMIE, SOURCE_OPEN_METEO, SOURCE_REE


SOURCE_ORDER = (SOURCE_REE, SOURCE_OMIE, SOURCE_OPEN_METEO)
SOURCE_NAMES = {
    SOURCE_REE: "REE",
    SOURCE_OMIE: "OMIE",
    SOURCE_OPEN_METEO: "Open-Meteo",
}
LATEST_TIMESTAMP_SQL = {
    SOURCE_REE: """
        SELECT MAX(t.fecHora)
        FROM DemandaGeneracionREE d
        JOIN TiempoHorario t ON t.idTiempo = d.idTiempo
        JOIN ComunidadAutonoma c ON c.idCCAA = d.idCCAA
        WHERE c.codIne = :codine
    """,
    SOURCE_OMIE: """
        SELECT MAX(t.fecHora)
        FROM PreciosMercadoOmie p
        JOIN TiempoHorario t ON t.idTiempo = p.idTiempo
        WHERE p.tipMercado = 'diario'
    """,
    SOURCE_OPEN_METEO: """
        SELECT MAX(t.fecHora)
        FROM Meteorologia m
        JOIN TiempoHorario t ON t.idTiempo = m.idTiempo
        JOIN ComunidadAutonoma c ON c.idCCAA = m.idCCAA
        WHERE c.codIne = :codine
    """,
}
FALLBACK_BYTES_PER_REQUEST = {
    SOURCE_REE: 250_000,
    SOURCE_OMIE: 20_000,
    SOURCE_OPEN_METEO: 40_000,
}
MAX_ALLOWED_DAYS = 60


class BackfillNotReady(RuntimeError):
    """Configuración o estado de Oracle que impide iniciar el backfill."""


def _positive_int(name: str, default: int, maximum: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} debe ser un entero entre 1 y {maximum}.") from exc
    if value < 1 or value > maximum:
        raise ValueError(f"{name} debe ser un entero entre 1 y {maximum}.")
    return value


def _request_delay() -> float:
    raw = os.getenv("BACKFILL_REQUEST_DELAY_SECONDS", "0.5")
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("BACKFILL_REQUEST_DELAY_SECONDS debe ser un número entre 0 y 10.") from exc
    if value < 0 or value > 10:
        raise ValueError("BACKFILL_REQUEST_DELAY_SECONDS debe ser un número entre 0 y 10.")
    return value


def _parse_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "si", "sí", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} debe ser true o false.")


def _as_local_date(value: Any, calendar_tz: Any) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(calendar_tz).date()
    if isinstance(value, date):
        return value
    raise TypeError("Oracle devolvió un tipo inesperado para la fecha máxima.")


def _iso_timestamp(value: Any) -> Optional[str]:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def get_latest_timestamps(config: OracleConfig) -> Dict[str, Optional[datetime]]:
    """Lee las máximas fechas almacenadas; ejecuta únicamente consultas SELECT."""
    issue = config.readiness_issue()
    if issue is not None:
        raise BackfillNotReady(f"Oracle no está listo para backfill: {issue}")

    connection = connect_oracle(config)
    try:
        verify_schema(connection, config)
        latest: Dict[str, Optional[datetime]] = {}
        with connection.cursor() as cursor:
            for source in SOURCE_ORDER:
                if source == SOURCE_REE:
                    cursor.execute(
                        LATEST_TIMESTAMP_SQL[source],
                        {"codine": config.nacional_ccaa_codine},
                    )
                elif source == SOURCE_OPEN_METEO:
                    cursor.execute(
                        LATEST_TIMESTAMP_SQL[source],
                        {"codine": config.meteo_ccaa_codine},
                    )
                else:
                    cursor.execute(LATEST_TIMESTAMP_SQL[source])
                row = cursor.fetchone()
                latest[source] = row[0] if row else None
        return latest
    finally:
        connection.close()


def _estimate_request_bytes(raw_dir: Path, source: str) -> int:
    files = sorted(
        raw_dir.glob(f"{source}_*.json"),
        key=lambda item: item.stat().st_mtime,
        reverse=True,
    )[:20]
    sizes = [item.stat().st_size for item in files if item.is_file()]
    if not sizes:
        return FALLBACK_BYTES_PER_REQUEST[source]
    return max(1, int(sum(sizes) / len(sizes)))


def build_backfill_plan(
    latest_by_source: Dict[str, Optional[datetime]],
    start_date: Optional[date],
    end_date: date,
    calendar_tz: Any,
    max_days: int,
    raw_dir: Path,
    save_raw: bool,
) -> Dict[str, Any]:
    """Calcula ventanas diarias inclusivas y estimaciones sin efectuar descargas."""
    sources: Dict[str, Any] = {}
    total_requests = 0
    total_download_bytes = 0
    total_files = 0
    any_requires_date = False
    any_exceeds_limit = False

    for source in SOURCE_ORDER:
        last_saved = latest_by_source.get(source)
        resolved_start = start_date or _as_local_date(last_saved, calendar_tz)
        needs_start_date = resolved_start is None
        if needs_start_date:
            any_requires_date = True
        days = (
            max(0, (end_date - resolved_start).days + 1)
            if resolved_start is not None
            else 0
        )
        exceeds_limit = days > max_days
        any_exceeds_limit = any_exceeds_limit or exceeds_limit
        requests = days
        average_bytes = _estimate_request_bytes(raw_dir, source)
        download_bytes = requests * average_bytes
        file_count = requests if save_raw else 0
        total_requests += requests
        total_download_bytes += download_bytes
        total_files += file_count

        sources[source] = {
            "name": SOURCE_NAMES[source],
            "last_saved_at": _iso_timestamp(last_saved),
            "start_date": resolved_start.isoformat() if resolved_start else None,
            "end_date": end_date.isoformat(),
            "days": days,
            "estimated_requests": requests,
            "estimated_files": file_count,
            "estimated_download_bytes": download_bytes,
            "estimated_average_bytes_per_request": average_bytes,
            "needs_start_date": needs_start_date,
            "exceeds_limit": exceeds_limit,
            "up_to_date": resolved_start is not None and days == 0,
        }

    delay = _request_delay()
    estimated_duration_seconds = total_requests * (5.0 + delay)
    ready = not any_requires_date and not any_exceeds_limit
    if total_requests == 0 and ready:
        message = "No hay días pendientes para descargar."
    elif any_requires_date:
        message = "Indica una fecha inicial para cada fuente que aún no tiene registros."
    elif any_exceeds_limit:
        message = (
            f"El intervalo supera el máximo de {max_days} días por ejecución. "
            "Acota la fecha inicial."
        )
    else:
        message = "Previsualización lista."

    return {
        "ready": ready,
        "message": message,
        "calendar_timezone": getattr(calendar_tz, "key", str(calendar_tz)),
        "start_date_override": start_date.isoformat() if start_date else None,
        "end_date": end_date.isoformat(),
        "max_days": max_days,
        "save_raw": save_raw,
        "sources": sources,
        "estimated_requests": total_requests,
        "estimated_files": total_files,
        "estimated_download_bytes": total_download_bytes,
        "estimated_download_kb": round(total_download_bytes / 1024, 1),
        "estimated_duration_seconds": round(estimated_duration_seconds, 1),
        "warning": (
            f"El límite es {max_days} días por fuente y ejecución."
            if any_exceeds_limit
            else None
        ),
    }


class BackfillService:
    """Ejecuta un backfill por días y conserva el progreso para la API web."""

    def __init__(
        self,
        config: Optional[OracleConfig] = None,
        raw_dir: Path = DATA_RAW_DIR,
        latest_provider: Optional[Callable[[OracleConfig], Dict[str, Optional[datetime]]]] = None,
        persist_fn: Optional[Callable[..., Any]] = None,
        client_factory: Optional[Callable[[], Dict[str, Any]]] = None,
        sleep_fn: Callable[[float], None] = time_module.sleep,
        today_fn: Optional[Callable[[Any], date]] = None,
    ):
        self.config = config
        self.raw_dir = Path(raw_dir)
        self.latest_provider = latest_provider or get_latest_timestamps
        self.persist_fn = persist_fn or persist_to_oracle
        self.client_factory = client_factory or self._default_clients
        self.sleep_fn = sleep_fn
        self.today_fn = today_fn or (
            lambda tz: datetime.now(timezone.utc).astimezone(tz).date()
        )

    @staticmethod
    def _default_clients() -> Dict[str, Any]:
        return {
            SOURCE_REE: REEClient(token=""),
            SOURCE_OMIE: OMIEClient(),
            SOURCE_OPEN_METEO: OpenMeteoClient(),
        }

    def _options(self, save_raw: Optional[bool]) -> tuple[int, float, bool]:
        max_days = _positive_int("BACKFILL_MAX_DAYS", 30, MAX_ALLOWED_DAYS)
        delay = _request_delay()
        raw_setting = _parse_bool("BACKFILL_SAVE_RAW", False)
        return max_days, delay, raw_setting if save_raw is None else save_raw

    def preview(
        self,
        start_date: Optional[date] = None,
        save_raw: Optional[bool] = None,
    ) -> Dict[str, Any]:
        config = self.config or OracleConfig.from_env()
        issue = config.readiness_issue()
        if issue is not None:
            return {
                "ready": False,
                "oracle_enabled": config.enabled,
                "message": f"Backfill no disponible: {issue}.",
                "sources": {},
            }

        max_days, _, keep_raw = self._options(save_raw)
        latest = self.latest_provider(config)
        plan = build_backfill_plan(
            latest_by_source=latest,
            start_date=start_date,
            end_date=self.today_fn(config.calendar_tz),
            calendar_tz=config.calendar_tz,
            max_days=max_days,
            raw_dir=self.raw_dir,
            save_raw=keep_raw,
        )
        plan["oracle_enabled"] = True
        return plan

    def run(
        self,
        start_date: Optional[date] = None,
        save_raw: Optional[bool] = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        started = time_module.monotonic()
        config = self.config or OracleConfig.from_env()
        issue = config.readiness_issue()
        if issue is not None:
            raise BackfillNotReady(f"Oracle no está listo para backfill: {issue}")

        max_days, delay, keep_raw = self._options(save_raw)
        latest = self.latest_provider(config)
        plan = build_backfill_plan(
            latest_by_source=latest,
            start_date=start_date,
            end_date=self.today_fn(config.calendar_tz),
            calendar_tz=config.calendar_tz,
            max_days=max_days,
            raw_dir=self.raw_dir,
            save_raw=keep_raw,
        )
        if not plan["ready"]:
            raise ValueError(plan["message"])
        if plan["estimated_requests"] == 0:
            raise ValueError("No hay días pendientes para descargar.")

        clients = self.client_factory()
        results = {
            source: {
                "chunks_succeeded": 0,
                "chunks_failed": 0,
                "rows_merged": 0,
                "rows_inserted": 0,
                "rows_updated": 0,
            }
            for source in SOURCE_ORDER
        }
        errors = []
        processed = 0
        total_chunks = plan["estimated_requests"]
        run_id = uuid.uuid4().hex[:12]

        def report_progress(source: Optional[str], chunk_date: Optional[date]) -> None:
            if progress_callback is not None:
                progress_callback(
                    {
                        "processed_chunks": processed,
                        "total_chunks": total_chunks,
                        "current_source": source,
                        "current_date": chunk_date.isoformat() if chunk_date else None,
                    }
                )

        def run_chunks(json_dir: Path) -> None:
            nonlocal processed
            for source in SOURCE_ORDER:
                source_plan = plan["sources"][source]
                first_day = date.fromisoformat(source_plan["start_date"])
                for offset in range(source_plan["days"]):
                    chunk_date = first_day + timedelta(days=offset)
                    report_progress(source, chunk_date)
                    try:
                        result = self._fetch_chunk(clients[source], source, chunk_date)
                        if not result.get("success") or not isinstance(result.get("data"), dict):
                            raise RuntimeError(
                                result.get("error")
                                or result.get("summary")
                                or "La API no devolvió datos utilizables."
                            )

                        filename = (
                            f"{source}_backfill_{chunk_date.strftime('%Y%m%d')}_{run_id}.json"
                        )
                        json_path = json_dir / filename
                        json_path.parent.mkdir(parents=True, exist_ok=True)
                        json_path.write_text(
                            json.dumps(result["data"], ensure_ascii=False),
                            encoding="utf-8",
                        )
                        persisted = self.persist_fn(
                            source,
                            json_path,
                            config=config,
                            raise_on_error=True,
                        )
                        if not persisted.executed or persisted.skipped:
                            raise RuntimeError(
                                getattr(persisted, "reason", None)
                                or "La persistencia Oracle no se ejecutó."
                            )
                        stats = results[source]
                        stats["chunks_succeeded"] += 1
                        stats["rows_merged"] += int(persisted.rows_merged)
                        stats["rows_inserted"] += int(persisted.rows_inserted)
                        stats["rows_updated"] += int(persisted.rows_updated)
                    except Exception as exc:
                        results[source]["chunks_failed"] += 1
                        errors.append(
                            {
                                "source": source,
                                "date": chunk_date.isoformat(),
                                "error": str(exc)[:500],
                            }
                        )
                    finally:
                        processed += 1
                        report_progress(source, chunk_date)
                        if processed < total_chunks and delay:
                            self.sleep_fn(delay)

        if keep_raw:
            self.raw_dir.mkdir(parents=True, exist_ok=True)
            run_chunks(self.raw_dir)
        else:
            with TemporaryDirectory(prefix="ecogrid-backfill-") as temp_dir:
                run_chunks(Path(temp_dir))

        completed_chunks = sum(item["chunks_succeeded"] for item in results.values())
        status = (
            "failed"
            if errors and completed_chunks == 0
            else "partial" if errors else "completed"
        )
        return {
            "status": status,
            "processed_chunks": processed,
            "total_chunks": total_chunks,
            "completed_chunks": completed_chunks,
            "failed_chunks": len(errors),
            "sources": results,
            "errors": errors,
            "save_raw": keep_raw,
            "duration_seconds": round(time_module.monotonic() - started, 2),
        }

    @staticmethod
    def _fetch_chunk(client: Any, source: str, chunk_date: date) -> Dict[str, Any]:
        if source == SOURCE_REE:
            start = datetime.combine(chunk_date, time.min)
            end = datetime.combine(chunk_date, time.max)
            return client.fetch_public_demand(start, end)
        if source == SOURCE_OMIE:
            target = datetime.combine(chunk_date, time.min)
            return client.fetch_marginal_prices(
                date_target=target,
                allow_fallback=False,
            )
        return client.fetch_historical_weather(chunk_date, chunk_date)
