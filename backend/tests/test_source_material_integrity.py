"""材料证明缓存与请求局部事实的「不改判校验结果」纯测试。不连接测试库。

补齐 ``test_source_material_verification_cache.py`` 只看缓存模块本身、看不到真实
字节链路的缺口。这里全部使用真实 PyMuPDF 产出的 PNG/PDF 与真实文件系统布局，
只把会话换成内存 FakeDB（复用 ``test_question_source_bundle.py`` 的既有协议），
因此不需要 PostgreSQL，也不触碰业务库。

覆盖：
- 同身份冷/热两次 GET：昂贵纯派生确实复用，但每个新 GET 仍重新 sha 真实 bytes；
- 暖缓存后同尺寸字节篡改、DB 侧旧 sha、标准 PDF / content_list / 所选 layout
  任一变化，都不能被证明缓存掩盖；
- 同 context 复用 artifact ID 时更严的 expected_sha / MIME / magic / max_bytes
  必须重新核验；
- 返回的 dict / list 被调用方改写后不污染后续请求结果；
- 确认 JSON 的 sha 与真实 PDF 的 sha 都驱动 proof 失效（bundle_hash 单独不足）；
- 校验失败不发布证明，禁用与启用缓存在成功字节和受控错误上保持等价；
- 未知/超限证据走原强路径。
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
from app.services.imports import source_material_verification_cache as proof_cache
from app.services.imports.mineru_snapshot import canonical_hash
from app.services.imports.question_source_bundle_io import SourceMaterialReadContext
from app.utils.errors import BusinessError, ErrorCode

CONFIRMED_AT = "2026-10-21T08:00:00+00:00"
LATER_AT = "2026-10-21T09:00:00+00:00"


# --------------------------------------------------------------------------- #
# 与既有 test_question_source_bundle.py 同协议的 FakeDB / 存储器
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
    """隔离存储目录 + 内存会话；每个用例独占一份目录。"""
    root = Path(os.environ.get("PI_SCRATCH_DIR") or tempfile.gettempdir()) / "source-material-integrity" / uuid.uuid4().hex
    root.mkdir(parents=True)
    monkeypatch.setattr(settings, "STORAGE_ROOT", root)
    proof_cache.clear_verification_cache()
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
        proof_cache.clear_verification_cache()
        shutil.rmtree(root, ignore_errors=True)


# --------------------------------------------------------------------------- #
# 真实字节构造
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


def _layout_payload(marker="origin"):
    return {"_backend": "hybrid", "_version_name": "3.4.4", "pdf_info": [{"marker": marker, "page_idx": 0}]}


def _layout_bytes(marker="origin") -> bytes:
    return json.dumps(_layout_payload(marker), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _tamper(data: bytes) -> bytes:
    """保持长度不变地翻转最后一位：size_bytes 仍匹配，只有真实 sha 会变。"""
    flipped = bytearray(data)
    flipped[-1] ^= 0x01
    return bytes(flipped)


# --------------------------------------------------------------------------- #
# 产物夹具
# --------------------------------------------------------------------------- #
def _persist(db, job, content: bytes, **kwargs):
    metadata = kwargs.pop("metadata", None) or {}
    return bundle_io.persist_bytes(
        db,
        job,
        content,
        version=hashlib.sha256(content).hexdigest(),
        metadata=metadata,
        max_bytes=8 * 1024 * 1024,
        **kwargs,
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


def _job(status=ImportJobStatus.awaiting_region_review):
    return ImportJob(
        id=uuid.uuid4(),
        batch_id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        job_type=ImportJobType.initial_import,
        status=status,
        stage_inputs=_stage_inputs(),
        stage_outputs={"regions": {"revision": 3}},
    )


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


def _prepare(db, job, pdf: bytes, pngs: list[bytes], *, layout_marker="origin"):
    """建当前标准 PDF、content_list、所选 layout、preview PNG 与逐题 PDF。"""
    source = _persist(db, job, pdf, suffix=".pdf", filename="source.pdf", mime="application/pdf",
                      file_type="standard_pdf", artifact_type="standard_pdf")
    content = b'{"blocks":[]}'
    mineru = _persist(db, job, content, suffix=".json", filename="content_list.json", mime="application/json",
                      file_type="mineru_content_list", artifact_type="mineru_content_list")
    decoy = _persist(db, job, b'{"_backend":"vlm","note":"not-layout"}', suffix=".json", filename="model.json",
                     mime="application/json", file_type="mineru_raw_json", artifact_type="mineru_raw_json",
                     metadata={"relative_path": "model.json"})
    layout_body = _layout_bytes(layout_marker)
    layout = _persist(db, job, layout_body, suffix=".json", filename="layout.json", mime="application/json",
                      file_type="mineru_raw_json", artifact_type="mineru_raw_json",
                      metadata={"relative_path": "subdir/layout.json"})
    preview_ids = []
    for index, png in enumerate(pngs):
        artifact = _persist(db, job, png, suffix=".png", filename=f"part-{index}.png", mime="image/png",
                            file_type="question_crop_preview", artifact_type="question_crop_preview")
        preview_ids.append(str(artifact.id))
    crop_pdf = _pdf_of(pngs)
    crop = _persist(db, job, crop_pdf, suffix=".pdf", filename="question.pdf", mime="application/pdf",
                    file_type="question_crop_pdf", artifact_type="question_crop_pdf")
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
        "source_id": str(source.id),
        "mineru_id": str(mineru.id),
        "layout_id": str(layout.id),
        "decoy_id": str(decoy.id),
        "source_sha": hashlib.sha256(pdf).hexdigest(),
    }


def _stored_draft(db, job, pngs, *, rect=None):
    crops = job.stage_outputs["regions"]["crops"]
    parts = []
    for index, png in enumerate(pngs):
        part_rect = rect if (rect is not None and index == 0) else [10, 20 + index * 220, 400, 200 + index * 220]
        parts.append(_part(
            rect=part_rect,
            image_artifact_id=crops["preview_ids"][index],
            image_sha256=hashlib.sha256(png).hexdigest(),
            block_ids=[f"b{index + 1}"],
        ))
    return bundles.build_draft_bundle(
        question_key="q0001",
        question_no="1",
        region_revision=job.stage_outputs["regions"]["revision"],
        source_sha256=job.stage_outputs["preparing_pdf"]["checksum"],
        mineru_artifact_hash=bundle_io.current_mineru_artifact_hash(db, job),
        parts=parts,
        crop_pdf_artifact_id=crops["pdf_id"],
        crop_pdf_sha256=db.get(ProcessingArtifact, uuid.UUID(crops["pdf_id"])).checksum,
        crop_profile="crop-v3-exact",
        crop_dpi=170,
        source_order=1,
    )


def _confirm(db, job, draft):
    """写入不可变确认，并返回当前有效的确认材料包（与既有用例一致）。"""
    bundles.confirm_question_source_bundles(
        db, job, [draft], confirmed_by="teacher-1", confirmed_at=CONFIRMED_AT,
    )
    return bundles.load_confirmed_bundle(db, job, draft["question_key"])


def _file_of(db, artifact):
    return db.get(File, artifact.file_id)


def _path_of(root: Path, db, artifact) -> Path:
    return root / _file_of(db, artifact).storage_key


def _artifact(db, artifact_id) -> ProcessingArtifact:
    return db.get(ProcessingArtifact, uuid.UUID(str(artifact_id)))


def _counting_reads(monkeypatch):
    """包装真实 ``read_fd_bytes``：既不改变读取语义，也记录真实打开次数。"""
    real = bundle_io.read_fd_bytes
    opened = []

    def counting(file_fd, *, max_bytes):
        opened.append(file_fd)
        return real(file_fd, max_bytes=max_bytes)

    monkeypatch.setattr(bundle_io, "read_fd_bytes", counting)
    return opened


# --------------------------------------------------------------------------- #
# 1. 冷/热同身份：复用昂贵派生，但每请求仍重新 sha 真实 bytes
# --------------------------------------------------------------------------- #
def test_cold_and_warm_get_reuse_expensive_proofs_but_reread_real_bytes(stored, monkeypatch):
    """同身份连续两次 GET：纯派生复用；真实 bytes 每个新 GET 都重新读取并 sha。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(20)]
    _prepare(db, job, _page_pdf(), pngs)
    bundle = _confirm(db, job, _stored_draft(db, job, pngs))
    key = bundle["question_key"]

    pdf_proofs = []
    pixel_checks = []
    real_pdf_proof = bundles.assert_pdf_matches_pngs
    real_pixel_budget = bundles.ensure_image_pixel_budget

    def counting_pdf_proof(pdf_bytes, images):
        pdf_proofs.append(1)
        return real_pdf_proof(pdf_bytes, images)

    def counting_pixel_budget(content):
        pixel_checks.append(1)
        return real_pixel_budget(content)

    monkeypatch.setattr(bundles, "assert_pdf_matches_pngs", counting_pdf_proof)
    monkeypatch.setattr(bundles, "ensure_image_pixel_budget", counting_pixel_budget)

    cold = SourceMaterialReadContext()
    opened_cold = _counting_reads(monkeypatch)
    first = bundles.load_confirmed_bundle(db, job, key, context=cold)
    cold_pdf, cold_pngs = bundles.read_bundle_materials(db, job, first, context=cold)
    cold_reads = len(opened_cold)
    assert cold_reads > 0, "冷路径必须真实读取文件"
    assert pdf_proofs == [1], "冷路径应执行一次 PDF/PNG 一致性纯派生"
    assert cold_pngs == [pngs[0]]

    # 暖路径：新 GET = 新 context，但跨请求证明缓存仍有效。
    warm = SourceMaterialReadContext()
    opened_warm = _counting_reads(monkeypatch)
    second = bundles.load_confirmed_bundle(db, job, key, context=warm)
    warm_pdf, warm_pngs = bundles.read_bundle_materials(db, job, second, context=warm)
    warm_reads = len(opened_warm)

    assert warm_pngs == cold_pngs
    assert warm_pdf == cold_pdf
    assert pdf_proofs == [1], "暖路径应复用已发布的一致性证明"
    assert pixel_checks == [], "该材料包没有配图，像素预算校验不应被额外触发"
    # 每个新 GET 都必须重新打开并 sha 真实依赖，不能只靠 DB 声明。
    assert warm_reads > 0, "暖路径的每个新 GET 仍必须重新读取真实 bytes 重新 sha"
    assert warm_reads == cold_reads, (
        "同一身份冷/热 GET 的真实读取次数应一致（无共享缓存捷径）："
        f"cold={cold_reads} warm={warm_reads}"
    )


