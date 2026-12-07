"""Pruebas del backfill sin conexiones Oracle ni llamadas a APIs externas."""

from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Dict, Optional
from unittest import TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfo
import json
import sys

API_ROOT = Path(__file__).resolve().parent.parent
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from oracle_store.config import OracleConfig
from oracle_store.transformers import SOURCE_OMIE, SOURCE_OPEN_METEO, SOURCE_REE
from src.connectors.meteo_client import OpenMeteoClient
from src.connectors.omie_client import OMIEClient
from src.connectors.ree_client import REEClient
from src.services.backfill_service import (
    SOURCE_ORDER,
    BackfillService,
    build_backfill_plan,
    get_backfill_state,
)


def _ready_config(wallet_dir: str) -> OracleConfig:
    return OracleConfig(
        enabled=True,
        user="test-user",
        password="test-password",
        dsn="test-dsn",
        wallet_dir=wallet_dir,
        wallet_password="test-wallet-password",
    )


class BackfillPlanTests(TestCase):
    def test_preview_reports_disabled_oracle_without_querying_it(self) -> None:
        service = BackfillService(
            config=OracleConfig(enabled=False),
            state_provider=lambda *_args: self.fail("Oracle provider must not run"),
        )

        preview = service.preview()

        self.assertFalse(preview["ready"])
        self.assertFalse(preview["oracle_enabled"])
        self.assertIn("ORACLE_ENABLED=false", preview["message"])

    def test_configured_lookback_sets_default_inspection_start(self) -> None:
        with TemporaryDirectory() as temp_dir, patch.dict(
            "os.environ",
            {
                "BACKFILL_LOOKBACK_DAYS": "5",
                "BACKFILL_MAX_DAYS": "30",
                "BACKFILL_REQUEST_DELAY_SECONDS": "0",
                "BACKFILL_SAVE_RAW": "false",
            },
        ):
            queried_ranges = []

            def state_provider(_config, start_date, end_date):
                queried_ranges.append((start_date, end_date))
                return {
                    "latest_by_source": {source: None for source in SOURCE_ORDER},
                    "daily_counts_by_source": {
                        source: {} for source in SOURCE_ORDER
                    },
                }

            service = BackfillService(
                config=_ready_config(temp_dir),
                state_provider=state_provider,
                today_fn=lambda _tz: date(2026, 1, 3),
                now_fn=lambda tz: datetime(2026, 1, 3, 12, tzinfo=tz),
            )
            preview = service.preview()

        self.assertEqual(queried_ranges, [(date(2025, 12, 30), date(2026, 1, 3))])
        self.assertEqual(preview["lookback_days"], 5)

    def test_empty_tables_plan_the_default_lookback_window(self) -> None:
        with TemporaryDirectory() as temp_dir:
            plan = build_backfill_plan(
                latest_by_source={source: None for source in SOURCE_ORDER},
                daily_counts_by_source={source: {} for source in SOURCE_ORDER},
                start_date=None,
                end_date=date(2026, 1, 3),
                calendar_tz=ZoneInfo("Europe/Madrid"),
                max_days=30,
                lookback_days=3,
                raw_dir=Path(temp_dir),
                save_raw=False,
            )

        self.assertTrue(plan["ready"])
        self.assertEqual(plan["estimated_requests"], 9)
        self.assertEqual(plan["inspection_start_date"], "2026-01-01")
        self.assertTrue(all(item["missing_days_count"] == 3 for item in plan["sources"].values()))

    def test_manual_start_estimates_daily_chunks_and_volume(self) -> None:
        with TemporaryDirectory() as temp_dir:
            plan = build_backfill_plan(
                latest_by_source={source: None for source in SOURCE_ORDER},
                daily_counts_by_source={source: {} for source in SOURCE_ORDER},
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 3),
                calendar_tz=ZoneInfo("Europe/Madrid"),
                max_days=30,
                lookback_days=30,
                raw_dir=Path(temp_dir),
                save_raw=True,
            )

        self.assertTrue(plan["ready"])
        self.assertEqual(plan["estimated_requests"], 9)
        self.assertEqual(plan["estimated_files"], 9)
        self.assertGreater(plan["estimated_download_kb"], 0)
        self.assertTrue(all(item["days"] == 3 for item in plan["sources"].values()))

    def test_only_incomplete_days_are_scheduled_and_batch_limit_is_applied(self) -> None:
        counts = {
            source: {
                date(2026, 1, 1): 24,
                date(2026, 1, 2): 0,
                date(2026, 1, 3): 24,
                date(2026, 1, 4): 23,
                date(2026, 1, 5): 24,
            }
            for source in SOURCE_ORDER
        }
        with TemporaryDirectory() as temp_dir:
            plan = build_backfill_plan(
                latest_by_source={source: None for source in SOURCE_ORDER},
                daily_counts_by_source=counts,
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 5),
                calendar_tz=ZoneInfo("Europe/Madrid"),
                max_days=1,
                lookback_days=30,
                raw_dir=Path(temp_dir),
                save_raw=False,
            )

        self.assertTrue(plan["ready"])
        self.assertEqual(plan["estimated_requests"], 3)
        self.assertTrue(plan["warning"])
        for item in plan["sources"].values():
            self.assertEqual(item["missing_dates"], ["2026-01-02", "2026-01-04"])
            self.assertEqual(item["scheduled_dates"], ["2026-01-02"])
            self.assertEqual(item["remaining_days_count"], 1)

    def test_future_open_meteo_forecast_does_not_create_an_inverted_range(self) -> None:
        day = date(2026, 12, 7)
        latest: Dict[str, Optional[datetime]] = {
            SOURCE_REE: datetime(2026, 12, 7, 22, tzinfo=timezone.utc),
            SOURCE_OMIE: datetime(2026, 12, 7, 22, tzinfo=timezone.utc),
            SOURCE_OPEN_METEO: datetime(2026, 12, 13, 22, tzinfo=timezone.utc),
        }
        counts = {source: {day: 24} for source in SOURCE_ORDER}
        with TemporaryDirectory() as temp_dir:
            plan = build_backfill_plan(
                latest_by_source=latest,
                daily_counts_by_source=counts,
                start_date=day,
                end_date=day,
                calendar_tz=ZoneInfo("Europe/Madrid"),
                max_days=30,
                lookback_days=30,
                raw_dir=Path(temp_dir),
                save_raw=False,
                now=None,
            )

        meteo = plan["sources"][SOURCE_OPEN_METEO]
        self.assertTrue(plan["ready"])
        self.assertEqual(plan["estimated_requests"], 0)
        self.assertIsNone(meteo["start_date"])
        self.assertIsNone(meteo["end_date"])
        self.assertIsNone(meteo["last_saved_at"])
        self.assertEqual(meteo["status_message"], "Sin días pendientes (al día hasta hoy).")

    def test_dst_days_use_23_or_25_expected_hours(self) -> None:
        with TemporaryDirectory() as temp_dir:
            for target_day, expected_hours in (
                (date(2026, 3, 29), 23),
                (date(2026, 10, 25), 25),
            ):
                complete_counts = {
                    source: {target_day: expected_hours}
                    for source in SOURCE_ORDER
                }
                complete_plan = build_backfill_plan(
                    latest_by_source={source: None for source in SOURCE_ORDER},
                    daily_counts_by_source=complete_counts,
                    start_date=target_day,
                    end_date=target_day,
                    calendar_tz=ZoneInfo("Europe/Madrid"),
                    max_days=30,
                    lookback_days=30,
                    raw_dir=Path(temp_dir),
                    save_raw=False,
                )
                self.assertEqual(complete_plan["estimated_requests"], 0)

                incomplete_counts = {
                    source: {target_day: expected_hours - 1}
                    for source in SOURCE_ORDER
                }
                incomplete_plan = build_backfill_plan(
                    latest_by_source={source: None for source in SOURCE_ORDER},
                    daily_counts_by_source=incomplete_counts,
                    start_date=target_day,
                    end_date=target_day,
                    calendar_tz=ZoneInfo("Europe/Madrid"),
                    max_days=30,
                    lookback_days=30,
                    raw_dir=Path(temp_dir),
                    save_raw=False,
                )
                self.assertEqual(incomplete_plan["estimated_requests"], 3)

    def test_today_only_checks_closed_local_hours(self) -> None:
        day = date(2026, 1, 3)
        now = datetime(2026, 1, 3, 12, 45, tzinfo=ZoneInfo("Europe/Madrid"))
        with TemporaryDirectory() as temp_dir:
            complete = build_backfill_plan(
                latest_by_source={source: None for source in SOURCE_ORDER},
                daily_counts_by_source={
                    source: {day: 12} for source in SOURCE_ORDER
                },
                start_date=day,
                end_date=day,
                calendar_tz=ZoneInfo("Europe/Madrid"),
                max_days=30,
                lookback_days=30,
                raw_dir=Path(temp_dir),
                save_raw=False,
                now=now,
            )
            incomplete = build_backfill_plan(
                latest_by_source={source: None for source in SOURCE_ORDER},
                daily_counts_by_source={
                    source: {day: 11} for source in SOURCE_ORDER
                },
                start_date=day,
                end_date=day,
                calendar_tz=ZoneInfo("Europe/Madrid"),
                max_days=30,
                lookback_days=30,
                raw_dir=Path(temp_dir),
                save_raw=False,
                now=now,
            )

        self.assertEqual(complete["estimated_requests"], 0)
        self.assertEqual(incomplete["estimated_requests"], 3)

    def test_future_start_date_returns_no_inverted_window(self) -> None:
        with TemporaryDirectory() as temp_dir:
            plan = build_backfill_plan(
                latest_by_source={source: None for source in SOURCE_ORDER},
                daily_counts_by_source={source: {} for source in SOURCE_ORDER},
                start_date=date(2026, 1, 4),
                end_date=date(2026, 1, 3),
                calendar_tz=ZoneInfo("Europe/Madrid"),
                max_days=30,
                lookback_days=30,
                raw_dir=Path(temp_dir),
                save_raw=False,
            )

        self.assertFalse(plan["ready"])
        self.assertIn("posterior a hoy", plan["message"])
        self.assertEqual(plan["estimated_requests"], 0)
        self.assertIsNone(plan["inspection_start_date"])
        self.assertTrue(
            all(
                item["inspection_start_date"] is None
                for item in plan["sources"].values()
            )
        )


