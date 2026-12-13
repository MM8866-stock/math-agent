"""Validate and synchronize normalized formal-question figure references."""

from __future__ import annotations

import uuid

from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import File, PaperQuestion, ProcessingArtifact, Question, QuestionCandidate, QuestionFigureReference
from app.services.questions.figure_roles import figures_with_source_roles
from app.schemas.figures import QuestionFigure
from app.utils.errors import BusinessError, ErrorCode


def normalize_question_figures(value: object) -> list[dict[str, str]] | None:
    """把配图值规范化为产物 ID 与路径的列表，非法时抛错。"""
    if value is None:
        return None
    if not isinstance(value, list):
        raise _invalid_figures()

    normalized: list[dict[str, str]] = []
    labels_by_artifact: dict[str, str | None] = {}
    try:
        for item in value:
            figure = (
                item
                if isinstance(item, QuestionFigure)
                else QuestionFigure.model_validate(item)
            )
            entry = {"artifact_id": str(figure.artifact_id), "path": figure.path}
            if figure.role is not None or (isinstance(item, dict) and "role" in item):
                entry["role"] = figure.role
            if figure.option_label is not None or (
                isinstance(item, dict) and "option_label" in item
            ):
                # 选项关联只属于题干图；显式 null 与缺省同样保留语义。
                if figure.option_label is not None and figure.role != "stem":
                    raise _invalid_figures()
                entry["option_label"] = figure.option_label
            artifact_id = entry["artifact_id"]
            if artifact_id in labels_by_artifact:
                previous = labels_by_artifact[artifact_id]
                # 同一产物不允许冲突标签；多图共享同一标签仍然合法。
                if (
                    previous is not None
                    and figure.option_label is not None
                    and previous != figure.option_label
                ):
                    raise _invalid_figures()
            if figure.option_label is not None:
                labels_by_artifact[artifact_id] = figure.option_label
            normalized.append(entry)
    except ValidationError as exc:
        raise _invalid_figures() from exc
    return normalized or None


async def validate_question_figures(
    db,
    value: object,
    *,
    import_job_id: uuid.UUID | None = None,
) -> list[dict[str, str]] | None:
    """校验配图产物存在且类型允许，返回规范化后的配图列表。"""
    normalized = normalize_question_figures(value)
    if not normalized:
        return None
    artifact_ids = {uuid.UUID(item["artifact_id"]) for item in normalized}
    statement = (
        select(
            ProcessingArtifact.id,
            ProcessingArtifact.artifact_type,
            File.mime_type,
            ProcessingArtifact.artifact_metadata,
            ProcessingArtifact.import_job_id,
        )
        .join(File, File.id == ProcessingArtifact.file_id)
        .where(ProcessingArtifact.id.in_(artifact_ids))
        .with_for_update(of=ProcessingArtifact)
    )
    if import_job_id is not None:
        statement = statement.where(
            ProcessingArtifact.import_job_id == import_job_id
        )
    rows = (await db.execute(statement)).all()
    _validate_artifact_rows(artifact_ids, rows, import_job_id=import_job_id)
    return normalized


def validate_question_figures_sync(
    db: Session,
    value: object,
    *,
    import_job_id: uuid.UUID | None = None,
) -> list[dict[str, str]] | None:
    """同步校验配图产物并返回规范化后的配图列表。"""
    normalized = normalize_question_figures(value)
    if not normalized:
        return None
    artifact_ids = {uuid.UUID(item["artifact_id"]) for item in normalized}
    statement = (
        select(
            ProcessingArtifact.id,
            ProcessingArtifact.artifact_type,
            File.mime_type,
            ProcessingArtifact.artifact_metadata,
            ProcessingArtifact.import_job_id,
        )
        .join(File, File.id == ProcessingArtifact.file_id)
        .where(ProcessingArtifact.id.in_(artifact_ids))
        .with_for_update(of=ProcessingArtifact)
    )
    if import_job_id is not None:
        statement = statement.where(
            ProcessingArtifact.import_job_id == import_job_id
        )
    rows = db.execute(statement).all()
    _validate_artifact_rows(artifact_ids, rows, import_job_id=import_job_id)
    return normalized