def test_same_context_reuses_verified_bytes_without_second_read(stored, monkeypatch):
    """同一 context 内第二次读取命中请求局部事实，不再打开文件（仅限同 GET）。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(30)]
    _prepare(db, job, _page_pdf(), pngs)
    bundle = _confirm(db, job, _stored_draft(db, job, pngs))
    context = SourceMaterialReadContext()
    opened = _counting_reads(monkeypatch)
    bundles.load_confirmed_bundle(db, job, bundle["question_key"], context=context)
    first = len(opened)
    bundles.load_confirmed_bundle(db, job, bundle["question_key"], context=context)
    second = len(opened) - first
    assert first > 0
    assert second == 0, "同一 GET 的重复读取应命中请求局部事实"


# --------------------------------------------------------------------------- #
# 2. 跨 GET 篡改：同尺寸字节 / DB 侧旧 sha / 依赖变化
# --------------------------------------------------------------------------- #
def test_cross_get_same_size_byte_tamper_is_detected(stored, monkeypatch):
    """暖缓存后把 PNG 与逐题 PDF 同尺寸篡改并保留 DB 旧 sha，下一 GET 必须拒绝。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(40)]
    _prepare(db, job, _page_pdf(), pngs)
    bundle = _confirm(db, job, _stored_draft(db, job, pngs))
    key = bundle["question_key"]

    warm = SourceMaterialReadContext()
    warm_bundle = bundles.load_confirmed_bundle(db, job, key, context=warm)
    assert warm_bundle["bundle_hash"] == bundle["bundle_hash"]
    assert bundles.read_bundle_materials(db, job, warm_bundle, context=warm)[1] == pngs

    preview = _artifact(db, bundle["parts"][0]["image_artifact_id"])
    original = _path_of(root, db, preview).read_bytes()
    tampered = _tamper(original)
    assert len(tampered) == len(original)
    _path_of(root, db, preview).write_bytes(tampered)
    # DB 侧仍保留旧 sha 与旧 size_bytes，只有真实字节变了。
    assert _file_of(db, preview).sha256 == hashlib.sha256(original).hexdigest()

    fresh = SourceMaterialReadContext()
    with pytest.raises(BusinessError) as failure:
        bundles.load_confirmed_bundle(db, job, key, context=fresh)
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


