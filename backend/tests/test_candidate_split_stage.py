"""模型切题阶段的候选题、证据门禁与确定性规范化契约测试。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy import func, select

from app.config import settings
import app.services.imports.stages.split as split_stage
from app.models import (
    AuditEvent,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    ProcessingArtifact,
    QuestionCandidate,
)
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.imports.stages.split import (
    _interval_analysis,
    _interval_reasons,
    _mineru_reasons,
    run_split,
)
from app.services.questions.fingerprint import question_fingerprint
from app.services.questions.normalization import extract_formulas, extract_options, normalize_question, normalize_stem
from app.services.zjw.paper_rule_splitter import StableSplitChunk
from tests import conftest
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


@pytest.fixture
def sync_session_factory(committed_case):
    """覆盖本模块 DB 用例的同步会话工厂，确保已提交行每例结束后清理且纯单测零触库。"""
    return conftest._get_sync_session_factory()


@pytest.fixture(autouse=True)
def isolated_split_model(monkeypatch):
    """只替换外部模型边界；未显式配置结果的测试不允许意外调用模型。"""
    def frozen_model(_db, snapshot, *, purpose, images):
        assert purpose == "question_split" and images is False
        assert snapshot == {"test_frozen_model": "split-v1"}
        return SimpleNamespace(timeout_seconds=1)
    monkeypatch.setattr("app.services.imports.recognition.load_frozen_model", frozen_model)

    def unexpected_model_call(*_args, **_kwargs):
        pytest.fail("测试必须显式提供模型分块结果，禁止真实模型调用")

    monkeypatch.setattr(split_stage, "split_markdown_with_model", unexpected_model_call)


def _set_model_chunks(monkeypatch, chunks):
    """返回固定分块样例，不执行规则切题，也不替换真实门禁和发布逻辑。"""
    model_chunks = [replace(chunk, metadata={**chunk.metadata, "source": "llm"}) for chunk in chunks]

    def split(_markdown, _model, *, content_list, before_call):
        before_call()
        return model_chunks

    monkeypatch.setattr(split_stage, "split_markdown_with_model", split)


def _set_model_boundaries(monkeypatch, markdown, boundaries):
    """将测试显式指定的题目起点变为模型返回的半开区间。"""
    starts = [markdown.index(anchor) for _number, anchor in boundaries]
    ends = [*starts[1:], len(markdown)]
    _set_model_chunks(monkeypatch, [
        StableSplitChunk(number, markdown[start:end], {"start": start, "end": end})
        for (number, _anchor), start, end in zip(boundaries, starts, ends, strict=True)
    ])


def test_split_assigns_continuous_source_order_and_preserves_raw_numbers(
    sync_session_factory, tmp_path, monkeypatch
):
    """校验切分按顺序编号 source_order，并保留原始题号与页码区间。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    markdown = "1. 第一题\n\nA. 甲\nB. 乙\n\n1. 第二题\n\n$y=2$\n\n无题号题干"
    _set_model_boundaries(monkeypatch, markdown, [("1", "1. 第一题"), ("1", "1. 第二题"), (None, "无题号题干")])
    content_list = [
        {"page_idx": 0, "type": "text", "text": "1. 第一题", "id": "b1"},
        {"page_idx": 0, "type": "text", "text": "1. 第二题", "id": "b2"},
        {"page_idx": 1, "type": "text", "text": "无题号题干", "id": "b3"},
    ]
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT, markdown, content_list)

        candidates = run_split(session, job_id)

        assert [item.source_order for item in candidates] == [1, 2, 3]
        assert [item.question_no for item in candidates] == ["1", "1", None]
        assert candidates[0].markdown_span == {"start": 0, "end": markdown.index("1. 第二题")}
        assert candidates[0].block_ids == ["b1"]
        assert candidates[2].page_range == [2]
        assert all(item.split_evidence["content_markdown"] for item in candidates)


