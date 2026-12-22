"""正式题沪教版章节关联的边界契约。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

TextbookRole = Literal["primary", "supporting", "prerequisite"]
TextbookScope = Literal["primary", "supporting", "all"]
TextbookState = Literal["unlinked", "linked", "skipped"]
TextbookSource = Literal["manual", "ai"]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class LinkInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str = Field(min_length=1, max_length=80)
    scope_key: str = Field(default="whole", pattern=r"^(whole|[1-9][0-9]?(?:[.][1-9][0-9]?)?)$")
    role: TextbookRole
    evidence: ShortText


class LinkView(LinkInput):
    display_path: list[str]
    printed_page: int | None


class TextbookView(BaseModel):
    catalog_version: str
    revision: int
    state: TextbookState
    source: TextbookSource | None = None
    reason: str | None = None
    links: list[LinkView] = Field(default_factory=list)


class TextbookDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1, strict=True)
    catalog_version: str = Field(min_length=1, max_length=32)
    revision: int = Field(ge=0, strict=True)
    action: Literal["replace", "skip"]
    links: list[LinkInput] = Field(default_factory=list, max_length=60)
    reason: ShortText | None = None

    @model_validator(mode="after")
    def action_payload(self):
        if self.action == "skip" and (self.links or self.reason is None):
            raise ValueError("暂不关联时必须填写原因，不能提交章节")
        if self.action == "replace" and not self.links:
            raise ValueError("请至少提交一个章节")
        return self


class ModelLink(LinkInput):
    evidence_field: Literal["stem_text", "options_json", "answer_text", "solution_text"]


class TextbookModelResult(BaseModel):
    """Model output is data, not an authority to bypass review outside this feature."""

    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1, strict=True)
    catalog_version: str = Field(min_length=1, max_length=32)
    revision: int = Field(ge=0, strict=True)
    outcome: Literal["linked", "uncertain", "out_of_scope", "missing_image"]
    links: list[ModelLink] = Field(default_factory=list, max_length=60)
    reason: ShortText | None = None

    @model_validator(mode="after")
    def require_consistent_outcome(self):
        if self.outcome == "linked" and (not self.links or self.reason is not None):
            raise ValueError("有效关联必须附节点和引用")
        if self.outcome != "linked" and (self.links or self.reason is None):
            raise ValueError("不能归类时须说明原因，不能提交章节")
        return self
