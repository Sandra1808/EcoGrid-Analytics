#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Construye el dataset histórico de EcoGrid Analytics.

Intervalo: [2023-11-08, hoy) en UTC.
Genera:
  data/processed/training_dataset_2023-11-08_<fecha_fin>.csv
  data/processed/training_dataset_2023-11-08_<fecha_fin>_demand_valid.csv
  reports/historical_dataset_quality_2023-11-08_<fecha_fin>.json

No utiliza Oracle ni requiere token ESIOS.
"""
from __future__ import annotations

import io
import json
import logging
import time
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

START = date(2023, 11, 8)
END_EXCLUSIVE = date.today()
LATITUDE = 40.41
LONGITUDE = -3.73
REE_URL = "https://apidatos.ree.es/es/datos/demanda/demanda-tiempo-real"
OPEN_METEO_URL = "https://archive-api.open-meteo.com/v1/archive"
OMIE_URL = "https://www.omie.es/es/file-download"
MADRID = ZoneInfo("Europe/Madrid")
UTC = ZoneInfo("UTC")

WEATHER_COLUMNS = [
    "temperature_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "wind_speed_80m",
    "wind_speed_120m",
    "wind_speed_180m",
    "wind_direction_10m",
    "wind_direction_80m",
    "wind_direction_120m",
    "wind_direction_180m",
    "cloud_cover",
    "direct_normal_irradiance",
    "global_tilted_irradiance",
    "shortwave_radiation",
]
FINAL_COLUMNS = (
    ["time"] + WEATHER_COLUMNS
    + ["year", "month", "day", "hour"]
    + ["price_spain", "price_portugal"]
    + ["demand_real", "demand_forecast", "demand_programmed", "demand_programmed_total"]
)
# Variables disponibles de forma estable en el endpoint Archive/ERA5.
# Las alturas 80/120/180 m se conservan en el esquema, pero quedan vacías
# cuando el archivo histórico no las proporciona.
ARCHIVE_WEATHER = [
    "temperature_2m", "relative_humidity_2m",
    "wind_speed_10m", "wind_direction_10m", "cloud_cover",
    "direct_normal_irradiance", "global_tilted_irradiance", "shortwave_radiation",
]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ecogrid_history")
session = requests.Session()
session.headers.update({"User-Agent": "EcoGrid-Analytics historical dataset builder/1.0"})


def hourly_index() -> pd.DatetimeIndex:
    # El dataset se define en UTC, con final exclusivo.
    return pd.date_range(
        pd.Timestamp(START, tz="UTC"),
        pd.Timestamp(END_EXCLUSIVE, tz="UTC"),
        freq="h",
        inclusive="left",
    )


def fetch_ree(index: pd.DatetimeIndex) -> pd.DataFrame:
    log.info("Descargando REE día a día (%s días)...", (END_EXCLUSIVE - START).days)
    buckets = {
        "Real": "demand_real",
        "Prevista": "demand_forecast",
        "Programada": "demand_programmed",
        "Programada total": "demand_programmed_total",
    }
    collected: dict[str, list[tuple[pd.Timestamp, float]]] = {v: [] for v in buckets.values()}
    failures = []

    day = START
    while day < END_EXCLUSIVE:
        params = {
            "start_date": f"{day.isoformat()}T00:00",
            "end_date": f"{day.isoformat()}T23:59",
            "time_trunc": "hour",
            }
        try:
            response = session.get(REE_URL, params=params, timeout=60)
            response.raise_for_status()
            payload = response.json()
            included = payload.get("included", [])
            # Algunos conectores guardan la respuesta bajo payload.data.
            if not included and isinstance(payload.get("payload"), dict):
                included = payload["payload"].get("included", [])
            for series in included:
                title = (series.get("attributes") or {}).get("title") or series.get("type")
                target = buckets.get(title)
                if not target:
                    continue
                values = (series.get("attributes") or {}).get("values") or []
                for item in values:
                    raw_time = item.get("datetime")
                    value = item.get("value")
                    if raw_time is None or value is None:
                        continue
                    ts = pd.Timestamp(raw_time)
                    if ts.tzinfo is None:
                        ts = ts.tz_localize(MADRID)
                    ts = ts.tz_convert("UTC").floor("h")
                    collected[target].append((ts, float(value)))
        except Exception as exc:
            failures.append({"date": day.isoformat(), "error": str(exc)})
            log.warning("REE %s: %s", day, exc)
        day += timedelta(days=1)
        time.sleep(0.12)

    result = pd.DataFrame(index=index)
    for col, pairs in collected.items():
        if pairs:
            s = pd.DataFrame(pairs, columns=["time", col])
            # La fuente trae puntos cada 5 minutos: media de las muestras de cada hora.
            s = s.groupby("time")[col].mean()
            result[col] = s.reindex(index)
        else:
            result[col] = float("nan")
    result.attrs["failures"] = failures
    return result


def fetch_weather(index: pd.DatetimeIndex) -> pd.DataFrame:
    log.info("Descargando meteorología histórica Open-Meteo...")
    params = {
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
        "start_date": START.isoformat(),
        "end_date": (END_EXCLUSIVE - timedelta(days=1)).isoformat(),
        "hourly": ",".join(ARCHIVE_WEATHER),
        "timezone": "UTC",
        "wind_speed_unit": "ms",
    }
    response = session.get(OPEN_METEO_URL, params=params, timeout=180)
    response.raise_for_status()
    payload = response.json()
    times = pd.to_datetime(payload["hourly"]["time"], utc=True)
    data = pd.DataFrame(index=times)
    for col in WEATHER_COLUMNS:
        if col in payload["hourly"]:
            data[col] = payload["hourly"][col]
        else:
            data[col] = float("nan")
    return data.reindex(index)


def read_omie_payload(content: bytes) -> str:
    # OMIE puede responder con ZIP o con el fichero de texto directamente.
    if content[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            candidates = [n for n in zf.namelist() if not n.endswith("/")]
            if not candidates:
                raise ValueError("ZIP OMIE vacío")
            return zf.read(candidates[0]).decode("latin-1", errors="replace")
    return content.decode("latin-1", errors="replace")


def fetch_omie_day(day: date) -> list[tuple[pd.Timestamp, float, float]]:
    filename = f"marginalpdbc_{day:%Y%m%d}.1"
    params = {"parents[0]": "marginalpdbc", "filename": filename}
    response = session.get(OMIE_URL, params=params, timeout=60)
    if response.status_code == 404:
        return []
    response.raise_for_status()
    text = read_omie_payload(response.content)
    rows = []
    for line in text.splitlines():
        line = line.strip().strip("\ufeff")
        if not line or line.startswith(("MARGINALPDBC", "#")):
            continue
        parts = [p.strip() for p in line.split(";")]
        # Formato oficial: año;mes;día;periodo;MarginalPT;MarginalES.
        # Algunas versiones anteponen el identificador MARGINALPDBC.
        if parts and parts[0].upper() == "MARGINALPDBC":
            parts = parts[1:]
        if len(parts) < 6:
            continue
        try:
            yy, mm, dd, period = map(int, parts[:4])
            price_pt = float(parts[4].replace(",", "."))
            price_es = float(parts[5].replace(",", "."))
            local_midnight = datetime(yy, mm, dd, tzinfo=MADRID)
            ts = pd.Timestamp(local_midnight + timedelta(hours=period - 1)).tz_convert("UTC")
            rows.append((ts, price_es, price_pt))
        except (ValueError, TypeError, OverflowError):
            continue
    return rows


def fetch_omie(index: pd.DatetimeIndex) -> pd.DataFrame:
    log.info("Descargando precios OMIE día a día...")
    values = []
    failures = []
    day = START
    while day < END_EXCLUSIVE:
        try:
            values.extend(fetch_omie_day(day))
        except Exception as exc:
            failures.append({"date": day.isoformat(), "error": str(exc)})
            log.warning("OMIE %s: %s", day, exc)
        day += timedelta(days=1)
        time.sleep(0.08)
    result = pd.DataFrame(index=index, columns=["price_spain", "price_portugal"], dtype=float)
    if values:
        df = pd.DataFrame(values, columns=["time", "price_spain", "price_portugal"])
        df = df.groupby("time")[["price_spain", "price_portugal"]].mean()
        result.loc[:, :] = df.reindex(index).to_numpy()
    result.attrs["failures"] = failures
    return result


def main() -> None:
    root = Path(__file__).resolve().parents[3]  # script colocado directamente en src/api/EcoGrid_API/
    processed = root / "data" / "processed"
    reports = root / "reports"
    processed.mkdir(parents=True, exist_ok=True)
    reports.mkdir(parents=True, exist_ok=True)

    index = hourly_index()
    log.info("Rango UTC: %s -> %s (final exclusivo); filas esperadas: %s",
             index[0], pd.Timestamp(END_EXCLUSIVE, tz="UTC"), len(index))

    frame = pd.DataFrame(index=index)
    frame.index.name = "time"

    weather = fetch_weather(index)
    ree = fetch_ree(index)
    omie = fetch_omie(index)

    frame = pd.concat([weather, ree, omie], axis=1)
    frame = frame.reindex(columns=WEATHER_COLUMNS + [
        "price_spain", "price_portugal",
        "demand_real", "demand_forecast", "demand_programmed", "demand_programmed_total",
    ])
    frame.insert(0, "time", frame.index.strftime("%Y-%m-%dT%H:%M:%SZ"))
    utc_times = pd.DatetimeIndex(index)
    frame["year"] = utc_times.year
    frame["month"] = utc_times.month
    frame["day"] = utc_times.day
    frame["hour"] = utc_times.hour
    frame = frame[FINAL_COLUMNS]

    suffix = f"{START.isoformat()}_{END_EXCLUSIVE.isoformat()}"
    output = processed / f"training_dataset_{suffix}.csv"
    valid_output = processed / f"training_dataset_{suffix}_demand_valid.csv"
    quality_output = reports / f"historical_dataset_quality_{suffix}.json"

    frame.to_csv(output, index=False, encoding="utf-8")
    # Igual criterio que el dataset de entrenamiento: no exigir OMIE ni variables
    # de viento de altura para considerar válida la demanda.
    valid_cols = [
        "demand_real", "demand_forecast", "demand_programmed",
        "temperature_2m", "relative_humidity_2m", "wind_speed_10m",
        "wind_direction_10m", "cloud_cover", "direct_normal_irradiance",
        "global_tilted_irradiance", "shortwave_radiation",
    ]
    demand_valid = frame.dropna(subset=valid_cols).copy()
    demand_valid.to_csv(valid_output, index=False, encoding="utf-8")

    quality = {
        "interval_utc": {
            "start_inclusive": START.isoformat() + "T00:00:00Z",
            "end_exclusive": END_EXCLUSIVE.isoformat() + "T00:00:00Z",
        },
        "expected_rows": len(index),
        "actual_rows": len(frame),
        "columns": list(frame.columns),
        "missing_values": {c: int(frame[c].isna().sum()) for c in frame.columns if c != "time"},
        "demand_valid_rows": int(len(demand_valid)),
        "ree_failures": ree.attrs.get("failures", []),
        "omie_failures": omie.attrs.get("failures", []),
        "notes": [
            "REE: media de los puntos de cinco minutos agrupados por hora UTC.",
            "OMIE: fichero marginalpdbc; columnas oficiales MarginalPT y MarginalES.",
            "Open-Meteo Archive: las variables no disponibles en ERA5 se dejan vacías.",
            "No se interpolan ni se sustituyen valores ausentes por cero.",
        ],
    }
    quality_output.write_text(json.dumps(quality, ensure_ascii=False, indent=2), encoding="utf-8")

    log.info("CSV completo: %s", output)
    log.info("CSV demand_valid: %s (%s filas)", valid_output, len(demand_valid))
    log.info("Informe calidad: %s", quality_output)
    log.info("Columnas: %s", len(frame.columns))
    if len(frame) != 26808:
        raise RuntimeError(f"Se esperaban 26808 filas y se han generado {len(frame)}")
    if len(frame.columns) != 25:
        raise RuntimeError(f"Se esperaban 25 columnas y se han generado {len(frame.columns)}")


if __name__ == "__main__":
    main()