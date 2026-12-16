"""MinerU 新版从整卷解析到两次人工审核的真实 Session 链路。

只替换 MinerU 客户端和模型 HTTP 网关。区域、材料包、精识别、分流和发布都走生产代码。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path

import fitz
import pytest
from sqlalchemy import select

from app.config import settings
from app.models import (
    CandidateStatus,
    File,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
)
from app.services.imports.question_source_bundle import load_confirmed_bundle, read_bundle_materials
from app.services.imports.region_review import (
    bundle_image,
    confirm_regions,
    question_preview,
    region_detail,
    reopen_regions,
    save_regions,
)
from app.services.imports.layout_config import mineru_layout_config
from app.services.imports.layout_labels import V4_INSTRUCTION
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.layout import run_locating_questions
from app.services.imports.stages.mineru import run_mineru
from app.services.imports.stages.route import run_route
from app.services.questions.review import approve_candidate, link_duplicate, update_candidate
from app.services.questions.source_review import content_hash_of
from app.utils.errors import BusinessError, ErrorCode
from tests import conftest
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import TestSessionLocal
from tests.mineru_region_fixtures import (
    ADMIN,
    FakeMinerUClient,
    RecordingGateway,
    confirm_kwargs,
    install_gateway,
    manifest_payload,
    mineru_result,
    seed_region_job,
)


@pytest.fixture
def sessions(committed_case):
    """提供复用共享 NullPool 引擎的同步 sessionmaker，并在每例退出后由 committed_case 清理。"""
    del committed_case
    return conftest._get_sync_session_factory()


def test_visual_pipeline_keeps_old_relations_until_every_review(
    sessions, tmp_path, monkeypatch
):
    """校验视觉流水线在两次审核全部完成前保留旧的题目关联。"""
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    client = FakeMinerUClient(mineru_result(tmp_path))
    with sessions() as session:
        seeded = seed_region_job(session, settings.STORAGE_ROOT)
        job_id = seeded["job_id"]
        run_mineru(session, job_id, client=client)
        job = session.get(ImportJob, job_id)
        assert job.current_stage == ImportJobStage.locating_questions
        assert client.submit_calls == 1 and client.poll_calls == 1
        run_locating_questions(session, job_id)
        session.refresh(job)
        assert job.status is ImportJobStatus.awaiting_region_review, job.error_detail
        assert gateway.vision_calls == 0
        assert gateway.label_calls == 1

        # 新任务默认冻结 v4：证据里的线协议版本、原始分组 payload 与展开后的逐块标签都要真实。
        regions = job.stage_outputs["regions"]
        assert regions["layout_config"]["label_schema_version"] == "question-block-labels-v4"
        labels_artifact = json.loads(_artifact_bytes(session, regions["label_artifact_id"]))
        assert labels_artifact["schema_version"] == "question-block-labels-v4"
        raw = labels_artifact["payload"]
        assert set(raw) == {"schema_version", "questions", "shared_materials", "excluded", "unresolved"}
        assert raw["schema_version"] == "question-block-labels-v4"
        mentioned = {
            block_id
            for question in raw["questions"]
            for ids in question["blocks"].values()
            for block_id in ids
        }
        assert mentioned and set(labels_artifact["labels"]) == mentioned
        assert {row["owner_type"] for row in labels_artifact["labels"].values()} == {"question"}

        first = region_detail(session, job_id, ADMIN)
        # 定位一进入第一次审核，逐题材料就必须已经生成：缺草稿只能是硬错误或无效题
        # 造成的，原因要摆在清单里，不能靠随后一次无改动保存补齐。
        assert first["revision"] == 1
        assert first["hard_errors"] == [], first["hard_errors"]
        assert [question["question_key"] for question in first["questions"] if not question.get("valid")] == []
        hashes = first.get("draft_bundle_hashes") or {}
        assert [key for key in ("q0001", "q0002") if not hashes.get(key)] == []
        assert hashes["q0001"] != hashes["q0002"]
        _confirm(session, job_id, first)
        session.refresh(job)
        assert gateway.vision_calls == 0
        _assert_confirmed_pixels(session, job)

        run_extracting_questions(session, job_id)
        assert gateway.vision_calls == 2
        _assert_visual_matches_bundles(session, job, gateway)
        run_embedding(session, job_id)
        assert gateway.embed_calls == 1
        run_route(session, job_id)
        session.refresh(job)
        candidates = _active_candidates(session, job_id)
        assert [row.status for row in candidates] == [CandidateStatus.review_required] * 2
        assert job.stage_states["routing"]["status"] == "succeeded"
        assert (job.stage_outputs.get("question_review") or {}).get("status") == "pending"
        assert _relations(session, seeded) == _old_relations(seeded)
        assert session.scalar(select(Question).where(Question.stem_text == "第一题题干")) is None
        before_last = None

    async def review():
        nonlocal before_last
        async with TestSessionLocal() as db:
            rows = list(
                (
                    await db.scalars(
                        select(QuestionCandidate)
                        .where(QuestionCandidate.import_job_id == job_id)
                        .order_by(QuestionCandidate.source_order)
                    )
                ).all()
            )
            active = [row for row in rows if row.status is CandidateStatus.review_required]
            first_row, second_row = active
            await approve_candidate(
                db,
                candidate=first_row,
                identity=ADMIN,
                bundle_hash=first_row.split_evidence["bundle_hash"],
                content_hash=first_row.split_evidence["content_hash"],
            )
            await db.commit()
        with sessions() as session:
            before_last = _relations(session, seeded)
            assert before_last == _old_relations(seeded)
        async with TestSessionLocal() as db:
            second_row = await db.get(QuestionCandidate, second_row.id)
            await link_duplicate(
                db,
                candidate=second_row,
                question_id=seeded["old_question_ids"][1],
                identity=ADMIN,
                bundle_hash=second_row.split_evidence["bundle_hash"],
                content_hash=content_hash_of(second_row),
            )
            await db.commit()

    asyncio.run(review())
    with sessions() as session:
        paper = session.get(Paper, seeded["paper_id"])
        assert paper.current_result_job_id == job_id
        assert before_last == _old_relations(seeded)
        linked = {
            row.source_order: row.question_id
            for row in session.scalars(
                select(PaperQuestion).where(PaperQuestion.paper_id == seeded["paper_id"])
            )
        }
        assert linked[2] == seeded["old_question_ids"][1]
        assert linked[1] != seeded["old_question_ids"][0]
        assert set(seeded["old_question_ids"]).issubset(
            set(session.scalars(select(Question.id)).all())
        )
        assert session.scalar(
            select(QuestionEmbedding).where(QuestionEmbedding.question_id == linked[1])
        ) is not None


def test_reopen_reuses_same_material_and_rejects_stale_confirmation(
    sessions, tmp_path, monkeypatch
):
    """校验重新打开复用同一素材，且过期确认被拒绝。"""
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sessions() as session:
        seeded = seed_region_job(session, settings.STORAGE_ROOT)
        job_id = seeded["job_id"]
        mineru = FakeMinerUClient(mineru_result(tmp_path))
        _prepare_confirmed(session, job_id, tmp_path, client=mineru)
        assert gateway.vision_calls == 0
        run_extracting_questions(session, job_id)
        job = session.get(ImportJob, job_id)
        assert job.status is not ImportJobStatus.failed, job.error_detail
        calls_after_extract = gateway.vision_calls
        opened = reopen_regions(session, job_id, job.stage_outputs["regions"]["revision"], ADMIN)
        assert opened["bundle_confirmation"]["active"] is False
        original = _candidate_by_key(session, job_id)
        assert set(original) == {"q0001", "q0002"}
        fingerprints = {
            key: (job.stage_states["extracting_questions"]["questions"][key]["input_fingerprint"])
            for key in original
        }
        hashes = {
            key: value
            for key, value in opened["draft_bundle_hashes"].items()
            if isinstance(value, str)
        }

    async def edit():
        async with TestSessionLocal() as db:
            candidate = await db.get(QuestionCandidate, original["q0001"])
            await update_candidate(
                db, candidate=candidate, values={"stem_text": "人工改过的第一题"}, identity=ADMIN
            )
            await db.commit()

    asyncio.run(edit())
    with sessions() as session:
        detail = region_detail(session, job_id, ADMIN)
        saved = save_regions(
            session, job_id, detail["revision"], manifest_payload(detail), ADMIN
        )
        assert saved["draft_bundle_hashes"] == hashes
        _confirm(session, job_id, saved)
        run_extracting_questions(session, job_id)
        assert gateway.vision_calls == calls_after_extract
        kept = _candidate_by_key(session, job_id)
        assert kept["q0001"] == original["q0001"]
        stem = session.get(QuestionCandidate, kept["q0001"]).stem_text
        assert stem == "人工改过的第一题"
        job = session.get(ImportJob, job_id)
        progress = job.stage_states["extracting_questions"]["questions"]
        assert progress["q0001"]["input_fingerprint"] == fingerprints["q0001"]
        assert progress["q0002"]["input_fingerprint"] == fingerprints["q0002"]

        reopened = reopen_regions(session, job_id, job.stage_outputs["regions"]["revision"], ADMIN)
        second = next(question for question in reopened["questions"] if question["question_key"] == "q0002")
        block_id = second["parts"][0]["block_ids"][0]
        manual = manifest_payload(
            reopened,
            manual_regions=[
                {
                    "manual_id": "manualq2",
                    "page_no": 1,
                    "rect": [90, 470, 520, 680],
                    "role": "question",
                    "reason": "人工收紧第二题有效范围",
                    "owner_type": "question",
                    "owner_key": "q0002",
                    "question_key": "q0002",
                    "replaces_block_ids": [block_id],
                }
            ],
        )
        revised = save_regions(session, job_id, reopened["revision"], manual, ADMIN)
        assert revised["draft_bundle_hashes"]["q0001"] == hashes["q0001"]
        assert revised["draft_bundle_hashes"]["q0002"] != hashes["q0002"]
        stale = dict(revised["draft_bundle_hashes"])
        stale["q0002"] = hashes["q0002"]
        with pytest.raises(BusinessError):
            confirm_regions(
                session,
                job_id,
                revised["revision"],
                [],
                ADMIN,
                **{**confirm_kwargs(revised), "bundle_hashes": stale},
            )
        _confirm(session, job_id, revised)
        run_extracting_questions(session, job_id)
        assert gateway.vision_calls == calls_after_extract + 1
        rerun = _candidate_by_key(session, job_id)
        assert rerun["q0001"] == original["q0001"]
        assert rerun["q0002"] != original["q0002"]
        assert session.get(QuestionCandidate, rerun["q0001"]).stem_text == "人工改过的第一题"
        # T-24：重开、改框只让受影响题失效，整卷 MinerU 解析不能被重新提交。
        assert mineru.submit_calls == 1
        assert mineru.poll_calls == 1
        mineru_state = _mineru_state(session, job_id)
        assert mineru_state["submit_count"] == 1
        assert mineru_state["poll_count"] == 1
        assert [call["action"] for call in mineru_state["external_calls"]] == ["submit"]
    async def reject_stale():
        async with TestSessionLocal() as db:
            rows = (
                await db.scalars(
                    select(QuestionCandidate).where(QuestionCandidate.import_job_id == job_id)
                )
            ).all()
            changed_row = next(
                row
                for row in rows
                if (row.split_evidence or {}).get("question_key") == "q0002"
                and row.status is not CandidateStatus.superseded
            )
            with pytest.raises(BusinessError):
                await approve_candidate(
                    db,
                    candidate=changed_row,
                    identity=ADMIN,
                    bundle_hash=hashes["q0002"],
                    content_hash=changed_row.split_evidence["content_hash"],
                )

    asyncio.run(reject_stale())


def test_tampered_confirmed_png_is_rejected_instead_of_recropped(
    sessions, tmp_path, monkeypatch
):
    """校验被篡改的已确认 PNG 会被拒绝而不是重新裁剪。"""
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sessions() as session:
        seeded = seed_region_job(session, settings.STORAGE_ROOT)
        job = _prepare_confirmed(session, seeded["job_id"], tmp_path)
        bundle = load_confirmed_bundle(session, job, "q0001")
        part = bundle["parts"][0]
        displayed = bundle_image(
            session,
            job.id,
            "q0001",
            part["part_id"],
            ADMIN,
            bundle_hash=bundle["bundle_hash"],
            revision=bundle["region_revision"],
        )
        preview = question_preview(
            session,
            job.id,
            "q0001",
            0,
            ADMIN,
            revision=bundle["region_revision"],
            bundle_hash=bundle["bundle_hash"],
        )
        stored = _artifact_bytes(session, part["image_artifact_id"])
        assert displayed == stored == preview
        assert hashlib.sha256(stored).hexdigest() == part["image_sha256"]
        _assert_png_matches_crop_pdf(session, bundle)
        _artifact_path(session, part["image_artifact_id"]).write_bytes(stored + b"tamper")
        with pytest.raises(BusinessError):
            read_bundle_materials(session, job, bundle)
        with pytest.raises(BusinessError):
            bundle_image(
                session,
                job.id,
                "q0001",
                part["part_id"],
                ADMIN,
                bundle_hash=bundle["bundle_hash"],
                revision=bundle["region_revision"],
            )
        with pytest.raises(BusinessError):
            question_preview(
                session,
                job.id,
                "q0001",
                0,
                ADMIN,
                revision=bundle["region_revision"],
                bundle_hash=bundle["bundle_hash"],
            )


def _prepare_confirmed(
    session, job_id, tmp_path: Path, *, client: FakeMinerUClient | None = None
):
    mineru = FakeMinerUClient(mineru_result(tmp_path)) if client is None else client
    run_mineru(session, job_id, client=mineru)
    run_locating_questions(session, job_id)
    detail = region_detail(session, job_id, ADMIN)
    # 定位发布就要带齐逐题材料：确认不再依赖一次无改动保存。
    assert detail["hard_errors"] == [], detail["hard_errors"]
    hashes = detail.get("draft_bundle_hashes") or {}
    assert [key for key in ("q0001", "q0002") if not hashes.get(key)] == []
    _confirm(session, job_id, detail)
    return session.get(ImportJob, job_id)


def _confirm(session, job_id, detail: dict) -> None:
    accepted = list(detail.get("warning_tokens") or [])
    result = confirm_regions(session, job_id, detail["revision"], accepted, ADMIN, **confirm_kwargs(detail))
    assert result["confirmed"] is True


def _assert_confirmed_pixels(session, job) -> None:
    for key in ("q0001", "q0002"):
        bundle = load_confirmed_bundle(session, job, key)
        _pdf, images = read_bundle_materials(session, job, bundle)
        for index, (part, image) in enumerate(zip(bundle["parts"], images, strict=True)):
            shown = bundle_image(
                session,
                job.id,
                key,
                part["part_id"],
                ADMIN,
                bundle_hash=bundle["bundle_hash"],
                revision=bundle["region_revision"],
            )
            assert shown == image
            assert hashlib.sha256(image).hexdigest() == part["image_sha256"]
            assert question_preview(
                session, job.id, key, index, ADMIN, revision=bundle["region_revision"], bundle_hash=bundle["bundle_hash"]
            ) == image
        _assert_png_matches_crop_pdf(session, bundle)


def _assert_visual_matches_bundles(session, job, gateway: RecordingGateway) -> None:
    assert len(gateway.vision_images) == 2
    for key, images, parts in zip(("q0001", "q0002"), gateway.vision_images, gateway.vision_parts, strict=True):
        bundle = load_confirmed_bundle(session, job, key)
        assert [part["part_id"] for part in bundle["parts"]] == [part_id for part_id, _role in parts]
        assert [part["role"] for part in bundle["parts"]] == [role for _part_id, role in parts]
        assert [hashlib.sha256(image).hexdigest() for image in images] == [
            part["image_sha256"] for part in bundle["parts"]
        ]


def _assert_png_matches_crop_pdf(session, bundle: dict) -> None:
    pdf = _artifact_bytes(session, bundle["crop_pdf_artifact_id"])
    assert hashlib.sha256(pdf).hexdigest() == bundle["crop_pdf_sha256"]
    with fitz.open(stream=pdf, filetype="pdf") as document:
        assert document.page_count == len(bundle["parts"])
        for page, part in zip(document, bundle["parts"], strict=True):
            stored = _artifact_bytes(session, part["image_artifact_id"])
            assert hashlib.sha256(stored).hexdigest() == part["image_sha256"]
            with fitz.open(stream=stored, filetype="png") as image:
                assert image.page_count == 1
                assert image[0].rect.width > 1 and image[0].rect.height > 1
            # insert_image 会按 PNG 分辨率重采样，页 pixmap 与 xref 尺寸不必等于确认 PNG。
            assert len(page.get_images()) == 1
            assert not page.get_text("text").strip()


def _artifact_bytes(session, artifact_id) -> bytes:
    return _artifact_path(session, artifact_id).read_bytes()


def _artifact_path(session, artifact_id) -> Path:
    artifact = session.get(ProcessingArtifact, artifact_id)
    file_rec = session.get(File, artifact.file_id)
    return settings.STORAGE_ROOT / file_rec.storage_key


def _active_candidates(session, job_id):
    return [
        row
        for row in session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        )
        if row.status is CandidateStatus.review_required
    ]


def _candidate_by_key(session, job_id) -> dict[str, object]:
    found = {}
    for row in session.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job_id)):
        if row.status is CandidateStatus.superseded:
            continue
        found[(row.split_evidence or {})["question_key"]] = row.id
    return found


def _frozen_v3_layout_config() -> dict:
    """历史 `question-block-labels-v3` 冻结快照：产品已删除该模板，按历史字段构造字面量。"""
    return {**mineru_layout_config(), "label_schema_version": "question-block-labels-v3"}


def _mineru_state(session, job_id) -> dict:
    """整卷 MinerU 阶段的落库状态：提交/轮询计数必须是持久化事实，不是桩计数。"""

    job = session.get(ImportJob, job_id)
    session.refresh(job)
    return dict(job.stage_states["mineru"])


def _relations(session, seeded) -> tuple:
    paper = session.get(Paper, seeded["paper_id"])
    rows = session.scalars(
        select(PaperQuestion)
        .where(PaperQuestion.paper_id == seeded["paper_id"])
        .order_by(PaperQuestion.source_order)
    ).all()
    return paper.current_result_job_id, [(row.question_id, row.source_order, row.linked_by_job_id) for row in rows]


def _old_relations(seeded) -> tuple:
    return seeded["old_job_id"], [
        (question_id, index, seeded["old_job_id"])
        for index, question_id in enumerate(seeded["old_question_ids"], start=1)
    ]


def test_retired_v3_label_response_never_publishes_a_manifest(sessions, tmp_path, monkeypatch):
    """任务只按 v4 请求；已退役的逐块 v3 响应一律拒绝，不发布区域清单或标签产物。"""
    gateway = RecordingGateway(force_label_schema="question-block-labels-v3")
    install_gateway(monkeypatch, gateway)
    gateway = RecordingGateway(force_label_schema="question-block-labels-v3")
    install_gateway(monkeypatch, gateway)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    client = FakeMinerUClient(mineru_result(tmp_path))
    with sessions() as session:
        seeded = seed_region_job(session, settings.STORAGE_ROOT)
        job_id = seeded["job_id"]
        job = session.get(ImportJob, job_id)
        assert job.stage_inputs["layout_config"]["label_schema_version"] == "question-block-labels-v4"
        assert _frozen_v3_layout_config()["label_schema_version"] == "question-block-labels-v3"
        run_mineru(session, job_id, client=client)
        run_locating_questions(session, job_id)
        session.refresh(job)
        assert job.status is ImportJobStatus.failed
        # 真实原因是响应标签协议不受支持；预算用完只是停止条件，不再覆盖成预算耗尽。
        assert job.error_code == "REGION_LABELS_INVALID"
        assert "标签协议版本不受支持" in job.error_detail["message"]
        assert job.error_detail["retryable"] is False
        assert "regions" not in (job.stage_outputs or {})
        assert session.scalars(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == job_id,
                ProcessingArtifact.artifact_type == "question_block_labels",
            )
        ).all() == []
    # 请求侧一直用任务冻结的 v4 提示词，错版只可能出现在响应侧，且三次预算用尽后不再请求。
    assert gateway.label_calls == 3
    assert gateway.label_instructions == [V4_INSTRUCTION] * 3


def test_frozen_v3_job_fails_closed_before_any_label_request(sessions, tmp_path, monkeypatch):
    """旧 v3 冻结快照到达定位入口即失败关闭：不发标签请求、不发布区域，快照原样保留。"""
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    client = FakeMinerUClient(mineru_result(tmp_path))
    with sessions() as session:
        seeded = seed_region_job(session, settings.STORAGE_ROOT)
        job_id = seeded["job_id"]
        job = session.get(ImportJob, job_id)
        frozen = _frozen_v3_layout_config()
        job.stage_inputs = {**job.stage_inputs, "layout_config": frozen}
        session.commit()
        run_mineru(session, job_id, client=client)
        run_locating_questions(session, job_id)
        session.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert job.error_code == "REGION_LAYOUT_VERSION"
        assert job.stage_inputs["layout_config"] == frozen
        assert "regions" not in (job.stage_outputs or {})
        assert session.scalars(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == job_id,
                ProcessingArtifact.artifact_type == "question_block_labels",
            )
        ).all() == []
    assert gateway.label_calls == 0
    assert gateway.label_instructions == []


def test_db_two_sessions_share_expected_revision_and_only_dispatch_once(
    sessions, tmp_path, monkeypatch
):
    """两个真实 Session 持同一 expected_revision：后到的保存被拒且不覆盖，确认只调度一次。"""

    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sessions() as session:
        seeded = seed_region_job(session, settings.STORAGE_ROOT)
        job_id = seeded["job_id"]
        run_mineru(session, job_id, client=FakeMinerUClient(mineru_result(tmp_path)))
        run_locating_questions(session, job_id)
        job = session.get(ImportJob, job_id)
        assert job.status is ImportJobStatus.awaiting_region_review, job.error_detail
        detail = region_detail(session, job_id, ADMIN)
        assert detail["hard_errors"] == [], detail["hard_errors"]
        expected_revision = detail["revision"]
        block_id = _question_block_id(detail, "q0002")
        winner = manifest_payload(
            detail,
            manual_regions=[_manual_region(block_id, "manual-winner", [90, 470, 520, 680])],
        )
        loser = manifest_payload(
            detail,
            manual_regions=[_manual_region(block_id, "manual-loser", [95, 300, 520, 690])],
        )

    # 两个会话同时打开（各一条连接），都拿着同一个 expected_revision 提交保存。
    with sessions() as first, sessions() as second:
        saved = save_regions(first, job_id, expected_revision, winner, ADMIN)
        assert saved["revision"] == expected_revision + 1
        with pytest.raises(BusinessError) as conflict:
            save_regions(second, job_id, expected_revision, loser, ADMIN)
        assert conflict.value.code is ErrorCode.VERSION_CONFLICT
        # 拒绝原因必须是修订号已被别人推进，不是载荷不合法。
        assert "已被其他人更新" in conflict.value.message

    with sessions() as check:
        stored = region_detail(check, job_id, ADMIN)
        # 失败方既没有推进修订，也没有把自己的框写进清单。
        assert stored["revision"] == expected_revision + 1
        assert [region["manual_id"] for region in stored["manual_regions"]] == ["manual-winner"]
        assert stored["manual_regions"][0]["rect"] == [90.0, 470.0, 520.0, 680.0]
        assert stored["draft_bundle_hashes"] == saved["draft_bundle_hashes"]

    with sessions() as first, sessions() as second:
        current = region_detail(first, job_id, ADMIN)
        accepted = list(current["warning_tokens"])
        dispatched = confirm_regions(
            first, job_id, current["revision"], accepted, ADMIN, **confirm_kwargs(current)
        )
        assert dispatched["dispatched"] is True
        queued = _job_snapshot(first, job_id)
        assert (queued["status"], queued["current_stage"]) == (
            ImportJobStatus.queued.value,
            ImportJobStage.extracting_questions.value,
        )
        repeated = confirm_regions(
            second, job_id, current["revision"], accepted, ADMIN, **confirm_kwargs(current)
        )
        # 重复确认幂等：不再第二次调度识别，也不改写任何任务状态。
        assert repeated["dispatched"] is False
        assert _job_snapshot(second, job_id) == queued
        # 另一会话拿同一修订、不同证据摘要确认：乐观锁拒绝，也不会第二次调度。
        with pytest.raises(BusinessError) as stale:
            confirm_regions(
                second,
                job_id,
                current["revision"],
                accepted,
                ADMIN,
                **{**confirm_kwargs(current), "evidence_hash": "0" * 64},
            )
        assert stale.value.code is ErrorCode.VERSION_CONFLICT
        assert stale.value.message == "证据摘要与当前修订不一致"
        assert _job_snapshot(second, job_id) == queued

    with sessions() as check:
        run_extracting_questions(check, job_id)
        job = check.get(ImportJob, job_id)
        assert job.status is not ImportJobStatus.failed, job.error_detail
    # 一次调度只带来一轮识别：两道题各认一次，没有第二轮。
    assert gateway.vision_calls == 2


def _question_block_id(detail: dict, question_key: str) -> str:
    question = next(item for item in detail["questions"] if item["question_key"] == question_key)
    return question["parts"][0]["block_ids"][0]


def _manual_region(block_id: str, manual_id: str, rect: list[float]) -> dict:
    return {
        "manual_id": manual_id,
        "page_no": 1,
        "rect": rect,
        "role": "question",
        "reason": f"并发保存用例 {manual_id}",
        "owner_type": "question",
        "owner_key": "q0002",
        "question_key": "q0002",
        "replaces_block_ids": [block_id],
    }


def _job_snapshot(session, job_id) -> dict:
    """任务上可观测的调度状态：状态、阶段与已落库的识别进度。"""

    job = session.get(ImportJob, job_id)
    session.refresh(job)
    return json.loads(
        json.dumps(
            {
                "status": job.status.value,
                "current_stage": job.current_stage.value,
                "progress": str(job.progress),
                "stage_states": job.stage_states,
                "stage_outputs": job.stage_outputs,
            },
            sort_keys=True,
            default=str,
        )
    )


@pytest.mark.asyncio
async def test_relocate_reuses_verified_mineru_artifacts_and_skips_to_locating(
    committed_case, db_session, monkeypatch
):
    """mineru-region-v1 relocate 复用已校验 MinerU 产物并跳过解析直达定位。"""
    from copy import deepcopy
    from datetime import datetime, timezone
    import uuid

    from app.api.dependencies import Identity, UserRole
    from app.models import ImportBatch, ImportJobType
    from app.services.imports.artifact_versions import (
        MINERU_ARTIFACT_VERSION,
        STANDARD_PDF_ARTIFACT_VERSION,
    )
    from app.services.imports.mineru_snapshot import (
        mineru_config_snapshot,
        mineru_fingerprint,
    )
    from app.services.imports.recognition import PIPELINE_MINERU_REGION
    from app.services.imports.reprocessing import (
        _load_reusable_mineru_artifacts,
        create_reprocess_job,
    )

    del committed_case
    admin = Identity(user_id=uuid.UUID("00000000-0000-0000-0000-000000000001"), role=UserRole.admin)
    mineru_cfg = mineru_config_snapshot()
    pdf_sha = hashlib.sha256(b"fake-standard-pdf").hexdigest()
    fp = mineru_fingerprint(pdf_sha, mineru_cfg)

    batch = ImportBatch(created_by=admin.user_id, source="local_upload", input_payload={})
    paper = Paper(paper_title="指数函数讲义", source_provider="local_upload")
    db_session.add_all([batch, paper])
    await db_session.flush()

    def make_file(name: str, payload: bytes, ftype: str) -> File:
        return File(
            storage_key=f"test/{uuid.uuid4()}-{name}",
            original_filename=name,
            mime_type="application/octet-stream",
            size_bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
            file_type=ftype,
        )

    f_pdf = make_file("std.pdf", b"fake-standard-pdf", "standard_pdf")
    f_md = make_file("full.md", b"# math", "mineru_markdown")
    f_cl = make_file("content_list.json", b"[]", "mineru_content_list")
    f_layout = make_file("layout.json", b'{"pdf_info":[]}', "mineru_raw_json")
    f_img = make_file("fig1.jpg", b"\xff\xd8\xff\xd9", "mineru_image")
    db_session.add_all([f_pdf, f_md, f_cl, f_layout, f_img])
    await db_session.flush()

    parent = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.failed,
        current_stage=ImportJobStage.locating_questions,
        stage_inputs={
            "pipeline_version": PIPELINE_MINERU_REGION,
            "mineru_config": mineru_cfg,
        },
        stage_states={},
        stage_outputs={},
    )
    db_session.add(parent)
    await db_session.flush()

    art_pdf = ProcessingArtifact(
        import_job_id=parent.id, file_id=f_pdf.id, stage="preparing_pdf",
        artifact_type="standard_pdf", artifact_version=STANDARD_PDF_ARTIFACT_VERSION,
        checksum=f_pdf.sha256, artifact_metadata={"size_bytes": f_pdf.size_bytes},
    )
    art_md = ProcessingArtifact(
        import_job_id=parent.id, file_id=f_md.id, stage="mineru",
        artifact_type="mineru_markdown", artifact_version=MINERU_ARTIFACT_VERSION,
        checksum=f_md.sha256, artifact_metadata={"mineru_fingerprint": fp},
    )
    art_cl = ProcessingArtifact(
        import_job_id=parent.id, file_id=f_cl.id, stage="mineru",
        artifact_type="mineru_content_list", artifact_version=MINERU_ARTIFACT_VERSION,
        checksum=f_cl.sha256, artifact_metadata={"relative_path": "content_list.json"},
    )
    art_layout = ProcessingArtifact(
        import_job_id=parent.id, file_id=f_layout.id, stage="mineru",
        artifact_type="mineru_raw_json", artifact_version=f"{MINERU_ARTIFACT_VERSION}:layout",
        checksum=f_layout.sha256, artifact_metadata={"relative_path": "layout.json"},
    )
    art_img = ProcessingArtifact(
        import_job_id=parent.id, file_id=f_img.id, stage="mineru",
        artifact_type="mineru_image", artifact_version=f"{MINERU_ARTIFACT_VERSION}:img1",
        checksum=f_img.sha256, artifact_metadata={"relative_path": "images/fig1.jpg"},
    )
    db_session.add_all([art_pdf, art_md, art_cl, art_layout, art_img])
    await db_session.flush()

    parent.stage_states = {
        "mineru": {
            "status": "succeeded",
            "progress": 1.0,
            "standard_pdf_checksum": f_pdf.sha256,
            "mineru_fingerprint": fp,
            "batch_id": "mineru-batch-1",
            "quality": {"contract": "mineru-layout-3.4.4-v1"},
            "artifact_ids": {
                "markdown": str(art_md.id),
                "content_list": str(art_cl.id),
                "raw_json": [str(art_layout.id)],
                "images": [str(art_img.id)],
            },
            "finished_at": datetime.now(timezone.utc).isoformat(),
        }
    }
    await db_session.commit()

    mismatched_cfg = deepcopy(mineru_cfg)
    mismatched_cfg["request_parameters"]["model_version"] = "other"
    with pytest.raises(BusinessError):
        await _load_reusable_mineru_artifacts(
            db_session,
            artifact_job=parent,
            standard=art_pdf,
            selection={"mineru_config": mismatched_cfg},
        )

    async def fake_inherit_config(db, inputs, target_pipeline, *, requested_pipeline=None, require_mineru_token=True):
        assert require_mineru_token is False
        return {
            "pipeline_version": PIPELINE_MINERU_REGION,
            "mineru_config": mineru_cfg,
            "configuration_mode": "inherit",
        }

    monkeypatch.setattr("app.services.imports.execution_config.inherit_config", fake_inherit_config)
    child = await create_reprocess_job(
        db_session,
        job_id=parent.id,
        mode="relocate",
        identity=admin,
        pipeline_version=PIPELINE_MINERU_REGION,
        configuration_mode="inherit",
    )
    child_id = child.id
    parent_id = str(parent.id)
    pdf_file_id = str(f_pdf.id)
    pdf_sha = f_pdf.sha256
    art_md_id = str(art_md.id)
    db_session.expire_all()
    persisted = await db_session.get(ImportJob, child_id)
    assert persisted is not None
    assert persisted.current_stage == ImportJobStage.locating_questions
    assert persisted.stage_states["preparing_pdf"]["status"] == "succeeded"
    assert persisted.stage_states["preparing_pdf"]["reused_from_job_id"] == parent_id
    assert persisted.stage_states["mineru"]["status"] == "succeeded"
    assert persisted.stage_states["mineru"]["reused_from_job_id"] == parent_id
    assert persisted.stage_states["mineru"]["mineru_fingerprint"] == fp
    assert persisted.stage_inputs["source_job_id"] == parent_id
    assert persisted.stage_inputs["standard_file_id"] == pdf_file_id
    assert persisted.stage_outputs["mineru"]["markdown"] != art_md_id
    assert len(persisted.stage_outputs["mineru"]["raw_json"]) == 1
    assert len(persisted.stage_outputs["mineru"]["images"]) == 1
    assert persisted.stage_outputs["preparing_pdf"]["checksum"] == pdf_sha
