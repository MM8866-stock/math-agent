"""人工批准凭证、配图裁剪和正式发布边界。"""

from __future__ import annotations

import hashlib
import json
import uuid
from contextlib import asynccontextmanager, nullcontext
from types import SimpleNamespace

import pymupdf
import pytest

from app.models import (
    CandidateStatus,
    File,
    ImportJob,
    ImportJobStage,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    Question,
    QuestionCandidate,
    QuestionType,
)
from app.services.imports.recognition import PIPELINE_MINERU_REGION, REUSE_POLICY, REUSE_VERSION
from app.services.imports.stages.route import mineru_route_decision
from app.services.questions.review import _copy_candidate_content
from app.services.questions.publishing import PublishingError, publish_candidate
from app.services.questions.source_review import (
    content_hash_of,
    crop_confirmed_part_png,
    finalize_reviewed_import,
    human_approval_payload,
    remember_human_decision,
    revoke_content_approval,
    structural_fields,
    supplement_candidate_figure,
)
from app.utils.errors import BusinessError


HASH = "ab" * 32


@pytest.fixture(autouse=True)
def _isolate_processing_outbox(monkeypatch):
    """只隔离发布路径新增的初加工待办边界。

    正式发布会在同一事务里调用 `enqueue_sync` 写持久待办，而本文件用的是纯内存假
    会话（`Database` / `PublishedDatabase` / `FigureDatabase`），没有真实 SQL 语义。
    这里只把 outbox 落库边界换成空实现，批准凭证、角色投影与规范图等业务断言保持
    原样；真实 PG 上的「同事务落待办」与「回滚不遗留孤儿」由
    `tests/test_question_processing_jobs.py` 的集成用例覆盖。
    """
    monkeypatch.setattr(
        "app.services.question_processing.jobs.enqueue_sync",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "app.services.questions.publishing.find_exact_target",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "app.services.questions.source_review.lock_import_identity",
        lambda *_args, **_kwargs: None,
    )


class Database:
    """内存假会话：收集新增对象，并返回预置的已确认任务或占位行。"""
    def __init__(self):
        self.added = []

    def scalar(self, *_args, **_kwargs):
        """始终返回 None，模拟查无结果。"""
        return None

    def scalars(self, *_args, **_kwargs):
        """始终返回空结果集，兼容审计计数等列表查询。"""
        return SimpleNamespace(all=lambda: [])

    def add(self, obj):
        """为缺少 id 的对象补 uuid 并收集新增对象。"""
        if hasattr(obj, "id") and obj.id is None:
            obj.id = uuid.uuid4()
        self.added.append(obj)

    def add_all(self, objects):
        """批量收集新增对象。"""
        self.added.extend(objects)

    def execute(self, *_args, **_kwargs):
        """空实现，忽略语句并返回 None。"""
        return None

    def flush(self):
        """空实现，模拟 flush 无副作用。"""
        return None

    def get(self, model, ident, **_kwargs):
        """按模型返回已确认任务或占位行。"""
        if getattr(model, "__name__", "") == "ImportJob":
            return _confirmed_job(ident)
        if getattr(model, "__name__", "") == "Paper":
            return SimpleNamespace(id=ident, subject="math", stage=None, grade=None)
        return SimpleNamespace(id=ident)


def _candidate():
    candidate = SimpleNamespace(
        id=uuid.uuid4(),
        import_job_id=uuid.uuid4(),
        source_order=1,
        question_no="1",
        page_range=None,
        markdown_span=None,
        block_ids=None,
        question_type=QuestionType.subjective,
        stem_text="题干",
        options_json=None,
        answer_text=None,
        analysis_text=None,
        solution_text=None,
        key_point_text=None,
        notes_text=None,
        formulas=None,
        figures=None,
        content_fingerprint="f" * 64,
        status=CandidateStatus.review_required,
        duplicate_of_question_id=None,
        duplicate_similarity=None,
        duplicate_evidence=None,
        version=3,
        split_evidence={
            "pipeline_version": PIPELINE_MINERU_REGION,
            "bundle_hash": HASH,
            "question_key": "q1",
            "materials": {"crop_pdf_sha256": HASH, "image_sha256": [HASH]},
        },
    )
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    return candidate
def _confirmed_job(job_id):
    return SimpleNamespace(
        id=job_id,
        stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION},
        stage_outputs={
            "regions": {
                "revision": 4,
                "confirmed_revision": 4,
                "bundles": {"active": True, "questions": {"q1": {"bundle_hash": HASH}}},
            }
        },
        stage_states={},
        cancel_requested=False,
        status=None,
    )


def test_finalization_syncs_question_review_stage_state():
    """确认定稿后题目审核阶段的状态与摘要同步为已入库。"""
    candidate = _candidate()
    db = PublishedDatabase(candidate)
    db.job.stage_outputs["question_review"] = {"status": "awaiting"}
    db.job.stage_states["question_review"] = {
        "status": "pending",
        "summary": "识别完成，待题目审核",
    }

    assert finalize_reviewed_import(db, db.job.id)["status"] == "finalized"

    state = db.job.stage_states["question_review"]
    assert state["status"] == "succeeded"
    assert "入库" in state["summary"]
    assert "待题目审核" not in state["summary"]
    assert db.job.stage_outputs["question_review"]["status"] == "finalized"


def test_whole_reuse_finalization_does_not_require_absent_result_version():
    """整卷复用候选没有识别复核标记，整卷收尾不应要求缺失的 result_version。"""
    candidate = _candidate()
    db = PublishedDatabase(candidate)
    db.job.stage_inputs = {**db.job.stage_inputs, "reuse_policy": REUSE_POLICY}
    approval = db.candidate.split_evidence["human_approval"]
    approval["actor_user_id"] = str(db.candidate.reviewed_by)
    assert "result_version" not in approval

    assert finalize_reviewed_import(db, db.job.id)["status"] == "finalized"


