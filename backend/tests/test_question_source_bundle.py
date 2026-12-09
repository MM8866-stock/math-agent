"""question-source-bundle 的纯测试。不连接测试库。"""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import os
import shutil
import struct
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

import pymupdf
import pytest

from app.config import settings
from app.models import (
    File,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ProcessingArtifact,
)
from app.services.imports import question_source_bundle as bundles
from app.services.imports import question_source_bundle_io as bundle_io
from app.services.imports.mineru_snapshot import canonical_hash
from app.services.questions.figure_references import validate_question_figures_sync
from app.services.questions.publishing import _require_mineru_source
from app.services.questions.source_review import crop_confirmed_part_png
from app.utils.errors import BusinessError, ErrorCode

CONFIRMED_AT = "2026-09-25T08:00:00+00:00"
LATER_AT = "2026-09-25T09:00:00+00:00"


class FakeDB:
    """内存假会话：登记文件与产物行，并在提交时断言模块不应提交事务。"""
    def __init__(self):
        self.files = {}
        self.artifacts = []
        self.pending = []
        self.commits = 0

    def add(self, obj):
        """把对象放入待刷新列表。"""
        self.pending.append(obj)

    def flush(self):
        """为待新增对象补 id，并把文件行登记进内存表。"""
        for obj in self.pending:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
            if isinstance(obj, File):
                self.files[obj.id] = obj
        self.pending.clear()

    def get(self, model, ident):
        """按模型与主键返回文件或产物行。"""
        if model is File:
            return self.files.get(ident)
        if model is ProcessingArtifact:
            return next((item for item in self.artifacts if item.id == ident), None)
        return None

    def commit(self):
        """累加提交次数后断言材料包模块不能提交调用方事务。"""
        self.commits += 1
        raise AssertionError("材料包模块不能提交调用方事务")


@pytest.fixture
def stored(monkeypatch):
    """构造隔离的存储目录与假会话，产出（会话、根目录）二元组。"""
    # 隔离 runner 会清空环境变量，因此这里回退到系统临时目录（本机仍优先使用 PI_SCRATCH_DIR）。
    root = Path(os.environ.get("PI_SCRATCH_DIR") or tempfile.gettempdir()) / "question-source-bundle" / uuid.uuid4().hex
    root.mkdir(parents=True)
    monkeypatch.setattr(settings, "STORAGE_ROOT", root)
    db = FakeDB()

    def get_or_create(session, job_id, artifact_type, version, *, file_id, stage, checksum, artifact_metadata):
        assert session is db
        for artifact in db.artifacts:
            if (
                artifact.import_job_id == job_id
                and artifact.artifact_type == artifact_type
                and artifact.artifact_version == version
            ):
                return artifact
        artifact = ProcessingArtifact(
            id=uuid.uuid4(),
            import_job_id=job_id,
            file_id=file_id,
            stage=stage,
            artifact_type=artifact_type,
            artifact_version=version,
            checksum=checksum,
            artifact_metadata=artifact_metadata,
        )
        db.artifacts.append(artifact)
        return artifact

    monkeypatch.setattr(bundle_io, "get_or_create_artifact", get_or_create)
    monkeypatch.setattr(bundles, "get_or_create_artifact", get_or_create)
    try:
        yield db, root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_hash_ignores_revision_ids_confirmation_and_path():
    """确认材料包哈希忽略修订 id、确认信息与路径，但跟踪配图载荷。"""
    original = _draft()
    moved = _draft(
        region_revision=9,
        parts=[_part(image_artifact_id=str(uuid.uuid4()))],
        crop_pdf_artifact_id=str(uuid.uuid4()),
        crop_pdf_sha256=_digest("another-pdf-container"),
    )
    assert original["bundle_hash"] == moved["bundle_hash"]
    assert original["parts"][0]["part_id"] == moved["parts"][0]["part_id"]
    reordered = _draft(source_order=8)
    assert reordered["source_order"] == 8
    assert reordered["bundle_hash"] == original["bundle_hash"]
    sealed = {**original, "confirmed_by": "teacher", "confirmed_at": CONFIRMED_AT}
    assert bundles.compute_bundle_hash(sealed) == original["bundle_hash"]
    figure = _figure(original["parts"][0], path="/api/v1/imports/other/question-source-bundles/q0001/figures/f0123456789abcdef")
    with_figure = _draft(parts=original["parts"], figure_assets=[figure])
    relocated = _draft(
        parts=original["parts"],
        figure_assets=[_figure(original["parts"][0], path="/api/v1/imports/00000000-0000-0000-0000-000000000000/question-source-bundles/q0001/figures/f0123456789abcdef")],
    )
    assert with_figure["bundle_hash"] == relocated["bundle_hash"]
    payload = bundles._hash_payload(with_figure)
    assert "region_revision" not in payload
    assert "source_order" not in payload
    assert "confirmed_by" not in payload
    assert "confirmed_at" not in payload
    assert "path" not in payload
    assert "artifact_id" not in payload
    assert "crop_pdf_sha256" not in payload
    assert "path" not in payload["figure_assets"][0]
    assert payload["mineru_artifact_hash"] == with_figure["mineru_artifact_hash"]
    assert payload["source_sha256"] == with_figure["source_sha256"]
    assert payload["figure_assets"][0]["sha256"] == figure["sha256"]
    changed_parse = _draft(mineru_artifact_hash=_digest("layout-and-content"))
    assert changed_parse["bundle_hash"] != original["bundle_hash"]
    payload_hash = bundles.compute_bundle_hash(with_figure)
    assert payload_hash == with_figure["bundle_hash"]
    assert with_figure["parts"][0]["source"] == "manual"
    assert with_figure["parts"][0]["block_ids"] == ["b1"]


def test_hash_changes_for_image_shared_role_order_and_dpi():
    """确认哈希随图片、共享角色、顺序与 dpi 变化，并正确推导答案状态。"""
    base = _draft(parts=[_part(), _part(rect=[10, 520, 400, 900], image_sha256=_digest("png-b"), block_ids=["b2"])])
    changed_image = _draft(parts=[_part(image_sha256=_digest("png-changed")), _part(rect=[10, 520, 400, 900], image_sha256=_digest("png-b"), block_ids=["b2"])])
    changed_role = _draft(parts=[_part(role="continuation"), _part(rect=[10, 520, 400, 900], image_sha256=_digest("png-b"), block_ids=["b2"])])
    changed_order = _draft(parts=[_part(rect=[10, 520, 400, 900], image_sha256=_digest("png-b"), block_ids=["b2"]), _part()])
    changed_dpi = _draft(crop_dpi=192, parts=base["parts"])
    shared = _draft(parts=base["parts"], shared_material_refs=[{"material_key": "stem", "part_ids": [base["parts"][0]["part_id"]], "question_keys": ["q0001"]}])
    shared_wider = _draft(parts=base["parts"], shared_material_refs=[{"material_key": "stem", "part_ids": [base["parts"][0]["part_id"]], "question_keys": ["q0001", "q0002"]}])
    other_question = _draft(question_key="q0002", question_no="2", parts=[_part(rect=[0, 0, 100, 100], image_sha256=_digest("other"))])

    assert len({base["bundle_hash"], changed_image["bundle_hash"], changed_role["bundle_hash"], changed_order["bundle_hash"], changed_dpi["bundle_hash"], shared["bundle_hash"], shared_wider["bundle_hash"]}) == 7
    assert other_question["bundle_hash"] != base["bundle_hash"]
    untouched = _draft(parts=base["parts"])
    assert untouched["bundle_hash"] == base["bundle_hash"]
    assert shared["answer_state"] == "unknown"
    assert _draft(parts=[_part(role="answer")], answer_in_source=False)["answer_state"] == "selected"
    assert _draft(answer_in_source=False)["answer_state"] == "source_absent"
    assert _draft(answer_in_source=True)["answer_state"] == "not_selected"

