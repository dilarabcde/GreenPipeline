from aws_job_catalog import get_aws_job
from aws_executor import REGION_CONFIGS
from database import get_aws_benchmark


def get_region_profiles(job_id):

    job = get_aws_job(job_id)
    profiles = {}

    for region in [
        "eu-central-1",
        "eu-north-1",
        "eu-west-1"
    ]:

        config = REGION_CONFIGS.get(region, {})

        benchmark = get_aws_benchmark(
            job["dataset_sha256"],
            region,
            job_id=job["job_id"],
            image_version=job["image_version"]
        )

        enabled = config.get("enabled", False)
        sample_count = benchmark["sample_count"]

        profiles[region] = {
            "region": region,
            "infrastructure_enabled": enabled,
            "sample_count": sample_count,
            "benchmark_available": sample_count > 0,
            "planning_eligible": (
                enabled and sample_count > 0
            ),
            "measurement_confidence": (
                "unavailable" if sample_count == 0
                else "preliminary" if sample_count < 10
                else "multiple_samples"
            ),
            "benchmark": benchmark
        }

    return profiles
def estimate_execution_duration(job_id, region):

    profiles = get_region_profiles(job_id)
    profile = profiles.get(region)

    if not profile or not profile["planning_eligible"]:
        raise ValueError(
            "Bölge için yeterli altyapı veya ölçüm bulunmuyor."
        )

    benchmark = profile["benchmark"]

    startup = benchmark["max_startup_seconds"]
    transfer = benchmark["max_transfer_seconds"]
    processing = benchmark["max_processing_seconds"]
    lifecycle = benchmark["max_lifecycle_seconds"]

    if any(
        value is None or value < 0
        for value in [startup, transfer, processing, lifecycle]
    ):
        raise ValueError("Performans ölçümleri eksik veya geçersiz.")

    observed_components = startup + transfer + processing

    return {
        "job_id": job_id,
        "region": region,
        "sample_count": profile["sample_count"],
        "startup_seconds": startup,
        "transfer_seconds": transfer,
        "processing_seconds": processing,
        "observed_components_seconds": observed_components,
        "observed_max_lifecycle_seconds": lifecycle,
        "estimated_duration_seconds": max(
            observed_components,
            lifecycle
        ),
        "measurement_confidence": profile[
            "measurement_confidence"
        ],
        "duration_source": "aws_fargate_benchmark",
        "deadline_guaranteed": False
    }
def build_aws_candidates(job_id):
    from cost_model import calculate_aws_cost

    job = get_aws_job(job_id)
    profiles = get_region_profiles(job_id)

    candidates = []

    for region, profile in profiles.items():

        if not profile["planning_eligible"]:
            continue

        duration = estimate_execution_duration(
            job_id, region
        )

        cost = calculate_aws_cost(
            job,
            region,
            duration["estimated_duration_seconds"]
        )

        candidates.append({
            "job_id": job_id,
            "region": region,
            **duration,
            **cost
        })

    return candidates
