"""答卷识别与逐题批改共用的数据边界。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.schemas.learning import Amount, Label

MAX_ITEMS = 200
QuestionKind = Literal["choice", "fill_blank", "subjective", "proof", "unknown"]
GradeStatus = Literal["correct", "partial", "incorrect", "blank", "uncertain"]
GradeSource = Literal["rule", "model", "review", "manual"]
EvidenceSource = Literal["paper", "model", "none"]
_Text = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[^\x00]*$")]
_Answer = Annotated[_Text, Field(max_length=12_000)]
_Note = Annotated[_Text, Field(max_length=4_000)]
_Knowledge = Annotated[Label, Field(max_length=256)]


class RecognizedItem(BaseModel):
    """要求每一字段显式给出，空白与无法辨认由 status 区分。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    key: Annotated[Label, Field(max_length=64)] | None
    number: Label = Field(max_length=64)
    stem: _Text = Field(max_length=20_000)
    kind: QuestionKind
    answer: _Answer | None
    reference: _Answer | None
    full_score: Annotated[Amount, Field(gt=0)] | None
    score: Amount | None
    status: GradeStatus
    diagnosis: _Note
    advice: _Note
    knowledge: list[_Knowledge] = Field(max_length=64)
    page: Annotated[int, Field(ge=1)] | None

    @field_validator("answer", "reference")
    @classmethod
    def empty_to_none(cls, value: str | None) -> str | None:
        return value or None

    @model_validator(mode="after")
    def validate_score(self) -> Self:
        if self.score is not None and self.full_score is not None and self.score > self.full_score:
            raise ValueError("得分不能超过本题满分")
        return self


class GradeItem(RecognizedItem):
    """source 只由服务端赋值，模型不可以自己提升判分可信度。"""

    source: GradeSource
    reference_source: EvidenceSource
    knowledge_source: EvidenceSource

    @model_validator(mode="after")
    def validate_evidence(self) -> Self:
        if (self.reference is None) != (self.reference_source == "none"):
            raise ValueError("参考答案与来源不一致")
        if (not self.knowledge) != (self.knowledge_source == "none"):
            raise ValueError("知识点与来源不一致")
        if self.key is None and "paper" in (self.reference_source, self.knowledge_source):
            raise ValueError("无标准卷的题目不能标为试卷来源")
        if self.source == "rule" and self.reference_source != "paper":
            raise ValueError("自动核算必须有标准卷答案")
        return self
