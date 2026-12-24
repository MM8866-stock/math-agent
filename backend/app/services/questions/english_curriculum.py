"""按课标词头、别名与离线核验过的一层派生查询最低等级。"""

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
def _index() -> dict[str, tuple[CurriculumLevel, str | None]]:
    path = Path(__file__).resolve().parents[2] / "data/english/curriculum_levels.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    index = {word: (level, None) for word, level in data["levels"].items()}
    for word, evidence in data["derivations"].items():
        index[word] = (evidence["level"], evidence["root"])
    return index


def curriculum_entry(lemma: str) -> tuple[CurriculumLevel, str | None]:
    return _index().get(lemma.lower(), ("unlisted", None))


def curriculum_level(lemma: str) -> CurriculumLevel:
    return curriculum_entry(lemma)[0]


@cache
def excluded_lemmas(level: ExcludeLevel) -> tuple[str, ...]:
    if level == "none":
        return ()
    stages = {"primary": ("primary",), "junior": ("primary", "junior")}[level]
    return tuple(word for word, (stage, _) in _index().items() if stage in stages)