async def replace_question_figure_references(
    db,
    *,
    question_id: uuid.UUID,
    figures: list[dict[str, str]] | None,
) -> None:
    """先删除正式题的旧配图引用，再写入新引用。"""
    await db.execute(
        delete(QuestionFigureReference).where(
            QuestionFigureReference.question_id == question_id
        )
    )
    db.add_all(_reference_rows(question_id, figures))
    # 附图属于分析输入：替换成功后旧评估必须失效（局部导入避免模块环）。
    from app.services.metadata.application import mark_metadata_stale

    question = await db.get(Question, question_id)
    if question is not None:
        await mark_metadata_stale(
            db, question=question, reason="question_figures_replaced"
        )
    await db.flush()


def replace_question_figure_references_sync(
    db: Session,
    *,
    question_id: uuid.UUID,
    figures: list[dict[str, str]] | None,
) -> None:
    """同步版本：替换正式题的配图引用行。"""
    db.execute(
        delete(QuestionFigureReference).where(
            QuestionFigureReference.question_id == question_id
        )
    )
    db.add_all(_reference_rows(question_id, figures))
    db.flush()


async def question_figure_values(db, question_id: uuid.UUID) -> list[dict[str, str]]:
    """返回正式题配图引用值，必要时用题目镜像补齐角色/选项标签信息。"""
    rows = (
        await db.scalars(
            select(QuestionFigureReference)
            .where(QuestionFigureReference.question_id == question_id)
            .order_by(QuestionFigureReference.position)
        )
    ).all()
    values = [_row_value(row) for row in rows]
    mirror_keys = ("role", "option_label")

    def _missing(value: dict) -> list[str]:
        return [key for key in mirror_keys if key not in value]

    if not values or not any(_missing(value) for value in values):
        return values
    question = await db.get(Question, question_id)
    mirror = question.figures if question is not None and isinstance(question.figures, list) else []
    aligned = len(mirror) == len(values) and all(
        isinstance(item, dict) and (item.get("artifact_id"), item.get("path")) == (value["artifact_id"], value["path"])
        for item, value in zip(mirror, values)
    )
    if aligned:
        for value, item in zip(values, mirror):
            for key in _missing(value):
                if key in item:
                    value[key] = item[key]  # explicit null is distinct from missing
    if not aligned or not any(_missing(value) for value in values):
        return values
    # A single confirmed source candidate is sufficient evidence; merged questions
    # with multiple sources remain unknown rather than guessing which source won.
    candidates = (await db.scalars(
        select(QuestionCandidate).join(PaperQuestion, PaperQuestion.candidate_id == QuestionCandidate.id)
        .where(PaperQuestion.question_id == question_id).limit(2)
    )).all()
    if len(candidates) == 1:
        from app.services.questions.figure_duplicates import effective_figures
        inferred = effective_figures(figures_with_source_roles(candidates[0].figures, candidates[0].split_evidence))
        if isinstance(inferred, list) and len(inferred) == len(values):
            for value, source in zip(values, inferred):
                for key in _missing(value):
                    if (
                        isinstance(source, dict)
                        and (source.get("artifact_id"), source.get("path")) == (value["artifact_id"], value["path"])
                    ):
                        if key == "role" and source.get("role") in {"stem", "solution"}:
                            value["role"] = source["role"]
                        if key == "option_label" and isinstance(source.get("option_label"), str):
                            value["option_label"] = source["option_label"]
    return values


def _reference_rows(
    question_id: uuid.UUID,
    figures: list[dict[str, str]] | None,
) -> list[QuestionFigureReference]:
    return [
        QuestionFigureReference(
            question_id=question_id,
            position=position,
            artifact_id=uuid.UUID(figure["artifact_id"]),
            path=figure["path"],
            role=figure.get("role"),
            option_label=figure.get("option_label"),
        )
        for position, figure in enumerate(figures or [])
    ]


def _row_value(row: QuestionFigureReference) -> dict[str, str]:
    value = {"artifact_id": str(row.artifact_id), "path": row.path}
    if row.role is not None:
        value["role"] = row.role
    if row.option_label is not None:
        value["option_label"] = row.option_label
    return value

def _validate_artifact_rows(artifact_ids, rows, *, import_job_id=None) -> None:
    valid_ids = {
        artifact_id
        for artifact_id, artifact_type, mime_type, metadata, row_job_id in rows
        if _figure_artifact_allowed(
            artifact_type,
            mime_type,
            metadata,
            row_job_id=row_job_id,
            import_job_id=import_job_id,
        )
    }
    if valid_ids != artifact_ids:
        raise _invalid_figures()


