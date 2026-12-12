from pathlib import Path
import pandas as pd
import csv
from urllib.parse import urlencode
from urllib.request import Request
from carbon_provider import REGIONS, load_api_key, fetch_json_with_retry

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
    "actual_updated_at_utc",
    "issued_at_utc"
]

def risk_adjusted_intensity(
    predicted_g_per_kwh,
    uncertainty_g_per_kwh
):
    if predicted_g_per_kwh < 0:
        raise ValueError("Karbon tahmini negatif olamaz")

    if uncertainty_g_per_kwh < 0:
        raise ValueError("Belirsizlik negatif olamaz")

    return predicted_g_per_kwh + uncertainty_g_per_kwh

def calculate_region_uncertainties(errors_by_region):
    uncertainties = {}

    for region, errors in errors_by_region.items():
        if not errors:
            continue

        if any(error < 0 for error in errors):
            raise ValueError(
                "Tahmin hatasi negatif olamaz"
            )

        mae = sum(errors) / len(errors)
        uncertainties[region] = mae

    return uncertainties

def load_region_errors():
    evaluation_path = Path("data/forecast_evaluation.csv")
    history_path = Path("data/forecast_history.csv")

    if not evaluation_path.exists() or not history_path.exists():
        return {}

    df = pd.read_csv(evaluation_path)
    history = pd.read_csv(history_path)
    # Tarih sütunlarının veri tiplerini eşitle
    date_columns = [
        "recorded_at_utc",
        "forecast_time_utc",
        "issued_at_utc"
    ]

    for frame in (df, history):
        for column in date_columns:
            frame[column] = pd.to_datetime(
                frame[column],
                utc=True,
                format="mixed",
                errors="coerce"
            )

        frame["predicted_g_per_kwh"] = pd.to_numeric(
            frame["predicted_g_per_kwh"],
            errors="coerce"
        )

        frame.dropna(
            subset=date_columns + ["predicted_g_per_kwh"],
            inplace=True
        )
    if df.empty or history.empty:
        return {}

    keys = [
        "recorded_at_utc",
        "region",
        "forecast_time_utc",
        "predicted_g_per_kwh",
        "issued_at_utc"
    ]
    recorded = pd.to_datetime(
        history["recorded_at_utc"],
        utc=True, format="mixed", errors="coerce"
    )
    issued = pd.to_datetime(
        history["issued_at_utc"],
        utc=True, format="mixed", errors="coerce"
    )
    target = pd.to_datetime(
        history["forecast_time_utc"],
        utc=True, format="mixed", errors="coerce"
    )

    valid_history = history[
        (recorded < target) & (issued < target)
    ]

    df = df.merge(
        valid_history[keys].drop_duplicates(),
        on=keys,
        how="inner"
    )

    estimated = (
        df["is_estimated"]
        .astype(str)
        .str.strip()
        .str.lower()
    )

    df = df[estimated == "false"]

    errors_by_region = {}

    for region, group in df.groupby("region"):
        errors = pd.to_numeric(
            group["absolute_error_g_per_kwh"],
            errors="coerce"
        ).dropna()

        errors = errors[errors >= 0]

        if not errors.empty:
            errors_by_region[region] = errors.tolist()

    return errors_by_region

def get_region_uncertainty(region, min_samples=30):
    if min_samples < 1:
        raise ValueError("Minimum ornek sayisi pozitif olmali")

    errors_by_region = load_region_errors()
    errors = errors_by_region.get(region, [])

    if len(errors) < min_samples:
        return None

    uncertainties = calculate_region_uncertainties({
        region: errors
    })

    return uncertainties[region]

def prepare_uncertainty_carbon_data(carbon_data, min_samples=30):
    uncertainties = {}

    for region in carbon_data:
        uncertainty = get_region_uncertainty(
            region, min_samples
        )

        if uncertainty is None:
            return carbon_data, "fallback_balanced"

        uncertainties[region] = uncertainty

    column = "Carbon intensity gCO₂eq/kWh (Life cycle)"
    adjusted_data = {}

    for region, df in carbon_data.items():
        adjusted_df = df.copy()

        adjusted_df[column] = (
            adjusted_df[column] + uncertainties[region]
        )

        adjusted_data[region] = adjusted_df

    return adjusted_data, "uncertainty_adjusted"

def calculate_uncertainty_stats():
    errors_by_region = load_region_errors()

    if not errors_by_region:
        print("Henuz dogrulanmis degerlendirme verisi yok.")
        return

    for region, errors in errors_by_region.items():
        mae = sum(errors) / len(errors)

        print("\nBolge:", region)
        print("Kayit sayisi:", len(errors))
        print("MAE:", round(mae, 2))
        print("Maksimum hata:", round(max(errors), 2))

    path = Path("data/forecast_evaluation.csv")

    if not path.exists():
        print("Henuz degerlendirme verisi yok.")
        return

    df = pd.read_csv(path)

    if df.empty:
        print("Degerlendirme dosyasi bos.")
        return

    df["is_estimated"] = (
        df["is_estimated"]
        .astype(str)
        .str.lower()
        .eq("true")
    )

    stats = df.groupby(
        ["region", "is_estimated"]
    )["absolute_error_g_per_kwh"].agg(
        count="count",
        mae="mean",
        max_error="max"
    )

    print(stats.round(2))
    print("\nNot: is_estimated=True olanlar kesin olcum degildir.")
def evaluate_forecasts():
    df = pd.read_csv(INPUT_FILE)

    recorded = pd.to_datetime(
        df["recorded_at_utc"], utc=True
    )
    target = pd.to_datetime(
        df["forecast_time_utc"], utc=True
    )
    now = pd.Timestamp.now(tz="UTC")

    issued = pd.to_datetime(
        df["issued_at_utc"],
        utc=True,
        format="mixed",
        errors="coerce"
    )

    valid = (recorded < target) & (issued < target)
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
                row.forecast_time_utc,
                row.issued_at_utc
            ))
    new_rows = []
    key = load_api_key()

    for row in ready.itertuples(index=False):
        identity = (
            row.recorded_at_utc,
            row.region,
            row.forecast_time_utc,
            row.issued_at_utc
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
                "issued_at_utc": row.issued_at_utc,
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
