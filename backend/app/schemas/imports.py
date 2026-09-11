"""导入提交接口的数据契约。"""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.models.import_job import ImportJobStatus


class SplitSelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    split_strategy: Literal["rule", "llm"] = "rule"
    llm_cost_acknowledged: StrictBool = False
    expected_analyzer_generation: int | None = Field(default=None, ge=0, strict=True)


class SplitSummaryResponse(BaseModel):
    split_strategy: Literal["rule", "llm"] = "rule"
    split_model: str | None = None
    split_config_version: int | None = None
    split_usage: dict | None = None


class FileImportResponse(SplitSummaryResponse):
    """本地 PDF 导入或重复跳过结果。"""

    duplicate: bool
    batch_id: uuid.UUID
    paper_id: uuid.UUID
    job_id: uuid.UUID
    paper_title: str
    job_status: ImportJobStatus
    polling_url: str