def test_split_uses_the_mineru_artifact_version_frozen_on_the_job(
    sync_session_factory, tmp_path, monkeypatch
):
    """校验切分使用任务上冻结的 MinerU 产物版本，而非最新版本。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    markdown = "1. 第一题"
    _set_model_boundaries(monkeypatch, markdown, [("1", "1.")])
    content_list = [{"page_idx": 0, "type": "text", "text": markdown, "id": "b1"}]
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT, markdown, content_list)
        job = session.get(ImportJob, job_id, with_for_update=True)
        job.stage_states = {
            "mineru": {
                "status": "succeeded",
                "artifact_version": "resplit-v1",
                "quality": {"covered_pages": [1], "pdf_pages": 1},
            }
        }
        for artifact in session.scalars(
            select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job_id)
        ):
            artifact.artifact_version = (
                "resplit-v1:raw" if artifact.artifact_type == "mineru_raw_json" else "resplit-v1"
            )
        session.commit()

        candidates = run_split(session, job_id)

        assert [candidate.question_no for candidate in candidates] == ["1"]


def test_fingerprint_excludes_nonsemantic_metadata():
    """校验与语义无关的元数据变化不影响题目指纹。"""
    baseline = _fingerprint_input()
    changed = {
        **baseline,
        "answer": "B",
        "solution": "另一种解析",
        "source": "乙卷",
        "paper": "乙卷",
        "difficulty": "hard",
        "topics": ["函数"],
    }

    assert question_fingerprint(baseline) == question_fingerprint(changed)


def test_fingerprint_normalizes_type_aliases_and_option_labels():
    """校验题型别名与选项标签归一化后指纹一致。"""
    baseline = {
        "question_type": "choice",
        "stem": "1. 求 $ x + 1 $ 的值",
        "options": {"A": "甲", "B": "乙"},
        "formulas": ["x+1"],
    }
    equivalent = {
        "question_type": "单选题",
        "stem": "１．求 $x+1$ 的值",
        "options": ["Ａ． 甲", "Ｂ、乙"],
        "formulas": [" x + 1 "],
    }

    assert question_fingerprint(baseline) == question_fingerprint(equivalent)


def test_inline_options_exclude_trailing_answer_and_solution_from_fingerprint():
    """校验行内选项解析会剔除尾部答案与解析，指纹不受其影响。"""
    baseline = (
        "1. 下列结论正确的是（ ）\n"
        "A. 甲 B. 乙 C. 丙 D. 丁\n\n"
        "## 答案\nB\n\n"
        "## 解析\n由定义可知选 B。"
    )
    changed = baseline.replace("\nB\n\n", "\nC\n\n").replace("由定义可知选 B。", "另一种解析。")

    assert extract_options(baseline) == ("甲", "乙", "丙", "丁")
    assert normalize_stem(baseline) == "下列结论正确的是( )"
    assert question_fingerprint({"stem": baseline, "options": extract_options(baseline)}) == question_fingerprint(
        {"stem": changed, "options": extract_options(changed)}
    )


@pytest.mark.parametrize(
    ("baseline_tail", "changed_tail"),
    [
        ("答案：A\n解析：第一种过程", "答案：B\n解析：另一种过程"),
        ("** 答案 ： A **\n\n** 解析 ： 第一种过程 **", "** 答案 ： B **\n\n** 解析 ： 另一种过程 **"),
        ("__ 答案 ： A __\n\n__ 解析 ： 第一种过程 __", "__ 答案 ： B __\n\n__ 解析 ： 另一种过程 __"),
        ("**\t答案 ： A **\n\n**\t解析 ： 第一种过程 **", "**\t答案 ： B **\n\n**\t解析 ： 另一种过程 **"),
        ("答案：$$x=1$$\n解析：代入", "答案：$$x=2$$\n解析：换元"),
    ],
)
def test_inline_answer_heading_variants_do_not_change_fingerprint(baseline_tail, changed_tail):
    """校验"答案/解析"标题写法差异不改变归一化题干与指纹。"""
    prefix = "1. 下列结论正确的是（ ）\nA. 甲 B. 乙 C. 丙 D. 丁\n\n"
    baseline = prefix + baseline_tail
    changed = prefix + changed_tail

    assert extract_options(baseline) == ("甲", "乙", "丙", "丁")
    assert normalize_stem(baseline) == "下列结论正确的是( )"
    assert question_fingerprint({"stem": baseline, "options": extract_options(baseline)}) == question_fingerprint(
        {"stem": changed, "options": extract_options(changed)}
    )


@pytest.mark.parametrize(
    ("baseline_tail", "changed_tail"),
    [
        ("答案：A 解析：第一种过程", "答案：B 解析：另一种过程"),
        ("参考答案 : A 解答 : 第一种过程", "参考答案 : B 解答 : 另一种过程"),
        ("解析：第一种过程", "解析：另一种过程"),
        ("解答 : 第一种过程", "解答 : 另一种过程"),
        ("** 答案 ： A ** ** 解析 ： 第一种过程 **", "** 答案 ： B ** ** 解析 ： 另一种过程 **"),
        ("__ 答案 ： A __ __ 解析 ： 第一种过程 __", "__ 答案 ： B __ __ 解析 ： 另一种过程 __"),
        ("**\t答案 ： A ** **\t解析 ： 第一种过程 **", "**\t答案 ： B ** **\t解析 ： 另一种过程 **"),
        ("**参考答案**: A **解答**: 第一种过程", "**参考答案**: B **解答**: 另一种过程"),
    ],
)
def test_same_line_answer_labels_do_not_change_normalized_content_or_fingerprint(baseline_tail, changed_tail):
    """校验同一行内的答案标签不被当作题干内容或选项。"""
    prefix = "1. 下列结论正确的是（ ） A. 甲 B. 乙 "
    baseline = prefix + baseline_tail
    changed = prefix + changed_tail

    assert normalize_stem(baseline) == normalize_stem(changed) == "下列结论正确的是( )"
    assert extract_options(baseline) == extract_options(changed) == ("甲", "乙")
    assert question_fingerprint({"stem": baseline, "options": extract_options(baseline)}) == question_fingerprint(
        {"stem": changed, "options": extract_options(changed)}
    )


@pytest.mark.parametrize("option_text", ["答案需要验证", "** 答案需要验证 **", "__\t答案需要验证 __"])
def test_same_line_answer_words_in_ordinary_sentences_are_not_section_boundaries(option_text):
    content = f"1. 选择关于答案与解析方法的正确说法 A. {option_text} B. 解析几何方法有效"

    assert normalize_stem(content) == "选择关于答案与解析方法的正确说法"
    assert extract_options(content) == (option_text.replace("\t", " "), "解析几何方法有效")


def test_answer_section_changes_do_not_affect_any_normalized_fingerprint_input():
    """校验答案与解析内容变化不影响任何归一化指纹输入。"""
    baseline = "1. 求 $x+1$ 的值。\n答案：$x=2$\n解析：证明结果成立。"
    changed = "1. 求 $x+1$ 的值。\n答案：$x=3$\n解析：直接计算即可。"

    baseline_normalized = normalize_question(
        {"stem": baseline, "options": extract_options(baseline), "formulas": extract_formulas(baseline)}
    )
    changed_normalized = normalize_question(
        {"stem": changed, "options": extract_options(changed), "formulas": extract_formulas(changed)}
    )

    assert baseline_normalized == changed_normalized
    assert baseline_normalized.question_type.value == "unknown"
    assert baseline_normalized.stem == "求 $x+1$ 的值。"
    assert baseline_normalized.options == ()
    assert baseline_normalized.formulas == ("x+1",)
    assert question_fingerprint(
        {"stem": baseline, "options": extract_options(baseline), "formulas": extract_formulas(baseline)}
    ) == question_fingerprint(
        {"stem": changed, "options": extract_options(changed), "formulas": extract_formulas(changed)}
    )


def test_question_body_formula_and_type_changes_still_affect_normalization_and_fingerprint():
    """校验题干公式或题型变化仍会改变归一化结果与指纹。"""
    baseline = "1. 求 $x+1$ 的值。\n答案：$x=2$"
    changed_formula = "1. 求 $x+2$ 的值。\n答案：$x=2$"
    changed_type = "1. 证明 $x+1>0$。\n答案：成立"

    baseline_normalized = normalize_question({"stem": baseline})
    formula_normalized = normalize_question({"stem": changed_formula})
    type_normalized = normalize_question({"stem": changed_type})

    assert baseline_normalized.formulas != formula_normalized.formulas
    assert baseline_normalized.question_type != type_normalized.question_type
    assert question_fingerprint({"stem": baseline}) != question_fingerprint({"stem": changed_formula})
    assert question_fingerprint({"stem": baseline}) != question_fingerprint({"stem": changed_type})


def test_build_candidates_uses_question_body_but_preserves_full_markdown():
    """校验候选用题干正文计算指纹，同时保留完整 markdown 证据。"""
    content = "1. 求 $x+1$ 的值。\n答案：$x=2$\n解析：证明结果成立。"
    chunk = StableSplitChunk("1", content, {"start": 0, "end": len(content)})
    attempt = SimpleNamespace(job_id=uuid.uuid4(), image_artifacts={}, mineru_quality={})

    [candidate] = split_stage._build_candidates(attempt, content, [], [chunk])

    assert candidate.split_evidence["content_markdown"] == content
    assert candidate.question_type.value == "unknown"
    assert candidate.stem_text == "求 $x+1$ 的值。"
    assert candidate.options_json is None
    assert candidate.formulas == ["x+1"]
    assert candidate.content_fingerprint == question_fingerprint({"stem": "1. 求 $x+1$ 的值。"})


def test_incomplete_mineru_evidence_uses_real_quality_field_names():
    """校验 MinerU 证据不完整时用真实质量字段名报告原因。"""
    reasons = _mineru_reasons(
        {"covered_pages": [1], "pdf_pages": 2},
        page_range=[1],
        block_ids=["b1"],
    )

    assert reasons == {"mineru_evidence_incomplete"}


@pytest.mark.parametrize(
    "changed",
    [
        {"question_type": "subjective"},
        {"stem": "求 $x+2$ 的值"},
        {"options": ["B. 2", "A. 1"]},
        {"formulas": ["x+2"]},
    ],
)
def test_fingerprint_changes_for_semantic_content(changed):
    """校验语义字段变化会改变题目指纹。"""
    baseline = _fingerprint_input()

    assert question_fingerprint(baseline) != question_fingerprint({**baseline, **changed})


def test_split_persists_separate_quality_metrics_and_all_hard_gate_reasons(
    sync_session_factory, tmp_path, monkeypatch
):
    """校验切分落库独立的完整性指标与全部硬门禁原因。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    markdown = "1. 残缺选择题\n\nA. 甲\n\n见上图 ![](images/missing.png)\n\n2."
    _set_model_boundaries(monkeypatch, markdown, [("1", "1."), ("2", "2.")])
    content_list = [{"page_idx": 0, "type": "text", "text": "1. 残缺选择题", "id": "b1"}]
    with sync_session_factory() as session:
        job_id = _create_ready_job(
            session,
            settings.STORAGE_ROOT,
            markdown,
            content_list,
            mineru_quality={"covered_pages": [1], "pdf_pages": 2},
        )

        candidates = run_split(session, job_id)

        reasons = {reason for item in candidates for reason in item.split_evidence["hard_gate_reasons"]}
        assert {"truncation", "broken_options", "dangling_references", "mineru_evidence_incomplete"} <= reasons
        assert all(item.mineru_metrics is not None for item in candidates)
        assert all(item.splitting_metrics is not None for item in candidates)
        assert all(item.completeness_metrics is not None for item in candidates)
        assert all(item.hard_gate_failed for item in candidates)


