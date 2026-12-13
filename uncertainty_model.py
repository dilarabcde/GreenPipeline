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

    import numpy as np

    evaluation_path = Path("data/forecast_evaluation.csv")
    history_path = Path("data/forecast_history.csv")

    if not evaluation_path.exists() or not history_path.exists():
        return {}

    df = pd.read_csv(evaluation_path)
    history = pd.read_csv(history_path)

    date_columns = [
        "recorded_at_utc",
        "forecast_time_utc",
        "issued_at_utc"
    ]

    def clean_frame(frame):

        frame = frame.copy()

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

        frame = frame.dropna(
            subset=date_columns + ["predicted_g_per_kwh"]
        )

        return frame[
            np.isfinite(frame["predicted_g_per_kwh"])
            & (frame["predicted_g_per_kwh"] >= 0)
        ]

    df = clean_frame(df)
    history = clean_frame(history)

    if df.empty or history.empty:
        return {}

    keys = [
        "recorded_at_utc",
        "region",
        "forecast_time_utc",
        "predicted_g_per_kwh",
        "issued_at_utc"
    ]

    valid_history = history[
        (history["recorded_at_utc"]
         < history["forecast_time_utc"])
        & (history["issued_at_utc"]
           < history["forecast_time_utc"])
        & (history["issued_at_utc"]
           <= history["recorded_at_utc"])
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

    df = df[estimated == "false"].copy()

    df["published_g_per_kwh"] = pd.to_numeric(
        df["published_g_per_kwh"],
        errors="coerce"
    )

    df = df[
        np.isfinite(df["published_g_per_kwh"])
        & (df["published_g_per_kwh"] >= 0)
    ].copy()

    now = pd.Timestamp.now(tz="UTC")

    df = df[
        df["forecast_time_utc"]
        + pd.Timedelta(hours=1) <= now
    ].copy()

    df["absolute_error_g_per_kwh"] = (
        df["predicted_g_per_kwh"]
        - df["published_g_per_kwh"]
    ).abs()

    df = df.sort_values(
        ["recorded_at_utc", "issued_at_utc"]
    )

    df = df.drop_duplicates(
        subset=["region", "forecast_time_utc"],
        keep="last"
    )

    errors_by_region = {}

    for region, group in df.groupby("region"):

        errors = group[
            "absolute_error_g_per_kwh"
        ].tolist()

        if errors:
            errors_by_region[region] = errors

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

            if str(row.is_estimated).strip().lower() != "false":
                continue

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
            
            if result.get("isEstimated") is not False:
                print("Doğrulanmış veri bekleniyor:", row.region)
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
def collect_forecast_data(interval_seconds=3600):

    import time
    from datetime import datetime, timezone
    from carbon_provider import save_forecasts

    print("GreenPipeline veri toplama başlatıldı.")
    print("Durdurmak için Control + C kullanın.")

    try:

        while True:

            print("\n" + "=" * 50)
            print("Kontrol zamanı:",
                  datetime.now(timezone.utc))

            try:
                save_forecasts()
            except Exception as error:
                print("Tahmin kaydetme hatası:", error)

            try:
                evaluate_forecasts()
            except Exception as error:
                print("Değerlendirme hatası:", error)

            try:
                errors = load_region_errors()

                for region in REGIONS:

                    values = errors.get(region, [])

                    print(f"{region}: {len(values)}/30")

                    if values:
                        mae = sum(values) / len(values)
                        print("MAE:", round(mae, 4))

            except Exception as error:
                print("İstatistik hatası:", error)

            print("Sonraki kontrol: 60 dakika sonra")

            time.sleep(interval_seconds)

    except KeyboardInterrupt:

        print("\nVeri toplama durduruldu.")
        print("Daha önce kaydedilen veriler korunuyor.")


if __name__ == "__main__":

    import argparse

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--collect",
        action="store_true"
    )

    args = parser.parse_args()

    if args.collect:
        collect_forecast_data()