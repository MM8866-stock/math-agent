"""英语固定搭配与非谓语句型识别、句法分类及回归边界单元测试。"""

from __future__ import annotations

import pytest

from app.services.questions.english_collocations import (
    COLLOCATION_CATEGORIES,
    COLLOCATION_STOPLIST,
)
from app.services.questions.english_vocabulary import (
    analyze_english_question_content,
)


def _analyze(text: str, *, kind: str = "summary_writing"):
    res = analyze_english_question_content(text, english_question_kind=kind)
    sent_map = {s.sentence_index: s for s in res.sentences}
    for col in res.collocation_occurrences:
        sent = sent_map[col.sentence_index]
        assert sent.text[col.char_start : col.char_end] == col.matched_text
        assert col.category in COLLOCATION_CATEGORIES
    return res


def test_separable_phrasal_verb_picked_it_up_matches_pick_up_and_keeps_word_token():
    res = _analyze("She picked it up quietly.")
    by_display = {c.display: c for c in res.collocation_occurrences}

    assert "pick up" in by_display
    assert by_display["pick up"].collocation_key == "pick up"
    assert by_display["pick up"].category == "phrasal_verb"
    assert by_display["pick up"].matched_text == "picked it up"

    # 搭配内的实词动词照常在单词逐次出现表中记录一次
    word_lemmas = [(w.lemma, w.pos, w.surface) for w in res.word_occurrences]
    assert ("pick", "VERB", "picked") in word_lemmas


def test_passive_agent_by_does_not_match_drop_by():
    res = _analyze("The baby hare had been chased and dropped by the dog.")
    displays = {c.display for c in res.collocation_occurrences}
    keys = {c.collocation_key for c in res.collocation_occurrences}

    assert "drop by" not in displays
    assert "drop by" not in keys


def test_adverb_intervening_between_verb_and_preposition_matches_listen_to():
    res = _analyze("Schleicher listened carefully to the debate.")
    by_display = {c.display: c for c in res.collocation_occurrences}

    assert "listen to" in by_display
    assert by_display["listen to"].category == "verb_prep"
    assert by_display["listen to"].matched_text == "listened carefully to"


def test_prevent_sth_from_doing_and_find_oneself_doing_match_verb_nonfinite():
    res = _analyze(
        "The mice receive a diet that prevents the virus from fluorescing. "
        "He found himself raising his hand."
    )
    by_display = {c.display: c for c in res.collocation_occurrences}

    assert "prevent sth from doing" in by_display
    assert by_display["prevent sth from doing"].category == "verb_nonfinite"
    assert (
        by_display["prevent sth from doing"].matched_text
        == "prevents the virus from fluorescing"
    )

    assert "find oneself doing" in by_display
    assert by_display["find oneself doing"].category == "verb_nonfinite"
    assert (
        by_display["find oneself doing"].matched_text
        == "found himself raising"
    )
    assert "raise one's hand" in by_display
    assert by_display["raise one's hand"].category == "verb_noun"


def test_display_uses_dictionary_original_wording_instead_of_lemma_concatenation():
    res = _analyze(
        "According to the report, products based on natural ingredients come to terms with demand."
    )
    displays = {c.display for c in res.collocation_occurrences}

    assert "according to" in displays
    assert "accord to" not in displays
    assert "based on" in displays
    assert "base on" not in displays
    assert "come to terms with" in displays
    assert "come to term with" not in displays


def test_want_to_does_not_double_count_with_want_to_do_while_prepositional_tend_to_kept():
    res = _analyze(
        "Students want to explore science. Volunteers tend to the animal's immediate needs."
    )
    sent0_collocs = [
        c for c in res.collocation_occurrences if c.sentence_index == 0
    ]
    sent1_collocs = [
        c for c in res.collocation_occurrences if c.sentence_index == 1
    ]

    assert [c.display for c in sent0_collocs] == ["want to do"]
    assert "tend to" in {c.display for c in sent1_collocs}


