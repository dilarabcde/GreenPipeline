
import csv
import json
import math
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from urllib.error import HTTPError

from uncertainty_model import load_api_key

BASE_URL = "https://api.electricitymaps.com/v5/carbon-intensity"

REGIONS = {
    "eu-central-1": "DE",
    "eu-north-1": "SE-SE3",
    "eu-west-1": "IE"
}

START = datetime(2026, 11, 21, tzinfo=timezone.utc)
END = datetime(2026, 12, 11, tzinfo=timezone.utc)

OUTPUT = Path("data/historical_carbon")
OUTPUT.mkdir(parents=True, exist_ok=True)

API_KEY = load_api_key()


def parse_time(value):
    return datetime.fromisoformat(
        value.replace("Z", "+00:00")
    )


def request_data(endpoint, params):

    params.update({
        "emissionFactorType": "lifecycle",
        "flowTraced": "true",
        "temporalGranularity": "hourly"
    })

    url = (
        BASE_URL + endpoint + "?"
        + urlencode(params)
    )

    request = Request(
        url,
        headers={"auth-token": API_KEY}
    )

    for attempt in range(4):

        time.sleep(1)

        try:
            with urlopen(request, timeout=60) as response:
                return json.load(response)

        except HTTPError as error:

            if error.code == 429 and attempt < 3:
                print("Kota siniri, yeniden denenecek.")
                time.sleep(30 * (2 ** attempt))
                continue

            raise


def valid_metadata(result, zone):
    return (
        result.get("zone") == zone
        and result.get("flowTraced") is True
        and result.get("emissionFactorType") == "lifecycle"
        and result.get("temporalGranularity") == "hourly"
    )


def valid_value(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and value >= 0
    )


def collect_actuals(region, zone):

    actuals = {}
    current = START

    while current < END:

        last_hour = min(
            current + timedelta(days=10),
            END
        ) - timedelta(hours=1)

        result = request_data("/actuals/range", {
            "zone": zone,
            "start": current.isoformat(),
            "end": last_hour.isoformat()
        })

        if not valid_metadata(result, zone):
            raise ValueError("Referans metadata uyumsuz")

        path = OUTPUT / (
            f"actuals_{region}_{current.date()}.json"
        )

        path.write_text(
            json.dumps(result, indent=2),
            encoding="utf-8"
        )

        for row in result["data"]:

            if (
                row.get("isEstimated") is False
                and valid_value(row.get("value"))
            ):
                target = parse_time(row["datetime"])
                if START <= target < END:
                    actuals[target] = row

        current = last_hour + timedelta(hours=1)

    return actuals


def collect_region(region, zone):

    actuals = collect_actuals(region, zone)

    print(
        region,
        "Gecerli referans:",
        len(actuals)
    )

    rows = []
    seen = set()
    current = START

    while current < END:

        cutoff = current

        result = request_data("/forecasts/past", {
            "zone": zone,
            "lastIssuedBefore": cutoff.isoformat(),
            "horizonHours": 6
        })

        if not valid_metadata(result, zone):
            raise ValueError("Tahmin metadata uyumsuz")

        path = OUTPUT / (
            f"forecast_{region}_"
            f"{cutoff.strftime('%Y%m%d_%H')}.json"
        )

        path.write_text(
            json.dumps(result, indent=2),
            encoding="utf-8"
        )

        for forecast in result["data"]:

            target = parse_time(forecast["datetime"])
            issued = parse_time(forecast["updatedAt"])
            created = parse_time(forecast["createdAt"])

            if not START <= target < END:
                continue

            if not created <= issued <= cutoff:
                continue

            if issued >= target or target < cutoff:
                continue

            if target >= cutoff + timedelta(hours=6):
                continue

            if target not in actuals:
                continue

            predicted = forecast.get("value")

            if not valid_value(predicted):
                continue

            actual = actuals[target]
            reference = actual["value"]

            horizon = (
                target - issued
            ).total_seconds() / 3600

            key = (region, target, issued)

            if key in seen:
                continue

            seen.add(key)

            rows.append({
                "region": region,
                "zone": zone,
                "forecast_time_utc": target.isoformat(),
                "issued_at_utc": issued.isoformat(),
                "decision_time_utc": cutoff.isoformat(),
                "retrieved_at_utc": datetime.now(
                    timezone.utc
                ).isoformat(),
                "horizon_hours": horizon,
                "horizon_group": math.ceil(horizon),
                "predicted_g_per_kwh": predicted,
                "published_g_per_kwh": reference,
                "signed_error_g_per_kwh":
                    reference - predicted,
                "absolute_error_g_per_kwh":
                    abs(reference - predicted),
                "is_estimated": False,
                "actual_updated_at_utc":
                    actual.get("updatedAt"),
                "forecast_is_resampled":
                    forecast.get("isResampled"),
                "retrieval_mode": "backfill"
            })

        print(
            region,
            cutoff.isoformat(),
            "Toplam eslesen:", len(rows),
            flush=True
        )

        current += timedelta(hours=6)

    return rows


def main():

    all_rows = []

    for region, zone in REGIONS.items():

        print("\nBOLGE:", region)

        rows = collect_region(region, zone)
        all_rows.extend(rows)

        if all_rows:
            path = OUTPUT / "historical_evaluation.csv"
            temporary = path.with_suffix(".tmp")

            with temporary.open(
                "w", newline="", encoding="utf-8"
            ) as file:

                writer = csv.DictWriter(
                    file,
                    fieldnames=list(all_rows[0].keys())
                )

                writer.writeheader()
                writer.writerows(all_rows)

            temporary.replace(path)

        print(
            region,
            "Gecerli eslesme:",
            len(rows)
        )

    print("\nTOPLAM:", len(all_rows))
    print("Dosya:", OUTPUT / "historical_evaluation.csv")


if __name__ == "__main__":
    main()