def test_all_rejected_finalization_syncs_question_review_stage_state():
    """确认全部拒绝的定稿同样同步阶段状态并标注未入库。"""
    candidate = _candidate()
    db = PublishedDatabase(candidate)
    db.job.stage_outputs["question_review"] = {"status": "awaiting"}
    candidate.status = CandidateStatus.rejected

    result = finalize_reviewed_import(db, db.job.id)

    assert result["status"] == "rejected"
    state = db.job.stage_states["question_review"]
    assert state["status"] == "succeeded"
    assert "未入库" in state["summary"]






def test_copy_candidate_content_normalizes_new_option_objects_in_order():
    """显式标签在覆盖正式题时保留，文字内容与顺序不变。"""
    candidate = _candidate()
    candidate.options_json = {
        "options": [
            {"label": "A", "text": "$0$"},
            {"label": "B", "text": r"$\frac{35}{7}$"},
        ]
    }
    question = SimpleNamespace()

    _copy_candidate_content(candidate, question, figures=[])

    assert question.options_json == candidate.options_json


def test_copy_candidate_content_preserves_legacy_string_options():
    """确认旧格式字符串选项被原样保留。"""
    candidate = _candidate()
    candidate.options_json = ["旧格式 A", "旧格式 B"]
    question = SimpleNamespace()

    _copy_candidate_content(candidate, question, figures=[])

    assert question.options_json == ["旧格式 A", "旧格式 B"]


def test_copy_candidate_content_preserves_unparseable_nonempty_options():
    """确认无法解析的非空选项结构原样保留。"""
    candidate = _candidate()
    candidate.options_json = {
        "options": [
            {"label": "A", "text": "```txt\n【题目标记】\nMAQBEGIN\n```"},
            {"label": "B", "text": "```txt\n【题目标记】\nMAQEND\n```"},
        ]
    }
    question = SimpleNamespace()

    _copy_candidate_content(candidate, question, figures=[])

    assert question.options_json == candidate.options_json


def test_publish_candidate_normalizes_new_option_objects_in_order():
    """发布候选时保留显式标签、文本与顺序。"""
    candidate = _candidate()
    candidate.options_json = {
        "options": [
            {"label": "A", "text": "$0$"},
            {"label": "B", "text": r"$\frac{35}{7}$"},
        ]
    }
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    db = Database()
    approval = human_approval_payload(
        candidate,
        actor_user_id=uuid.uuid4(),
        decision="approve",
        bundle_hash=HASH,
        content_hash=candidate.split_evidence["content_hash"],
    )

    publication = publish_candidate(
        db,
        candidate=candidate,
        paper_id=uuid.uuid4(),
        job_id=candidate.import_job_id,
        kind="active",
        embedding_version=None,
        copy_embedding=False,
        human_approval=approval,
    )

    question = next(item for item in db.added if isinstance(item, Question))
    assert publication.question_id == question.id
    assert question.options_json == candidate.options_json


def test_route_suggestions_never_publish_by_themselves():
    """确认路由建议本身不触发发布，只影响最终审核状态与证据。"""
    duplicate = SimpleNamespace(
        kind="duplicate",
        reason="dup",
        question_id=uuid.uuid4(),
        evidence={"similarity": 1},
    )
    quality = SimpleNamespace(kind="active", reason="high_quality")
    kind, evidence = mineru_route_decision(duplicate, None)
    assert kind == "review_required"
    assert evidence["suggestion_only"] is True
    assert evidence["reason"] == "duplicate_suggestion"
    kind, evidence = mineru_route_decision(
        SimpleNamespace(kind="unique", reason="clear", question_id=None, evidence=None),
        quality,
    )
    assert kind == "review_required"
    assert evidence["quality_kind"] == "active"


def test_publish_requires_matching_human_approval_and_does_not_link():
    """确认发布需要匹配的人工批准，且只创建题目不建立试卷关联。"""
    candidate = _candidate()
    db = Database()
    with pytest.raises(PublishingError, match="human approval is required"):
        publish_candidate(
            db,
            candidate=candidate,
            paper_id=uuid.uuid4(),
            job_id=candidate.import_job_id,
            kind="active",
            embedding_version=None,
            copy_embedding=False,
        )
    assert db.added == []
    approval = human_approval_payload(
        candidate,
        actor_user_id=uuid.uuid4(),
        decision="approve",
        bundle_hash=HASH,
        content_hash=candidate.split_evidence["content_hash"],
    )
    approval["candidate_version"] = 1
    with pytest.raises(PublishingError, match="version"):
        publish_candidate(
            db,
            candidate=candidate,
            paper_id=uuid.uuid4(),
            job_id=candidate.import_job_id,
            kind="active",
            embedding_version=None,
            copy_embedding=False,
            human_approval=approval,
        )
    approval["candidate_version"] = candidate.version
    approval["content_hash"] = "0" * 64
    with pytest.raises(PublishingError, match="content"):
        publish_candidate(
            db,
            candidate=candidate,
            paper_id=uuid.uuid4(),
            job_id=candidate.import_job_id,
            kind="active",
            embedding_version=None,
            copy_embedding=False,
            human_approval=approval,
        )
    approval["content_hash"] = candidate.split_evidence["content_hash"]
    publication = publish_candidate(
        db,
        candidate=candidate,
        paper_id=uuid.uuid4(),
        job_id=candidate.import_job_id,
        kind="active",
        embedding_version=None,
        copy_embedding=False,
        human_approval=approval,
        link_relation=True,
    )
    assert publication.paper_question is None
    assert publication.question_id is not None
    assert not any(isinstance(item, PaperQuestion) for item in db.added)
    assert any(isinstance(item, Question) for item in db.added)
    assert candidate.status is CandidateStatus.approved