def test_cross_get_same_size_crop_pdf_tamper_is_detected(stored):
    """暖缓存后同尺寸篡改逐题 PDF 也必须在下一 GET 被拒绝。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(41)]
    _prepare(db, job, _page_pdf(), pngs)
    bundle = _confirm(db, job, _stored_draft(db, job, pngs))
    key = bundle["question_key"]

    warm = SourceMaterialReadContext()
    loaded = bundles.load_confirmed_bundle(db, job, key, context=warm)
    bundles.read_bundle_materials(db, job, loaded, context=warm)

    crop = _artifact(db, bundle["crop_pdf_artifact_id"])
    original = _path_of(root, db, crop).read_bytes()
    _path_of(root, db, crop).write_bytes(_tamper(original))

    with pytest.raises(BusinessError) as failure:
        bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


def test_cross_get_standard_pdf_change_invalidates_confirmed_material(stored):
    """标准 PDF 真实字节变化后，旧的确认材料必须失效而不是被证明缓存放过。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(42)]
    _prepare(db, job, _page_pdf(), pngs)
    bundle = _confirm(db, job, _stored_draft(db, job, pngs))
    key = bundle["question_key"]
    warm = SourceMaterialReadContext()
    bundles.load_confirmed_bundle(db, job, key, context=warm)

    # 换掉当前标准 PDF 的真实字节与 DB 声明，确认里的 source_sha256 不再成立。
    source_id = job.stage_outputs["preparing_pdf"]["artifact_id"]
    source = _artifact(db, source_id)
    replacement = _page_pdf() + b"\n% altered\n"
    _path_of(root, db, source).write_bytes(replacement)
    _file_of(db, source).sha256 = hashlib.sha256(replacement).hexdigest()
    _file_of(db, source).size_bytes = len(replacement)
    source.checksum = hashlib.sha256(replacement).hexdigest()
    job.stage_outputs["preparing_pdf"]["checksum"] = source.checksum

    with pytest.raises(BusinessError) as failure:
        bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


