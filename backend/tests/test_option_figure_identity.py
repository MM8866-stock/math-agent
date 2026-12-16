"""图像选项身份：纯图片选项的标签、配图关联贯穿识别、审核、发布与正式题。"""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import (
    AuditEvent,
    CandidateStatus,
    ImportJob,
    QuestionCandidate,
    QuestionFigureReference,
    QuestionType,
)
from app.services.imports.stages.extract import (
    _figure_values,
    _split_evidence,
    _state_result,
    build_visual_request,
    run_visual_attempts,
    validate_visual_result,
)
from app.services.imports.stages.prepare_pdf import (
    ImportStageError,
    ImportStageSuperseded,
)
from app.services.questions.figure_references import (
    _reference_rows,
    _row_value,
    normalize_question_figures,
)
from app.services.questions.review_text import present_review_content
from app.utils.errors import BusinessError
from tests.conftest import TestSessionLocal
from tests.test_mineru_reuse_integration import sessions as _sessions

sessions = _sessions

HASH = "ab" * 32
OTHER = "cd" * 32


# ---------------------------------------------------------------------------
# 离线：present_review_content 的 option_entries 与题型判定
# ---------------------------------------------------------------------------


def _bound_figures(*labels):
    return [
        {
            "artifact_id": str(uuid.uuid4()),
            "path": f"/api/v1/question-candidates/x/figures/{label}",
            "role": "stem",
            "option_label": label,
        }
        for label in labels
    ]


def test_pure_image_options_stay_visible_and_keep_choice_with_binding():
    presentation = present_review_content(
        None,
        stem_text="如图，M 与 N 满足给定关系",
        options_json={
            "options": [
                {"label": "A", "text": ""},
                {"label": "B", "text": ""},
                {"label": "C", "text": ""},
                {"label": "D", "text": ""},
            ]
        },
        question_type="choice",
        figures=_bound_figures("A", "B", "C", "D"),
    )
    assert presentation["option_entries"] == [
        {"label": "A", "text": ""},
        {"label": "B", "text": ""},
        {"label": "C", "text": ""},
        {"label": "D", "text": ""},
    ]
    assert presentation["option_entries_pending"] == []
    assert presentation["question_type"] == "choice"
    # legacy options 字符串数组允许纯图为空，标签不靠位置生成。
    assert presentation["options"] == []


def test_unbound_empty_options_stay_visible_and_pending():
    presentation = present_review_content(
        None,
        stem_text="如图所示",
        options_json={
            "options": [
                {"label": "A", "text": ""},
                {"label": "B", "text": ""},
            ]
        },
        question_type="choice",
    )
    assert presentation["option_entries"] == [
        {"label": "A", "text": ""},
        {"label": "B", "text": ""},
    ]
    assert presentation["option_entries_pending"] == ["A", "B"]
    assert presentation["question_type"] == "unknown"
    assert presentation["options"] == []


def test_structured_labels_are_not_normalized_to_positions():
    presentation = present_review_content(
        None,
        stem_text="如图",
        options_json={
            "options": [
                {"label": "B", "text": ""},
                {"label": "D", "text": ""},
            ]
        },
        question_type="unknown",
        figures=_bound_figures("B", "D"),
    )
    assert [entry["label"] for entry in presentation["option_entries"]] == ["B", "D"]
    assert presentation["option_entries_pending"] == []
    assert presentation["question_type"] == "choice"


def test_mixed_text_and_image_options_keep_entries():
    presentation = present_review_content(
        None,
        stem_text="如图",
        options_json={
            "options": [
                {"label": "A", "text": "$1$"},
                {"label": "B", "text": ""},
            ]
        },
        question_type="choice",
        figures=_bound_figures("B"),
    )
    assert presentation["option_entries"] == [
        {"label": "A", "text": "$1$"},
        {"label": "B", "text": ""},
    ]
    assert presentation["option_entries_pending"] == []
    assert presentation["question_type"] == "choice"


def test_legacy_string_options_do_not_get_synthetic_entries():
    presentation = present_review_content(
        None,
        stem_text="已知题干",
        options_json=["旧格式 A", "旧格式 B"],
    )
    assert presentation["options"] == ["旧格式 A", "旧格式 B"]
    assert presentation["option_entries"] == []
    assert presentation["option_entries_pending"] == []
    assert presentation["question_type"] == "choice"


def test_solution_role_figure_does_not_bind_option():
    figures = [
        {
            "artifact_id": str(uuid.uuid4()),
            "path": "/api/v1/question-candidates/x/figures/a",
            "role": "solution",
            "option_label": "A",
        }
    ]
    presentation = present_review_content(
        None,
        stem_text="如图",
        options_json={"options": [{"label": "A", "text": ""}]},
        question_type="choice",
        figures=figures,
    )
    assert presentation["option_entries_pending"] == ["A"]
    assert presentation["question_type"] == "unknown"


