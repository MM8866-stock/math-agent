"""试卷资源请求模型。"""

import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PaperPatch(BaseModel):
    """试卷元数据局部更新请求：必须带乐观锁 version，其余字段可选。"""
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    paper_title: str | None = Field(default=None, max_length=512)
    subject: str | None = Field(default=None, max_length=64)
    stage: str | None = Field(default=None, max_length=64)
    grade: str | None = Field(default=None, max_length=64)
    semester: str | None = Field(default=None, max_length=64)
    exam_year: int | None = Field(default=None, ge=0, le=9999)
    region: str | None = Field(default=None, max_length=128)
    school: str | None = Field(default=None, max_length=128)
    exam_type: str | None = Field(default=None, max_length=128)

    @field_validator("paper_title", "subject")
    @classmethod
    def require_non_blank(cls, value: str | None) -> str | None:
        """标题与学科不允许是纯空白；通过后返回去空白后的值。"""
        if value is not None and not value.strip():
            raise ValueError("value must not be blank")
        return value.strip() if value is not None else None

    @field_validator("school")
    @classmethod
    def normalize_school(cls, value: str | None) -> str | None:
        """规范化学校字段；空白文本归一为 None 以便清空。"""
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


# 批量删除一次最多接受的试卷数：一次请求只处理一页选择，避免超长事务。
MAX_BATCH_DELETE_PAPERS = 100


class PaperBatchDelete(BaseModel):
    """试卷库批量删除请求。重复的 id 由服务层按顺序去重。"""

    model_config = ConfigDict(extra="forbid")

    paper_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_BATCH_DELETE_PAPERS)
