"""仅限服务端的参考题覆盖候选，不作为 HTTP 响应模型。"""

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class CoverageCandidate:
    question_id: UUID
    question_type: str
    content_fingerprint: str | None
    strata: dict[str, tuple[str, ...]]
