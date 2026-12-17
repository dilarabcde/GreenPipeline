
import pandas as pd
import sys

from decision_engine import (
    load_carbon_data,
    schedule_job,
    estimate_emissions
)
from cost_model import calculate_total_cost


def run_local_experiment():
    # Aynı görevleri bütün yöntemlerde kullanacağız
    jobs = pd.read_csv("data/jobs_stress_fargate.csv")
    carbon_data = load_carbon_data()


    def run_baseline(job):
        """Görevi verinin bulunduğu bölgede hemen çalıştır."""
        region = job["data_region"]
        start = pd.to_datetime(job["arrival_time"], utc=True)
        deadline = pd.to_datetime(job["deadline"], utc=True)

        finish = start + pd.Timedelta(
            minutes=float(job["duration_min"])
        )

        _, _, cost = calculate_total_cost(job, region)

        carbon = estimate_emissions(
            job, region, start, carbon_data
        )

        return {
            "region": region,
            "cost_usd": cost,
            "carbon_g": carbon,
            "deadline_met": finish <= deadline
        }


    results = []

    for _, job in jobs.iterrows():

        baseline = run_baseline(job)

        # Karbon odaklı: bütçe sınırı yok
        carbon_only = schedule_job(
            job, carbon_data, max_cost_usd=float("inf")
        )

        # GreenPipeline: 0.25 dolar bütçe sınırı var
        greenpipeline = schedule_job(job, carbon_data)

        methods = {
            "Baseline": baseline,
            "Carbon-only": carbon_only,
            "GreenPipeline": greenpipeline
        }

        for method, decision in methods.items():

            if decision is None:
                results.append({
                    "job_id": job["job_id"],
                    "method": method,
                    "region": "No feasible option",
                    "cost_usd": None,
                    "carbon_g": None,
                    "deadline_met": False
                })
                continue

            # Zamanlayıcı uygun seçenekleri zaten
            # deadline koşuluna göre filtreliyor.
            deadline_met = (
                baseline["deadline_met"]
                if method == "Baseline"
                else True
            )

            results.append({
                "job_id": job["job_id"],
                "method": method,
                "region": decision["region"],
                "cost_usd": decision["cost_usd"],
                "carbon_g": decision["carbon_g"],
                "deadline_met": deadline_met
            })


    df = pd.DataFrame(results)

    summary = df.groupby("method").agg(
        total_jobs=("job_id", "count"),
        completed=("deadline_met", "sum"),
        total_cost=("cost_usd", "sum"),
        total_carbon=("carbon_g", "sum")
    )

    summary["missed_jobs"] = (
        summary["total_jobs"] - summary["completed"]
    )

    print("\nGREENPIPELINE DENEY SONUÇLARI")
    print(summary.round(4).to_string())

    print("\nBÖLGE DAĞILIMI")
    print(pd.crosstab(df["method"], df["region"]))

    df.to_csv("data/experiment_results.csv", index=False)
    summary.to_csv("data/experiment_summary.csv")

    print("\nDeney sonuçları kaydedildi.")