def test_explicit_stoplist_has_documented_reasons_and_never_matches():
    for must_stop in ("be well", "make it", "the more", "and other"):
        assert must_stop in COLLOCATION_STOPLIST
        assert len(COLLOCATION_STOPLIST[must_stop]) >= 10

    res = _analyze(
        "The patient was well again, and other doctors tried to make it clear, "
        "the more data they reviewed and then discussed the same plan."
    )
    hit_keys_and_displays = {
        c.collocation_key for c in res.collocation_occurrences
    } | {c.display for c in res.collocation_occurrences}

    for stopped in COLLOCATION_STOPLIST:
        assert stopped not in hit_keys_and_displays


def test_purpose_adverbials_not_misclassified_as_v_sb_to_do_while_true_object_control_kept():
    res = _analyze(
        "Officials spend lottery money to revive the park and use projected images to illustrate ideas. "
        "Shade structures take two days to build. "
        "Teachers encourage students to explore nature and help children understand ecology."
    )
    displays = {c.display for c in res.collocation_occurrences}

    assert "spend sb to do" not in displays
    assert "use sb to do" not in displays
    assert "take sb to do" not in displays
    assert "encourage sb to do" in displays
    assert "help sb do" in displays


@pytest.mark.parametrize(
    ("sentence", "expected_display", "expected_category"),
    [
        ("They make up a large group.", "make up", "phrasal_verb"),
        ("Researchers focus on marine life.", "focus on", "verb_prep"),
        ("Kids start learning early.", "start doing", "verb_nonfinite"),
        (
            "Citizens are aware of environmental risks.",
            "be aware of",
            "adj_prep",
        ),
        (
            "Brain changes are associated with memory.",
            "be associated with",
            "adj_prep",
        ),
        (
            "Leaders make a decision together.",
            "make a decision",
            "verb_noun",
        ),
        (
            "Microbes play a role in preservation.",
            "play a role in",
            "verb_noun",
        ),
        (
            "As a result, harvests improved; in contrast, waste fell rather than rose.",
            "as a result",
            "linking",
        ),
        (
            "In contrast, costs dropped.",
            "in contrast",
            "linking",
        ),
        (
            "Book tickets in advance in terms of schedule.",
            "in advance",
            "prep_phrase",
        ),
        (
            "Evaluate progress in terms of quality.",
            "in terms of",
            "prep_phrase",
        ),
        (
            "Results remained more or less stable.",
            "more or less",
            "other",
        ),
    ],
)
def test_deterministic_categories(
    sentence: str,
    expected_display: str,
    expected_category: str,
):
    res = _analyze(sentence)
    by_display = {c.display: c for c in res.collocation_occurrences}
    assert expected_display in by_display, (
        f"{expected_display!r} not in {list(by_display)}"
    )
    assert by_display[expected_display].category == expected_category


@pytest.mark.parametrize(("sentence", "display", "category"), [
    ("Part of the team left.", "part of", "quantity_time"),
    ("Most of them stayed.", "most of", "quantity_time"),
    ("Much of it disappeared.", "much of", "quantity_time"),
    ("A lot of people left.", "a lot of", "quantity_time"),
    ("Thousands of people left.", "thousands of", "quantity_time"),
    ("They left years ago.", "years ago", "quantity_time"),
    ("They left last year.", "last year", "quantity_time"),
    ("The number of visitors rose a little.", "the number of", "quantity_time"),
    ("The number of visitors rose a little.", "a little", "quantity_time"),
    ("More than ten left.", "more than", "comparison"),
    ("Less than half left.", "less than", "comparison"),
    ("They are more likely to pass.", "more likely", "comparison"),
    ("They were involved in it.", "be involved in", "adj_prep"),
    ("They depend on you.", "depending on", "verb_prep"),
    ("Depending on the weather, we may leave.", "depending on", "prep_phrase"),
    ("According to him, we win.", "according to", "prep_phrase"),
    ("Products based on science sell.", "based on", "prep_phrase"),
    ("We watch TV.", "watch tv", "verb_noun"),
])
def test_context_category(sentence, display, category):
    assert (display, category) in {(c.display, c.category) for c in _analyze(sentence).collocation_occurrences}


