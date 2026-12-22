"""confirmed-block-fields-v2：真实隔离 Session 的创建/可用性/确认/字段阶段。

外部 HTTP 全替身：MinerU 与模型网关都是本地替身，字段阶段不得出现任何文本或视觉调用。
历史 v1 夹具显式保留 confirmed-spans-v1，保证旧行为回归不被静默升级。
"""
import asyncio
from copy import deepcopy
from datetime import timedelta
import json
import uuid

from cryptography.fernet import Fernet
import pytest
from sqlalchemy import select

from app.config import settings
from app.models import (
    CandidateStatus,
    ImportJob,
    ImportJobStatus,
    ModelBinding,
    ModelProvider,
    QuestionCandidate,
)
from app.services.imports import mineru_reuse as reuse
from app.services.imports.execution_config import execution_summary, incomplete_reason, snapshot_bindings
from app.services.imports.mineru_reuse_labels import read_label_context, require_bundle_roles
from app.services.imports.question_regions import parse_region_manifest
from app.services.imports.question_source_bundle import bundle_input_fingerprint, compute_bundle_hash
from app.services.imports.recognition import describe_recognition_options, freeze_region_selection
from app.services.imports.region_review import confirm_regions, region_detail, reopen_regions, save_regions
from app.services.imports.region_review_assets import read_json_artifact
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, REUSE_POLICY, REUSE_VERSION
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.layout import run_locating_questions
from app.services.imports.stages.mineru import run_mineru
from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
from app.utils.errors import BusinessError
from tests import mineru_region_fixtures
from tests.conftest import TestSessionLocal
from tests.mineru_region_fixtures import (
    ADMIN,
    FakeMinerUClient,
    RecordingGateway,
    USER_ID,
    _snapshot,
    confirm_kwargs,
    install_gateway,
    mineru_result,
    seed_region_job,
)
from tests.snapshot_support import (
    DbStorageSnapshot,
    capture_db_and_storage_snapshot,
    restore_db_and_storage_snapshot,
)

_DEFAULT_STANDARD_PDF = mineru_region_fixtures.standard_pdf
_FALLBACK_FERNET_KEY = Fernet.generate_key().decode()
_SEED_SNAPSHOT_CACHE: dict[tuple[str, str, str], DbStorageSnapshot] = {}


@pytest.fixture
def sessions(clean_business_tables, sync_session_factory):
    del clean_business_tables
    return sync_session_factory


class Gateway(RecordingGateway):
    """记录文本/视觉调用；任何未预期的模型对话直接断言失败。"""

    def __init__(self):
        super().__init__()
        self.text_calls = []

    async def chat(self, **kwargs):
        messages = kwargs.get("messages") or []
        if isinstance(messages[0].get("content"), str) and "只整理下面" in messages[0]["content"]:
            self.text_calls.append(json.loads(messages[1]["content"]))
            raw = {"question_key": json.loads(messages[1]["content"])["question_key"], "stem_markdown": "旧路线题干",
                   "options": [], "answer": "", "solution": "", "formulas": [], "figure_refs": [],
                   "source_refs": {"stem_markdown": [], "answer": [], "solution": []}, "problems": []}
            return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(raw, ensure_ascii=False)}}]}
        return await super().chat(**kwargs)