class PublishedDatabase(Database):
    """已发布态假会话：返回预置的候选、题目与关系行，并记录增删与提交回滚。"""
    def __init__(self, candidate):
        super().__init__()
        self.candidate = candidate
        self.question = Question(
            id=uuid.uuid4(), subject="math",
            **{field: getattr(candidate, field) for field in structural_fields()},
        )
        self.paper = SimpleNamespace(id=uuid.uuid4(), subject="math", current_result_job_id=candidate.import_job_id)
        self.job = _confirmed_job(candidate.import_job_id)
        self.job.paper_id = self.paper.id
        self.job.stage_outputs["question_review"] = {
            "status": "finalized", "published_count": 1, "rejected_count": 0, "partial": False,
        }
        self.relation = PaperQuestion(
            id=uuid.uuid4(), paper_id=self.paper.id, question_id=self.question.id,
            candidate_id=candidate.id, source_order=candidate.source_order,
        )
        self.new = ()
        self.dirty = ()
        self.deleted = []
        self.commits = 0
        self.rollbacks = 0
        candidate.status = CandidateStatus.approved
        candidate.reviewed_by = uuid.uuid4()
        remember_human_decision(candidate, _approval(candidate), published_question_id=self.question.id)

    def scalar(self, statement):
        """按语句主体返回试卷关联或 None。"""
        return self.relation if statement.column_descriptions[0]["entity"] is PaperQuestion else None

    def scalars(self, statement):
        """按语句主体返回候选、试卷关联行或空审计集合。"""
        entity = statement.column_descriptions[0]["entity"]
        if getattr(entity, "__name__", "") == "AuditEvent":
            return SimpleNamespace(all=lambda: [])
        rows = [self.candidate] if entity is QuestionCandidate else [self.relation]
        return SimpleNamespace(all=lambda: rows)

    def execute(self, *_args, **_kwargs):
        """兼容终审待办快速计数查询，无未落库待审时交由完整候选逻辑校验。"""
        return SimpleNamespace(one=lambda: (0, 0))

    def get(self, model, ident, **_kwargs):
        """按模型返回预置的任务、试卷或题目对象。"""
        return {ImportJob: self.job, Paper: self.paper, Question: self.question}.get(model)

    def delete(self, obj):
        """记录待删除对象。"""
        self.deleted.append(obj)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def commit(self):
        """累加提交次数。"""
        self.commits += 1

    async def rollback(self):
        """累加回滚次数。"""
        self.rollbacks += 1


def _approval(candidate):
    return human_approval_payload(
        candidate, actor_user_id=uuid.uuid4(), decision="approve",
        bundle_hash=HASH, content_hash=content_hash_of(candidate),
    )


async def test_edited_repeat_approval_raises_and_reaches_transaction_rollback(monkeypatch):
    """确认编辑后重复批准会报错并触发事务回滚，撤销批准状态。"""
    from app import database

    candidate = _candidate()
    candidate.stem_text = "original stem"
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    db = PublishedDatabase(candidate)
    candidate.stem_text = "edited stem"
    revoke_content_approval(candidate)
    candidate.version += 1
    saved_evidence = dict(candidate.split_evidence)
    monkeypatch.setattr(database, "AsyncSessionLocal", lambda: db)

    with pytest.raises(PublishingError, match="published question content hash conflict"):
        async with asynccontextmanager(database.get_async_session)() as session:
            publish_candidate(
                session, candidate=candidate, paper_id=db.paper.id, job_id=db.job.id,
                kind="active", embedding_version=None, copy_embedding=False,
                human_approval=_approval(candidate),
            )

    assert db.rollbacks == 1
    assert db.commits == 0
    assert db.question.stem_text == "original stem"
    assert candidate.stem_text == "edited stem"
    assert candidate.status is CandidateStatus.review_required
    assert candidate.split_evidence == saved_evidence
    assert candidate.reviewed_by is None
    assert db.added == db.deleted == []


@pytest.mark.parametrize("revoked", [False, True])
def test_identical_repeat_approval_is_idempotent(revoked):
    """确认内容未变的重复批准幂等，复用既有题目与关联。"""
    candidate = _candidate()
    db = PublishedDatabase(candidate)
    if revoked:
        candidate.stem_text = "temporary edit"
        revoke_content_approval(candidate)
        candidate.stem_text = db.question.stem_text
        revoke_content_approval(candidate)
    publication = publish_candidate(
        db, candidate=candidate, paper_id=db.paper.id, job_id=db.job.id,
        kind="active", embedding_version=None, copy_embedding=False,
        human_approval=_approval(candidate),
    )
    assert publication.question_id == db.question.id
    assert publication.paper_question is db.relation
    assert candidate.status is CandidateStatus.approved
    assert content_hash_of(candidate) == content_hash_of(db.question)
    assert db.added == db.deleted == []


@pytest.mark.parametrize("review_status", ["awaiting", "finalized"])
def test_finalization_rejects_published_content_conflict(review_status):
    """确认已发布内容与候选哈希冲突时定稿被拒且不改动数据。"""
    candidate = _candidate()
    db = PublishedDatabase(candidate)
    candidate.stem_text = "edited stem"
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    remember_human_decision(candidate, _approval(candidate), published_question_id=db.question.id)
    db.job.stage_outputs["question_review"]["status"] = review_status
    with pytest.raises(BusinessError, match="content hash conflict"):
        finalize_reviewed_import(db, db.job.id)
    assert db.question.stem_text == "题干"
    assert db.added == db.deleted == []



def test_finalization_accepts_published_option_shape_normalization():
    """确认选项形态归一化不算内容冲突，定稿可通过。"""
    candidate = _candidate()
    candidate.options_json = {
        "options": [
            {"label": "A", "text": "$0$"},
            {"label": "B", "text": "$1$"},
        ]
    }
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    db = PublishedDatabase(candidate)
    db.question.options_json = ["$0$", "$1$"]

    assert finalize_reviewed_import(db, db.job.id)["status"] == "finalized"


