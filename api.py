from decision_engine import schedule_job_with_uncertainty
from functools import lru_cache
from typing import Literal

from pathlib import Path
from fastapi.responses import FileResponse

from carbon_provider import fetch_forecast_dataframes
import subprocess
import time
import pandas as pd
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from decision_engine import load_carbon_data, schedule_job

app = FastAPI(
    title="GreenPipeline API",
    version="0.1.0"
)


class JobRequest(BaseModel):
    job_id: int


@lru_cache
def get_carbon_data():
    return load_carbon_data()


@app.get("/health")
def health():
    return {"status": "ok", "service": "GreenPipeline"}


@app.get("/jobs")
def list_jobs():
    jobs = pd.read_csv("data/measured_jobs.csv")

    return jobs[
        ["job_id", "workload", "image", "duration_min"]
    ].to_dict(orient="records")


@app.post("/jobs/plan")
def plan_job(request: JobRequest):
    jobs = pd.read_csv("data/measured_jobs.csv")
    matches = jobs[jobs["job_id"] == request.job_id]

    if matches.empty:
        raise HTTPException(
            status_code=404,
            detail="Görev bulunamadı"
        )

    job = matches.iloc[0]

    decision = schedule_job(job, get_carbon_data())

    if decision is None:
        raise HTTPException(
            status_code=422,
            detail="Deadline ve bütçeye uygun plan yok"
        )

    return {
        "job_id": int(job["job_id"]),
        "image": str(job["image"]),
        "selected_region": decision["region"],
        "scheduled_start": str(decision["start"]),
        "estimated_cost_usd": round(
            float(decision["cost_usd"]), 6
        ),
        "estimated_carbon_g": round(
            float(decision["carbon_g"]), 4
        ),
        "execution_status": "simulation_only"
    }


@app.post("/jobs/run")
def run_job(request: JobRequest):
    jobs = pd.read_csv("data/measured_jobs.csv")
    matches = jobs[jobs["job_id"] == request.job_id]

    if matches.empty:
        raise HTTPException(404, "Görev bulunamadı")

    job = matches.iloc[0]
    image = str(job["image"])

    # Yalnızca önceden tanımladığımız imajlara izin ver
    allowed_images = {
        "greenpipeline-worker:v1",
        "greenpipeline-worker:v2"
    }

    if image not in allowed_images:
        raise HTTPException(400, "İzin verilmeyen Docker imajı")

    start = time.perf_counter()

    try:
        process = subprocess.run(
            [
                "docker", "run", "--rm",
                "--cpus", "0.5",
                "--memory", "512m",
                image
            ],
            capture_output=True,
            text=True,
            timeout=60
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "Görev zaman aşımına uğradı")
    except OSError as error:
        raise HTTPException(503, f"Docker başlatılamadı: {error}")

    elapsed = time.perf_counter() - start

    return {
        "job_id": int(job["job_id"]),
        "image": image,
        "success": process.returncode == 0,
        "return_code": process.returncode,
        "actual_runtime_seconds": round(elapsed, 4),
        "output": process.stdout[-2000:],
        "error": process.stderr[-1000:],
        "execution_environment": "local_docker"
    }

from datetime import datetime, timezone


@app.post("/jobs/demo")
def demo_job(request: JobRequest):

    # 1. Geçmiş verilerle plan oluştur
    plan = plan_job(request)

    # 2. Gerçek Docker görevini şimdi, yerelde çalıştır
    execution = run_job(request)

    # 3. İki sonucu tek yanıtta birleştir
    return {
        "job_id": request.job_id,
        "mode": "historical_plan_local_execution",
        "plan": {
            "selected_region": plan["selected_region"],
            "scheduled_start": plan["scheduled_start"],
            "estimated_cost_usd": plan["estimated_cost_usd"],
            "estimated_carbon_g": plan["estimated_carbon_g"]
        },
        "execution": {
            "image": execution["image"],
            "success": execution["success"],
            "actual_runtime_seconds": (
                execution["actual_runtime_seconds"]
            ),
            "return_code": execution["return_code"],
            "environment": "local_docker",
            "completed_at_utc": (
                datetime.now(timezone.utc).isoformat()
            )
        },
        "note": (
            "Plan tarihi geçmiş simülasyondur. "
            "Docker görevi yerelde hemen çalıştırılmıştır. "
            "AWS bölgesi ve planlanan saat uygulanmamıştır."
        )
    }

from database import create_run, update_run, get_run


