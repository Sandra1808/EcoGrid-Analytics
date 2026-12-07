import os
import sys
import unittest
import warnings
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pandas as pd

API_ROOT = Path(__file__).resolve().parent.parent
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))

from src.services.prediction_service import DailyPredictionService


class TestDailyPredictionService(unittest.TestCase):
    def test_joblib_and_json_models_match_for_24_ordered_features(self) -> None:
        joblib_path = API_ROOT.parent.parent / "models" / "modelo_xgboost_demanda - copia.joblib"
        json_path = API_ROOT / "models" / "modelo_xgboost_demanda.json"
        future_times = pd.date_range("2026-11-25T00:00:00Z", periods=24, freq="h")
        features = [
            "hour", "dayofweek", "month", "dayofyear", "hour_sin", "hour_cos",
            "dow_sin", "dow_cos", "year_sin", "year_cos", "lag_24h", "lag_168h",
        ]
        inputs = pd.DataFrame(index=future_times)
        inputs["hour"] = future_times.hour
        inputs["dayofweek"] = future_times.dayofweek
        inputs["month"] = future_times.month
        inputs["dayofyear"] = future_times.dayofyear
        inputs["hour_sin"] = np.sin(2 * np.pi * inputs["hour"] / 24)
        inputs["hour_cos"] = np.cos(2 * np.pi * inputs["hour"] / 24)
        inputs["dow_sin"] = np.sin(2 * np.pi * inputs["dayofweek"] / 7)
        inputs["dow_cos"] = np.cos(2 * np.pi * inputs["dayofweek"] / 7)
        inputs["year_sin"] = np.sin(2 * np.pi * inputs["dayofyear"] / 365.25)
        inputs["year_cos"] = np.cos(2 * np.pi * inputs["dayofyear"] / 365.25)
        inputs["lag_24h"] = np.linspace(24000, 33000, 24)
        inputs["lag_168h"] = np.linspace(25000, 32000, 24)
        inputs = inputs[features]

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with patch.dict(os.environ, {"PREDICTION_MODEL_PATH": str(joblib_path)}):
                joblib_predictions = DailyPredictionService()._get_model().predict(inputs)
            with patch.dict(os.environ, {"PREDICTION_MODEL_PATH": str(json_path)}):
                json_predictions = DailyPredictionService()._get_model().predict(inputs)

        joblib_predictions = np.asarray(joblib_predictions, dtype=float).reshape(-1)
        json_predictions = np.asarray(json_predictions, dtype=float).reshape(-1)
        differences = np.abs(joblib_predictions - json_predictions)

        self.assertEqual(list(inputs.columns), features)
        self.assertEqual(len(joblib_predictions), 24)
        self.assertEqual(len(json_predictions), 24)
        self.assertTrue(np.isfinite(joblib_predictions).all())
        self.assertTrue(np.isfinite(json_predictions).all())
        self.assertTrue(np.allclose(joblib_predictions, json_predictions, rtol=1e-6, atol=1e-6))
        self.assertLessEqual(float(differences.max()), 1e-6)

    def test_joblib_prediction_flow_uses_mocked_http_and_never_oracle(self) -> None:
        joblib_path = API_ROOT.parent.parent / "models" / "modelo_xgboost_demanda - copia.joblib"
        now = pd.Timestamp.now(tz="UTC").floor("h")
        timestamps = pd.date_range(now - pd.Timedelta(hours=220), now, freq="h")
        history_rows = [
            {"fechaHora": timestamp.isoformat().replace("+00:00", "Z"), "demandaRealMw": 30000.0 + index}
            for index, timestamp in enumerate(timestamps)
        ]
        history_response = MagicMock()
        history_response.raise_for_status.return_value = None
        history_response.json.return_value = history_rows
        save_response = MagicMock()
        save_response.raise_for_status.return_value = None
        save_response.json.return_value = {"guardadas": 24}

        env = {
            "PREDICTION_MODEL_PATH": str(joblib_path),
            "SPRING_PREDICTIONS_API_KEY": "test-api-key",
            "PREDICTION_MODEL_ID": "1",
        }
        with warnings.catch_warnings(), patch.dict(os.environ, env, clear=False), \
             patch("src.services.prediction_service.requests.get", return_value=history_response) as get_mock, \
             patch("src.services.prediction_service.requests.post", return_value=save_response) as post_mock:
            warnings.simplefilter("ignore", UserWarning)
            result = DailyPredictionService().predict_and_save()

        payload = post_mock.call_args.kwargs["json"]
        values = np.asarray([item["demandaPredichaMw"] for item in payload["predicciones"]])
        self.assertEqual(result["guardadas"], 24)
        self.assertEqual(len(payload["predicciones"]), 24)
        self.assertTrue(np.isfinite(values).all())
        self.assertEqual(get_mock.call_count, 1)
        self.assertEqual(post_mock.call_count, 1)

    def test_demanda_historica_and_predicciones_lote_send_api_key_header(self) -> None:
        now = pd.Timestamp.now(tz="UTC").floor("h")
        timestamps = pd.date_range(now - pd.Timedelta(hours=220), now, freq="h")
        history_rows = [
            {
                "fechaHora": timestamp.isoformat().replace("+00:00", "Z"),
                "demandaRealMw": 30000.0 + float(index),
            }
            for index, timestamp in enumerate(timestamps)
        ]

        history_response = MagicMock()
        history_response.raise_for_status.return_value = None
        history_response.json.return_value = history_rows

        save_response = MagicMock()
        save_response.raise_for_status.return_value = None
        save_response.json.return_value = {"guardadas": 24}

        mock_model = MagicMock()
        mock_model.predict.return_value = np.full(24, 30000.0)

        env = {
            "SPRING_API_BASE_URL": "http://127.0.0.1:8080",
            "SPRING_PREDICTIONS_API_KEY": "test-api-key",
            "PREDICTION_MODEL_ID": "1",
        }

        with patch.dict(os.environ, env, clear=False), \
             patch("src.services.prediction_service.requests.get", return_value=history_response) as get_mock, \
             patch("src.services.prediction_service.requests.post", return_value=save_response) as post_mock, \
             patch.object(DailyPredictionService, "_get_model", return_value=mock_model):
            result = DailyPredictionService().predict_and_save()

        expected_headers = {"X-API-Key": "test-api-key"}
        get_headers = get_mock.call_args.kwargs["headers"]
        post_headers = post_mock.call_args.kwargs["headers"]

        self.assertEqual(get_headers, expected_headers)
        self.assertEqual(post_headers, expected_headers)
        self.assertEqual(result["guardadas"], 24)


if __name__ == "__main__":
    unittest.main()
