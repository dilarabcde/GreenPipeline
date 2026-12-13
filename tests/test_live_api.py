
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
        evaluation["published_g_per_kwh"] = [
            105.0, 33.0, 207.0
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
class TestAWSPlanning(unittest.TestCase):

    def test_aws_job_catalog(self):
        from aws_job_catalog import list_aws_jobs

        jobs = list_aws_jobs()

        self.assertEqual(len(jobs), 5)

        self.assertEqual(
            {job["job_id"] for job in jobs},
            {1001, 1002, 1003, 1004, 1005}
        )

    def test_invalid_aws_job(self):
        from aws_job_catalog import get_aws_job

        with self.assertRaises(ValueError):
            get_aws_job(999999)

    def test_catalog_copy_protection(self):
        from aws_job_catalog import get_aws_job

        job = get_aws_job(1001)
        original_name = job["name"]

        job["name"] = "Modified"

        self.assertEqual(
            get_aws_job(1001)["name"],
            original_name
        )

    def test_dataset_sha256(self):
        from aws_job_catalog import list_aws_jobs

        for job in list_aws_jobs():
            self.assertRegex(
                job["dataset_sha256"],
                r"^[a-f0-9]{64}$"
            )

            self.assertGreater(
                job["data_size_bytes"], 0
            )

    def test_large_dataset_timeout(self):
        from aws_job_catalog import get_aws_job

        small = get_aws_job(1004)
        large = get_aws_job(1005)

        self.assertEqual(
            large["timeout_seconds"], 300
        )

        self.assertEqual(
            small.get("timeout_seconds", 120), 120
        )

        self.assertGreater(
            large["data_size_bytes"],
            small["data_size_bytes"]
        )

        self.assertEqual(
            small["image_version"],
            large["image_version"]
        )

    @patch("aws_executor.get_ecs_client")
    def test_aws_dry_run(self, mock_ecs):
        from aws_executor import start_task

        result = start_task(
            region="eu-central-1",
            dry_run=True,
            job_id=1005
        )

        self.assertFalse(result["task_started"])

        self.assertEqual(
            result["execution_mode"],
            "dry_run"
        )

        self.assertEqual(
            result["parameters"]["taskDefinition"],
            "greenpipeline-external:4"
        )

        mock_ecs.assert_not_called()

    @patch("aws_executor.get_ecs_client")
    def test_aws_execution_disabled(self, mock_ecs):
        from aws_executor import start_task

        with patch.dict(
            "os.environ",
            {"AWS_EXECUTION_ENABLED": "false"}
        ):
            with self.assertRaisesRegex(
                RuntimeError, "kapalı"
            ):
                start_task(
                    region="eu-central-1",
                    dry_run=False,
                    client_token="test-token",
                    job_id=1001
                )

        mock_ecs.assert_not_called()

    @patch("aws_executor.start_task")
    def test_aws_confirmation_required(self, mock_start):
        from aws_executor import execute_aws_job

        with self.assertRaisesRegex(
            ValueError, "onayı gerekli"
        ):
            execute_aws_job(
                region="eu-central-1",
                confirmed=False,
                job_id=1001
            )

        mock_start.assert_not_called()

    def test_valid_execution_window(self):
        from datetime import datetime, timezone, timedelta
        from aws_executor import validate_execution_window

        now = datetime.now(timezone.utc)

        result = validate_execution_window(
            scheduled_start=(
                now - timedelta(seconds=5)
            ).isoformat(),
            deadline=(
                now + timedelta(minutes=10)
            ).isoformat(),
            required_seconds=120
        )

        self.assertTrue(result["deadline_valid"])

    def test_future_execution_rejected(self):
        from datetime import datetime, timezone, timedelta
        from aws_executor import validate_execution_window

        now = datetime.now(timezone.utc)

        with self.assertRaisesRegex(
            ValueError, "henüz gelmedi"
        ):
            validate_execution_window(
                scheduled_start=(
                    now + timedelta(minutes=5)
                ).isoformat(),
                deadline=(
                    now + timedelta(minutes=20)
                ).isoformat(),
                required_seconds=120
            )

    def test_insufficient_execution_window(self):
        from datetime import datetime, timezone, timedelta
        from aws_executor import validate_execution_window

        now = datetime.now(timezone.utc)

        with self.assertRaisesRegex(
            ValueError, "yeterli süre yok"
        ):
            validate_execution_window(
                scheduled_start=(
                    now - timedelta(seconds=5)
                ).isoformat(),
                deadline=(
                    now + timedelta(seconds=60)
                ).isoformat(),
                required_seconds=120
            )

    def test_multi_objective_selection(self):
        from aws_planner import select_multi_objective_plan

        now = pd.Timestamp.now(tz="UTC")

        plans = [
            {
                "region": "eu-central-1",
                "estimated_cost_usd": 0.001,
                "risk_adjusted_intensity": 400.0,
                "estimated_finish": (
                    now + pd.Timedelta(minutes=2)
                ).isoformat()
            },
            {
                "region": "eu-north-1",
                "estimated_cost_usd": 0.002,
                "risk_adjusted_intensity": 30.0,
                "estimated_finish": (
                    now + pd.Timedelta(minutes=2)
                ).isoformat()
            }
        ]

        carbon_plan = select_multi_objective_plan(
            plans,
            cost_weight=0.2,
            carbon_weight=0.6,
            time_weight=0.2
        )

        cost_plan = select_multi_objective_plan(
            plans,
            cost_weight=0.6,
            carbon_weight=0.2,
            time_weight=0.2
        )

        self.assertEqual(
            carbon_plan["region"], "eu-north-1"
        )

        self.assertEqual(
            cost_plan["region"], "eu-central-1"
        )

        self.assertAlmostEqual(
            carbon_plan["optimization_score"], 0.2
        )
class TestFinalValidation(unittest.TestCase):

    def test_task_specific_timeout(self):
        from contextlib import nullcontext
        from aws_executor import execute_aws_job

        now = pd.Timestamp.now(tz="UTC")

        with patch(
            "aws_executor.execution_guard",
            return_value=nullcontext()
        ), patch(
            "aws_executor.validate_execution_window"
        ) as mock_window, patch(
            "aws_executor.start_task",
            return_value={"task_arn": "test-task"}
        ) as mock_start, patch(
            "aws_executor.wait_for_task",
            return_value={"successful": False}
        ) as mock_wait, patch(
            "database.save_aws_run",
            return_value=1
        ):

            execute_aws_job(
                region="eu-central-1",
                confirmed=True,
                client_token="test-token",
                scheduled_start=now.isoformat(),
                deadline=(
                    now + pd.Timedelta(minutes=10)
                ).isoformat(),
                required_seconds=120,
                job_id=1005
            )

            self.assertEqual(
                mock_window.call_args.kwargs[
                    "required_seconds"
                ],
                300
            )

            self.assertEqual(
                mock_start.call_args.kwargs["job_id"],
                1005
            )

            mock_wait.assert_called_once_with(
                "eu-central-1",
                "test-task",
                timeout_seconds=300
            )

    def test_temporal_optimization(self):
        from aws_planner import select_multi_objective_plan

        now = pd.Timestamp.now(tz="UTC")

        plans = [
            {
                "region": "eu-north-1",
                "scheduled_start": now.isoformat(),
                "estimated_finish": (
                    now + pd.Timedelta(minutes=2)
                ).isoformat(),
                "estimated_cost_usd": 0.001,
                "risk_adjusted_intensity": 40.0
            },
            {
                "region": "eu-north-1",
                "scheduled_start": (
                    now + pd.Timedelta(hours=1)
                ).isoformat(),
                "estimated_finish": (
                    now + pd.Timedelta(minutes=62)
                ).isoformat(),
                "estimated_cost_usd": 0.001,
                "risk_adjusted_intensity": 20.0
            }
        ]

        selected = select_multi_objective_plan(
            plans,
            cost_weight=0,
            carbon_weight=1,
            time_weight=0
        )

        self.assertEqual(
            selected["scheduled_start"],
            plans[1]["scheduled_start"]
        )

    def test_estimated_forecast_recheck(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import uncertainty_model as um

        target = (
            pd.Timestamp.now(tz="UTC").floor("h")
            - pd.Timedelta(hours=2)
        )

        history_row = {
            "recorded_at_utc": (
                target - pd.Timedelta(minutes=10)
            ).isoformat(),
            "issued_at_utc": (
                target - pd.Timedelta(minutes=30)
            ).isoformat(),
            "region": "eu-central-1",
            "forecast_time_utc": target.isoformat(),
            "predicted_g_per_kwh": 100.0
        }

        estimated_response = {
            "data": {
                "datetime": target.isoformat(),
                "value": 120.0,
                "isEstimated": True
            }
        }

        actual_response = {
            "data": {
                "datetime": target.isoformat(),
                "value": 110.0,
                "isEstimated": False
            }
        }

        with TemporaryDirectory() as folder:
            history = Path(folder) / "history.csv"
            evaluation = Path(folder) / "evaluation.csv"

            pd.DataFrame([
                history_row
            ]).to_csv(history, index=False)

            with patch.object(
                um, "INPUT_FILE", history
            ), patch.object(
                um, "OUTPUT_FILE", evaluation
            ), patch.object(
                um, "load_api_key",
                return_value="test-key"
            ), patch.object(
                um, "fetch_json_with_retry",
                side_effect=[
                    estimated_response,
                    actual_response
                ]
            ) as mock_fetch:

                um.evaluate_forecasts()

                self.assertFalse(
                    evaluation.exists()
                )

                um.evaluate_forecasts()

                self.assertTrue(
                    evaluation.exists()
                )

                um.evaluate_forecasts()

                self.assertEqual(
                    mock_fetch.call_count, 2
                )

            result = pd.read_csv(evaluation)

            self.assertEqual(len(result), 1)

            self.assertEqual(
                result.iloc[0][
                    "absolute_error_g_per_kwh"
                ],
                10.0
            )

            self.assertFalse(
                bool(result.iloc[0]["is_estimated"])
            )
if __name__ == "__main__":
    unittest.main()