class BackfillStateQueryTests(TestCase):
    def test_queries_historical_maxima_and_daily_counts_with_select_only(self) -> None:
        class FakeCursor:
            def __init__(self) -> None:
                self.statements = []
                self.latest_values = [(None,), (datetime(2026, 1, 2),), (None,)]
                self.daily_values = [
                    [],
                    [(datetime(2026, 1, 2), 24)],
                    [],
                ]

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return None

            def execute(self, statement, params=None):
                self.statements.append((statement, params))

            def fetchone(self):
                return self.latest_values.pop(0)

            def fetchall(self):
                return self.daily_values.pop(0)

        class FakeConnection:
            def __init__(self) -> None:
                self.fake_cursor = FakeCursor()
                self.closed = False

            def cursor(self):
                return self.fake_cursor

            def close(self):
                self.closed = True

        with TemporaryDirectory() as temp_dir:
            config = _ready_config(temp_dir)
            connection = FakeConnection()
            with patch(
                "src.services.backfill_service.connect_oracle",
                return_value=connection,
            ), patch("src.services.backfill_service.verify_schema"):
                result = get_backfill_state(
                    config,
                    start_date=date(2026, 1, 1),
                    end_date=date(2026, 1, 3),
                )

        self.assertEqual(result["latest_by_source"][SOURCE_REE], None)
        self.assertEqual(
            result["latest_by_source"][SOURCE_OMIE],
            datetime(2026, 1, 2),
        )
        self.assertEqual(result["latest_by_source"][SOURCE_OPEN_METEO], None)
        self.assertEqual(
            result["daily_counts_by_source"][SOURCE_OMIE],
            {date(2026, 1, 2): 24},
        )
        self.assertTrue(connection.closed)
        self.assertEqual(len(connection.fake_cursor.statements), 6)
        self.assertTrue(
            all(
                statement.lstrip().upper().startswith("SELECT")
                for statement, _ in connection.fake_cursor.statements
            )
        )
        self.assertTrue(
            all(
                "t.fecha < :end_exclusive" in statement
                for statement, _ in connection.fake_cursor.statements
                if "MAX(t.fecHora)" in statement
            )
        )