def test_cross_get_layout_change_invalidates_confirmed_material(stored):
    """所选 layout 内容变化后，解析摘要改变，旧确认必须失效。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(43)]
    _prepare(db, job, _page_pdf(), pngs, layout_marker="origin")
    bundle = _confirm(db, job, _stored_draft(db, job, pngs))
    key = bundle["question_key"]
    bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())

    layout_id = job.stage_outputs["regions"]["source_artifact_id"]
    layout = _artifact(db, layout_id)
    changed = _layout_bytes("moved")
    _path_of(root, db, layout).write_bytes(changed)
    _file_of(db, layout).sha256 = hashlib.sha256(changed).hexdigest()
    _file_of(db, layout).size_bytes = len(changed)
    layout.checksum = hashlib.sha256(changed).hexdigest()

    with pytest.raises(BusinessError) as failure:
        bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


def test_layout_must_belong_to_current_raw_json(stored):
    """所选 layout 不在当前 mineru.raw_json 里时必须拒绝，不能被其它 raw_json 顶替。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(44)]
    _prepare(db, job, _page_pdf(), pngs)
    bundle = _confirm(db, job, _stored_draft(db, job, pngs))
    key = bundle["question_key"]
    outputs = job.stage_outputs
    decoy_id = outputs["mineru"]["raw_json"][0]
    layout_id = outputs["regions"]["source_artifact_id"]

    # 前提：layout 属于 raw_json 时正常读取。
    assert set(outputs["mineru"]["raw_json"]) == {decoy_id, layout_id}
    bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())

    # 把所选 layout 从当前 raw_json 摘掉，只留另一份 raw_json。
    job.stage_outputs["mineru"]["raw_json"] = [decoy_id]
    with pytest.raises(BusinessError) as failure:
        bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    assert failure.value.code is ErrorCode.VALIDATION_ERROR


def test_cross_get_content_list_change_invalidates_confirmed_material(stored):
    """content_list 真实字节变化后展开摘要改变，旧确认必须失效。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(45)]
    prepared = _prepare(db, job, _page_pdf(), pngs)
    key = _confirm(db, job, _stored_draft(db, job, pngs))["question_key"]
    bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())

    mineru = _artifact(db, prepared["mineru_id"])
    replacement = b'{"blocks":[{"type":"text","text":"changed"}]}'
    _path_of(root, db, mineru).write_bytes(replacement)
    _file_of(db, mineru).sha256 = hashlib.sha256(replacement).hexdigest()
    _file_of(db, mineru).size_bytes = len(replacement)
    mineru.checksum = hashlib.sha256(replacement).hexdigest()

    with pytest.raises(BusinessError) as failure:
        bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


def test_current_pointer_change_invalidates_confirmed_material(stored):
    """把当前 content_list 指针换到另一产物（字节合法）后，旧确认同样失效。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(46)]
    prepared = _prepare(db, job, _page_pdf(), pngs)
    key = _confirm(db, job, _stored_draft(db, job, pngs))["question_key"]
    bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())

    # 另建一份内容不同的 content_list 产物，只改指针，不改原产物字节。
    decoy_bytes = b'{"blocks":[{"type":"text","text":"other"}]}'
    decoy = _persist(db, job, decoy_bytes, suffix=".json", filename="other_content.json",
                     mime="application/json", file_type="mineru_content_list",
                     artifact_type="mineru_content_list")
    assert str(decoy.id) != prepared["mineru_id"]
    job.stage_outputs["mineru"]["content_list"] = str(decoy.id)

    with pytest.raises(BusinessError) as failure:
        bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


# --------------------------------------------------------------------------- #
# 3. 同 context 更严约束 / 安全元数据变化
# --------------------------------------------------------------------------- #
def test_same_context_more_strict_expected_sha_is_enforced(stored):
    """同一 context 复用 artifact ID 时，更严的 expected_sha 必须重新核验。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(50)]
    prepared = _prepare(db, job, _page_pdf(), pngs)
    context = SourceMaterialReadContext()
    artifact, file_rec, content = bundle_io.read_verified_artifact(
        db, job, prepared["preview_ids"][0],
        expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
        max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PNG_MIME}, context=context,
    )
    assert content == pngs[0]
    with pytest.raises(BusinessError) as failure:
        bundle_io.read_verified_artifact(
            db, job, prepared["preview_ids"][0],
            expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
            max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PNG_MIME},
            expected_sha=_digest("another-bytes"), context=context,
        )
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


def test_same_context_more_strict_mime_is_enforced(stored):
    """同一 context 内更严的 MIME 集合不能被 ID 命中绕过。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(51)]
    prepared = _prepare(db, job, _page_pdf(), pngs)
    context = SourceMaterialReadContext()
    bundle_io.read_verified_artifact(
        db, job, prepared["preview_ids"][0],
        expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
        max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PNG_MIME}, context=context,
    )
    with pytest.raises(BusinessError) as failure:
        bundle_io.read_verified_artifact(
            db, job, prepared["preview_ids"][0],
            expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
            max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PDF_MIME}, context=context,
        )
    assert failure.value.code is ErrorCode.RESOURCE_NOT_FOUND