def test_split_flattens_nested_content_list_into_page_and_block_evidence(
    sync_session_factory, tmp_path, monkeypatch
):
    """校验嵌套 content 列表被摊平为逐题的页码与块 ID 证据。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    markdown = "1. 第一题\n\n2. 第二题"
    _set_model_boundaries(monkeypatch, markdown, [("1", "1."), ("2", "2.")])
    content_list = [
        [{"type": "text", "text": "1. 第一题", "id": "p1-b1"}],
        [{"type": "text", "text": "2. 第二题", "id": "p2-b1"}],
    ]
    with sync_session_factory() as session:
        job_id = _create_ready_job(
            session,
            settings.STORAGE_ROOT,
            markdown,
            content_list,
            mineru_quality={"covered_pages": [1, 2], "pdf_pages": 2},
        )

        candidates = run_split(session, job_id)

        assert [item.page_range for item in candidates] == [[1], [2]]
        assert [item.block_ids for item in candidates] == [["p1-b1"], ["p2-b1"]]


def test_split_persists_resolved_image_evidence_without_dangling_gate(
    sync_session_factory, tmp_path, monkeypatch
):
    """校验已解析的图片引用会落库且不再触发悬空引用门禁。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    markdown = "1. 如图求值\n\n![](images/p1.png)"
    _set_model_boundaries(monkeypatch, markdown, [("1", "1.")])
    content_list = [{"page_idx": 0, "type": "text", "text": "1. 如图求值", "id": "b1"}]
    with sync_session_factory() as session:
        job_id = _create_ready_job(
            session,
            settings.STORAGE_ROOT,
            markdown,
            content_list,
            mineru_quality={
                "covered_pages": [1],
                "pdf_pages": 1,
                "image_count": 1,
            },
        )
        image_artifact = _add_artifact(
            session,
            settings.STORAGE_ROOT,
            job_id,
            "mineru_image",
            b"png",
            ".png",
            version="mineru-v1:image",
            artifact_metadata={"relative_path": "images/p1.png"},
        )
        session.commit()

        candidate = run_split(session, job_id)[0]

        assert candidate.figures == [
            {"path": "images/p1.png", "artifact_id": str(image_artifact.id)}
        ]
        assert "dangling_references" not in candidate.split_evidence["hard_gate_reasons"]