@app.post("/jobs/tracked-run")
def tracked_run(request: JobRequest):

    # 1. GreenPipeline planını oluştur
    plan = plan_job(request)

    # 2. SQLite'a Pending kaydı ekle
    run_id = create_run(
        request.job_id,
        plan["image"],
        plan["selected_region"]
    )

    # 3. Çalışıyor durumuna geçir
    update_run(run_id, "Running")

    try:
        # 4. Gerçek Docker görevini yerelde çalıştır
        execution = run_job(request)

        status = (
            "Completed"
            if execution["success"]
            else "Failed"
        )

        # 5. Sonucu veritabanına kaydet
        update_run(
            run_id,
            status,
            runtime=execution["actual_runtime_seconds"],
            error=execution["error"] if not execution["success"] else None
        )

    except Exception as error:
        update_run(
            run_id,
            "Failed",
            error=str(error)
        )
        raise

    return {
        "run_id": run_id,
        "job_id": request.job_id,
        "status": status,
        "selected_region": plan["selected_region"],
        "actual_runtime_seconds": execution["actual_runtime_seconds"],
        "execution_environment": "local_docker"
    }


@app.get("/runs/{run_id}")
def read_run(run_id: int):
    result = get_run(run_id)

    if result is None:
        raise HTTPException(
            status_code=404,
            detail="Çalıştırma kaydı bulunamadı"
        )

    return result


from pydantic import Field

from local_scheduler import queue_job, save_simulated_plan
from decision_engine import schedule_job, carbon_data

class ScheduleRequest(BaseModel):
    job_id: int
    delay_seconds: int = Field(ge=5, le=300)
    deadline_seconds: int = Field(ge=1, le=600)

    data_region: Literal[
        "eu-central-1",
        "eu-north-1",
        "eu-west-1"
    ] | None = None


@app.post("/jobs/schedule-local")
def schedule_local(request: ScheduleRequest):

    # 103: Gercek OWID veri isleme gorevi
    if request.job_id == 103:
        try:
            profile = pd.read_csv(
                "data/benchmarks/owid_workload_profile.csv"
            ).iloc[0]
        except (FileNotFoundError, IndexError, pd.errors.EmptyDataError):
            raise HTTPException(
                status_code=404,
                detail="OWID gorev profili bulunamadi"
            )

        image = str(profile["image"])

        planning_seconds = float(
            profile["planning_runtime_seconds"]
        )

        required_seconds = (
            request.delay_seconds + planning_seconds
        )

        if required_seconds > request.deadline_seconds:
            raise HTTPException(
                status_code=422,
                detail=(
                    "Deadline yetersiz! "
                    f"Gerekli sure: {required_seconds:.4f} saniye, "
                    f"izin verilen: {request.deadline_seconds} saniye."
                )
            )


    # Mevcut 101 ve 102 numarali gorevler
    else:
        jobs = pd.read_csv("data/measured_jobs.csv")
        matches = jobs[jobs["job_id"] == request.job_id]

        if matches.empty:
            raise HTTPException(
                status_code=404,
                detail="Gorev bulunamadi"
            )

        image = str(matches.iloc[0]["image"])

    allowed_images = {
        "greenpipeline-worker:v1",
        "greenpipeline-worker:v2",
        "greenpipeline-external:v1"
    }

    if image not in allowed_images:
        raise HTTPException(
            status_code=400,
            detail="Izin verilmeyen Docker imaji"
        )

    return queue_job(
        request.job_id,
        image,
        request.delay_seconds,
        request.deadline_seconds
    )

@app.get("/jobs/plan-balanced/{job_id}")