def test_republishing_normalized_options_reuses_existing_question():
    """确认重复发布归一化选项时复用既有题目。"""
    candidate = _candidate()
    candidate.options_json = {
        "options": [
            {"label": "A", "text": "$0$"},
            {"label": "B", "text": "$1$"},
        ]
    }
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    db = PublishedDatabase(candidate)
    db.question.options_json = ["$0$", "$1$"]

    publication = publish_candidate(
        db,
        candidate=candidate,
        paper_id=db.paper.id,
        job_id=db.job.id,
        kind="active",
        embedding_version=None,
        copy_embedding=False,
        human_approval=_approval(candidate),
    )

    assert publication.question_id == db.question.id
    assert publication.paper_question is db.relation


def test_old_candidate_role_projection_publishes_and_finalizes_without_approval_bypass(monkeypatch):
    """确认旧候选的角色投影可发布并定稿，角色不一致仍按哈希冲突拒绝。"""
    from app.services.questions.figure_references import normalize_question_figures
    from app.services.questions.source_review import comparable_content_hash

    asset_id = uuid.uuid4()
    candidate = _candidate()
    candidate.figures = [{"artifact_id": str(asset_id), "path": "/api/v1/a"}]
    candidate.split_evidence.update({
        "part_refs": [{"part_id": "p1", "role": "answer"}],
        "figure_refs": [{"source_part_id": "p1", "artifact_id": str(asset_id)}],
        "source_refs": {"answer": ["p1"], "solution": []},
    })
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    original_hash = content_hash_of(candidate)
    db = Database()
    monkeypatch.setattr("app.services.questions.publishing.validate_question_figures_sync",
                        lambda _db, value, **_kwargs: normalize_question_figures(value))
    monkeypatch.setattr("app.services.questions.publishing.replace_question_figure_references_sync",
                        lambda _db, **_kwargs: None)
    # This offline DB has no stored image bytes; the existing source-asset gate is
    # exercised separately, never relaxed in production.
    monkeypatch.setattr(
        "app.services.questions.publishing._require_mineru_source",
        lambda *_args, **_kwargs: None,
    )
    publication = publish_candidate(
        db, candidate=candidate, paper_id=uuid.uuid4(), job_id=candidate.import_job_id,
        kind="active", embedding_version=None, copy_embedding=False, human_approval=_approval(candidate),
    )
    question = next(item for item in db.added if isinstance(item, Question))
    assert publication.question_id == question.id
    assert question.figures[0]["role"] == "solution"
    assert "role" not in candidate.figures[0]  # approval's content hash remains the original one
    assert content_hash_of(candidate) == original_hash
    assert comparable_content_hash(question, source=candidate) == comparable_content_hash(candidate)
    # Exercise finalization after the same no-edit approval, without changing candidate.figures.
    finalized = PublishedDatabase(candidate)
    finalized.question.figures = question.figures
    assert finalize_reviewed_import(finalized, finalized.job.id)["status"] == "finalized"
    finalized.question.figures = [{**question.figures[0], "role": "stem"}]
    with pytest.raises(BusinessError, match="content hash conflict"):
        finalize_reviewed_import(finalized, finalized.job.id)

def test_finalized_job_does_not_hide_revoked_approval():
    """确认定稿后撤销批准会让任务回到等待审核状态。"""
    candidate = _candidate()
    db = PublishedDatabase(candidate)
    candidate.stem_text = "edited stem"
    revoke_content_approval(candidate)
    assert finalize_reviewed_import(db, db.job.id) == {"status": "awaiting", "pending": 1}
    assert candidate.status is CandidateStatus.review_required
    assert db.question.stem_text == "题干"
    assert db.added == db.deleted == []


