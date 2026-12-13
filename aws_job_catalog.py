AWS_JOB_CATALOG = {
    1001: {
        "job_id": 1001,
        "name": "OWID Energy Data Processing",
        "workload": "external_data_processing",
        "image": "greenpipeline-external:aws-v1",
        "image_version": "aws-v1",
        "cpu": 0.25,
        "memory_gb": 0.5,
        "data_size_bytes": 9081888,
        "data_region": "eu-central-1",
        "dataset_key": "datasets/owid_energy.csv",
        "task_definition": "greenpipeline-external:1",
        "dataset_sha256": (
            "9d8efc4a9b1cc2ffdfa7f7f6f1e171b"
            "2922e0be2d97c0edf2982e874357ed6de"
        ),
        "duration_source": "aws_fargate_benchmark",
        "enabled": True
    }
}
AWS_JOB_CATALOG[1002] = {
    **AWS_JOB_CATALOG[1001],
    "task_definition": "greenpipeline-external:2",
    "job_id": 1002,
    "name": "GZIP File Compression",
    "workload": "file_compression",
    "image": "greenpipeline-external:aws-v2",
    "image_version": "aws-v2",
    "enabled": True
}
AWS_JOB_CATALOG[1003] = {
    **AWS_JOB_CATALOG[1001],
    "job_id": 1003,
    "name": "Kodak Image Processing",
    "workload": "image_processing",
    "image": "greenpipeline-external:aws-v3",
    "image_version": "aws-v3",
    "data_size_bytes": 15396679,
    "dataset_key": "datasets/kodak_images.zip",
    "task_definition": "greenpipeline-external:3",
    "dataset_sha256": (
        "13ce017948ddbe1e134b45600864cec"
        "5811edda833989c37f388479d3486fcc2"
    ),
    "enabled": True
}
AWS_JOB_CATALOG[1004] = {
    **AWS_JOB_CATALOG[1002],
    "job_id": 1004,
    "name": "GZIP Compression - Small Dataset",
    "image": "greenpipeline-external:aws-v4",
    "image_version": "aws-v4",
    "task_definition": "greenpipeline-external:4",
    "enabled": True
}

AWS_JOB_CATALOG[1005] = {
    **AWS_JOB_CATALOG[1004],
    "job_id": 1005,
    "name": "GZIP Compression - Large Dataset",
    "data_size_bytes": 197567950,
    "dataset_key": (
        "datasets/pageviews-20250101-120000.txt"
    ),
    "dataset_sha256": (
        "b7b675bc0fe52c21a0fc0b293985480f"
        "c1114f525e3fe809eb378f0fdcaffe86"
    ),
    "timeout_seconds": 300,
    "enabled": True
}
def get_aws_job(job_id):
    job = AWS_JOB_CATALOG.get(job_id)
    if job is None:
        raise ValueError("AWS görevi bulunamadı.")

    if not job["enabled"]:
        raise ValueError("AWS görevi etkin değil.")

    return job.copy()


def list_aws_jobs():
    return [
        job.copy()
        for job in AWS_JOB_CATALOG.values()
        if job["enabled"]
    ]