def seed(session, tmp_path, monkeypatch, *, version=BLOCK_FIELDS_VERSION, edition="student"):
    """整卷 MinerU → 定位 → 裁剪确认；返回可继续断言的任务与替身。"""
    storage_root = tmp_path / "storage"
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)
    if not (settings.MODEL_SECRET_ENCRYPTION_KEY or "").strip():
        monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", _FALLBACK_FERNET_KEY)
    current_key = str(settings.MODEL_SECRET_ENCRYPTION_KEY or "")
    gateway = Gateway()
    install_gateway(monkeypatch, gateway)
    monkeypatch.setattr("app.services.imports.recognition_execution.get_model_http_gateway", lambda: gateway)

    cache_key = (current_key, str(version), str(edition))
    is_clean_default = (
        mineru_region_fixtures.standard_pdf is _DEFAULT_STANDARD_PDF
        and session.scalar(select(ImportJob.id).limit(1)) is None
        and session.scalar(select(ModelProvider.id).limit(1)) is None
    )
    cached = _SEED_SNAPSHOT_CACHE.get(cache_key) if is_clean_default else None
    if cached is not None:
        meta = restore_db_and_storage_snapshot(session, storage_root, cached)
        seeded = meta["seeded"]
        job = session.get(ImportJob, seeded["job_id"])
        whole = FakeMinerUClient(mineru_result(tmp_path))
        whole.submit_calls = 1
        whole.poll_calls = 1
        whole.submitted_names = list(meta["submitted_names"])
        return job, seeded, gateway, whole, meta["detail"]

    seeded = seed_region_job(session, settings.STORAGE_ROOT)
    job = session.get(ImportJob, seeded["job_id"])
    inputs = dict(job.stage_inputs)
    if version == BLOCK_FIELDS_VERSION:
        inputs.pop("extract_binding", None)
    else:
        binding = session.get(ModelBinding, uuid.UUID(inputs["extract_binding"]["binding_id"]))
        inputs["extract_binding"] = _snapshot(binding, operation="question_extract_text", images=False)
    inputs.update(recognition_mode="mineru_llm", reuse_policy=REUSE_POLICY,
                  reuse_extraction_version=version, review_mode="manual", source_edition=edition)
    job.stage_inputs = inputs
    previous = session.get(ImportJob, seeded["old_job_id"])
    previous.created_at = job.created_at - timedelta(seconds=1)
    session.commit()
    whole = FakeMinerUClient(mineru_result(tmp_path))
    run_mineru(session, job.id, client=whole)
    run_locating_questions(session, job.id)
    session.refresh(job)
    assert job.status == ImportJobStatus.awaiting_region_review
    detail = region_detail(session, job.id, ADMIN)
    assert detail["reuse_extraction_version"] == version
    confirm_regions(session, job.id, detail["revision"], [], ADMIN, **confirm_kwargs(detail))
    session.refresh(job)
    if is_clean_default and cache_key not in _SEED_SNAPSHOT_CACHE:
        _SEED_SNAPSHOT_CACHE[cache_key] = capture_db_and_storage_snapshot(
            session,
            storage_root,
            encryption_key=current_key,
            metadata={
                "seeded": seeded,
                "detail": detail,
                "submitted_names": list(whole.submitted_names),
            },
        )
    return job, seeded, gateway, whole, detail


def active(session, job):
    return list(session.scalars(select(QuestionCandidate).where(
        QuestionCandidate.import_job_id == job.id,
        QuestionCandidate.status != CandidateStatus.superseded).order_by(QuestionCandidate.source_order)))


