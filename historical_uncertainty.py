
from pathlib import Path

import numpy as np
import pandas as pd


DATA_PATH = Path(
    "data/historical_carbon/historical_evaluation.csv"
)

OUTPUT = Path("data/historical_carbon")

CUTOFF = pd.Timestamp("2026-12-05", tz="UTC")

MIN_SAMPLES = 30

REGIONS = {
    "eu-central-1",
    "eu-north-1",
    "eu-west-1"
}


def load_historical_data():

    df = pd.read_csv(DATA_PATH)

    for column in [
        "forecast_time_utc",
        "issued_at_utc",
        "decision_time_utc"
    ]:
        df[column] = pd.to_datetime(
            df[column],
            utc=True,
            format="mixed",
            errors="raise"
        )

    if df.empty:
        raise ValueError("Veri seti bos")

    if set(df["region"]) != REGIONS:
        raise ValueError("Bolge bilgileri uyumsuz")

    if df.duplicated(
        ["region", "forecast_time_utc"]
    ).any():
        raise ValueError("Tekrarlanan kayit var")

    if not (
        df["issued_at_utc"] < df["forecast_time_utc"]
    ).all():
        raise ValueError("Gecersiz tahmin zamani")

    if not (
        df["issued_at_utc"] <= df["decision_time_utc"]
    ).all():
        raise ValueError("Karardan sonra yayimlanan tahmin")

    if not (
        df["is_estimated"]
        .astype(str)
        .str.lower() == "false"
    ).all():
        raise ValueError("Tahmini referans bulundu")

    for column in [
        "predicted_g_per_kwh",
        "published_g_per_kwh"
    ]:
        df[column] = pd.to_numeric(
            df[column], errors="raise"
        )

        if not (
            np.isfinite(df[column])
            & (df[column] >= 0)
        ).all():
            raise ValueError("Gecersiz karbon degeri")

    horizon = (
        df["forecast_time_utc"]
        - df["issued_at_utc"]
    ).dt.total_seconds() / 3600

    df["horizon_group"] = np.ceil(
        horizon
    ).astype(int)

    if not df["horizon_group"].between(1, 6).all():
        raise ValueError("Gecersiz tahmin ufku")

    df["signed_error_g_per_kwh"] = (
        df["published_g_per_kwh"]
        - df["predicted_g_per_kwh"]
    )

    df["absolute_error_g_per_kwh"] = (
        df["signed_error_g_per_kwh"].abs()
    )

    return df


def calibrate(calibration):

    stats = calibration.groupby(
        ["region", "horizon_group"]
    ).agg(
        samples=("absolute_error_g_per_kwh", "count"),
        mae=("absolute_error_g_per_kwh", "mean"),
        p90=(
            "absolute_error_g_per_kwh",
            lambda x: x.quantile(0.90)
        ),
        bias=("signed_error_g_per_kwh", "mean")
    ).reset_index()

    if len(stats) != 18:
        raise ValueError("Eksik belirsizlik grubu")

    if stats["samples"].min() < MIN_SAMPLES:
        raise ValueError("Yetersiz kalibrasyon verisi")

    return stats


def evaluate(test, stats):

    result = test.merge(
        stats,
        on=["region", "horizon_group"],
        how="left",
        validate="many_to_one"
    )

    if result[["mae", "p90"]].isna().any().any():
        raise ValueError("Eksik belirsizlik parametresi")

    predicted = result["predicted_g_per_kwh"]
    actual = result["published_g_per_kwh"]

    result["mae_adjusted"] = (
        predicted + result["mae"]
    )

    result["p90_adjusted"] = (
        predicted + result["p90"]
    )

    result["raw_underestimate"] = actual > predicted

    result["mae_underestimate"] = (
        actual > result["mae_adjusted"]
    )

    result["p90_underestimate"] = (
        actual > result["p90_adjusted"]
    )

    result["mae_error_covered"] = (
        result["absolute_error_g_per_kwh"]
        <= result["mae"]
    )

    result["p90_error_covered"] = (
        result["absolute_error_g_per_kwh"]
        <= result["p90"]
    )

    return result


