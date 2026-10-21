"""配图唯一性的相关性裁剪与覆盖顺序纯测试。不连接测试库。

只验证 ``bundle_figure`` 在**显式只读快照**（``SourceMaterialReadContext``）下的
行为：无关题不做完整二进制获取、所选题最多一次、覆盖顺序与旧语义等价、损坏
回退不吞程序错误。全部使用真实 PyMuPDF PNG/PDF 与真实文件，只把会话换成内存
FakeDB（沿用 ``test_question_source_bundle.py`` 的既有协议），因此不需要
PostgreSQL。

计数的口径是「真实打开过的文件按 ``File.file_type`` 分类」：小型确认 JSON
（``question_source_bundle``）允许逐题读取；完整材料指
``question_crop_preview`` / ``question_crop_pdf`` / ``mineru_image``。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import uuid
from pathlib import Path

import pymupdf
import pytest

from app.config import settings
from app.models import File, ImportJob, ImportJobStatus, ImportJobType, ProcessingArtifact
from app.services.imports import question_source_bundle as bundles
from app.services.imports import question_source_bundle_io as bundle_io
from app.services.imports import region_review_assets as assets
from app.services.imports import region_review_v2 as review_v2
from app.services.imports.mineru_snapshot import canonical_hash
from app.services.imports.question_source_bundle_io import SourceMaterialReadContext
from app.utils.errors import BusinessError, ErrorCode

CONFIRMED_AT = "2026-10-21T08:00:00+00:00"
_FULL_MATERIAL_TYPES = {"question_crop_preview", "question_crop_pdf", "mineru_image", "question_figure"}
_JSON_TYPES = {"question_source_bundle"}


# --------------------------------------------------------------------------- #
# FakeDB / 存储
# --------------------------------------------------------------------------- #
class FakeDB:
    """内存假会话：登记文件与产物行，并在提交时断言模块不应提交事务。"""

    def __init__(self):
        self.files = {}
        self.artifacts = []
        self.pending = []
        self.commits = 0

    def add(self, obj):
        self.pending.append(obj)

    def flush(self):
        for obj in self.pending:
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
            if isinstance(obj, File):
                self.files[obj.id] = obj
        self.pending.clear()

    def get(self, model, ident):
        if model is File:
            return self.files.get(ident)
        if model is ProcessingArtifact:
            return next((item for item in self.artifacts if item.id == ident), None)
        return None

    def commit(self):  # pragma: no cover - 触发即失败
        self.commits += 1
        raise AssertionError("材料包模块不能提交调用方事务")


@pytest.fixture
def stored(monkeypatch):
    root = Path(os.environ.get("PI_SCRATCH_DIR") or tempfile.gettempdir()) / "source-material-figure-scope" / uuid.uuid4().hex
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
            id=uuid.uuid4(), import_job_id=job_id, file_id=file_id, stage=stage,
            artifact_type=artifact_type, artifact_version=version,
            checksum=checksum, artifact_metadata=artifact_metadata,
        )
        db.artifacts.append(artifact)
        return artifact

    monkeypatch.setattr(bundle_io, "get_or_create_artifact", get_or_create)
    monkeypatch.setattr(bundles, "get_or_create_artifact", get_or_create)
    try:
        yield db, root
    finally:
        shutil.rmtree(root, ignore_errors=True)


# --------------------------------------------------------------------------- #
# 真实字节与目录
# --------------------------------------------------------------------------- #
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


def _layout_payload():
    return {"_backend": "hybrid", "_version_name": "3.4.4", "pdf_info": [{"page_idx": 0}]}


def _layout_bytes() -> bytes:
    return json.dumps(_layout_payload(), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _persist(db, job, content: bytes, **kwargs):
    metadata = kwargs.pop("metadata", None) or {}
    return bundle_io.persist_bytes(
        db, job, content, version=hashlib.sha256(content).hexdigest(),
        metadata=metadata, max_bytes=8 * 1024 * 1024, **kwargs,
    )


def _stage_inputs():
    return {
        "pipeline_version": "mineru-region-v1",
        "recognition_mode": "vision_llm",
        "review_policy": "two-human-gates-v1",
        "layout_config": {
            "extract_prompt_version": "faithful-visual-v1",
            "extract_schema_version": "question-visual-source-v1",
        },
        "request_parameters": {"temperature": 0, "max_output_tokens": 4096},
    }


def _job():
    return ImportJob(
        id=uuid.uuid4(), batch_id=uuid.uuid4(), paper_id=uuid.uuid4(),
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.awaiting_region_review,
        stage_inputs=_stage_inputs(),
        stage_outputs={"regions": {"revision": 3}},
    )


def _part(**overrides):
    values = {
        "page_no": 1, "rect": [10, 20, 400, 500], "role": "question",
        "block_ids": ["b1"], "manual": True,
        "image_artifact_id": str(uuid.uuid4()), "image_sha256": _digest("png-a"),
    }
    values.update(overrides)
    return values


def _bootstrap_sources(db, job, pdf: bytes):
    """建共享的当前依赖：标准 PDF、content_list、诱饵 raw_json、所选 layout。"""
    source = _persist(db, job, pdf, suffix=".pdf", filename="source.pdf", mime="application/pdf",
                      file_type="standard_pdf", artifact_type="standard_pdf")
    content = _persist(db, job, b'{"blocks":[]}', suffix=".json", filename="content_list.json",
                       mime="application/json", file_type="mineru_content_list",
                       artifact_type="mineru_content_list")
    decoy = _persist(db, job, b'{"_backend":"vlm","note":"not-layout"}', suffix=".json", filename="model.json",
                     mime="application/json", file_type="mineru_raw_json", artifact_type="mineru_raw_json",
                     metadata={"relative_path": "model.json"})
    layout_body = _layout_bytes()
    layout = _persist(db, job, layout_body, suffix=".json", filename="layout.json", mime="application/json",
                      file_type="mineru_raw_json", artifact_type="mineru_raw_json",
                      metadata={"relative_path": "subdir/layout.json"})
    regions = dict((job.stage_outputs or {}).get("regions") or {})
    regions.update({
        "source_artifact_id": str(layout.id),
        "artifact_hash": canonical_hash(_layout_payload()),
        "artifact_sha256": hashlib.sha256(layout_body).hexdigest(),
        "coordinate_space": "mineru-page-points-3.4.4",
        "crops": {},
    })
    job.stage_outputs = {
        **dict(job.stage_outputs or {}),
        "preparing_pdf": {"artifact_id": str(source.id), "checksum": source.checksum},
        "mineru": {"content_list": str(content.id), "raw_json": [str(decoy.id), str(layout.id)]},
        "regions": regions,
    }


def _add_question(db, job, key: str, pngs: list[bytes], *, step: int = 0):
    """给一道题建预览 PNG 与逐题 PDF，并把预览 ID 记进 regions.crops。"""
    regions = dict(job.stage_outputs["regions"])
    crops = dict(regions.get("crops") or {})
    preview_ids = []
    for index, png in enumerate(pngs):
        artifact = _persist(db, job, png, suffix=".png", filename=f"{key}-{index}.png", mime="image/png",
                            file_type="question_crop_preview", artifact_type="question_crop_preview")
        preview_ids.append(str(artifact.id))
    crop_pdf = _pdf_of(pngs)
    crop = _persist(db, job, crop_pdf, suffix=".pdf", filename=f"{key}.pdf", mime="application/pdf",
                    file_type="question_crop_pdf", artifact_type="question_crop_pdf")
    crops[key] = {"preview_ids": preview_ids, "pdf_id": str(crop.id)}
    regions["crops"] = crops
    job.stage_outputs = {**dict(job.stage_outputs), "regions": regions}
    return {
        "question_key": key,
        "preview_ids": preview_ids,
        "pdf_id": str(crop.id),
        "pdf_sha": hashlib.sha256(crop_pdf).hexdigest(),
        "pngs": pngs,
    }


def _add_figure(db, job, info, *, figure_id: str, level: int):
    """为某题建一张 mineru_image 配图（真实 PNG），返回 figure 记录。"""
    png = _solid_png(level)
    artifact = _persist(db, job, png, suffix=".png", filename=f"{figure_id}.png", mime="image/png",
                        file_type="mineru_image", artifact_type="mineru_image")
    return {
        "figure": {
            "figure_id": figure_id,
            "source_part_id": None,  # 由 _draft 填入
            "page_no": 1,
            "rect": [30, 40, 180, 190],
            "artifact_id": str(artifact.id),
            "sha256": hashlib.sha256(png).hexdigest(),
            "path": f"/api/v1/imports/{job.id}/question-source-bundles/{info['question_key']}/figures/{figure_id}",
            "kind": "figure",
            "asset_kind": "mineru_image",
            "block_ids": ["fig1"],
        },
        "png": png,
        "artifact_id": str(artifact.id),
    }


def _draft(db, job, info, *, figures=()):
    parts = []
    for index, png in enumerate(info["pngs"]):
        parts.append(_part(
            rect=[10, 20 + index * 220, 400, 200 + index * 220],
            image_artifact_id=info["preview_ids"][index],
            image_sha256=hashlib.sha256(png).hexdigest(),
            block_ids=[f"b{index + 1}"],
        ))
    def build(assets_ready):
        return bundles.build_draft_bundle(
            question_key=info["question_key"],
            question_no=info["question_key"][-1],
            region_revision=job.stage_outputs["regions"]["revision"],
            source_sha256=job.stage_outputs["preparing_pdf"]["checksum"],
            mineru_artifact_hash=bundle_io.current_mineru_artifact_hash(db, job),
            parts=parts,
            crop_pdf_artifact_id=info["pdf_id"],
            crop_pdf_sha256=info["pdf_sha"],
            crop_profile="crop-v3-exact",
            crop_dpi=170,
            source_order=int(info["question_key"][-1], 36),
            figure_assets=assets_ready,
        )

    base = build([])
    if not figures:
        return base
    # part_id 由 build_draft_bundle 归一化产生，配图记录必须引用归一化后的编号。
    by_part = base["parts"][0]["part_id"]
    assets_ready = []
    for item in figures:
        figure = dict(item["figure"])
        figure["source_part_id"] = by_part
        assets_ready.append(figure)
    return build(assets_ready)


def _confirm(db, job, drafts):
    bundles.confirm_question_source_bundles(
        db, job, drafts, confirmed_by="teacher-1", confirmed_at=CONFIRMED_AT,
    )


def _counting_opens(monkeypatch):
    """按 ``File.file_type`` 统计真实打开过的文件：等价于真实二进制获取。"""
    real = bundle_io._open_file_record
    opened: list[str] = []

    def counting(file_rec):
        opened.append(str(getattr(file_rec, "file_type", "")))
        return real(file_rec)

    monkeypatch.setattr(bundle_io, "_open_file_record", counting)
    return opened


def _count(opened, file_types: set[str]) -> int:
    return sum(1 for item in opened if item in file_types)


@pytest.fixture
def two_questions(stored):
    """两题任务：q0001 带配图 f1，q0002 无配图；全部已确认。"""
    db, root = stored
    job = _job()
    _bootstrap_sources(db, job, _page_pdf())
    first = _add_question(db, job, "q0001", [_solid_png(11)])
    second = _add_question(db, job, "q0002", [_solid_png(12)])
    figure = _add_figure(db, job, first, figure_id="f0000000000000001", level=71)
    first_draft = _draft(db, job, first, figures=[figure])
    second_draft = _draft(db, job, second)
    _confirm(db, job, [first_draft, second_draft])
    return {
        "db": db, "root": root, "job": job,
        "q1": first, "q2": second,
        "figure": figure,
        "drafts": {"q0001": first_draft, "q0002": second_draft},
    }


# --------------------------------------------------------------------------- #
# 1. 唯一目标：无关题完整二进制 0，所选题 ≤1，小 JSON 仍逐题 sha
# --------------------------------------------------------------------------- #
def test_unique_figure_skips_unrelated_full_material_reads(two_questions, monkeypatch):
    """所选配图唯一时：无关题完整材料获取为 0，所选题最多一次，确认 JSON 仍逐题真实读。"""
    data = two_questions
    db, job = data["db"], data["job"]
    figure_id = data["figure"]["figure"]["figure_id"]
    key = "q0001"

    opened = _counting_opens(monkeypatch)
    context = SourceMaterialReadContext()
    content = review_v2.bundle_figure(
        db, job, key, figure_id, bundle_hash=None,
        revision=job.stage_outputs["regions"]["revision"], context=context,
    )
    assert content == data["figure"]["png"]

    # 小 JSON：两题的确认材料都读到了，逐题真实 sha（O(Q) 不强求 O(1)）。
    assert _count(opened, _JSON_TYPES) == 2
    # 完整材料只覆盖所选题：PNG 与逐题 PDF 各 1 次，无关题严格 0 次。
    assert _count(opened, {"question_crop_preview"}) == 1, (
        f"只有所选题的 PNG 应被完整获取，实际 {_count(opened, {'question_crop_preview'})} 次"
    )
    assert _count(opened, {"question_crop_pdf"}) == 1
    assert data["q1"]["preview_ids"][0] != data["q2"]["preview_ids"][0]
    assert data["q1"]["pdf_id"] != data["q2"]["pdf_id"]
    # 标准 PDF / content_list / 所选 layout 每请求各读一次（真实字节重新 sha）。
    assert _count(opened, {"standard_pdf"}) == 1
    assert _count(opened, {"mineru_content_list"}) == 1
    assert _count(opened, {"mineru_raw_json"}) == 1, "诱饵 raw_json 不应被读取"


def test_no_context_legacy_call_keeps_full_path(two_questions, monkeypatch):
    """无 context 的旧调用不做相关性裁剪，作为强路径差分基线。"""
    data = two_questions
    db, job = data["db"], data["job"]
    figure_id = data["figure"]["figure"]["figure_id"]
    opened = _counting_opens(monkeypatch)
    content = review_v2.bundle_figure(
        db, job, "q0001", figure_id, bundle_hash=None,
        revision=job.stage_outputs["regions"]["revision"], context=None,
    )
    assert content == data["figure"]["png"]
    # 旧路径会完整加载所有其他题的确认材料。
    assert _count(opened, {"question_crop_preview"}) >= 2
    assert _count(opened, {"question_crop_pdf"}) >= 2


def test_legacy_and_context_paths_agree_on_bytes(two_questions):
    """两条路径对同一配图返回完全相同的字节。"""
    data = two_questions
    db, job = data["db"], data["job"]
    figure_id = data["figure"]["figure"]["figure_id"]
    revision = job.stage_outputs["regions"]["revision"]
    legacy = review_v2.bundle_figure(db, job, "q0001", figure_id, bundle_hash=None,
                                     revision=revision, context=None)
    scoped = review_v2.bundle_figure(db, job, "q0001", figure_id, bundle_hash=None,
                                     revision=revision, context=SourceMaterialReadContext())
    assert legacy == scoped == data["figure"]["png"]


# --------------------------------------------------------------------------- #
# 2. 覆盖顺序：draft 先入 / 有效 confirmed 覆盖 / BusinessError 回退 / selected 最后
# --------------------------------------------------------------------------- #
def _rewrite_draft(db, job, key: str, *, figures=()):
    """把某题的 draft_bundles 改写成给定配图集合（模拟裁剪后未确认的新草稿）。"""
    regions = dict(job.stage_outputs["regions"])
    drafts = dict(regions.get("draft_bundles") or {})
    drafts[key] = _draft(db, job, _question_info(db, job, key), figures=figures)
    regions["draft_bundles"] = drafts
    job.stage_outputs = {**dict(job.stage_outputs), "regions": regions}
    return drafts[key]


def _question_info(db, job, key: str) -> dict:
    crops = job.stage_outputs["regions"]["crops"][key]
    return {
        "question_key": key,
        "preview_ids": list(crops["preview_ids"]),
        "pdf_id": crops["pdf_id"],
        "pdf_sha": db.get(ProcessingArtifact, uuid.UUID(crops["pdf_id"])).checksum,
        "pngs": [
            (Path(settings.STORAGE_ROOT) / db.get(File, db.get(ProcessingArtifact, uuid.UUID(ident)).file_id).storage_key).read_bytes()
            for ident in crops["preview_ids"]
        ],
    }


def test_draft_mention_triggers_full_verification_when_confirmed_lacks_figure(two_questions, monkeypatch):
    """confirmed 不含目标配图、draft 含时，仍需完整验证 confirmed 才能决定是否覆盖。"""
    data = two_questions
    db, job = data["db"], data["job"]
    # 新草稿给 q0002 加一张配图，但 confirmed（旧）里没有。
    extra = _add_figure(db, job, data["q2"], figure_id="f0000000000000002", level=72)
    _rewrite_draft(db, job, "q0002", figures=[extra])

    opened = _counting_opens(monkeypatch)
    with pytest.raises(BusinessError) as failure:
        review_v2.bundle_figure(
            db, job, "q0001", extra["figure"]["figure_id"], bundle_hash=None,
            revision=job.stage_outputs["regions"]["revision"], context=SourceMaterialReadContext(),
        )
    # q0002 的 draft 提到该图 → 必须完整验证 q0002 的 confirmed，而不是凭清单授权。
    assert failure.value.code is ErrorCode.RESOURCE_NOT_FOUND
    assert _count(opened, {"question_crop_preview"}) >= 2


def test_no_mention_anywhere_reads_zero_unrelated_binary(two_questions, monkeypatch):
    """draft 与 confirmed 都不含目标 ID 时不读无关二进制，直接 404。"""
    data = two_questions
    db, job = data["db"], data["job"]
    opened = _counting_opens(monkeypatch)
    with pytest.raises(BusinessError) as failure:
        review_v2.bundle_figure(
            db, job, "q0001", "f00000000000dead", bundle_hash=None,
            revision=job.stage_outputs["regions"]["revision"], context=SourceMaterialReadContext(),
        )
    assert failure.value.code is ErrorCode.RESOURCE_NOT_FOUND
    # 无关题 q0002 的完整材料 0 次。
    assert _count(opened, {"question_crop_preview"}) <= 1
    assert _count(opened, {"question_crop_pdf"}) <= 1


def test_corrupt_unrelated_confirmation_falls_back_without_breaking_selected(two_questions, monkeypatch):
    """无关题确认 JSON 损坏时按 BusinessError 回退，不影响所选配图正常返回。"""
    data = two_questions
    db, root = data["db"], data["root"]
    job = data["job"]
    figure_id = data["figure"]["figure"]["figure_id"]
    # 损坏 q0002 的确认 JSON：同尺寸翻转，DB 指针不变。
    entry = job.stage_outputs["regions"]["bundles"]["questions"]["q0002"]
    artifact = db.get(ProcessingArtifact, uuid.UUID(entry["artifact_id"]))
    path = root / db.get(File, artifact.file_id).storage_key
    data_bytes = bytearray(path.read_bytes())
    data_bytes[-1] ^= 0x01
    path.write_bytes(bytes(data_bytes))

    content = review_v2.bundle_figure(
        db, job, "q0001", figure_id, bundle_hash=None,
        revision=job.stage_outputs["regions"]["revision"], context=SourceMaterialReadContext(),
    )
    assert content == data["figure"]["png"]


def test_corrupt_selected_confirmation_is_business_error(two_questions):
    """所选题自己的确认材料损坏必须是受控业务错误，不能返回别的图。"""
    data = two_questions
    db, root = data["db"], data["root"]
    job = data["job"]
    entry = job.stage_outputs["regions"]["bundles"]["questions"]["q0001"]
    artifact = db.get(ProcessingArtifact, uuid.UUID(entry["artifact_id"]))
    path = root / db.get(File, artifact.file_id).storage_key
    payload = bytearray(path.read_bytes())
    payload[-1] ^= 0x01
    path.write_bytes(bytes(payload))
    with pytest.raises(BusinessError) as failure:
        review_v2.bundle_figure(
            db, job, "q0001", data["figure"]["figure"]["figure_id"], bundle_hash=None,
            revision=job.stage_outputs["regions"]["revision"], context=SourceMaterialReadContext(),
        )
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


def test_program_error_in_unrelated_read_is_not_swallowed(two_questions, monkeypatch):
    """无关题读取期间的 RuntimeError 必须透传，不能被 except BusinessError 吞掉。"""
    data = two_questions
    db, job = data["db"], data["job"]
    entry = job.stage_outputs["regions"]["bundles"]["questions"]["q0002"]
    target = uuid.UUID(entry["artifact_id"])
    real = bundles.read_verified_artifact

    def brittle(session, employment_job, artifact_id, **kwargs):
        if str(artifact_id) == str(target):
            raise RuntimeError("unexpected bug while reading unrelated confirmation")
        return real(session, employment_job, artifact_id, **kwargs)

    monkeypatch.setattr(bundles, "read_verified_artifact", brittle)
    with pytest.raises(RuntimeError, match="unexpected bug"):
        review_v2.bundle_figure(
            db, job, "q0001", data["figure"]["figure"]["figure_id"], bundle_hash=None,
            revision=job.stage_outputs["regions"]["revision"], context=SourceMaterialReadContext(),
        )


def test_selected_bundle_always_overrides_last(two_questions):
    """selected 始终最后覆盖：即使 draft 含同 key 的旧内容，授权结果以 selected 为准。"""
    data = two_questions
    db, job = data["db"], data["job"]
    key = "q0001"
    selected = bundles.load_confirmed_bundle(db, job, key)
    _rewrite_draft(db, job, key)  # draft 覆盖同 key，但不含配图
    merged = review_v2._current_bundles(db, job, selected, data["figure"]["figure"]["figure_id"],
                                        context=SourceMaterialReadContext())
    matched = [item for item in merged if item["question_key"] == key]
    assert len(matched) == 1
    assert matched[0] is selected or matched[0]["bundle_hash"] == selected["bundle_hash"]
    assert any(item.get("figure_id") == data["figure"]["figure"]["figure_id"]
               for item in matched[0].get("figure_assets") or [])


def test_confirmed_overrides_matching_draft(two_questions):
    """draft 与有效 confirmed 都含同 key 时，confirmed 覆盖 draft（draft 先入表）。"""
    data = two_questions
    db, job = data["db"], data["job"]
    key = "q0001"
    selected = bundles.load_confirmed_bundle(db, job, key)
    confirmed_hash = selected["bundle_hash"]
    draft = _rewrite_draft(db, job, key, figures=[])
    assert draft["bundle_hash"] != confirmed_hash, "改写后的 draft 摘要必须与 confirmed 不同"
    merged = review_v2._current_bundles(db, job, selected, data["figure"]["figure"]["figure_id"],
                                        context=SourceMaterialReadContext())
    matched = [item for item in merged if item["question_key"] == key]
    assert len(matched) == 1
    assert matched[0]["bundle_hash"] == confirmed_hash, "有效 confirmed 必须覆盖同 key 的 draft"


def test_draft_retained_when_confirmed_is_invalid(two_questions):
    """携带 draft 摘要请求时，confirmed 的 BusinessError 必须回退到 draft 而不是 500。"""
    data = two_questions
    db, root = data["db"], data["root"]
    job = data["job"]
    key = "q0001"
    figure_id = data["figure"]["figure"]["figure_id"]
    # 先让 confirmed 的确认 JSON 损坏，再写一份含同配图的 draft。
    entry = job.stage_outputs["regions"]["bundles"]["questions"][key]
    artifact = db.get(ProcessingArtifact, uuid.UUID(entry["artifact_id"]))
    path = root / db.get(File, artifact.file_id).storage_key
    payload = bytearray(path.read_bytes())
    payload[-1] ^= 0x01
    path.write_bytes(bytes(payload))
    draft = _rewrite_draft(db, job, key, figures=[data["figure"]])

    content = review_v2.bundle_figure(
        db, job, key, figure_id, bundle_hash=draft["bundle_hash"],
        revision=job.stage_outputs["regions"]["revision"], context=SourceMaterialReadContext(),
    )
    assert content == data["figure"]["png"]


def test_missing_bundle_hash_still_requires_current_confirmation(two_questions):
    """不带 bundle_hash 时 selected 仍要求「当前确认」，损坏不静默降级成 draft。

    draft 回退只适用于按 draft 摘要授权的读取；不带摘要的读取代表「当前已确认」，
    因此 confirmed 损坏必须是受控业务错误，而不是把未确认内容当已确认返回。
    """
    data = two_questions
    db, root = data["db"], data["root"]
    job = data["job"]
    key = "q0001"
    entry = job.stage_outputs["regions"]["bundles"]["questions"][key]
    artifact = db.get(ProcessingArtifact, uuid.UUID(entry["artifact_id"]))
    path = root / db.get(File, artifact.file_id).storage_key
    payload = bytearray(path.read_bytes())
    payload[-1] ^= 0x01
    path.write_bytes(bytes(payload))
    _rewrite_draft(db, job, key, figures=[data["figure"]])

    with pytest.raises(BusinessError) as failure:
        review_v2.bundle_figure(
            db, job, key, data["figure"]["figure"]["figure_id"], bundle_hash=None,
            revision=job.stage_outputs["regions"]["revision"], context=SourceMaterialReadContext(),
        )
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


# --------------------------------------------------------------------------- #
# 3. 重复 ID：同题与跨题都必须拒绝，found==1 才返回
# --------------------------------------------------------------------------- #
def test_cross_question_duplicate_figure_id_is_rejected(two_questions):
    """同一 figure_id 出现在两题的确认材料中时必须 404，不能随意选一条。"""
    data = two_questions
    db, job = data["db"], data["job"]
    shared_id = "f00000000000000ff"
    duplicate = _add_figure(db, job, data["q2"], figure_id=shared_id, level=73)
    first = _add_figure(db, job, data["q1"], figure_id=shared_id, level=74)
    _confirm(db, job, [
        _draft(db, job, data["q1"], figures=[first]),
        _draft(db, job, data["q2"], figures=[duplicate]),
    ])
    with pytest.raises(BusinessError) as failure:
        review_v2.bundle_figure(
            db, job, "q0001", shared_id, bundle_hash=None,
            revision=job.stage_outputs["regions"]["revision"], context=SourceMaterialReadContext(),
        )
    assert failure.value.code is ErrorCode.RESOURCE_NOT_FOUND


def test_figure_is_unique_rejects_zero_and_multiple():
    """唯一性契约：0 次和多次出现都必须拒绝（found == 1 才返回）。"""
    figure = {"figure_id": "f00000000000000aa"}
    assert assets.figure_is_unique([{"figure_assets": [figure]}], "f00000000000000aa") is None
    for bundles_in in (
        [],
        [{"figure_assets": []}],
        [{"figure_assets": [figure]}, {"figure_assets": [figure]}],
        [{"figure_assets": [figure, figure]}],
    ):
        with pytest.raises(BusinessError) as failure:
            assets.figure_is_unique(bundles_in, "f00000000000000aa")
        assert failure.value.code is ErrorCode.RESOURCE_NOT_FOUND


def test_same_bundle_duplicate_figure_record_is_rejected():
    """同一材料包内重复配图 ID 不能返回任意一条。"""
    figure = {
        "figure_id": "f00000000000000bb", "source_part_id": "p0123456789abcdef",
        "page_no": 1, "rect": [0, 0, 10, 10], "artifact_id": str(uuid.uuid4()),
        "sha256": _digest("x"),
        "path": "/api/v1/imports/11111111-1111-1111-1111-111111111111/question-source-bundles/q0001/figures/f00000000000000bb",
        "kind": "figure", "asset_kind": "mineru_image", "block_ids": [],
    }
    with pytest.raises(BusinessError) as failure:
        assets.bundle_figure({"figure_assets": [figure, figure]}, "f00000000000000bb")
    assert failure.value.code is ErrorCode.RESOURCE_NOT_FOUND


# --------------------------------------------------------------------------- #
# 4. 边界：非字符串/路径注入 ID 一律 404，不做文件系统拼接
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("bad", ["../escape", "a/b", "a\\b", "", ".", ".."])
def test_untrusted_figure_id_is_rejected(two_questions, bad):
    """不可信配图 ID（路径分隔/点段）在查询前就被拒绝。"""
    data = two_questions
    with pytest.raises(BusinessError) as failure:
        review_v2.bundle_figure(
            data["db"], data["job"], "q0001", bad, bundle_hash=None,
            revision=data["job"].stage_outputs["regions"]["revision"],
            context=SourceMaterialReadContext(),
        )
    assert failure.value.code is ErrorCode.RESOURCE_NOT_FOUND