def test_same_context_more_strict_magic_is_enforced(stored):
    """同一 context 内更严的 magic 前缀仍要核对真实字节。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(52)]
    prepared = _prepare(db, job, _page_pdf(), pngs)
    context = SourceMaterialReadContext()
    bundle_io.read_verified_artifact(
        db, job, prepared["preview_ids"][0],
        expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
        max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PNG_MIME}, context=context,
    )
    with pytest.raises(BusinessError) as failure:
        bundle_io.read_verified_artifact(
            db, job, prepared["preview_ids"][0],
            expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
            max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PNG_MIME},
            magic=(b"%PDF-",), context=context,
        )
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


def test_same_context_lower_max_bytes_is_enforced(stored):
    """同一 context 内更小 max_bytes 也必须重新核对真实大小。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(53)]
    prepared = _prepare(db, job, _page_pdf(), pngs)
    context = SourceMaterialReadContext()
    bundle_io.read_verified_artifact(
        db, job, prepared["preview_ids"][0],
        expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
        max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PNG_MIME}, context=context,
    )
    with pytest.raises(BusinessError) as failure:
        bundle_io.read_verified_artifact(
            db, job, prepared["preview_ids"][0],
            expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
            max_bytes=8, mime_types={bundle_io.PNG_MIME}, context=context,
        )
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


def test_same_context_other_job_is_rejected(stored):
    """同一 context 命中后换成另一任务仍必须拒绝（job 归属参与核验）。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(54)]
    prepared = _prepare(db, job, _page_pdf(), pngs)
    context = SourceMaterialReadContext()
    bundle_io.read_verified_artifact(
        db, job, prepared["preview_ids"][0],
        expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
        max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PNG_MIME}, context=context,
    )
    other = _job()
    with pytest.raises(BusinessError) as failure:
        bundle_io.read_verified_artifact(
            db, other, prepared["preview_ids"][0],
            expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
            max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PNG_MIME}, context=context,
        )
    assert failure.value.code is ErrorCode.RESOURCE_NOT_FOUND


def test_same_context_wrong_material_type_is_rejected(stored):
    """同一 context 内用更严的产物类型/文件类型读取同一 ID 必须拒绝。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(56)]
    prepared = _prepare(db, job, _page_pdf(), pngs)
    context = SourceMaterialReadContext()
    bundle_io.read_verified_artifact(
        db, job, prepared["preview_ids"][0],
        expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
        max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PNG_MIME}, context=context,
    )
    with pytest.raises(BusinessError) as failure:
        bundle_io.read_verified_artifact(
            db, job, prepared["preview_ids"][0],
            expected_types={"question_crop_pdf"}, expected_file_types={"question_crop_pdf"},
            max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PDF_MIME}, context=context,
        )
    assert failure.value.code is ErrorCode.RESOURCE_NOT_FOUND
    with pytest.raises(BusinessError) as failure:
        bundle_io.read_verified_artifact(
            db, job, prepared["preview_ids"][0],
            expected_types={"question_crop_preview"}, expected_file_types={"question_crop_pdf"},
            max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PNG_MIME}, context=context,
        )
    assert failure.value.code in (ErrorCode.RESOURCE_NOT_FOUND, ErrorCode.VALIDATION_ERROR)


def test_same_context_security_metadata_change_forces_reread(stored, monkeypatch):
    """同一 context 内 File 安全元数据变化必须重新走受控读取，不能复用旧 bytes。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(55)]
    prepared = _prepare(db, job, _page_pdf(), pngs)
    context = SourceMaterialReadContext()
    artifact, file_rec, content = bundle_io.read_verified_artifact(
        db, job, prepared["preview_ids"][0],
        expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
        max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PNG_MIME}, context=context,
    )
    assert content == pngs[0]
    file_rec.mime_type = "image/png"  # 不变
    file_rec.size_bytes = file_rec.size_bytes  # 不变
    # 改安全元数据（storage_key）后，旧 bytes 不得再被复用。
    file_rec.storage_key = "uploads/other-name.png"
    with pytest.raises(BusinessError):
        bundle_io.read_verified_artifact(
            db, job, prepared["preview_ids"][0],
            expected_types={"question_crop_preview"}, expected_file_types={"question_crop_preview"},
            max_bytes=8 * 1024 * 1024, mime_types={bundle_io.PNG_MIME}, context=context,
        )


# --------------------------------------------------------------------------- #
# 4. 返回 dict / list 被调用方改写不得污染后续结果
# --------------------------------------------------------------------------- #
def test_caller_mutation_of_returned_bundle_does_not_poison_later_reads(stored):
    """调用方改写 load_confirmed_bundle 的返回 dict，不得污染同一 GET 的后续读取。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(60)]
    _prepare(db, job, _page_pdf(), pngs)
    confirmed = _confirm(db, job, _stored_draft(db, job, pngs))
    key = confirmed["question_key"]
    context = SourceMaterialReadContext()

    first = bundles.load_confirmed_bundle(db, job, key, context=context)
    pristine = json.loads(json.dumps(first))
    first["parts"][0]["rect"] = [0, 0, 1, 1]
    first["parts"][0]["image_sha256"] = _digest("poison")
    first["figure_assets"].append({"figure_id": "fdeadbeefdeadbeef"})
    first["bundle_hash"] = _digest("poison")
    first["question_key"] = "q9999"

    second = bundles.load_confirmed_bundle(db, job, key, context=context)
    assert second["parts"][0]["rect"] == pristine["parts"][0]["rect"]
    assert second["parts"][0]["image_sha256"] == pristine["parts"][0]["image_sha256"]
    assert second["figure_assets"] == pristine["figure_assets"]
    assert second["bundle_hash"] == pristine["bundle_hash"]
    assert second["question_key"] == key


