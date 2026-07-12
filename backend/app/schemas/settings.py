"""系统设置接口的数据契约。"""

import math
from decimal import Decimal
from typing import Annotated

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    model_validator,
)


def _validate_ratio_input(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("boolean values are not valid review policy ratios")
    if isinstance(value, float):
        if not math.isfinite(value):
            return "non-finite-number"
        return Decimal(str(value))
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        raise ValueError("string values are not valid review policy ratios")
    return value


PolicyRatio = Annotated[
    Decimal,
    BeforeValidator(_validate_ratio_input),
    Field(
        ge=Decimal("0"),
        le=Decimal("1"),
        max_digits=5,
        decimal_places=4,
        strict=True,
    ),
    PlainSerializer(lambda value: float(value), return_type=float, when_used="json"),
]


class _StrictSettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ReviewPolicyValues(_StrictSettingsModel):
    auto_approve_enabled: bool
    auto_approve_min_confidence: PolicyRatio
    provisional_min_confidence: PolicyRatio
    random_sample_rate: PolicyRatio
    similar_candidate_threshold: PolicyRatio
    auto_duplicate_threshold: PolicyRatio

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