# ---------------------------------------------------------------------------
# 离线：识别输出与视觉请求
# ---------------------------------------------------------------------------


def _bundle(**overrides):
    bundle = {
        "schema_version": "question-source-bundle-v1",
        "question_key": "q1",
        "question_no": "1",
        "bundle_hash": HASH,
        "region_revision": 4,
        "answer_state": "selected",
        "solution_state": "selected",
        "parts": [{"part_id": "p1", "role": "question", "page_no": 2}],
        "figure_assets": [
            {
                "figure_id": "fig1",
                "source_part_id": "p1",
                "page_no": 2,
                "rect": [70.0, 100.0, 120.0, 130.0],
                "artifact_id": "8f0b6e3a-1111-4111-8111-111111111111",
                "sha256": OTHER,
                "path": "/api/v1/imports/job/figures/fig1",
            },
            {
                "figure_id": "fig2",
                "source_part_id": "p1",
                "page_no": 2,
                "rect": [130.0, 100.0, 180.0, 130.0],
                "artifact_id": "8f0b6e3a-2222-4222-8222-222222222222",
                "sha256": OTHER,
                "path": "/api/v1/imports/job/figures/fig2",
            },
        ],
        "crop_pdf_sha256": OTHER,
        "crop_pdf_artifact_id": "pdf-1",
        "image_artifact_ids": ["img-1"],
    }
    bundle.update(overrides)
    return bundle


def _raw(**overrides):
    raw = {
        "question_key": "q1",
        "question_no": "1",
        "stem_markdown": "已知 $x=1$。",
        "options": [
            {"label": "A", "text": ""},
            {"label": "B", "text": ""},
        ],
        "answer": "1",
        "solution": "代入",
        "formulas": ["x=1"],
        "figure_refs": [],
        "source_refs": {
            "stem_markdown": ["p1"],
            "options": ["p1"],
            "answer": ["p1"],
            "solution": ["p1"],
            "formulas": ["p1"],
        },
        "problems": [],
    }
    raw.update(overrides)
    return raw


def test_visual_result_keeps_explicit_option_labels_for_stem_figures():
    result = validate_visual_result(
        _bundle(),
        _raw(
            figure_refs=[
                {"figure_id": "fig2", "source_part_id": "p1", "role": "stem", "option_label": "B"},
                {"figure_id": "fig1", "source_part_id": "p1", "role": "stem", "option_label": "A"},
                {"figure_id": "fig1", "source_part_id": "p1", "role": "stem", "option_label": "A"},
            ]
        ),
        source_order=1,
    )
    labels = [
        (ref["figure_id"], ref.get("option_label"))
        for ref in result["figure_refs"]
    ]
    assert labels == [("fig2", "B"), ("fig1", "A"), ("fig1", "A")]
    assert result["problems"] == []
    figures = _figure_values(result, uuid.uuid4())
    assert figures == [
        {
            "artifact_id": "8f0b6e3a-2222-4222-8222-222222222222",
            "path": "/api/v1/imports/job/figures/fig2",
            "role": "stem",
            "option_label": "B",
        },
        {
            "artifact_id": "8f0b6e3a-1111-4111-8111-111111111111",
            "path": "/api/v1/imports/job/figures/fig1",
            "role": "stem",
            "option_label": "A",
        },
        {
            "artifact_id": "8f0b6e3a-1111-4111-8111-111111111111",
            "path": "/api/v1/imports/job/figures/fig1",
            "role": "stem",
            "option_label": "A",
        },
    ]
    # 状态缓存与切题证据不丢关联。
    assert _state_result(result)["figure_refs"][0]["option_label"] == "B"
    evidence = _split_evidence(
        SimpleNamespace(stage_inputs={}, id=uuid.uuid4()),
        {
            **result,
            "question_key": "q1",
            "part_refs": [{"part_id": "p1", "role": "question", "page_no": 2}],
            "materials": {
                "crop_pdf_artifact_id": "pdf-1",
                "crop_pdf_sha256": OTHER,
                "image_artifact_ids": ["img-1"],
                "image_sha256": [None],
            },
        },
        figures,
        candidate_id=uuid.uuid4(),
    )
    assert evidence["figure_refs"][0]["option_label"] == "B"


def test_visual_result_flags_unbound_empty_options():
    result = validate_visual_result(
        _bundle(),
        _raw(
            figure_refs=[
                {"figure_id": "fig1", "source_part_id": "p1", "role": "stem"},
                {"figure_id": "fig2", "source_part_id": "p1", "role": "stem"},
            ]
        ),
        source_order=1,
    )
    assert "option_figure_missing" in result["problems"]
    # 纯文字选项不受影响。
    text_result = validate_visual_result(
        _bundle(),
        _raw(
            options=[{"label": "A", "text": "$1$"}, {"label": "B", "text": "$2$"}],
            figure_refs=[],
        ),
        source_order=1,
    )
    assert "option_figure_missing" not in text_result["problems"]


