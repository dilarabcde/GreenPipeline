
import pandas as pd
from aws_pricing import load_fargate_prices

# AWS'den alınan güncel Fargate fiyatları
PRICES = load_fargate_prices()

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
def calculate_aws_cost(job, region, duration_seconds):
    import math

    if not math.isfinite(duration_seconds) or duration_seconds <= 0:
        raise ValueError("Geçersiz görev süresi.")

    price = PRICES[region]

    billed_seconds = max(
        math.ceil(duration_seconds), 60
    )

    hours = billed_seconds / 3600

    cpu_cost = (
        hours * job["cpu"] * price["arm_vcpu_hour"]
    )

    memory_cost = (
        hours * job["memory_gb"]
        * price["arm_memory_gb_hour"]
    )

    ipv4_cost = hours * 0.005

    source = job["data_region"]
    size_gb = job["data_size_bytes"] / 1_000_000_000

    transfer_cost = (
        0.0 if source == region
        else size_gb * TRANSFER_RATES[(source, region)]
    )

    return {
        "architecture": "ARM64",
        "estimated_billed_seconds": billed_seconds,
        "cpu_cost_usd": cpu_cost,
        "memory_cost_usd": memory_cost,
        "ipv4_cost_usd": ipv4_cost,
        "transfer_cost_usd": transfer_cost,
        "estimated_cost_usd": (
            cpu_cost + memory_cost
            + ipv4_cost + transfer_cost
        ),
        "actual_cost_usd": None
    }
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
