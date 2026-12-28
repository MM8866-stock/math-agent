"""英语题面角色划分、中文注释提取、句子切分与逐次实词还原单元测试。"""

from __future__ import annotations

from collections import defaultdict
import re

import pytest

from app.services.questions.english_vocabulary import (
    ANALYZER_VERSION,
    EnglishQuestionAnalysis,
    analyze_english_question_content,
    analyze_english_text,
    compute_vocabulary_text_hash,
    is_english_vocabulary_eligible,
)

_CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _by_key(
    rows: list[tuple[str, str, list[str], int]],
) -> dict[tuple[str, str], tuple[list[str], int]]:
    return {(lemma, pos): (surfaces, count) for lemma, pos, surfaces, count in rows}


def _lemmas(rows: list[tuple[str, str, list[str], int]]) -> set[str]:
    return {lemma for lemma, _pos, _surfaces, _count in rows}


def _assert_offsets_exact(analysis: EnglishQuestionAnalysis) -> None:
    sent_map = {s.sentence_index: s for s in analysis.sentences}
    assert list(sent_map) == list(range(len(analysis.sentences)))
    for sent in analysis.sentences:
        assert sent.text == sent.text.strip()
        assert not _CJK_RE.search(sent.text), f"残留中文字符: {sent.text!r}"
    for occ in analysis.word_occurrences:
        sent = sent_map[occ.sentence_index]
        sliced = sent.text[occ.char_start : occ.char_end]
        assert sliced.lower() == occ.surface, (
            f"偏移切片不一致: {sliced!r} != {occ.surface!r} in {sent.text!r}"
        )


def test_analyzer_version_bumped_for_occurrence_level():
    assert isinstance(ANALYZER_VERSION, int) and ANALYZER_VERSION >= 2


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
    analysis = analyze_english_question_content(
        text, english_question_kind="summary_writing"
    )
    _assert_offsets_exact(analysis)
    assert len(analysis.sentences) == 3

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

    for entity_or_num in (
        "sally",
        "dalton",
        "british",
        "london",
        "united",
        "states",
        "2025",
        "42",
    ):
        assert entity_or_num not in lemmas

    assert result[("do", "VERB")] == (["doing"], 1)
    assert ("researcher", "NOUN") in result
    assert ("finish", "VERB") in result
    assert ("experiment", "NOUN") in result
    assert ("careful", "ADJ") in result
    assert ("measurement", "NOUN") in result
    assert ("help", "VERB") in result


def test_glossed_words_identified_before_cleaning_and_offsets_reconstruct_surface():
    stem = (
        "She rescued a **hare**(野兔) on *arable* (可耕种的) land, "
        "refused to “scrounge” (讨要) food, and blocked <u>ultraviolet</u> (UV) (紫外线的) rays."
    )
    analysis = analyze_english_question_content(
        stem, english_question_kind="summary_writing"
    )
    _assert_offsets_exact(analysis)

    by_surface = {occ.surface: occ for occ in analysis.word_occurrences}
    assert by_surface["hare"].glossed is True
    assert by_surface["hare"].gloss_text == "野兔"
    assert by_surface["arable"].glossed is True
    assert by_surface["arable"].gloss_text == "可耕种的"
    assert by_surface["scrounge"].glossed is True
    assert by_surface["scrounge"].gloss_text == "讨要"
    assert by_surface["ultraviolet"].glossed is True
    assert by_surface["ultraviolet"].gloss_text == "紫外线的"

    for plain in ("rescued", "land", "refused", "food", "blocked", "rays"):
        assert by_surface[plain].glossed is False
        assert by_surface[plain].gloss_text is None


