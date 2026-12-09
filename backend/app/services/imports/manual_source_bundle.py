"""Versioned, human-confirmed PDF sources; deliberately independent of MinerU contracts."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re

from app.services.imports.limits import CROP_DPI
from app.services.imports.layout_config import CROP_PROFILE
from app.services.imports.region_review_assets import crop_pdf_bytes, read_job_bytes, read_json_artifact
from app.utils.errors import BusinessError, ErrorCode

SCHEMA = "pdf-manual-source-bundle-v1"
SOURCE_TYPE = "pdf_manual"
_HASH = re.compile(r"^[0-9a-f]{64}$")


def digest(value: dict) -> str:
    body = {key: val for key, val in value.items() if key != "bundle_hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def build(question, crop, *, revision, source_sha, recovery, suggestions) -> dict:
    parts = []
    for part, artifact_id, sha in zip(question["parts"], crop["preview_artifact_ids"], crop["image_sha256"], strict=True):
        parts.append({**deepcopy(part), "image_artifact_id": artifact_id, "image_sha256": sha})
    bundle = {
        "schema_version": SCHEMA, "source_type": SOURCE_TYPE, "question_key": question["question_key"],
        "question_no": question.get("question_no"), "source_order": question["source_order"],
        "region_revision": revision, "source_sha256": source_sha,
        "source_artifact_id": recovery["source_artifact_id"], "recovery_policy": recovery["policy"],
        "recovery_operation_id": recovery["operation_id"], "crop_profile": CROP_PROFILE, "crop_dpi": CROP_DPI,
        "render_parameters": {"coordinate_space": "display-normalized-1000", "dpi": CROP_DPI},
        "crop_pdf_artifact_id": crop["pdf_artifact_id"], "crop_pdf_sha256": crop["checksum"],
        "parts": parts, "figure_assets": [], "problems": [], "shared_material_refs": question.get("shared_material_keys") or [],
        "answer_state": question.get("answer_status") or "unknown", "solution_state": question.get("solution_status") or "unknown",
        "suggested_fields": suggestions, "requires_human_review": True,
    }
    bundle["bundle_hash"] = digest(bundle)
    return bundle


def validate(bundle: object) -> dict:
    if not isinstance(bundle, dict) or bundle.get("schema_version") != SCHEMA or bundle.get("source_type") != SOURCE_TYPE:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "人工来源材料版本不受支持")
    if bundle.get("bundle_hash") != digest(bundle) or not _HASH.fullmatch(bundle.get("source_sha256", "")):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "人工来源材料摘要不一致")
    if bundle.get("crop_profile") != CROP_PROFILE or bundle.get("crop_dpi") != CROP_DPI or not bundle.get("parts"):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "人工来源裁剪参数不一致")
    return bundle


def verify_source(db, job, bundle, *, context=None) -> bytes:
    from app.services.imports.crop_recovery import source_pdf
    content, sha, artifact_id, _pages = source_pdf(db, job, render=False, context=context)
    if sha != bundle.get("source_sha256") or artifact_id != bundle.get("source_artifact_id"):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "人工来源 PDF 已变化")
    return content


def read_materials(db, job, bundle, *, context=None):
    validate(bundle)
    verify_source(db, job, bundle, context=context)
    pdf = crop_pdf_bytes(db, job, bundle["crop_pdf_artifact_id"], revision=bundle["region_revision"],
                         expected_sha=bundle["crop_pdf_sha256"], current_revision=bundle["region_revision"], context=context)
    images = []
    for part in bundle["parts"]:
        _artifact, data = read_job_bytes(db, job, part["image_artifact_id"], expected_types={"question_crop_preview"},
                                       expected_sha=part["image_sha256"], mime_types={"image/png"}, magic=(b"\x89PNG\r\n\x1a\n",), context=context)
        images.append(data)
    # Same PDF/PNG relationship check as the ordinary source contract; never accept arbitrary PDFs.
    import pymupdf
    try:
        with pymupdf.open(stream=pdf, filetype="pdf") as doc:
            if doc.page_count != len(images):
                raise ValueError("parts")
            for page, expected in zip(doc, images, strict=True):
                refs = page.get_images(full=True)
                if len(refs) != 1:
                    raise ValueError("image")
                actual = pymupdf.Pixmap(doc, refs[0][0])
                original = pymupdf.Pixmap(expected)
                if actual.width != original.width or actual.height != original.height or actual.samples != original.samples:
                    raise ValueError("pixels")
    except (pymupdf.mupdf.FzErrorBase, RuntimeError, ValueError, TypeError) as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "人工来源 PDF/图片不一致") from exc
    return pdf, images


def load(db, job, question_key, *, expected_hash=None, context=None) -> dict:
    from app.services.imports.crop_recovery import recovery_state
    regions, _recovery = recovery_state(job)
    pointers = regions.get("manual_bundles") or {}
    if pointers.get("active") is not True or regions.get("confirmed_revision") != regions.get("revision"):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "人工来源尚未确认或已重开")
    entry = (pointers.get("questions") or {}).get(question_key)
    if not isinstance(entry, dict):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "人工来源题目不存在")
    bundle = validate(read_json_artifact(db, job, entry.get("artifact_id"), expected_types={"manual_question_source_bundle"}))
    if bundle.get("question_key") != question_key or bundle.get("region_revision") != regions["revision"] or bundle["bundle_hash"] != entry.get("bundle_hash") or expected_hash is not None and expected_hash != bundle["bundle_hash"]:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "人工来源材料已过期")
    read_materials(db, job, bundle, context=context)
    return bundle
