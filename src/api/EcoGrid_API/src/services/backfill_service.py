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
          AND t.fecha < :end_exclusive
    """,
    SOURCE_OMIE: """
        SELECT MAX(t.fecHora)
        FROM PreciosMercadoOmie p
        JOIN TiempoHorario t ON t.idTiempo = p.idTiempo
        WHERE p.tipMercado = 'diario'
          AND t.fecha < :end_exclusive
    """,
    SOURCE_OPEN_METEO: """
        SELECT MAX(t.fecHora)
        FROM Meteorologia m
        JOIN TiempoHorario t ON t.idTiempo = m.idTiempo
        JOIN ComunidadAutonoma c ON c.idCCAA = m.idCCAA
        WHERE c.codIne = :codine
          AND t.fecha < :end_exclusive
    """,
}
DAILY_COUNTS_SQL = {
    SOURCE_REE: """
        SELECT TRUNC(t.fecha), COUNT(*)
        FROM DemandaGeneracionREE d
        JOIN TiempoHorario t ON t.idTiempo = d.idTiempo
        JOIN ComunidadAutonoma c ON c.idCCAA = d.idCCAA
        WHERE c.codIne = :codine
          AND t.fecha >= :start_date
          AND t.fecha < :end_exclusive
        GROUP BY TRUNC(t.fecha)
    """,
    SOURCE_OMIE: """
        SELECT TRUNC(t.fecha), COUNT(*)
        FROM PreciosMercadoOmie p
        JOIN TiempoHorario t ON t.idTiempo = p.idTiempo
        WHERE p.tipMercado = 'diario'
          AND t.fecha >= :start_date
          AND t.fecha < :end_exclusive
        GROUP BY TRUNC(t.fecha)
    """,
    SOURCE_OPEN_METEO: """
        SELECT TRUNC(t.fecha), COUNT(*)
        FROM Meteorologia m
        JOIN TiempoHorario t ON t.idTiempo = m.idTiempo
        JOIN ComunidadAutonoma c ON c.idCCAA = m.idCCAA
        WHERE c.codIne = :codine
          AND t.fecha >= :start_date
          AND t.fecha < :end_exclusive
        GROUP BY TRUNC(t.fecha)
    """,
}
FALLBACK_BYTES_PER_REQUEST = {
    SOURCE_REE: 250_000,
    SOURCE_OMIE: 20_000,
    SOURCE_OPEN_METEO: 40_000,
}
MAX_ALLOWED_DAYS = 60
MAX_LOOKBACK_DAYS = 3650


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


def _query_binds(
    source: str,
    config: OracleConfig,
    start_date: date,
    end_date: date,
) -> Dict[str, Any]:
    binds: Dict[str, Any] = {
        "start_date": datetime.combine(start_date, time.min),
        "end_exclusive": datetime.combine(end_date + timedelta(days=1), time.min),
    }
    if source == SOURCE_REE:
        binds["codine"] = config.nacional_ccaa_codine
    elif source == SOURCE_OPEN_METEO:
        binds["codine"] = config.meteo_ccaa_codine
    return binds


def _oracle_day(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise TypeError("Oracle devolvió un tipo inesperado para la fecha diaria.")


def get_backfill_state(
    config: OracleConfig,
    start_date: date,
    end_date: date,
) -> Dict[str, Any]:
    """Lee máximos históricos y conteos diarios; ejecuta únicamente SELECT."""
    issue = config.readiness_issue()
    if issue is not None:
        raise BackfillNotReady(f"Oracle no está listo para backfill: {issue}")

    connection = connect_oracle(config)
    try:
        verify_schema(connection, config)
        latest: Dict[str, Optional[datetime]] = {}
        daily_counts: Dict[str, Dict[date, int]] = {}
        with connection.cursor() as cursor:
            for source in SOURCE_ORDER:
                binds = _query_binds(source, config, start_date, end_date)
                latest_binds = {
                    name: value for name, value in binds.items() if name != "start_date"
                }
                cursor.execute(LATEST_TIMESTAMP_SQL[source], latest_binds)
                row = cursor.fetchone()
                latest[source] = row[0] if row else None
                cursor.execute(DAILY_COUNTS_SQL[source], binds)
                daily_counts[source] = {
                    _oracle_day(day): int(count)
                    for day, count in cursor.fetchall()
                }
        return {
            "latest_by_source": latest,
            "daily_counts_by_source": daily_counts,
        }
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


def _expected_hours(
    target_date: date,
    calendar_tz: Any,
    end_date: date,
    now: Optional[datetime],
) -> int:
    start_local = datetime.combine(target_date, time.min, tzinfo=calendar_tz)
    next_local = datetime.combine(target_date + timedelta(days=1), time.min, tzinfo=calendar_tz)
    day_hours = int(
        (next_local.astimezone(timezone.utc) - start_local.astimezone(timezone.utc))
        .total_seconds()
        // 3600
    )
    if target_date != end_date or now is None:
        return day_hours

    if now.tzinfo is None:
        now = now.replace(tzinfo=calendar_tz)
    closed_hour = now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    elapsed = int(
        (closed_hour - start_local.astimezone(timezone.utc)).total_seconds() // 3600
    )
    return max(0, min(day_hours, elapsed))


def build_backfill_plan(
    latest_by_source: Dict[str, Optional[datetime]],
    daily_counts_by_source: Dict[str, Dict[date, int]],
    start_date: Optional[date],
    end_date: date,
    calendar_tz: Any,
    max_days: int,
    lookback_days: int,
    raw_dir: Path,
    save_raw: bool,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """Detecta días faltantes/incompletos y estima la descarga sin ejecutarla."""
    sources: Dict[str, Any] = {}
    total_requests = 0
    total_download_bytes = 0
    total_files = 0
    inspection_start = start_date or (end_date - timedelta(days=lookback_days - 1))
    invalid_start_date = inspection_start > end_date

    for source in SOURCE_ORDER:
        last_saved = latest_by_source.get(source)
        last_saved_day = _as_local_date(last_saved, calendar_tz)
        if last_saved_day is not None and last_saved_day > end_date:
            last_saved = None
        missing_days = []
        if not invalid_start_date:
            source_counts = daily_counts_by_source.get(source, {})
            target_date = inspection_start
            while target_date <= end_date:
                actual_hours = int(source_counts.get(target_date, 0))
                expected_hours = _expected_hours(
                    target_date,
                    calendar_tz,
                    end_date,
                    now,
                )
                if actual_hours < expected_hours:
                    missing_days.append(
                        {
                            "date": target_date.isoformat(),
                            "actual_hours": actual_hours,
                            "expected_hours": expected_hours,
                        }
                    )
                target_date += timedelta(days=1)

        pending_dates = [item["date"] for item in missing_days]
        scheduled_dates = pending_dates[:max_days]
        remaining_count = max(0, len(pending_dates) - len(scheduled_dates))
        requests = len(scheduled_dates)
        average_bytes = _estimate_request_bytes(raw_dir, source)
        download_bytes = requests * average_bytes
        file_count = requests if save_raw else 0
        total_requests += requests
        total_download_bytes += download_bytes
        total_files += file_count
        if pending_dates:
            status_message = (
                f"{len(pending_dates)} día(s) faltante(s)/incompleto(s); "
                f"{len(scheduled_dates)} en este lote."
            )
        else:
            status_message = "Sin días pendientes (al día hasta hoy)."

        sources[source] = {
            "name": SOURCE_NAMES[source],
            "last_saved_at": _iso_timestamp(last_saved),
            "inspection_start_date": (
                inspection_start.isoformat() if not invalid_start_date else None
            ),
            "inspection_end_date": end_date.isoformat(),
            "start_date": scheduled_dates[0] if scheduled_dates else None,
            "end_date": scheduled_dates[-1] if scheduled_dates else None,
            "days": len(scheduled_dates),
            "missing_days": missing_days,
            "missing_dates": pending_dates,
            "scheduled_dates": scheduled_dates,
            "missing_days_count": len(pending_dates),
            "remaining_days_count": remaining_count,
            "estimated_requests": requests,
            "estimated_files": file_count,
            "estimated_download_bytes": download_bytes,
            "estimated_average_bytes_per_request": average_bytes,
            "needs_start_date": False,
            "exceeds_limit": remaining_count > 0,
            "up_to_date": not pending_dates,
            "status_message": status_message,
        }

    delay = _request_delay()
    estimated_duration_seconds = total_requests * (5.0 + delay)
    ready = not invalid_start_date
    remaining_total = sum(
        item["remaining_days_count"] for item in sources.values()
    )
    if invalid_start_date:
        message = "La fecha inicial no puede ser posterior a hoy."
    elif total_requests == 0:
        message = "No se detectaron días faltantes o incompletos en la ventana revisada."
    else:
        message = (
            f"Previsualización lista: {total_requests} tramo(s) programado(s) "
            f"en una ventana de {inspection_start.isoformat()} a {end_date.isoformat()}."
        )

    return {
        "ready": ready,
        "message": message,
        "calendar_timezone": getattr(calendar_tz, "key", str(calendar_tz)),
        "start_date_override": start_date.isoformat() if start_date else None,
        "inspection_start_date": (
            inspection_start.isoformat() if not invalid_start_date else None
        ),
        "end_date": end_date.isoformat(),
        "max_days": max_days,
        "lookback_days": lookback_days,
        "remaining_days_count": remaining_total,
        "save_raw": save_raw,
        "sources": sources,
        "estimated_requests": total_requests,
        "estimated_files": total_files,
        "estimated_download_bytes": total_download_bytes,
        "estimated_download_kb": round(total_download_bytes / 1024, 1),
        "estimated_duration_seconds": round(estimated_duration_seconds, 1),
        "warning": (
            f"Se alcanzó el límite de {max_days} días por fuente en este lote; "
            f"quedan {remaining_total} día(s) para ejecuciones posteriores."
            if remaining_total
            else None
        ),
    }


class BackfillService:
    """Ejecuta un backfill por días y conserva el progreso para la API web."""

    def __init__(
        self,
        config: Optional[OracleConfig] = None,
        raw_dir: Path = DATA_RAW_DIR,
        state_provider: Optional[
            Callable[[OracleConfig, date, date], Dict[str, Any]]
        ] = None,
        persist_fn: Optional[Callable[..., Any]] = None,
        client_factory: Optional[Callable[[], Dict[str, Any]]] = None,
        sleep_fn: Callable[[float], None] = time_module.sleep,
        today_fn: Optional[Callable[[Any], date]] = None,
        now_fn: Optional[Callable[[Any], datetime]] = None,
    ):
        self.config = config
        self.raw_dir = Path(raw_dir)
        self.state_provider = state_provider or get_backfill_state
        self.persist_fn = persist_fn or persist_to_oracle
        self.client_factory = client_factory or self._default_clients
        self.sleep_fn = sleep_fn
        self.today_fn = today_fn or (
            lambda tz: datetime.now(timezone.utc).astimezone(tz).date()
        )
        self.now_fn = now_fn or (lambda tz: datetime.now(tz))

    @staticmethod
    def _default_clients() -> Dict[str, Any]:
        return {
            SOURCE_REE: REEClient(token=""),
            SOURCE_OMIE: OMIEClient(),
            SOURCE_OPEN_METEO: OpenMeteoClient(),
        }

    def _options(self, save_raw: Optional[bool]) -> tuple[int, float, bool, int]:
        max_days = _positive_int("BACKFILL_MAX_DAYS", 30, MAX_ALLOWED_DAYS)
        lookback_days = _positive_int(
            "BACKFILL_LOOKBACK_DAYS",
            30,
            MAX_LOOKBACK_DAYS,
        )
        delay = _request_delay()
        raw_setting = _parse_bool("BACKFILL_SAVE_RAW", False)
        return (
            max_days,
            delay,
            raw_setting if save_raw is None else save_raw,
            lookback_days,
        )

    def _build_plan(
        self,
        config: OracleConfig,
        start_date: Optional[date],
        end_date: date,
        max_days: int,
        lookback_days: int,
        save_raw: bool,
    ) -> Dict[str, Any]:
        inspection_start = start_date or (end_date - timedelta(days=lookback_days - 1))
        state = self.state_provider(config, inspection_start, end_date)
        current_time = self.now_fn(config.calendar_tz)
        if current_time.date() != end_date:
            current_time = None
        return build_backfill_plan(
            latest_by_source=state["latest_by_source"],
            daily_counts_by_source=state["daily_counts_by_source"],
            start_date=start_date,
            end_date=end_date,
            calendar_tz=config.calendar_tz,
            max_days=max_days,
            lookback_days=lookback_days,
            raw_dir=self.raw_dir,
            save_raw=save_raw,
            now=current_time,
        )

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

        max_days, _, keep_raw, lookback_days = self._options(save_raw)
        plan = self._build_plan(
            config,
            start_date,
            self.today_fn(config.calendar_tz),
            max_days,
            lookback_days,
            keep_raw,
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

        max_days, delay, keep_raw, lookback_days = self._options(save_raw)
        plan = self._build_plan(
            config,
            start_date,
            self.today_fn(config.calendar_tz),
            max_days,
            lookback_days,
            keep_raw,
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
                for date_value in source_plan["scheduled_dates"]:
                    chunk_date = date.fromisoformat(date_value)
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
