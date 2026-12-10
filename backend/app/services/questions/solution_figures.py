"""组卷网已确认解析图内的裁剪、候选绑定和发布核验。"""

from __future__ import annotations

from collections.abc import Iterator
import hashlib
import json
import uuid

from sqlalchemy.orm import Session

from app.models import CandidateStatus, File, ImportJob, ImportJobStage, ImportJobStatus, ProcessingArtifact, QuestionCandidate
from app.schemas.candidates import SolutionFigureSelection
from app.services.imports.artifacts import find_artifact, get_or_create_artifact, store_binary_asset
from app.services.imports.files import StoredUpload
from app.services.imports.limits import MAX_ASSET_BYTES, MAX_QUESTION_IMAGE_BYTES
from app.services.imports.question_source_bundle_io import read_verified_artifact
from app.services.questions.content_provenance import mark_human_content_provenance
from app.services.questions.source_review import (
    assert_review_tokens,
    crop_confirmed_part_pngs,
    load_current_bundle,
    read_source_material,
    rect_within,
    revoke_content_approval,
)
from app.services.zjw.solution_figure_detection import (
    SOLUTION_FIGURE_FIELD,
    SOLUTION_FIGURE_REVIEW_REASON,
    SOLUTION_IMAGE_RECT,
    SOLUTION_PART_ROLES,
    ZJW_SOLUTION_CROP as ZJW_SOLUTION_CROP,
)
from app.utils.errors import BusinessError, ErrorCode


_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def solution_crop_refs(evidence: dict) -> list[dict]:
    refs = evidence.get("figure_refs")
    return [
        ref for ref in refs if isinstance(ref, dict) and ref.get("kind") == ZJW_SOLUTION_CROP
    ] if isinstance(refs, list) else []


def solution_crop_refs_match(evidence: dict, figures: list) -> bool:
    """每个解析框保留对应的候选配图、角色及相对顺序。"""
    refs = solution_crop_refs(evidence)
    if not refs:
        return True
    ids = {ref["artifact_id"] for ref in refs if isinstance(ref.get("artifact_id"), str)}
    expected = [(ref.get("artifact_id"), ref.get("path"), "solution", None) for ref in refs]
    current = [
        (item.get("artifact_id"), item.get("path"), item.get("role"), item.get("option_label"))
        for item in figures if isinstance(item, dict) and str(item.get("artifact_id")) in ids
    ]
    return len(ids) == len(refs) and current == expected and all(ref.get("role") == "solution" for ref in refs)


