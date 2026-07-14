"""共享题库 API 请求模型。"""

from app.schemas.candidates import CandidatePatch
from app.schemas.papers import PaperPatch
from app.schemas.question import QuestionPatch

__all__ = ["CandidatePatch", "PaperPatch", "QuestionPatch"]
