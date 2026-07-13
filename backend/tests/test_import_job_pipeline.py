import pytest

from app.tasks.import_pipeline.dispatcher import STAGE_ORDER, next_stage


def test_pipeline_uses_approved_job_stage_order():
    assert STAGE_ORDER == (
        "preparing_pdf",
        "mineru",
        "splitting",
        "embedding",
        "deduplicating",
        "routing",
    )
    assert next_stage("embedding") == "deduplicating"
    assert next_stage("routing") is None


@pytest.mark.parametrize("status", ["succeeded", "cancelled"])
def test_terminal_jobs_have_no_next_stage(status):
    assert next_stage(None, status=status) is None