def plan_aws_job(
    job_id,
    deadline,
    strategy="uncertainty",
    max_cost_usd=0.25
):
    import math
    import pandas as pd

    from carbon_provider import fetch_forecast_dataframes
    from uncertainty_model import prepare_uncertainty_carbon_data

    if strategy not in ("balanced", "uncertainty"):
        raise ValueError("Geçersiz planlama stratejisi.")

    if not math.isfinite(max_cost_usd) or max_cost_usd <= 0:
        raise ValueError("Geçersiz maliyet sınırı.")

    column = "Carbon intensity gCO₂eq/kWh (Life cycle)"

    now = pd.Timestamp.now(tz="UTC")
    deadline = pd.Timestamp(deadline)

    if deadline.tzinfo is None:
        raise ValueError("Deadline saat dilimi içermelidir.")

    deadline = deadline.tz_convert("UTC")

    if deadline <= now:
        raise ValueError("Deadline geçmişte olamaz.")

    candidates = build_aws_candidates(job_id)

    if not candidates:
        raise ValueError("Planlanabilir AWS bölgesi bulunamadı.")

    forecasts = fetch_forecast_dataframes()

    forecasts = {
        candidate["region"]: forecasts[candidate["region"]]
        for candidate in candidates
        if candidate["region"] in forecasts
        and not forecasts[candidate["region"]].empty
    }

    if not forecasts:
        raise ValueError("Kullanılabilir karbon tahmini yok.")

    adjusted = forecasts
    mode = "balanced"

    if strategy == "uncertainty":
        adjusted, mode = prepare_uncertainty_carbon_data(
            forecasts
        )

    def average_intensity(frame, start, finish):
        cursor = start
        total = 0.0
        seconds = 0.0

        while cursor < finish:
            hour = cursor.floor("h")

            if hour not in frame.index:
                return None

            value = float(frame.loc[hour, column])

            if not math.isfinite(value) or value < 0:
                return None

            end = min(
                finish,
                hour + pd.Timedelta(hours=1)
            )

            interval = (end - cursor).total_seconds()

            total += value * interval
            seconds += interval
            cursor = end

        return total / seconds if seconds > 0 else None

    plans = []

    for candidate in candidates:
        region = candidate["region"]

        if region not in forecasts:
            continue

        if candidate["estimated_cost_usd"] > max_cost_usd:
            continue

        duration = candidate["estimated_duration_seconds"]

        reserved_seconds = max(duration, 120)

        latest_start = deadline - pd.Timedelta(
            seconds=reserved_seconds
        )

        possible_starts = [now]

        possible_starts.extend(
            timestamp
            for timestamp in forecasts[region].index
            if now < timestamp <= latest_start
        )

        for start in possible_starts:

            if start > latest_start:
                continue

            finish = start + pd.Timedelta(
                seconds=duration
            )

            predicted = average_intensity(
                forecasts[region], start, finish
            )

            risk_adjusted = average_intensity(
                adjusted[region], start, finish
            )

            if predicted is None or risk_adjusted is None:
                continue

            plans.append({
                **candidate,
                "scheduled_start": start.isoformat(),
                "estimated_finish": finish.isoformat(),
                "deadline": deadline.isoformat(),
                "reserved_seconds": reserved_seconds,
                "predicted_carbon_intensity": predicted,
                "risk_adjusted_intensity": risk_adjusted,
                "estimated_carbon_g": None,
                "carbon_source": "electricity_maps_forecast",
                "strategy": strategy,
                "mode": mode
            })

    if not plans:
        raise ValueError(
            "Deadline, maliyet ve karbon verisi "
            "koşullarını sağlayan plan bulunamadı."
        )

    cheapest = min(
        plan["estimated_cost_usd"] for plan in plans
    )

    affordable = [
        plan for plan in plans
        if plan["estimated_cost_usd"] <= cheapest * 1.10
    ]

    fastest = min(
        pd.Timestamp(plan["estimated_finish"])
        for plan in affordable
    )

    feasible = [
        plan for plan in affordable
        if pd.Timestamp(plan["estimated_finish"])
        <= fastest + pd.Timedelta(minutes=5)
    ]

    selected = min(
        feasible,
        key=lambda plan: (
            plan["risk_adjusted_intensity"],
            plan["estimated_cost_usd"],
            plan["estimated_finish"]
        )
    )
    return {
        "plan": selected,
        "mode": mode,
        "candidate_count": len(plans),
        "feasible_count": len(feasible),
        "eligible_region_count": len({
            plan["region"] for plan in plans
        }),
        "decision_details": {
            "minimum_cost_usd": cheapest,
            "cost_limit_usd": cheapest * 1.10,
            "cost_tolerance_percent": 10,
            "delay_tolerance_minutes": 5,
            "cost_filtered_count": len(plans) - len(affordable),
            "time_filtered_count": len(affordable) - len(feasible),
            "evaluated_plans": [
                {
                    **plan,
                    "cost_eligible": plan in affordable,
                    "final_eligible": plan in feasible,
                    "selected": plan is selected
                }
                for plan in plans
            ]
        }
    
    }