def test_segment_roles_for_reading_and_cloze_reuse_parse_english_group_and_fallback_unclassified():
    valid_reading = (
        "Directions: Read the passage and choose the best answer.\n\n"
        "(A)\n"
        " Healthy reefs protect fragile coastlines from severe storms.\n\n"
        "56. What do healthy reefs protect?\n"
        "A. Fragile coastlines.\n"
        "B. Mountain valleys.\n"
        "C. Desert highways.\n"
        "D. Frozen glaciers.\n"
    )
    reading_res = analyze_english_question_content(
        valid_reading, english_question_kind="reading_comprehension"
    )
    _assert_offsets_exact(reading_res)
    by_role: dict[str, set[str]] = defaultdict(set)
    for occ in reading_res.word_occurrences:
        by_role[occ.segment_role].add(occ.lemma)

    assert {"healthy", "reef", "severe", "storm"} <= by_role["passage"]
    assert "protect" in by_role["item_stem"]
    assert {"mountain", "valley", "highway", "glacier"} <= by_role["option"]
    assert "unclassified" not in by_role

    # 简答式阅读（无 A-D 选项），parse_english_group 返回 None -> 显式标为 unclassified，不做启发式猜测
    non_abcd_reading = (
        "Coral reefs protect fragile coastlines.\n\n"
        "81. Why are coral reefs vital to coastal villages?\n"
    )
    fallback_reading = analyze_english_question_content(
        non_abcd_reading, english_question_kind="reading_comprehension"
    )
    _assert_offsets_exact(fallback_reading)
    assert fallback_reading.word_occurrences
    assert {s.segment_role for s in fallback_reading.sentences} == {"unclassified"}
    assert {o.segment_role for o in fallback_reading.word_occurrences} == {
        "unclassified"
    }

    # 完形填空：题号与正文中 ___41___ 严格对齐时分为 passage + option；不对齐返回 None 时标为 unclassified
    valid_cloze = (
        "Volunteers ___41___ coastal wetlands.\n\n"
        "41.A. restore  B. ignore  C. abandon  D. destroy\n"
    )
    cloze_res = analyze_english_question_content(
        valid_cloze, english_question_kind="cloze"
    )
    _assert_offsets_exact(cloze_res)
    cloze_roles = defaultdict(set)
    for occ in cloze_res.word_occurrences:
        cloze_roles[occ.segment_role].add(occ.lemma)
    assert {"volunteer", "coastal", "wetland"} <= cloze_roles["passage"]
    assert {"restore", "ignore", "abandon", "destroy"} <= cloze_roles["option"]

    broken_cloze = (
        "Volunteers ___99___ coastal wetlands.\n\n"
        "41.A. restore  B. ignore  C. abandon  D. destroy\n"
    )
    broken_cloze_res = analyze_english_question_content(
        broken_cloze, english_question_kind="cloze"
    )
    _assert_offsets_exact(broken_cloze_res)
    assert {o.segment_role for o in broken_cloze_res.word_occurrences} == {
        "unclassified"
    }


def test_segment_roles_for_vocabulary_bank_and_counterexample_fallback():
    valid_vb = (
        "Directions: Complete the passage using the words in the box.\n\n"
        "| | | | | |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| A. abundant | B. preserve | C. decline | D. fragile | E. flexible |\n"
        "| F. gradually | G. expanding | H. launched | I. observe | J. sustainable |\n\n"
        "Scientists ___31___ wildlife across distant forests."
    )
    vb_res = analyze_english_question_content(
        valid_vb, english_question_kind="vocabulary_bank"
    )
    _assert_offsets_exact(vb_res)
    vb_roles = defaultdict(set)
    for occ in vb_res.word_occurrences:
        vb_roles[occ.segment_role].add(occ.lemma)

    assert {
        "abundant",
        "preserve",
        "decline",
        "fragile",
        "flexible",
        "gradually",
        "expand",
        "launch",
        "observe",
        "sustainable",
    } <= vb_roles["word_bank"]
    assert {"scientist", "wildlife", "distant", "forest"} <= vb_roles["passage"]

    # 反例：OCR 将 I. 误识为 L.，破坏 A..J 连续标签不变量 -> 整题显式标为 unclassified
    corrupted_vb = valid_vb.replace("I. observe", "L. observe")
    corrupted_res = analyze_english_question_content(
        corrupted_vb, english_question_kind="vocabulary_bank"
    )
    _assert_offsets_exact(corrupted_res)
    assert {o.segment_role for o in corrupted_res.word_occurrences} == {
        "unclassified"
    }