def plan_balanced(
    job_id: int,
    data_region: Literal[
        "eu-central-1",
        "eu-north-1",
        "eu-west-1" ] | None = None,
data_size_gb: float | None = None,
max_extra_finish_minutes: float | None = None,
transfer_speed_mbps: float = 100
):
    jobs = pd.read_csv("data/jobs_stress_fargate.csv")

    matches = jobs[jobs["job_id"] == job_id]

    if matches.empty:
        raise HTTPException(
            status_code=404,
            detail="Görev bulunamadı"
        )
    job = matches.iloc[0].copy()

    # İstekten veri konumu geldiyse CSV'deki konumu değiştir
    if data_region is not None:
        job["data_region"] = data_region

    if data_size_gb is not None:
        if data_size_gb < 0:
            raise HTTPException(
                status_code=422,
                detail="Veri boyutu negatif olamaz"
            )

        job["data_size_gb"] = data_size_gb


    if transfer_speed_mbps <= 0:
        raise HTTPException(
            status_code=422,
            detail="Aktarım hızı pozitif olmalıdır"
        )

    plan = schedule_job(
        job,
        carbon_data,
        strategy="balanced",
        max_cost_increase_pct=10,
        max_extra_finish_minutes=max_extra_finish_minutes,
        transfer_speed_mbps=transfer_speed_mbps
    )

    if plan is None:
        raise HTTPException(
            status_code=422,
            detail="Deadline ve bütçeye uygun plan bulunamadı"
        )

    return {
        "job_id": job_id,
        "strategy": "balanced",
        "planning_mode": "historical_simulation",
        "selected_region": plan["region"],
        "planned_start": plan["start"].isoformat(),
        "planned_finish": plan["finish"].isoformat(),
        "estimated_cost_usd": float(plan["cost_usd"]),
        "estimated_carbon_g": float(plan["carbon_g"]),
        "transfer_minutes": float(plan["transfer_min"])

    }

@app.post("/jobs/plan-and-schedule-local")
def plan_and_schedule_local(request: ScheduleRequest):

    jobs = pd.read_csv("data/measured_jobs.csv")
    matches = jobs[jobs["job_id"] == request.job_id]

    if matches.empty:
        raise HTTPException(
            status_code=404,
            detail="Gerçek Docker görevi bulunamadı"
        )

    
    job = matches.iloc[0].copy()

    # API'den veri konumu gönderilmişse onu kullan
    if request.data_region is not None:
        job["data_region"] = request.data_region


    # 1. Balanced algoritmasıyla tarihsel plan oluştur
    plan = schedule_job(
        job,
        carbon_data,
        strategy="balanced",
        max_cost_increase_pct=10,
        max_extra_finish_minutes=5
    )

    if plan is None:
        raise HTTPException(
            status_code=422,
            detail="Uygun Balanced planı bulunamadı"
        )


    # Tarihsel modeldeki tahmini çalışma süresi
    planning_seconds = float(job["duration_min"]) * 60

    # Yerel Docker'da daha önce ölçülen süreleri kullan
    from database import connect

    db = connect()
    try:
        row = db.execute(
            """
            SELECT MAX(actual_runtime_seconds)
            FROM job_runs
            WHERE image = ?
              AND status = 'Completed'
              AND actual_runtime_seconds IS NOT NULL
            """,
            (str(job["image"]),)
        ).fetchone()
    finally:
        db.close()

    # Ölçülen maksimum süreye %25 güvenlik payı
    if row and row[0] is not None:
        measured_estimate = float(row[0]) * 1.25
        planning_seconds = max(
            planning_seconds,
            measured_estimate
        )


    required_seconds = request.delay_seconds + planning_seconds

    if required_seconds > request.deadline_seconds:
        raise HTTPException(
            status_code=422,
            detail="Yerel Docker görevi deadline'a yetişemiyor"
        )

    # 3. Gerçek Docker görevini kuyruğa ekle
    result = queue_job(
        request.job_id,
        str(job["image"]),
        request.delay_seconds,
        request.deadline_seconds
    )

    # 4. Balanced simülasyon sonucunu aynı kayda ekle
    save_simulated_plan(
        result["run_id"],
        plan,
        strategy="balanced"
    )

    return {
        **result,
        "planning_mode": "historical_simulation",
        "simulated_region": plan["region"],
        "simulated_start_at": plan["start"].isoformat(),
        "simulated_cost_usd": float(plan["cost_usd"]),
        "simulated_carbon_g": float(plan["carbon_g"]),
        "planning_strategy": "balanced"
    }

