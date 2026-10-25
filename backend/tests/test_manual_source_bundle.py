"""人工来源 bundle：版本/摘要/裁剪参数 fail-close，且不伪造 MinerU 解析摘要。"""
from __future__ import annotations

import sys
import types

import pytest
import pymupdf

from app.services.imports import manual_source_bundle as bundles
from app.utils.errors import BusinessError, ErrorCode

SHA = "c" * 64


def question() -> dict:
    return {
        "question_key": "q0001", "question_no": "1", "source_order": 0,
        "parts": [{"part_id": "p1", "page_no": 1, "rect": [0, 0, 10, 10], "role": "stem"}],
        "shared_material_keys": [], "answer_status": "unknown", "solution_status": "unknown",
    }


def crop() -> dict:
    return {"preview_artifact_ids": ["preview-1"], "image_sha256": [SHA],
            "pdf_artifact_id": "crop-pdf-1", "checksum": "d" * 64}


def recovery() -> dict:
    return {"source_artifact_id": "artifact-1", "policy": "pdf-draft-v1", "operation_id": "op-1"}


def bundle() -> dict:
    return bundles.build(question(), crop(), revision=2, source_sha=SHA, recovery=recovery(), suggestions={"q0001": {"stem_text": ""}})


def tampered(**changes) -> dict:
    value = {**bundle(), **changes}
    value["bundle_hash"] = bundles.digest(value)
    return value


def conflict(call) -> BusinessError:
    with pytest.raises(BusinessError) as info:
        call()
    assert info.value.code is ErrorCode.VERSION_CONFLICT
    return info.value


def test_build_is_versioned_human_source_without_fake_mineru_digests():
    value = bundle()
    assert value["schema_version"] == "pdf-manual-source-bundle-v1"
    assert value["source_type"] == "pdf_manual"
    assert value["requires_human_review"] is True
    assert value["bundle_hash"] == bundles.digest(value)
    assert not {"parser_hash", "content_list", "mineru_hash"} & set(value)
    assert value["parts"][0]["image_sha256"] == SHA
    assert bundles.validate(value) == value


def test_digest_ignores_its_own_hash_and_covers_every_other_field():
    value = bundle()
    assert bundles.digest({**value, "bundle_hash": "f" * 64}) == value["bundle_hash"]
    assert bundles.digest({**value, "suggested_fields": {"q0001": {"stem_text": "改"}}}) != value["bundle_hash"]


def test_unknown_schema_or_source_type_is_rejected_before_use():
    conflict(lambda: bundles.validate({**bundle(), "schema_version": "pdf-manual-source-bundle-v2"}))
    conflict(lambda: bundles.validate({**bundle(), "source_type": "mineru"}))


def test_tampered_content_and_bad_source_sha_fail_closed():
    conflict(lambda: bundles.validate({**bundle(), "suggested_fields": {"q0001": {"stem_text": "伪造"}}}))
    conflict(lambda: bundles.validate(tampered(source_sha256="not-a-sha")))


def test_wrong_crop_parameters_or_empty_parts_are_rejected():
    conflict(lambda: bundles.validate(tampered(crop_dpi=72)))
    conflict(lambda: bundles.validate(tampered(crop_profile="crop-v2")))
    conflict(lambda: bundles.validate(tampered(parts=[])))


def _fake_recovery(monkeypatch, regions: dict) -> None:
    module = types.ModuleType("app.services.imports.crop_recovery")
    module.recovery_state = lambda job: (regions, {"schema_version": "crop-review-draft-v1"})
    monkeypatch.setitem(sys.modules, "app.services.imports.crop_recovery", module)


def _regions(value: dict, *, revision: int = 2, confirmed: int = 2, active: bool = True) -> dict:
    return {"revision": revision, "confirmed_revision": confirmed,
            "manual_bundles": {"active": active, "questions": {"q0001": {"artifact_id": "bundle-artifact", "bundle_hash": value["bundle_hash"]}}}}