def test_segment_roles_for_grammar_fill_given_word_and_inline_parenthetical_counterexample():
    gf_stem = (
        "Directions: Fill in the blanks to make the passage coherent.\n\n"
        "The injured hare ___2___ (lie) on its stomach while solar wind (wind from the sun) "
        "___3___ (not affect) its quiet shelter."
    )
    gf_res = analyze_english_question_content(
        gf_stem, english_question_kind="grammar_fill"
    )
    _assert_offsets_exact(gf_res)

    assert {s.segment_role for s in gf_res.sentences} == {"passage"}
    given = [o for o in gf_res.word_occurrences if o.segment_role == "given_word"]
    passage_words = [
        o for o in gf_res.word_occurrences if o.segment_role == "passage"
    ]
    assert {o.lemma for o in given} == {"lie", "affect"}
    # 非空格后的普通括号同位语解释 "(wind from the sun)" 保持为 passage，不误标为 given_word
    assert {"hare", "stomach", "solar", "wind", "sun", "quiet", "shelter"} <= {
        o.lemma for o in passage_words
    }


def test_segment_roles_for_sentence_restoration_single_choice_and_unclassified_kinds():
    sr_bottom = (
        "Directions: Read the passage and choose four sentences.\n\n"
        "Urban gardens transform empty rooftops. ___67___ Residents harvest fresh vegetables.\n\n"
        "A. Community members share watering duties.\n"
        "B. Heavy traffic blocks downtown tunnels.\n"
        "C. Rooftop soil retains rainwater effectively.\n"
        "D. Local schools organize botany workshops.\n"
    )
    sr_res = analyze_english_question_content(
        sr_bottom, english_question_kind="sentence_restoration"
    )
    _assert_offsets_exact(sr_res)
    sr_roles = defaultdict(set)
    for occ in sr_res.word_occurrences:
        sr_roles[occ.segment_role].add(occ.lemma)
    assert {"urban", "garden", "rooftop", "vegetable"} <= sr_roles["passage"]
    assert {"watering", "tunnel", "rainwater", "botany"} <= sr_roles["option"]

    # 单选题：stem 为 item_stem，options_json 为 option
    sc_res = analyze_english_question_content(
        "Bill suggested ______ a meeting during the vacation.",
        options_json={
            "options": [
                {"label": "A", "text": "holding"},
                {"label": "B", "text": "postponed"},
            ]
        },
        english_question_kind="single_choice",
    )
    _assert_offsets_exact(sc_res)
    sc_roles = defaultdict(set)
    for occ in sc_res.word_occurrences:
        sc_roles[occ.segment_role].add(occ.lemma)
    assert {"suggest", "meeting", "vacation"} <= sc_roles["item_stem"]
    assert {"hold", "postpone"} <= sc_roles["option"]

    # other_subjective 或未指定题型：显式标为 unclassified
    other_res = analyze_english_question_content(
        "Health supplements increased rapidly.",
        english_question_kind="other_subjective",
    )
    assert {o.segment_role for o in other_res.word_occurrences} == {"unclassified"}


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


def test_text_hash_ignores_directions_and_tracks_stem_option_gloss_or_kind_changes():
    base_hash = compute_vocabulary_text_hash(
        "Directions: Read carefully.\n\nStudents rescued a hare(兔子).",
        {"options": [{"label": "A", "text": "Careful reading"}]},
        english_question_kind="single_choice",
    )
    different_directions_hash = compute_vocabulary_text_hash(
        "Directions: Another instruction header.\n\nStudents rescued a hare(兔子).",
        {"options": [{"label": "A", "text": "Careful reading"}]},
        english_question_kind="single_choice",
    )
    changed_gloss_hash = compute_vocabulary_text_hash(
        "Directions: Read carefully.\n\nStudents rescued a hare(野兔).",
        {"options": [{"label": "A", "text": "Careful reading"}]},
        english_question_kind="single_choice",
    )
    changed_kind_hash = compute_vocabulary_text_hash(
        "Directions: Read carefully.\n\nStudents rescued a hare(兔子).",
        {"options": [{"label": "A", "text": "Careful reading"}]},
        english_question_kind="summary_writing",
    )

    assert base_hash == different_directions_hash
    assert base_hash != changed_gloss_hash
    assert base_hash != changed_kind_hash