def test_interval_hard_gates_cover_overlap_and_gap():
    """校验区间硬门禁能识别重叠与遗漏。"""
    chunks = [
        StableSplitChunk("1", "1. 第一题", {"start": 0, "end": 8}),
        StableSplitChunk("2", "2. 第二题", {"start": 6, "end": 14}),
        StableSplitChunk("3", "3. 第三题", {"start": 18, "end": 26}),
    ]

    assert _interval_reasons("1. 第一题2. 第二题遗漏3. 第三题", chunks) == {"overlap", "gap"}


def test_leading_title_and_section_heading_do_not_gate_all_candidates(
    sync_session_factory, tmp_path, monkeypatch
):
    """校验卷首标题与小节标题不会被算作区间遗漏。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    markdown = "# 测试卷\n\n## 一、选择题\n\n1. 第一题\n\n2. 第二题"
    _set_model_boundaries(monkeypatch, markdown, [("1", "1."), ("2", "2.")])
    content_list = [
        {"page_idx": 0, "type": "text", "text": "1. 第一题", "id": "b1"},
        {"page_idx": 0, "type": "text", "text": "2. 第二题", "id": "b2"},
    ]
    with sync_session_factory() as session:
        job_id = _create_ready_job(
            session,
            settings.STORAGE_ROOT,
            markdown,
            content_list,
            mineru_quality={"covered_pages": [1], "pdf_pages": 1},
        )

        candidates = run_split(session, job_id)

        assert len(candidates) == 2
        assert all("gap" not in item.split_evidence["hard_gate_reasons"] for item in candidates)


@pytest.mark.parametrize(
    "gap_text",
    ["解析几何专题遗漏", "## 这是一段遗漏正文", "遗漏正文"],
)
def test_unrecognized_answer_like_or_markdown_heading_gap_is_not_ignored(
    sync_session_factory, tmp_path, monkeypatch, gap_text
):
    """校验形似解析或 markdown 标题的遗漏文本同样被判为遗漏。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    markdown = f"1. 第一题\n\n{gap_text}\n\n2. 第二题\n\n3. 第三题"
    second_start = markdown.index("2.")
    third_start = markdown.index("3.")
    chunks = [
        StableSplitChunk("1", "1. 第一题", {"start": 0, "end": len("1. 第一题")}),
        StableSplitChunk("2", "2. 第二题", {"start": second_start, "end": second_start + len("2. 第二题")}),
        StableSplitChunk("3", "3. 第三题", {"start": third_start, "end": len(markdown)}),
    ]
    _set_model_chunks(monkeypatch, chunks)
    content_list = [
        {"page_idx": 0, "type": "text", "text": "1. 第一题", "id": "b1"},
        {"page_idx": 0, "type": "text", "text": "2. 第二题", "id": "b2"},
        {"page_idx": 0, "type": "text", "text": "3. 第三题", "id": "b3"},
    ]
    with sync_session_factory() as session:
        job_id = _create_ready_job(
            session,
            settings.STORAGE_ROOT,
            markdown,
            content_list,
            mineru_quality={"covered_pages": [1], "pdf_pages": 1},
        )

        candidates = run_split(session, job_id)

        assert ["gap" in item.split_evidence["hard_gate_reasons"] for item in candidates] == [
            True,
            True,
            False,
        ]


