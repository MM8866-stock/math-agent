"""系统设置接口的数据契约。"""

import math
from typing import Annotated

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    FiniteFloat,
    model_validator,
)


def _replace_non_finite_input(value):
    if isinstance(value, float) and not math.isfinite(value):
        return "non-finite-number"
    return value


PolicyRatio = Annotated[FiniteFloat, BeforeValidator(_replace_non_finite_input)]


class _StrictSettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ReviewPolicyValues(_StrictSettingsModel):
    auto_approve_enabled: bool
    auto_approve_min_confidence: PolicyRatio = Field(ge=0, le=1)
    provisional_min_confidence: PolicyRatio = Field(ge=0, le=1)
    random_sample_rate: PolicyRatio = Field(ge=0, le=1)
    similar_candidate_threshold: PolicyRatio = Field(ge=0, le=1)
    auto_duplicate_threshold: PolicyRatio = Field(ge=0, le=1)

    @model_validator(mode="after")
    def validate_threshold_order(self):
        if self.auto_approve_min_confidence <= self.provisional_min_confidence:
            raise ValueError(
                "auto_approve_min_confidence must exceed provisional_min_confidence"
            )
        if self.auto_duplicate_threshold <= self.similar_candidate_threshold:
            raise ValueError(
                "auto_duplicate_threshold must exceed similar_candidate_threshold"
            )
        return self


class ReviewPolicyUpdate(ReviewPolicyValues):
    version: int = Field(ge=1, strict=True)


class ReviewPolicyRestore(_StrictSettingsModel):
    version: int = Field(ge=1, strict=True)


class ReviewPolicyResponse(ReviewPolicyValues):
    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
        from_attributes=True,
    )

    version: int
