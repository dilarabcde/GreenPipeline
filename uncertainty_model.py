from pathlib import Path
import pandas as pd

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
    path = Path("data/forecast_evaluation.csv")

    if not path.exists():
        return {}

    df = pd.read_csv(path)

    if df.empty:
        return {}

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