def test_overlap_owner_tracks_candidate_with_maximum_end_for_following_gap():
    """校验重叠归属取结束位置最大的候选，并据此判定后续遗漏。"""
    markdown = "A" * 100 + "遗漏正文十字" + "C" * 20
    chunks = [
        StableSplitChunk("1", markdown[0:100], {"start": 0, "end": 100}),
        StableSplitChunk("2", markdown[10:20], {"start": 10, "end": 20}),
        StableSplitChunk("3", markdown[106:116], {"start": 106, "end": 116}),
    ]

    reasons, _evidence = _interval_analysis(markdown, chunks)

    assert ["gap" in item for item in reasons] == [True, False, True]


def test_split_is_idempotent_and_stale_attempt_cannot_replace_valid_candidates(
    sync_session_factory, tmp_path, monkeypatch
):
    """校验重复切分幂等，且过期尝试不能覆盖有效候选。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    markdown = "1. 第一题\n\n2. 第二题"
    _set_model_boundaries(monkeypatch, markdown, [("1", "1."), ("2", "2.")])
    content_list = [{"page_idx": 0, "type": "text", "text": markdown, "id": "b1"}]
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT, markdown, content_list)
        first = run_split(session, job_id)
        first_ids = [item.id for item in first]

        repeated = run_split(session, job_id)

        assert [item.id for item in repeated] == first_ids
        assert session.scalar(
            select(func.count()).select_from(QuestionCandidate).where(
                QuestionCandidate.import_job_id == job_id
            )
        ) == 2
        job = session.get(ImportJob, job_id, with_for_update=True)
        job.stage_states = {
            **job.stage_states,
            "splitting": {
                **job.stage_states["splitting"],
                "status": "running",
                "attempt_token": "new-attempt",
                "attempt_expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
            },
        }
        session.commit()

        with pytest.raises(ImportStageError) as raised:
            run_split(session, job_id)

        assert raised.value.code == "SPLIT_IN_PROGRESS"
        assert [
            item.id
            for item in session.scalars(
                select(QuestionCandidate)
                .where(QuestionCandidate.import_job_id == job_id)
                .order_by(QuestionCandidate.source_order)
            )
        ] == first_ids


def test_cancelled_split_keeps_existing_candidates_and_audits(
    sync_session_factory, tmp_path, monkeypatch
):
    """校验取消切分保留既有候选并写入审计。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    markdown = "1. 第一题"
    _set_model_boundaries(monkeypatch, markdown, [("1", "1.")])
    content_list = [{"page_idx": 0, "type": "text", "text": markdown, "id": "b1"}]
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT, markdown, content_list)
        existing = run_split(session, job_id)
        job = session.get(ImportJob, job_id, with_for_update=True)
        job.cancel_requested = True
        job.stage_states = {**job.stage_states, "splitting": {"status": "pending"}}
        session.commit()

        with pytest.raises(ImportStageError) as raised:
            run_split(session, job_id)

        assert raised.value.code == "SPLIT_CANCELLED"
        assert session.get(QuestionCandidate, existing[0].id) is not None
        assert session.scalar(
            select(AuditEvent).where(
                AuditEvent.import_job_id == job_id,
                AuditEvent.action == "import.split_cancelled",
            )
        ) is not None