def test_isolated_lexical_items_recover_from_propn_and_ner_without_leaking_proper_names():
    # 1. 选词填空全小写单 token 词框（spaCy 无上下文时将 essential/climatic/unmet/finer/habitat/wasteful 误标为 PROPN）
    vb_stem = (
        "| A. essential | B. climatic | C. unmet | D. finer | E. habitat |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| F. wasteful | G. global | H.diet | I. widen | J. theirs |\n\n"
        "Professor van der Waals studied coastal ecosystems."
    ).replace("H.diet", "H. diet")
    vb_res = analyze_english_question_content(
        vb_stem, english_question_kind="vocabulary_bank"
    )
    _assert_offsets_exact(vb_res)
    vb_by_lemma_pos = {
        (o.lemma, o.pos): o.surface
        for o in vb_res.word_occurrences
        if o.segment_role == "word_bank"
    }
    assert vb_by_lemma_pos[("essential", "ADJ")] == "essential"
    assert vb_by_lemma_pos[("climatic", "ADJ")] == "climatic"
    assert vb_by_lemma_pos[("unmet", "ADJ")] == "unmet"
    assert vb_by_lemma_pos[("fine", "ADJ")] == "finer"
    assert vb_by_lemma_pos[("habitat", "NOUN")] == "habitat"
    assert vb_by_lemma_pos[("wasteful", "ADJ")] == "wasteful"
    assert vb_by_lemma_pos[("global", "ADJ")] == "global"
    assert vb_by_lemma_pos[("diet", "NOUN")] == "diet"
    assert vb_by_lemma_pos[("widen", "VERB")] == "widen"
    # 反例：封闭类代词 theirs 与多词句中外文姓氏小品词 van / der 绝不混入
    all_lemmas = {o.lemma for o in vb_res.word_occurrences}
    for excluded in ("theirs", "van", "der", "waals"):
        assert excluded not in all_lemmas

    # 2. 语法填空括号内全小写提示词 (equip) / (mount) 恢复为 VERB
    gf_res = analyze_english_question_content(
        "The machine ___1___ (equip) with sensors while portraits ___2___ (mount) on walls.",
        english_question_kind="grammar_fill",
    )
    _assert_offsets_exact(gf_res)
    gw = {(o.lemma, o.pos) for o in gf_res.word_occurrences if o.segment_role == "given_word"}
    assert gw == {("equip", "VERB"), ("mount", "VERB")}

    # 3. 孤立选项：全小写 NER 误报词 + 首字母大写普通实词选项恢复；真实人名/地名/语种/外来品牌/全大写缩写继续排除
    sc_res = analyze_english_question_content(
        "Which word best describes the author's attitude?",
        options_json={
            "options": [
                {"label": "A", "text": "Imaginary"},
                {"label": "B", "text": "Regretful"},
                {"label": "C", "text": "Popularizing"},
                {"label": "D", "text": "Misinformation"},
                {"label": "E", "text": "outperformed"},
                {"label": "F", "text": "democratic"},
                {"label": "G", "text": "Bob"},
                {"label": "H", "text": "London"},
                {"label": "I", "text": "French"},
                {"label": "J", "text": "Zimride"},
                {"label": "K", "text": "Prainha"},
                {"label": "L", "text": "Machico"},
                {"label": "M", "text": "UK"},
            ]
        },
        english_question_kind="single_choice",
    )
    _assert_offsets_exact(sc_res)
    opt_items = {
        (o.lemma, o.pos)
        for o in sc_res.word_occurrences
        if o.segment_role == "option"
    }
    assert {
        ("imaginary", "ADJ"),
        ("regretful", "ADJ"),
        ("popularize", "VERB"),
        ("misinformation", "NOUN"),
        ("outperform", "VERB"),
        ("democratic", "ADJ"),
    } <= opt_items
    opt_lemmas = {lemma for lemma, _pos in opt_items}
    for proper_or_acronym in (
        "bob",
        "london",
        "french",
        "zimride",
        "prainha",
        "machico",
        "uk",
    ):
        assert proper_or_acronym not in opt_lemmas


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


@pytest.mark.parametrize(("sentence", "surface", "phrase"), [
    ("According to him, we win.", "according", "according to"),
    ("According to the passage, which of the following is TRUE?", "according", "according to"),
    ("Based on his work, we made a plan.", "based", "based on"),
    ("Depending on the weather, we may go.", "depending", "depending on"),
    ("Given the weather, we stayed home.", "given", None),
    ("Considering his age, he did well.", "considering", None),
    ("Following the meeting, they left.", "following", None),
    ("They invited ten people, including me.", "including", None),
])
def test_prepositional_participle_only_removed_from_words(sentence, surface, phrase):
    result = analyze_english_question_content(sentence)
    assert surface not in {w.surface for w in result.word_occurrences}
    if phrase:
        assert phrase in {c.display for c in result.collocation_occurrences}
    _assert_offsets_exact(result)