def test_block_fields_confirm_and_extract_need_no_text_binding_and_no_model_calls(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, gateway, whole, _ = seed(session, tmp_path, monkeypatch)
        assert "extract_binding" not in job.stage_inputs
        monkeypatch.setattr(reuse, "reparse_content", lambda *a, **k: pytest.fail("新策略不得回退单题 MinerU"))
        run_extracting_questions(session, job.id)
        rows = active(session, job)
        assert len(rows) == 2
        assert gateway.text_calls == [] and gateway.vision_calls == 0
        assert whole.submit_calls == 1
        # 字段阶段不得留下任何文本/视觉模型调用记录（定位标签调用除外）。
        for row in rows:
            evidence = row.split_evidence
            assert row.status == CandidateStatus.review_required
            assert evidence["model"] == {"kind": "program", "name": "deterministic_block_roles",
                                         "version": BLOCK_FIELDS_VERSION}
            assert evidence["extraction_method"] == "deterministic_block_roles"
            assert evidence["assembly"]["model_calls"] == 0
            assert evidence["reuse"]["status"] == "whole_reused"
            assert evidence["reuse"]["extraction_version"] == BLOCK_FIELDS_VERSION
            assert evidence["reuse"]["content_blocks"], "组装证据必须保留块级原文"
            # 旧人工复用（无规则 marker）仍强制人工审核，不被新默认升级。
            assert evidence["requires_human_review"] is True
        session.refresh(job)
        state = job.stage_states["extracting_questions"]
        assert state["model_calls"] == 0
        assert {phase for entry in state["questions"].values()
                for operations in entry["reuse_operations"].values()
                for phase in operations} == {"block_assembly"}


def test_field_stage_source_text_is_the_confirmed_original(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, _, _, _ = seed(session, tmp_path, monkeypatch)
        run_extracting_questions(session, job.id)
        rows = active(session, job)
        # 题号由 strip_original_question_no 单独承载，题干保留其余原文。
        assert [row.stem_text for row in rows] == ["已知集合 A", "求函数值"]
        assert rows[0].split_evidence["source_refs"]["stem_markdown"]


def test_availability_summary_and_freeze_do_not_require_a_text_model(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, _, _, _ = seed(session, tmp_path, monkeypatch)
        assert session.scalar(select(ModelBinding).where(ModelBinding.purpose == "question_extract_text")) is None
        # PDF 规则默认需要独立的 question_review 绑定，但不需要逐题文本/视觉模型。
        from tests.test_ai_review_engine import _seed_review_binding

        _seed_review_binding(session, session.get(ImportJob, job.id))
        monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
        monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test")

        async def inspect():
            async with TestSessionLocal() as db:
                options = await describe_recognition_options(db, USER_ID)
                # 历史复用构造：reuse_strategy=True 只保留给已有历史合同，不再是生产默认。
                selection = await freeze_region_selection(db, "mineru_llm", version="mineru-region-v1",
                                                          source_edition="student", reuse_strategy=True)
                return options, selection

        options, selection = asyncio.run(inspect())
    # 选项摘要描述新的默认路线：PDF 块角色规则组装，不再要求视觉识别模型。
    assert options["mineru_region"]["available"] is True
    assert options["mineru_region"]["reason"] is None
    assert options["mineru_region"]["recognition_mode"] == "mineru"
    assert options["mineru_region"]["recognition_strategy"] == "rule-assembly-ai-review-v1"
    assert options["mineru_region"]["reuse_policy"] == REUSE_POLICY
    assert options["mineru_region"]["reuse_extraction_version"] == BLOCK_FIELDS_VERSION
    assert options["mineru_region"]["model_name"] is None
    assert options["zjw_mineru_region"]["deprecated"] is True
    assert options["zjw_mineru_region"]["deprecation_reason"]
    assert selection["reuse_extraction_version"] == BLOCK_FIELDS_VERSION
    assert "extract_binding" not in selection
    assert execution_summary(selection)["complete"] is True
    assert incomplete_reason(selection) is None
    assert "extract_binding" not in dict(snapshot_bindings(selection))
    summary = {row["key"]: row["value"] for row in execution_summary(selection)["values"]}
    assert summary["reuse_extraction_version"] == BLOCK_FIELDS_VERSION
    assert not [key for key in summary if key.startswith("extract_binding.")]


def test_execution_config_requires_extract_binding_only_for_v1(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        seed(session, tmp_path, monkeypatch)
        monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
        monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test")

        async def freeze():
            async with TestSessionLocal() as db:
                return await freeze_region_selection(db, "mineru_llm", version="mineru-region-v1", reuse_strategy=True)

        selection = asyncio.run(freeze())
    v1 = {**selection, "reuse_extraction_version": REUSE_VERSION,
          "extract_binding": {**selection["layout_binding"], "purpose": "question_extract_text",
                              "requested_purpose": "question_extract_text"}}
    assert execution_summary(v1)["complete"] is True
    assert "extract_binding" in dict(snapshot_bindings(v1))
    without_binding = {key: value for key, value in v1.items() if key != "extract_binding"}
    assert execution_summary(without_binding)["complete"] is False
    for broken in ({**selection, "reuse_extraction_version": "confirmed-block-fields-v9"},
                   {key: value for key, value in selection.items() if key != "reuse_extraction_version"}):
        # 未知/缺失版本一律显式拒绝：预览不得标成可继承，也不静默当作任一路线。
        assert "版本" in (incomplete_reason(broken) or "")
        assert execution_summary(broken)["complete"] is False
        assert not [row for row in execution_summary(broken)["values"]
                    if row["key"].startswith("extract_binding.")]


def test_unknown_version_is_refused_instead_of_falling_back(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, gateway, _, _ = seed(session, tmp_path, monkeypatch)
        job.stage_inputs = {**job.stage_inputs, "reuse_extraction_version": "confirmed-block-fields-v9"}
        session.commit()
        with pytest.raises(BusinessError):
            reuse.run_reuse_extract(session, job.id)
        assert active(session, job) == []
        assert gateway.text_calls == [] and gateway.vision_calls == 0


def test_confirmed_roles_gate_rejects_tampered_roles_and_geometry(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, _, _, _ = seed(session, tmp_path, monkeypatch)
        regions = job.stage_outputs["regions"]
        context = read_label_context(session, job, regions)
        draft = regions["draft_bundles"]["q0001"]
        assert require_bundle_roles(draft, context) == draft["block_roles"]
        assert draft["block_role_version"] == BLOCK_FIELDS_VERSION
        tampered = deepcopy(draft)
        tampered["block_roles"][0]["role"] = "option" if tampered["block_roles"][0]["role"] != "option" else "answer"
        with pytest.raises(BusinessError) as changed:
            require_bundle_roles(tampered, context)
        assert "重新确认裁剪" in changed.value.message
        moved = deepcopy(draft)
        moved["parts"][0]["rect"] = [0, 0, 1, 1]
        with pytest.raises(BusinessError):
            require_bundle_roles(moved, context)
        legacy = {key: value for key, value in draft.items() if key != "block_role_version"}
        with pytest.raises(BusinessError):
            require_bundle_roles(legacy, context)


def test_fingerprint_tracks_fine_roles_and_ignores_unused_text_binding(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, _, _, _ = seed(session, tmp_path, monkeypatch)
        inputs = dict(job.stage_inputs)
        drafts = job.stage_outputs["regions"]["draft_bundles"]
        first, second = drafts["q0001"], drafts["q0002"]
        baseline = bundle_input_fingerprint(first, inputs)
        other_baseline = bundle_input_fingerprint(second, inputs)
        # 几何完全不变，只改细角色：本题指纹必须失效。
        changed = deepcopy(first)
        changed["block_roles"][0]["role"] = "option"
        changed["bundle_hash"] = compute_bundle_hash(changed)
        assert bundle_input_fingerprint(changed, inputs) != baseline
        # 新策略不读取的文本绑定变化不算本题重组。
        assert bundle_input_fingerprint(first, {**inputs, "extract_binding": {"binding_id": str(uuid.uuid4()), "config_version": 99}}) == baseline
        # 无关题目的材料变化不影响本题指纹。
        assert bundle_input_fingerprint(second, inputs) == other_baseline
        without_roles = {key: value for key, value in first.items() if key not in {"block_roles", "block_role_version"}}
        with pytest.raises(BusinessError):
            bundle_input_fingerprint(without_roles, inputs)


def test_v1_history_keeps_text_model_path_and_version(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, gateway, _, _ = seed(session, tmp_path, monkeypatch, version=REUSE_VERSION)
        run_extracting_questions(session, job.id)
        rows = active(session, job)
        assert len(rows) == 2 and len(gateway.text_calls) == 2 and gateway.vision_calls == 0
        for row in rows:
            assert row.split_evidence["reuse"]["extraction_version"] == REUSE_VERSION
            assert row.split_evidence["model"]["binding_id"] == job.stage_inputs["extract_binding"]["binding_id"]
            assert "assembly" not in row.split_evidence
        session.refresh(job)
        assert job.stage_states["extracting_questions"]["model_calls"] == 2


def test_cancelled_job_publishes_no_candidate(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, _, gateway, _, _ = seed(session, tmp_path, monkeypatch)
        job.cancel_requested = True
        session.commit()
        try:
            run_extracting_questions(session, job.id)
        except ImportStageSuperseded:
            pass
        assert active(session, job) == []
        assert gateway.text_calls == [] and gateway.vision_calls == 0


def _edit_manually(session, row):
    """把候选改成人工修订后的状态：内容、版本与审核人都由人工决定。"""
    row.stem_text = "人工修订题干"
    row.answer_text = "人工答案"
    row.options_json = {"options": [{"label": "A", "text": "人工选项"}]}
    row.version = row.version + 1
    row.reviewed_by = USER_ID
    session.commit()
    return {
        "id": row.id, "version": row.version, "stem": row.stem_text,
        "answer": row.answer_text, "options": row.options_json,
        "fingerprint": row.split_evidence["input_fingerprint"],
    }


def _all_candidates(session, job):
    return list(session.scalars(
        select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)
    ))


def test_unchanged_confirmation_retry_keeps_manual_candidate_content_and_fields(sessions, tmp_path, monkeypatch):
    """未变 bundle、相同确认版本的提取重试：人工内容、字段与确认材料都不被改写。"""
    with sessions() as session:
        job, _, gateway, _, _ = seed(session, tmp_path, monkeypatch)
        run_extracting_questions(session, job.id)
        rows = active(session, job)
        assert len(rows) == 2
        edited = rows[0]
        human = _edit_manually(session, edited)
        ids = [row.id for row in rows]
        reopened = reopen_regions(session, job.id, job.stage_outputs["regions"]["revision"], ADMIN)
        confirm_regions(session, job.id, reopened["revision"], [], ADMIN, **confirm_kwargs(reopened))
        run_extracting_questions(session, job.id)
        session.refresh(edited)
        assert [row.id for row in active(session, job)] == ids
        assert edited.status == CandidateStatus.review_required
        assert (edited.stem_text, edited.answer_text, edited.options_json) == (
            human["stem"], human["answer"], human["options"])
        assert edited.reviewed_by == USER_ID
        # 乐观锁版本只允许前进（保留行的簿记更新会自增一次），人工编辑不被回滚。
        assert edited.version >= human["version"]
        # 确认版本与材料摘要不变，重试沿用同一输入指纹。
        assert edited.split_evidence["input_fingerprint"] == human["fingerprint"]
        # 没有墓碑，也没有多出来的候选；重试仍不调用任何文本/视觉模型。
        assert len(_all_candidates(session, job)) == 2
        assert gateway.text_calls == [] and gateway.vision_calls == 0


def test_confirmed_role_change_supersedes_manual_candidate_instead_of_overwriting(sessions, tmp_path, monkeypatch):
    """确认后人工改块角色：重试必须墓碑人工候选并插入新的组装结果，不静默覆盖或沿用。"""
    with sessions() as session:
        job, _, gateway, _, _ = seed(session, tmp_path, monkeypatch)
        run_extracting_questions(session, job.id)
        rows = active(session, job)
        edited, kept = rows[0], rows[1]
        human = _edit_manually(session, edited)
        kept_before = (kept.id, kept.version, kept.stem_text)
        regions = job.stage_outputs["regions"]
        before_hash = regions["draft_bundles"]["q0001"]["bundle_hash"]
        block_id = regions["draft_bundles"]["q0001"]["parts"][0]["block_ids"][0]
        reopened = reopen_regions(session, job.id, regions["revision"], ADMIN)
        stored = read_json_artifact(
            session, job, regions.get("manifest_artifact_id"),
            expected_types={"question_region_manifest"},
        )
        payload = parse_region_manifest(stored, page_count=regions["page_count"])
        payload = {
            **payload,
            "block_overrides": [
                *(payload.get("block_overrides") or []),
                {"block_id": block_id, "owner_type": "question", "owner_key": "q0001", "role": "question_body"},
            ],
        }
        saved = save_regions(session, job.id, reopened["revision"], payload, ADMIN)
        # 人工角色覆盖进入确认材料，且必须改变材料摘要，否则本题指纹不会失效。
        sealed = job.stage_outputs["regions"]["draft_bundles"]["q0001"]
        assert [(row["role"], row.get("role_locked")) for row in sealed["block_roles"]] == [("question_body", True)]
        assert sealed["bundle_hash"] == saved["draft_bundle_hashes"]["q0001"] != before_hash
        confirm_regions(session, job.id, saved["revision"], [], ADMIN, **confirm_kwargs(saved))
        run_extracting_questions(session, job.id)
        session.refresh(edited)
        # 人工候选保留为历史：内容不被覆盖，也没有被静默沿用。
        assert edited.status == CandidateStatus.superseded
        assert edited.split_evidence["superseded_reason"] == "source_changed"
        assert (edited.stem_text, edited.answer_text, edited.options_json) == (
            human["stem"], human["answer"], human["options"])
        assert edited.version >= human["version"]
        current = active(session, job)
        by_key = {row.split_evidence["question_key"]: row for row in current}
        assert len(current) == 2 and set(by_key) == {"q0001", "q0002"}
        fresh = by_key["q0001"]
        assert fresh.id != human["id"] and fresh.status == CandidateStatus.review_required
        # 新候选来自改角色后的确认材料，不是人工文本的副本。
        assert fresh.split_evidence["input_fingerprint"] != human["fingerprint"]
        assert fresh.split_evidence["input_fingerprint"] == bundle_input_fingerprint(sealed, job.stage_inputs)
        assert fresh.split_evidence["bundle_hash"] == sealed["bundle_hash"]
        assert "人工" not in (fresh.stem_text or "")
        assert fresh.split_evidence["assembly"]["version"] == BLOCK_FIELDS_VERSION
        assert fresh.split_evidence["assembly"]["model_calls"] == 0
        # 未改角色的题仍然保留原行，不因邻题重算而重发。
        assert by_key["q0002"].id == kept_before[0]
        assert by_key["q0002"].stem_text == kept_before[2]
        assert gateway.text_calls == [] and gateway.vision_calls == 0
