"""仅按小写词头和课标明列的别名查最低等级，不推断派生关系。"""

from functools import cache
import json
from pathlib import Path
from typing import Literal

CurriculumLevel = Literal[
    "primary", "junior", "senior_required", "senior_elective", "unlisted"
]
ExcludeLevel = Literal["none", "primary", "junior"]
LEVEL_LABELS = {
    "primary": "小学",
    "junior": "初中",
    "senior_required": "高中必修",
    "senior_elective": "高中选修",
    "unlisted": "未收录",
}


@cache
def _levels() -> dict[str, CurriculumLevel]:
    path = Path(__file__).resolve().parents[2] / "data/english/curriculum_levels.json"
    return json.loads(path.read_text(encoding="utf-8"))["levels"]


def curriculum_level(lemma: str) -> CurriculumLevel:
    return _levels().get(lemma.lower(), "unlisted")


@cache
def excluded_lemmas(level: ExcludeLevel) -> tuple[str, ...]:
    if level == "none":
        return ()
    stages = {"primary": ("primary",), "junior": ("primary", "junior")}[level]
    return tuple(word for word, stage in _levels().items() if stage in stages)