def main():

    df = load_historical_data()

    calibration = df[
        df["forecast_time_utc"] < CUTOFF
    ].copy()

    test = df[
        df["forecast_time_utc"] >= CUTOFF
    ].copy()

    if calibration.empty or test.empty:
        raise ValueError("Veri ayrimi gecersiz")

    stats = calibrate(calibration)

    result = evaluate(test, stats)

    summary = result.groupby("region").agg(
        samples=("region", "size"),
        raw_risk=("raw_underestimate", "mean"),
        mae_risk=("mae_underestimate", "mean"),
        p90_risk=("p90_underestimate", "mean"),
        mae_coverage=("mae_error_covered", "mean"),
        p90_coverage=("p90_error_covered", "mean")
    )

    calibration.to_csv(
        OUTPUT / "calibration.csv", index=False
    )

    test.to_csv(
        OUTPUT / "test.csv", index=False
    )

    stats.to_csv(
        OUTPUT / "uncertainty_parameters.csv",
        index=False
    )

    result.to_csv(
        OUTPUT / "uncertainty_test_results.csv",
        index=False
    )

    summary.to_csv(
        OUTPUT / "uncertainty_test_summary.csv"
    )

    print("\nKALIBRASYON:", len(calibration))
    print("TEST:", len(test))
    print("PARAMETRE SAYISI:", len(stats))

    print("\nTEST SONUCLARI:")
    print(summary.round(4).to_string())

    print("\nTum islemler tamamlandi.")

def prepare_horizon_uncertainty_data(
    carbon_data,
    reference_time,
    metric="mae"
):

    if metric not in ("mae", "p90"):
        raise ValueError("Gecersiz belirsizlik metrigi")

    path = OUTPUT / "uncertainty_parameters.csv"

    if not path.exists():
        return carbon_data, "fallback_balanced"

    now = pd.Timestamp(reference_time)

    if now.tzinfo is None:
        raise ValueError("Referans zamani UTC icermeli")

    now = now.tz_convert("UTC")

    # Sonradan elde edilen kalibrasyon verilerini
    # gecmisteki canli kararlarda kullanma.
    history = pd.read_csv(
        DATA_PATH,
        usecols=[
            "forecast_time_utc",
            "retrieved_at_utc",
            "actual_updated_at_utc"
        ]
    )

    for col in history.columns:
        history[col] = pd.to_datetime(
            history[col],
            utc=True,
            format="mixed",
            errors="raise"
        )

    calibration = history[
        history["forecast_time_utc"] < CUTOFF
    ]

    if calibration.empty:
        return carbon_data, "fallback_balanced"

    available_at = max(
        calibration["retrieved_at_utc"].max(),
        calibration["actual_updated_at_utc"].max()
    )

    if pd.isna(available_at) or now < available_at:
        return carbon_data, "fallback_balanced"

    stats = pd.read_csv(path)

    if stats.duplicated(
        ["region", "horizon_group"]
    ).any():
        raise ValueError("Tekrarlanan belirsizlik parametresi")

    stats = stats[
        (stats["samples"] >= MIN_SAMPLES)
        & np.isfinite(stats[metric])
        & (stats[metric] >= 0)
    ]

    parameters = stats.set_index(
        ["region", "horizon_group"]
    )[metric].to_dict()

    column = "Carbon intensity gCO₂eq/kWh (Life cycle)"

    adjusted_data = {}

    for region, frame in carbon_data.items():

        if "issued_at_utc" not in frame.columns:
            return carbon_data, "fallback_balanced"

        adjusted = frame.copy()

        issued = pd.to_datetime(
            adjusted["issued_at_utc"],
            utc=True,
            format="mixed",
            errors="coerce"
        )

        values = []

        for target, prediction, issued_at in zip(
            adjusted.index,
            adjusted[column],
            issued
        ):

            if (
                pd.isna(issued_at)
                or issued_at > now
                or issued_at >= target
            ):
                values.append(float("nan"))
                continue

            horizon = (
                target - issued_at
            ).total_seconds() / 3600

            group = int(np.ceil(horizon))

            penalty = parameters.get(
                (region, group)
            )

            if (
                not 1 <= group <= 6
                or penalty is None
            ):
                values.append(float("nan"))
                continue

            values.append(
                float(prediction) + float(penalty)
            )

        adjusted[column] = values
        adjusted_data[region] = adjusted

    if any(
        frame[column].notna().sum() == 0
        for frame in adjusted_data.values()
    ):
        return carbon_data, "fallback_balanced"

    return adjusted_data, "uncertainty_adjusted"


if __name__ == "__main__":
    main()
