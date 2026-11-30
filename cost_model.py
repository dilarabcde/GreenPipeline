
import pandas as pd

# İlk simülasyon için örnek fiyatlar ($/saat)
# Bunlar doğrulanmış güncel AWS fiyatları değildir.

# AWS Fargate Linux/x86 On-Demand fiyatları ($/saat)
PRICES = {
    "eu-central-1": {
        "name": "Frankfurt",
        "vcpu_hour": 0.04656,
        "memory_gb_hour": 0.00511
    },
    "eu-north-1": {
        "name": "Stockholm",
        "vcpu_hour": 0.04450,
        "memory_gb_hour": 0.00490
    },
    "eu-west-1": {
        "name": "Dublin",
        "vcpu_hour": 0.04048,
        "memory_gb_hour": 0.004445
    }
}

# Bölgeden bölgeye S3 veri aktarım tarifeleri ($/GB)
# İlk sürüm: Avrupa bölgeleri için 0.02 USD/GB
# AWS fiyat listesi ve faturayla ayrıca doğrulanacak.

TRANSFER_RATES = {
    ("eu-central-1", "eu-north-1"): 0.02,
    ("eu-central-1", "eu-west-1"): 0.02,

    ("eu-north-1", "eu-central-1"): 0.02,
    ("eu-north-1", "eu-west-1"): 0.02,

    ("eu-west-1", "eu-central-1"): 0.02,
    ("eu-west-1", "eu-north-1"): 0.02
}

def calculate_compute_cost(job, region):
    # Fargate minimum faturalandırma süresi: 1 dakika
    hours = max(float(job["duration_min"]), 1) / 60

    cpu = float(job["cpu"])
    memory = float(job["memory_gb"])

    price = PRICES[region]

    return hours * (
        cpu * price["vcpu_hour"]
        + memory * price["memory_gb_hour"]
    )


def calculate_transfer_cost(job, target_region):
    source_region = str(job["data_region"])
    data_size_gb = float(job["data_size_gb"])

    if data_size_gb < 0:
        raise ValueError("Veri boyutu negatif olamaz.")

    if source_region not in PRICES:
        raise ValueError("Bilinmeyen kaynak bölge.")

    if target_region not in PRICES:
        raise ValueError("Bilinmeyen hedef bölge.")

    # Veri ve işlem aynı AWS bölgesinde
    if source_region == target_region:
        return 0.0

    # Kaynak-hedef çiftinin aktarım fiyatı
    rate = TRANSFER_RATES[
        (source_region, target_region)
    ]

    return data_size_gb * rate


def calculate_total_cost(job, target_region):
    compute = calculate_compute_cost(job, target_region)
    transfer = calculate_transfer_cost(job, target_region)

    return compute, transfer, compute + transfer



if __name__ == "__main__":
    jobs = pd.read_csv("data/jobs_stress.csv")
    job = jobs.iloc[0]

    print("GÖREV:", job["job_id"])
    print("Verinin bulunduğu bölge:", job["data_region"])
    print("Veri boyutu:", job["data_size_gb"], "GB")

    for region, info in PRICES.items():
        compute, transfer, total = calculate_total_cost(
            job, region
        )

        print(f"\n{info['name']}")
        print(f"İşlem maliyeti: ${compute:.4f}")
        print(f"Aktarım maliyeti: ${transfer:.4f}")
        print(f"Toplam maliyet: ${total:.4f}")