@pytest.mark.parametrize(("sentence", "lemma"), [
    ("The results accorded with our predictions.", "accord"),
    ("She is including more examples.", "include"),
    ("The team is depending on you.", "depend"),
    ("She is waiting and depending on him.", "depend"),
    ("He was given a book.", "give"),
    ("Walking to school, I saw a dog.", "walk"),
    ("Going on vacation every week?", "go"),
    ("Stand-up comedy, originating in the United States, has gained global appeal, including in China.", "originate"),
    ("I am considering his offer.", "consider"),
    ("They are following my instructions.", "follow"),
])
def test_true_verbs_with_objects_auxiliaries_or_pp_are_counted(sentence, lemma):
    result = analyze_english_question_content(sentence)
    assert (lemma, "VERB") in {(w.lemma, w.pos) for w in result.word_occurrences}


def test_markdown_images_are_not_counted_as_words():
    path = "/api/v1/question-candidates/16d252e1-60aa-49c8-aaea-59e5092ae2a1/figures/04a4ca40-d63f-4ee5-aba4-a640739ae3a2"
    stem = f"62. Which picture?\nA. ![]({path})\nB. ![](q0018-f0003)\nC. ![seal photo](<{path}>)"
    words = {lemma for lemma, *_ in analyze_english_text(stem, english_question_kind="reading_comprehension")}
    assert words == {"picture"}


@pytest.mark.parametrize(
    ("pos", "tag", "surface", "raw", "expected"),
    [
        ("VERB", "VBZ", "satisfies", "satisfie", "satisfy"),
        ("NOUN", "NNS", "intensifies", "intensifie", "intensify"),
        ("VERB", "VBD", "reburied", "reburie", "rebury"),
        ("VERB", "VBN", "misidentified", "misidentifie", "misidentify"),
        ("NOUN", "NNS", "dictionaries", "dictionarie", "dictionary"),
        ("NOUN", "NNS", "cookies", "cookie", "cookie"),
        ("VERB", "VBD", "died", "die", "die"),
        ("NOUN", "NNS", "movies", "movie", "movie"),
        ("NOUN", "NN", "healthier", "healthier", "healthy"),
        ("VERB", "VB", "healthier", "healthier", "healthy"),
        ("ADJ", "JJR", "healthier", "healthier", "healthy"),
        ("ADJ", "JJS", "healthiest", "healthiest", "healthy"),
        ("NOUN", "NN", "number", "number", "number"),
        ("NOUN", "NN", "teacher", "teacher", "teacher"),
    ],
)
def test_dictionary_inflections(pos, tag, surface, raw, expected):
    from app.services.questions.english_vocabulary import _resolve_token_lemma

    assert _resolve_token_lemma(pos, tag, surface, raw) == expected


def test_audited_lemma_fixes_and_hyphen_words_are_stable():
    for wrong, expected in (("storytelle", "storytelling"), ("multitaske", "multitask"), ("diabete", "diabetes")):
        rows = _by_key(analyze_english_text(wrong))
        assert any(lemma == expected for lemma, _ in rows)
        assert not any(lemma == wrong for lemma, _ in rows)
    rows = _by_key(analyze_english_text("A co-worker has self-esteem."))
    lemmas = {lemma for lemma, _ in rows}
    assert {"co-worker", "self-esteem"} <= lemmas
    assert not {"co", "self"} & lemmas
    analysis = analyze_english_question_content("A co-worker is well-known.")
    _assert_offsets_exact(analysis)
    assert any(x.surface == "co-worker" for x in analysis.word_occurrences)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("They were singing loudly.", {"sing"}),
        ("The team loves storytelling and zorbing.", {"storytelling", "zorbing"}),
        ("My co-workers met the passers-by.", {"co-worker", "passer-by"}),
        ("A well-known guide wrote it.", {"well-known"}),
    ],
)
def test_lemmas_are_real_words(text, expected):
    lemmas = {lemma for lemma, _ in _by_key(analyze_english_text(text))}
    assert expected <= lemmas
    assert not {"singe", "storytelle", "zorbe", "well-know"} & lemmas