def test_confirm_roundtrip_survives_success_and_does_not_commit(stored):
    """确认确认流程可往返读取且不提交调用方事务，输入指纹随来源版本变化。"""
    db, _root = stored
    job = _job(ImportJobStatus.succeeded)
    pdf = _page_pdf()
    pngs = [_solid_png(180), _solid_png(40)]
    _prepare(db, job, pdf, pngs)
    draft = _stored_draft(db, job, pngs)
    state = bundles.confirm_question_source_bundles(
        db, job, [draft], confirmed_by="teacher-1", confirmed_at=CONFIRMED_AT
    )
    assert job.status is ImportJobStatus.succeeded
    assert db.commits == 0
    assert state["active"] is True
    assert state["confirmed_revision"] == 3
    assert job.stage_outputs["regions"]["confirmed_revision"] == 3
    pointer = state["questions"]["q0001"]
    assert pointer["question_key"] == "q0001"
    assert pointer["source_order"] == 1
    assert pointer["bundle_hash"] == draft["bundle_hash"]
    loaded = bundles.load_confirmed_bundle(db, job, "q0001", expected_hash=draft["bundle_hash"])
    cropped_pdf, cropped_pngs = bundles.read_bundle_materials(db, job, loaded)
    assert cropped_pngs == pngs
    bundle_io.assert_pdf_matches_pngs(cropped_pdf, pngs)
    assert loaded["confirmed_by"] == "teacher-1"
    assert loaded["bundle_hash"] == draft["bundle_hash"]
    fingerprint = bundles.bundle_input_fingerprint(loaded, _stage_inputs())
    noisy = _stage_inputs()
    noisy["region_revision"] = 99
    noisy["artifact_id"] = str(uuid.uuid4())
    noisy["extract_binding"] = {**noisy["extract_binding"], "api_key": "another-secret"}
    noisy["request_parameters"] = {
        "temperature": 0,
        "max_output_tokens": 4096,
        "region_revision": 4,
        "api_key": "nope",
    }
    assert bundles.bundle_input_fingerprint(loaded, noisy) == fingerprint
    changed = dict(_stage_inputs())
    changed["extract_binding"] = {**changed["extract_binding"], "config_version": 3}
    assert bundles.bundle_input_fingerprint(loaded, changed) != fingerprint
    assert bundles.bundle_input_fingerprint(loaded, {**_stage_inputs(), "source_edition": "student"}) != fingerprint
    assert bundles.bundle_input_fingerprint(loaded, {**_stage_inputs(), "source_edition": "annotated"}) != fingerprint
    assert bundles.bundle_input_fingerprint(loaded, {**_stage_inputs(), "source_edition": None}) == fingerprint


def test_fingerprint_accepts_list_valued_frozen_request_parameters(stored):
    """冻结请求参数带列表型模型能力时指纹仍可计算，且列表变化会改变指纹。

    回归：模型容量与思考级别改为热读取后，冻结的 request_parameters 会带
    ``thinking_levels`` 列表，旧实现只接受标量，导致提取阶段报“精识别输入无效”。
    """

    db, _root = stored
    job = _job(ImportJobStatus.succeeded)
    pngs = [_solid_png(180), _solid_png(40)]
    _prepare(db, job, _page_pdf(), pngs)
    draft = _stored_draft(db, job, pngs)
    bundles.confirm_question_source_bundles(
        db, job, [draft], confirmed_by="teacher-1", confirmed_at=CONFIRMED_AT
    )
    loaded = bundles.load_confirmed_bundle(db, job, "q0001", expected_hash=draft["bundle_hash"])

    def with_parameters(**parameters):
        inputs = _stage_inputs()
        inputs["extract_binding"] = {
            **inputs["extract_binding"],
            "request_parameters": parameters,
        }
        return inputs

    fingerprint = bundles.bundle_input_fingerprint(
        loaded,
        with_parameters(thinking_levels=["high"], context_window=1000000, supports_reasoning=True),
    )
    assert fingerprint
    assert bundles.bundle_input_fingerprint(
        loaded,
        with_parameters(thinking_levels=["max"], context_window=1000000, supports_reasoning=True),
    ) != fingerprint
    assert bundles.bundle_input_fingerprint(
        loaded,
        with_parameters(thinking_levels=["high"], context_window=500000, supports_reasoning=True),
    ) != fingerprint
    assert bundles.bundle_input_fingerprint(
        loaded,
        with_parameters(thinking_levels=["high"], context_window=1000000, supports_reasoning=True),
    ) == fingerprint


def test_assembly_fingerprint_versions_new_notes_contract_without_invalidating_history():
    from app.services.imports.layout_config import mineru_layout_config, mineru_layout_config_v6
    from app.services.imports.layout_text_semantics import LABEL_CONTRACT_SOURCE_COMPLETE_V1
    from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, REUSE_POLICY

    bundle = _draft()
    bundle["block_role_version"] = BLOCK_FIELDS_VERSION
    bundle["block_roles"] = [{
        "part_id": bundle["parts"][0]["part_id"], "block_id": "b1",
        "owner_type": "question", "owner_key": "q0001", "role": "question_start",
    }]
    bundle["bundle_hash"] = bundles.compute_bundle_hash(bundle)
    inputs = {
        "pipeline_version": "mineru-region-v1", "recognition_mode": "vision_llm",
        "review_policy": "two-human-gates-v1", "reuse_policy": REUSE_POLICY,
        "reuse_extraction_version": BLOCK_FIELDS_VERSION, "mineru_config": {}, "source_edition": "annotated",
    }
    frozen = mineru_layout_config_v6()
    frozen_v1 = {**frozen, "label_contract_version": LABEL_CONTRACT_SOURCE_COMPLETE_V1}
    old_fingerprint = canonical_hash({**inputs, "bundle_hash": bundle["bundle_hash"]})

    for config in (frozen, frozen_v1):
        assert bundles.bundle_input_fingerprint(bundle, {**inputs, "layout_config": config}) == old_fingerprint
    current = mineru_layout_config()
    fingerprint = bundles.bundle_input_fingerprint(bundle, {**inputs, "layout_config": current})
    assert fingerprint != old_fingerprint
    assert fingerprint == canonical_hash({
        **inputs, "bundle_hash": bundle["bundle_hash"], "label_contract_version": current["label_contract_version"],
    })


