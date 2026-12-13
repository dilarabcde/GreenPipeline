import os
import time
import hashlib
from pathlib import Path

import boto3
from botocore.config import Config

BUCKET = os.environ["S3_BUCKET"]
KEY = os.environ.get(
    "S3_KEY", "datasets/owid_energy.csv"
)
INPUT_FILE = Path("/input") / Path(KEY).name
REGION = os.environ.get(
    "S3_REGION", "eu-central-1"
)
EXPECTED_SHA256 = os.environ["DATASET_SHA256"]

INPUT_FILE.parent.mkdir(parents=True, exist_ok=True)

s3 = boto3.client(
    "s3",
    region_name=REGION,
    config=Config(
        connect_timeout=10,
        read_timeout=30,
        retries={"total_max_attempts": 2}
    )
)

start = time.perf_counter()

s3.download_file(
    BUCKET,
    KEY,
    str(INPUT_FILE)
)

transfer_time = time.perf_counter() - start

file_size = INPUT_FILE.stat().st_size
actual_sha256 = hashlib.sha256(
    INPUT_FILE.read_bytes()
).hexdigest()

if actual_sha256 != EXPECTED_SHA256:
    raise RuntimeError("Veri bütünlüğü doğrulanamadı.")

print("S3 VERİ TRANSFERİ SONUCU")
print("Kaynak bölge:", REGION)
print("Dosya boyutu (byte):", file_size)
print("İndirme süresi (sn):", round(transfer_time, 6))
print("SHA-256:", actual_sha256)
print("Veri bütünlüğü: DOĞRULANDI")
print("Ortalama indirme hızı (Mbps):",
      round(file_size * 8 / transfer_time / 1_000_000, 4)) 