"""试卷资源请求模型。"""

from pydantic import BaseModel, ConfigDict, Field, field_validator


class PaperPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    paper_title: str | None = Field(default=None, max_length=512)
    subject: str | None = Field(default=None, max_length=64)
    stage: str | None = Field(default=None, max_length=64)
    grade: str | None = Field(default=None, max_length=64)
    semester: str | None = Field(default=None, max_length=64)
    exam_year: int | None = Field(default=None, ge=0, le=9999)
    region: str | None = Field(default=None, max_length=128)
    exam_type: str | None = Field(default=None, max_length=128)

    @field_validator("paper_title", "subject")
    @classmethod
    def require_non_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("value must not be blank")
        return value.strip() if value is not None else None