def test_visual_result_rejects_unknown_option_label():
    with pytest.raises(ImportStageError) as caught:
        validate_visual_result(
            _bundle(),
            _raw(
                figure_refs=[
                    {"figure_id": "fig1", "source_part_id": "p1", "role": "stem", "option_label": "C"}
                ]
            ),
            source_order=1,
        )
    assert caught.value.code == "QUESTION_EXTRACT_INVALID"


def test_visual_result_rejects_option_label_on_non_stem_figure():
    bundle = _bundle(
        parts=[
            {"part_id": "p1", "role": "question", "page_no": 2},
            {"part_id": "p2", "role": "answer", "page_no": 3},
        ],
        figure_assets=[
            {
                "figure_id": "fig1",
                "source_part_id": "p2",
                "page_no": 3,
                "rect": [70.0, 100.0, 120.0, 130.0],
                "artifact_id": "8f0b6e3a-1111-4111-8111-111111111111",
                "sha256": OTHER,
                "path": "/api/v1/imports/job/figures/fig1",
            }
        ],
    )
    raw = _raw(
        source_refs={
            "stem_markdown": ["p1"],
            "options": ["p1"],
            "answer": ["p2"],
            "solution": ["p2"],
            "formulas": ["p1"],
        },
        figure_refs=[{"figure_id": "fig1", "source_part_id": "p2", "role": "stem", "option_label": "A"}],
    )
    with pytest.raises(ImportStageError) as caught:
        validate_visual_result(bundle, raw, source_order=1)
    assert caught.value.code == "QUESTION_EXTRACT_INVALID"


def test_visual_result_rejects_conflicting_labels_on_same_figure():
    with pytest.raises(ImportStageError) as caught:
        validate_visual_result(
            _bundle(),
            _raw(
                figure_refs=[
                    {"figure_id": "fig1", "source_part_id": "p1", "role": "stem", "option_label": "A"},
                    {"figure_id": "fig1", "source_part_id": "p1", "role": "stem", "option_label": "B"},
                ]
            ),
            source_order=1,
        )
    assert caught.value.code == "QUESTION_EXTRACT_INVALID"


def test_visual_result_rejects_option_figure_without_asset_binding():
    bundle = _bundle(
        figure_assets=[
            {
                "figure_id": "fig1",
                "source_part_id": "p1",
                "page_no": 2,
                "rect": [70.0, 100.0, 120.0, 130.0],
                "artifact_id": None,
                "sha256": None,
                "path": "https://example.invalid/secret",
            }
        ]
    )
    result = validate_visual_result(
        bundle,
        _raw(figure_refs=[{"figure_id": "fig1", "source_part_id": "p1", "role": "stem", "option_label": "A"}]),
        source_order=1,
    )
    assert "option_figure_missing" in result["problems"]
    assert "figure_asset_missing" in result["problems"]


def test_visual_request_maps_figure_identity_with_positions():
    bundle = _bundle(
        parts=[
            {"part_id": "p1", "role": "question", "page_no": 2, "rect": [60.0, 90.0, 280.0, 140.0]}
        ]
    )
    request = build_visual_request(bundle, [b"\x89PNG\r\n\x1a\nconfirmed-part"])
    text = request[0]["content"][0]["text"]

    assert "part_id: p1 role: question" in text
    assert "figure_id: fig1 source_part_id: p1" in text
    assert "page: 2" in text
    assert "rect:" in text
    assert "option_label" in text
    assert "http://" not in text
    assert "/uploads/" not in text
    assert request[0]["content"][1]["type"] == "image_url"
    assert len(request[0]["content"]) == 2


def test_figure_values_do_not_auto_label_plain_stem_figures():
    result = validate_visual_result(
        _bundle(),
        _raw(
            options=[{"label": "A", "text": "$1$"}, {"label": "B", "text": "$2$"}],
            figure_refs=[{"figure_id": "fig1", "source_part_id": "p1", "role": "stem"}],
        ),
        source_order=1,
    )
    figures = _figure_values(result, uuid.uuid4())
    assert figures == [
        {
            "artifact_id": "8f0b6e3a-1111-4111-8111-111111111111",
            "path": "/api/v1/imports/job/figures/fig1",
            "role": "stem",
        }
    ]


# ---------------------------------------------------------------------------
# 离线：figure 引用规范化与引用行
# ---------------------------------------------------------------------------


def test_normalize_figures_keeps_option_label_for_stem_role_only():
    asset_id = uuid.uuid4()
    figures = normalize_question_figures([
        {"artifact_id": str(asset_id), "path": "a.png", "role": "stem", "option_label": "A"},
        {"artifact_id": str(asset_id), "path": "legacy.png"},
    ])
    assert figures[0]["option_label"] == "A"
    assert "option_label" not in figures[1]
    rows = _reference_rows(uuid.uuid4(), figures)
    assert [row.option_label for row in rows] == ["A", None]
    assert [_row_value(row) for row in rows] == figures


