"""Pruebas del backfill sin conexiones Oracle ni llamadas a APIs externas."""

from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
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
    get_latest_timestamps,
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
            latest_provider=lambda _config: self.fail("Oracle provider must not run"),
        )

        preview = service.preview()

        self.assertFalse(preview["ready"])
        self.assertFalse(preview["oracle_enabled"])
        self.assertIn("ORACLE_ENABLED=false", preview["message"])

    def test_empty_tables_require_manual_start_date(self) -> None:
        with TemporaryDirectory() as temp_dir:
            plan = build_backfill_plan(
                latest_by_source={source: None for source in SOURCE_ORDER},
                start_date=None,
                end_date=date(2026, 1, 3),
                calendar_tz=ZoneInfo("Europe/Madrid"),
                max_days=30,
                raw_dir=Path(temp_dir),
                save_raw=False,
            )

        self.assertFalse(plan["ready"])
        self.assertIn("fecha inicial", plan["message"])
        self.assertTrue(all(item["needs_start_date"] for item in plan["sources"].values()))

    def test_manual_start_estimates_daily_chunks_and_volume(self) -> None:
        with TemporaryDirectory() as temp_dir:
            plan = build_backfill_plan(
                latest_by_source={source: None for source in SOURCE_ORDER},
                start_date=date(2026, 1, 1),
                end_date=date(2026, 1, 3),
                calendar_tz=ZoneInfo("Europe/Madrid"),
                max_days=30,
                raw_dir=Path(temp_dir),
                save_raw=True,
            )

        self.assertTrue(plan["ready"])
        self.assertEqual(plan["estimated_requests"], 9)
        self.assertEqual(plan["estimated_files"], 9)
        self.assertGreater(plan["estimated_download_kb"], 0)
        self.assertTrue(all(item["days"] == 3 for item in plan["sources"].values()))

    def test_latest_timestamp_is_overlapped_by_calendar_day_and_limited(self) -> None:
        latest = {
            source: datetime(2026, 1, 1, 23, 30, tzinfo=timezone.utc)
            for source in SOURCE_ORDER
        }
        with TemporaryDirectory() as temp_dir:
            plan = build_backfill_plan(
                latest_by_source=latest,
                start_date=None,
                end_date=date(2026, 1, 4),
                calendar_tz=ZoneInfo("Europe/Madrid"),
                max_days=2,
                raw_dir=Path(temp_dir),
                save_raw=False,
            )

        self.assertFalse(plan["ready"])
        self.assertTrue(plan["warning"])
        self.assertTrue(
            all(item["start_date"] == "2026-01-02" for item in plan["sources"].values())
        )
        self.assertTrue(all(item["days"] == 3 for item in plan["sources"].values()))


class LatestTimestampQueryTests(TestCase):
    def test_queries_only_max_timestamps_and_handles_empty_tables(self) -> None:
        class FakeCursor:
            def __init__(self) -> None:
                self.statements = []
                self.values = [(None,), (datetime(2026, 1, 2),), (None,)]

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return None

            def execute(self, statement, params=None):
                self.statements.append((statement, params))

            def fetchone(self):
                return self.values.pop(0)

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
                result = get_latest_timestamps(config)

        self.assertEqual(result[SOURCE_REE], None)
        self.assertEqual(result[SOURCE_OMIE], datetime(2026, 1, 2))
        self.assertEqual(result[SOURCE_OPEN_METEO], None)
        self.assertTrue(connection.closed)
        self.assertEqual(len(connection.fake_cursor.statements), 3)
        self.assertTrue(
            all(
                statement.lstrip().upper().startswith("SELECT")
                for statement, _ in connection.fake_cursor.statements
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
                latest_provider=lambda _config: latest,
                persist_fn=fake_persist,
                client_factory=lambda: clients,
                sleep_fn=lambda _seconds: None,
                today_fn=lambda _tz: date(2026, 1, 2),
            )
            first = service.run()
            second = service.run()

        self.assertEqual(first["total_chunks"], 6)
        self.assertEqual(first["completed_chunks"], 5)
        self.assertEqual(first["failed_chunks"], 1)
        self.assertEqual(first["status"], "partial")
        self.assertEqual(len(first["errors"]), 1)
        self.assertEqual(len(persisted_rows), 5)
        self.assertEqual(second["completed_chunks"], 5)
        self.assertEqual(len(persisted_rows), 5)
        self.assertFalse(first["save_raw"])