class BackfillConnectorTests(TestCase):
    def test_ree_backfill_forces_public_endpoint(self) -> None:
        client = REEClient(token="not-used-by-public-backfill")
        expected = {"success": True, "data": {"payload": {}}}
        with patch.object(client, "_fetch_from_apidatos", return_value=expected) as public_fetch:
            result = client.fetch_public_demand(
                datetime(2026, 1, 1),
                datetime(2026, 1, 1, 23, 59),
            )

        self.assertIs(result, expected)
        public_fetch.assert_called_once()

    def test_omie_backfill_does_not_fall_back_to_another_day(self) -> None:
        response = SimpleNamespace(status_code=404, text="not available")
        client = OMIEClient()
        with patch("src.connectors.omie_client.requests.get", return_value=response) as request:
            result = client.fetch_marginal_prices(
                date_target=datetime(2026, 1, 1),
                allow_fallback=False,
            )

        self.assertFalse(result["success"])
        self.assertEqual(request.call_count, 1)
        self.assertIn("2026-01-01", result["summary"])

    def test_open_meteo_backfill_requests_selected_historical_dates(self) -> None:
        payload = {
            "latitude": 40.41,
            "longitude": -3.73,
            "hourly": {"time": ["2026-01-01T00:00"]},
        }
        response = SimpleNamespace(
            status_code=200,
            text='{"hourly":{"time":["2026-01-01T00:00"]}}',
            json=lambda: payload,
        )
        with patch(
            "src.connectors.meteo_client.requests.get",
            return_value=response,
        ) as request:
            result = OpenMeteoClient().fetch_historical_weather(
                date(2026, 1, 1),
                date(2026, 1, 1),
            )

        self.assertTrue(result["success"])
        self.assertIn("historical-forecast-api.open-meteo.com", request.call_args.args[0])
        self.assertEqual(request.call_args.kwargs["params"]["start_date"], "2026-01-01")
        self.assertEqual(request.call_args.kwargs["params"]["end_date"], "2026-01-01")