def test_normalize_figures_rejects_invalid_option_labels():
    asset_id = uuid.uuid4()
    with pytest.raises(BusinessError):
        normalize_question_figures([
            {"artifact_id": str(asset_id), "path": "a.png", "role": "solution", "option_label": "A"}
        ])
    with pytest.raises(BusinessError):
        normalize_question_figures([
            {"artifact_id": str(asset_id), "path": "a.png", "role": "stem", "option_label": "I"}
        ])
    with pytest.raises(BusinessError):
        normalize_question_figures([
            {"artifact_id": str(asset_id), "path": "a.png", "role": "stem", "option_label": "A"},
            {"artifact_id": str(asset_id), "path": "a.png", "role": "stem", "option_label": "B"},
        ])


# ---------------------------------------------------------------------------
# DB 全链路：识别 → 候选 → 人工绑定（PATCH + hash 门禁）→ 预览 → 批准发布
# → 正式题详情/读取/编辑
# ---------------------------------------------------------------------------


def _option_visual_result(user_text, parts):
    key = "q0002" if "q0002" in user_text else "q0001"
    if key == "q0002":
        return {
            "question_key": key,
            "question_no": "2",
            "stem_markdown": "第二题题干",
            "options": [
                {"label": "A", "text": ""},
                {"label": "B", "text": ""},
                {"label": "C", "text": "文字选项"},
                {"label": "D", "text": ""},
            ],
            "answer": "",
            "solution": "",
            "formulas": [],
            "figure_refs": [],
            "source_refs": {
                "stem_markdown": [part_id for part_id, _role in parts],
                "options": [],
                "answer": [],
                "solution": [],
            },
            "problems": [],
        }
    return {
        "question_key": key,
        "question_no": "1",
        "stem_markdown": "第一题题干",
        "options": [],
        "answer": "",
        "solution": "",
        "formulas": [],
        "figure_refs": [],
        "source_refs": {
            "stem_markdown": [part_id for part_id, _role in parts],
            "options": [],
            "answer": [],
            "solution": [],
        },
        "problems": [],
    }


