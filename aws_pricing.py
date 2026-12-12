
import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import urlopen
from urllib.parse import urljoin

BASE_URL = "https://pricing.us-east-1.amazonaws.com"

REGIONS = {
    "eu-central-1": "Frankfurt",
    "eu-north-1": "Stockholm",
    "eu-west-1": "Dublin"
}

CACHE_FILE = Path("data/aws_fargate_prices.json")


def fetch_aws_prices():
    index_url = (
        BASE_URL
        + "/offers/v1.0/aws/AmazonECS/current/region_index.json"
    )

    with urlopen(index_url, timeout=30) as response:
        index = json.load(response)

    result = {}

    for region, name in REGIONS.items():
        path = index["regions"][region]["currentVersionUrl"]

        with urlopen(urljoin(BASE_URL, path), timeout=60) as response:
            data = json.load(response)

        prices = {}

        for sku, product in data["products"].items():
            usage = product["attributes"].get("usagetype", "")

            if usage.endswith("Fargate-ARM-vCPU-Hours:perCPU"):
                key = "arm_vcpu_hour"
            elif usage.endswith("Fargate-ARM-GB-Hours"):
                key = "arm_memory_gb_hour"
            elif usage.endswith("Fargate-vCPU-Hours:perCPU"):
                key = "vcpu_hour"
            elif usage.endswith("Fargate-GB-Hours"):
                key = "memory_gb_hour"
            else:
                continue

            for term in data["terms"]["OnDemand"].get(sku, {}).values():
                for dimension in term["priceDimensions"].values():
                    prices[key] = float(
                        dimension["pricePerUnit"]["USD"]
                    )

        if set(prices) != {"vcpu_hour","memory_gb_hour","arm_vcpu_hour","arm_memory_gb_hour"}:
            raise ValueError(f"{name}: Fiyatlar eksik.")

        result[region] = {
            "name": name,
            **prices
        }

    return {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "publication_date": index["publicationDate"],
        "regions": result
    }


def load_fargate_prices():
    cached = None

    if CACHE_FILE.exists():
        cached = json.loads(
            CACHE_FILE.read_text(encoding="utf-8")
        )

        fetched_at = datetime.fromisoformat(
            cached["fetched_at"]
        )

        age = (
            datetime.now(timezone.utc) - fetched_at
        ).total_seconds()

        # Son 24 saatte alındıysa kayıtlı fiyatları kullan
        if 0 <= age < 24 * 3600:
            return cached["regions"]

    # 24 saat geçtiyse AWS'den yeni fiyatları al
    try:
        data = fetch_aws_prices()

        CACHE_FILE.parent.mkdir(
            parents=True, exist_ok=True
        )

        temp_file = CACHE_FILE.with_suffix(".tmp")
        temp_file.write_text(
            json.dumps(data, indent=2),
            encoding="utf-8"
        )
        temp_file.replace(CACHE_FILE)

        return data["regions"]

    except Exception as error:
        if cached is not None:
            print(
                f"Uyarı: AWS fiyatları güncellenemedi. "
                f"Önbellek kullanılıyor: {error}"
            )
            return cached["regions"]

        raise RuntimeError(
            "AWS fiyatları alınamadı ve önbellek bulunamadı."
        ) from error

if __name__ == "__main__":
    data = fetch_aws_prices()

    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_file = CACHE_FILE.with_suffix(".tmp")
    temp_file.write_text(
        json.dumps(data, indent=2),
        encoding="utf-8"
    )
    temp_file.replace(CACHE_FILE)

    print("AWS fiyatları kaydedildi!")

    for region, prices in data["regions"].items():
        print(
            region,
            "CPU:", prices["vcpu_hour"],
            "RAM:", prices["memory_gb_hour"]
        )
