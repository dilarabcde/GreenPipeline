
import csv
from datetime import datetime, timezone
from pathlib import Path

from carbon_provider import fetch_forecast_carbon

OUTPUT_FILE = Path("data/forecast_history.csv")


def save_forecasts():
    forecasts = fetch_forecast_carbon()

    OUTPUT_FILE.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    file_is_empty = (
        not OUTPUT_FILE.exists()
        or OUTPUT_FILE.stat().st_size == 0
    )

    recorded_at = datetime.now(
        timezone.utc
    ).isoformat()

    with OUTPUT_FILE.open(
        "a", newline="", encoding="utf-8"
    ) as file:
        writer = csv.writer(file)

        if file_is_empty:
            writer.writerow([
                "recorded_at_utc",
                "region",
                "forecast_time_utc",
                "predicted_g_per_kwh"
            ])

        count = 0

        for region, points in forecasts.items():
            for point in points:
                writer.writerow([
                    recorded_at,
                    region,
                    point["timestamp"],
                    point["carbon_g_per_kwh"]
                ])
                count += 1

    print(f"Kaydedilen tahmin: {count}")
    print(f"Dosya: {OUTPUT_FILE}")


if __name__ == "__main__":
    save_forecasts()