def test_full_chain_keeps_option_figure_identity(
    sessions, tmp_path, monkeypatch
):
    from app.config import settings
    from app.services.imports.stages.embed import run_embedding
    from app.services.imports.stages.extract import run_extracting_questions
    from app.services.imports.stages.layout import run_locating_questions
    from app.services.imports.stages.mineru import run_mineru
    from app.services.imports.stages.route import run_route
    from app.services.questions.source_review import (
        build_source_comparison,
        load_current_bundle,
        supplement_candidate_figure,
    )
    from tests.mineru_region_fixtures import (
        ADMIN,
        FakeMinerUClient,
        RecordingGateway,
        _chat_body,
        _is_visual_request,
        _message_text,
        _visual_payload,
        install_gateway,
        mineru_result,
        seed_region_job,
    )
    from tests.test_mineru_region_integration import _confirm, region_detail

    class OptionGateway(RecordingGateway):
        async def chat(self, **kwargs):
            messages = kwargs.get("messages") or []
            if _is_visual_request(messages):
                self.vision_calls += 1
                images, parts = _visual_payload(messages)
                return _chat_body(
                    _option_visual_result(_message_text(messages, "user"), parts)
                )
            return await super().chat(**kwargs)

    gateway = OptionGateway()
    install_gateway(monkeypatch, gateway)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")

    with sessions() as session:
        seeded = seed_region_job(session, settings.STORAGE_ROOT)
        job_id = seeded["job_id"]
        run_mineru(session, job_id, client=FakeMinerUClient(mineru_result(tmp_path)))
        run_locating_questions(session, job_id)
        detail = region_detail(session, job_id, ADMIN)
        _confirm(session, job_id, detail)
        run_extracting_questions(session, job_id)
        assert gateway.vision_calls == 2
        run_embedding(session, job_id)
        run_route(session, job_id)

        rows = list(
            session.scalars(
                select(QuestionCandidate)
                .where(QuestionCandidate.import_job_id == job_id)
                .order_by(QuestionCandidate.source_order)
            )
        )
        option_row = next(
            row
            for row in rows
            if (row.split_evidence or {}).get("question_key") == "q0002"
        )
        assert option_row.question_type is QuestionType.choice
        assert option_row.options_json == {
            "options": [
                {"label": "A", "text": ""},
                {"label": "B", "text": ""},
                {"label": "C", "text": "文字选项"},
                {"label": "D", "text": ""},
            ]
        }
        assert "option_figure_missing" in option_row.split_evidence["problems"]
        assert option_row.hard_gate_failed is True
        assert option_row.status is CandidateStatus.review_required

        bundle = load_current_bundle(
            session,
            session.get(ImportJob, job_id),
            option_row,
            expected_hash=option_row.split_evidence["bundle_hash"],
        )
        comparison = build_source_comparison(option_row, job_id, bundle)
        part = comparison["parts"][0]
        bundle_hash = option_row.split_evidence["bundle_hash"]

        # 人工补四张受控配图（真实裁剪产物），乱序补图且暂不绑定标签。
        supplements = []
        for index in range(4):
            rect = [
                part["rect"][0] + 2 + index * 3,
                part["rect"][1] + 2,
                part["rect"][0] + 6 + index * 4,
                part["rect"][1] + 4,
            ]
            supplements.append(
                supplement_candidate_figure(
                    session,
                    option_row,
                    source_part_id=part["part_id"],
                    rect=rect,
                    reason=f"人工补选项图 {index}",
                    bundle_hash=bundle_hash,
                    identity=ADMIN,
                )
            )
        session.commit()

        assert len({item["artifact_id"] for item in supplements}) == 4
        foreign_candidate = next(row for row in rows if row is not option_row)
        foreign_bundle = load_current_bundle(session, session.get(ImportJob, job_id), foreign_candidate,
                                             expected_hash=foreign_candidate.split_evidence["bundle_hash"])
        foreign_part = build_source_comparison(foreign_candidate, job_id, foreign_bundle)["parts"][0]
        outer = foreign_part["rect"]
        foreign = supplement_candidate_figure(session, foreign_candidate,
            source_part_id=foreign_part["part_id"], rect=[outer[0]+1, outer[1]+1, outer[0]+8, outer[1]+8],
            reason="另一题补图", bundle_hash=foreign_candidate.split_evidence["bundle_hash"], identity=ADMIN)
        session.commit()
    candidate_id = option_row.id
    other_candidate_id = foreign_candidate.id
    # 乱序 + 同选项多图（A 两张）+ 非连续标签 A/B/D；C 为文字选项无需绑定。
    bound_figures = [
        {
            "artifact_id": str(supplements[2]["artifact_id"]),
            "path": supplements[2]["path"],
            "role": "stem",
            "option_label": "A",
        },
        {
            "artifact_id": str(supplements[3]["artifact_id"]),
            "path": supplements[3]["path"],
            "role": "stem",
            "option_label": "A",
        },
        {
            "artifact_id": str(supplements[1]["artifact_id"]),
            "path": supplements[1]["path"],
            "role": "stem",
            "option_label": "B",
        },
        {
            "artifact_id": str(supplements[0]["artifact_id"]),
            "path": supplements[0]["path"],
            "role": "stem",
            "option_label": "D",
        },
    ]

    from app.api.dependencies import get_current_identity
    from app.database import get_async_session
    from app.main import app
    from httpx import ASGITransport, AsyncClient

    async def scenario():
        async def get_db():
            async with TestSessionLocal() as db:
                yield db

        app.dependency_overrides[get_async_session] = get_db
        app.dependency_overrides[get_current_identity] = lambda: ADMIN
        try:
            transport = ASGITransport(app=app)
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                detail = (
                    await client.get(
                        f"/api/v1/question-candidates/{candidate_id}/review-context"
                    )
                ).json()["candidate"]
                version = detail["version"]
                bundle_hash = detail["bundle_hash"]
                content_hash = detail["content_hash"]
                model_evidence = {
                    key: detail["split_evidence"].get(key)
                    for key in ("model", "materials", "source_refs", "part_refs", "figure_refs")
                }

                # 未绑定时预览可见且明确待核对（C 有文字不在待核对内）。
                context = (
                    await client.get(
                        f"/api/v1/question-candidates/{candidate_id}/review-context"
                    )
                ).json()["presentation"]
                assert [entry["label"] for entry in context["option_entries"]] == [
                    "A", "B", "C", "D",
                ]
                assert context["option_entries_pending"] == ["A", "B", "D"]
                assert context["question_type"] == "unknown"

                # 未完成绑定时批准被阻塞，原因可见。
                blocked = await client.post(
                    f"/api/v1/question-candidates/{candidate_id}/approve",
                    json={
                        "version": version,
                        "bundle_hash": bundle_hash,
                        "content_hash": content_hash,
                    },
                )
                # 保留本题图后追加同任务另一题资产，双摘要合法也不得越过题内来源门禁。
                foreign_figures = [*bound_figures, {"artifact_id": str(foreign["artifact_id"]),
                    "path": foreign["path"], "role": "stem", "option_label": "D"}]
                cross_question = await client.patch(f"/api/v1/question-candidates/{candidate_id}",
                    json={"version": version, "bundle_hash": bundle_hash,
                          "content_hash": content_hash, "figures": foreign_figures})
                assert cross_question.status_code == 400, cross_question.text
                assert blocked.status_code == 400, blocked.text
                assert "option_figure_missing" in blocked.json()["error"]["message"]

                # 非法标签（超出 A—H）在请求模型层直接拒绝。
                invalid_label = await client.patch(
                    f"/api/v1/question-candidates/{candidate_id}",
                    json={
                        "version": version,
                        "bundle_hash": bundle_hash,
                        "content_hash": content_hash,
                        "figures": [dict(bound_figures[0], option_label="I")],
                    },
                )
                assert invalid_label.status_code == 422, invalid_label.text

                # 同资产冲突标签与 solution 角色携带标签被拒绝。
                for figures in (
                    [
                        dict(bound_figures[0], option_label="A"),
                        dict(bound_figures[0], option_label="B"),
                    ],
                    [dict(bound_figures[0], role="solution")],
                ):
                    invalid = await client.patch(
                        f"/api/v1/question-candidates/{candidate_id}",
                        json={
                            "version": version,
                            "bundle_hash": bundle_hash,
                            "content_hash": content_hash,
                            "figures": figures,
                        },
                    )
                    assert invalid.status_code == 400, invalid.text

                # MinerU 候选改变选项关联必须携带双摘要：缺失或过期都拒绝。
                missing_tokens = await client.patch(
                    f"/api/v1/question-candidates/{candidate_id}",
                    json={"version": version, "figures": bound_figures},
                )
                assert missing_tokens.status_code == 409, missing_tokens.text
                stale_tokens = await client.patch(
                    f"/api/v1/question-candidates/{candidate_id}",
                    json={
                        "version": version,
                        "bundle_hash": bundle_hash,
                        "content_hash": "0" * 64,
                        "figures": bound_figures,
                    },
                )
                assert stale_tokens.status_code == 409, stale_tokens.text

                # 常规旧文本编辑不带摘要不受影响。
                text_patch = await client.patch(
                    f"/api/v1/question-candidates/{candidate_id}",
                    json={"version": version, "stem_text": "第二题题干（人工修订）"},
                )
                assert text_patch.status_code == 200, text_patch.text
                version = text_patch.json()["version"]
                content_hash = text_patch.json()["content_hash"]

                # 显式绑定（乱序 + 同选项多图 + 非连续标签）。
                bound = await client.patch(
                    f"/api/v1/question-candidates/{candidate_id}",
                    json={
                        "version": version,
                        "bundle_hash": bundle_hash,
                        "content_hash": content_hash,
                        "figures": bound_figures,
                    },
                )
                assert bound.status_code == 200, bound.text
                assert bound.json()["figures"] == bound_figures
                assert bound.json()["version"] == version + 1
                assert bound.json()["content_hash"] != content_hash
                version = bound.json()["version"]
                content_hash = bound.json()["content_hash"]
                assert "option_figure_missing" not in (
                    bound.json()["split_evidence"]["problems"]
                )
                # 人工绑定不改写原模型证据字段，只走 review.edited 审计。
                for key, value in model_evidence.items():
                    assert bound.json()["split_evidence"].get(key) == value

                # 绑定后预览恢复 choice 且无待核对。
                context = (
                    await client.get(
                        f"/api/v1/question-candidates/{candidate_id}/review-context"
                    )
                ).json()["presentation"]
                assert context["option_entries_pending"] == []
                assert context["question_type"] == "choice"
                assert context["option_entries"][2] == {"label": "C", "text": "文字选项"}

                # 批准发布为正式题。
                approved = await client.post(
                    f"/api/v1/question-candidates/{candidate_id}/approve",
                    json={
                        "version": version,
                        "bundle_hash": bundle_hash,
                        "content_hash": content_hash,
                    },
                )
                assert approved.status_code == 200, approved.text
                # 新语义：整卷还有另一题未审，单题通过只记录结论，不再提前建正式题。
                assert approved.json()["formal_question"] is None

                # 另一题也通过后，整卷定稿才一次性建题并登记试卷关系。
                other = (
                    await client.get(
                        f"/api/v1/question-candidates/{other_candidate_id}/review-context"
                    )
                ).json()["candidate"]
                other_approved = await client.post(
                    f"/api/v1/question-candidates/{other_candidate_id}/approve",
                    json={
                        "version": other["version"],
                        "bundle_hash": other["bundle_hash"],
                        "content_hash": other["content_hash"],
                    },
                )
                assert other_approved.status_code == 200, other_approved.text
                mine = await client.get(
                    f"/api/v1/question-candidates/{candidate_id}/review-context"
                )
                assert mine.status_code == 200, mine.text
                question_id = mine.json()["formal_question"]["id"]

                # 正式题详情保留关联与结构化选项。
                formal = (await client.get(f"/api/v1/questions/{question_id}")).json()
                assert formal["figures"] == bound_figures
                assert formal["options_json"] == {
                    "options": [
                        {"label": "A", "text": ""},
                        {"label": "B", "text": ""},
                        {"label": "C", "text": "文字选项"},
                        {"label": "D", "text": ""},
                    ]
                }

                # 常规正文编辑不丢关联。
                edited = await client.patch(
                    f"/api/v1/questions/{question_id}",
                    json={"version": formal["version"], "stem_text": "第二题题干（正式修订）"},
                )
                assert edited.status_code == 200, edited.text
                assert edited.json()["figures"] == bound_figures

                # 正式题配图回写保留 option_label。
                rewritten = await client.patch(
                    f"/api/v1/questions/{question_id}",
                    json={"version": edited.json()["version"], "figures": bound_figures},
                )
                assert rewritten.status_code == 200, rewritten.text
                assert rewritten.json()["figures"] == bound_figures

                # 正式题删掉已绑定的选项标签时拒绝。
                removed = await client.patch(
                    f"/api/v1/questions/{question_id}",
                    json={
                        "version": rewritten.json()["version"],
                        "options_json": {
                            "options": [
                                {"label": "A", "text": ""},
                                {"label": "B", "text": ""},
                                {"label": "C", "text": "文字选项"},
                            ]
                        },
                    },
                )
                assert removed.status_code == 400, removed.text

                return question_id
        finally:
            app.dependency_overrides.clear()

    question_id = asyncio.run(scenario())

    with sessions() as session:
        rows = list(
            session.scalars(
                select(QuestionFigureReference)
                .where(QuestionFigureReference.question_id == question_id)
                .order_by(QuestionFigureReference.position)
            )
        )
        assert [(row.option_label, row.role) for row in rows] == [
            ("A", "stem"),
            ("A", "stem"),
            ("B", "stem"),
            ("D", "stem"),
        ]
        assert [row.artifact_id for row in rows] == [
            supplements[2]["artifact_id"],
            supplements[3]["artifact_id"],
            supplements[1]["artifact_id"],
            supplements[0]["artifact_id"],
        ]
        # 人工绑定写入审计；识别出站仍是每题一次，没有为绑定补跑模型。
        edits = list(
            session.scalars(
                select(AuditEvent)
                .where(AuditEvent.candidate_id == candidate_id)
                .order_by(AuditEvent.created_at)
            )
        )
        assert any(event.action == "review.edited" for event in edits)
        # 发布校验独立拒绝新增的跨题图，而不靠原模型 figure_refs 覆盖它。
        from app.services.questions.publishing import _require_mineru_source, PublishingError
        from app.services.questions.source_review import content_hash_of
        current = session.get(QuestionCandidate, candidate_id)
        current.figures = [*current.figures, {"artifact_id": str(foreign["artifact_id"]),
            "path": foreign["path"], "role": "stem", "option_label": "D"}]
        current.split_evidence = {**current.split_evidence, "content_hash": content_hash_of(current)}
        with pytest.raises(PublishingError, match="option figure does not match"):
            _require_mineru_source(session, session.get(ImportJob, job_id), current)
        session.rollback()
        assert gateway.vision_calls == 2