def test_missing_mineru_artifact_fails_once_and_writes_one_audit(
    sync_session_factory, tmp_path, monkeypatch
):
    """校验 MinerU 产物缺失只失败一次并仅写一条审计。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sync_session_factory() as session:
        job_id = _create_ready_job(
            session,
            settings.STORAGE_ROOT,
            "1. 第一题",
            [{"page_idx": 0, "type": "text", "text": "1. 第一题", "id": "b1"}],
            include_raw=False,
        )

        with pytest.raises(ImportStageError) as raised:
            run_split(session, job_id)

        assert raised.value.code == "MINERU_OUTPUT_INCOMPLETE"
        assert session.scalar(
            select(func.count()).select_from(AuditEvent).where(
                AuditEvent.import_job_id == job_id,
                AuditEvent.action == "import.split_failed",
            )
        ) == 1


def test_split_reads_artifacts_without_holding_import_job_lock(
    sync_session_factory, tmp_path, monkeypatch
):
    """校验读取产物期间不持有导入任务锁。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    _set_model_boundaries(monkeypatch, "1. 第一题", [("1", "1.")])
    with sync_session_factory() as session:
        job_id = _create_ready_job(
            session,
            settings.STORAGE_ROOT,
            "1. 第一题",
            [{"page_idx": 0, "type": "text", "text": "1. 第一题", "id": "b1"}],
            mineru_quality={"covered_pages": [1], "pdf_pages": 1},
        )

    entered_read = threading.Event()
    release_read = threading.Event()
    original_read = split_stage._read_artifact

    def blocking_read(*args, **kwargs):
        if not entered_read.is_set():
            entered_read.set()
            if not release_read.wait(timeout=5):
                raise TimeoutError("artifact read was not released")
        return original_read(*args, **kwargs)

    monkeypatch.setattr(split_stage, "_read_artifact", blocking_read)
    worker_errors: list[BaseException] = []

    def run_worker():
        with sync_session_factory() as worker_session:
            try:
                run_split(worker_session, job_id)
            except BaseException as exc:
                worker_errors.append(exc)

    worker = threading.Thread(target=run_worker)
    worker.start()
    assert entered_read.wait(timeout=5)
    try:
        with sync_session_factory() as contender:
            locked_job = contender.scalar(
                select(ImportJob).where(ImportJob.id == job_id).with_for_update(nowait=True)
            )
            assert locked_job is not None
            contender.rollback()
    finally:
        release_read.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert worker_errors == []


