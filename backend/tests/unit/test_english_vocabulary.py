"""英语分词与词形还原纯函数模块单元测试。"""

from __future__ import annotations

import pytest

from app.services.questions.english_vocabulary import (
    ANALYZER_VERSION,
    analyze_english_text,
    compute_vocabulary_text_hash,
    is_english_vocabulary_eligible,
)


def _by_key(rows: list[tuple[str, str, list[str], int]]) -> dict[tuple[str, str], tuple[list[str], int]]:
    return {(lemma, pos): (surfaces, count) for lemma, pos, surfaces, count in rows}


def _lemmas(rows: list[tuple[str, str, list[str], int]]) -> set[str]:
    return {lemma for lemma, _pos, _surfaces, _count in rows}


def test_analyzer_version_is_positive_int():
    assert isinstance(ANALYZER_VERSION, int) and ANALYZER_VERSION >= 1


@pytest.mark.parametrize(
    ("subject", "kind", "merged_into_id", "expected"),
    [
        ("english", "grammar_fill", None, True),
        ("english", "vocabulary_bank", None, True),
        ("english", "cloze", None, True),
        ("english", "reading_comprehension", None, True),
        ("english", "sentence_restoration", None, True),
        ("english", "summary_writing", None, True),
        ("english", "single_choice", None, True),
        ("english", "blank_filling", None, True),
        ("english", "other_subjective", None, True),
        ("english", None, None, True),
        ("english", "translation", None, False),
        ("english", "guided_writing", None, False),
        ("math", "single_choice", None, False),
        ("physics", None, None, False),
        ("english", "cloze", "11111111-1111-1111-1111-111111111111", False),
    ],
)
def test_eligibility_excludes_translation_guided_writing_non_english_and_merged(
    subject, kind, merged_into_id, expected
):
    assert (
        is_english_vocabulary_eligible(
            subject=subject,
            english_question_kind=kind,
            merged_into_id=merged_into_id,
        )
        is expected
    )


def test_lemmatizes_verbs_nouns_and_comparatives_superlatives():
    text = (
        "The children went home after they had written letters. "
        "They are studying hard to study in a bigger classroom and achieve the best results. "
        "She ran faster and performed best."
    )
    result = _by_key(analyze_english_text(text))

    assert result[("child", "NOUN")] == (["children"], 1)
    assert result[("go", "VERB")] == (["went"], 1)
    assert result[("write", "VERB")] == (["written"], 1)
    assert result[("study", "VERB")] == (["study", "studying"], 2)
    assert result[("big", "ADJ")] == (["bigger"], 1)
    assert result[("good", "ADJ")] == (["best"], 1)
    assert result[("fast", "ADV")] == (["faster"], 1)
    assert result[("well", "ADV")] == (["best"], 1)


def test_preserves_derivational_words_and_participial_adjectives():
    text = (
        "His decision brought great happiness. "
        "The interested students discussed a surprising discovery."
    )
    result = _by_key(analyze_english_text(text))

    assert ("decision", "NOUN") in result
    assert ("decide", "VERB") not in result
    assert ("happiness", "NOUN") in result
    assert ("happy", "ADJ") not in result
    assert result[("interested", "ADJ")] == (["interested"], 1)
    assert ("interest", "VERB") not in result
    assert result[("surprising", "ADJ")] == (["surprising"], 1)
    assert ("surprise", "VERB") not in result


def test_distinguishes_homographs_by_contextual_pos():
    text = "There is a tall building near the river where the workers are building a house."
    result = _by_key(analyze_english_text(text))

    assert result[("building", "NOUN")] == (["building"], 1)
    assert result[("build", "VERB")] == (["building"], 1)


def test_merges_multiple_inflections_and_collects_sorted_lowercase_surface_forms():
    text = "Write clearly! She writes daily, wrote yesterday, and has written while writing notes."
    result = _by_key(analyze_english_text(text))

    assert result[("write", "VERB")] == (
        ["write", "writes", "writing", "written", "wrote"],
        5,
    )


def test_filters_function_words_auxiliaries_numbers_punctuation_and_named_entities():
    text = (
        "In 2025, Sally Dalton and British researchers from London visited the United States, "
        "because she could not have finished 42% of the experiment without them, "
        "although doing careful measurements did help."
    )
    rows = analyze_english_text(text)
    lemmas = _lemmas(rows)
    result = _by_key(rows)

    # 冠词/限定词、介词、连词、代词、小品词、情态动词与助动词 AUX
    for excluded in (
        "in",
        "and",
        "from",
        "the",
        "because",
        "she",
        "could",
        "not",
        "have",
        "of",
        "without",
        "them",
        "although",
        "did",
    ):
        assert excluded not in lemmas

    # 人名、地名、国籍（PROPN 及 PERSON/GPE/LOC/FAC/NORP）与数字
    for entity_or_num in ("sally", "dalton", "british", "london", "united", "states", "2025", "42"):
        assert entity_or_num not in lemmas

    # 实义动词 do（doing measurements）及普通名词/形容词保留
    assert result[("do", "VERB")] == (["doing"], 1)
    assert ("researcher", "NOUN") in result
    assert ("finish", "VERB") in result
    assert ("experiment", "NOUN") in result
    assert ("careful", "ADJ") in result
    assert ("measurement", "NOUN") in result
    assert ("help", "VERB") in result