def replace_solution_figures(
    db: Session, job: ImportJob, candidate: QuestionCandidate, selection: SolutionFigureSelection,
    *, created_uploads: list[StoredUpload],
) -> bool:
    """在当前审核写锁内替换同一个解析片段的选框，提交仍需单独审核。"""
    evidence = dict(candidate.split_evidence or {})
    assert_review_tokens(candidate, selection.bundle_hash, selection.content_hash)
    review_status = ((job.stage_outputs or {}).get("question_review") or {}).get("status")
    if (
        job.cancel_requested or job.status == ImportJobStatus.cancelled
        or review_status == "finalized"
        or candidate.status not in {CandidateStatus.review_required, CandidateStatus.approved, CandidateStatus.duplicate}
        or evidence.get("published_question_id")
        or (evidence.get("regeneration") or {}).get("status") in {"queued", "running"}
    ):
        raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "本题当前不能修改解析配图")
    bundle = load_current_bundle(db, job, candidate, expected_hash=selection.bundle_hash)
    if bundle.get("source_type") != "zjw_question":
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "仅支持从组卷网逐题解析原图框选配图")
    part = next((item for item in bundle["parts"] if item["part_id"] == selection.source_part_id), None)
    if part is None or part.get("role") not in SOLUTION_PART_ROLES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "请选择当前题的解析原图")
    if part.get("image_sha256") != selection.image_sha256:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "解析原图已变化，请重新加载")
    if len(set(selection.rects)) != len(selection.rects):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "解析配图包含重复选框")
    replaced_refs = [ref for ref in solution_crop_refs(evidence) if ref.get("source_part_id") == part["part_id"]]
    if not selection.rects and not replaced_refs:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "当前解析原图没有已保存的配图可移除")
    if len(selection.rects) < len(replaced_refs) and not selection.confirm_fewer:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图数量减少，请核对原图中的全部示意图并确认后保存")
    rects = [list(rect) for rect in selection.rects]
    png, _ = read_source_material(db, job, candidate, kind="part", part_id=part["part_id"])
    try:
        crops = crop_solution_part(png, rects) if rects else []
    except ValueError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "解析配图的选框无效、越界或图片超限") from exc

    previous_refs = evidence.get("figure_refs")
    if not isinstance(previous_refs, list):
        previous_refs = []
    replaced_ids = {ref["artifact_id"] for ref in replaced_refs if isinstance(ref.get("artifact_id"), str)}
    ref_position = next((i for i, ref in enumerate(previous_refs) if ref in replaced_refs), len(previous_refs))
    refs = [ref for ref in previous_refs if ref not in replaced_refs]
    previous_figures = candidate.figures or []
    figure_ids = [str(item.get("artifact_id")) if isinstance(item, dict) else None for item in previous_figures]
    figure_position = next((i for i, artifact_id in enumerate(figure_ids) if artifact_id in replaced_ids), None)
    if figure_position is None:
        # 旧配图全部缺失时，按证据顺序在后续解析片段的配图之前补回。
        following_ids = {
            str(ref.get("artifact_id")) for ref in previous_refs[ref_position:]
            if isinstance(ref, dict) and ref.get("kind") == ZJW_SOLUTION_CROP and ref not in replaced_refs
        }
        figure_position = next(
            (i for i, artifact_id in enumerate(figure_ids) if artifact_id in following_ids), len(previous_figures),
        )
    figures = [item for item, artifact_id in zip(previous_figures, figure_ids, strict=True) if artifact_id not in replaced_ids]
    new_crops = [
        persist_solution_crop(db, job, candidate, bundle, part, rect, cropped, created_uploads=created_uploads)
        for rect, cropped in crops
    ]
    refs[ref_position:ref_position] = [ref for ref, _ in new_crops]
    figures[figure_position:figure_position] = [figure for _, figure in new_crops]
    if refs == previous_refs and figures == previous_figures:
        return False

    from app.services.questions.zjw_formula_confirmation import keep_stem_formula_confirmation

    formula_confirmation = keep_stem_formula_confirmation(db, job, candidate, bundle)

    problems = [item for item in evidence.get("problems") or [] if item != SOLUTION_FIGURE_REVIEW_REASON]
    if (
        not refs and "figure_asset_missing" in problems
        and not solution_crop_refs_match({"figure_refs": replaced_refs}, previous_figures)
    ):
        from app.services.questions.publishing import unresolved_zjw_content_assets

        # 末组剪除时没有余下的引用可供通用门禁重算，只消除可归因到被移除图框的缺失。
        if not unresolved_zjw_content_assets(bundle, candidate, evidence, job=job):
            problems.remove("figure_asset_missing")
    candidate.figures = figures
    updated_evidence = {
        **evidence, "figure_refs": refs, "requires_human_review": True,
        "problems": problems,
    }
    if SOLUTION_FIGURE_FIELD in evidence or not rects:
        updated_evidence[SOLUTION_FIGURE_FIELD] = {"status": "reviewer_selected"}
    candidate.split_evidence = updated_evidence
    mark_human_content_provenance(candidate, ("figures",), candidate=True)
    # 当前向量来自题干、选项和题干公式，本操作只改变解析配图。
    revoke_content_approval(candidate, invalidate_embedding=False, stem_formula_confirmation=formula_confirmation)
    db.flush()
    return True


def crop_solution_part(
    png: bytes, rects: list[list[float]], *, max_bytes: int = MAX_QUESTION_IMAGE_BYTES,
) -> list[tuple[list[float], bytes]]:
    """同一张原图只解码一次；在任何配图入库前核对整组裁图容量。"""
    crops = []
    total_bytes = 0
    for rect, cropped in zip(rects, crop_confirmed_part_pngs(png, SOLUTION_IMAGE_RECT, rects), strict=True):
        total_bytes += len(cropped)
        if total_bytes > max_bytes:
            raise ValueError("solution crops exceed question image capacity")
        crops.append((rect, cropped))
    return crops


