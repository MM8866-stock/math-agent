"""导入提交接口的数据契约。"""

import uuid

from pydantic import BaseModel

from app.models.import_job import ImportJobStatus


class FileImportResponse(BaseModel):
    """本地 PDF 导入或重复跳过结果。"""

    duplicate: bool
    batch_id: uuid.UUID
    paper_id: uuid.UUID
    job_id: uuid.UUID
    paper_title: str
    job_status: ImportJobStatus
    polling_url: str
    existing_batch_id: uuid.UUID | None = None
    existing_job_id: uuid.UUID | None = None