def test_caller_mutation_of_returned_images_does_not_poison_later_reads(stored):
    """调用方改写 read_bundle_materials 的 images list，不得污染同一 GET 的后续读取。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(61), _solid_png(62)]
    _prepare(db, job, _page_pdf(), pngs)
    confirmed = _confirm(db, job, _stored_draft(db, job, pngs))
    key = confirmed["question_key"]
    context = SourceMaterialReadContext()
    bundle = bundles.load_confirmed_bundle(db, job, key, context=context)

    pdf, images = bundles.read_bundle_materials(db, job, bundle, context=context)
    assert images == pngs
    images[0] = b"\x89PNG\r\n\x1a\npoison"
    images.append(b"extra")
    images.reverse()

    pdf_again, images_again = bundles.read_bundle_materials(db, job, bundle, context=context)
    assert pdf_again == pdf
    assert images_again == pngs, "返回的 images 必须是独立 list/tuple 转换，不能共享可变容器"


def test_caller_mutation_of_confirmed_document_does_not_leak_across_gets(stored):
    """跨 GET 改返回 dict 也不能影响下一次 GET（跨请求只存深拷贝）。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(63)]
    _prepare(db, job, _page_pdf(), pngs)
    confirmed = _confirm(db, job, _stored_draft(db, job, pngs))
    key = confirmed["question_key"]

    first = bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    expected_hash = first["bundle_hash"]
    first["parts"][0]["image_artifact_id"] = str(uuid.uuid4())

    second = bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    assert second["parts"][0]["image_artifact_id"] == confirmed["parts"][0]["image_artifact_id"]
    assert second["bundle_hash"] == expected_hash


# --------------------------------------------------------------------------- #
# 5. bundle_hash 单独不足：确认 JSON sha 与真实 PDF sha 驱动失效
# --------------------------------------------------------------------------- #
def test_confirmation_json_sha_change_invalidates_material_proof(stored):
    """确认 JSON 的真实 sha 变化必须使材料证明失效（bundle_hash 不含确认信息）。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(70)]
    _prepare(db, job, _page_pdf(), pngs)
    confirmed = _confirm(db, job, _stored_draft(db, job, pngs))
    key = confirmed["question_key"]
    bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())

    entry = job.stage_outputs["regions"]["bundles"]["questions"][key]
    artifact = _artifact(db, entry["artifact_id"])
    original = _path_of(root, db, artifact).read_bytes()
    # 同尺寸篡改确认 JSON：DB 与指针都不变，只有真实字节变了。
    _path_of(root, db, artifact).write_bytes(_tamper(original))

    with pytest.raises(BusinessError) as failure:
        bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


def test_confirmation_metadata_change_invalidates_material_proof(stored):
    """确认记录（confirmed_by/at、revision）变化必须使证明失效。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(71)]
    _prepare(db, job, _page_pdf(), pngs)
    confirmed = _confirm(db, job, _stored_draft(db, job, pngs))
    key = confirmed["question_key"]
    bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())

    entry = job.stage_outputs["regions"]["bundles"]["questions"][key]
    entry["confirmed_at"] = LATER_AT
    with pytest.raises(BusinessError) as failure:
        bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


def test_bundle_hash_alone_does_not_cover_pdf_container(stored):
    """bundle_hash 不含 PDF 容器：换掉逐题 PDF 但 bundle_hash 不变时仍必须拒绝。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(72)]
    _prepare(db, job, _page_pdf(), pngs)
    draft = _stored_draft(db, job, pngs)
    confirmed = _confirm(db, job, draft)
    key = confirmed["question_key"]
    bundle = bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())

    # bundle_hash 只由材料内容决定；容器替换后哈希不变（用另一份容器验证前提）。
    other_container = _pdf_of(pngs) + b"\n% variant\n"
    assert hashlib.sha256(other_container).hexdigest() != bundle["crop_pdf_sha256"]
    assert bundles.compute_bundle_hash(bundle) == bundle["bundle_hash"]
    # 而 crop_pdf_sha256 确实在 bundle 里并驱动拒绝。
    assert bundle["crop_pdf_sha256"] != hashlib.sha256(other_container).hexdigest()

    crop = _artifact(db, bundle["crop_pdf_artifact_id"])
    _path_of(root, db, crop).write_bytes(other_container)
    _file_of(db, crop).sha256 = hashlib.sha256(other_container).hexdigest()
    _file_of(db, crop).size_bytes = len(other_container)
    crop.checksum = hashlib.sha256(other_container).hexdigest()

    with pytest.raises(BusinessError) as failure:
        bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


# --------------------------------------------------------------------------- #
# 6. 校验失败不发布；禁用/启用差分等价；未知/超限走原强路径
# --------------------------------------------------------------------------- #
def test_failed_verification_does_not_publish_and_recovers_after_fix(stored):
    """一次失败不得发布证明；修好后必须重新计算并成功（不是拿到旧的假成功）。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(80)]
    _prepare(db, job, _page_pdf(), pngs)
    confirmed = _confirm(db, job, _stored_draft(db, job, pngs))
    key = confirmed["question_key"]

    crop = _artifact(db, confirmed["crop_pdf_artifact_id"])
    original = _path_of(root, db, crop).read_bytes()
    _path_of(root, db, crop).write_bytes(_tamper(original))
    with pytest.raises(BusinessError):
        bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())

    _path_of(root, db, crop).write_bytes(original)
    repaired = bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    assert repaired["bundle_hash"] == confirmed["bundle_hash"]