def test_attributive_hyphen_compounds_keep_their_form():
    lemmas = {
        lemma
        for lemma, _ in _by_key(
            analyze_english_text("Students get hands-on experience in custom-made kitchens.")
        )
    }
    assert {"hands-on", "custom-made", "kitchen"} <= lemmas


def test_spaced_dash_does_not_join_words():
    lemmas = {
        lemma
        for lemma, _ in _by_key(analyze_english_text("She loves music -singing is fun."))
    }
    assert {"music", "fun"} <= lemmas
    assert not any("-" in lemma for lemma in lemmas)


def test_hyphen_tokenization_is_independent_of_previous_texts():
    first = analyze_english_question_content("A co-worker is well-known.")
    analyze_english_question_content("A self-esteem survey and a non-profit group.")
    second = analyze_english_question_content("A co-worker is well-known.")
    assert [(x.surface, x.lemma, x.char_start, x.char_end) for x in first.word_occurrences] == [
        (x.surface, x.lemma, x.char_start, x.char_end) for x in second.word_occurrences
    ]


def test_sentence_restoration_html_table_preserves_dotted_abbreviations_and_top_prefix():
    top_html = (
        "Directions: <i>Read the following passage. Fill in each blank with a proper sentence.</i>\n\n"
        "<table><tr><td>A．A study revealed frequent A.I. tool usage hurts critical thinking.</td></tr>"
        "<tr><td>B．Modern classrooms experiment with new schedules.</td></tr>"
        "<tr><td>C．Teachers balance feedback and autonomy.</td></tr>"
        "<tr><td>D．Students need clear reading habits.</td></tr></table>\n\n"
        "Technology reshapes learning quickly. ___41___ Thoughtful design remains essential."
    )
    res_top = analyze_english_question_content(top_html, english_question_kind="sentence_restoration")
    _assert_offsets_exact(res_top)
    roles_top = defaultdict(set)
    for occ in res_top.word_occurrences:
        roles_top[occ.segment_role].add(occ.lemma)
    assert {"usage", "critical", "classroom", "autonomy", "habit"} <= roles_top["option"]
    assert {"technology", "reshape", "essential"} <= roles_top["passage"]
    assert "unclassified" not in roles_top

    bottom_html = (
        "Urban parks cool dense neighborhoods. ___67___ Visitors gather every evening.\n\n"
        "<table><tr><td>A. Shaded trees reduce summer heat.</td></tr>"
        "<tr><td>B. Quiet benches support reading.</td></tr>"
        "<tr><td>C. Safe paths encourage walking.</td></tr>"
        "<tr><td>D. Local gardens attract birds.</td></tr></table>"
    )
    res_bottom = analyze_english_question_content(bottom_html, english_question_kind="sentence_restoration")
    _assert_offsets_exact(res_bottom)
    assert {"option", "passage"} == {s.segment_role for s in res_bottom.sentences}


def test_vocabulary_bank_supports_html_cards_small_boxes_punctuation_and_rejects_unlabeled():
    html_vb = (
        "<i>Directions:</i><i>Complete the following sentences by using the words in the box.</i>\n\n"
        "<table><tr><td>A. make a difference F. campaign</td><td>B. circumstance C. guarantee G. blame</td>"
        "<td>D. fragile E. launch H. resolve</td></tr></table>\n\n"
        "Volunteers ___1___ remote communities carefully."
    )
    res_html = analyze_english_question_content(html_vb, english_question_kind="vocabulary_bank")
    _assert_offsets_exact(res_html)
    html_roles = defaultdict(set)
    for occ in res_html.word_occurrences:
        html_roles[occ.segment_role].add(occ.lemma)
    assert {"difference", "campaign", "circumstance", "guarantee", "blame", "fragile", "launch", "resolve"} <= html_roles["word_bank"]
    assert "unclassified" not in html_roles

    shanghai_vb = (
        "Direction: Complete the following passages by using the words in the boxes.\n"
        "Note that there is one word more than you need.\n\n"
        "A.ease B.self-conscious C.navigate D.composition AB.irrationality "
        "AC.barely AD.regular BC.master BD.initially CD.passion ABC.identity\n\n"
        "Travelers ___21___ unfamiliar cities with patience."
    )
    res_card = analyze_english_question_content(shanghai_vb, english_question_kind="vocabulary_bank")
    _assert_offsets_exact(res_card)
    card_roles = defaultdict(set)
    for occ in res_card.word_occurrences:
        card_roles[occ.segment_role].add(occ.lemma)
    assert {"ease", "navigate", "composition", "irrationality", "passion", "identity"} <= card_roles["word_bank"]
    assert "unclassified" not in card_roles

    small_and_wrapped_vb = (
        "选词填空\n\n"
        "A. awareness；B. details；C. familiar；D.\ncontributors；E. sight；F. viewpoint\n\n"
        "Writers record ___31___ across journeys."
    )
    res_small = analyze_english_question_content(small_and_wrapped_vb, english_question_kind="vocabulary_bank")
    _assert_offsets_exact(res_small)
    small_roles = defaultdict(set)
    for occ in res_small.word_occurrences:
        small_roles[occ.segment_role].add(occ.lemma)
    assert {"awareness", "detail", "familiar", "contributor", "sight", "viewpoint"} <= small_roles["word_bank"]
    assert "unclassified" not in small_roles

    # 反例：无编号自由词表仍然显式回退为 unclassified
    unlabeled_vb = (
        "Directions: Fill in the blanks with the words below.\n\n"
        "advance effort eventually positive energy\n\n"
        "She practiced daily and achieved ___1___ growth."
    )
    res_unlabeled = analyze_english_question_content(unlabeled_vb, english_question_kind="vocabulary_bank")
    _assert_offsets_exact(res_unlabeled)
    assert {o.segment_role for o in res_unlabeled.word_occurrences} == {"unclassified"}


