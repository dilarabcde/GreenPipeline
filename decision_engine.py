
import pandas as pd

from cost_model import calculate_total_cost, PRICES

# Simülasyon parametreleri
TRANSFER_SPEED_MBPS = 100
MAX_COST_USD = 0.25

# Varsayımsal enerji tüketimi: kW / vCPU
POWER_KW_PER_VCPU = 0.10

CARBON_COLUMN = "Carbon intensity gCO₂eq/kWh (Life cycle)"

CARBON_FILES = {
    "eu-central-1": "data/raw/snapshots_2026-02-10_DE-2025-hourly.csv",
    "eu-north-1": "data/raw/snapshots_2026-02-10_SE-SE3-2025-hourly.csv",
    "eu-west-1": "data/raw/snapshots_2026-02-10_IE-2025-hourly.csv"
}


def load_carbon_data():
    result = {}

    for region, path in CARBON_FILES.items():
        df = pd.read_csv(path)
        df["time"] = pd.to_datetime(
            df["Datetime (UTC)"], utc=True
        )
        result[region] = df.set_index("time").sort_index()

    return result

def transfer_minutes(
    job,
    region,
    speed_mbps=TRANSFER_SPEED_MBPS
):
    if speed_mbps <= 0:
        raise ValueError("Aktarım hızı pozitif olmalıdır.")

    if job["data_region"] == region:
        return 0.0

    return (
        float(job["data_size_gb"]) * 8000
        / (speed_mbps * 60)
    )

def estimate_emissions(job, region, start, carbon_data):
    """Çalışma süresi boyunca tahmini karbon emisyonu."""
    end = start + pd.Timedelta(
        minutes=float(job["duration_min"])
    )

    power_kw = float(job["cpu"]) * POWER_KW_PER_VCPU
    total_grams = 0.0
    current = start

    while current < end:
        hour = current.floor("h")
        next_hour = hour + pd.Timedelta(hours=1)
        segment_end = min(end, next_hour)

        intensity = carbon_data[region].loc[
            hour, CARBON_COLUMN
        ]

        hours = (segment_end - current).total_seconds() / 3600
        total_grams += power_kw * hours * intensity

        current = segment_end

    return total_grams

def schedule_job(
    job,
    carbon_data,
    max_cost_usd=MAX_COST_USD,
    strategy="carbon",
    extra_cost_usd=0.02,
    max_cost_increase_pct=None,
    max_extra_finish_minutes=None,
    transfer_speed_mbps=TRANSFER_SPEED_MBPS
):

    arrival = pd.to_datetime(job["arrival_time"], utc=True)
    deadline = pd.to_datetime(job["deadline"], utc=True)

    duration = pd.Timedelta(
        minutes=float(job["duration_min"])
    )

    candidates = []

    for region in PRICES:
        transfer = transfer_minutes(
            job,
            region,
            speed_mbps=transfer_speed_mbps
        )

        earliest = arrival + pd.Timedelta(minutes=transfer)
        latest = deadline - duration

        if earliest > latest:
            continue

        compute, transfer_cost, total_cost = (
            calculate_total_cost(job, region)
        )

        if total_cost > max_cost_usd:
            continue

        # Hemen başlayabilme + uygun saat başları
        starts = [earliest]
        next_hour = earliest.ceil("h")

        while next_hour <= latest:
            if next_hour not in starts:
                starts.append(next_hour)
            next_hour += pd.Timedelta(hours=1)

        for start in starts:
            try:
                emissions = estimate_emissions(
                    job, region, start, carbon_data
                )
            except KeyError:
                continue

            candidates.append({
                "region": region,
                "start": start,
                "finish": start + duration,
                "cost_usd": total_cost,
                "carbon_g": emissions,
                "transfer_min": transfer
            })


    if not candidates:
        return None

    if strategy == "carbon":
        return min(
            candidates,
            key=lambda x: (x["carbon_g"], x["cost_usd"])
        )

    elif strategy == "cost":
        return min(
            candidates,
            key=lambda x: (x["cost_usd"], x["carbon_g"])
        )


    elif strategy == "balanced":
        min_cost = min(c["cost_usd"] for c in candidates)

        if max_cost_increase_pct is not None:
            if max_cost_increase_pct < 0:
                raise ValueError("Maliyet yüzdesi negatif olamaz.")

            allowed_cost = min_cost * (
                1 + max_cost_increase_pct / 100
            )
        else:
            if extra_cost_usd < 0:
                raise ValueError("Ek maliyet negatif olamaz.")

            allowed_cost = min_cost + extra_cost_usd

        balanced_candidates = [
            c for c in candidates
            if c["cost_usd"] <= allowed_cost + 1e-12
        ]

        # Maliyet sınırını sağlayan en hızlı planı bul
        if max_extra_finish_minutes is not None:
            if max_extra_finish_minutes < 0:
                raise ValueError("Ek tamamlanma süresi negatif olamaz.")

            fastest_finish = min(
                c["finish"] for c in balanced_candidates
            )

            latest_allowed_finish = fastest_finish + pd.Timedelta(
                minutes=max_extra_finish_minutes
            )

            # Çok geç tamamlanan seçenekleri ele
            balanced_candidates = [
                c for c in balanced_candidates
                if c["finish"] <= latest_allowed_finish
            ]

        return min(
            balanced_candidates,
            key=lambda x: (x["carbon_g"], x["cost_usd"])
        )


    else:
        raise ValueError(f"Bilinmeyen strateji: {strategy}")


carbon_data = load_carbon_data()


if __name__ == "__main__":
    jobs = pd.read_csv("data/jobs_stress.csv")

    results = []

    for _, job in jobs.iterrows():
        decision = schedule_job(job, carbon_data)

        if decision is None:
            results.append({
                "job_id": job["job_id"],
                "region": "Uygun seçenek yok"
            })
        else:
            results.append({
                "job_id": job["job_id"],
                **decision
            })

    df = pd.DataFrame(results)

    print("\nGREENPIPELINE KARARLARI")
    print(df.head(10).to_string(index=False))

    print("\nBÖLGE SEÇİMLERİ")
    print(df["region"].value_counts())

    df.to_csv("data/decisions.csv", index=False)

    print("\nSonuçlar data/decisions.csv dosyasına kaydedildi.")

def schedule_job_with_uncertainty(job, carbon_data, **kwargs):
    from uncertainty_model import prepare_uncertainty_carbon_data

    adjusted_data, mode = prepare_uncertainty_carbon_data(
        carbon_data
    )

    plan = schedule_job(
        job,
        adjusted_data,
        strategy="balanced",
        **kwargs
    )

    return {
        "plan": plan,
        "mode": mode
    }
