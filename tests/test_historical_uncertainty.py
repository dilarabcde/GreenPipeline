
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pandas as pd

import historical_uncertainty as model


COLUMN = "Carbon intensity gCO₂eq/kWh (Life cycle)"


class TestHistoricalUncertainty(unittest.TestCase):

    def setUp(self):

        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.folder = Path(self.temp.name)
        self.history_path = self.folder / "history.csv"

        self.now = pd.Timestamp(
            "2026-12-17T12:00:00Z"
        )

        self.issued = self.now - pd.Timedelta(
            minutes=30
        )

        history = pd.DataFrame({
            "forecast_time_utc": [
                "2026-12-01T12:00:00Z"
            ],
            "retrieved_at_utc": [
                "2026-12-15T12:00:00Z"
            ],
            "actual_updated_at_utc": [
                "2026-12-14T12:00:00Z"
            ]
        })

        history.to_csv(
            self.history_path, index=False
        )

        parameters = []

        for region, base in [
            ("eu-central-1", 10),
            ("eu-north-1", 2),
            ("eu-west-1", 30)
        ]:
            for horizon in range(1, 7):

                parameters.append({
                    "region": region,
                    "horizon_group": horizon,
                    "samples": 56,
                    "mae": base + horizon,
                    "p90": 2 * (base + horizon)
                })

        self.stats = pd.DataFrame(parameters)

        self.stats.to_csv(
            self.folder / "uncertainty_parameters.csv",
            index=False
        )

        output_patch = patch.object(
            model, "OUTPUT", self.folder
        )

        history_patch = patch.object(
            model, "DATA_PATH", self.history_path
        )

        output_patch.start()
        history_patch.start()

        self.addCleanup(output_patch.stop)
        self.addCleanup(history_patch.stop)

    def make_frame(self):

        index = pd.date_range(
            start=self.now,
            periods=7,
            freq="h"
        )

        return pd.DataFrame({
            COLUMN: [100.0] * 7,
            "issued_at_utc": [
                self.issued.isoformat()
            ] * 7
        }, index=index)

    def test_horizon_specific_penalty(self):

        data = {
            "eu-central-1": self.make_frame()
        }

        adjusted, mode = (
            model.prepare_horizon_uncertainty_data(
                data, self.now
            )
        )

        self.assertEqual(
            mode, "uncertainty_adjusted"
        )

        self.assertEqual(
            adjusted["eu-central-1"][COLUMN]
            .iloc[:6].tolist(),
            [111, 112, 113, 114, 115, 116]
        )

    def test_region_specific_penalty(self):

        data = {
            region: self.make_frame()
            for region in [
                "eu-central-1",
                "eu-north-1",
                "eu-west-1"
            ]
        }

        adjusted, mode = (
            model.prepare_horizon_uncertainty_data(
                data, self.now
            )
        )

        self.assertEqual(
            mode, "uncertainty_adjusted"
        )

        expected = {
            "eu-central-1": 111,
            "eu-north-1": 103,
            "eu-west-1": 131
        }

        for region, value in expected.items():
            self.assertEqual(
                adjusted[region][COLUMN].iloc[0],
                value
            )

    def test_unsupported_horizon(self):

        data = {
            "eu-central-1": self.make_frame()
        }

        adjusted, mode = (
            model.prepare_horizon_uncertainty_data(
                data, self.now
            )
        )

        self.assertEqual(
            mode, "uncertainty_adjusted"
        )

        self.assertTrue(
            pd.isna(
                adjusted["eu-central-1"][COLUMN]
                .iloc[6]
            )
        )

    def test_future_issued_forecast(self):

        frame = self.make_frame()

        frame.iloc[
            1, frame.columns.get_loc("issued_at_utc")
        ] = (
            self.now + pd.Timedelta(minutes=10)
        ).isoformat()

        adjusted, mode = (
            model.prepare_horizon_uncertainty_data(
                {"eu-central-1": frame},
                self.now
            )
        )

        self.assertEqual(
            mode, "uncertainty_adjusted"
        )

        self.assertTrue(
            pd.isna(
                adjusted["eu-central-1"][COLUMN]
                .iloc[1]
            )
        )

    def test_calibration_not_available(self):

        data = {
            "eu-central-1": self.make_frame()
        }

        adjusted, mode = (
            model.prepare_horizon_uncertainty_data(
                data,
                pd.Timestamp("2026-12-10T12:00:00Z")
            )
        )

        self.assertEqual(
            mode, "fallback_balanced"
        )

        self.assertIs(adjusted, data)

    def test_missing_parameters(self):

        path = (
            self.folder
            / "uncertainty_parameters.csv"
        )

        path.unlink()

        data = {
            "eu-central-1": self.make_frame()
        }

        _, mode = (
            model.prepare_horizon_uncertainty_data(
                data, self.now
            )
        )

        self.assertEqual(
            mode, "fallback_balanced"
        )

    def test_missing_issued_time(self):

        frame = self.make_frame().drop(
            columns=["issued_at_utc"]
        )

        _, mode = (
            model.prepare_horizon_uncertainty_data(
                {"eu-central-1": frame},
                self.now
            )
        )

        self.assertEqual(
            mode, "fallback_balanced"
        )

    def test_insufficient_samples(self):

        stats = self.stats.copy()
        stats["samples"] = 10

        stats.to_csv(
            self.folder / "uncertainty_parameters.csv",
            index=False
        )

        _, mode = (
            model.prepare_horizon_uncertainty_data(
                {"eu-central-1": self.make_frame()},
                self.now
            )
        )

        self.assertEqual(
            mode, "fallback_balanced"
        )

    def test_original_forecast_preserved(self):

        frame = self.make_frame()
        original = frame.copy(deep=True)

        model.prepare_horizon_uncertainty_data(
            {"eu-central-1": frame},
            self.now
        )

        pd.testing.assert_frame_equal(
            frame, original
        )

    def test_p90_penalty(self):

        adjusted, mode = (
            model.prepare_horizon_uncertainty_data(
                {"eu-central-1": self.make_frame()},
                self.now,
                metric="p90"
            )
        )

        self.assertEqual(
            mode, "uncertainty_adjusted"
        )

        self.assertEqual(
            adjusted["eu-central-1"][COLUMN].iloc[0],
            122
        )

    def test_common_candidate_sets(self):

        from aws_planner import plan_aws_job

        forecasts = {
            region: self.make_frame()
            for region in [
                "eu-central-1",
                "eu-north-1",
                "eu-west-1"
            ]
        }

        candidates = [
            {
                "region": region,
                "estimated_cost_usd": 0.001,
                "estimated_duration_seconds": 60
            }
            for region in forecasts
        ]

        candidate_sets = {}

        with patch(
            "aws_planner.build_aws_candidates",
            return_value=candidates
        ):

            for strategy in [
                "balanced",
                "multi_objective",
                "uncertainty"
            ]:

                result = plan_aws_job(
                    job_id=1001,
                    deadline=self.now + pd.Timedelta(hours=7),
                    strategy=strategy,
                    max_cost_usd=0.01,
                    reference_time=self.now,
                    forecast_snapshot=forecasts,
                    common_candidates=True
                )

                evaluated = result[
                    "decision_details"
                ]["evaluated_plans"]

                candidate_sets[strategy] = {
                    (
                        p["region"],
                        p["scheduled_start"]
                    )
                    for p in evaluated
                }

                self.assertEqual(
                    result["candidate_count"], 18
                )

                self.assertEqual(
                    len(candidate_sets[strategy]), 18
                )

                if strategy == "uncertainty":
                    self.assertEqual(
                        result["mode"],
                        "uncertainty_adjusted"
                    )

        self.assertEqual(
            candidate_sets["balanced"],
            candidate_sets["multi_objective"]
        )

        self.assertEqual(
            candidate_sets["balanced"],
            candidate_sets["uncertainty"]
        )


if __name__ == "__main__":
    unittest.main()