# ---------------------------------------------------------------------------
# 离线：一次出站与取消/迟到不退还预算
# ---------------------------------------------------------------------------


def test_option_figure_problem_survives_state_cache_and_single_call_budget():
    result = validate_visual_result(
        _bundle(),
        _raw(figure_refs=[{"figure_id": "fig1", "source_part_id": "p1", "role": "stem"}]),
        source_order=1,
    )
    assert "option_figure_missing" in result["problems"]
    cached = _state_result(result)
    assert "option_figure_missing" in cached["problems"]

    calls = []

    def gate():
        calls.append("gate")

    def invoke():
        calls.append("invoke")
        return _raw()

    def reserve():
        calls.append("reserve")
        return 1

    outcome = run_visual_attempts(saved={}, budget=1, gate=gate, invoke=invoke, reserve=reserve)
    assert outcome["attempt_count"] == 1 and outcome["calls"] == 1

    def failing_gate():
        raise ImportStageSuperseded("EXTRACT_SUPERSEDED", "已取消", retryable=False)

    with pytest.raises(ImportStageSuperseded):
        run_visual_attempts(saved={}, budget=1, gate=failing_gate, invoke=invoke)
    # 已占用的出站权不因取消退还：预算仍然用满。
    with pytest.raises(ImportStageError) as caught:
        run_visual_attempts(saved={"attempt_count": 1}, budget=1, gate=gate, invoke=invoke)
    assert caught.value.code == "QUESTION_EXTRACT_BUDGET"
    assert calls.count("invoke") == 1