def test_disabled_cache_is_equivalent_to_enabled_for_success_and_errors(stored, monkeypatch):
    """禁用证明缓存与启用时，成功字节与受控错误必须逐项等价。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(81)]
    _prepare(db, job, _page_pdf(), pngs)
    confirmed = _confirm(db, job, _stored_draft(db, job, pngs))
    key = confirmed["question_key"]

    enabled_ctx = SourceMaterialReadContext()
    enabled_bundle = bundles.load_confirmed_bundle(db, job, key, context=enabled_ctx)
    enabled_pdf, enabled_images = bundles.read_bundle_materials(db, job, enabled_bundle, context=enabled_ctx)

    disabled_ctx = SourceMaterialReadContext(cache_enabled=False)
    disabled_bundle = bundles.load_confirmed_bundle(db, job, key, context=disabled_ctx)
    disabled_pdf, disabled_images = bundles.read_bundle_materials(db, job, disabled_bundle, context=disabled_ctx)

    assert disabled_bundle == enabled_bundle
    assert disabled_pdf == enabled_pdf
    assert disabled_images == enabled_images

    # 受控错误也等价：损坏后两条路径都拒绝且错误码一致。
    crop = _artifact(db, confirmed["crop_pdf_artifact_id"])
    original = _path_of(root, db, crop).read_bytes()
    _path_of(root, db, crop).write_bytes(_tamper(original))
    codes = []
    for context in (SourceMaterialReadContext(), SourceMaterialReadContext(cache_enabled=False)):
        with pytest.raises(BusinessError) as failure:
            bundles.load_confirmed_bundle(db, job, key, context=context)
        codes.append(failure.value.code)
    _path_of(root, db, crop).write_bytes(original)
    assert codes[0] == codes[1] == ErrorCode.VERSION_CONFLICT


def test_global_cache_switch_off_recomputes_and_matches(stored, monkeypatch):
    """模块级 CACHE_ENABLED=False 时结果与开启一致，且不写证明。"""
    monkeypatch.setattr(proof_cache, "CACHE_ENABLED", False)
    db, root = stored
    job = _job()
    pngs = [_solid_png(82)]
    _prepare(db, job, _page_pdf(), pngs)
    confirmed = _confirm(db, job, _stored_draft(db, job, pngs))
    key = confirmed["question_key"]
    context = SourceMaterialReadContext()
    bundle = bundles.load_confirmed_bundle(db, job, key, context=context)
    pdf, images = bundles.read_bundle_materials(db, job, bundle, context=context)
    assert images == pngs
    assert proof_cache._proofs == {}

    context_again = SourceMaterialReadContext()
    again = bundles.load_confirmed_bundle(db, job, key, context=context_again)
    _, images_again = bundles.read_bundle_materials(db, job, again, context=context_again)
    assert again == bundle
    assert images_again == images
    assert proof_cache._proofs == {}


def test_oversized_evidence_still_computes_and_is_not_cached(stored, monkeypatch):
    """超过单条 64KiB 的证据仍按原强路径计算，不发布、也不拒绝。"""
    monkeypatch.setattr(proof_cache, "MAX_ENTRY_WEIGHT", 1024)
    compute_calls = []

    def compute():
        compute_calls.append(1)
        return None

    evidence = {"payload": "x" * 4096}
    assert proof_cache.cached_verification(evidence, compute) is None
    assert proof_cache.cached_verification(evidence, compute) is None
    assert len(compute_calls) == 2
    assert proof_cache._proofs == {}


def test_unknown_evidence_shapes_are_not_cached(stored):
    """未知/不可序列化的证据不能静默降级为命中：要么重算，要么抛原错误。"""
    compute_calls = []

    def compute():
        compute_calls.append(1)
        return "proof"

    assert proof_cache.cached_verification({"k": {"nested": [1, 2, 3]}}, compute) == "proof"
    assert proof_cache.cached_verification({"k": {"nested": [1, 2, 3]}}, compute) == "proof"
    assert len(compute_calls) == 1  # 可序列化的嵌套证据正常命中

    # 不可序列化：模块层已约定 fail loudly，不得返回假命中。
    with pytest.raises(TypeError):
        proof_cache.cached_verification({"bad": object()}, compute)


# --------------------------------------------------------------------------- #
# 7. 确认 JSON 损坏 / 无效 UTF-8 / 程序错误不被吞
# --------------------------------------------------------------------------- #
def test_corrupt_confirmation_json_falls_back_to_business_error(stored):
    """确认 JSON 字节损坏必须是受控 BusinessError，不能变成程序异常。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(90)]
    _prepare(db, job, _page_pdf(), pngs)
    confirmed = _confirm(db, job, _stored_draft(db, job, pngs))
    key = confirmed["question_key"]

    entry = job.stage_outputs["regions"]["bundles"]["questions"][key]
    artifact = _artifact(db, entry["artifact_id"])
    payload = b"\xff\xfe\x00broken"
    _path_of(root, db, artifact).write_bytes(payload)
    _file_of(db, artifact).sha256 = hashlib.sha256(payload).hexdigest()
    _file_of(db, artifact).size_bytes = len(payload)
    artifact.checksum = hashlib.sha256(payload).hexdigest()
    artifact.artifact_version = hashlib.sha256(payload).hexdigest()
    entry["artifact_version"] = artifact.artifact_version

    with pytest.raises(BusinessError) as failure:
        bundles.load_confirmed_bundle(db, job, key, context=SourceMaterialReadContext())
    assert failure.value.code is ErrorCode.VERSION_CONFLICT