def test_directions_stripping_keeps_following_body_without_blank_line():
    stem = (
        "Directions: Fill in the blanks to make the passage coherent.\n"
        "There are many reasons why cats feel curious inside quiet apartments."
    )
    res = analyze_english_question_content(stem, english_question_kind="summary_writing")
    _assert_offsets_exact(res)
    lemmas = {o.lemma for o in res.word_occurrences}
    assert {"reason", "cat", "curious", "apartment"} <= lemmas
    assert "coherent" not in lemmas


def test_shanghai_five_choice_card_and_two_row_markdown_word_bank():
    card5_vb = (
        "*Directions: Complete the following passages by using the words in the box.*\n"
        "Do note that there is one word more than you need.\n\n"
        "A. moral  B. fortunes  C. drastically  D. extinct  E. emerged  "
        "AB. approach  AC. claims  AD. cautiously  AE. ingredients  BC. managed  BD. object\n\n"
        "Researchers studied ___21___ habitats closely."
    )
    res_card5 = analyze_english_question_content(card5_vb, english_question_kind="vocabulary_bank")
    _assert_offsets_exact(res_card5)
    roles5 = defaultdict(set)
    for occ in res_card5.word_occurrences:
        roles5[occ.segment_role].add(occ.lemma)
    assert {"moral", "fortune", "extinct", "emerge", "ingredient", "manage"} <= roles5["word_bank"]
    assert "unclassified" not in roles5

    two_row_md = (
        "Directions: Complete the following passage by using the words in the box.\n\n"
        "| A | B | C | D | E |\n"
        "|---|---|---|---|---|\n"
        "| objected | choices | inequality | combination | paid |\n"
        "| F | G | H | I | J |\n"
        "| respond | personality | fade | reduce | inherited |\n"
        "| K | | | | |\n"
        "| environmental | | | | |\n\n"
        "What makes us happy in modern society?"
    )
    res_md = analyze_english_question_content(two_row_md, english_question_kind="vocabulary_bank")
    _assert_offsets_exact(res_md)
    md_roles = defaultdict(set)
    for occ in res_md.word_occurrences:
        md_roles[occ.segment_role].add(occ.lemma)
    assert {"object", "choice", "inequality", "combination", "respond", "personality", "fade", "reduce", "inherit", "environmental"} <= md_roles["word_bank"]
    assert "unclassified" not in md_roles

    # 反例：OCR 把 I 错识为 L，仍然显式保留 unclassified
    bad_ocr = (
        "Directions: Complete the passage.\n\n"
        "A. restore  B. recall  C. process  D. previous  E. necessary\n"
        "F. locate  G. instead  H. fascinate  L. elsewhere  J. compose\n\n"
        "Infants recognize faces early."
    )
    res_bad = analyze_english_question_content(bad_ocr, english_question_kind="vocabulary_bank")
    assert {o.segment_role for o in res_bad.word_occurrences} == {"unclassified"}