def test_visual_fingerprint_separates_v2_and_rejects_unknown_contract():
    from app.services.imports.layout_config import mineru_layout_config

    bundle = _draft()
    current = mineru_layout_config()

    def fingerprint(config):
        return bundles.bundle_input_fingerprint(bundle, {**_stage_inputs(), "layout_config": config})

    legacy = {k: v for k, v in current.items() if k != "label_contract_version"}
    assert fingerprint(legacy) == fingerprint({**current, "label_contract_version": "source-complete-v1"})
    assert fingerprint(current) != fingerprint(legacy)
    with pytest.raises(BusinessError, match="定位契约不受支持"):
        fingerprint({**current, "label_contract_version": "source-complete-v99"})


def test_fingerprint_rejects_unhashable_request_parameters(stored):
    """指纹只接受标量与标量列表；嵌套结构或超长列表必须显式拒绝。"""

    db, _root = stored
    job = _job(ImportJobStatus.succeeded)
    pngs = [_solid_png(180)]
    _prepare(db, job, _page_pdf(), pngs)
    draft = _stored_draft(db, job, pngs)
    bundles.confirm_question_source_bundles(
        db, job, [draft], confirmed_by="teacher-1", confirmed_at=CONFIRMED_AT
    )
    loaded = bundles.load_confirmed_bundle(db, job, "q0001", expected_hash=draft["bundle_hash"])
    inputs = _stage_inputs()
    for value in ({"nested": 1}, [{"nested": 1}], ["x"] * 21):
        inputs["extract_binding"] = {
            **inputs["extract_binding"],
            "request_parameters": {"thinking_levels": value},
        }
        with pytest.raises(BusinessError, match="精识别输入无效"):
            bundles.bundle_input_fingerprint(loaded, inputs)


