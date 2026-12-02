
from decision_engine import schedule_job
from uncertainty_model import prepare_uncertainty_carbon_data


def schedule_job_with_uncertainty(job, carbon_data, **kwargs):
    adjusted_data, mode = prepare_uncertainty_carbon_data(
        carbon_data
    )

    plan = schedule_job(
        job,
        adjusted_data,
        strategy="balanced",
        **kwargs
    )

    return {
        "plan": plan,
        "mode": mode
    }