def test_split_rejects_artifact_changed_after_claim(
    sync_session_factory, tmp_path, monkeypatch
):
    """校验认领后产物发生变化时拒绝切分。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sync_session_factory() as session:
        job_id = _create_ready_job(
            session,
            settings.STORAGE_ROOT,
            "1. 第一题",
            [{"page_idx": 0, "type": "text", "text": "1. 第一题", "id": "b1"}],
            mineru_quality={"covered_pages": [1], "pdf_pages": 1},
        )
        artifact = session.scalar(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == job_id,
                ProcessingArtifact.artifact_type == "mineru_markdown",
            )
        )
        file_rec = session.get(File, artifact.file_id)
        markdown_path = settings.STORAGE_ROOT / file_rec.storage_key

        original_claim = split_stage._claim

        def claim_then_change(*args, **kwargs):
            claimed = original_claim(*args, **kwargs)
            markdown_path.write_text("1. 已被篡改的题目", encoding="utf-8")
            return claimed

        monkeypatch.setattr(split_stage, "_claim", claim_then_change)

        with pytest.raises(ImportStageError) as raised:
            run_split(session, job_id)

        assert raised.value.code == "SPLIT_ARTIFACT_CHANGED"
        assert session.scalar(
            select(func.count()).select_from(QuestionCandidate).where(
                QuestionCandidate.import_job_id == job_id
            )
        ) == 0


@pytest.mark.parametrize("artifact_kind", ["raw", "image"])
@pytest.mark.parametrize("mutation", ["delete", "replace", "corrupt"])
def test_split_rejects_changed_raw_or_referenced_image_after_claim(
    sync_session_factory, tmp_path, monkeypatch, artifact_kind, mutation
):
    """校验认领后原始产物或引用图片被改动时拒绝切分。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    markdown = "1. 如图求值\n\n![](images/p1.png)" if artifact_kind == "image" else "1. 第一题"
    content_list = [{"page_idx": 0, "type": "text", "text": "1. 第一题", "id": "b1"}]
    with sync_session_factory() as session:
        job_id = _create_ready_job(
            session,
            settings.STORAGE_ROOT,
            markdown,
            content_list,
            mineru_quality={"covered_pages": [1], "pdf_pages": 1},
        )
        if artifact_kind == "image":
            artifact = _add_artifact(
                session,
                settings.STORAGE_ROOT,
                job_id,
                "mineru_image",
                b"original-image",
                ".png",
                version="mineru-v1:image",
                artifact_metadata={"relative_path": "images/p1.png"},
            )
        else:
            artifact = session.scalar(
                select(ProcessingArtifact).where(
                    ProcessingArtifact.import_job_id == job_id,
                    ProcessingArtifact.artifact_type == "mineru_raw_json",
                )
            )
        session.commit()
        file_rec = session.get(File, artifact.file_id)
        artifact_path = settings.STORAGE_ROOT / file_rec.storage_key

        original_claim = split_stage._claim

        def claim_then_change(*args, **kwargs):
            claimed = original_claim(*args, **kwargs)
            if mutation == "delete":
                artifact_path.unlink()
            elif mutation == "replace":
                replacement = artifact_path.with_suffix(artifact_path.suffix + ".replacement")
                replacement.write_bytes(b"replacement-content")
                replacement.replace(artifact_path)
            else:
                artifact_path.write_bytes(b"corrupted-content")
            return claimed

        monkeypatch.setattr(split_stage, "_claim", claim_then_change)

        with pytest.raises(ImportStageError) as raised:
            run_split(session, job_id)

        assert raised.value.code == (
            "FILE_NOT_READABLE" if mutation == "delete" else "SPLIT_ARTIFACT_CHANGED"
        )
        assert session.scalar(
            select(func.count()).select_from(QuestionCandidate).where(
                QuestionCandidate.import_job_id == job_id
            )
        ) == 0


