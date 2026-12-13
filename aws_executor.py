import boto3
from threading import Lock
from contextlib import contextmanager
from botocore.config import Config

AWS_EXECUTION_LOCK = Lock()
REGION_CONFIGS = {
    "eu-central-1": {
        "cluster": "greenpipeline-cluster",
        "task_definition": "greenpipeline-external:1",
        "subnets": [
            "subnet-0b62a1ce6d9347f0b"
        ],
        "security_groups": [
            "sg-0ff1787d204373d87"
        ],
        "log_group": "/ecs/greenpipeline",
        "enabled": True
    },

    "eu-north-1": {
        "cluster": "greenpipeline-cluster",
        "task_definition": "greenpipeline-external:1",
        "subnets": [
            "subnet-02cac70c5d8bdfc50"
        ],
        "security_groups": [
            "sg-0e8ef09c5e3e29c78"
        ],
        "log_group": "/ecs/greenpipeline",
        "enabled": True
    },

    "eu-west-1": {
        "cluster": "greenpipeline-cluster",
        "task_definition": "greenpipeline-external:1",
        "subnets": [
            "subnet-0d900c4b248275648"
        ],
        "security_groups": [
            "sg-043d94b02842dd581"
        ],
        "log_group": "/ecs/greenpipeline",
        "enabled": True
    }
}
def get_ecs_client(region):
    if region not in REGION_CONFIGS:
        raise ValueError(
            f"Desteklenmeyen AWS bölgesi: {region}"
        )

    return boto3.client(
        "ecs",
        region_name=region,
        config=Config(
            connect_timeout=10,
            read_timeout=30,
            retries={
                "total_max_attempts": 2
            }
        )
    )


def check_region(region, job_id=1001):
    from aws_job_catalog import get_aws_job

    job = get_aws_job(job_id)
    config = REGION_CONFIGS.get(region)

    if not config or not config["enabled"]:
        return {
            "region": region,
            "ready": False,
            "reason": "AWS altyapısı hazır değil"
        }

    ecs = get_ecs_client(region)

    response = ecs.describe_clusters(
        clusters=[config["cluster"]]
    )

    clusters = response.get("clusters", [])

    cluster_active = (
        bool(clusters)
        and clusters[0]["status"] == "ACTIVE"
    )

    task_response = ecs.describe_task_definition(
        taskDefinition=job["task_definition"]
    )

    task_active = (
        task_response["taskDefinition"]["status"]
        == "ACTIVE"
    )

    return {
        "region": region,
        "cluster_active": cluster_active,
        "task_definition_active": task_active,
        "ready": cluster_active and task_active
    }

def start_task(
    region,
    dry_run=True,
    client_token=None,
    job_id=1001
):
    from aws_job_catalog import get_aws_job

    job = get_aws_job(job_id)

    config = REGION_CONFIGS.get(region)

    if not config or not config["enabled"]:
        raise ValueError(
            f"AWS bölgesi hazır değil: {region}"
        )

    task_parameters = {
        "cluster": config["cluster"],
        "taskDefinition": job["task_definition"],
        "launchType": "FARGATE",
        "platformVersion": "1.4.0",
        "count": 1,
                "overrides": {
            "containerOverrides": [
                {
                    "name": "greenpipeline-worker",
                    "environment": [
                        {
                            "name": "WORKLOAD",
                            "value": job["workload"]
                        },
                        {
                            "name": "S3_KEY",
                            "value": job["dataset_key"]
                        },
                        {
                            "name": "S3_REGION",
                            "value": job["data_region"]
                        },
                        {
                            "name": "DATASET_SHA256",
                            "value": job["dataset_sha256"]
                        }
                    ]
                }
            ]
        },
        "networkConfiguration": {
            "awsvpcConfiguration": {
                "subnets": config["subnets"],
                "securityGroups": config["security_groups"],
                "assignPublicIp": "ENABLED"
            }
        }
    }

    if dry_run:
        return {
            "region": region,
            "execution_mode": "dry_run",
            "task_started": False,
            "parameters": task_parameters
        }

    import os

    if os.environ.get("AWS_EXECUTION_ENABLED") != "true":
        raise RuntimeError("Gerçek AWS çalıştırması kapalı.")

    if not client_token:
        raise ValueError("Benzersiz görev tokeni gerekli.")

    if not check_region(region, job_id=job_id)["ready"]:
        raise RuntimeError("AWS altyapısı hazır değil.")
    if count_active_tasks(region) >= 1:
        raise RuntimeError(
            "Aktif AWS görevi var. Yeni görev başlatılamaz."
        )
    ecs = get_ecs_client(region)

    response = ecs.run_task(
        **task_parameters,
        clientToken=client_token
    )

    tasks = response.get("tasks", [])

    if response.get("failures") or not tasks:
        raise RuntimeError(
            f"Görev başlatılamadı: {response.get('failures')}"
        )

    task = tasks[0]

    return {
        "region": region,
        "execution_mode": "aws_fargate",
        "task_started": True,
        "task_arn": task["taskArn"],
        "status": task["lastStatus"]
    }
