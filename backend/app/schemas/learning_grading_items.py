"""答卷识别与逐题批改共用的数据边界。"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.schemas.learning import Amount, Label

MAX_ITEMS = 200
QuestionKind = Literal["choice", "fill_blank", "subjective", "proof", "unknown"]
GradeStatus = Literal["correct", "partial", "incorrect", "blank", "uncertain"]
GradeSource = Literal["rule", "model", "review", "manual"]
EvidenceSource = Literal["paper", "model", "none"]
# 概念不清、思路方法、计算失误、审题抄写、步骤不全。未作答由 status=blank 表示，不另设错因。
ErrorCause = Literal["concept", "method", "calculation", "reading", "incomplete"]
# 错因只描述失分的题；待复核的题保留模型建议，供老师参考。
CAUSE_STATUSES = ("incorrect", "partial", "uncertain")
_Text = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[^\x00]*$")]
_Answer = Annotated[_Text, Field(max_length=12_000)]
_Note = Annotated[_Text, Field(max_length=4_000)]
_Knowledge = Annotated[Label, Field(max_length=256)]
_CatalogId = Annotated[Label, Field(max_length=128)]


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
    # 只能取提示词附带的知识目录编号，服务端校验后换成名称。
    knowledge_ids: list[_CatalogId] = Field(max_length=8)
    error_cause: ErrorCause | None
    pitfall_ids: list[_CatalogId] = Field(max_length=4)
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

    @model_validator(mode="after")
    def validate_cause(self) -> Self:
        # 模型协议：只有判为错或部分对的题给错因和易错点，自相矛盾的输出整份拒收。
        if self.status not in ("incorrect", "partial") and (self.error_cause or self.pitfall_ids):
            raise ValueError("只有失分的题可以给出错因与易错点")
        return self


class GradeItem(RecognizedItem):
    """source 只由服务端赋值，模型不可以自己提升判分可信度。

    knowledge、pitfalls 是写入时的名称快照，历史结果展示不依赖目录；统计用编号。
    """

    knowledge: list[_Knowledge] = Field(max_length=64)
    pitfalls: list[_Knowledge] = Field(max_length=4)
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

    @model_validator(mode="after")
    def validate_cause(self) -> Self:
        # 覆盖模型协议的同名校验：交复核的题保留模型建议的错因，供老师参考。
        if self.status not in CAUSE_STATUSES and (self.error_cause or self.pitfall_ids):
            raise ValueError("只有失分或待复核的题可以有错因与易错点")
        if len(self.pitfalls) != len(self.pitfall_ids):
            raise ValueError("易错点名称与编号不一致")
        return self
