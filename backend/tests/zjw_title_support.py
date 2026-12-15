"""标题同步试点及独立提交哨兵共享的原始建题前置。"""
from sqlalchemy.orm import Session

from app.models import (
    ImportBatch,
    ImportBatchItem,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
)
from tests.conftest import USER_ID


SOURCE_URL = "https://zujuan.xkw.com/11p3628730.html"


def _create_zjw_paper_and_item(
    db: Session,
    *,
    paper_title: str = "组卷网试卷 3628730",
    source_title: str | None = None,
    item_title: str = "组卷网试卷 3628730",
):
    batch = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    paper = Paper(
        paper_title=paper_title,
        source_title=source_title,
        subject="math",
        source_provider="zjw",
        source_external_id="3628730",
        source_url=SOURCE_URL,
        canonical_url=SOURCE_URL,
    )
    db.add_all([batch, paper])
    db.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        current_stage=ImportJobStage.extracting_questions,
        status=ImportJobStatus.running,
        stage_inputs={"source_url": SOURCE_URL, "source_edition": "annotated"},
        stage_states={},
        stage_outputs={},
    )
    item = ImportBatchItem(
        batch_id=batch.id,
        source_order=1,
        source_url=SOURCE_URL,
        canonical_url=SOURCE_URL,
        source_external_id="3628730",
        paper_title=item_title,
        paper_id=paper.id,
    )
    db.add_all([job, item])
    db.flush()
    item.job_id = job.id
    db.commit()
    return paper, item, job