def run_aws_experiment():

    from pathlib import Path
    from itertools import product
    from unittest.mock import patch
    import json

    from aws_planner import plan_aws_job
    from carbon_provider import fetch_forecast_dataframes

    output = Path("data/aws_experiments/final")
    output.mkdir(parents=True, exist_ok=True)

    jobs = [1001, 1002, 1003, 1004, 1005]

    strategies = [
        "balanced",
        "multi_objective",
        "uncertainty"
    ]

    deadlines = [10, 60, 180]
    budgets = [0.0005, 0.001, 0.01]

    profiles = pd.read_csv(
        "data/aws_experiments/"
        "multi_time_profiles_20261213T181430399260Z.csv"
    )

    assert len(profiles) == 15
    assert profiles["sample_count"].eq(4).all()

    forecasts = fetch_forecast_dataframes()
    now = pd.Timestamp.now(tz="UTC")
    stamp = now.strftime("%Y%m%dT%H%M%S%fZ")

    for region, frame in forecasts.items():
        frame.to_csv(
            output / f"forecast_{region}_{stamp}.csv"
        )

    profiles.to_csv(
        output / f"profiles_{stamp}.csv",
        index=False
    )

    rows = []
    failures = []
    details = []

    for job_id, minutes, budget in product(
        jobs, deadlines, budgets
    ):

        deadline = now + pd.Timedelta(minutes=minutes)

        candidates = profiles[
            profiles["job_id"] == job_id
        ].to_dict("records")

        assert len(candidates) == 3
        assert len({c["region"] for c in candidates}) == 3

        results = {}
        errors = {}

        with patch(
            "aws_planner.build_aws_candidates",
            return_value=candidates
        ):

            for strategy in strategies:

                try:
                    results[strategy] = plan_aws_job(
                        job_id=job_id,
                        deadline=deadline,
                        strategy=strategy,
                        max_cost_usd=budget,
                        reference_time=now,
                        forecast_snapshot=forecasts,
                        common_candidates=True
                    )

                except ValueError as error:
                    errors[strategy] = str(error)

        if errors:
            failures.append({
                "job_id": job_id,
                "deadline_minutes": minutes,
                "budget_usd": budget,
                "successful_strategies": list(results),
                "errors": errors
            })
            continue

        candidate_sets = []

        for result in results.values():

            evaluated = result["decision_details"][
                "evaluated_plans"
            ]

            keys = {
                (p["region"], p["scheduled_start"])
                for p in evaluated
            }

            assert len(keys) == result["candidate_count"]
            candidate_sets.append(keys)

        assert (
            candidate_sets[0]
            == candidate_sets[1]
            == candidate_sets[2]
        )

        for strategy, result in results.items():

            plan = result["plan"]

            expected_mode = (
                "uncertainty_adjusted"
                if strategy == "uncertainty"
                else strategy
            )

            assert result["mode"] == expected_mode

            start = pd.Timestamp(
                plan["scheduled_start"]
            )

            finish = pd.Timestamp(
                plan["estimated_finish"]
            )

            cost = float(plan["estimated_cost_usd"])

            reserved = float(plan["reserved_seconds"])

            assert now <= start <= finish <= deadline
            assert cost <= budget

            assert (
                start + pd.Timedelta(seconds=reserved)
                <= deadline
            )

            rows.append({
                "snapshot_time_utc": now.isoformat(),
                "job_id": job_id,
                "deadline_minutes": minutes,
                "budget_usd": budget,
                "strategy": strategy,
                "mode": result["mode"],
                "region": plan["region"],
                "predicted_carbon_intensity":
                    plan["predicted_carbon_intensity"],
                "risk_adjusted_intensity":
                    plan["risk_adjusted_intensity"],
                "estimated_cost_usd": cost,
                "duration_seconds":
                    plan["estimated_duration_seconds"],
                "waiting_seconds":
                    (start - now).total_seconds(),
                "completion_seconds":
                    (finish - now).total_seconds(),
                "scheduled_start": start.isoformat(),
                "estimated_finish": finish.isoformat(),
                "candidate_count":
                    result["candidate_count"],
                "deadline_feasible": True
            })

            details.append({
                "job_id": job_id,
                "deadline_minutes": minutes,
                "budget_usd": budget,
                "strategy": strategy,
                "result": result
            })

    df = pd.DataFrame(rows)

    df.to_csv(
        output / f"results_{stamp}.csv",
        index=False
    )

    for name, content in [
        ("failures", failures),
        ("details", details)
    ]:
        (output / f"{name}_{stamp}.json").write_text(
            json.dumps(content, indent=2, default=str),
            encoding="utf-8"
        )

    print("\nBEKLENEN PLANLAMA: 135")
    print("BASARILI ESLESTIRILMIS PLAN:", len(df))
    print("BASARISIZ SENARYO:", len(failures))

    if df.empty:
        print("Karsilastirilabilir sonuc yok.")
        return

    summary = df.groupby("strategy").agg(
        plans=("strategy", "size"),
        mean_carbon=("predicted_carbon_intensity", "mean"),
        mean_cost=("estimated_cost_usd", "mean"),
        mean_duration=("duration_seconds", "mean"),
        mean_waiting=("waiting_seconds", "mean"),
        mean_completion=("completion_seconds", "mean")
    )

    summary.to_csv(output / f"summary_{stamp}.csv")

    print("\nALGORITMA OZETI:")
    print(summary.round(6).to_string())

    print("\nBOLGE DAGILIMI:")
    print(pd.crosstab(df["strategy"], df["region"]))

    print("\nSonuclar kaydedildi:", output)


if __name__ == "__main__":

    if "--aws" in sys.argv:
        run_aws_experiment()
    else:
        run_local_experiment()