# ---------------------------------------------------------------------------
# 离线：图像选项身份边界回归（原 test_image_option_review_regressions.py）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "entries",
    [
        [{"label": "A", "text": ""}, {"label": "A", "text": ""}],
        [{"label": None, "text": ""}, {"label": "B", "text": "乙"}],
        [{"label": "I", "text": "甲"}, {"label": "B", "text": "乙"}],
        [{"label": "A", "text": 1}, {"label": "B", "text": "乙"}],
        [{"label": "A", "text": "甲"}, "乙"],
    ],
)
def test_publish_rejects_invalid_structured_option_identity(entries):
    from app.services.questions.option_figures import require_option_figure_binding

    with pytest.raises(BusinessError):
        require_option_figure_binding(
            {"options": entries}, [{"role": "stem", "option_label": "A"}]
        )


@pytest.mark.parametrize(
    "entries",
    [
        [{"label": "A", "text": "甲"}, {"label": "A", "text": "乙"}],
        [{"label": "I", "text": "甲"}, {"label": "B", "text": "乙"}],
    ],
)
def test_recognition_rejects_invalid_option_identity(entries):
    with pytest.raises(ImportStageError):
        validate_visual_result(_bundle(), _raw(options=entries), source_order=1)


@pytest.mark.parametrize("middle", [{"option_label": None}, {}])
def test_null_reference_does_not_erase_nonempty_asset_label(middle):
    base = {"artifact_id": str(uuid.uuid4()), "path": "image.png", "role": "stem"}
    with pytest.raises(BusinessError):
        normalize_question_figures(
            [{**base, "option_label": "A"}, {**base, **middle}, {**base, "option_label": "B"}]
        )


