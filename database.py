
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

DB_PATH = Path("data/greenpipeline.db")


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def init_db():
    db = connect()
    try:
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS job_runs (
                    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id INTEGER NOT NULL,
                    image TEXT NOT NULL,
                    selected_region TEXT,
                    status TEXT NOT NULL,
                    environment TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    actual_runtime_seconds REAL,
                    error_message TEXT
                )
            """)
    finally:
        db.close()


def create_run(job_id, image, region):
    db = connect()
    try:
        with db:
            cursor = db.execute("""
                INSERT INTO job_runs (
                    job_id, image, selected_region,
                    status, environment, created_at
                )
                VALUES (?, ?, ?, 'Pending', 'local_docker', ?)
            """, (job_id, image, region, now_utc()))

            return cursor.lastrowid
    finally:
        db.close()


def update_run(run_id, status, runtime=None, error=None):
    db = connect()
    try:
        with db:
            if status == "Running":
                db.execute("""
                    UPDATE job_runs
                    SET status = ?, started_at = ?
                    WHERE run_id = ?
                """, (status, now_utc(), run_id))

            else:
                db.execute("""
                    UPDATE job_runs
                    SET status = ?,
                        finished_at = ?,
                        actual_runtime_seconds = ?,
                        error_message = ?
                    WHERE run_id = ?
                """, (
                    status, now_utc(),
                    runtime, error, run_id
                ))
    finally:
        db.close()


def get_run(run_id):
    db = connect()
    try:
        row = db.execute(
            "SELECT * FROM job_runs WHERE run_id = ?",
            (run_id,)
        ).fetchone()

        return dict(row) if row else None
    finally:
        db.close()
def init_aws_db():
    db = connect()

    try:
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS aws_job_runs (
                    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_arn TEXT NOT NULL UNIQUE,
                    source_region TEXT,
                    execution_region TEXT NOT NULL,
                    status TEXT NOT NULL,
                    exit_code INTEGER,
                    successful INTEGER,
                    timed_out INTEGER,

                    created_at TEXT,
                    pull_started_at TEXT,
                    pull_stopped_at TEXT,
                    started_at TEXT,
                    stopped_at TEXT,

                    startup_seconds REAL,
                    image_pull_seconds REAL,
                    lifecycle_seconds REAL,

                    data_size_bytes INTEGER,
                    transfer_seconds REAL,
                    transfer_speed_mbps REAL,
                    processing_seconds REAL,

                    dataset_sha256 TEXT,
                    integrity_verified INTEGER,
                    total_rows INTEGER,
                    country_count INTEGER,
                    year_count INTEGER,
                    missing_country_count INTEGER,
                    metrics_valid INTEGER,

                    estimated_cost_usd REAL,
                    actual_cost_usd REAL,
                    estimated_carbon_g REAL,

                    recorded_at TEXT NOT NULL
                )
            """)
    finally:
        db.close()
def save_aws_run(task, metrics):
    from datetime import datetime

    def duration_seconds(start, end):
        if not start or not end:
            return None

        return (
            datetime.fromisoformat(end)
            - datetime.fromisoformat(start)
        ).total_seconds()

    record = {
        "job_id": task.get("job_id"),
        "workload": task.get("workload"),
        "image_version": task.get("image_version"),

        "compressed_size_bytes": metrics.get(
            "compressed_size_bytes"
        ),
        "compression_ratio": metrics.get(
            "compression_ratio"
        ),
        "compression_seconds": metrics.get(
            "compression_seconds"
        ),
        "compression_verified": metrics.get(
            "compression_verified"
        ),
        "processed_image_count": metrics.get(
            "processed_image_count"
        ),
        "image_input_bytes": metrics.get(
            "image_input_bytes"
        ),
        "image_output_bytes": metrics.get(
            "image_output_bytes"
        ),
        "image_processing_seconds": metrics.get(
            "image_processing_seconds"
        ),
        "image_verified": metrics.get(
            "image_verified"
        ),
        "task_arn": task["task_arn"],
        "source_region": metrics.get("source_region"),
        "execution_region": task["region"],
        "status": task["status"],
        "exit_code": task.get("exit_code"),
        "successful": task.get("successful"),
        "timed_out": task.get("timed_out"),

        "created_at": task.get("created_at"),
        "pull_started_at": task.get("pull_started_at"),
        "pull_stopped_at": task.get("pull_stopped_at"),
        "started_at": task.get("started_at"),
        "stopped_at": task.get("stopped_at"),

        "startup_seconds": duration_seconds(
            task.get("created_at"),
            task.get("started_at")
        ),

        "image_pull_seconds": duration_seconds(
            task.get("pull_started_at"),
            task.get("pull_stopped_at")
        ),

        "lifecycle_seconds": duration_seconds(
            task.get("created_at"),
            task.get("stopped_at")
        ),

        "data_size_bytes": metrics.get("data_size_bytes"),
        "transfer_seconds": metrics.get("transfer_seconds"),
        "transfer_speed_mbps": metrics.get("transfer_speed_mbps"),
        "processing_seconds": metrics.get("processing_seconds"),

        "dataset_sha256": metrics.get("dataset_sha256"),
        "integrity_verified": metrics.get("integrity_verified"),
        "total_rows": metrics.get("total_rows"),
        "country_count": metrics.get("country_count"),
        "year_count": metrics.get("year_count"),
        "missing_country_count": metrics.get("missing_country_count"),
        "metrics_valid": metrics.get("metrics_valid"),

        "estimated_cost_usd": None,
        "actual_cost_usd": None,
        "estimated_carbon_g": None,

        "recorded_at": now_utc()
    }

    columns = ", ".join(record.keys())
    placeholders = ", ".join("?" for _ in record)

    db = connect()

    try:
        with db:
            db.execute(
                f"""
                INSERT INTO aws_job_runs ({columns})
                VALUES ({placeholders})
                ON CONFLICT(task_arn) DO NOTHING
                """,
                tuple(record.values())
            )

            row = db.execute(
                "SELECT run_id FROM aws_job_runs WHERE task_arn = ?",
                (task["task_arn"],)
            ).fetchone()

            return row["run_id"]

    finally:
        db.close()