def test_passives_and_nominal_modifiers():
    hits = _analyze(
        "Students were given books. He was called Tom. This tool is used in schools. "
        "Tools used in schools are cheap. They live in a developed country. "
        "The watch TV campaign ended."
    ).collocation_occurrences
    assert not {"be give", "be call", "use in"} & {c.collocation_key for c in hits}
    assert not {"develop country", "watch tv"} & {c.collocation_key for c in hits if c.category == "verb_noun"}


@pytest.mark.parametrize(("sentence", "key", "category"), [
    ("A growing number of young people read a lot.", "number of", "quantity_time"),
    ("They read a lot.", "a lot", "quantity_time"),
    ("Too much noise can be harmful.", "too much", "quantity_time"),
    ("They talk too much.", "too much", "quantity_time"),
    ("She has so many books.", "so many", "quantity_time"),
    ("These days we study every night.", "these day", "quantity_time"),
    ("One day he left.", "one day", "quantity_time"),
    ("The demand for oil was surprising.", "demand for", "noun_prep"),
    ("Her interest in books grew.", "interest in", "noun_prep"),
    ("They require a specific kind of darkness.", "kind of", "noun_prep"),
    ("Make sure you get enough sleep.", "make sure", "verb_adj"),
    ("Everything went wrong.", "go wrong", "verb_adj"),
    ("They feel good.", "feel good", "verb_adj"),
    ("She is very good at maths.", "be good at", "adj_prep"),
    ("They tend to be quiet.", "tend to", "verb_nonfinite"),
    ("She needs to be patient.", "need to", "verb_nonfinite"),
    ("This is the team that I rely on.", "rely on", "verb_prep"),
    ("She listens to and depends on us.", "depend on", "verb_prep"),
    ("Children are turning to books.", "turn to", "verb_prep"),
    ("She is used to cold weather.", "be use to", "adj_prep"),
])
def test_syntax_based_categories(sentence, key, category):
    hits = _analyze(sentence).collocation_occurrences
    assert (key, category) in {(hit.collocation_key, hit.category) for hit in hits}


@pytest.mark.parametrize(("sentence", "excluded"), [
    ("They received a text message from a developed country.", {"text message", "develop country"}),
    ("Students were given books. He is giving a talk.", {"be give"}),
    ("They are used to make predictions.", {"be use to"}),
    ("Children are turning to books.", {"be turn"}),
    ("They require a specific kind of darkness.", {"require sth of"}),
    ("He took two months to finish.", {"take sth to"}),
    ("We spent time in the library.", {"time in"}),
    ("They decided not to go. She will not go.", {"to go", "not go"}),
    ("They go and see. You can get your own copy.", {"go and", "get one's"}),
    ("We know what makes people happy.", {"know what"}),
])
def test_false_fragments_are_removed_before_ranking(sentence, excluded):
    hits = _analyze(sentence).collocation_occurrences
    assert not {hit.collocation_key for hit in hits} & excluded


def test_slot_governors_and_measurement_units():
    hits = _analyze(
        "With these facts in mind, we left. Twenty per cent of people agree. "
        "They share information with us. They accuse the boy of cheating. "
        "They saw a stone statue of a horse. Things are changing."
    ).collocation_occurrences
    categories = {hit.collocation_key: hit.category for hit in hits}
    assert categories["with sth in mind"] == "prep_phrase"
    assert categories["per cent"] == "quantity_time"
    assert categories["share sth with"] == "verb_prep"
    assert "accuse sb of" in categories
    assert "see sth of" not in categories
    assert "thing be" not in categories


def test_used_to_be_going_to_and_wh_to_infinitive_patterns():
    hits = _analyze(
        "I used to sit by the river. "
        "They didn't use to live here. "
        "Clever techniques used by theme parks to make visits memorable. "
        "Lost fur that birds use to build nests. "
        "They are going to build a bridge. "
        "We know what to do and she knows how to solve it. "
        "She decided whether to leave early. "
        "He told us what to bring."
    ).collocation_occurrences
    by_key = {(hit.collocation_key, hit.category) for hit in hits}
    assert ("used to do", "verb_nonfinite") in by_key
    assert ("use to do", "verb_nonfinite") not in by_key
    assert ("be going to do", "verb_nonfinite") in by_key
    assert ("know what to do", "verb_nonfinite") in by_key
    assert ("know how to do", "verb_nonfinite") in by_key
    assert ("decide whether to do", "verb_nonfinite") in by_key
    assert ("tell sb what to do", "verb_nonfinite") in by_key
    # 确认 "I used to sit" 与 "didn't use to live" 都命中 used to do，而缩略被动与定语从句未误抓
    used_matches = {hit.matched_text.lower() for hit in hits if hit.collocation_key == "used to do"}
    assert "used to sit" in used_matches
    assert "use to live" in used_matches
    assert not any("used by theme parks" in m or "use to build" in m for m in used_matches)