def _figure_artifact_allowed(artifact_type, mime_type, metadata, *, row_job_id, import_job_id) -> bool:
    if not isinstance(mime_type, str) or not mime_type.startswith("image/"):
        return False
    if artifact_type == "mineru_image":
        return True
    if artifact_type != "question_figure" or not isinstance(metadata, dict):
        return False
    if import_job_id is not None and row_job_id != import_job_id:
        return False
    return bool(
        metadata.get("source_part_id")
        and metadata.get("bundle_hash")
        and metadata.get("question_key")
        and metadata.get("derived_from") in {"confirmed_part_png", "zjw_content_asset"}
    )


def _invalid_figures() -> BusinessError:
    return BusinessError(
        ErrorCode.VALIDATION_ERROR,
        "Question figures must reference existing image artifacts",
    )


def validate_candidate_figure_sources_sync(db, candidate, figures) -> None:
    """关联图只能来自当前题确认包，或本题当前片段的受控人工补图。"""
    from app.models import ImportJob
    from app.services.questions.solution_figures import ZJW_SOLUTION_CROP, require_solution_figure_sources
    from app.services.questions.source_review import load_current_bundle, rect_within
    from app.services.imports.question_crops import MAX_IMAGE_BYTES
    evidence = candidate.split_evidence if isinstance(candidate.split_evidence, dict) else {}
    job = db.get(ImportJob, candidate.import_job_id)
    if job is None:
        raise _invalid_figures()
    bundle = load_current_bundle(db, job, candidate, expected_hash=evidence.get("bundle_hash"))
    from app.services.questions.figure_duplicates import has_relations, match_confirmed_sources
    if has_relations(figures) or has_relations(getattr(candidate, "figures", None)):
        try:
            # 恢复也要查旧关系的双方；新关系只能来自同一份已核验的权威图像清单。
            match_confirmed_sources(figures, evidence, bundle)
            if figures is not candidate.figures:
                match_confirmed_sources(candidate.figures, evidence, bundle)
        except ValueError as exc:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, str(exc)) from exc
    zjw = bundle.get("source_type") == "zjw_question"
    if zjw:
        require_solution_figure_sources(db, job, candidate, bundle, figures or [])
    parts = {part.get("part_id"): part for part in bundle.get("parts") or [] if isinstance(part, dict)}
    assets = {str(asset.get("artifact_id")): asset for asset in bundle.get("figure_assets") or [] if isinstance(asset, dict) and asset.get("artifact_id")}
    for figure in figures or []:
        artifact_id = str(figure.get("artifact_id"))
        artifact = db.get(ProcessingArtifact, uuid.UUID(artifact_id))
        if artifact is None or artifact.import_job_id != candidate.import_job_id:
            raise _invalid_figures()
        asset = assets.get(artifact_id)
        if asset is not None:
            if asset.get("source_part_id") not in parts or getattr(artifact, "checksum", None) != asset.get("sha256"):
                raise _invalid_figures()
            continue
        metadata = artifact.artifact_metadata if isinstance(artifact.artifact_metadata, dict) else {}
        if zjw and metadata.get("kind") == ZJW_SOLUTION_CROP:
            continue  # 已按解析原图的坐标和本题证据校验。
        part = parts.get(metadata.get("source_part_id"))
        if (artifact.artifact_type != "question_figure"
            or metadata.get("derived_from") != "confirmed_part_png"
            or metadata.get("question_key") != evidence.get("question_key")
            or metadata.get("bundle_hash") != evidence.get("bundle_hash")
            or part is None
            or not part.get("image_sha256")
            or metadata.get("source_sha256") != part["image_sha256"]
            or not rect_within(part.get("rect"), metadata.get("rect"))):
            raise _invalid_figures()
        file_rec = db.get(File, artifact.file_id)
        if (file_rec is None or not str(file_rec.mime_type).startswith("image/")
            or artifact.checksum != file_rec.sha256
            or type(file_rec.size_bytes) is not int or not 0 < file_rec.size_bytes <= MAX_IMAGE_BYTES):
            raise _invalid_figures()