def list_aws_runs():
    db = connect()

    try:
        rows = db.execute("""
            SELECT *
            FROM aws_job_runs
            ORDER BY run_id DESC
        """).fetchall()

        return [dict(row) for row in rows]

    finally:
        db.close()
def get_aws_benchmark(
    dataset_sha256,
    region,
    job_id=1001,
    image_version="aws-v1"
):
    db = connect()

    try:
        row = db.execute("""
            SELECT
                COUNT(*) AS sample_count,

                AVG(startup_seconds)
                    AS avg_startup_seconds,

                MAX(startup_seconds)
                    AS max_startup_seconds,

                AVG(transfer_seconds)
                    AS avg_transfer_seconds,

                MAX(transfer_seconds)
                    AS max_transfer_seconds,

                AVG(processing_seconds)
                    AS avg_processing_seconds,

                MAX(processing_seconds)
                    AS max_processing_seconds,

                AVG(transfer_speed_mbps)
                    AS avg_transfer_speed_mbps,

                AVG(lifecycle_seconds)
                    AS avg_lifecycle_seconds,

                MAX(lifecycle_seconds)
                    AS max_lifecycle_seconds

            FROM aws_job_runs

              WHERE dataset_sha256 = ?
              AND execution_region = ?
              AND job_id = ?
              AND image_version = ?
              AND successful = 1
              AND metrics_valid = 1
              AND integrity_verified = 1
              AND status = 'STOPPED'
              AND timed_out = 0
            """, (
                dataset_sha256,
                region,
                job_id,
                image_version
            )).fetchone()

        return dict(row)

    finally:
        db.close()
init_db()
init_aws_db()
def init_aws_queue():
    db = connect()

    try:
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS aws_scheduled_jobs (
                    plan_id TEXT PRIMARY KEY,
                    job_id INTEGER NOT NULL,
                    region TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    scheduled_start TEXT NOT NULL,
                    deadline TEXT NOT NULL,
                    reserved_seconds REAL NOT NULL,
                    estimated_cost_usd REAL NOT NULL,
                    predicted_carbon_intensity REAL,
                    plan_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Planned',
                    created_at TEXT NOT NULL,
                    confirmed_at TEXT,
                    started_at TEXT,
                    finished_at TEXT,
                    run_id INTEGER,
                    deadline_met INTEGER,
                    error TEXT
                )
            """)
    finally:
        db.close()


init_aws_queue()
def migrate_aws_workloads():
    db = connect()

    try:
        with db:
            columns = {
                row["name"]
                for row in db.execute(
                    "PRAGMA table_info(aws_job_runs)"
                )
            }

            new_columns = {
                "job_id": "INTEGER",
                "workload": "TEXT",
                "image_version": "TEXT",

                "compressed_size_bytes": "INTEGER",
                "compression_ratio": "REAL",
                "compression_seconds": "REAL",
                "compression_verified": "INTEGER",

                "processed_image_count": "INTEGER",
                "image_input_bytes": "INTEGER",
                "image_output_bytes": "INTEGER",
                "image_processing_seconds": "REAL",
                "image_verified": "INTEGER"
            }

            for name, data_type in new_columns.items():
                if name not in columns:
                    db.execute(
                        f"ALTER TABLE aws_job_runs "
                        f"ADD COLUMN {name} {data_type}"
                    )

            # Bilinen ilk beş CSV analizi deneyini etiketle
            db.execute("""
                UPDATE aws_job_runs
                SET job_id = 1001,
                    workload = 'external_data_processing',
                    image_version = 'aws-v1'
                WHERE job_id IS NULL
                  AND run_id BETWEEN 1 AND 5
                  AND dataset_sha256 = ?
            """, (
                "9d8efc4a9b1cc2ffdfa7f7f6f1e171b"
                "2922e0be2d97c0edf2982e874357ed6de",
            ))

            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_aws_workload
                ON aws_job_runs (
                    job_id,
                    execution_region,
                    image_version,
                    dataset_sha256
                )
            """)

    finally:
        db.close()


migrate_aws_workloads()