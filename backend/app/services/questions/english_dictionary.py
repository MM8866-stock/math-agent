"""排行展示及导出，仅使用独立的中文释义文件。"""

import csv
from decimal import Decimal, ROUND_HALF_UP
from functools import cache
import gzip
import io
import json
from pathlib import Path

from app.schemas.english_vocabulary import CollocationFrequency, WordFrequency

from app.services.questions.english_curriculum import LEVEL_LABELS

CATEGORIES = {
    "verb_prep": "动词+介词",
    "adj_prep": "形容词+介词",
    "verb_nonfinite": "动词+非谓语",
    "noun_prep": "名词+介词",
    "phrasal_verb": "短语动词",
    "verb_noun": "动词+名词",
    "verb_adj": "动词+形容词",
    "linking": "逻辑连接",
    "prep_phrase": "介词短语",
    "quantity_time": "数量/时间",
    "comparison": "比较结构",
    "other": "其他",
}
_POS = {"NOUN": "名词", "VERB": "动词", "ADJ": "形容词", "ADV": "副词"}


@cache
def _glosses() -> dict[str, str]:
    data_dir = Path(__file__).resolve().parents[2] / "data/english"
    with gzip.open(data_dir / "collocations_v1.json.glosses.gz", "rt", encoding="utf-8") as fh:
        glosses = json.load(fh)
    curated_path = data_dir / "curated_noun_phrases.json"
    if curated_path.is_file():
        for entry in json.loads(curated_path.read_text(encoding="utf-8")):
            glosses[entry["key"]] = entry["gloss"]
    return glosses


def collocation_gloss(key: str) -> str:
    return _glosses().get(key, "")


def collocation_rows(items: list[dict]) -> list[CollocationFrequency]:
    glosses = _glosses()
    return [
        CollocationFrequency(**row, gloss=glosses.get(row["collocation_key"], ""))
        for row in items
    ]


def _safe_cell(value: str) -> str:
    # 词形或释义可能来自外部资料，避免电子表格将文本作为公式执行。
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def coverage(count, total):
    if total is None:
        return []
    if not total:
        return ["—"]
    # 与页面 Number.toFixed(1) 对同一个浮点数的中点取舍一致。
    percent = Decimal.from_float(count * 100 / total).quantize(
        Decimal("0.1"), rounding=ROUND_HALF_UP
    )
    return [f"{percent}%"]


def _level_label(row) -> str:
    label = LEVEL_LABELS[row.curriculum_level]
    return label + "（随词族）" if row.curriculum_source == "inherited" else label


def ranking_csv(
    items: list[WordFrequency] | list[CollocationFrequency],
    words: bool,
    paper_total: int | None = None,
) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    labels = (
        ["原形", "词性", "课标等级", "常见原文写法"]
        if words
        else ["展示写法", "类别", "中文释义"]
    )
    writer.writerow(
        [
            *labels,
            "出现卷数",
            *(["覆盖率"] if paper_total is not None else []),
            "题数",
            "总次数",
            "考查次数",
        ]
    )
    for row in items:
        if isinstance(row, WordFrequency):
            cells = [
                row.lemma,
                _POS[row.pos],
                _level_label(row)
                + (f"（派生自 {row.derived_from}）" if row.derived_from else ""),
                ", ".join(row.surface_forms[:5]),
            ]
        else:
            cells = [row.display, CATEGORIES[row.category], row.gloss]
        writer.writerow(
            [
                *map(_safe_cell, cells),
                row.paper_count,
                *coverage(row.paper_count, paper_total),
                row.question_count,
                row.total_count,
                row.tested_count,
            ]
        )
    return stream.getvalue().encode("utf-8-sig")


def family_csv(items, *, members: bool, paper_total: int) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    labels = (
        ["原形", "词性", "派生自", "依据", "课标等级", "原文写法", "计入统计", "原卷错拼订正"]
        if members
        else ["词头", "派生词数", "课标等级", "词族成员"]
    )
    writer.writerow(
        [
            *labels,
            "出现卷数",
            *(["覆盖率"] if paper_total is not None else []),
            "题数",
            "总次数",
            "考查次数",
        ]
    )
    for row in items:
        cells = (
            [
                row.lemma,
                _POS[row.pos],
                row.derived_from or "",
                ", ".join(row.evidence),
                _level_label(row),
                ", ".join(row.surface_forms),
                "否" if row.excluded else "是",
                row.misspelling.correct_form if row.misspelling else "",
            ]
            if members
            else [
                f"{row.representative}（{row.headword} 族）"
                if row.representative
                else row.headword,
                str(row.derived_count),
                LEVEL_LABELS[row.curriculum_level],
                ", ".join(row.members),
            ]
        )
        writer.writerow(
            [
                *map(_safe_cell, cells),
                row.paper_count,
                *coverage(row.paper_count, paper_total),
                row.question_count,
                row.total_count,
                row.tested_count,
            ]
        )
    return stream.getvalue().encode("utf-8-sig")