def get_task_status(region, task_arn):

    ecs = get_ecs_client(region)
    config = REGION_CONFIGS[region]

    response = ecs.describe_tasks(
        cluster=config["cluster"],
        tasks=[task_arn]
    )

    if response.get("failures"):
        raise RuntimeError(
            f"Görev sorgulanamadı: {response['failures']}"
        )

    tasks = response.get("tasks", [])

    if not tasks:
        raise RuntimeError("AWS görevi bulunamadı.")

    task = tasks[0]

    containers = task.get("containers", [])
    container = containers[0] if containers else {}

    def format_time(value):
        return value.isoformat() if value else None

    return {
        "region": region,
        "task_arn": task["taskArn"],
        "status": task["lastStatus"],
        "desired_status": task.get("desiredStatus"),
        "created_at": format_time(task.get("createdAt")),
        "pull_started_at": format_time(task.get("pullStartedAt")),
        "pull_stopped_at": format_time(task.get("pullStoppedAt")),
        "started_at": format_time(task.get("startedAt")),
        "stopped_at": format_time(task.get("stoppedAt")),
        "exit_code": container.get("exitCode"),
        "stopped_reason": task.get("stoppedReason"),
        "successful": (
            task["lastStatus"] == "STOPPED"
            and container.get("exitCode") == 0
        )
    }
def stop_task(region, task_arn, dry_run=True):

    config = REGION_CONFIGS.get(region)

    if not config or not config["enabled"]:
        raise ValueError("AWS bölgesi hazır değil.")

    if dry_run:
        return {
            "region": region,
            "task_arn": task_arn,
            "execution_mode": "dry_run",
            "stop_requested": False
        }

    ecs = get_ecs_client(region)

    current = get_task_status(region, task_arn)

    if current["status"] == "STOPPED":
        return current

    response = ecs.stop_task(
        cluster=config["cluster"],
        task=task_arn,
        reason="GreenPipeline execution timeout"
    )

    return {
        "region": region,
        "task_arn": task_arn,
        "stop_requested": True,
        "status": response["task"]["lastStatus"]
    }
def wait_for_task(
    region,
    task_arn,
    timeout_seconds=120,
    poll_interval=5,
    stop_grace_seconds=60
):
    import time

    if min(timeout_seconds, poll_interval, stop_grace_seconds) <= 0:
        raise ValueError("Süre değerleri pozitif olmalıdır.")

    start = time.monotonic()

    while True:
        result = get_task_status(region, task_arn)

        if result["status"] == "STOPPED":
            result["timed_out"] = False
            return result

        elapsed = time.monotonic() - start

        if elapsed >= timeout_seconds:
            stop_task(
                region,
                task_arn,
                dry_run=False
            )

            stop_start = time.monotonic()

            while True:
                result = get_task_status(region, task_arn)

                if result["status"] == "STOPPED":
                    result["timed_out"] = True
                    result["successful"] = False
                    return result

                if time.monotonic() - stop_start >= stop_grace_seconds:
                    raise TimeoutError(
                        "Görevin tamamen durduğu doğrulanamadı."
                    )

                time.sleep(poll_interval)

        time.sleep(poll_interval)
def count_active_tasks(region):

    config = REGION_CONFIGS.get(region)

    if not config or not config["enabled"]:
        raise ValueError("AWS bölgesi hazır değil.")

    ecs = get_ecs_client(region)

    paginator = ecs.get_paginator("list_tasks")

    task_arns = set()

    for page in paginator.paginate(
        cluster=config["cluster"],
        desiredStatus="RUNNING",
        launchType="FARGATE"
    ):
        task_arns.update(page.get("taskArns", []))

    return len(task_arns)

