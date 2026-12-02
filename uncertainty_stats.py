
from pathlib import Path
import pandas as pd

FILE = Path("data/forecast_evaluation.csv")


def calculate_uncertainty_stats():
    if not FILE.exists():
        print("Henuz degerlendirme verisi yok.")
        return

    df = pd.read_csv(FILE)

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


if __name__ == "__main__":
    calculate_uncertainty_stats()