def test_crop_uses_only_pixels_inside_the_confirmed_rectangle():
    """确认裁剪只取确认矩形内的像素，越界请求被拒绝。"""
    document = pymupdf.open()
    page = document.new_page(width=40, height=30)
    page.draw_rect(pymupdf.Rect(0, 0, 40, 30), color=(0, 1, 0), fill=(0, 1, 0), width=0)
    page.draw_rect(pymupdf.Rect(10, 8, 20, 18), color=(1, 0, 0), fill=(1, 0, 0), width=0)
    source = page.get_pixmap(matrix=pymupdf.Matrix(1, 1), alpha=False).tobytes("png")
    document.close()
    cropped = crop_confirmed_part_png(source, [0, 0, 40, 30], [10, 8, 20, 18])
    pixmap = pymupdf.Pixmap(cropped)
    assert (pixmap.width, pixmap.height) == (10, 10)
    pixels = [pixmap.pixel(x, y) for y in range(pixmap.height) for x in range(pixmap.width)]
    assert (0, 255, 0) not in pixels
    assert pixmap.pixel(pixmap.width // 2, pixmap.height // 2) == (255, 0, 0)
    with pytest.raises(ValueError):
        crop_confirmed_part_png(source, [0, 0, 40, 30], [0, 0, 41, 30])


def test_out_of_range_supplement_reopens_crop_without_mutating_bundle(monkeypatch):
    """确认超范围的补图请求提示重开裁剪且不改动来源包。"""
    bundle = {
        "bundle_hash": HASH,
        "parts": [
            {
                "part_id": "p1",
                "role": "stem",
                "page_no": 1,
                "rect": [0, 0, 100, 80],
                "image_sha256": "aa",
            }
        ],
    }
    original = json.dumps(bundle, sort_keys=True)
    candidate = _candidate()
    monkeypatch.setattr(
        "app.services.questions.source_review.load_current_bundle",
        lambda *_args, **_kwargs: bundle,
    )
    monkeypatch.setattr(
        "app.services.questions.source_review._read_materials",
        lambda *_args, **_kwargs: pytest.fail("bundle bytes were read"),
    )
    with pytest.raises(BusinessError) as caught:
        supplement_candidate_figure(
            Database(),
            candidate,
            source_part_id="p1",
            rect=[90, 70, 120, 90],
            reason="超出确认范围",
            bundle_hash=HASH,
        )
    assert caught.value.details == {"reopen_crop": True}
    assert json.dumps(bundle, sort_keys=True) == original


def test_in_range_supplement_stores_question_figure_without_rewriting_bundle(monkeypatch):
    """确认范围内的补图写入题目配图并清除缺失问题，不改写来源包。"""
    png = b"\x89PNG\r\n\x1a\npart"
    digest = hashlib.sha256(png).hexdigest()
    bundle = {
        "bundle_hash": HASH,
        "parts": [
            {
                "part_id": "p1",
                "role": "figure",
                "page_no": 1,
                "rect": [0, 0, 40, 30],
                "image_sha256": digest,
            }
        ],
    }
    original = json.dumps(bundle, sort_keys=True)
    candidate = _candidate()
    candidate.split_evidence["figure_refs"] = [{"figure_id": "f1", "source_part_id": "p1"}]
    candidate.split_evidence["problems"] = ["figure_asset_missing"]
    stored = {}
    monkeypatch.setattr(
        "app.services.questions.source_review.load_current_bundle",
        lambda *_args, **_kwargs: bundle,
    )
    monkeypatch.setattr(
        "app.services.questions.source_review._read_materials",
        lambda *_args, **_kwargs: (b"%PDF-1.7", [png]),
    )
    monkeypatch.setattr(
        "app.services.questions.source_review.crop_confirmed_part_png",
        lambda *_args, **_kwargs: png,
    )

    def store(content, **kwargs):
        stored.update(content=content, kwargs=kwargs)
        return SimpleNamespace(
            storage_key="uploads/figure.png",
            original_filename="p1.png",
            size_bytes=len(content),
            sha256=digest,
        )

    monkeypatch.setattr("app.services.questions.source_review.store_binary_asset", store)
    artifact_id = uuid.uuid4()

    def create_artifact(*args, **kwargs):
        stored["metadata"] = kwargs["artifact_metadata"]
        stored["artifact_type"] = args[2]
        return SimpleNamespace(id=artifact_id)

    monkeypatch.setattr(
        "app.services.questions.source_review.get_or_create_artifact",
        create_artifact,
    )
    result = supplement_candidate_figure(
        Database(),
        candidate,
        source_part_id="p1",
        rect=[0, 0, 10, 10],
        reason="补上图",
        bundle_hash=HASH,
    )
    assert stored["artifact_type"] == "question_figure"
    assert stored["metadata"]["derived_from"] == "confirmed_part_png"
    assert stored["metadata"]["source_part_id"] == "p1"
    assert stored["metadata"]["bundle_hash"] == HASH
    assert json.dumps(bundle, sort_keys=True) == original
    assert result["artifact_id"] == artifact_id
    assert candidate.figures[0]["artifact_id"] == str(artifact_id)
    assert "figure_asset_missing" not in candidate.split_evidence["problems"]

def test_new_job_without_evidence_rejects_direct_publish():
    """确认缺少证据的新任务拒绝直接发布。"""
    candidate = _candidate()
    candidate.split_evidence = {}
    db = Database()
    with pytest.raises(PublishingError, match="evidence"):
        publish_candidate(
            db,
            candidate=candidate,
            paper_id=uuid.uuid4(),
            job_id=candidate.import_job_id,
            kind="active",
            embedding_version=None,
            copy_embedding=False,
            human_approval={"decision": "approve", "actor_user_id": str(uuid.uuid4())},
        )
    assert not any(isinstance(item, Question) for item in db.added)


def test_publish_rejects_confirmation_that_does_not_match_the_job():
    """确认确认信息与任务不匹配时发布被拒绝。"""
    candidate = _candidate()
    candidate.split_evidence["bundle_hash"] = "cd" * 32
    approval = human_approval_payload(
        candidate,
        actor_user_id=uuid.uuid4(),
        decision="approve",
        bundle_hash=candidate.split_evidence["bundle_hash"],
        content_hash=candidate.split_evidence["content_hash"],
    )
    with pytest.raises(PublishingError, match="confirmed source"):
        publish_candidate(
            Database(),
            candidate=candidate,
            paper_id=uuid.uuid4(),
            job_id=candidate.import_job_id,
            kind="active",
            embedding_version=None,
            copy_embedding=False,
            human_approval=approval,
        )


def test_formal_question_figure_checks_source_checksum_without_a_candidate():
    """确认正式题目配图在没有候选时仍校验来源校验和。"""
    from app.api.question_figures import referenced_figure_bytes
    from app.utils.errors import ErrorCode

    raw = b"png-bytes"
    digest = hashlib.sha256(raw).hexdigest()
    artifact = SimpleNamespace(
        artifact_type="question_figure",
        checksum=digest,
        artifact_metadata={
            "derived_from": "confirmed_part_png",
            "source_part_id": "p1",
            "bundle_hash": HASH,
            "question_key": "q1",
        },
    )
    file_record = SimpleNamespace(sha256=digest, size_bytes=len(raw), mime_type="image/png")
    assert referenced_figure_bytes(artifact, file_record, raw) == raw
    with pytest.raises(BusinessError) as wrong_type:
        referenced_figure_bytes(SimpleNamespace(artifact_type="page_render", checksum=digest), file_record, raw)
    assert wrong_type.value.code is ErrorCode.RESOURCE_NOT_FOUND
    artifact.checksum = "0" * 64
    file_record.sha256 = "0" * 64
    with pytest.raises(BusinessError) as mismatch:
        referenced_figure_bytes(artifact, file_record, raw)
    assert mismatch.value.code is ErrorCode.VERSION_CONFLICT


def test_other_actor_cannot_supplement_a_private_candidate(monkeypatch):
    """确认其他用户不能为私有候选补图，越权返回 PERMISSION_DENIED。"""
    from app.api.dependencies import Identity, UserRole
    from app.models import ImportJobType
    from app.utils.errors import ErrorCode

    owner = Identity(user_id=uuid.uuid4(), role=UserRole.user)
    other = Identity(user_id=uuid.uuid4(), role=UserRole.user)
    batch = SimpleNamespace(created_by=owner.user_id)

    class Owned(Database):
        def get(self, model, ident, **kwargs):
            name = getattr(model, "__name__", "")
            if name == "ImportBatch":
                return batch
            if name == "ImportJob":
                job = _confirmed_job(ident)
                job.job_type = ImportJobType.initial_import
                job.batch_id = uuid.uuid4()
                return job
            return super().get(model, ident, **kwargs)

    monkeypatch.setattr(
        "app.services.questions.source_review._read_materials",
        lambda *_args, **_kwargs: pytest.fail("private bytes were read"),
    )
    with pytest.raises(BusinessError) as caught:
        supplement_candidate_figure(
            Owned(),
            _candidate(),
            source_part_id="p1",
            rect=[0, 0, 1, 1],
            reason="越权补图",
            bundle_hash=HASH,
            identity=other,
        )
    assert caught.value.code is ErrorCode.PERMISSION_DENIED



SHARED_PART_RECT = [0, 0, 40, 30]
SHARED_CROP_RECT = [10, 8, 20, 18]


def _shared_material_png():
    document = pymupdf.open()
    page = document.new_page(width=40, height=30)
    page.draw_rect(pymupdf.Rect(0, 0, 40, 30), color=(0, 1, 0), fill=(0, 1, 0), width=0)
    page.draw_rect(pymupdf.Rect(10, 8, 20, 18), color=(1, 0, 0), fill=(1, 0, 0), width=0)
    png = page.get_pixmap(matrix=pymupdf.Matrix(1, 1), alpha=False).tobytes("png")
    document.close()
    return png


def _bound_values(statement):
    """取出绑定参数，让纯内存 fake 按真实查询语义过滤。"""

    return list(statement.compile(compile_kwargs={"render_postcompile": True}).params.values())


class FigureDatabase(Database):
    """纯内存产物表：按任务、类型和版本返回补图产物，语义与真实查询一致。"""

    def __init__(self, job):
        super().__init__()
        self.job = job
        self.artifacts = []
        self.files = []

    def add(self, obj):
        """收集产物与文件行。"""
        super().add(obj)
        if isinstance(obj, ProcessingArtifact):
            self.artifacts.append(obj)
        elif isinstance(obj, File):
            self.files.append(obj)

    def begin_nested(self):
        """返回空上下文，模拟嵌套事务。"""
        return nullcontext()

    def get(self, model, ident, **_kwargs):
        """按模型返回预置的任务、产物或文件行。"""
        if model is ImportJob:
            return self.job
        if model is ProcessingArtifact:
            return next((item for item in self.artifacts if item.id == ident), None)
        if model is File:
            return next((item for item in self.files if item.id == ident), None)
        return super().get(model, ident, **_kwargs)

    def scalar(self, statement):
        """按语句中的版本查询返回对应产物。"""
        version = next(
            (
                value
                for value in _bound_values(statement)
                if isinstance(value, str) and value.startswith("question-figure-")
            ),
            None,
        )
        if version is None:
            return None
        return next(
            (
                item
                for item in self.artifacts
                if item.artifact_version == version and item.import_job_id == self.job.id
            ),
            None,
        )

    def execute(self, statement):
        """按语句绑定的 id 返回产物行元组。"""
        wanted = {value for value in _bound_values(statement) if isinstance(value, uuid.UUID)}
        rows = [
            (item.id, item.artifact_type, self._mime_type(item.file_id), item.artifact_metadata, item.import_job_id)
            for item in self.artifacts
            if item.id in wanted
        ]
        return SimpleNamespace(all=lambda: rows)

    def _mime_type(self, file_id):
        file_record = self.get(File, file_id)
        return file_record.mime_type if file_record is not None else None


def _shared_material_candidate(job_id, *, question_key, bundle_hash, part_id, figure_id):
    candidate = _candidate()
    candidate.import_job_id = job_id
    candidate.split_evidence = {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "bundle_hash": bundle_hash,
        "question_key": question_key,
        "materials": {"crop_pdf_sha256": HASH, "image_sha256": [HASH]},
        "figure_refs": [{"figure_id": figure_id, "source_part_id": part_id}],
        "problems": ["figure_asset_missing"],
    }
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    return candidate


def _source_approval(candidate):
    return human_approval_payload(
        candidate,
        actor_user_id=uuid.uuid4(),
        decision="approve",
        bundle_hash=candidate.split_evidence["bundle_hash"],
        content_hash=content_hash_of(candidate),
    )


def _figure_identity(artifact):
    metadata = artifact.artifact_metadata
    return (metadata.get("question_key"), metadata.get("bundle_hash"), metadata.get("source_part_id"))


def _shared_material_setup(monkeypatch):
    """同一任务的两道题各自引用相同共享材料的一段。"""

    source = _shared_material_png()
    digest = hashlib.sha256(source).hexdigest()
    job = _confirmed_job(uuid.uuid4())
    first_hash = hashlib.sha256(b"bundle-q1").hexdigest()
    second_hash = hashlib.sha256(b"bundle-q2").hexdigest()
    job.stage_outputs["regions"]["bundles"]["questions"] = {
        "q1": {"bundle_hash": first_hash},
        "q2": {"bundle_hash": second_hash},
    }
    bundles = {
        "q1": {
            "bundle_hash": first_hash,
            "question_key": "q1",
            "parts": [
                {
                    "part_id": "p1",
                    "role": "figure",
                    "page_no": 1,
                    "rect": list(SHARED_PART_RECT),
                    "image_sha256": digest,
                }
            ],
        },
        "q2": {
            "bundle_hash": second_hash,
            "question_key": "q2",
            "parts": [
                {
                    "part_id": "p2",
                    "role": "figure",
                    "page_no": 1,
                    "rect": list(SHARED_PART_RECT),
                    "image_sha256": digest,
                }
            ],
        },
    }
    monkeypatch.setattr(
        "app.services.questions.source_review.load_current_bundle",
        lambda _db, _job, candidate, **_kwargs: bundles[candidate.split_evidence["question_key"]],
    )
    monkeypatch.setattr(
        "app.services.questions.source_review._read_materials",
        lambda *_args, **_kwargs: (b"%PDF-1.7", [source]),
    )
    monkeypatch.setattr(
        "app.services.questions.source_review.store_binary_asset",
        lambda content, **_kwargs: SimpleNamespace(
            storage_key="uploads/figure.png",
            original_filename="figure.png",
            size_bytes=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
        ),
    )
    return SimpleNamespace(
        job=job,
        db=FigureDatabase(job),
        source=source,
        digest=digest,
        first_hash=first_hash,
        second_hash=second_hash,
        first=_shared_material_candidate(
            job.id, question_key="q1", bundle_hash=first_hash, part_id="p1", figure_id="f1"
        ),
        second=_shared_material_candidate(
            job.id, question_key="q2", bundle_hash=second_hash, part_id="p2", figure_id="f2"
        ),
    )


def _stored_figure(db, setup, *, version):
    """模拟第一题此前已写下的补图产物：像素相同，但身份属于第一题。"""

    cropped = crop_confirmed_part_png(setup.source, list(SHARED_PART_RECT), list(SHARED_CROP_RECT))
    digest = hashlib.sha256(cropped).hexdigest()
    file_record = File(
        storage_key="uploads/legacy-figure.png",
        original_filename="legacy-figure.png",
        mime_type="image/png",
        size_bytes=len(cropped),
        sha256=digest,
        file_type="question_figure",
    )
    db.add(file_record)
    artifact = ProcessingArtifact(
        import_job_id=setup.job.id,
        file_id=file_record.id,
        stage=ImportJobStage.extracting_questions,
        artifact_type="question_figure",
        artifact_version=version,
        checksum=digest,
        artifact_metadata={
            "question_key": "q1",
            "source_part_id": "p1",
            "bundle_hash": setup.first_hash,
            "derived_from": "confirmed_part_png",
        },
    )
    db.add(artifact)
    return artifact


def test_two_questions_supplementing_identical_pixels_publish_separately(monkeypatch):
    """两题在相同共享材料上补出像素相同的图时，各自写入产物并都能通过来源校验。"""

    setup = _shared_material_setup(monkeypatch)
    first_result = supplement_candidate_figure(
        setup.db,
        setup.first,
        source_part_id="p1",
        rect=list(SHARED_CROP_RECT),
        reason="第一题补图",
        bundle_hash=setup.first_hash,
    )
    repeated = supplement_candidate_figure(
        setup.db,
        setup.first,
        source_part_id="p1",
        rect=list(SHARED_CROP_RECT),
        reason="第一题重复补图",
        bundle_hash=setup.first_hash,
    )
    second_result = supplement_candidate_figure(
        setup.db,
        setup.second,
        source_part_id="p2",
        rect=list(SHARED_CROP_RECT),
        reason="第二题补图",
        bundle_hash=setup.second_hash,
    )

    first_artifact = setup.db.get(ProcessingArtifact, first_result["artifact_id"])
    second_artifact = setup.db.get(ProcessingArtifact, second_result["artifact_id"])
    assert first_result["sha256"] == second_result["sha256"]
    assert len(setup.db.artifacts) == 2
    assert repeated["artifact_id"] == first_result["artifact_id"]
    assert first_artifact.id != second_artifact.id
    assert first_artifact.artifact_version != second_artifact.artifact_version
    assert _figure_identity(first_artifact) == ("q1", setup.first_hash, "p1")
    assert _figure_identity(second_artifact) == ("q2", setup.second_hash, "p2")
    assert first_artifact.artifact_metadata["derived_from"] == "confirmed_part_png"
    assert second_artifact.artifact_metadata["derived_from"] == "confirmed_part_png"
    assert "figure_asset_missing" not in setup.first.split_evidence["problems"]
    assert "figure_asset_missing" not in setup.second.split_evidence["problems"]

    for candidate in (setup.first, setup.second):
        publication = publish_candidate(
            setup.db,
            candidate=candidate,
            paper_id=uuid.uuid4(),
            job_id=setup.job.id,
            kind="active",
            embedding_version=None,
            copy_embedding=False,
            human_approval=_source_approval(candidate),
        )
        assert publication.question_id is not None
        assert candidate.status is CandidateStatus.approved


def test_supplement_ignores_identical_pixels_owned_by_another_question(monkeypatch):
    """同任务别的题已按像素摘要占用产物版本时，本题必须另写自己的产物并通过来源校验。"""

    setup = _shared_material_setup(monkeypatch)
    cropped = crop_confirmed_part_png(setup.source, list(SHARED_PART_RECT), list(SHARED_CROP_RECT))
    legacy = _stored_figure(setup.db, setup, version=f"question-figure-{hashlib.sha256(cropped).hexdigest()[:20]}")

    result = supplement_candidate_figure(
        setup.db,
        setup.second,
        source_part_id="p2",
        rect=list(SHARED_CROP_RECT),
        reason="第二题补图",
        bundle_hash=setup.second_hash,
    )

    artifact = setup.db.get(ProcessingArtifact, result["artifact_id"])
    assert artifact.id != legacy.id
    assert _figure_identity(artifact) == ("q2", setup.second_hash, "p2")
    assert _figure_identity(legacy) == ("q1", setup.first_hash, "p1")
    publication = publish_candidate(
        setup.db,
        candidate=setup.second,
        paper_id=uuid.uuid4(),
        job_id=setup.job.id,
        kind="active",
        embedding_version=None,
        copy_embedding=False,
        human_approval=_source_approval(setup.second),
    )
    assert publication.question_id is not None
    assert setup.second.status is CandidateStatus.approved


def _reuse_job(job_id):
    """整卷复用任务：冻结了复用策略，且不存在识别材料命名空间。"""

    job = _confirmed_job(job_id)
    job.stage_inputs = {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "recognition_mode": "mineru_llm",
        "reuse_policy": REUSE_POLICY,
        "reuse_extraction_version": REUSE_VERSION,
        "review_mode": "manual",
    }
    return job


class ReuseDatabase(Database):
    """复用任务的假会话：ImportJob 始终返回同一个带复用快照的任务。"""

    def __init__(self, job):
        super().__init__()
        self.job = job

    def get(self, model, ident, **kwargs):
        if getattr(model, "__name__", "") == "ImportJob":
            return self.job
        return super().get(model, ident, **kwargs)


def _reuse_approval(candidate):
    return human_approval_payload(
        candidate,
        actor_user_id=uuid.uuid4(),
        decision="approve",
        bundle_hash=HASH,
        content_hash=candidate.split_evidence["content_hash"],
    )


def test_reuse_job_approval_checks_confirmed_source_instead_of_recognition_material():
    """整卷复用任务没有识别材料，批准时应按已确认裁剪来源校验，而不是报源不匹配。"""

    candidate = _candidate()
    db = ReuseDatabase(_reuse_job(candidate.import_job_id))

    publication = publish_candidate(
        db,
        candidate=candidate,
        paper_id=uuid.uuid4(),
        job_id=candidate.import_job_id,
        kind="active",
        embedding_version=None,
        copy_embedding=False,
        human_approval=_reuse_approval(candidate),
    )

    assert publication.question_id is not None
    assert candidate.status is CandidateStatus.approved


def test_reuse_job_approval_still_rejects_changed_confirmed_source():
    """复用任务同样受已确认来源约束：来源包摘要变化时必须拒绝发布。"""

    candidate = _candidate()
    job = _reuse_job(candidate.import_job_id)
    job.stage_outputs["regions"]["bundles"]["questions"]["q1"]["bundle_hash"] = "0" * 64
    db = ReuseDatabase(job)

    with pytest.raises(PublishingError, match="confirmed source"):
        publish_candidate(
            db,
            candidate=candidate,
            paper_id=uuid.uuid4(),
            job_id=candidate.import_job_id,
            kind="active",
            embedding_version=None,
            copy_embedding=False,
            human_approval=_reuse_approval(candidate),
        )


def _published_at_job(**overrides):
    from datetime import datetime, timezone

    from app.models.import_job import ImportJobStage, ImportJobStatus

    base = {
        "id": uuid.uuid4(),
        "trace_id": uuid.uuid4(),
        "batch_id": None,
        "paper_id": uuid.uuid4(),
        "status": ImportJobStatus.succeeded,
        "current_stage": ImportJobStage.routing,
        "progress": 1.0,
        "error_code": None,
        "created_at": datetime(2026, 12, 15, 6, 10, tzinfo=timezone.utc),
        "started_at": datetime(2026, 12, 15, 6, 11, tzinfo=timezone.utc),
        "finished_at": datetime(2026, 12, 15, 6, 12, tzinfo=timezone.utc),
        "retry_count": 0,
        "cancel_requested": False,
        "stage_inputs": {"pipeline_version": "zjw-question-llm-v1"},
        "stage_states": {},
        "stage_outputs": {},
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _published_at_paper(paper_id: uuid.UUID):
    return SimpleNamespace(id=paper_id, paper_title="高三数学", source_provider="zjw")


def test_serialize_published_at_prefers_question_review_finished_at():
    from datetime import datetime, timezone

    from app.services.imports import queries

    review_done = datetime(2026, 12, 15, 6, 18, 30, tzinfo=timezone.utc)
    job = _published_at_job(
        stage_outputs={"question_review": {"status": "finalized", "published_count": 20}},
        stage_states={"question_review": {"status": "succeeded", "finished_at": review_done.isoformat()}},
    )
    payload = queries._serialize(job, _published_at_paper(job.paper_id))
    assert payload["published_at"] == review_done


def test_serialize_published_at_falls_back_to_job_finished_at_when_review_timestamp_missing():
    from datetime import datetime, timezone

    from app.services.imports import queries

    job_done = datetime(2026, 12, 15, 6, 15, tzinfo=timezone.utc)
    job = _published_at_job(
        finished_at=job_done,
        stage_outputs={"question_review": {"status": "finalized"}},
        stage_states={"question_review": {"status": "succeeded"}},
    )
    payload = queries._serialize(job, _published_at_paper(job.paper_id))
    assert payload["published_at"] == job_done


def test_serialize_published_at_is_none_for_unfinalized_or_evaluation_jobs():
    from app.models.import_job import ImportJobStatus
    from app.services.imports import queries

    for overrides in (
        {"stage_outputs": {"question_review": {"status": "pending"}}, "stage_states": {"question_review": {"status": "pending"}}},
        {"stage_outputs": {"question_review": {"status": "rejected"}}, "stage_states": {"question_review": {"status": "succeeded"}}},
        {"stage_inputs": {"pipeline_version": "mineru-region-v1", "recognition_evaluation": True}},
        {"status": ImportJobStatus.failed},
    ):
        job = _published_at_job(**overrides)
        assert queries._serialize(job, _published_at_paper(job.paper_id))["published_at"] is None


def test_serialize_published_at_uses_finished_at_for_legacy_succeeded_job():
    from datetime import datetime, timezone

    from app.services.imports import queries

    finished = datetime(2026, 12, 15, 6, 20, tzinfo=timezone.utc)
    job = _published_at_job(
        finished_at=finished,
        stage_inputs={"pipeline_version": "legacy_markdown"},
        stage_outputs={},
        stage_states={},
    )
    assert queries._serialize(job, _published_at_paper(job.paper_id))["published_at"] == finished


def test_sync_question_review_state_updates_job_finished_at_on_finalized(monkeypatch):
    from datetime import datetime

    from app.services.questions.source_review import _sync_question_review_state

    monkeypatch.setattr("app.services.imports.crop_recovery.is_recovery", lambda _job: False)
    job = _published_at_job(finished_at=None, stage_states={})

    _sync_question_review_state(job, {"status": "finalized", "published_count": 10, "rejected_count": 0, "partial": False})

    state_ts = job.stage_states["question_review"]["finished_at"]
    assert job.finished_at is not None
    assert job.finished_at == datetime.fromisoformat(state_ts)