@pytest.mark.parametrize("reverse", [False, True])
def test_unlabeled_and_labeled_recognition_refs_are_order_independent(reverse):
    base = {"figure_id": "fig1", "source_part_id": "p1", "role": "stem"}
    refs = [base, {**base, "option_label": "A"}]
    result = validate_visual_result(
        _bundle(),
        _raw(
            options=[{"label": "A", "text": ""}, {"label": "B", "text": "乙"}],
            figure_refs=refs[::-1] if reverse else refs,
        ),
        source_order=1,
    )
    assert result["problems"] == []


def test_noncontinuous_text_labels_survive_new_and_existing_question_writes():
    from app.services.questions.publishing import options_for_question
    from app.services.questions.review import _copy_candidate_content

    options = {"options": [{"label": "B", "text": "甲"}, {"label": "D", "text": "乙"}]}
    candidate = SimpleNamespace(
        options_json=options,
        question_type="choice",
        stem_text="题干",
        answer_text="D",
        solution_text="解析",
        formulas=None,
        content_fingerprint="x",
    )
    assert options_for_question(candidate, []) == options
    question = SimpleNamespace()
    _copy_candidate_content(candidate, question, figures=[{"role": "stem", "option_label": "D"}])
    assert question.options_json == options
    assert question.answer_text == "D"


def test_structured_presentation_cleans_wrappers_without_mutating_original():
    options = {
        "options": [
            {"label": "B", "text": "<div>甲</div>"},
            {"label": "D", "text": "```txt\n乙\n```"},
        ]
    }
    result = present_review_content(None, stem_text="题干", options_json=options)
    assert result["option_entries"] == [{"label": "B", "text": "甲"}, {"label": "D", "text": "乙"}]
    assert options["options"][0]["text"] == "<div>甲</div>"


def test_structured_presentation_recovers_source_text_by_explicit_label():
    result = present_review_content(
        "题干\nA. 正确甲\nB. 正确乙",
        options_json={"options": [{"label": "B", "text": "坏乙"}, {"label": "A", "text": "坏甲"}]},
    )
    assert result["option_entries"] == [
        {"label": "B", "text": "正确乙"},
        {"label": "A", "text": "正确甲"},
    ]


@pytest.mark.parametrize(
    "changed",
    [
        {"question_key": "q-other"},
        {"bundle_hash": "cd" * 32},
        {"source_part_id": "p-other"},
        {"source_sha256": "cd" * 32},
    ],
)
def test_current_figure_scope_rejects_foreign_supplement(monkeypatch, changed):
    from app.models import ImportJob, ProcessingArtifact
    from app.services.questions.figure_references import validate_candidate_figure_sources_sync

    job_id, artifact_id = uuid.uuid4(), uuid.uuid4()
    row = SimpleNamespace(
        import_job_id=job_id,
        figures=[{"artifact_id": str(artifact_id), "role": "stem", "option_label": "A"}],
        split_evidence={"question_key": "q1", "bundle_hash": "ab" * 32},
    )
    metadata = {
        "question_key": "q1",
        "bundle_hash": "ab" * 32,
        "source_part_id": "p1",
        "derived_from": "confirmed_part_png",
        "source_sha256": "ef" * 32,
        "rect": [1, 1, 5, 5],
        **changed,
    }
    artifact = SimpleNamespace(
        import_job_id=job_id,
        artifact_type="question_figure",
        artifact_metadata=metadata,
    )

    class _DB:
        def get(self, model, key, **kwargs):
            return (
                SimpleNamespace(id=job_id)
                if model is ImportJob
                else artifact
                if model is ProcessingArtifact
                else None
            )

    monkeypatch.setattr(
        "app.services.questions.source_review.load_current_bundle",
        lambda *a, **kw: {
            "parts": [{"part_id": "p1", "rect": [0, 0, 10, 10], "image_sha256": "ef" * 32}],
            "figure_assets": [],
        },
    )
    with pytest.raises(BusinessError):
        validate_candidate_figure_sources_sync(_DB(), row, row.figures)