class BackfillExecutionTests(TestCase):
    def test_merges_are_idempotent_and_one_failed_chunk_does_not_stop_later_chunks(self) -> None:
        class FakeRee:
            def fetch_public_demand(self, start_date, end_date):
                return {"success": True, "data": {"api_origin": "ree", "payload": {}}}

        class FakeOmie:
            def fetch_marginal_prices(self, date_target, allow_fallback):
                if date_target.date() == date(2026, 1, 2):
                    return {"success": False, "error": "simulated unavailable day"}
                return {"success": True, "data": {"market": "OMIE", "records": []}}

        class FakeMeteo:
            def fetch_historical_weather(self, start_date, end_date):
                return {
                    "success": True,
                    "data": {
                        "latitude": 40.41,
                        "longitude": -3.73,
                        "hourly": {"time": []},
                    },
                }

        latest = {
            source: datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
            for source in SOURCE_ORDER
        }
        persisted_rows = {}

        def fake_persist(source, json_path, config, raise_on_error):
            payload = json.loads(Path(json_path).read_text(encoding="utf-8"))
            day_part = Path(json_path).name.split("_")[-2]
            key = (source, day_part)
            persisted_rows.setdefault(key, payload)
            return SimpleNamespace(
                executed=True,
                skipped=False,
                rows_merged=1,
                rows_inserted=1,
                rows_updated=0,
            )

        clients = {
            SOURCE_REE: FakeRee(),
            SOURCE_OMIE: FakeOmie(),
            SOURCE_OPEN_METEO: FakeMeteo(),
        }
        with TemporaryDirectory() as temp_dir, patch.dict(
            "os.environ",
            {
                "BACKFILL_MAX_DAYS": "10",
                "BACKFILL_REQUEST_DELAY_SECONDS": "0",
                "BACKFILL_SAVE_RAW": "false",
            },
        ):
            service = BackfillService(
                config=_ready_config(temp_dir),
                raw_dir=Path(temp_dir) / "raw",
                state_provider=lambda _config, _start, _end: {
                    "latest_by_source": latest,
                    "daily_counts_by_source": {
                        source: {} for source in SOURCE_ORDER
                    },
                },
                persist_fn=fake_persist,
                client_factory=lambda: clients,
                sleep_fn=lambda _seconds: None,
                today_fn=lambda _tz: date(2026, 1, 2),
            )
            first = service.run(start_date=date(2026, 1, 1))
            second = service.run(start_date=date(2026, 1, 1))

        self.assertEqual(first["total_chunks"], 6)
        self.assertEqual(first["completed_chunks"], 5)
        self.assertEqual(first["failed_chunks"], 1)
        self.assertEqual(first["status"], "partial")
        self.assertEqual(len(first["errors"]), 1)
        self.assertEqual(len(persisted_rows), 5)
        self.assertEqual(second["completed_chunks"], 5)
        self.assertEqual(len(persisted_rows), 5)
        self.assertFalse(first["save_raw"])

