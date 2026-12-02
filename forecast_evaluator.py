
import csv
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request

import pandas as pd

from carbon_provider import (
    REGIONS,
    load_api_key,
    fetch_json_with_retry
)

INPUT_FILE = Path("data/forecast_history.csv")
OUTPUT_FILE = Path("data/forecast_evaluation.csv")

FIELDS = [
    "recorded_at_utc",
    "region",
    "forecast_time_utc",
    "predicted_g_per_kwh",
    "published_g_per_kwh",
    "absolute_error_g_per_kwh",
    "is_estimated",
    "actual_updated_at_utc"
]


def evaluate_forecasts():
    df = pd.read_csv(INPUT_FILE)

    recorded = pd.to_datetime(
        df["recorded_at_utc"], utc=True
    )
    target = pd.to_datetime(
        df["forecast_time_utc"], utc=True
    )
    now = pd.Timestamp.now(tz="UTC")

    valid = recorded < target
    completed = target + pd.Timedelta(hours=1) <= now

    ready = df.loc[valid & completed]

    print("Karsilastirmaya hazir:", len(ready))

    if ready.empty:
        print("Henuz tamamlanmis tahmin saati yok.")
        return

    existing = set()

    if OUTPUT_FILE.exists():
        previous = pd.read_csv(OUTPUT_FILE)

        for row in previous.itertuples(index=False):
            existing.add((
                row.recorded_at_utc,
                row.region,
                row.forecast_time_utc
            ))

    new_rows = []
    key = load_api_key()

    for row in ready.itertuples(index=False):
        identity = (
            row.recorded_at_utc,
            row.region,
            row.forecast_time_utc
        )

        if identity in existing:
            continue

        url = (
            "https://api.electricitymaps.com"
            "/v5/carbon-intensity/actuals/past?"
            + urlencode({
                "zone": REGIONS[row.region],
                "datetime": row.forecast_time_utc,
                "emissionFactorType": "lifecycle"
            })
        )

        request = Request(
            url,
            headers={"auth-token": key}
        )

        try:
            result = fetch_json_with_retry(request)["data"]

            if result.get("value") is None:
                print("Veri eksik:", row.region, row.forecast_time_utc)
                continue

            returned_time = pd.to_datetime(
                result["datetime"], utc=True
            )

            expected_time = pd.to_datetime(
                row.forecast_time_utc, utc=True
            )

            if returned_time != expected_time:
                print("Saat uyusmazligi:", row.region)
                continue

            published = float(result["value"])
            predicted = float(row.predicted_g_per_kwh)

            new_rows.append({
                "recorded_at_utc": row.recorded_at_utc,
                "region": row.region,
                "forecast_time_utc": row.forecast_time_utc,
                "predicted_g_per_kwh": predicted,
                "published_g_per_kwh": published,
                "absolute_error_g_per_kwh": abs(
                    predicted - published
                ),
                "is_estimated": result.get("isEstimated"),
                "actual_updated_at_utc": result.get("updatedAt")
            })

        except Exception as error:
            print("Veri alinamadi:", row.region, type(error).__name__)

    if new_rows:
        OUTPUT_FILE.parent.mkdir(
            parents=True, exist_ok=True
        )

        write_header = not OUTPUT_FILE.exists()

        with OUTPUT_FILE.open(
            "a", newline="", encoding="utf-8"
        ) as file:
            writer = csv.DictWriter(
                file, fieldnames=FIELDS
            )

            if write_header:
                writer.writeheader()

            writer.writerows(new_rows)

    print("Yeni karsilastirma:", len(new_rows))


if __name__ == "__main__":
    evaluate_forecasts()