def _fingerprint_input() -> dict:
    return {
        "question_type": "choice",
        "stem": "求 $x+1$ 的值",
        "options": ["A. 1", "B. 2"],
        "formulas": ["x+1"],
        "answer": "A",
        "solution": "代入",
        "source": "甲卷",
        "paper": "甲卷",
        "difficulty": "easy",
        "topics": ["代数"],
    }


def _create_ready_job(
    session,
    storage_root: Path,
    markdown: str,
    content_list: list,
    *,
    mineru_quality: dict | None = None,
    include_raw: bool = True,
) -> uuid.UUID:
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="切题测试", source_provider="local_upload")
    session.add_all([batch, paper])
    session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.splitting,
        stage_states={
            "mineru": {
                "status": "succeeded",
                "artifact_version": "mineru-v1",
                "quality": mineru_quality or {"covered_pages": [1, 2], "pdf_pages": 2},
            }
        },
        stage_inputs={"split_binding": {"test_frozen_model": "split-v1"}},
        stage_outputs={},
    )
    session.add(job)
    session.flush()
    paper.created_by_job_id = job.id
    _add_artifact(session, storage_root, job.id, "mineru_markdown", markdown.encode(), ".md")
    _add_artifact(
        session,
        storage_root,
        job.id,
        "mineru_content_list",
        json.dumps(content_list, ensure_ascii=False).encode(),
        ".json",
    )
    if include_raw:
        _add_artifact(
            session,
            storage_root,
            job.id,
            "mineru_raw_json",
            b"[]",
            ".json",
            version="mineru-v1:raw",
        )
    session.commit()
    return job.id


def _add_artifact(
    session,
    storage_root: Path,
    job_id: uuid.UUID,
    artifact_type: str,
    content: bytes,
    suffix: str,
    *,
    version: str = "mineru-v1",
    artifact_metadata: dict | None = None,
) -> ProcessingArtifact:
    file_id = uuid.uuid4()
    storage_key = f"uploads/{file_id}{suffix}"
    path = storage_root / storage_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    checksum = hashlib.sha256(content).hexdigest()
    file_rec = File(
        id=file_id,
        storage_key=storage_key,
        original_filename=f"{artifact_type}{suffix}",
        mime_type="application/json" if suffix == ".json" else "text/markdown",
        size_bytes=len(content),
        sha256=checksum,
        file_type=artifact_type,
    )
    session.add(file_rec)
    session.flush()
    artifact = ProcessingArtifact(
        import_job_id=job_id,
        file_id=file_id,
        stage=ImportJobStage.mineru,
        artifact_type=artifact_type,
        artifact_version=version,
        checksum=checksum,
        artifact_metadata=artifact_metadata or {},
    )
    session.add(artifact)
    session.flush()
    return artifact


@pytest.mark.parametrize("missing", [True, False])
def test_split_never_resolves_current_config_for_missing_or_disabled_snapshot(sync_session_factory, tmp_path, monkeypatch, missing):
    from app.utils.errors import BusinessError, ErrorCode
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    def unavailable(*_args, **_kwargs):
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "冻结模型停用，请显式选择 current 重新处理")
    monkeypatch.setattr("app.services.imports.recognition.load_frozen_model", unavailable)
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT, "1. test", [])
        job = session.get(ImportJob, job_id)
        if missing:
            job.stage_inputs = {}
            session.commit()
        with pytest.raises(ImportStageError) as raised:
            run_split(session, job_id)
        assert raised.value.code == ("SPLIT_CONFIG_MISSING" if missing else "SPLIT_CONFIG_UNAVAILABLE")
        assert raised.value.retryable is False
        session.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert session.scalar(select(func.count()).select_from(QuestionCandidate).where(QuestionCandidate.import_job_id == job_id)) == 0
