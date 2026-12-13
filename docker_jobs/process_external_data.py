import os
import csv
import gzip
import time
import shutil
import hashlib
from pathlib import Path
import zipfile
from PIL import Image

KEY = os.environ.get(
    "S3_KEY", "datasets/owid_energy.csv"
)

INPUT_FILE = Path("/input") / Path(KEY).name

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

    output = INPUT_FILE.with_name(
        INPUT_FILE.name + ".gz"
    )

    original_size = INPUT_FILE.stat().st_size

    if original_size <= 0:
        raise RuntimeError("Girdi dosyası boş.")

    start = time.perf_counter()

    with INPUT_FILE.open("rb") as source:

        with gzip.open(
            output, "wb", compresslevel=6
        ) as target:

            shutil.copyfileobj(
                source,
                target,
                length=1024 * 1024
            )

    compression_seconds = time.perf_counter() - start

    compressed_size = output.stat().st_size

    ratio = (
        1 - compressed_size / original_size
    ) * 100

    restored_hasher = hashlib.sha256()

    with gzip.open(output, "rb") as file:

        for chunk in iter(
            lambda: file.read(1024 * 1024), b""
        ):
            restored_hasher.update(chunk)

    restored_hash = restored_hasher.hexdigest()

    original_hasher = hashlib.sha256()

    with INPUT_FILE.open("rb") as file:

        for chunk in iter(
            lambda: file.read(1024 * 1024), b""
        ):
            original_hasher.update(chunk)

    original_hash = original_hasher.hexdigest()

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

def process_images():

    output_dir = Path("/input/processed_images")
    output_dir.mkdir(parents=True, exist_ok=True)

    total_images = 0
    total_input_bytes = 0
    total_output_bytes = 0

    start = time.perf_counter()

    with zipfile.ZipFile(INPUT_FILE, "r") as archive:

        images = sorted(
            name for name in archive.namelist()
            if name.lower().endswith(".png")
        )

        if len(images) != 24:
            raise RuntimeError(
                "Beklenen görüntü sayısı 24."
            )

        for name in images:

            data = archive.read(name)
            total_input_bytes += len(data)

            with archive.open(name) as source:

                with Image.open(source) as image:

                    processed = image.convert("L")

                    processed.thumbnail(
                        (384, 384),
                        Image.Resampling.LANCZOS
                    )

                    output = output_dir / Path(name).name

                    processed.save(
                        output,
                        format="PNG",
                        compress_level=6
                    )

            with Image.open(output) as check:

                check.load()

                if (
                    check.mode != "L"
                    or max(check.size) > 384
                ):
                    raise RuntimeError(
                        "Görüntü doğrulaması başarısız."
                    )

            total_output_bytes += output.stat().st_size
            total_images += 1

    elapsed = time.perf_counter() - start

    print("İşlenen görüntü sayısı:", total_images)
    print("Girdi boyutu (byte):", total_input_bytes)
    print("Çıktı boyutu (byte):", total_output_bytes)
    print("Görüntü işleme süresi (sn):",
          round(elapsed, 6))
    print("Görüntü doğrulaması: DOĞRULANDI")

def main():

    print("İş yükü:", WORKLOAD)
    print("GERÇEK VERİ İŞLEME SONUCU")

    start = time.perf_counter()

    if WORKLOAD == "external_data_processing":
        analyze_csv()

    elif WORKLOAD == "file_compression":
        compress_file()
    elif WORKLOAD == "image_processing":
        process_images()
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