def persist_solution_crop(
    db, job, candidate, bundle: dict, part: dict, rect: list[float], cropped: bytes,
    *, created_uploads: list[StoredUpload],
) -> tuple[dict, dict]:
    digest = hashlib.sha256(cropped).hexdigest()
    provenance = {
        "kind": ZJW_SOLUTION_CROP,
        "derived_from": "confirmed_part_png",
        "question_key": bundle["question_key"],
        "bundle_hash": bundle["bundle_hash"],
        "candidate_id": str(candidate.id),
        "source_part_id": part["part_id"],
        "source_sha256": part["image_sha256"],
        "rect": rect,
    }
    key = json.dumps({**provenance, "sha256": digest}, sort_keys=True, separators=(",", ":"))
    version = "zjw-solution-" + hashlib.sha256(key.encode()).hexdigest()[:48]
    artifact = find_artifact(db, job.id, "question_figure", version)
    if artifact is None:
        stored = store_binary_asset(
            cropped, suffix=".png", filename="solution-figure.png", mime_type="image/png", max_bytes=MAX_ASSET_BYTES,
        )
        created_uploads.append(stored)
        file_rec = File(
            storage_key=stored.storage_key, original_filename=stored.original_filename,
            mime_type=stored.mime_type, size_bytes=stored.size_bytes, sha256=stored.sha256, file_type="question_figure",
        )
        db.add(file_rec)
        db.flush()
        artifact = get_or_create_artifact(
            db, job.id, "question_figure", version, file_id=file_rec.id,
            stage=ImportJobStage.extracting_questions, checksum=digest,
            artifact_metadata={**provenance, "candidate_version": candidate.version},
        )
    else:
        # 改回曾使用的图框时只复用身份与真实字节都一致的不可变产物。
        _read_crop_artifact(db, job, artifact.id, digest)
    metadata = artifact.artifact_metadata
    if (
        artifact.checksum != digest or not isinstance(metadata, dict)
        or any(metadata.get(key) != value for key, value in provenance.items())
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "解析配图来源校验失败")
    figure = {
        "artifact_id": str(artifact.id),
        "path": f"/api/v1/question-candidates/{candidate.id}/figures/{artifact.id}",
        "role": "solution",
    }
    ref = {
        **figure,
        "kind": ZJW_SOLUTION_CROP,
        "source_part_id": part["part_id"],
        "source_sha256": part["image_sha256"],
        "rect": rect,
        "sha256": digest,
    }
    return ref, figure


def _read_crop_artifact(db, job, artifact_id, digest) -> bytes:
    _artifact, _file, content = read_verified_artifact(
        db, job, artifact_id, expected_types={"question_figure"}, expected_file_types={"question_figure"},
        max_bytes=MAX_ASSET_BYTES, expected_sha=digest, mime_types={"image/png"}, magic=(_PNG_SIGNATURE,),
    )
    return content


def require_solution_figure_sources(db, job, candidate, bundle: dict, figures: list) -> None:
    """定稿时核对选框用途、顺序、当前材料归属和实际裁图字节。"""
    for _ in _verified_solution_crops(db, job, candidate, bundle, figures):
        pass


def verified_solution_crops(db, job, candidate, bundle: dict) -> Iterator[tuple[dict, bytes]]:
    """按当前图框读取已核验的派生字节，供独立审核与原解析图一起读取。"""
    return _verified_solution_crops(db, job, candidate, bundle, candidate.figures or [])


def _verified_solution_crops(db, job, candidate, bundle: dict, figures: list) -> Iterator[tuple[dict, bytes]]:
    evidence = candidate.split_evidence or {}
    if not solution_crop_refs_match(evidence, figures):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "解析配图缺失、顺序或归属变化，请重新核对")
    refs = {ref["artifact_id"]: ref for ref in solution_crop_refs(evidence)}
    source_assets = {str(asset.get("artifact_id")) for asset in bundle.get("figure_assets") or []}
    parts = {
        part["part_id"]: part for part in bundle["parts"] if part.get("role") in SOLUTION_PART_ROLES
    }
    for figure in figures:
        artifact_id = figure["artifact_id"]
        if artifact_id in source_assets:
            continue
        artifact = db.get(ProcessingArtifact, uuid.UUID(artifact_id))
        metadata = getattr(artifact, "artifact_metadata", None)
        if not isinstance(metadata, dict):
            metadata = {}
        ref = refs.get(artifact_id)
        if ref is None and metadata.get("kind") != ZJW_SOLUTION_CROP:
            continue
        part = parts.get(ref.get("source_part_id")) if ref is not None else None
        if (
            ref is None or part is None
            or metadata.get("kind") != ZJW_SOLUTION_CROP
            or metadata.get("derived_from") != "confirmed_part_png"
            or metadata.get("question_key") != bundle["question_key"]
            or metadata.get("bundle_hash") != bundle["bundle_hash"]
            or metadata.get("candidate_id") != str(candidate.id)
            or metadata.get("source_part_id") != part["part_id"]
            or metadata.get("source_sha256") != part["image_sha256"]
            or ref.get("source_sha256") != part["image_sha256"]
            or metadata.get("rect") != ref.get("rect")
            or not rect_within(SOLUTION_IMAGE_RECT, ref.get("rect"))
            or not ref.get("sha256")
        ):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "解析配图来源校验失败")
        yield ref, _read_crop_artifact(db, job, artifact_id, ref["sha256"])