@app.get("/jobs/plan-live/{job_id}")
def plan_live(
    job_id: int,
    data_region: Literal[
        "eu-central-1",
        "eu-north-1",
        "eu-west-1"
    ] = "eu-central-1",
    data_size_gb: float = 0.02,
    deadline_minutes: float = 120,
    transfer_speed_mbps: float = 100
):
    if (
        data_size_gb < 0
        or deadline_minutes <= 0
        or transfer_speed_mbps <= 0
    ):
        raise HTTPException(
            status_code=422,
            detail="Gecersiz planlama parametresi"
        )

    jobs = pd.read_csv("data/jobs_stress_fargate.csv")
    matches = jobs[jobs["job_id"] == job_id]

    if matches.empty:
        raise HTTPException(
            status_code=404,
            detail="Gorev bulunamadi"
        )

    job = matches.iloc[0].copy()

    now = pd.Timestamp.now(tz="UTC")

    job["arrival_time"] = now.isoformat()
    job["deadline"] = (
        now + pd.Timedelta(minutes=deadline_minutes)
    ).isoformat()

    job["data_region"] = data_region
    job["data_size_gb"] = data_size_gb

    # Electricity Maps saatlik karbon tahminleri
    try:
        forecast_data = fetch_forecast_dataframes()
    except Exception as error:
        raise HTTPException(
            status_code=503,
            detail="Karbon tahmin servisine erisilemiyor"
        ) from error

    plan = schedule_job(
        job,
        forecast_data,
        strategy="balanced",
        max_cost_increase_pct=10,
        max_extra_finish_minutes=5,
        transfer_speed_mbps=transfer_speed_mbps
    )

    if plan is None:
        raise HTTPException(
            status_code=422,
            detail="Deadline, butce veya tahmin araligina uygun plan yok"
        )

    return {
        "job_id": job_id,
        "planning_mode": "current_forecast",
        "execution_mode": "planning_only",
        "carbon_source": "Electricity Maps",
        "selected_region": plan["region"],
        "planned_start": plan["start"].isoformat(),
        "planned_finish": plan["finish"].isoformat(),
        "estimated_cost_usd": float(plan["cost_usd"]),
        "estimated_carbon_g": float(plan["carbon_g"]),
        "transfer_minutes": float(plan["transfer_min"])
    }

@app.get("/jobs/plan-uncertainty/{job_id}")
def plan_uncertainty(
    job_id: int,
    data_region: Literal[
        "eu-central-1",
        "eu-north-1",
        "eu-west-1"
    ] = "eu-central-1",
    data_size_gb: float = 0.02,
    deadline_minutes: float = 120,
    transfer_speed_mbps: float = 100
):
    if (
        data_size_gb < 0
        or deadline_minutes <= 0
        or transfer_speed_mbps <= 0
    ):
        raise HTTPException(
            status_code=422,
            detail="Gecersiz planlama parametresi"
        )

    jobs = pd.read_csv("data/jobs_stress_fargate.csv")
    matches = jobs[jobs["job_id"] == job_id]

    if matches.empty:
        raise HTTPException(
            status_code=404,
            detail="Gorev bulunamadi"
        )

    job = matches.iloc[0].copy()
    now = pd.Timestamp.now(tz="UTC")

    job["arrival_time"] = now.isoformat()
    job["deadline"] = (
        now + pd.Timedelta(minutes=deadline_minutes)
    ).isoformat()
    job["data_region"] = data_region
    job["data_size_gb"] = data_size_gb

    try:
        carbon_data = fetch_forecast_dataframes()
    except Exception as error:
        raise HTTPException(
            status_code=503,
            detail="Karbon tahmin servisine erisilemiyor"
        ) from error

    result = schedule_job_with_uncertainty(
        job,
        carbon_data,
        max_cost_increase_pct=10,
        max_extra_finish_minutes=5,
        transfer_speed_mbps=transfer_speed_mbps
    )

    plan = result["plan"]

    if plan is None:
        raise HTTPException(
            status_code=422,
            detail="Uygun plan bulunamadi"
        )

    return {
        "job_id": job_id,
        "scheduling_mode": result["mode"],
        "selected_region": plan["region"],
        "planned_start": plan["start"].isoformat(),
        "planned_finish": plan["finish"].isoformat(),
        "estimated_cost_usd": float(plan["cost_usd"]),
        "carbon_selection_score_g": float(plan["carbon_g"]),
        "transfer_minutes": float(plan["transfer_min"]),
        "execution_mode": "planning_only"
    }

@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(
        Path(__file__).resolve().parent / "dashboard.html"
    )

@app.get("/jobs/catalog")
def get_job_catalog():
    jobs = pd.read_csv("data/jobs_stress_fargate.csv")

    columns = [
        "job_id",
        "cpu",
        "memory_gb",
        "duration_min"
    ]

    return jobs[columns].sort_values("job_id").to_dict(
        orient="records"
    )
from database import list_aws_runs
from aws_executor import check_region, REGION_CONFIGS


@app.get("/aws/runs")
def get_aws_runs():
    return list_aws_runs()


@app.get("/aws/regions")
def get_aws_regions():
    return [
        {
            "region": region,
            "enabled": config["enabled"]
        }
        for region, config in REGION_CONFIGS.items()
    ]