def test_passive_control_prevent_and_copula_infinitive_patterns():
    hits = _analyze(
        "We are generally expected to apologize. "
        "Businesses are legally required to close on holidays. "
        "Children are encouraged to explore nature. "
        "Visitors are not allowed to take photos. "
        "He was forced to leave the city. "
        "The traveler is supposed to be here. "
        "Public trust is not supposed to be easily broken. "
        "Art is meant to be a shared experience. "
        "The plan is expected to be completed soon. "
        "Being asked to evaluate the plan, he paused. "
        "To be allowed to slow down is a gift. "
        "When asked to draw a map, they hesitated. "
        "If prevented from entering, call support. "
        "Students forbidden from using phones complained. "
        "She was taught how to hunt tigers. "
        "No one likes being told what to do. "
        "You are taught when to say please. "
        "The winners are prohibited from selling the prize. "
        "People are prevented from participating in decisions. "
        "Garbage must be stopped from getting into the sea. "
        "Children should be kept from playing near the river. "
        "There used to be a river here. "
        "It is going to be sunny tomorrow."
    ).collocation_occurrences
    by_key = {(hit.collocation_key, hit.category) for hit in hits}
    for expected in (
        "be expected to do",
        "be required to do",
        "be encouraged to do",
        "be allowed to do",
        "be forced to do",
        "be supposed to do",
        "be meant to do",
        "be asked to do",
        "be prevented from doing",
        "be forbidden from doing",
        "be taught how to do",
        "be told what to do",
        "be taught when to do",
        "be prohibited from doing",
        "be stopped from doing",
        "be kept from doing",
        "used to do",
        "be going to do",
    ):
        assert (expected, "verb_nonfinite") in by_key, f"missing {expected!r} in {sorted(by_key)}"
    keys = {hit.collocation_key for hit in hits}
    assert "not suppose to" not in keys
    assert "be go to" not in keys
    assert "use to be" not in keys


def test_passive_negative_guards_exclude_active_perfect_and_purpose_infinitives():
    hits = _analyze(
        "He had asked to leave early. "
        "Having asked to leave, she walked out. "
        "They are used to make predictions. "
        "The money was spent to build a school. "
        "Students were given books to read."
    ).collocation_occurrences
    keys = {hit.collocation_key for hit in hits}
    assert "ask to do" in keys
    assert "be asked to do" not in keys
    assert "be used to do" not in keys
    assert "be spent to do" not in keys
    assert "be given to do" not in keys


def test_curated_noun_phrases_respect_syntax_surface_guards_and_exclusions():
    hits = _analyze(
        "Social media affects mental health and climate change drives global warming. "
        "Artificial intelligence and higher education reshape daily life. "
        "In the long run, high education differs from a social medium. "
        "They sent a text message from a developed country, where many people read a new study. "
        "Climate, change your attitude."
    ).collocation_occurrences
    keys = {hit.collocation_key for hit in hits}
    for expected in (
        "social media",
        "mental health",
        "climate change",
        "global warming",
        "artificial intelligence",
        "higher education",
        "daily life",
        "in the long run",
    ):
        assert expected in keys, f"missing {expected!r} in {sorted(keys)}"
    # 标点分隔、表层守卫与既有反例均不得误判
    for excluded in ("text message", "developed country", "many people", "new study"):
        assert excluded not in keys
    assert [h for h in hits if h.collocation_key == "climate change"] == [
        next(h for h in hits if h.collocation_key == "climate change")
    ]
    assert len([h for h in hits if h.collocation_key == "social media"]) == 1
    assert len([h for h in hits if h.collocation_key == "higher education"]) == 1
    assert "long run" not in keys