def test_program_error_is_not_swallowed(stored, monkeypatch):
    """真实读取期间的 RuntimeError 必须透传，不能被当成业务回退。"""
    db, root = stored
    job = _job()
    pngs = [_solid_png(91)]
    _prepare(db, job, _page_pdf(), pngs)
    confirmed = _confirm(db, job, _stored_draft(db, job, pngs))

    def boom(*_args, **_kwargs):
        raise RuntimeError("unexpected bug")

    monkeypatch.setattr(bundle_io, "read_fd_bytes", boom)
    with pytest.raises(RuntimeError, match="unexpected bug"):
        bundles.load_confirmed_bundle(
            db, job, confirmed["question_key"], context=SourceMaterialReadContext(),
        )


def test_shared_context_deduplicates_finalize_source_checks_and_still_detects_tamper(stored, monkeypatch):
    """终审共用 SourceMaterialReadContext 避免同卷反复全量校验，且磁盘篡改仍必须失败关闭。"""
    from types import SimpleNamespace
    from app.services.questions.publishing import _require_mineru_source
    from app.services.questions.source_review import _clear_candidate_bytes, content_hash_of

    db, root = stored
    job = _job()
    job.stage_inputs = {"pipeline_version": "mineru-region-v1"}
    monkeypatch.setattr("app.services.questions.publishing.ai_review_enabled", lambda _inputs: True)
    pngs = [_solid_png(95)]
    _prepare(db, job, _page_pdf(), pngs)
    confirmed = _confirm(db, job, _stored_draft(db, job, pngs))
    candidate = SimpleNamespace(
        id=uuid.uuid4(),
        import_job_id=job.id,
        question_type=SimpleNamespace(value="subjective"),
        stem_text="1. 测试终审复用上下文",
        options_json=None,
        answer_text="1",
        solution_text="解析",
        notes_text=None,
        formulas=[],
        figures=[],
        status=SimpleNamespace(value="approved"),
        split_evidence={
            "question_key": confirmed["question_key"],
            "bundle_hash": confirmed["bundle_hash"],
            "materials": {
                "crop_pdf_sha256": confirmed["crop_pdf_sha256"],
                "image_sha256": [part["image_sha256"] for part in confirmed["parts"]],
            },
            "figure_refs": [],
            "problems": [],
        },
    )
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)

    proof_cache.clear_verification_cache()
    pdf_checks = 0
    real_check = bundles.assert_pdf_matches_pngs

    def counting_check(pdf, images):
        nonlocal pdf_checks
        pdf_checks += 1
        return real_check(pdf, images)

    monkeypatch.setattr(bundles, "assert_pdf_matches_pngs", counting_check)

    context = SourceMaterialReadContext()
    try:
        # 模拟 finalize_reviewed_import 同一候选两次调用 _require_mineru_source
        # （终审前置核验 + publish_candidate 内核验），只做 1 次 PDF/PNG 渲染比对。
        _require_mineru_source(db, job, candidate, context=context)
        _require_mineru_source(db, job, candidate, context=context)
        assert pdf_checks == 1
        assert len(context.digests) == 2
        _clear_candidate_bytes(context)
        assert context.materials == {}
        assert context.artifact_bytes == {}
        assert len(context.digests) == 2
    finally:
        context.clear()

    # 磁盘文件被篡改后，即使进程内缓存已热，新一次校验仍会读取真实字节并拒绝发布。
    png_artifact = _artifact(db, confirmed["parts"][0]["image_artifact_id"])
    _path_of(root, db, png_artifact).write_bytes(_solid_png(96))
    tamper_context = SourceMaterialReadContext()
    try:
        with pytest.raises(BusinessError) as failure:
            _require_mineru_source(db, job, candidate, context=tamper_context)
        assert failure.value.code is ErrorCode.VERSION_CONFLICT
    finally:
        tamper_context.clear()
