
import json
import time
import csv
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode

REGIONS = {
    "eu-central-1": "DE",
    "eu-north-1": "SE-SE3",
    "eu-west-1": "IE"
}
_FORECAST_CACHE = {}
FORECAST_HISTORY_FILE = Path("data/forecast_history.csv")
API_URL = (
    "https://api.electricitymaps.com"
    "/v5/carbon-intensity/actuals/latest"
)


def load_api_key():
    lines = Path(".env").read_text(
        encoding="utf-8"
    ).splitlines()

    for line in lines:
        if line.startswith("ELECTRICITY_MAPS_API_KEY="):
            return line.split("=", 1)[1].strip().strip("'\"")

    raise ValueError("Electricity Maps API anahtari bulunamadi")

def fetch_json_with_retry(request, attempts=2):
    for attempt in range(attempts):
        try:
            with urlopen(request, timeout=30) as response:
                return json.load(response)

        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504):
                raise

            if attempt == attempts - 1:
                raise

        except (URLError, TimeoutError):
            if attempt == attempts - 1:
                raise

        time.sleep(2)

def fetch_latest_carbon():
    key = load_api_key()
    results = {}

    for region, zone in REGIONS.items():
        url = API_URL + "?" + urlencode({
            "zone": zone,
            "emissionFactorType": "lifecycle"
        })

        request = Request(
            url,
            headers={"auth-token": key}
        )

        with urlopen(request, timeout=60) as response:
            data = json.load(response)

        point = data["data"]

        results[region] = {
            "carbon_g_per_kwh": float(point["value"]),
            "timestamp": point["datetime"],
            "is_estimated": point.get("isEstimated"),
            "source": "Electricity Maps"
        }

    return results

def fetch_forecast_carbon(horizon_hours=6):
    if horizon_hours not in (6, 24, 48, 72):
        raise ValueError("Gecersiz tahmin suresi")
    cached = _FORECAST_CACHE.get(horizon_hours)

    if cached is not None:
        age_seconds = time.monotonic() - cached["stored_at"]

        if age_seconds < 300:
            return cached["data"]
        
    key = load_api_key()
    results = {}

    base = (
        "https://api.electricitymaps.com"
        "/v5/carbon-intensity/forecasts/latest"
    )

    for region, zone in REGIONS.items():
        url = base + "?" + urlencode({
            "zone": zone,
            "horizonHours": horizon_hours,
            "temporalGranularity": "hourly",
            "emissionFactorType": "lifecycle"
        })

        request = Request(
            url,
            headers={"auth-token": key}
        )
        data = fetch_json_with_retry(request)
        
        points = [
            {
                "timestamp": point["datetime"],
                "carbon_g_per_kwh": float(point["value"]),
                "issued_at_utc": point.get("updatedAt")
            }
            for point in data["data"]
            if point.get("value") is not None
        ]

        if not points:
            raise ValueError(
                f"{region} icin karbon tahmini bulunamadi"
            )

        results[region] = sorted(
            points,
            key=lambda point: point["timestamp"]
        )
    _FORECAST_CACHE[horizon_hours] = {
        "stored_at": time.monotonic(),
        "data": results
    }
    return results

def fetch_forecast_dataframes():
    import pandas as pd

    forecasts = fetch_forecast_carbon()
    result = {}

    for region, points in forecasts.items():
        df = pd.DataFrame(points)

        df["time"] = pd.to_datetime(
            df["timestamp"], utc=True
        )

        df = df.set_index("time").sort_index()

        expected_hours = pd.date_range(
            start=df.index.min(),
            end=df.index.max(),
            freq="h"
        )

        if not df.index.equals(expected_hours):
            raise ValueError(
                f"{region}: Karbon tahminlerinde eksik veya tekrarli saat var"
            )

        expected_hours = pd.date_range(
            start=df.index.min(),
            end=df.index.max(),
            freq="h"
        )

        if not df.index.equals(expected_hours):
            raise ValueError(
                f"{region}: Karbon tahminlerinde eksik veya tekrarli saat var"
            )

        df["Carbon intensity gCO₂eq/kWh (Life cycle)"] = (
            df["carbon_g_per_kwh"]
        )

        result[region] = df

    return result

if __name__ == "__main__":
    results = fetch_latest_carbon()

    for region, data in results.items():
        print(f"\nBolge: {region}")
        print("Karbon:", data["carbon_g_per_kwh"])
        print("Zaman:", data["timestamp"])
        print("Tahmini:", data["is_estimated"])

def save_forecasts():
    forecasts = fetch_forecast_carbon()

    FORECAST_HISTORY_FILE.parent.mkdir(
        parents=True, exist_ok=True
    )

    columns = [
        "recorded_at_utc",
        "region",
        "forecast_time_utc",
        "predicted_g_per_kwh",
        "issued_at_utc"
    ]

    file_is_empty = (
        not FORECAST_HISTORY_FILE.exists()
        or FORECAST_HISTORY_FILE.stat().st_size == 0
    )

    existing = set()

    if not file_is_empty:
        with FORECAST_HISTORY_FILE.open(
            "r", newline="", encoding="utf-8"
        ) as file:
            reader = csv.DictReader(file)

            if reader.fieldnames != columns:
                raise ValueError("CSV sutunlari uyusmuyor")

            for row in reader:
                existing.add((
                    row["region"],
                    row["forecast_time_utc"],
                    float(row["predicted_g_per_kwh"]),
                    row["issued_at_utc"] or ""
                ))

    recorded_at = datetime.now(
        timezone.utc
    ).isoformat()

    count = 0

    with FORECAST_HISTORY_FILE.open(
        "a", newline="", encoding="utf-8"
    ) as file:
        writer = csv.writer(file)

        if file_is_empty:
            writer.writerow(columns)

        for region, points in forecasts.items():
            for point in points:
                identity = (
                    region,
                    point["timestamp"],
                    float(point["carbon_g_per_kwh"]),
                    point.get("issued_at_utc") or ""
                )

                if identity in existing:
                    continue

                writer.writerow([
                    recorded_at,
                    region,
                    point["timestamp"],
                    point["carbon_g_per_kwh"],
                    point.get("issued_at_utc") or ""
                ])

                existing.add(identity)
                count += 1

    print(f"Kaydedilen tahmin: {count}")
    print(f"Dosya: {FORECAST_HISTORY_FILE}")
