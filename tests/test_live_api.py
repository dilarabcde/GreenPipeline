
import unittest
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient
from api import app


class TestLiveAPI(unittest.TestCase):

    def test_forecast_evaluation_versions(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import uncertainty_model as um

        target = (
            pd.Timestamp.now(tz="UTC").floor("h")
            - pd.Timedelta(hours=2)
        )
        recorded = target - pd.Timedelta(minutes=10)

        rows = []
        for minutes in [60, 30]:
            rows.append({
                "recorded_at_utc": recorded.isoformat(),
                "region": "eu-central-1",
                "forecast_time_utc": target.isoformat(),
                "issued_at_utc": (
                    target - pd.Timedelta(minutes=minutes)
                ).isoformat(),
                "predicted_g_per_kwh": 100.0
            })

        response = {
            "data": {
                "datetime": target.isoformat(),
                "value": 120.0,
                "isEstimated": False
            }
        }

        with TemporaryDirectory() as folder:
            history = Path(folder) / "history.csv"
            evaluation = Path(folder) / "evaluation.csv"

            pd.DataFrame(rows).to_csv(history, index=False)

            with patch.object(um, "INPUT_FILE", history), \
                 patch.object(um, "OUTPUT_FILE", evaluation), \
                 patch.object(um, "load_api_key", return_value="test-key"), \
                 patch.object(
                     um, "fetch_json_with_retry",
                     return_value=response
                 ):
                um.evaluate_forecasts()
                um.evaluate_forecasts()

            result = pd.read_csv(evaluation)

            self.assertEqual(len(result), 2)
            self.assertEqual(
                result["issued_at_utc"].nunique(), 2
            )

    def test_uncertainty_data_quality(self):
        from unittest.mock import patch
        import uncertainty_model as um

        history = pd.DataFrame([
            {
                "region": "eu-central-1",
                "recorded_at_utc": "2026-12-02T09:00:00Z",
                "forecast_time_utc": "2026-12-02T12:00:00Z",
                "issued_at_utc": "2026-12-02T08:00:00Z",
                "predicted_g_per_kwh": 100.0
            },
            {
                "region": "eu-north-1",
                "recorded_at_utc": "2026-12-02T09:00:00Z",
                "forecast_time_utc": "2026-12-02T12:00:00Z",
                "issued_at_utc": "2026-12-02T13:00:00Z",
                "predicted_g_per_kwh": 30.0
            },
            {
                "region": "eu-west-1",
                "recorded_at_utc": "2026-12-02T09:00:00Z",
                "forecast_time_utc": "2026-12-02T12:00:00Z",
                "issued_at_utc": None,
                "predicted_g_per_kwh": 200.0
            }
        ])

        evaluation = history[[
            "recorded_at_utc",
            "region",
            "forecast_time_utc",
            "predicted_g_per_kwh",
            "issued_at_utc"
        ]].copy()

        evaluation["absolute_error_g_per_kwh"] = [
            5.0, 3.0, 7.0
        ]
        evaluation["is_estimated"] = [
            False, False, False
        ]

        with patch(
            "uncertainty_model.Path.exists",
            return_value=True
        ), patch(
            "uncertainty_model.pd.read_csv",
            side_effect=[evaluation, history]
        ):
            result = um.load_region_errors()

        self.assertEqual(
            result,
            {"eu-central-1": [5.0]}
        )

    def test_forecast_versions_are_deduplicated(self):
        import csv
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import carbon_provider as cp

        def forecast(issued_at):
            return {
                "eu-central-1": [{
                    "timestamp": "2026-12-03T12:00:00Z",
                    "carbon_g_per_kwh": 100.0,
                    "issued_at_utc": issued_at
                }]
            }

        first_time = "2026-12-03T09:00:00Z"
        second_time = "2026-12-03T10:00:00Z"

        with TemporaryDirectory() as folder:
            path = Path(folder) / "test.csv"

            with patch.object(cp, "FORECAST_HISTORY_FILE", path), \
                 patch.object(
                     cp,
                     "fetch_forecast_carbon",
                     side_effect=[
                         forecast(first_time),
                         forecast(second_time),
                         forecast(second_time)
                     ]
                 ):
                cp.save_forecasts()
                cp.save_forecasts()
                cp.save_forecasts()

            with path.open(newline="", encoding="utf-8") as file:
                rows = list(csv.DictReader(file))

            self.assertEqual(len(rows), 2)
            self.assertEqual(
                [row["issued_at_utc"] for row in rows],
                [first_time, second_time]
            )

    @patch("api.schedule_job_with_uncertainty")
    @patch("api.fetch_forecast_dataframes")
    def test_uncertainty_fallback(self, mock_forecasts, mock_scheduler):
        now = pd.Timestamp.now(tz="UTC")

        mock_forecasts.return_value = {}
        mock_scheduler.return_value = {
            "mode": "fallback_balanced",
            "plan": {
                "region": "eu-north-1",
                "start": now,
                "finish": now + pd.Timedelta(minutes=33),
                "cost_usd": 0.008,
                "carbon_g": 0.37,
                "transfer_min": 0.02
            }
        }

        response = self.client.get(
            "/jobs/plan-uncertainty/1"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["scheduling_mode"],
            "fallback_balanced"
        )
        self.assertEqual(
            response.json()["selected_region"],
            "eu-north-1"
        )

    @patch(
        "uncertainty_model.get_region_uncertainty",
        return_value=5.0
    )
    @patch("api.fetch_forecast_dataframes")
    def test_uncertainty_adjusted(
        self, mock_forecasts, mock_uncertainty
    ):
        column = "Carbon intensity gCO₂eq/kWh (Life cycle)"

        hours = pd.date_range(
            start=pd.Timestamp.now(tz="UTC").floor("h"),
            periods=8,
            freq="h"
        )

        mock_forecasts.return_value = {
            "eu-central-1": pd.DataFrame(
                {column: [400.0] * 8}, index=hours
            ),
            "eu-north-1": pd.DataFrame(
                {column: [30.0] * 8}, index=hours
            ),
            "eu-west-1": pd.DataFrame(
                {column: [250.0] * 8}, index=hours
            )
        }

        response = self.client.get(
            "/jobs/plan-uncertainty/1"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()["scheduling_mode"],
            "uncertainty_adjusted"
        )
        self.assertGreater(
            response.json()["carbon_selection_score_g"], 0
        )
        self.assertEqual(mock_uncertainty.call_count, 3)

    def setUp(self):
        self.client = TestClient(app)

    def test_negative_data_size(self):
        response = self.client.get(
            "/jobs/plan-live/1",
            params={"data_size_gb": -1}
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            "Gecersiz planlama parametresi"
        )

    @patch("api.pd.read_csv")
    def test_job_not_found(self, mock_read_csv):
        mock_read_csv.return_value = pd.DataFrame({
            "job_id": [1]
        })

        response = self.client.get(
            "/jobs/plan-live/999999"
        )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json()["detail"],
            "Gorev bulunamadi"
        )

    @patch(
        "api.fetch_forecast_dataframes",
        side_effect=TimeoutError("API zaman asimi")
    )
    def test_carbon_api_unavailable(self, mock_forecasts):
        response = self.client.get(
            "/jobs/plan-live/1"
        )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(
            response.json()["detail"],
            "Karbon tahmin servisine erisilemiyor"
        )

        mock_forecasts.assert_called_once()

    def test_zero_deadline(self):
        response = self.client.get(
            "/jobs/plan-live/1",
            params={"deadline_minutes": 0}
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            "Gecersiz planlama parametresi"
        )

    @patch("api.fetch_forecast_dataframes")
    def test_impossible_deadline(self, mock_forecasts):
        hours = pd.date_range(
            start=pd.Timestamp.now(tz="UTC").floor("h"),
            periods=8,
            freq="h"
        )

        mock_forecasts.return_value = {
            region: pd.DataFrame(
                {
                    "Carbon intensity gCO₂eq/kWh (Life cycle)":
                    [100.0] * 8
                },
                index=hours
            )
            for region in (
                "eu-central-1",
                "eu-north-1",
                "eu-west-1"
            )
        }

        response = self.client.get(
            "/jobs/plan-live/1",
            params={"deadline_minutes": 1}
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            "Deadline, butce veya tahmin araligina uygun plan yok"
        )

    def test_zero_transfer_speed(self):
        response = self.client.get(
            "/jobs/plan-live/1",
            params={"transfer_speed_mbps": 0}
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            response.json()["detail"],
            "Gecersiz planlama parametresi"
        )

if __name__ == "__main__":
    unittest.main()
