
import pandas as pd
import subprocess
import time
from pathlib import Path

from decision_engine import load_carbon_data, schedule_job

import sys
import math


def run_turkey_experiment():

    carbon = pd.read_csv(
        "data/historical_carbon/turkey_actuals.csv"
    )

    carbon["timestamp_utc"] = pd.to_datetime(
        carbon["timestamp_utc"], utc=True
    )

    carbon = carbon.set_index(
        "timestamp_utc"
    ).sort_index()

    expected = pd.date_range(
        start="2026-11-21",
        periods=480,
        freq="h",
        tz="UTC"
    )

    if not carbon.index.equals(expected):
        raise ValueError("Eksik veya tekrarlanan karbon verisi.")

    if not carbon["is_estimated"].eq(False).all():
        raise ValueError("Referans veri tahmini olamaz.")

    column = "carbon_intensity_g_per_kwh"

    if not carbon[column].map(
        lambda x: math.isfinite(x) and x >= 0
    ).all():
        raise ValueError("Gecersiz karbon degeri.")

    jobs = pd.read_csv("data/measured_jobs.csv")
    results = []

    for _, job in jobs.iterrows():

        image = job["image"]
        durations = []

        for repeat in range(3):

            start = time.perf_counter()

            process = subprocess.run(
                [
                    "docker", "run", "--rm",
                    "--pull=never",
                    "--network=none",
                    image
                ],
                capture_output=True,
                text=True
            )

            elapsed = time.perf_counter() - start

            if process.returncode != 0:
                raise RuntimeError(process.stderr)

            durations.append(elapsed)

            print(
                image,
                "Tekrar:", repeat + 1,
                "Sure:", round(elapsed, 4), "sn"
            )

        duration = max(durations)

        # Gecmis verilerle retrospektif zamanlama.
        for arrival in carbon.index:

            deadline = arrival + pd.Timedelta(hours=6)

            candidates = carbon.loc[
                (carbon.index >= arrival)
                & (
                    carbon.index
                    + pd.Timedelta(seconds=duration)
                    <= deadline
                )
                & (
                    carbon.index
                    + pd.Timedelta(seconds=duration)
                    <= carbon.index[-1]
                    + pd.Timedelta(hours=1)
                )
            ]

            # Eksik tahmin pencerelerini disarida birak.
            if len(candidates) != 6:
                continue

            if duration > 3600:
                raise ValueError("Is yuku bir saatten uzun.")

            baseline = float(
                carbon.loc[arrival, column]
            )

            selected = candidates[column].idxmin()

            optimized = float(
                candidates.loc[selected, column]
            )

            results.append({
                "job_id": int(job["job_id"]),
                "region": "tr-local",
                "arrival_utc": arrival.isoformat(),
                "selected_start_utc": selected.isoformat(),
                "deadline_utc": deadline.isoformat(),
                "runtime_max_seconds": duration,
                "baseline_intensity": baseline,
                "optimized_intensity": optimized,
                "reduction_pct":
                    100 * (baseline - optimized) / baseline
                    if baseline > 0 else 0,
                "waiting_minutes":
                    (selected - arrival).total_seconds() / 60,
                "deadline_met":
                    selected + pd.Timedelta(seconds=duration)
                    <= deadline
            })

    df = pd.DataFrame(results)

    assert not df.empty
    assert df["deadline_met"].all()

    output = (
        "data/historical_carbon/"
        "turkey_local_results.csv"
    )

    df.to_csv(output, index=False)

    print("\nTURKIYE YEREL DENEY SONUCLARI")

    print(df.groupby("job_id").agg(
        scenarios=("job_id", "size"),
        runtime=("runtime_max_seconds", "max"),
        baseline=("baseline_intensity", "mean"),
        optimized=("optimized_intensity", "mean"),
        reduction_pct=("reduction_pct", "mean"),
        waiting_minutes=("waiting_minutes", "mean"),
        deadline_success=("deadline_met", "sum")
    ).round(4).to_string())

    print("\nSonuc dosyasi:", output)


if "--turkey" in sys.argv:
    run_turkey_experiment()
    sys.exit(0)


jobs = pd.read_csv("data/measured_jobs.csv")
carbon_data = load_carbon_data()

results = []

for _, job in jobs.iterrows():
    print(f"\n--- GÖREV {job['job_id']} ---")

    # Zamanlayıcının kararı
    decision = schedule_job(job, carbon_data)

    if decision is None:
        print("Uygun plan bulunamadı.")
        continue

    image = job["image"]

    print("Docker imajı:", image)
    print("Simülasyonda seçilen bölge:", decision["region"])
    print("Simülasyonda seçilen saat:", decision["start"])

    # Geçmiş tarihli planı beklemiyoruz.
    # Docker görevini şimdi, yerelde çalıştırıyoruz.
    start = time.perf_counter()

    process = subprocess.run(
        ["docker", "run", "--rm", image],
        capture_output=True,
        text=True
    )

    actual_seconds = time.perf_counter() - start
    estimated_seconds = float(job["duration_min"]) * 60

    error_seconds = actual_seconds - estimated_seconds

    results.append({
        "job_id": int(job["job_id"]),
        "image": image,
        "simulated_region": decision["region"],
        "estimated_seconds": round(estimated_seconds, 4),
        "actual_seconds": round(actual_seconds, 4),
        "error_seconds": round(error_seconds, 4),
        "success": process.returncode == 0
    })

    print("Tahmini süre:", round(estimated_seconds, 3), "sn")
    print("Gerçek süre:", round(actual_seconds, 3), "sn")
    print("Tahmin hatası:", round(error_seconds, 3), "sn")
    print("Başarılı:", process.returncode == 0)

    if process.returncode != 0:
        print("Hata:", process.stderr)

Path("data/benchmarks").mkdir(
    parents=True, exist_ok=True
)

df = pd.DataFrame(results)

df.to_csv(
    "data/benchmarks/measured_job_results.csv",
    index=False
)

print("\nKARŞILAŞTIRMA")
print(df.to_string(index=False))
