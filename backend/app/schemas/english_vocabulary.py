"""英语真题检索响应。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.services.questions.english_curriculum import CurriculumLevel, CurriculumSource

WordPos = Literal["NOUN", "VERB", "ADJ", "ADV"]
Position = Literal["tested", "context"]
Sort = Literal["year", "paper"]
OverrideSource = Literal["default", "manual"]


class Suggestion(BaseModel):
    kind: Literal["word", "collocation"]
    key: str
    display: str
    pos: WordPos | None = None
    question_count: int
    exact: bool


class Source(BaseModel):
    paper_id: UUID
    paper_title: str
    exam_year: int | None
    exam_type: str | None
    region: str | None
    question_no: str | None
    source_order: int


class Hit(BaseModel):
    char_start: int
    char_end: int
    segment_role: str
    position: Position


class Example(BaseModel):
    question_id: UUID
    question_number: int
    english_question_kind: str | None
    reading_passage: str | None = None
    sentence_index: int
    text: str
    hits: list[Hit]
    sources: list[Source]


class Examples(BaseModel):
    paper_count: int
    question_count: int
    occurrence_count: int
    tested_count: int
    context_count: int
    years: list[int]
    items: list[Example]
    total: int
    page: int
    page_size: int


class RankingSummary(BaseModel):
    pending_question_count: int = 0
    ungraded_collocation_count: int = 0
    unclassified_question_count: int = 0
    excluded_count: int
    paper_count: int
    question_count: int
    analyzer_version: int
    versions: list[int]
    years: list[int]
    categories: dict[str, str]


class UnclassifiedQuestionItem(BaseModel):
    question_id: UUID
    question_number: int
    english_question_kind: str | None
    stem_preview: str
    sources: list[Source]


class UnclassifiedQuestions(BaseModel):
    items: list[UnclassifiedQuestionItem]
    total: int
    page: int
    page_size: int
    by_kind: dict[str, int]


class Frequency(BaseModel):
    paper_count: int
    question_count: int
    total_count: int
    tested_count: int


class WordFrequency(Frequency):
    curriculum_level: CurriculumLevel
    curriculum_source: CurriculumSource = "default"
    derived_from: str | None
    lemma: str
    pos: WordPos
    surface_forms: list[str]


class CollocationFrequency(Frequency):
    collocation_key: str
    category: str
    display: str
    gloss: str
    verdict: Literal["gaokao", "rare"] | None = None
    grade_source: Literal["model", "manual"] | None = None


class CollocationGradeView(BaseModel):
    collocation_key: str
    verdict: Literal["gaokao", "rare"] | None = None
    grade_source: Literal["model", "manual"] | None = None


class WordRanking(BaseModel):
    excluded_count: int
    items: list[WordFrequency]
    page: int
    page_size: int
    total: int


class CollocationRanking(BaseModel):
    items: list[CollocationFrequency]
    page: int
    page_size: int
    total: int


class FamilyFrequency(Frequency):
    headword: str
    members: list[str]
    derived_count: int
    curriculum_level: CurriculumLevel
    curriculum_source: OverrideSource = "default"
    # 仅当词头在当前排除档位下被剔除时给出存活主代表词。
    representative: str | None = None


class CurriculumOverrideView(BaseModel):
    lemma: str
    curriculum_level: CurriculumLevel
    curriculum_source: OverrideSource


class FamilyOverrideView(BaseModel):
    lemma: str
    headword: str
    family_source: OverrideSource


class FamilyRanking(BaseModel):
    items: list[FamilyFrequency]
    page: int
    page_size: int
    total: int
    excluded_count: int


class SpellingError(BaseModel):
    correct_form: str
    reason: str
    source: str


class FamilyMember(WordFrequency):
    evidence: list[str]
    family_source: OverrideSource = "default"
    excluded: bool = False
    misspelling: SpellingError | None = None


class FamilyDetail(Frequency):
    paper_total: int
    headword: str
    curriculum_level: CurriculumLevel
    curriculum_source: OverrideSource = "default"
    years: dict[int, int]
    members: list[FamilyMember]
    collocations: list[CollocationFrequency]
