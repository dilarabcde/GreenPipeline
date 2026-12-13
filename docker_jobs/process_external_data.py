import os
import csv
import gzip
import time
import shutil
import hashlib
from pathlib import Path

INPUT_FILE = Path("/input/owid_energy.csv")

WORKLOAD = os.environ.get(
    "WORKLOAD", "external_data_processing"
)


def analyze_csv():

    countries = set()
    years = set()
    total_rows = 0
    missing_country = 0

    with INPUT_FILE.open(
        "r", encoding="utf-8-sig", newline=""
    ) as file:

        reader = csv.DictReader(file)

        for row in reader:
            total_rows += 1

            country = row.get("country", "").strip()
            year = row.get("year", "").strip()

            if country:
                countries.add(country)
            else:
                missing_country += 1

            if year:
                years.add(year)

    print("Toplam kayıt:", total_rows)
    print("Ülke/bölge sayısı:", len(countries))
    print("Farklı yıl sayısı:", len(years))
    print("Ülkesi eksik kayıt:", missing_country)


def compress_file():

    output = Path("/input/owid_energy.csv.gz")

    original_size = INPUT_FILE.stat().st_size

    start = time.perf_counter()

    with INPUT_FILE.open("rb") as source:
        with gzip.open(
            output, "wb", compresslevel=6
        ) as target:
            shutil.copyfileobj(source, target)

    compression_seconds = time.perf_counter() - start

    compressed_size = output.stat().st_size

    ratio = (
        1 - compressed_size / original_size
    ) * 100

    with gzip.open(output, "rb") as file:
        restored_hash = hashlib.sha256(
            file.read()
        ).hexdigest()

    original_hash = hashlib.sha256(
        INPUT_FILE.read_bytes()
    ).hexdigest()

    if restored_hash != original_hash:
        raise RuntimeError(
            "Sıkıştırma bütünlük kontrolü başarısız."
        )

    print("Orijinal boyut (byte):", original_size)
    print("Sıkıştırılmış boyut (byte):", compressed_size)
    print("Boyut azalması (%):", round(ratio, 4))
    print("Sıkıştırma süresi (sn):",
          round(compression_seconds, 6))
    print("Sıkıştırma bütünlüğü: DOĞRULANDI")


def main():

    print("İş yükü:", WORKLOAD)
    print("GERÇEK VERİ İŞLEME SONUCU")

    start = time.perf_counter()

    if WORKLOAD == "external_data_processing":
        analyze_csv()

    elif WORKLOAD == "file_compression":
        compress_file()

    else:
        raise ValueError(
            f"Desteklenmeyen iş yükü: {WORKLOAD}"
        )

    elapsed = time.perf_counter() - start

    print("Dosya boyutu (MB):",
          round(INPUT_FILE.stat().st_size / 1_000_000, 3))

    print("İşlem süresi (sn):", round(elapsed, 4))
    print("Görev başarıyla tamamlandı.")


if __name__ == "__main__":
    main()