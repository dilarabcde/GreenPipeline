
import unittest
from unittest.mock import patch

import pandas as pd
from fastapi.testclient import TestClient
from api import app


class TestLiveAPI(unittest.TestCase):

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