@app.get("/aws/health/{region}")
def aws_health(region: str):
    if region not in REGION_CONFIGS:
        raise HTTPException(
            status_code=404,
            detail="AWS bölgesi tanımlı değil."
        )

    return check_region(region)
from aws_executor import start_task


class AWSPlanRequest(BaseModel):
    region: str

import os
from uuid import uuid4
from threading import Lock
from datetime import datetime, timezone

from aws_planner import plan_aws_job

from aws_executor import (
    execute_aws_job,
    validate_execution_window
)
from database import connect
import json


class AWSOptimizationRequest(BaseModel):
    job_id: int = 1001
    deadline: str
    strategy: str = "uncertainty"
    max_cost_usd: float = 0.25


class AWSExecuteRequest(BaseModel):
    plan_id: str
    confirmed: bool = False


@app.post("/aws/plan")
def plan_aws_task(request: AWSOptimizationRequest):

    try:
        result = plan_aws_job(
            job_id=request.job_id,
            deadline=request.deadline,
            strategy=request.strategy,
            max_cost_usd=request.max_cost_usd
        )

        plan = result["plan"]

        if not check_region(
            plan["region"],
            job_id=plan["job_id"]
        )["ready"]:
            raise HTTPException(
                status_code=503,
                detail="AWS bölgesi hazır değil."
            )

        plan_id = uuid4().hex
        db = connect()

        try:
            with db:
                db.execute("""
                    INSERT INTO aws_scheduled_jobs (
                        plan_id, job_id, region,
                        strategy, mode, scheduled_start,
                        deadline, reserved_seconds,
                        estimated_cost_usd,
                        predicted_carbon_intensity,
                        plan_json, status, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    plan_id,
                    plan["job_id"],
                    plan["region"],
                    plan["strategy"],
                    plan["mode"],
                    plan["scheduled_start"],
                    plan["deadline"],
                    plan["reserved_seconds"],
                    plan["estimated_cost_usd"],
                    plan["predicted_carbon_intensity"],
                    json.dumps(result),
                    "Planned",
                    datetime.now(timezone.utc).isoformat()
                ))
        finally:
            db.close()

        return {"plan_id": plan_id, **result}

    except HTTPException:
        raise

    except ValueError as error:
        raise HTTPException(
            status_code=422,
            detail=str(error)
        )


@app.post("/aws/execute")
def execute_aws_task(request: AWSExecuteRequest):

    if not request.confirmed:
        raise HTTPException(
            status_code=400,
            detail="Gerçek çalıştırma onayı gerekli."
        )

    if os.environ.get("AWS_EXECUTION_ENABLED") != "true":
        raise HTTPException(
            status_code=403,
            detail="Gerçek AWS çalıştırması kapalı."
        )

    db = connect()

    try:
        db.execute("BEGIN IMMEDIATE")

        job = db.execute("""
            SELECT *
            FROM aws_scheduled_jobs
            WHERE plan_id = ?
        """, (request.plan_id,)).fetchone()

        if job is None:
            raise HTTPException(
                status_code=404,
                detail="Plan bulunamadı."
            )

        if job["status"] != "Planned":
            raise HTTPException(
                status_code=409,
                detail="Plan daha önce işleme alınmış."
            )

        now = datetime.now(timezone.utc)

        start = datetime.fromisoformat(
            job["scheduled_start"]
        )

        deadline = datetime.fromisoformat(
            job["deadline"]
        )

        remaining = (
            deadline - max(now, start)
        ).total_seconds()

        if remaining < job["reserved_seconds"]:
            raise HTTPException(
                status_code=422,
                detail="Deadline için yeterli süre yok."
            )

        db.execute("""
            UPDATE aws_scheduled_jobs
            SET status = 'Scheduled',
                confirmed_at = ?
            WHERE plan_id = ?
              AND status = 'Planned'
        """, (
            now.isoformat(),
            request.plan_id
        ))

        db.commit()

        return {
            "plan_id": request.plan_id,
            "region": job["region"],
            "scheduled_start": job["scheduled_start"],
            "status": "Scheduled"
        }

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()

@app.get("/aws/scheduled")
def list_scheduled_aws_jobs():

    db = connect()

    try:
        rows = db.execute("""
            SELECT *
            FROM aws_scheduled_jobs
            ORDER BY created_at DESC
        """).fetchall()

        return [dict(row) for row in rows]

    finally:
        db.close()
@app.get("/aws/catalog")
def aws_catalog():
    from aws_job_catalog import list_aws_jobs

    return list_aws_jobs()