def get_task_logs(region, task_arn):

    config = REGION_CONFIGS.get(region)

    if not config or not config["enabled"]:
        raise ValueError("AWS bölgesi hazır değil.")

    task_id = task_arn.rsplit("/", 1)[-1]

    log_stream = f"worker/greenpipeline-worker/{task_id}"

    logs_client = boto3.client(
        "logs",
        region_name=region,
        config=Config(
            connect_timeout=10,
            read_timeout=30,
            retries={"total_max_attempts": 2}
        )
    )

    messages = []
    next_token = None

    while True:
        params = {
            "logGroupName": config["log_group"],
            "logStreamName": log_stream,
            "startFromHead": True
        }

        if next_token:
            params["nextToken"] = next_token

        response = logs_client.get_log_events(**params)

        messages.extend(
            event["message"]
            for event in response.get("events", [])
        )

        new_token = response.get("nextForwardToken")

        if not new_token or new_token == next_token:
            break

        next_token = new_token

    return {
        "region": region,
        "task_id": task_id,
        "log_stream": log_stream,
        "messages": messages
    }
def parse_task_metrics(
    log_data,
    workload="external_data_processing"
):
    import math

    metrics = {}

    common_fields = {
        "Kaynak bölge": ("source_region", str),
        "Dosya boyutu (byte)": ("data_size_bytes", int),
        "İndirme süresi (sn)": ("transfer_seconds", float),
        "SHA-256": ("dataset_sha256", str),
        "Veri bütünlüğü": ("integrity_status", str),
        "Ortalama indirme hızı (Mbps)": (
            "transfer_speed_mbps", float
        ),
        "İşlem süresi (sn)": ("processing_seconds", float)
    }

    workload_fields = {
        "external_data_processing": {
            "Toplam kayıt": ("total_rows", int),
            "Ülke/bölge sayısı": ("country_count", int),
            "Farklı yıl sayısı": ("year_count", int),
            "Ülkesi eksik kayıt": (
                "missing_country_count", int
            )
        },

        "file_compression": {
            "Orijinal boyut (byte)": (
                "original_size_bytes", int
            ),
            "Sıkıştırılmış boyut (byte)": (
                "compressed_size_bytes", int
            ),
            "Boyut azalması (%)": (
                "compression_ratio", float
            ),
            "Sıkıştırma süresi (sn)": (
                "compression_seconds", float
            ),
            "Sıkıştırma bütünlüğü": (
                "compression_status", str
            )
        },
        "image_processing": {
            "İşlenen görüntü sayısı": (
                "processed_image_count", int
            ),
            "Girdi boyutu (byte)": (
                "image_input_bytes", int
            ),
            "Çıktı boyutu (byte)": (
                "image_output_bytes", int
            ),
            "Görüntü işleme süresi (sn)": (
                "image_processing_seconds", float
            ),
            "Görüntü doğrulaması": (
                "image_status", str
            )
        }
    }

    if workload not in workload_fields:
        raise ValueError("Desteklenmeyen iş yükü.")

    field_map = {
        **common_fields,
        **workload_fields[workload]
    }

    messages = log_data["messages"]

    for message in messages:
        key, separator, value = message.partition(":")

        if separator and key.strip() in field_map:

            name, converter = field_map[key.strip()]

            try:
                converted = converter(value.strip())

                if converter is float:
                    if not math.isfinite(converted):
                        continue

                metrics[name] = converted

            except (ValueError, TypeError):
                continue

    required_fields = {
        name for name, _ in field_map.values()
    }

    missing = required_fields - metrics.keys()

    metrics["missing_fields"] = sorted(missing)

    metrics["integrity_verified"] = (
        metrics.get("integrity_status") == "DOĞRULANDI"
    )

    metrics["completed"] = (
        "Görev başarıyla tamamlandı." in messages
    )

    metrics["metrics_valid"] = (
        not missing
        and metrics["integrity_verified"]
        and metrics["completed"]
    )

    if workload == "file_compression":

        metrics["compression_verified"] = (
            metrics.get("compression_status") == "DOĞRULANDI"
        )

        metrics["metrics_valid"] = (
            metrics["metrics_valid"]
            and metrics["compression_verified"]
            and metrics.get("original_size_bytes")
                == metrics.get("data_size_bytes")
            and metrics.get("compressed_size_bytes", 0) > 0
            and "İş yükü: file_compression" in messages
        )
    if workload == "image_processing":

        metrics["image_verified"] = (
            metrics.get("image_status") == "DOĞRULANDI"
        )

        metrics["metrics_valid"] = (
            metrics["metrics_valid"]
            and metrics["image_verified"]
            and metrics.get("processed_image_count") == 24
            and 0 < metrics.get("image_input_bytes", 0)
                <= metrics.get("data_size_bytes", 0)
            and metrics.get("image_output_bytes", 0) > 0
            and metrics.get("image_processing_seconds", 0) > 0
            and "İş yükü: image_processing" in messages
        )
    return metrics