def test_strips_chinese_annotations_blanks_option_labels_and_markdown():
    stem = (
        "### Future Wildlife\n\n"
        "| A. banning | B. expanding | I. multiple | K. vary |\n"
        "| --- | --- | --- |\n\n"
        "She rescued a **hare**(野兔) and *arable* (可耕种的) land ___41___ "
        "to <u>attenuate</u> damage (para.5) (para 4).\n\n"
        "41.A. relieve  B. oppose  C. prevent  D. bother\n"
        "42. A. unlock B. skip C. interpret D. classify\n"
    )
    options_json = {
        "options": [
            {"label": "A", "text": "A. Independent evidence"},
            {"label": "B", "text": "Sustainable strategy"},
        ]
    }
    rows = analyze_english_text(stem, options_json=options_json)
    lemmas = _lemmas(rows)
    result = _by_key(rows)

    # 括号中文、题号、选项字母、段落标记、Markdown 与 HTML 标签均不计入
    for noise in ("野兔", "可耕种的", "41", "42", "a", "b", "c", "d", "i", "k", "u", "para", "41.a."):
        assert noise not in lemmas

    # 紧邻中文括号的单词、表格词框、行内选项与 options_json 中的单词均正确计入
    assert result[("hare", "NOUN")] == (["hare"], 1)
    assert ("arable", "ADJ") in result
    assert ("attenuate", "VERB") in result
    for expected_lemma in (
        "ban",
        "expand",
        "multiple",
        "vary",
        "relieve",
        "oppose",
        "prevent",
        "bother",
        "unlock",
        "skip",
        "interpret",
        "classify",
        "independent",
        "evidence",
        "sustainable",
        "strategy",
    ):
        assert expected_lemma in lemmas, f"Expected {expected_lemma!r} in {lemmas}"


def test_leading_directions_paragraph_is_excluded_but_body_directions_kept():
    stem = (
        "Directions: *Complete the following passage by using the words in the box. "
        "Each word can only be used once.*\n\n"
        "Travelers asked for clear directions at the tiny station."
    )
    rows = analyze_english_text(stem)
    lemmas = _lemmas(rows)
    result = _by_key(rows)

    for directions_only_word in ("complete", "following", "passage", "box"):
        assert directions_only_word not in lemmas

    assert result[("direction", "NOUN")] == (["directions"], 1)
    assert ("traveler", "NOUN") in result
    assert ("station", "NOUN") in result


def test_text_hash_ignores_directions_and_tracks_stem_or_option_changes():
    base_hash = compute_vocabulary_text_hash(
        "Directions: Read carefully.\n\nStudents read books.",
        {"options": [{"label": "A", "text": "Careful reading"}]},
    )
    different_directions_hash = compute_vocabulary_text_hash(
        "Directions: Another instruction header.\n\nStudents read books.",
        {"options": [{"label": "A", "text": "Careful reading"}]},
    )
    changed_option_hash = compute_vocabulary_text_hash(
        "Directions: Read carefully.\n\nStudents read books.",
        {"options": [{"label": "A", "text": "Rapid reading"}]},
    )

    assert base_hash == different_directions_hash
    assert base_hash != changed_option_hash


def test_explicit_lemma_overrides_fix_known_spacy_defects():
    text = (
        "A better method explored the farthest galaxy and furthest boundary. "
        "Foreign species, clean clothes, physics, electronics, and reliable data "
        "were installed while technicians were installing panels."
    )
    result = _by_key(analyze_english_text(text))

    assert result[("good", "ADJ")] == (["better"], 1)
    assert result[("far", "ADJ")] == (["farthest", "furthest"], 2)
    assert result[("species", "NOUN")] == (["species"], 1)
    assert result[("clothes", "NOUN")] == (["clothes"], 1)
    assert result[("physics", "NOUN")] == (["physics"], 1)
    assert result[("electronics", "NOUN")] == (["electronics"], 1)
    assert result[("data", "NOUN")] == (["data"], 1)
    assert result[("install", "VERB")] == (["installed", "installing"], 2)