def test_reopen_preserves_bytes_and_later_confirm_keeps_history(stored):
    """确认重开保留字节，后续确认保留历史且不提交事务。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(90)]
    _prepare(db, job, _page_pdf(), pngs)
    draft = _stored_draft(db, job, pngs)
    bundles.confirm_question_source_bundles(db, job, [draft], confirmed_by="teacher-1", confirmed_at=CONFIRMED_AT)
    first = _bundle_artifacts(db)
    assert len(first) == 1
    original = _artifact_bytes(db, root, first[0])
    same = bundles.confirm_question_source_bundles(db, job, [draft], confirmed_by="teacher-1", confirmed_at=CONFIRMED_AT)
    assert same["questions"]["q0001"]["artifact_id"] == str(first[0].id)
    assert len(_bundle_artifacts(db)) == 1
    bundles.reopen_question_source_bundles(db, job)
    assert _artifact_bytes(db, root, first[0]) == original
    with pytest.raises(BusinessError, match="重新打开") as opened:
        bundles.load_confirmed_bundle(db, job, "q0001")
    assert opened.value.code is ErrorCode.VALIDATION_ERROR
    bundles.confirm_question_source_bundles(
        db, job, [draft], confirmed_by="teacher-2", confirmed_at=LATER_AT
    )
    assert _artifact_bytes(db, root, first[0]) == original
    assert len(_bundle_artifacts(db)) == 2
    reloaded = bundles.load_confirmed_bundle(db, job, "q0001")
    assert reloaded["bundle_hash"] == draft["bundle_hash"]
    assert reloaded["confirmed_by"] == "teacher-2"
    assert db.commits == 0


def test_cancelled_stale_missing_and_wrong_hash_are_rejected(stored):
    """确认已取消、过期、缺失与哈希不符的材料包都被拒绝。"""
    db, _root = stored
    job = _job()
    pngs = [_solid_png(70)]
    _prepare(db, job, _page_pdf(), pngs)
    draft = _stored_draft(db, job, pngs)
    bundles.confirm_question_source_bundles(db, job, [draft], confirmed_by="teacher-1", confirmed_at=CONFIRMED_AT)
    with pytest.raises(BusinessError) as wrong:
        bundles.load_confirmed_bundle(db, job, "q0001", expected_hash=_digest("nope"))
    assert wrong.value.code is ErrorCode.VERSION_CONFLICT
    regions = dict(job.stage_outputs["regions"])
    regions["revision"] = 4
    job.stage_outputs = {**job.stage_outputs, "regions": regions}
    with pytest.raises(BusinessError, match="过期") as stale:
        bundles.load_confirmed_bundle(db, job, "q0001")
    assert stale.value.code is ErrorCode.VERSION_CONFLICT
    regions["revision"] = 3
    job.stage_outputs = {**job.stage_outputs, "regions": regions}
    job.status = ImportJobStatus.cancelled
    with pytest.raises(BusinessError, match="已取消") as cancelled:
        bundles.load_confirmed_bundle(db, job, "q0001")
    assert cancelled.value.code is ErrorCode.VALIDATION_ERROR
    empty = _job()
    with pytest.raises(BusinessError, match="重新打开"):
        bundles.load_confirmed_bundle(db, empty, "q0001")


def test_cross_job_and_corrupt_bytes_are_rejected(stored, monkeypatch):
    """确认跨任务访问与字节损坏都被拒绝。"""
    db, root = stored
    monkeypatch.setattr(bundle_io, "crop_exact_png", _forbidden_crop)
    job = _job()
    pngs = [_solid_png(120)]
    _prepare(db, job, _page_pdf(), pngs)
    draft = _stored_draft(db, job, pngs)
    bundles.confirm_question_source_bundles(db, job, [draft], confirmed_by="teacher-1", confirmed_at=CONFIRMED_AT)
    loaded = bundles.load_confirmed_bundle(db, job, "q0001")
    other = _job()
    _prepare(db, other, _page_pdf(), [_solid_png(15)])
    foreign_preview = other.stage_outputs["regions"]["crops"]["preview_ids"][0]
    other.stage_outputs = {
        **other.stage_outputs,
        "regions": job.stage_outputs["regions"],
    }
    with pytest.raises(BusinessError) as foreign:
        bundles.load_confirmed_bundle(db, other, "q0001")
    assert foreign.value.code is ErrorCode.RESOURCE_NOT_FOUND
    stolen = dict(loaded)
    stolen["parts"] = [{**loaded["parts"][0], "image_artifact_id": foreign_preview}]
    stolen["image_artifact_ids"] = [foreign_preview]
    with pytest.raises(BusinessError) as swapped:
        bundles.read_bundle_materials(db, job, stolen)
    assert swapped.value.code is ErrorCode.RESOURCE_NOT_FOUND
    preview = db.get(File, uuid.UUID(draft["parts"][0]["image_artifact_id"] and _preview_file_id(db, job)))
    preview.sha256 = _digest("tampered")
    with pytest.raises(BusinessError, match="校验失败"):
        bundles.load_confirmed_bundle(db, job, "q0001")
    preview.sha256 = hashlib.sha256(pngs[0]).hexdigest()
    path = root / preview.storage_key
    data = bytearray(path.read_bytes())
    data[-1] ^= 1
    path.write_bytes(data)
    with pytest.raises(BusinessError, match="校验失败"):
        bundles.load_confirmed_bundle(db, job, "q0001")


def test_figure_assets_crop_mineru_or_record_missing(stored, monkeypatch):
    """确认配图资产按 MinerU 来源裁剪，无法裁剪时记录缺失。"""
    db, _root = stored
    job = _job()
    pdf = _marked_pdf()
    part_png = _solid_png(200)
    _prepare(db, job, pdf, [part_png])
    draft = _stored_draft(db, job, [part_png], rect=[80, 80, 760, 820])
    calls = {"crop": 0}
    real_crop = bundle_io.crop_exact_png

    def counting_crop(*args, **kwargs):
        calls["crop"] += 1
        return crop_confirmed_part_png(*args, **kwargs)

    monkeypatch.setattr(bundles, "crop_confirmed_part_png", counting_crop)
    missing, problems = bundles.build_figure_assets(
        db, job, question_key="q0001", parts=draft["parts"], requests=[{"source_part_id": draft["parts"][0]["part_id"]}],
        pdf_bytes=pdf, crop_dpi=170,
    )
    assert missing == []
    assert problems == [{"code": "figure_asset_missing", "source_part_id": draft["parts"][0]["part_id"]}]
    assert calls["crop"] == 0
    mineru_png = _solid_png(25)
    mineru = _persist(db, job, mineru_png, suffix=".png", filename="figure.png", mime="image/png", file_type="mineru_image", artifact_type="mineru_image")
    reused, reused_problems = bundles.build_figure_assets(
        db, job, question_key="q0001", parts=draft["parts"],
        requests=[{
            "source_part_id": draft["parts"][0]["part_id"],
            "rect": [120, 140, 420, 460],
            "mineru_artifact_id": str(mineru.id),
            "kind": "figure",
        }],
        pdf_bytes=pdf, crop_dpi=170,
    )
    assert reused_problems == []
    assert calls["crop"] == 0
    assert reused[0]["asset_kind"] == "mineru_image"
    assert reused[0]["artifact_id"] == str(mineru.id)
    assert reused[0]["sha256"] == hashlib.sha256(mineru_png).hexdigest()
    assert reused[0]["path"] == f"/api/v1/imports/{job.id}/question-source-bundles/q0001/figures/{reused[0]['figure_id']}"
    preview_id = draft["parts"][0]["image_artifact_id"]
    cropped, cropped_problems = bundles.build_figure_assets(
        db, job, question_key="q0001", parts=draft["parts"],
        requests=[{
            "source_part_id": draft["parts"][0]["part_id"],
            "rect": [140, 160, 460, 520],
            "mineru_artifact_id": preview_id,
        }],
        pdf_bytes=pdf, crop_dpi=170,
    )
    assert cropped_problems == []
    assert cropped[0]["asset_kind"] == "question_figure"
    assert cropped[0]["artifact_id"] != preview_id
    assert calls["crop"] == 1
    whole = real_crop(pdf, 1, draft["parts"][0]["rect"], 170)
    whole_art = _persist(db, job, whole, suffix=".png", filename="whole.png", mime="image/png", file_type="question_crop_preview", artifact_type="question_crop_preview")
    whole_part = {**draft["parts"][0], "image_artifact_id": str(whole_art.id), "image_sha256": hashlib.sha256(whole).hexdigest()}
    rejected, rejected_problems = bundles.build_figure_assets(
        db, job, question_key="q0001", parts=[whole_part],
        requests=[{"source_part_id": whole_part["part_id"], "rect": whole_part["rect"]}],
        pdf_bytes=pdf, crop_dpi=170,
    )
    assert rejected == []
    assert rejected_problems[0]["code"] == "figure_asset_missing"
    png = real_crop(pdf, 1, [100, 120, 700, 760], 170)
    _assert_crop_matches_page(pdf, png, [100, 120, 700, 760])
    bundle_io.assert_pdf_matches_pngs(_pdf_of([png]), [png])


@pytest.mark.parametrize("prebuilt", [False, True])
@pytest.mark.parametrize("reuse_mineru", [False, True])
def test_confirmed_auto_figure_passes_candidate_and_publication_checks(stored, monkeypatch, prebuilt, reuse_mineru):
    """确认已确认的自动配图能通过候选与发布校验。"""
    db, root = stored
    job = _job()
    pdf = _marked_pdf()
    part_png = _solid_png(200)
    _prepare(db, job, pdf, [part_png])
    draft = _stored_draft(db, job, [part_png], rect=[80, 80, 760, 820])
    part = draft["parts"][0]
    rect = [140, 160, 460, 520]
    request = {"source_part_id": part["part_id"], "rect": rect}
    mineru = None
    if reuse_mineru:
        mineru = _persist(
            db, job, _solid_png(25), suffix=".png", filename="figure.png",
            mime="image/png", file_type="mineru_image", artifact_type="mineru_image",
        )
        request["mineru_artifact_id"] = str(mineru.id)
    if prebuilt:
        figures, problems = bundles.build_figure_assets(
            db, job, question_key=draft["question_key"], parts=draft["parts"],
            requests=[request], pdf_bytes=pdf, crop_dpi=draft["crop_dpi"],
        )
        draft = {**draft, "figure_assets": figures, "problems": problems}
        draft["bundle_hash"] = bundles.compute_bundle_hash(draft)
    bundles.confirm_question_source_bundles(
        db, job, [draft], confirmed_by="teacher-1", confirmed_at=CONFIRMED_AT,
        figure_requests=None if prebuilt else {draft["question_key"]: [request]},
    )
    bundle = bundles.load_confirmed_bundle(db, job, draft["question_key"])
    assert bundle["problems"] == []
    figure = bundle["figure_assets"][0]
    artifact = db.get(ProcessingArtifact, uuid.UUID(figure["artifact_id"]))
    if reuse_mineru:
        assert artifact is mineru
        assert figure["asset_kind"] == artifact.artifact_type == "mineru_image"
        assert artifact.artifact_metadata == {}
    else:
        metadata = artifact.artifact_metadata
        assert metadata["bundle_hash"] == bundle["bundle_hash"]
        assert metadata["source_part_id"] == part["part_id"]
        assert metadata["derived_from"] == "confirmed_part_png"
        assert _artifact_bytes(db, root, artifact) == crop_confirmed_part_png(part_png, part["rect"], rect)

    def execute(_statement):
        file_rec = db.get(File, artifact.file_id)
        return SimpleNamespace(all=lambda: [(
            artifact.id, artifact.artifact_type, file_rec.mime_type,
            artifact.artifact_metadata, artifact.import_job_id,
        )])

    monkeypatch.setattr(db, "execute", execute, raising=False)
    figures = [{"artifact_id": figure["artifact_id"], "path": figure["path"]}]
    assert validate_question_figures_sync(db, figures, import_job_id=job.id) == figures
    candidate = SimpleNamespace(
        import_job_id=job.id,
        figures=figures,
        split_evidence={
            "question_key": bundle["question_key"],
            "bundle_hash": bundle["bundle_hash"],
            "materials": {
                "crop_pdf_sha256": bundle["crop_pdf_sha256"],
                "image_sha256": [part["image_sha256"]],
            },
            "figure_refs": [figure],
            "problems": [],
        },
    )
    _require_mineru_source(db, job, candidate)


@pytest.mark.parametrize("part_count", [7, 12])
def test_bundle_preserves_parts_beyond_removed_count_limit(part_count):
    """取消六片段限制后，不能截断片段或丢失其身份、顺序与图片摘要。"""
    parts = [
        _part(rect=[10, 20 + index * 40, 200, 50 + index * 40])
        for index in range(part_count)
    ]
    draft = _draft(parts=parts)
    assert len(draft["parts"]) == part_count
    assert [part["rect"] for part in draft["parts"]] == [part["rect"] for part in parts]
    assert [part["image_artifact_id"] for part in draft["parts"]] == [
        part["image_artifact_id"] for part in parts
    ]
    assert [part["image_sha256"] for part in draft["parts"]] == [
        part["image_sha256"] for part in parts
    ]
    assert len({part["part_id"] for part in draft["parts"]}) == part_count


def test_limits_and_module_boundary(stored):
    """片段不再按数量拒绝；题数、像素、单资产字节上限和模块边界仍生效。"""
    job = _job()
    with pytest.raises(BusinessError, match="题目数量超出上限"):
        bundles.confirm_question_source_bundles(
            FakeDB(), job, [{}] * 81, confirmed_by="teacher-1", confirmed_at=CONFIRMED_AT
        )
    wide = pymupdf.open()
    wide.new_page(width=2200, height=2200)
    wide_pdf = wide.tobytes()
    wide.close()
    with pytest.raises(BusinessError, match="像素超出上限"):
        bundle_io.crop_exact_png(wide_pdf, 1, [0, 0, 1000, 1000], 170)
    blob = _PNG_MAGIC + b"x" * (8 * 1024 * 1024)
    db, _root = stored
    with pytest.raises(BusinessError, match="超出允许范围"):
        _persist(
            db, _job(), blob, suffix=".png", filename="big.png", mime="image/png",
            file_type="question_figure", artifact_type="question_figure",
        )
    source = inspect.getsource(bundles) + inspect.getsource(bundle_io)
    assert "stages.extract" not in source
    assert "stages.layout" not in source


def _draft(**overrides):
    values = {
        "question_key": "q0001",
        "question_no": "1",
        "region_revision": 3,
        "source_sha256": _digest("source-pdf"),
        "mineru_artifact_hash": _digest("mineru-content"),
        "parts": [_part()],
        "crop_pdf_artifact_id": str(uuid.uuid4()),
        "crop_pdf_sha256": _digest("crop-pdf"),
        "crop_profile": "crop-v3-exact",
        "crop_dpi": 170,
        "source_order": 1,
    }
    values.update(overrides)
    return bundles.build_draft_bundle(**values)


def _part(**overrides):
    values = {
        "page_no": 1,
        "rect": [10, 20, 400, 500],
        "role": "question",
        "block_ids": ["b1"],
        "manual": True,
        "image_artifact_id": str(uuid.uuid4()),
        "image_sha256": _digest("png-a"),
    }
    values.update(overrides)
    return values


def _figure(part, **overrides):
    values = {
        "figure_id": "f0123456789abcdef",
        "source_part_id": part["part_id"],
        "page_no": part["page_no"],
        "rect": [30, 40, 180, 220],
        "artifact_id": str(uuid.uuid4()),
        "sha256": _digest("figure-bytes"),
        "path": "/api/v1/imports/11111111-1111-1111-1111-111111111111/question-source-bundles/q0001/figures/f0123456789abcdef",
        "kind": "figure",
        "asset_kind": "question_figure",
        "block_ids": ["fig1"],
    }
    values.update(overrides)
    return values


def _job(status=ImportJobStatus.awaiting_region_review):
    job = ImportJob(
        id=uuid.uuid4(),
        batch_id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        job_type=ImportJobType.initial_import,
        status=status,
        stage_inputs=_stage_inputs(),
        stage_outputs={"regions": {"revision": 3}},
    )
    return job


def _stage_inputs():
    return {
        "pipeline_version": "mineru-region-v1",
        "recognition_mode": "vision_llm",
        "review_policy": "two-human-gates-v1",
        "layout_config": {
            "extract_prompt_version": "faithful-visual-v1",
            "extract_schema_version": "question-visual-source-v1",
        },
        "extract_binding": {
            "binding_id": "00000000-0000-0000-0000-000000000010",
            "config_version": 2,
            "model_name": "vision-test",
            "supports_images": True,
            "api_key": "do-not-hash",
        },
        "request_parameters": {"temperature": 0, "max_output_tokens": 4096},
    }


def _prepare(db, job, pdf: bytes, pngs: list[bytes], *, layout_marker="origin"):
    source = _persist(db, job, pdf, suffix=".pdf", filename="source.pdf", mime="application/pdf", file_type="standard_pdf", artifact_type="standard_pdf")
    content = b'{"blocks":[]}'
    mineru = _persist(db, job, content, suffix=".json", filename="content_list.json", mime="application/json", file_type="mineru_content_list", artifact_type="mineru_content_list")
    decoy = _persist(
        db, job, b'{"_backend":"vlm","note":"not-layout"}', suffix=".json", filename="model.json",
        mime="application/json", file_type="mineru_raw_json", artifact_type="mineru_raw_json",
        metadata={"relative_path": "model.json"},
    )
    layout_body = _layout_bytes(layout_marker)
    layout = _persist(
        db, job, layout_body, suffix=".json", filename="layout.json", mime="application/json",
        file_type="mineru_raw_json", artifact_type="mineru_raw_json",
        metadata={"relative_path": "subdir/layout.json"},
    )
    preview_ids = []
    for index, png in enumerate(pngs):
        artifact = _persist(db, job, png, suffix=".png", filename=f"part-{index}.png", mime="image/png", file_type="question_crop_preview", artifact_type="question_crop_preview")
        preview_ids.append(str(artifact.id))
    crop_pdf = _pdf_of(pngs)
    crop = _persist(db, job, crop_pdf, suffix=".pdf", filename="question.pdf", mime="application/pdf", file_type="question_crop_pdf", artifact_type="question_crop_pdf")
    regions = dict((job.stage_outputs or {}).get("regions") or {})
    regions["crops"] = {"preview_ids": preview_ids, "pdf_id": str(crop.id)}
    regions["source_artifact_id"] = str(layout.id)
    regions["artifact_hash"] = canonical_hash(_layout_payload(layout_marker))
    regions["artifact_sha256"] = hashlib.sha256(layout_body).hexdigest()
    regions["coordinate_space"] = "mineru-page-points-3.4.4"
    job.stage_outputs = {
        **dict(job.stage_outputs or {}),
        "preparing_pdf": {"artifact_id": str(source.id), "checksum": source.checksum},
        "mineru": {"content_list": str(mineru.id), "raw_json": [str(decoy.id), str(layout.id)]},
        "regions": regions,
    }
    return {
        "preview_ids": preview_ids,
        "pdf_id": str(crop.id),
        "pdf_sha": hashlib.sha256(crop_pdf).hexdigest(),
        "source_sha": hashlib.sha256(pdf).hexdigest(),
        "mineru_sha": bundle_io.current_mineru_artifact_hash(db, job),
        "decoy_id": str(decoy.id),
        "layout_id": str(layout.id),
    }


def _stored_draft(db, job, pngs, **overrides):
    crops = job.stage_outputs["regions"]["crops"]
    parts = []
    for index, png in enumerate(pngs):
        parts.append(_part(
            rect=overrides.pop("rect", [10, 20 + index * 220, 400, 200 + index * 220]) if index == 0 else [10, 20 + index * 220, 400, 200 + index * 220],
            image_artifact_id=crops["preview_ids"][index],
            image_sha256=hashlib.sha256(png).hexdigest(),
            block_ids=[f"b{index + 1}"],
        ))
    if "rect" in overrides and len(pngs) == 1:
        parts[0]["rect"] = overrides.pop("rect")
    return _draft(
        region_revision=job.stage_outputs["regions"]["revision"],
        source_sha256=job.stage_outputs["preparing_pdf"]["checksum"],
        mineru_artifact_hash=_mineru_sha(db, job),
        parts=parts,
        crop_pdf_artifact_id=crops["pdf_id"],
        crop_pdf_sha256=_crop_sha(db, crops["pdf_id"]),
        **overrides,
    )


def _persist(db, job, content: bytes, **kwargs):
    metadata = kwargs.pop("metadata", None) or {}
    return bundle_io.persist_bytes(
        db, job, content, version=hashlib.sha256(content).hexdigest(), metadata=metadata, max_bytes=8 * 1024 * 1024, **kwargs
    )


def _bundle_artifacts(db):
    return [item for item in db.artifacts if item.artifact_type == bundles.BUNDLE_ARTIFACT_TYPE]


def _artifact_bytes(db, root: Path, artifact) -> bytes:
    return (root / db.get(File, artifact.file_id).storage_key).read_bytes()


def _preview_file_id(db, job) -> str:
    artifact_id = uuid.UUID(job.stage_outputs["regions"]["crops"]["preview_ids"][0])
    artifact = db.get(ProcessingArtifact, artifact_id)
    return str(artifact.file_id)


def _mineru_sha(db, job) -> str:
    return bundle_io.current_mineru_artifact_hash(db, job)


def _crop_sha(db, artifact_id: str) -> str:
    return db.get(ProcessingArtifact, uuid.UUID(artifact_id)).checksum


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _solid_png(level: int) -> bytes:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 16, 10), 0)
    pixmap.clear_with(level)
    return pixmap.tobytes("png")


def _pdf_of(pngs: list[bytes]) -> bytes:
    document = pymupdf.open()
    try:
        for png in pngs:
            pixmap = pymupdf.Pixmap(png)
            page = document.new_page(width=pixmap.width, height=pixmap.height)
            page.insert_image(page.rect, stream=png)
        return document.tobytes()
    finally:
        document.close()


def _page_pdf() -> bytes:
    document = pymupdf.open()
    try:
        document.new_page(width=300, height=400)
        return document.tobytes()
    finally:
        document.close()


def _marked_pdf() -> bytes:
    document = pymupdf.open()
    try:
        page = document.new_page(width=320, height=420)
        page.draw_rect(pymupdf.Rect(40, 50, 220, 260), color=(1, 0, 0), fill=(0, 0, 1), width=3)
        return document.tobytes()
    finally:
        document.close()


def _assert_crop_matches_page(pdf: bytes, png: bytes, rect: list[float]) -> None:
    with pymupdf.open(stream=pdf) as document:
        page = document[0]
        full = page.get_pixmap(dpi=170, alpha=False)
        bounds = page.rect
        x0, y0, x1, y1 = rect
        clip = pymupdf.Rect(
            bounds.x0 + bounds.width * x0 / 1000,
            bounds.y0 + bounds.height * y0 / 1000,
            bounds.x0 + bounds.width * x1 / 1000,
            bounds.y0 + bounds.height * y1 / 1000,
        ) & bounds
        pixels = pymupdf.IRect(
            math.floor((clip.x0 - bounds.x0) / bounds.width * full.width),
            math.floor((clip.y0 - bounds.y0) / bounds.height * full.height),
            math.ceil((clip.x1 - bounds.x0) / bounds.width * full.width),
            math.ceil((clip.y1 - bounds.y0) / bounds.height * full.height),
        ) & full.irect
        cropped = pymupdf.Pixmap(png)
        assert (cropped.width, cropped.height) == (pixels.width, pixels.height)
        assert cropped.pixel(0, 0) == full.pixel(pixels.x0, pixels.y0)
        assert cropped.pixel(cropped.width - 1, cropped.height - 1) == full.pixel(pixels.x1 - 1, pixels.y1 - 1)


def _forbidden_crop(*_args, **_kwargs):
    raise AssertionError("读取确认材料时不能重裁")


_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _layout_payload(marker="origin"):
    return {
        "_backend": "hybrid",
        "_version_name": "3.4.4",
        "pdf_info": [{"marker": marker, "page_idx": 0}],
    }


def _layout_bytes(marker="origin") -> bytes:
    return json.dumps(
        _layout_payload(marker), ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode()


def _point_mineru(job, *, content_id=None, raw_json=None, source_id=None, artifact_hash=None, artifact_sha=None):
    outputs = dict(job.stage_outputs)
    mineru = dict(outputs["mineru"])
    regions = dict(outputs["regions"])
    if content_id is not None:
        mineru["content_list"] = content_id
    if raw_json is not None:
        mineru["raw_json"] = raw_json
    if source_id is not None:
        regions["source_artifact_id"] = source_id
    if artifact_hash is not None:
        regions["artifact_hash"] = artifact_hash
    if artifact_sha is not None:
        regions["artifact_sha256"] = artifact_sha
    job.stage_outputs = {**outputs, "mineru": mineru, "regions": regions}


def _always_new_artifact(db):
    def always_new(_session, job_id, artifact_type, version, *, file_id, stage, checksum, artifact_metadata):
        artifact = ProcessingArtifact(
            id=uuid.uuid4(),
            import_job_id=job_id,
            file_id=file_id,
            stage=stage,
            artifact_type=artifact_type,
            artifact_version=version,
            checksum=checksum,
            artifact_metadata=artifact_metadata,
        )
        db.artifacts.append(artifact)
        return artifact
    return always_new


def _read_named(db, job, artifact_id, artifact_type):
    _artifact, _file_rec, content = bundle_io.read_verified_artifact(
        db, job, artifact_id,
        expected_types={artifact_type},
        expected_file_types={artifact_type},
        max_bytes=8 * 1024 * 1024,
        mime_types={"application/json"},
    )
    return content


def test_layout_change_invalidates_confirmation_but_same_bytes_do_not(stored, monkeypatch):
    """确认解析布局变化会使确认失效，而字节不变则不受影响。"""
    db, _root = stored
    job = _job()
    pngs = [_solid_png(12)]
    _prepare(db, job, _page_pdf(), pngs)
    draft = _stored_draft(db, job, pngs)
    bundles.confirm_question_source_bundles(db, job, [draft], confirmed_by="teacher-1", confirmed_at=CONFIRMED_AT)
    old_hash = draft["mineru_artifact_hash"]
    assert old_hash == bundle_io.current_mineru_artifact_hash(db, job)
    assert old_hash != job.stage_outputs["regions"]["artifact_hash"]
    assert old_hash != hashlib.sha256(b'{"blocks":[]}').hexdigest()
    content_id = job.stage_outputs["mineru"]["content_list"]
    layout_id = job.stage_outputs["regions"]["source_artifact_id"]
    decoy_id = job.stage_outputs["mineru"]["raw_json"][0]
    content_bytes = _read_named(db, job, content_id, "mineru_content_list")
    layout_bytes = _read_named(db, job, layout_id, "mineru_raw_json")
    decoy_bytes = _read_named(db, job, decoy_id, "mineru_raw_json")
    monkeypatch.setattr(bundle_io, "get_or_create_artifact", _always_new_artifact(db))
    new_decoy = _persist(
        db, job, decoy_bytes, suffix=".json", filename="model.json", mime="application/json",
        file_type="mineru_raw_json", artifact_type="mineru_raw_json", metadata={"relative_path": "model.json"},
    )
    new_layout = _persist(
        db, job, layout_bytes, suffix=".json", filename="layout.json", mime="application/json",
        file_type="mineru_raw_json", artifact_type="mineru_raw_json", metadata={"relative_path": "subdir/layout.json"},
    )
    new_content = _persist(
        db, job, content_bytes, suffix=".json", filename="content_list.json", mime="application/json",
        file_type="mineru_content_list", artifact_type="mineru_content_list",
    )
    assert new_content.id != uuid.UUID(content_id)
    assert new_layout.id != uuid.UUID(layout_id)
    assert new_decoy.id != uuid.UUID(decoy_id)
    _point_mineru(
        job,
        content_id=str(new_content.id),
        raw_json=[str(new_decoy.id), str(new_layout.id)],
        source_id=str(new_layout.id),
    )
    assert bundle_io.current_mineru_artifact_hash(db, job) == old_hash
    assert bundles.load_confirmed_bundle(db, job, "q0001")["bundle_hash"] == draft["bundle_hash"]
    shifted = _layout_bytes("shifted")
    shifted_art = _persist(
        db, job, shifted, suffix=".json", filename="layout.json", mime="application/json",
        file_type="mineru_raw_json", artifact_type="mineru_raw_json", metadata={"relative_path": "subdir/layout.json"},
    )
    _point_mineru(
        job,
        raw_json=[str(new_decoy.id), str(shifted_art.id)],
        source_id=str(shifted_art.id),
        artifact_hash=canonical_hash(_layout_payload("shifted")),
        artifact_sha=hashlib.sha256(shifted).hexdigest(),
    )
    assert job.stage_outputs["mineru"]["content_list"] == str(new_content.id)
    assert bundle_io.current_mineru_artifact_hash(db, job) != old_hash
    with pytest.raises(BusinessError, match="解析产物") as stale:
        bundles.load_confirmed_bundle(db, job, "q0001")
    assert stale.value.code is ErrorCode.VERSION_CONFLICT


def test_mineru_hash_rejects_bad_sha_cross_job_and_missing_layout(stored):
    """确认 MinerU 产物哈希校验拒绝错误 sha、跨任务与缺失布局。"""
    db, root = stored
    job = _job()
    _prepare(db, job, _page_pdf(), [_solid_png(9)])
    saved = job.stage_outputs
    baseline = bundle_io.current_mineru_artifact_hash(db, job)
    changed = _persist(
        db, job, b'{"blocks":["changed"]}', suffix=".json", filename="content_list.json",
        mime="application/json", file_type="mineru_content_list", artifact_type="mineru_content_list",
    )
    _point_mineru(job, content_id=str(changed.id))
    assert bundle_io.current_mineru_artifact_hash(db, job) != baseline
    job.stage_outputs = saved
    assert bundle_io.current_mineru_artifact_hash(db, job) == baseline
    _point_mineru(job, artifact_hash=_digest("bad-canonical"))
    with pytest.raises(BusinessError) as bad_hash:
        bundle_io.current_mineru_artifact_hash(db, job)
    assert bad_hash.value.code is ErrorCode.VERSION_CONFLICT
    job.stage_outputs = saved
    _point_mineru(job, artifact_sha=_digest("bad-file-sha"))
    with pytest.raises(BusinessError) as bad_file:
        bundle_io.current_mineru_artifact_hash(db, job)
    assert bad_file.value.code is ErrorCode.VERSION_CONFLICT
    job.stage_outputs = saved
    _point_mineru(job, source_id=saved["mineru"]["raw_json"][0])
    with pytest.raises(BusinessError, match="无法核验") as decoy:
        bundle_io.current_mineru_artifact_hash(db, job)
    assert decoy.value.code is ErrorCode.VALIDATION_ERROR
    job.stage_outputs = saved
    mineru = dict(saved["mineru"])
    mineru.pop("raw_json")
    job.stage_outputs = {**dict(saved), "mineru": mineru}
    with pytest.raises(BusinessError, match="无法核验"):
        bundle_io.current_mineru_artifact_hash(db, job)
    job.stage_outputs = saved
    other = _job()
    _prepare(db, other, _page_pdf(), [_solid_png(4)])
    _point_mineru(
        other,
        raw_json=[saved["regions"]["source_artifact_id"]],
        source_id=saved["regions"]["source_artifact_id"],
        artifact_hash=saved["regions"]["artifact_hash"],
        artifact_sha=saved["regions"]["artifact_sha256"],
    )
    with pytest.raises(BusinessError) as foreign:
        bundle_io.current_mineru_artifact_hash(db, other)
    assert foreign.value.code is ErrorCode.RESOURCE_NOT_FOUND
    layout = db.get(ProcessingArtifact, uuid.UUID(saved["regions"]["source_artifact_id"]))
    file_rec = db.get(File, layout.file_id)
    path = root / file_rec.storage_key
    original = path.read_bytes()
    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    with pytest.raises(BusinessError, match="校验失败"):
        bundle_io.current_mineru_artifact_hash(db, job)
    path.write_bytes(original)


def test_crop_pdf_rejects_hidden_content():
    """确认裁剪 PDF 拒绝隐藏文本、页外内容、绘图与附件。"""
    png = _solid_png(33)
    bundle_io.assert_pdf_matches_pngs(_pdf_of([png]), [png])
    bundle_io.assert_pdf_matches_pngs(_pdf_with(png, deflate=True), [png])
    for flag in ("text", "offpage", "drawing", "annot", "attachment"):
        with pytest.raises(BusinessError, match="不一致") as rejected:
            bundle_io.assert_pdf_matches_pngs(_pdf_with(png, **{flag: True}), [png])
        assert rejected.value.code is ErrorCode.VERSION_CONFLICT


def test_pixel_budget_precedes_decode(stored, monkeypatch):
    """确认像素预算校验先于图片解码执行。"""
    png = _solid_png(8)
    jpeg = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 8, 6), 0).tobytes("jpeg")
    assert bundle_io._declared_image_size(png) == (16, 10)
    assert bundle_io._jpeg_size(jpeg) == (8, 6)
    assert bundle_io._gif_size(b"GIF89a" + struct.pack("<HH", 4, 5)) == (4, 5)
    bundle_io.ensure_image_pixel_budget(png)
    bundle_io.ensure_image_pixel_budget(jpeg)
    huge_pdf = _pdf_with_huge_image_meta(png)
    db, _root = stored
    job = _job()
    part = _solid_png(21)
    source_pdf = _page_pdf()
    _prepare(db, job, source_pdf, [part])
    draft = _stored_draft(db, job, [part], rect=[80, 80, 760, 820])
    calls = {"pixmap": 0, "extract": 0}

    def boom(*_args, **_kwargs):
        calls["pixmap"] += 1
        raise AssertionError("Pixmap")

    def refuse_extract(_self, _xref):
        calls["extract"] += 1
        raise AssertionError("extract_image")

    monkeypatch.setattr(pymupdf, "Pixmap", boom)
    monkeypatch.setattr(pymupdf.Document, "extract_image", refuse_extract)
    blobs = (
        _png_with_ihdr(100_000, 90_000),
        _jpeg_with_size(4000, 4000),
        b"GIF89a" + struct.pack("<HH", 4000, 4000),
        _webp_vp8x(100_000, 100_000),
    )
    for blob in blobs:
        with pytest.raises(BusinessError, match="像素超出上限"):
            bundle_io.ensure_image_pixel_budget(blob)
        with pytest.raises(BusinessError, match="像素超出上限"):
            bundle_io._rgb_samples(blob)
    with pytest.raises(BusinessError, match="像素超出上限"):
        bundle_io.assert_pdf_matches_pngs(huge_pdf, [png])
    huge = _png_with_ihdr(100_000, 100_000)
    mineru = _persist(
        db, job, huge, suffix=".png", filename="huge.png", mime="image/png",
        file_type="mineru_image", artifact_type="mineru_image",
    )
    with pytest.raises(BusinessError, match="像素超出上限"):
        bundles.build_figure_assets(
            db, job, question_key="q0001", parts=draft["parts"],
            requests=[{
                "source_part_id": draft["parts"][0]["part_id"],
                "rect": [120, 140, 420, 460],
                "mineru_artifact_id": str(mineru.id),
                "kind": "figure",
            }],
            pdf_bytes=source_pdf,
            crop_dpi=170,
        )
    assert calls == {"pixmap": 0, "extract": 0}


def _pdf_with(png: bytes, **flags) -> bytes:
    document = pymupdf.open()
    try:
        pixmap = pymupdf.Pixmap(png)
        page = document.new_page(width=pixmap.width, height=pixmap.height)
        page.insert_image(page.rect, stream=png)
        if flags.get("text"):
            page.insert_text(pymupdf.Point(1, 8), "secret", render_mode=3, fontsize=1)
        if flags.get("offpage"):
            page.insert_textbox(pymupdf.Rect(-50, -50, -40, -40), "offpage", fontsize=1, color=(1, 1, 1))
        if flags.get("drawing"):
            page.draw_line(pymupdf.Point(0, 0), pymupdf.Point(2, 2), color=(1, 0, 0), width=0.1)
        if flags.get("annot"):
            page.add_text_annot(pymupdf.Point(1, 1), "note")
        if flags.get("attachment"):
            document.embfile_add("secret.txt", b"hidden")
        if flags.get("deflate"):
            return document.tobytes(deflate=True, garbage=4)
        return document.tobytes()
    finally:
        document.close()


def _pdf_with_huge_image_meta(png: bytes) -> bytes:
    document = pymupdf.open(stream=_pdf_of([png]))
    try:
        xref = document[0].get_images(full=True)[0][0]
        document.xref_set_key(xref, "Width", "4000")
        document.xref_set_key(xref, "Height", "4000")
        return document.tobytes()
    finally:
        document.close()


def _png_with_ihdr(width: int, height: int) -> bytes:
    import zlib

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return _PNG_MAGIC + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


def _jpeg_with_size(width: int, height: int) -> bytes:
    payload = bytes([8]) + struct.pack(">HH", height, width) + bytes([1, 1, 0x11, 0])
    return b"\xff\xd8\xff\xc0" + struct.pack(">H", 2 + len(payload)) + payload + b"\xff\xd9"


def _webp_vp8x(width: int, height: int) -> bytes:
    payload = bytes(4) + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    chunk = b"VP8X" + struct.pack("<I", len(payload)) + payload
    body = b"WEBP" + chunk
    return b"RIFF" + struct.pack("<I", len(body)) + body