@contextmanager
def execution_guard():

    acquired = AWS_EXECUTION_LOCK.acquire(
        blocking=False
    )

    if not acquired:
        raise RuntimeError(
            "Başka bir AWS çalıştırma işlemi devam ediyor."
        )

    try:
        yield

    finally:
        AWS_EXECUTION_LOCK.release()

def execute_aws_job(
    region,
    confirmed=False,
    client_token=None,
    scheduled_start=None,
    deadline=None,
    required_seconds=120,
    job_id=1001
):
    from database import save_aws_run
    from aws_job_catalog import get_aws_job

    if confirmed is not True:
        raise ValueError("Gerçek çalıştırma onayı gerekli.")

    if not client_token:
        raise ValueError("Görev tokeni gerekli.")

    job = get_aws_job(job_id)

    with execution_guard():

        if scheduled_start is None or deadline is None:
            raise ValueError(
                "Planlanan başlangıç ve deadline gerekli."
            )

        validate_execution_window(
            scheduled_start=scheduled_start,
            deadline=deadline,
            required_seconds=max(120, required_seconds)
        )

        execution = start_task(
            region=region,
            dry_run=False,
            client_token=client_token,
            job_id=job_id
        )

        task_arn = execution["task_arn"]

        task = wait_for_task(
            region,
            task_arn,
            timeout_seconds=120
        )

        task.update({
            "job_id": job_id,
            "workload": job["workload"],
            "image_version": job["image_version"]
        })

        metrics = {}

        if task["successful"]:

            logs = get_task_logs(region, task_arn)

            metrics = parse_task_metrics(
                logs,
                workload=job["workload"]
            )

            if (
                metrics.get("dataset_sha256")
                != job["dataset_sha256"]
                or metrics.get("data_size_bytes")
                != job["data_size_bytes"]
                or metrics.get("source_region")
                != job["data_region"]
            ):
                metrics["metrics_valid"] = False

        run_id = save_aws_run(task, metrics)

        return {
            "run_id": run_id,
            "job_id": job_id,
            "workload": job["workload"],
            "region": region,
            "task_arn": task_arn,
            "successful": (
                task["successful"]
                and metrics.get("metrics_valid", False)
            ),
            "task": task,
            "metrics": metrics
        }

    if confirmed is not True:
        raise ValueError("Gerçek çalıştırma onayı gerekli.")

    if not client_token:
        raise ValueError("Görev tokeni gerekli.")

    from database import save_aws_run

    with execution_guard():
        if scheduled_start is None or deadline is None:
            raise ValueError(
                "Planlanan başlangıç ve deadline gerekli."
            )

        validate_execution_window(
            scheduled_start=scheduled_start,
            deadline=deadline,
            required_seconds=max(120, required_seconds)
        )
        execution = start_task(
            region=region,
            dry_run=False,
            client_token=client_token
        )

        task_arn = execution["task_arn"]

        task = wait_for_task(
            region,
            task_arn,
            timeout_seconds=120
        )

        metrics = {}

        if task["successful"]:
            logs = get_task_logs(region, task_arn)
            metrics = parse_task_metrics(logs)

        run_id = save_aws_run(task, metrics)

        return {
            "run_id": run_id,
            "region": region,
            "task_arn": task_arn,
            "successful": (
                task["successful"]
                and metrics.get("metrics_valid", False)
            ),
            "task": task,
            "metrics": metrics
        }

def validate_execution_window(
    scheduled_start,
    deadline,
    required_seconds
):
    from datetime import datetime, timezone
    import math

    start = datetime.fromisoformat(scheduled_start)
    end = datetime.fromisoformat(deadline)

    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("Zaman dilimi belirtilmelidir.")

    if not math.isfinite(required_seconds) or required_seconds <= 0:
        raise ValueError("Görev süresi pozitif olmalıdır.")

    if end <= start:
        raise ValueError("Deadline başlangıçtan sonra olmalıdır.")

    now = datetime.now(timezone.utc)

    if now < start:
        raise ValueError("Planlanan başlangıç zamanı henüz gelmedi.")

    remaining_seconds = (end - now).total_seconds()

    if remaining_seconds <= 0:
        raise ValueError("Görevin deadline süresi geçmiş.")

    if remaining_seconds < required_seconds:
        raise ValueError("Görevi tamamlamak için yeterli süre yok.")

    return {
        "deadline_valid": True,
        "remaining_seconds": remaining_seconds,
        "required_seconds": required_seconds
    }

if __name__ == "__main__":
    import json

    print(
        json.dumps(
            check_region("eu-central-1"),
            indent=4,
            ensure_ascii=False
        )
    )