def test_load_requires_confirmed_active_pointer_and_matching_revision(monkeypatch):
    value = bundle()
    _fake_recovery(monkeypatch, _regions(value))
    monkeypatch.setattr(bundles, "read_json_artifact", lambda *a, **k: value)
    monkeypatch.setattr(bundles, "read_materials", lambda *a, **k: (b"pdf", [b"png"]))
    assert bundles.load(None, None, "q0001")["bundle_hash"] == value["bundle_hash"]

    _fake_recovery(monkeypatch, _regions(value, confirmed=1))
    conflict(lambda: bundles.load(None, None, "q0001"))
    _fake_recovery(monkeypatch, _regions(value, active=False))
    conflict(lambda: bundles.load(None, None, "q0001"))


def test_load_rejects_stale_hash_and_unknown_question(monkeypatch):
    value = bundle()
    _fake_recovery(monkeypatch, _regions(value))
    monkeypatch.setattr(bundles, "read_json_artifact", lambda *a, **k: value)
    monkeypatch.setattr(bundles, "read_materials", lambda *a, **k: (b"pdf", [b"png"]))
    conflict(lambda: bundles.load(None, None, "q0001", expected_hash="e" * 64))
    with pytest.raises(BusinessError) as info:
        bundles.load(None, None, "q9999")
    assert info.value.code is ErrorCode.RESOURCE_NOT_FOUND


def _png(value: int) -> bytes:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 12, 12))
    pixmap.clear_with(value)
    return pixmap.tobytes("png")


def _pdf(*images: bytes | None) -> bytes:
    doc = pymupdf.open()
    try:
        for image in images:
            page = doc.new_page(width=120, height=120)
            if image is not None:
                page.insert_image(pymupdf.Rect(0, 0, 120, 120), stream=image)
        return doc.tobytes()
    finally:
        doc.close()


def _wire_materials(monkeypatch, pdf: bytes, images: list[bytes]) -> None:
    monkeypatch.setattr(bundles, "verify_source", lambda *a, **k: pdf)
    monkeypatch.setattr(bundles, "crop_pdf_bytes", lambda *a, **k: pdf)
    queue = list(images)
    monkeypatch.setattr(bundles, "read_job_bytes", lambda *a, **k: (None, queue.pop(0)))


def test_read_materials_accepts_the_matching_pdf_and_png_pixels(monkeypatch):
    value = bundle()
    png = _png(200)
    _wire_materials(monkeypatch, _pdf(png), [png])
    pdf, images = bundles.read_materials(None, None, value)
    assert pdf.startswith(b"%PDF") and images == [png]


def test_read_materials_rejects_pdf_whose_pixels_differ_from_the_png(monkeypatch):
    value = bundle()
    _wire_materials(monkeypatch, _pdf(_png(200)), [_png(30)])
    conflict(lambda: bundles.read_materials(None, None, value))


def test_read_materials_rejects_page_count_or_missing_image_mismatch(monkeypatch):
    value = bundle()
    png = _png(200)
    _wire_materials(monkeypatch, _pdf(png, png), [png])
    conflict(lambda: bundles.read_materials(None, None, value))
    _wire_materials(monkeypatch, _pdf(None), [png])
    conflict(lambda: bundles.read_materials(None, None, value))


def test_verify_source_binds_the_frozen_pdf_sha_and_artifact(monkeypatch):
    module = types.ModuleType("app.services.imports.crop_recovery")
    module.source_pdf = lambda db, job, **kwargs: (b"%PDF-real", SHA, "artifact-1", 1)
    monkeypatch.setitem(sys.modules, "app.services.imports.crop_recovery", module)
    assert bundles.verify_source(None, None, bundle()) == b"%PDF-real"
    conflict(lambda: bundles.verify_source(None, None, {**bundle(), "source_sha256": "e" * 64}))
    conflict(lambda: bundles.verify_source(None, None, {**bundle(), "source_artifact_id": "artifact-2"}))
