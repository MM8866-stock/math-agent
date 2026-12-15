"""Task 5 服务验收：保存、所有权隔离、快照读取与审计。

验收依据 `.superpowers/sdd/2026-11-06-smart-paper-composer/task-5-brief.md`：
- 保存/读取/列表先以 paper.id + actor.user_id 查父卷，其他 user、admin 与不存在 UUID 同为 404；
- 未授权请求必须在读取私有文件前返回，本人另一卷的 item/figure 不可拼接；
- 保存核固定快照与当前源，源删除/改题/私有图字节被替换一律冲突，不静默删题；
- 保存成功只写 1 条 saved 审计，审计不含标题/题文/磁盘路径；同载荷重放幂等，改标题/摘要冲突；
- 保存后删除受控原题与来源文件，已保存试卷的全部题文与两来源 PNG 字节保持不变；
- list 仅 saved、按 saved_at DESC, id DESC，owner 隔离并严格校验分页；
- detail 的 source_available 只反映源是否仍实时存在，正文仍来自快照。

本文件使用真实数据库夹具（``clean_business_tables`` + ``db_session``）与真实磁盘目录；
并发用例使用真实连接与 ``asyncio.Barrier``/事件同步，不使用 sleep。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete, func, select, text, update

from app.auth.identity import Identity, UserRole
from app.models import (
    ComposedPaper,
    ComposedPaperItem,
    ComposerResource,
    ComposerSnapshot,
    ComposerSnapshotFigure,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    ProcessingArtifact,
    Question,
    QuestionFigureReference,
    QuestionQuality,
    QuestionType,
)
from app.schemas.paper_composer import SaveInput
from app.services.paper_composer.papers import (
    list_papers,
    paper_detail,
    read_figure,
    save_preview,
)
from app.services.paper_composer.previews import RESOURCE_LOCK_KEY
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TestSessionLocal, USER_ID
from tests.paper_composer_support import (
    build_body,
    delete_questions,
    fetch_audits,
    fetch_paper,
    fetch_receipt,
    mark_paper_expired,
    real_png,
    seed_question,
    seed_question_with_figures,
    sha256_hex,
)

TITLE = "2026 上海高考数学模拟卷"
MIB = 1024 * 1024


# --------------------------------------------------------------------------- #
# 私有 helper：只在需要「同一题同时含 stem/solution 两来源题图」时使用，
# 共享 seed 只生成 stem 图，不修改 Task 4 的 tests/paper_composer_support.py。
# --------------------------------------------------------------------------- #
async def _seed_two_source_figures(*, root: Path, fingerprint: str | None = None) -> uuid.UUID:
    async with TestSessionLocal() as db:
        batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
        paper = Paper(
            paper_title=TITLE,
            source_provider="local_upload",
            exam_year=2026,
            region="上海",
            exam_type="模拟",
        )
        db.add_all([batch, paper])
        await db.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.succeeded,
        )
        db.add(job)
        await db.flush()

        bundle_hash = sha256_hex(f"bundle-{uuid.uuid4().hex}")
        question_key = f"q-{uuid.uuid4().hex[:8]}"
        refs: list[QuestionFigureReference] = []
        for position, role in enumerate(("stem", "solution")):
            raw = real_png(color=(30 + position * 20, 40, 50))
            digest = sha256_hex(raw)
            storage_key = f"artifacts/{uuid.uuid4().hex}.png"
            path = root / storage_key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw)
            file_record = File(
                storage_key=storage_key,
                original_filename=f"{role}.png",
                mime_type="image/png",
                size_bytes=len(raw),
                sha256=digest,
                file_type="artifact",
            )
            db.add(file_record)
            await db.flush()
            artifact = ProcessingArtifact(
                import_job_id=job.id,
                file_id=file_record.id,
                stage=ImportJobStage.mineru if role == "stem" else ImportJobStage.extracting_questions,
                artifact_type="mineru_image" if role == "stem" else "question_figure",
                artifact_version=f"v-{uuid.uuid4().hex}",
                checksum=digest,
                artifact_metadata=(
                    None
                    if role == "stem"
                    else {
                        "question_key": question_key,
                        "figure_id": f"figure-{position}",
                        "source_part_id": f"p{position + 1:02d}",
                        "page_no": 1,
                        "rect": [0, 0, 10, 10],
                        "kind": "figure",
                        "source_sha256": digest,
                        "bundle_hash": bundle_hash,
                        "derived_from": "confirmed_part_png",
                    }
                ),
            )
            db.add(artifact)
            await db.flush()
            refs.append(
                QuestionFigureReference(
                    question_id=uuid.uuid4(),
                    position=position,
                    artifact_id=artifact.id,
                    path=f"images/{role}.png",
                    role=role,
                    option_label=None,
                )
            )

        stem = f"含两来源题图 {uuid.uuid4().hex[:8]}：求图中阴影面积。"
        question = Question(
            question_type=QuestionType.choice,
            stem_text=stem,
            options_json={"A": "1", "B": "2"},
            answer_text="1",
            solution_text="按图计算。",
            formulas=None,
            content_provenance={"provider": "test", "page": 1},
            content_fingerprint=fingerprint or sha256_hex(stem),
            subject="math",
            stage="high_school",
            grade="grade_10",
            quality_status=QuestionQuality.active,
            figures=None,
            created_by_job_id=job.id,
        )
        db.add(question)
        await db.flush()
        for ref in refs:
            ref.question_id = question.id
        db.add_all(refs)
        await db.flush()
        question_id = question.id
        await db.commit()
    return question_id


async def _save(
    paper_id: uuid.UUID | str,
    *,
    actor: Identity,
    storage_root: Path,
    preview_hash: str,
    title: str = TITLE,
):
    async with TestSessionLocal() as db:
        return await save_preview(
            db,
            actor=actor,
            paper_id=uuid.UUID(str(paper_id)),
            body=SaveInput(title=title, preview_hash=preview_hash),
            storage_root=storage_root,
        )


async def _list(actor: Identity, *, page: int = 1, page_size: int = 20):
    async with TestSessionLocal() as db:
        return await list_papers(db, actor=actor, page=page, page_size=page_size)


async def _detail(actor: Identity, paper_id: uuid.UUID | str, *, state: str = "preview"):
    async with TestSessionLocal() as db:
        return await paper_detail(db, actor=actor, paper_id=uuid.UUID(str(paper_id)), state=state)


async def _read_figure(
    actor: Identity,
    *,
    paper_id: uuid.UUID | str,
    item_id: uuid.UUID | str,
    figure_id: uuid.UUID | str,
    state: str,
    storage_root: Path,
) -> tuple[bytes, str]:
    async with TestSessionLocal() as db:
        return await read_figure(
            db,
            actor=actor,
            paper_id=uuid.UUID(str(paper_id)),
            item_id=uuid.UUID(str(item_id)),
            figure_id=uuid.UUID(str(figure_id)),
            state=state,
            storage_root=storage_root,
        )


def _figure_ids(view: dict[str, Any] | Any) -> list[uuid.UUID]:
    payload = view if isinstance(view, dict) else view.model_dump(mode="json")
    return [
        uuid.UUID(figure["artifact_id"])
        for item in payload["items"]
        for figure in item["snapshot"]["figures"]
    ]


async def _snapshot_payloads(paper_id: uuid.UUID | str) -> dict[str, dict[str, Any]]:
    async with TestSessionLocal() as db:
        rows = (
            await db.execute(
                select(ComposerSnapshot.id, ComposerSnapshot.payload)
                .join(ComposedPaperItem, ComposedPaperItem.snapshot_id == ComposerSnapshot.id)
                .where(ComposedPaperItem.paper_id == uuid.UUID(str(paper_id)))
            )
        ).all()
        return {str(snapshot_id): payload for snapshot_id, payload in rows}


async def _resource_rows(paper_id: uuid.UUID | str) -> list[ComposerResource]:
    async with TestSessionLocal() as db:
        return (
            await db.scalars(
                select(ComposerResource)
                .join(ComposerSnapshotFigure, ComposerSnapshotFigure.resource_id == ComposerResource.id)
                .join(ComposerSnapshot, ComposerSnapshot.id == ComposerSnapshotFigure.snapshot_id)
                .join(ComposedPaperItem, ComposedPaperItem.snapshot_id == ComposerSnapshot.id)
                .where(ComposedPaperItem.paper_id == uuid.UUID(str(paper_id)))
                .order_by(ComposerSnapshotFigure.position)
            )
        ).all()


async def _source_files(question_id: uuid.UUID | str) -> list[tuple[int, str]]:
    async with TestSessionLocal() as db:
        rows = (
            await db.execute(
                select(QuestionFigureReference.position, File.storage_key)
                .join(ProcessingArtifact, ProcessingArtifact.id == QuestionFigureReference.artifact_id)
                .join(File, File.id == ProcessingArtifact.file_id)
                .where(QuestionFigureReference.question_id == uuid.UUID(str(question_id)))
                .order_by(QuestionFigureReference.position)
            )
        ).all()
        return [(position, storage_key) for position, storage_key in rows]


async def _saved_audits(paper_id: uuid.UUID | str) -> list[dict[str, Any]]:
    return [
        audit
        for audit in await fetch_audits(uuid.UUID(str(paper_id)))
        if audit["action"] == "saved"
    ]


def _expect_code(exc_info: pytest.ExceptionInfo[BusinessError], code: ErrorCode) -> None:
    assert exc_info.value.code is code or exc_info.value.code == code, (
        f"期望 {code}，实际 {exc_info.value.code}: {exc_info.value.message}"
    )


# --------------------------------------------------------------------------- #
# 所有权与状态隔离
# --------------------------------------------------------------------------- #
async def test_other_user_admin_and_unknown_paper_are_all_not_found(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """非 owner（含 admin）与不存在 UUID 必须同为 RESOURCE_NOT_FOUND，admin 无旁路。"""

    await seed_question()
    preview = await generate_in_test_db(build_body(choice=1))
    paper_id = preview["preview"]["id"]
    preview_hash = preview["preview"]["preview_hash"]

    for intruder in (
        Identity(user_id=uuid.uuid4(), role=UserRole.user),
        Identity(user_id=uuid.uuid4(), role=UserRole.admin),
    ):
        with pytest.raises(BusinessError) as excinfo:
            await _save(
                paper_id,
                actor=intruder,
                storage_root=composer_storage_root,
                preview_hash=preview_hash,
            )
        _expect_code(excinfo, ErrorCode.RESOURCE_NOT_FOUND)

        with pytest.raises(BusinessError) as excinfo:
            await _detail(intruder, paper_id, state="preview")
        _expect_code(excinfo, ErrorCode.RESOURCE_NOT_FOUND)

    with pytest.raises(BusinessError) as excinfo:
        await _save(
            uuid.uuid4(),
            actor=composer_actor,
            storage_root=composer_storage_root,
            preview_hash=preview_hash,
        )
    _expect_code(excinfo, ErrorCode.RESOURCE_NOT_FOUND)

    assert (await fetch_paper(paper_id))["state"] == "preview"
    assert await _saved_audits(paper_id) == []


async def test_state_mismatch_is_not_found(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """state 参数与父卷实际状态不符时按 404 处理，不泄露存在性。"""

    await seed_question()
    preview = await generate_in_test_db(build_body(choice=1))
    paper_id = preview["preview"]["id"]

    with pytest.raises(BusinessError) as excinfo:
        await _detail(composer_actor, paper_id, state="saved")
    _expect_code(excinfo, ErrorCode.RESOURCE_NOT_FOUND)

    saved = await _save(
        paper_id,
        actor=composer_actor,
        storage_root=composer_storage_root,
        preview_hash=preview["preview"]["preview_hash"],
    )
    assert saved.state == "saved"

    with pytest.raises(BusinessError) as excinfo:
        await _detail(composer_actor, paper_id, state="preview")
    _expect_code(excinfo, ErrorCode.RESOURCE_NOT_FOUND)


async def test_unauthorized_read_is_rejected_before_touching_private_bytes(
    generate_in_test_db, composer_actor, composer_storage_root, monkeypatch
) -> None:
    """越权读图必须在文件读取前返回 404；一旦读盘就说明鉴权顺序错误。"""

    other = Identity(user_id=uuid.uuid4(), role=UserRole.admin)

    # 私有题图需要含图题；owner 自己生成，读取方换成 admin 越权。
    await seed_question_with_figures(1, root=composer_storage_root)
    with_figure = await generate_in_test_db(build_body(choice=1))
    paper_id = with_figure["preview"]["id"]
    item_id = with_figure["preview"]["items"][0]["id"]
    figure_id = _figure_ids(with_figure["preview"])[0]

    def _boom(**_kwargs: Any) -> bytes:
        raise AssertionError("未授权请求不得读取私有题图字节")

    monkeypatch.setattr("app.services.paper_composer.papers.read_storage_bytes", _boom)

    with pytest.raises(BusinessError) as excinfo:
        await _read_figure(
            other,
            paper_id=paper_id,
            item_id=item_id,
            figure_id=figure_id,
            state="preview",
            storage_root=composer_storage_root,
        )
    _expect_code(excinfo, ErrorCode.RESOURCE_NOT_FOUND)


async def test_item_and_figure_from_another_paper_cannot_be_stitched(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """本人另一卷的 item/figure 不能拼到当前 paper 上，逐层校验都必须 404。"""

    await seed_question_with_figures(1, root=composer_storage_root)
    first = await generate_in_test_db(build_body(choice=1))
    first_paper = first["preview"]["id"]
    first_item = first["preview"]["items"][0]["id"]
    first_figure = _figure_ids(first["preview"])[0]

    await seed_question(question_type="subjective")
    second = await generate_in_test_db(build_body(subjective=1))
    second_paper = second["preview"]["id"]
    second_item = second["preview"]["items"][0]["id"]

    with pytest.raises(BusinessError) as excinfo:
        await _read_figure(
            composer_actor,
            paper_id=first_paper,
            item_id=second_item,
            figure_id=first_figure,
            state="preview",
            storage_root=composer_storage_root,
        )
    _expect_code(excinfo, ErrorCode.RESOURCE_NOT_FOUND)

    with pytest.raises(BusinessError) as excinfo:
        await _read_figure(
            composer_actor,
            paper_id=second_paper,
            item_id=second_item,
            figure_id=first_figure,
            state="preview",
            storage_root=composer_storage_root,
        )
    _expect_code(excinfo, ErrorCode.RESOURCE_NOT_FOUND)

    with pytest.raises(BusinessError) as excinfo:
        await _read_figure(
            composer_actor,
            paper_id=second_paper,
            item_id=first_item,
            figure_id=first_figure,
            state="preview",
            storage_root=composer_storage_root,
        )
    _expect_code(excinfo, ErrorCode.RESOURCE_NOT_FOUND)


# --------------------------------------------------------------------------- #
# 保存：快照冻结、审计与幂等
# --------------------------------------------------------------------------- #
async def test_save_freezes_snapshot_and_writes_one_audit(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """保存后题文/选项/两来源 PNG 元数据与 preview_hash 不变，只追加 1 条无正文审计。"""

    await _seed_two_source_figures(root=composer_storage_root)
    body = build_body(choice=1)
    generated = await generate_in_test_db(body)
    paper_id = generated["preview"]["id"]
    preview_hash = generated["preview"]["preview_hash"]
    before_payloads = await _snapshot_payloads(paper_id)
    before_resources = await _resource_rows(paper_id)
    assert len(before_payloads) == 1
    receipt_before = await fetch_receipt(USER_ID, body["request_key"])

    saved = await _save(
        paper_id,
        actor=composer_actor,
        storage_root=composer_storage_root,
        preview_hash=preview_hash,
    )

    assert saved.state == "saved"
    assert saved.title == TITLE
    assert saved.saved_at is not None
    assert saved.preview_hash == preview_hash
    # 回执原 expires_at 原样留存；卷本身允许清 NULL 表示永久保存。
    receipt_after = await fetch_receipt(USER_ID, body["request_key"])
    assert receipt_after["expires_at"] == receipt_before["expires_at"]
    if saved.expires_at is not None:
        assert saved.expires_at == receipt_before["expires_at"]

    assert await _snapshot_payloads(paper_id) == before_payloads
    after_resources = await _resource_rows(paper_id)
    assert [(r.id, r.sha256, r.size_bytes) for r in after_resources] == [
        (r.id, r.sha256, r.size_bytes) for r in before_resources
    ]

    audits = await _saved_audits(paper_id)
    assert len(audits) == 1
    audit = audits[0]
    assert audit["entity_type"] == "composed_paper"
    assert set(audit["summary"]) == {"preview_hash", "counts"}
    assert audit["summary"]["preview_hash"] == preview_hash
    assert str(audit["context"]["paper_id"]) == str(paper_id)

    # 审计不得出现标题、题文、磁盘路径或凭证。
    serialized = repr(audit)
    for forbidden in (TITLE, "求图中阴影面积", "artifacts/", "composer/", str(composer_storage_root)):
        assert forbidden not in serialized


async def test_save_replay_with_same_payload_is_idempotent(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """同标题同摘要重放返回原结果，不重复审计、不改 saved_at。"""

    await seed_question()
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    preview_hash = generated["preview"]["preview_hash"]

    first = await _save(
        paper_id, actor=composer_actor, storage_root=composer_storage_root, preview_hash=preview_hash
    )
    second = await _save(
        paper_id, actor=composer_actor, storage_root=composer_storage_root, preview_hash=preview_hash
    )

    assert second.model_dump(mode="json") == first.model_dump(mode="json")
    assert len(await _saved_audits(paper_id)) == 1


async def test_save_replay_with_different_title_or_hash_conflicts(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """saved 后换标题或换摘要必须 IDEMPOTENCY_CONFLICT，且原卷不被改名。"""

    await seed_question()
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    preview_hash = generated["preview"]["preview_hash"]
    await _save(paper_id, actor=composer_actor, storage_root=composer_storage_root, preview_hash=preview_hash)

    with pytest.raises(BusinessError) as excinfo:
        await _save(
            paper_id,
            actor=composer_actor,
            storage_root=composer_storage_root,
            preview_hash=preview_hash,
            title="另一个标题",
        )
    _expect_code(excinfo, ErrorCode.IDEMPOTENCY_CONFLICT)

    with pytest.raises(BusinessError) as excinfo:
        await _save(
            paper_id,
            actor=composer_actor,
            storage_root=composer_storage_root,
            preview_hash="0" * 64,
        )
    _expect_code(excinfo, ErrorCode.IDEMPOTENCY_CONFLICT)

    row = await fetch_paper(paper_id)
    assert row["title"] == TITLE
    assert len(await _saved_audits(paper_id)) == 1


async def test_expired_preview_cannot_be_saved(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """preview 到期后保存返回 SNAPSHOT_EXPIRED，不写审计、不改状态。"""

    await seed_question()
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    await mark_paper_expired(paper_id)

    with pytest.raises(BusinessError) as excinfo:
        await _save(
            paper_id,
            actor=composer_actor,
            storage_root=composer_storage_root,
            preview_hash=generated["preview"]["preview_hash"],
        )
    _expect_code(excinfo, ErrorCode.SNAPSHOT_EXPIRED)
    assert (await fetch_paper(paper_id))["state"] == "preview"
    assert await _saved_audits(paper_id) == []


async def test_deleted_or_changed_source_blocks_save_without_audit(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """生成后源题被删或题干被改都必须 VERSION_CONFLICT，不静默删题、不写审计。"""

    deleted_id = await seed_question()
    deleted_paper = await generate_in_test_db(build_body(choice=1))
    await delete_questions([deleted_id])
    with pytest.raises(BusinessError) as excinfo:
        await _save(
            deleted_paper["preview"]["id"],
            actor=composer_actor,
            storage_root=composer_storage_root,
            preview_hash=deleted_paper["preview"]["preview_hash"],
        )
    _expect_code(excinfo, ErrorCode.VERSION_CONFLICT)
    assert await _saved_audits(deleted_paper["preview"]["id"]) == []

    changed_id = await seed_question()
    changed_paper = await generate_in_test_db(build_body(choice=1))
    async with TestSessionLocal() as db:
        await db.execute(
            update(Question).where(Question.id == changed_id).values(stem_text="被并发修改后的题干")
        )
        await db.commit()
    with pytest.raises(BusinessError) as excinfo:
        await _save(
            changed_paper["preview"]["id"],
            actor=composer_actor,
            storage_root=composer_storage_root,
            preview_hash=changed_paper["preview"]["preview_hash"],
        )
    _expect_code(excinfo, ErrorCode.VERSION_CONFLICT)
    assert await _saved_audits(changed_paper["preview"]["id"]) == []


async def test_replaced_private_resource_bytes_block_save(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """DB 元数据未变但私有 PNG 字节被替换时必须拒保存，不信 DB 的 sha/size。"""

    await seed_question_with_figures(1, root=composer_storage_root)
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    resources = await _resource_rows(paper_id)
    assert len(resources) == 1

    forged = real_png(width=2, height=2, color=(0, 255, 0))
    (composer_storage_root / resources[0].storage_key).write_bytes(forged)

    with pytest.raises(BusinessError) as excinfo:
        await _save(
            paper_id,
            actor=composer_actor,
            storage_root=composer_storage_root,
            preview_hash=generated["preview"]["preview_hash"],
        )
    _expect_code(excinfo, ErrorCode.VERSION_CONFLICT)
    assert await _saved_audits(paper_id) == []


async def test_original_figure_bytes_changed_on_disk_block_save(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """原图磁盘字节被改而 DB 元数据未变：保存仍须 VERSION_CONFLICT。"""

    question_id = await seed_question_with_figures(1, root=composer_storage_root)
    # 健康基线：同一管道在未改动时可正常保存，排除“全局必冲突”的假通过。
    control = await generate_in_test_db(build_body(choice=1))
    control_saved = await _save(
        control["preview"]["id"],
        actor=composer_actor,
        storage_root=composer_storage_root,
        preview_hash=control["preview"]["preview_hash"],
    )
    assert control_saved.state == "saved"

    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]

    sources = await _source_files(question_id)
    assert len(sources) == 1
    _, storage_key = sources[0]
    (composer_storage_root / storage_key).write_bytes(real_png(width=3, height=3, color=(1, 2, 3)))

    with pytest.raises(BusinessError) as excinfo:
        await _save(
            paper_id,
            actor=composer_actor,
            storage_root=composer_storage_root,
            preview_hash=generated["preview"]["preview_hash"],
        )
    _expect_code(excinfo, ErrorCode.VERSION_CONFLICT)
    assert await _saved_audits(paper_id) == []


async def test_resource_declaration_must_match_locked_original(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """私有 resource 行声明的 sha 与来源 File 不一致时拒保存，不能只信自身声明。"""

    await seed_question_with_figures(1, root=composer_storage_root)
    control = await generate_in_test_db(build_body(choice=1))
    control_saved = await _save(
        control["preview"]["id"],
        actor=composer_actor,
        storage_root=composer_storage_root,
        preview_hash=control["preview"]["preview_hash"],
    )
    assert control_saved.state == "saved"

    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    resources = await _resource_rows(paper_id)
    assert len(resources) == 1

    forged_digest = sha256_hex(real_png(width=5, height=5, color=(7, 7, 7)))
    async with TestSessionLocal() as db:
        await db.execute(
            update(ComposerResource)
            .where(ComposerResource.id == resources[0].id)
            .values(sha256=forged_digest)
        )
        await db.commit()

    with pytest.raises(BusinessError) as excinfo:
        await _save(
            paper_id,
            actor=composer_actor,
            storage_root=composer_storage_root,
            preview_hash=generated["preview"]["preview_hash"],
        )
    _expect_code(excinfo, ErrorCode.VERSION_CONFLICT)
    assert await _saved_audits(paper_id) == []


async def test_snapshot_payload_figure_mismatch_blocks_save(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """快照 payload 的 figure 声明与关系表不一致时拒保存。"""

    await seed_question_with_figures(1, root=composer_storage_root)
    control = await generate_in_test_db(build_body(choice=1))
    control_saved = await _save(
        control["preview"]["id"],
        actor=composer_actor,
        storage_root=composer_storage_root,
        preview_hash=control["preview"]["preview_hash"],
    )
    assert control_saved.state == "saved"

    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]

    payloads = await _snapshot_payloads(paper_id)
    assert len(payloads) == 1
    snapshot_id, payload = next(iter(payloads.items()))
    payload["figures"][0]["path"] = "题图 9"
    async with TestSessionLocal() as db:
        await db.execute(
            update(ComposerSnapshot)
            .where(ComposerSnapshot.id == uuid.UUID(snapshot_id))
            .values(payload=payload)
        )
        await db.commit()

    with pytest.raises(BusinessError) as excinfo:
        await _save(
            paper_id,
            actor=composer_actor,
            storage_root=composer_storage_root,
            preview_hash=generated["preview"]["preview_hash"],
        )
    _expect_code(excinfo, ErrorCode.VERSION_CONFLICT)
    assert await _saved_audits(paper_id) == []


async def test_question_figure_artifact_metadata_is_read_from_model(
    clean_business_tables,
    composer_storage_root,
) -> None:
    """has_verified_stem 必须读取 ProcessingArtifact.artifact_metadata（属性名回归）。"""

    from app.services.paper_composer.eligibility import has_verified_stem

    question_id = await _seed_two_source_figures(root=composer_storage_root)
    async with TestSessionLocal() as db:
        question = await db.get(Question, question_id)
        assert await has_verified_stem(db, question) is True

    async with TestSessionLocal() as db:
        artifact = (
            await db.scalars(
                select(ProcessingArtifact)
                .join(
                    QuestionFigureReference,
                    QuestionFigureReference.artifact_id == ProcessingArtifact.id,
                )
                .where(
                    QuestionFigureReference.question_id == question_id,
                    ProcessingArtifact.artifact_type == "question_figure",
                )
            )
        ).one()
        artifact.artifact_metadata = {
            **(artifact.artifact_metadata or {}),
            "derived_from": "uncontrolled_source",
        }
        await db.commit()

    async with TestSessionLocal() as db:
        question = await db.get(Question, question_id)
        with pytest.raises(BusinessError):
            await has_verified_stem(db, question)


async def test_save_waits_for_shared_resource_lock(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """保存与生成/GC 共用资源锁：锁被占用时保存阻塞，释放后才提交。"""

    await seed_question_with_figures(1, root=composer_storage_root)
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = uuid.UUID(generated["preview"]["id"])
    preview_hash = generated["preview"]["preview_hash"]

    async with TestSessionLocal() as holder:
        await holder.execute(select(func.pg_advisory_xact_lock(RESOURCE_LOCK_KEY)))
        task = asyncio.create_task(
            _save(
                paper_id,
                actor=composer_actor,
                storage_root=composer_storage_root,
                preview_hash=preview_hash,
            )
        )
        try:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=0.2)
            assert not task.done()
        finally:
            await holder.rollback()

    view = await asyncio.wait_for(task, timeout=10)
    assert view.state == "saved"
    assert len(await _saved_audits(paper_id)) == 1


# --------------------------------------------------------------------------- #
# 保存后内容独立于源
# --------------------------------------------------------------------------- #
async def test_saved_paper_keeps_every_byte_after_sources_deleted(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """删除原题/File/artifact/job 后，saved 的题文与两来源 PNG 字节完全不变。"""

    question_id = await _seed_two_source_figures(root=composer_storage_root)
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    preview_hash = generated["preview"]["preview_hash"]
    saved = await _save(
        paper_id, actor=composer_actor, storage_root=composer_storage_root, preview_hash=preview_hash
    )

    items = saved.items
    assert len(items) == 1
    payload_before = items[0].snapshot
    figures = payload_before["figures"]
    assert {figure["role"] for figure in figures} == {"stem", "solution"}
    resource_bytes = {}
    for figure in figures:
        raw, mime = await _read_figure(
            composer_actor,
            paper_id=paper_id,
            item_id=items[0].id,
            figure_id=figure["artifact_id"],
            state="saved",
            storage_root=composer_storage_root,
        )
        assert mime == "image/png"
        resource_bytes[figure["artifact_id"]] = raw

    async with TestSessionLocal() as db:
        refs = (
            await db.scalars(
                select(QuestionFigureReference).where(
                    QuestionFigureReference.question_id == question_id
                )
            )
        ).all()
        artifacts = (
            await db.scalars(
                select(ProcessingArtifact).where(
                    ProcessingArtifact.id.in_([ref.artifact_id for ref in refs])
                )
            )
        ).all()
        file_ids = [artifact.file_id for artifact in artifacts]
        job_ids = {artifact.import_job_id for artifact in artifacts}
        await db.execute(delete(Question).where(Question.id == question_id))
        await db.execute(
            delete(ProcessingArtifact).where(
                ProcessingArtifact.id.in_([artifact.id for artifact in artifacts])
            )
        )
        await db.execute(delete(File).where(File.id.in_(file_ids)))
        await db.execute(delete(ImportJob).where(ImportJob.id.in_(job_ids)))
        await db.commit()

    detail = await _detail(composer_actor, paper_id, state="saved")
    assert detail.items[0].snapshot == payload_before
    assert detail.items[0].source_available is False
    for figure in figures:
        raw, mime = await _read_figure(
            composer_actor,
            paper_id=paper_id,
            item_id=detail.items[0].id,
            figure_id=figure["artifact_id"],
            state="saved",
            storage_root=composer_storage_root,
        )
        assert mime == "image/png"
        assert raw == resource_bytes[figure["artifact_id"]]

    # 源删除后同载荷重放仍返回固定结果，不因源消失报错或重复审计；
    # 唯一允许变化的是实时可用性标记，快照/图/hash/审计都必须与首次保存一致。
    replay = await _save(
        paper_id, actor=composer_actor, storage_root=composer_storage_root, preview_hash=preview_hash
    )
    assert replay.state == "saved"
    assert replay.preview_hash == saved.preview_hash == preview_hash
    assert replay.title == saved.title
    assert replay.saved_at == saved.saved_at
    assert replay.expires_at == saved.expires_at
    assert replay.items[0].id == items[0].id
    assert replay.items[0].snapshot == payload_before
    assert replay.items[0].source_available is False
    for figure in figures:
        raw, mime = await _read_figure(
            composer_actor,
            paper_id=paper_id,
            item_id=replay.items[0].id,
            figure_id=figure["artifact_id"],
            state="saved",
            storage_root=composer_storage_root,
        )
        assert mime == "image/png"
        assert raw == resource_bytes[figure["artifact_id"]]
    assert len(await _saved_audits(paper_id)) == 1


async def test_read_figure_rejects_tampered_or_non_bitmap_bytes(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """私有题图按实际 sha/size/MIME/解码校验；坏字节只报业务错误，不泄露路径。"""

    await seed_question_with_figures(1, root=composer_storage_root)
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    item_id = generated["preview"]["items"][0]["id"]
    figure_id = _figure_ids(generated["preview"])[0]
    resource = (await _resource_rows(paper_id))[0]

    raw, mime = await _read_figure(
        composer_actor,
        paper_id=paper_id,
        item_id=item_id,
        figure_id=figure_id,
        state="preview",
        storage_root=composer_storage_root,
    )
    assert mime == "image/png"
    assert raw.startswith(b"\x89PNG\r\n\x1a\n")

    path = composer_storage_root / resource.storage_key
    path.write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>")
    with pytest.raises(BusinessError) as excinfo:
        await _read_figure(
            composer_actor,
            paper_id=paper_id,
            item_id=item_id,
            figure_id=figure_id,
            state="preview",
            storage_root=composer_storage_root,
        )
    assert resource.storage_key not in str(excinfo.value)
    assert str(composer_storage_root) not in str(excinfo.value)

    # 截断的真实 PNG 同样被拒。
    path.write_bytes(real_png()[:-8])
    with pytest.raises(BusinessError):
        await _read_figure(
            composer_actor,
            paper_id=paper_id,
            item_id=item_id,
            figure_id=figure_id,
            state="preview",
            storage_root=composer_storage_root,
        )


# --------------------------------------------------------------------------- #
# 列表与详情
# --------------------------------------------------------------------------- #
async def test_list_only_saved_owner_scoped_and_stably_ordered(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """list 仅返回本人 saved，按 saved_at DESC,id DESC 稳定分页并带 total。"""

    await seed_question()
    saved_ids: list[uuid.UUID] = []
    for index in range(3):
        generated = await generate_in_test_db(build_body(choice=1))
        paper_id = generated["preview"]["id"]
        await _save(
            paper_id,
            actor=composer_actor,
            storage_root=composer_storage_root,
            preview_hash=generated["preview"]["preview_hash"],
        )
        saved_ids.append(uuid.UUID(paper_id))

    preview = await generate_in_test_db(build_body(choice=1))

    other = Identity(user_id=uuid.uuid4(), role=UserRole.user)
    other_preview = await generate_in_test_db(build_body(choice=1), actor=other)
    await _save(
        other_preview["preview"]["id"],
        actor=other,
        storage_root=composer_storage_root,
        preview_hash=other_preview["preview"]["preview_hash"],
    )

    # 固定 saved_at 以断言排序契约，不依赖真实时钟先后。
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    async with TestSessionLocal() as db:
        for offset, paper_id in enumerate(saved_ids):
            await db.execute(
                update(ComposedPaper)
                .where(ComposedPaper.id == paper_id)
                .values(saved_at=base + timedelta(minutes=offset))
            )
        await db.commit()

    first_page = await _list(composer_actor, page=1, page_size=2)
    assert first_page.total == 3
    assert [str(item.id) for item in first_page.items] == [str(saved_ids[2]), str(saved_ids[1])]

    second_page = await _list(composer_actor, page=2, page_size=2)
    assert second_page.total == 3
    assert [str(item.id) for item in second_page.items] == [str(saved_ids[0])]

    for bad_page, bad_size in ((0, 10), (1, 0), (1, 101), (-1, 10)):
        with pytest.raises(BusinessError) as excinfo:
            await _list(composer_actor, page=bad_page, page_size=bad_size)
        _expect_code(excinfo, ErrorCode.VALIDATION_ERROR)

    # preview 与另一 owner 的卷都不出现在列表里。
    listed = {str(item.id) for item in (await _list(composer_actor, page=1, page_size=100)).items}
    assert preview["preview"]["id"] not in listed
    assert other_preview["preview"]["id"] not in listed
    assert all(item.state == "saved" for item in first_page.items)


async def test_detail_marks_source_availability_without_losing_snapshot(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """原题删除后 detail 只把 source_available 置 False，正文仍来自固定快照。"""

    first_id = await seed_question()
    await seed_question()
    generated = await generate_in_test_db(build_body(choice=2))
    paper_id = generated["preview"]["id"]
    before = generated["preview"]
    assert len(before["items"]) == 2
    before_by_source = {
        item["source_question_id"]: item["snapshot"] for item in before["items"]
    }

    await delete_questions([first_id])

    detail = await _detail(composer_actor, paper_id, state="preview")
    by_source = {item.source_question_id: item for item in detail.items}
    assert by_source[first_id].source_available is False
    for source_id, item in by_source.items():
        assert item.snapshot == before_by_source[str(source_id)]


# --------------------------------------------------------------------------- #
# 并发
# --------------------------------------------------------------------------- #
async def test_concurrent_saves_of_one_paper_commit_once(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """两个独立连接同时保存同一卷：都返回同一固定结果，仅 1 条 saved 审计。"""

    await seed_question()
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]
    preview_hash = generated["preview"]["preview_hash"]
    barrier = asyncio.Barrier(2)

    async def _race() -> dict[str, Any]:
        await barrier.wait()
        view = await _save(
            paper_id,
            actor=composer_actor,
            storage_root=composer_storage_root,
            preview_hash=preview_hash,
        )
        return view.model_dump(mode="json")

    results = await asyncio.gather(_race(), _race())
    assert results[0] == results[1]
    assert results[0]["state"] == "saved"
    assert len(await _saved_audits(paper_id)) == 1


async def test_source_update_racing_save_conflicts_instead_of_mixing(
    generate_in_test_db, composer_actor, composer_storage_root
) -> None:
    """保存过程中源题被改：等锁后必须重核并 VERSION_CONFLICT，不落旧混合内容。"""

    question_id = await seed_question()
    generated = await generate_in_test_db(build_body(choice=1))
    paper_id = generated["preview"]["id"]

    async with TestSessionLocal() as updater:
        await updater.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        await updater.execute(
            update(Question).where(Question.id == question_id).values(stem_text="并发改写后的题干")
        )
        # 不提交，先让保存方在行锁上等待，再提交让保存方看到新版本。
        save_task = asyncio.create_task(
            _save(
                paper_id,
                actor=composer_actor,
                storage_root=composer_storage_root,
                preview_hash=generated["preview"]["preview_hash"],
            )
        )
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(asyncio.shield(save_task), timeout=0.2)
        await updater.commit()

        with pytest.raises(BusinessError) as excinfo:
            await asyncio.wait_for(save_task, timeout=10)
    _expect_code(excinfo, ErrorCode.VERSION_CONFLICT)
    assert (await fetch_paper(paper_id))["state"] == "preview"
    assert await _saved_audits(paper_id) == []
