"""逐题 question-source-bundle-v1。

草稿只描述已经排好序的裁剪件，不从 OCR 重排。确认事务把不可变 JSON
写入 ProcessingArtifact，并把当前指针放在 ``stage_outputs["regions"]["bundles"]``。
本模块不提交调用方事务，也不在读取时重裁。

``regions["bundles"]``::

    {
      "schema_version": "question-source-bundle-v1",
      "active": true,
      "confirmed_revision": 4,
      "questions": {
        "q0001": {
          "question_key": "q0001",
          "source_order": 1,
          "bundle_hash": "<材料摘要>",
          "artifact_id": "<uuid>",
          "artifact_version": "<规范化 JSON sha256>",
          "region_revision": 4,
          "confirmed_by": "user",
          "confirmed_at": "2026-09-25T00:00:00+00:00"
        }
      }
    }

重新打开只把 ``active`` 和两处 ``confirmed_revision`` 清掉，历史产物行保留。
``mineru_artifact_hash`` 是当前 content_list 与选中 layout.json 的内容摘要，
不是产物 UUID，也不能只用 B 的 layout canonical hash 代替。
选中的 layout 必须是 ``regions.source_artifact_id``，并且属于当前 ``mineru.raw_json``。
``source_order`` 记在当前指针和材料 JSON，但不进入 ``bundle_hash``。
``bundle_hash`` 含有序几何、角色、来源、共享/答案关系、源/解析摘要、
DPI/profile/渲染参数、PNG 与配图内容摘要；不含修订号、产物 UUID、
确认元数据、存储路径、PDF 容器摘要和题目顺序。

后续 region_review 在同一个事务里调用 ``confirm_question_source_bundles``。
D 只依赖 ``load_confirmed_bundle``、``read_bundle_materials`` 和
``bundle_input_fingerprint``。
"""
from __future__ import annotations

import json
import re
import uuid
from copy import deepcopy

from app.models import ImportJobStatus, ProcessingArtifact
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, block_fields_enabled
from app.services.imports.artifacts import get_or_create_artifact
from app.services.imports.layout_text_semantics import LABEL_CONTRACT_SOURCE_COMPLETE, label_contract_supported
from app.services.imports.limits import MAX_PDF_PAGES, MAX_QUESTION_IMAGE_BYTES, MAX_QUESTIONS as MAX_QUESTIONS, MIB
from app.services.imports.question_source_bundle_io import (
    JSON_MIME,
    SourceMaterialReadContext,
    prefetch_artifacts,
    current_dependency_ids,
    artifact_evidence,
    MAX_ASSET_BYTES,
    MAX_BUNDLE_BYTES,
    MAX_PIXELS,
    PDF_MIME,
    PNG_MIME,
    assert_pdf_matches_pngs,
    canonical_json,
    current_mineru_artifact_hash,
    current_source_sha256,
    ensure_image_pixel_budget,
    figure_resource_path,
    persist_bytes,
    read_verified_artifact,
    sha256_hex,
    source_byte_limit,
)
from app.services.questions.source_review import crop_confirmed_part_png
from app.utils.errors import BusinessError, ErrorCode

SCHEMA_VERSION = "question-source-bundle-v1"
BUNDLE_ARTIFACT_TYPE = "question_source_bundle"
FIGURE_ARTIFACT_TYPE = "question_figure"
_ROLES = {"shared", "question", "continuation", "figure", "table", "answer", "solution"}
_SOURCES = {"manual", "block", "generated"}
_STATES = {"source_absent", "not_selected", "selected", "unknown"}
_FIGURE_KINDS = {"figure", "table"}
_ASSET_KINDS = {"question_figure", "mineru_image"}
_READABLE_STATUSES = {
    ImportJobStatus.queued.value,
    ImportJobStatus.running.value,
    ImportJobStatus.succeeded.value,
    ImportJobStatus.failed.value,
    ImportJobStatus.awaiting_region_review.value,
}
_QUESTION_KEY = re.compile(r"^[A-Za-z0-9_-]{1,24}$")
_PART_ID = re.compile(r"^p[0-9a-f]{16}$")
_FIGURE_ID = re.compile(r"^f[0-9a-f]{16}$")
_MATERIAL_KEY = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_BLOCK_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$"
)
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_PDF_MAGIC = b"%PDF-"
_IMAGE_MIMES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
_BINDING_KEYS = (
    "binding_id",
    "config_version",
    "purpose",
    "model_name",
    "supports_images",
    "shared_from",
    "provider_id",
    "provider_version",
    "request_parameters",
)
_IGNORED_FINGERPRINT_KEYS = {
    "region_revision",
    "revision",
    "confirmed_revision",
    "artifact_id",
    "artifact_ids",
    "job_id",
    "file_id",
    "confirmed_by",
    "confirmed_at",
    "path",
    "storage_key",
    "bundle_hash",
}
_DEFAULT_RENDER = {
    "alpha": False,
    "clip": "display-floor-ceil-v1",
    "colorspace": "rgb",
    "figure_clip": "exact",
}


def load_confirmed_bundle(db, job, question_key: str, *, expected_hash: str | None = None, context: SourceMaterialReadContext | None = None) -> dict:
    """读取当前有效确认。任务已成功待二审时仍可读；取消、重开和旧确认拒绝。"""

    bundle = _load_confirmed_document(db, job, question_key, expected_hash, context=context)
    _read_material_bytes(db, job, bundle, context=context)
    return bundle


def read_bundle_materials(db, job, bundle: dict, *, context: SourceMaterialReadContext | None = None) -> tuple[bytes, list[bytes]]:
    """返回已确认的逐题 PDF 和按 parts 顺序的 PNG。缺件或校验失败时不重裁。"""

    if not isinstance(bundle, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "确认材料无效")
    _reject_unreadable(job)
    state = _active_bundles(_regions(job))
    key = bundle.get("question_key")
    entry = _entry(state, key) if isinstance(key, str) else None
    if entry is None or entry.get("bundle_hash") != bundle.get("bundle_hash"):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪确认已过期")
    _require_hash(bundle)
    _require_current_digests(db, job, bundle, context=context)
    return _read_material_bytes(db, job, bundle, context=context)


def bundle_input_fingerprint(bundle: dict, stage_inputs: dict) -> str:
    """材料与版本决定输入；新组装不读取、不哈希未使用的文本绑定或调用预算。"""

    if not isinstance(stage_inputs, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "精识别输入无效")
    digest = _require_hash(bundle) if isinstance(bundle, dict) else None
    if digest is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "确认材料无效")
    assembled = block_fields_enabled(stage_inputs)  # 未知/不完整复用标记先拒绝。
    layout = stage_inputs.get("layout_config")
    layout = layout if isinstance(layout, dict) else {}
    payload = {
        "bundle_hash": digest,
        "pipeline_version": _optional_text(stage_inputs.get("pipeline_version")),
        "recognition_mode": _optional_text(stage_inputs.get("recognition_mode")),
        "review_policy": _optional_text(stage_inputs.get("review_policy")),
    }
    contract = layout.get("label_contract_version")
    if not label_contract_supported(layout.get("label_schema_version"), contract):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "任务冻结的定位契约不受支持")
    # 提取方式不改变冻结契约；历史任务不增加键，以保持既有指纹。
    if contract == LABEL_CONTRACT_SOURCE_COMPLETE:
        payload["label_contract_version"] = contract
    if assembled:
        if bundle.get("block_role_version") != BLOCK_FIELDS_VERSION:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "确认材料缺少有效块角色版本")
    else:
        payload.update(
            extract_binding=_public_binding(stage_inputs.get("extract_binding")),
            extract_prompt_version=_text_version(stage_inputs, layout, "extract_prompt_version"),
            extract_schema_version=_text_version(stage_inputs, layout, "extract_schema_version"),
            request_parameters=_public_parameters(_request_parameters(stage_inputs, layout)),
        )
    if "reuse_policy" in stage_inputs:
        payload["reuse_policy"] = stage_inputs["reuse_policy"]
        payload["reuse_extraction_version"] = stage_inputs.get("reuse_extraction_version")
        payload["mineru_config"] = stage_inputs.get("mineru_config")
    # 旧任务无版本字段时保持既有指纹；新任务切换版本必须重做结果校验。
    if stage_inputs.get("source_edition") in {"student", "annotated"}:
        payload["source_edition"] = stage_inputs["source_edition"]
    return sha256_hex(canonical_json(payload))


def compute_bundle_hash(bundle: dict) -> str:
    """只哈希实际材料。修订号、产物 ID、确认记录、path 和题目顺序不参加。"""

    return sha256_hex(canonical_json(_hash_payload(bundle)))


def build_draft_bundle(
    *,
    question_key: str,
    question_no: str | None,
    region_revision: int,
    source_sha256: str,
    mineru_artifact_hash: str,
    parts: list[dict],
    crop_pdf_artifact_id: str,
    crop_pdf_sha256: str,
    crop_profile: str,
    crop_dpi: int,
    source_order: int,
    render_parameters: dict | None = None,
    shared_material_refs: list[dict] | None = None,
    figure_assets: list[dict] | None = None,
    problems: list[dict] | None = None,
    answer_state: str | None = None,
    solution_state: str | None = None,
    answer_in_source: bool | None = None,
    solution_in_source: bool | None = None,
    block_roles: list[dict] | None = None,
    graphic_semantics_version: str | None = None,
) -> dict:
    """由已有的有序裁剪件生成草稿。调用方给出的顺序原样保留。"""

    key = _question_key(question_key)
    normalized_parts = _parts(key, parts)
    public_parts = [_public_part(part) for part in normalized_parts]
    bundle = {
        "schema_version": SCHEMA_VERSION,
        "question_key": key,
        "question_no": _question_no(question_no),
        "region_revision": _revision_value(region_revision),
        "source_sha256": _digest(source_sha256, "标准 PDF 摘要无效"),
        "mineru_artifact_hash": _digest(mineru_artifact_hash, "解析摘要无效"),
        "parts": public_parts,
        "shared_material_refs": _shared_refs(shared_material_refs, normalized_parts, key),
        "figure_assets": _figure_assets(figure_assets, public_parts),
        "problems": _problems(problems, {part["part_id"] for part in public_parts}),
        "crop_pdf_artifact_id": _uuid_text(crop_pdf_artifact_id, "逐题 PDF 不存在"),
        "crop_pdf_sha256": _digest(crop_pdf_sha256, "逐题 PDF 摘要无效"),
        "image_artifact_ids": [part["image_artifact_id"] for part in public_parts],
        "crop_profile": _profile(crop_profile),
        "crop_dpi": _dpi(crop_dpi),
        "render_parameters": _render_parameters(render_parameters),
        "source_order": _source_order(source_order),
        "answer_state": _state(public_parts, "answer", answer_state, answer_in_source),
        "solution_state": _state(public_parts, "solution", solution_state, solution_in_source),
    }
    if block_roles is not None:
        from app.services.imports.mineru_reuse_labels import validate_block_roles
        bundle["block_role_version"] = BLOCK_FIELDS_VERSION
        bundle["block_roles"] = validate_block_roles(block_roles, public_parts)
    if graphic_semantics_version is not None:
        bundle["graphic_semantics_version"] = graphic_semantics_version
    bundle["bundle_hash"] = compute_bundle_hash(bundle)
    return bundle


def build_figure_assets(
    db,
    job,
    *,
    question_key: str,
    parts: list[dict],
    requests: list[dict],
    pdf_bytes: bytes,
    crop_dpi: int,
) -> tuple[list[dict], list[dict]]:
    """优先核验本任务的 MinerU 图；否则从当前片段 PNG 的确认范围裁 question_figure。"""

    key = _question_key(question_key)
    normalized = _parts(key, parts)
    public_parts = [_public_part(part) for part in normalized]
    if not isinstance(requests, list):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图请求无效")
    if not isinstance(pdf_bytes, bytes) or sha256_hex(pdf_bytes) != current_source_sha256(db, job):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "标准 PDF 与确认材料不一致")
    _dpi(crop_dpi)
    by_id = {part["part_id"]: part for part in public_parts}
    part_shas = {part["image_sha256"] for part in public_parts}
    assets: list[dict] = []
    problems: list[dict] = []
    seen: set[str] = set()
    for request in requests:
        if not isinstance(request, dict):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图请求无效")
        part = by_id.get(request.get("source_part_id"))
        if part is None:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图不属于已确认片段")
        located = _locate_figure(part, request)
        if located is None:
            problems.append({"code": "figure_asset_missing", "source_part_id": part["part_id"]})
            continue
        page_no, rect = located
        kind = request.get("kind") or ("table" if part["role"] == "table" else "figure")
        if kind not in _FIGURE_KINDS:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图类型无效")
        figure_id = request.get("figure_id") or _new_figure_id(key, part["part_id"], page_no, rect, kind)
        if not isinstance(figure_id, str) or _FIGURE_ID.fullmatch(figure_id) is None or figure_id in seen:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图编号无效")
        seen.add(figure_id)
        block_ids = _block_ids(request.get("block_ids"))
        reused = _reuse_mineru(db, job, request, part, part_shas)
        if reused is not None:
            artifact, digest = reused
            asset_kind = "mineru_image"
        else:
            _artifact, _file_rec, source_png = read_verified_artifact(
                db,
                job,
                part["image_artifact_id"],
                expected_types={"question_crop_preview"},
                expected_file_types={"question_crop_preview"},
                max_bytes=MAX_ASSET_BYTES,
                expected_sha=part["image_sha256"],
                mime_types={PNG_MIME},
                magic=(_PNG_MAGIC,),
            )
            ensure_image_pixel_budget(source_png)
            try:
                png = crop_confirmed_part_png(source_png, part["rect"], rect)
            except ValueError as exc:
                raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图裁剪失败") from exc
            digest = sha256_hex(png)
            if _impersonates_question(digest, part, part_shas):
                problems.append({"code": "figure_asset_missing", "source_part_id": part["part_id"]})
                continue
            artifact = persist_bytes(
                db,
                job,
                png,
                suffix=".png",
                filename=f"{figure_id}.png",
                mime=PNG_MIME,
                file_type=FIGURE_ARTIFACT_TYPE,
                artifact_type=FIGURE_ARTIFACT_TYPE,
                version=digest,
                metadata={
                    "question_key": key,
                    "figure_id": figure_id,
                    "source_part_id": part["part_id"],
                    "page_no": page_no,
                    "rect": rect,
                    "kind": kind,
                    "source_sha256": part["image_sha256"],
                    "derived_from": "confirmed_part_png",
                },
                max_bytes=MAX_ASSET_BYTES,
            )
            asset_kind = "question_figure"
        assets.append(
            {
                "figure_id": figure_id,
                "source_part_id": part["part_id"],
                "page_no": page_no,
                "rect": rect,
                "artifact_id": str(artifact.id),
                "sha256": digest,
                "path": figure_resource_path(job.id, key, figure_id),
                "kind": kind,
                "asset_kind": asset_kind,
                "block_ids": block_ids,
            }
        )
    return assets, _problems(problems, set(by_id))


def confirm_question_source_bundles(
    db,
    job,
    drafts: list[dict],
    *,
    confirmed_by: str,
    confirmed_at: str,
    pdf_bytes: bytes | None = None,
    figure_requests: dict[str, list[dict]] | None = None,
) -> dict:
    """写入不可变材料包和当前指针。不修改任务状态，也不提交事务。"""

    _reject_unreadable(job)
    actor = _actor(confirmed_by)
    stamp = _timestamp(confirmed_at)
    regions = _regions(job)
    revision = _revision_value(regions.get("revision"))
    if not isinstance(drafts, list) or not drafts or len(drafts) > MAX_QUESTIONS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "确认题目数量超出上限")
    if figure_requests is not None and not isinstance(figure_requests, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图请求无效")
    source_sha = current_source_sha256(db, job)
    mineru_hash = current_mineru_artifact_hash(db, job)
    source_pdf = _pdf_for_figures(db, job, pdf_bytes, source_sha) if figure_requests is not None else None
    questions: dict[str, dict] = {}
    seen: set[str] = set()
    seen_orders: set[int] = set()
    for draft in drafts:
        if not isinstance(draft, dict):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "确认材料无效")
        if draft.get("region_revision") != revision:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪确认已过期")
        if draft.get("source_sha256") != source_sha or draft.get("mineru_artifact_hash") != mineru_hash:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "源材料与当前任务不一致")
        key = _question_key(draft.get("question_key"))
        if key in seen:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "确认题目重复")
        seen.add(key)
        order = _source_order(draft.get("source_order"))
        if order in seen_orders:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "题目顺序重复")
        seen_orders.add(order)
        figures = draft.get("figure_assets") or []
        problems = draft.get("problems") or []
        if figure_requests is not None and key in figure_requests:
            figures, problems = build_figure_assets(
                db,
                job,
                question_key=key,
                parts=draft.get("parts") or [],
                requests=figure_requests[key],
                pdf_bytes=source_pdf,
                crop_dpi=draft.get("crop_dpi"),
            )
        _validate_graphic_semantics(draft)
        bundle = build_draft_bundle(
            question_key=key,
            question_no=draft.get("question_no"),
            region_revision=revision,
            source_sha256=source_sha,
            mineru_artifact_hash=mineru_hash,
            parts=draft.get("parts") or [],
            crop_pdf_artifact_id=draft.get("crop_pdf_artifact_id"),
            crop_pdf_sha256=draft.get("crop_pdf_sha256"),
            crop_profile=draft.get("crop_profile"),
            crop_dpi=draft.get("crop_dpi"),
            source_order=order,
            render_parameters=draft.get("render_parameters"),
            shared_material_refs=draft.get("shared_material_refs"),
            figure_assets=figures,
            problems=problems,
            answer_state=draft.get("answer_state"),
            solution_state=draft.get("solution_state"),
            answer_in_source=draft.get("answer_in_source"),
            solution_in_source=draft.get("solution_in_source"),
            block_roles=draft.get("block_roles"),
            graphic_semantics_version=draft.get("graphic_semantics_version"),
        )
        if figure_requests is None or key not in figure_requests:
            claimed = draft.get("bundle_hash")
            if claimed is not None and claimed != bundle["bundle_hash"]:
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料摘要与确认版本不一致")
        _pdf, pngs = _read_material_bytes(db, job, bundle)
        _bind_confirmed_figures(db, job, bundle, pngs)
        sealed = {**bundle, "confirmed_by": actor, "confirmed_at": stamp}
        if compute_bundle_hash(sealed) != bundle["bundle_hash"]:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "确认材料已损坏")
        payload = canonical_json(sealed)
        version = sha256_hex(payload)
        artifact = persist_bytes(
            db,
            job,
            payload,
            suffix=".json",
            filename="question-source-bundle.json",
            mime=JSON_MIME,
            file_type=BUNDLE_ARTIFACT_TYPE,
            artifact_type=BUNDLE_ARTIFACT_TYPE,
            version=version,
            metadata={
                "confirmed_by": actor,
                "confirmed_at": stamp,
                "question_key": key,
                "source_order": order,
                "bundle_hash": bundle["bundle_hash"],
                "region_revision": revision,
            },
            max_bytes=MAX_BUNDLE_BYTES,
        )
        questions[key] = {
            "question_key": key,
            "source_order": order,
            "bundle_hash": bundle["bundle_hash"],
            "artifact_id": str(artifact.id),
            "artifact_version": artifact.artifact_version,
            "region_revision": revision,
            "confirmed_by": actor,
            "confirmed_at": stamp,
        }
    state = {
        "schema_version": SCHEMA_VERSION,
        "active": True,
        "confirmed_revision": revision,
        "questions": questions,
    }
    _assign_regions(job, regions, bundles=state, confirmed_revision=revision)
    db.flush()
    return state


def _bind_confirmed_figures(db, job, bundle: dict, pngs: list[bytes]) -> None:
    # 配图内容参与 bundle_hash；待摘要确定后再绑定来源，不改写按图片摘要复用的历史产物。
    sources = {part["part_id"]: (part, png) for part, png in zip(bundle["parts"], pngs)}
    for figure in bundle["figure_assets"]:
        if figure["asset_kind"] != FIGURE_ARTIFACT_TYPE:
            continue
        part, png = sources[figure["source_part_id"]]
        try:
            cropped = crop_confirmed_part_png(png, part["rect"], figure["rect"])
        except ValueError as exc:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "配图与确认片段不一致") from exc
        if sha256_hex(cropped) != figure["sha256"]:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "配图与确认片段不一致")
        source = db.get(ProcessingArtifact, uuid.UUID(figure["artifact_id"]))
        metadata = {
            "question_key": bundle["question_key"],
            "figure_id": figure["figure_id"],
            "source_part_id": part["part_id"],
            "page_no": part["page_no"],
            "rect": figure["rect"],
            "kind": figure["kind"],
            "source_sha256": part["image_sha256"],
            "bundle_hash": bundle["bundle_hash"],
            "derived_from": "confirmed_part_png",
        }
        artifact = get_or_create_artifact(
            db, job.id, FIGURE_ARTIFACT_TYPE, sha256_hex(canonical_json(metadata)),
            file_id=source.file_id, stage=source.stage, checksum=figure["sha256"],
            artifact_metadata=metadata,
        )
        figure["artifact_id"] = str(artifact.id)


def reopen_question_source_bundles(db, job) -> dict:
    """撤销当前确认指针。不删除、不覆盖已经写入的材料包。"""

    regions = _regions(job)
    current = regions.get("bundles") if isinstance(regions.get("bundles"), dict) else {}
    state = {
        "schema_version": SCHEMA_VERSION,
        "active": False,
        "confirmed_revision": None,
        "questions": dict(current.get("questions") or {}),
    }
    _assign_regions(job, regions, bundles=state, confirmed_revision=None)
    db.flush()
    return state


def _load_confirmed_document(db, job, question_key: str, expected_hash: str | None, *, context: SourceMaterialReadContext | None = None) -> dict:
    if not isinstance(question_key, str):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "题目确认材料不存在")
    _reject_unreadable(job)
    state = _active_bundles(_regions(job))
    entry = _entry(state, question_key)
    prefetch_artifacts(db, [entry.get("artifact_id"), *current_dependency_ids(job)], context=context)
    document_key = None
    if context is not None:
        try:
            metadata = context.metadata.get(uuid.UUID(str(entry.get("artifact_id"))))
        except (TypeError, ValueError, AttributeError):
            metadata = None  # 交给下面的受控读取保持原错误语义。
        document_key = (str(job.id), question_key, sha256_hex(canonical_json({
            "confirmation": _confirmation_evidence(job, question_key),
            "metadata": artifact_evidence(*metadata) if metadata is not None else None,
        })))
        if document_key in context.confirmed_documents:
            saved_bundle, document_evidence = context.confirmed_documents[document_key]
            bundle = deepcopy(saved_bundle)
            if expected_hash is not None and bundle.get("bundle_hash") != expected_hash:
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪确认已过期")
            _require_current_digests(db, job, bundle, context=context)
            context.documents[(str(job.id), question_key)] = document_evidence
            return bundle
    artifact, _file_rec, content = read_verified_artifact(
        db,
        job,
        entry.get("artifact_id"),
        expected_types={BUNDLE_ARTIFACT_TYPE},
        expected_file_types={BUNDLE_ARTIFACT_TYPE},
        max_bytes=MAX_BUNDLE_BYTES,
        context=context,
        expected_sha=entry.get("artifact_version") if isinstance(entry.get("artifact_version"), str) else None,
        mime_types={JSON_MIME},
    )
    if artifact.artifact_version != entry.get("artifact_version") or sha256_hex(content) != artifact.artifact_version:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "确认材料已损坏")
    try:
        bundle = json.loads(content)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "确认材料已损坏") from exc
    if not isinstance(bundle, dict):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "确认材料已损坏")
    digest = _require_hash(bundle)
    if digest != entry.get("bundle_hash"):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "确认材料已损坏")
    if expected_hash is not None and expected_hash != digest:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料摘要与确认版本不一致")
    if bundle.get("question_key") != question_key or bundle.get("region_revision") != state["confirmed_revision"]:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪确认已过期")
    if bundle.get("confirmed_by") != entry.get("confirmed_by") or bundle.get("confirmed_at") != entry.get("confirmed_at"):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "确认材料已损坏")
    _require_current_digests(db, job, bundle, context=context)
    if context is not None:
        document_evidence = {
            "json_sha": sha256_hex(content), "metadata": artifact_evidence(artifact, _file_rec),
        }
        context.documents[(str(job.id), question_key)] = document_evidence
        context.confirmed_documents[document_key] = (deepcopy(bundle), document_evidence)
        context.discard_artifact_bytes(artifact.id)
    return bundle


def _confirmation_evidence(job, question_key: str) -> dict:
    regions = _regions(job)
    state = regions.get("bundles") or {}
    return {
        "revision": regions.get("revision"),
        "confirmed_revision": regions.get("confirmed_revision"),
        "pointer": {key: value for key, value in state.items() if key != "questions"},
        "entry": (state.get("questions") or {}).get(question_key),
    }


def _material_evidence(job, bundle: dict, context: SourceMaterialReadContext, ids: list) -> dict:
    from app.services.imports.layout_graphic_semantics import GRAPHIC_SEMANTICS_VERSION

    assets = []
    for item in ids:
        try:
            metadata = context.metadata.get(uuid.UUID(str(item)), (None, None))
        except (TypeError, ValueError, AttributeError):
            metadata = (None, None)  # 无效 ID 仍由受控读取产生原有业务错误。
        assets.append(artifact_evidence(*metadata))
    return {
        "kind": "confirmed-material", "job_id": str(job.id),
        "schema": {"bundle": SCHEMA_VERSION, "block_roles": BLOCK_FIELDS_VERSION,
                   "graphic_semantics": GRAPHIC_SEMANTICS_VERSION},
        "limits": {"pixels": MAX_PIXELS, "asset_bytes": MAX_ASSET_BYTES,
                   "question_image_bytes": MAX_QUESTION_IMAGE_BYTES},
        # 完整输入而不是 bundle_hash：产物 ID、PDF 容器、确认人和所有有序记录都参与。
        "bundle": bundle,
        "document": context.documents.get((str(job.id), bundle["question_key"])),
        "confirmation": _confirmation_evidence(job, bundle["question_key"]),
        "dependencies": context.digest_evidence.get(str(job.id)),
        "caller_identity": context.identity_evidence,
        "assets": assets,
    }


def _read_material_bytes(db, job, bundle: dict, *, context: SourceMaterialReadContext | None = None) -> tuple[bytes, list[bytes]]:
    ids = [part["image_artifact_id"] for part in bundle["parts"]]
    ids += [bundle["crop_pdf_artifact_id"], *[figure["artifact_id"] for figure in bundle["figure_assets"]]]
    prefetch_artifacts(db, ids, context=context)
    evidence = _material_evidence(job, bundle, context, ids) if context is not None else None
    material_key = sha256_hex(canonical_json(evidence)) if evidence is not None else None
    if context is not None and material_key in context.materials:
        pdf, pngs = context.materials[material_key]
        return pdf, list(pngs)
    pngs: list[bytes] = []
    total_image_bytes = 0
    for part in bundle["parts"]:
        _artifact, _file_rec, content = read_verified_artifact(
            db,
            job,
            part["image_artifact_id"],
            context=context,
            expected_types={"question_crop_preview"},
            expected_file_types={"question_crop_preview"},
            max_bytes=MAX_ASSET_BYTES,
            expected_sha=part["image_sha256"],
            mime_types={PNG_MIME},
            magic=(_PNG_MAGIC,),
        )
        total_image_bytes += len(content)
        if total_image_bytes > MAX_QUESTION_IMAGE_BYTES:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                f"题目裁剪图片累计超过 {MAX_QUESTION_IMAGE_BYTES / MIB:g} MiB，请缩小框选范围或压缩源文件",
            )
        pngs.append(content)
    if bundle.get("image_artifact_ids") != [part["image_artifact_id"] for part in bundle["parts"]]:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "确认材料已损坏")
    _artifact, _file_rec, pdf = read_verified_artifact(
        db,
        job,
        bundle["crop_pdf_artifact_id"],
        context=context,
        expected_types={"question_crop_pdf"},
        expected_file_types={"question_crop_pdf"},
        max_bytes=MAX_ASSET_BYTES,
        expected_sha=bundle["crop_pdf_sha256"],
        mime_types={PDF_MIME},
        magic=(_PDF_MAGIC,),
    )
    # 获取所有真实依赖后，才允许复用纯计算；结构/归属/sha 每请求执行。
    figures = _verify_figures(db, job, bundle, context=context, check_pixels=False)
    def verify():
        assert_pdf_matches_pngs(pdf, pngs)
        for content in figures:
            ensure_image_pixel_budget(content)
    if context is None:
        verify()
    else:
        from app.services.imports.source_material_verification_cache import cached_verification
        cached_verification(evidence, verify, enabled=context.cache_enabled)
        # bytes 不可变，外部调用方拿到的 images 列表不能反写已验证事实。
        context.materials[material_key] = (pdf, tuple(pngs))
    return pdf, pngs


def _verify_figures(db, job, bundle: dict, *, context: SourceMaterialReadContext | None = None, check_pixels: bool = True) -> list[bytes]:
    contents = []
    parts = {part["part_id"]: part for part in bundle["parts"]}
    part_shas = {part["image_sha256"] for part in bundle["parts"]}
    for figure in bundle["figure_assets"]:
        if figure["path"] != figure_resource_path(job.id, bundle["question_key"], figure["figure_id"]):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "配图路径无效")
        part = parts[figure["source_part_id"]]
        if figure["asset_kind"] == "mineru_image" and _impersonates_question(figure["sha256"], part, part_shas):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图不能使用整题裁图")
        if figure["asset_kind"] == "question_figure":
            expected_types = {FIGURE_ARTIFACT_TYPE}
            mimes = {PNG_MIME}
            magic = (_PNG_MAGIC,)
        else:
            expected_types = {"mineru_image"}
            mimes = set(_IMAGE_MIMES)
            magic = ()
        _artifact, file_rec, content = read_verified_artifact(
            db,
            job,
            figure["artifact_id"],
            context=context,
            expected_types=expected_types,
            expected_file_types=expected_types,
            max_bytes=MAX_ASSET_BYTES,
            expected_sha=figure["sha256"],
            mime_types=mimes,
            magic=magic,
        )
        if figure["asset_kind"] == "mineru_image" and not _image_magic_ok(file_rec.mime_type, content):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "材料产物校验失败")

        if check_pixels:
            ensure_image_pixel_budget(content)
        contents.append(content)
    return contents

def _require_hash(bundle: dict) -> str:
    try:
        digest = compute_bundle_hash(bundle)
    except BusinessError as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "确认材料已损坏") from exc
    if digest != bundle.get("bundle_hash"):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "确认材料已损坏")
    return digest


def _require_current_digests(db, job, bundle: dict, *, context: SourceMaterialReadContext | None = None) -> None:
    if bundle.get("source_sha256") != current_source_sha256(db, job, context=context):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "标准 PDF 与确认材料不一致")
    if bundle.get("mineru_artifact_hash") != current_mineru_artifact_hash(db, job, context=context):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "解析产物与确认材料不一致")


def _hash_payload(bundle: dict) -> dict:
    if not isinstance(bundle, dict) or bundle.get("schema_version") != SCHEMA_VERSION:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料包版本不受支持")
    parts = [_part_material(part) for part in bundle.get("parts") or []]
    if not parts:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "题目没有可确认片段")
    payload = {
        "answer_state": _consistent_state(parts, "answer", bundle.get("answer_state")),
        "crop_dpi": _dpi(bundle.get("crop_dpi")),
        "crop_profile": _profile(bundle.get("crop_profile")),
        "figure_assets": [_figure_material(item, parts) for item in bundle.get("figure_assets") or []],
        "mineru_artifact_hash": _digest(bundle.get("mineru_artifact_hash"), "解析摘要无效"),
        "parts": parts,
        "problems": _problems(bundle.get("problems") or [], {part["part_id"] for part in parts}),
        "question_key": _question_key(bundle.get("question_key")),
        "question_no": _question_no(bundle.get("question_no")),
        "render_parameters": _render_parameters(bundle.get("render_parameters")),
        "schema_version": SCHEMA_VERSION,
        "shared_material_refs": _shared_material(bundle.get("shared_material_refs") or [], parts, bundle.get("question_key")),
        "solution_state": _consistent_state(parts, "solution", bundle.get("solution_state")),
        "source_sha256": _digest(bundle.get("source_sha256"), "标准 PDF 摘要无效"),
    }
    if "block_roles" in bundle or "block_role_version" in bundle:
        from app.services.imports.mineru_reuse_labels import validate_block_roles
        if bundle.get("block_role_version") != BLOCK_FIELDS_VERSION:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料块角色版本不受支持")
        payload["block_role_version"] = BLOCK_FIELDS_VERSION
        payload["block_roles"] = validate_block_roles(bundle.get("block_roles"), parts)
    _validate_graphic_semantics(bundle)
    if "graphic_semantics_version" in bundle:
        payload["graphic_semantics_version"] = bundle["graphic_semantics_version"]
    return payload


def _validate_graphic_semantics(bundle: dict) -> None:
    """显式版本是 fail-closed 边界；旧包不补键，旧 hash 原样保留。"""
    from app.services.imports.layout_graphic_semantics import GRAPHIC_KEYS, GRAPHIC_SEMANTICS_VERSION

    rows = bundle.get("block_roles")
    has_fields = isinstance(rows, list) and any(
        isinstance(row, dict) and GRAPHIC_KEYS & row.keys() for row in rows
    )
    if "graphic_semantics_version" not in bundle:
        if has_fields:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "图片绑定缺少语义版本")
        return
    if (
        bundle["graphic_semantics_version"] != GRAPHIC_SEMANTICS_VERSION
        or bundle.get("block_role_version") != BLOCK_FIELDS_VERSION
        or not isinstance(rows, list)
    ):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料图片语义版本不受支持")
    if any(not isinstance(row, dict) or row.get("role") in {"figure", "table"} and "graphic_field" not in row for row in rows):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料图片绑定版本混合或缺失")


def _parts(question_key: str, raw: object) -> list[dict]:
    if not isinstance(raw, list) or not raw:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "题目没有可确认片段")
    parts = []
    seen: set[str] = set()
    for ordinal, item in enumerate(raw):
        if not isinstance(item, dict):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "题目片段无效")
        page_no = item.get("page_no")
        if not isinstance(page_no, int) or isinstance(page_no, bool) or not 1 <= page_no <= MAX_PDF_PAGES:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪页码无效")
        rect = _rect(item.get("rect"))
        role = item.get("role") or "question"
        if role not in _ROLES:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料角色无效")
        source = _source(item)
        block_ids = _block_ids(item.get("block_ids"))
        part_id = item.get("part_id")
        if part_id is None:
            part_id = "p" + sha256_hex(canonical_json({
                "block_ids": block_ids,
                "ordinal": ordinal,
                "page_no": page_no,
                "question_key": question_key,
                "rect": rect,
                "role": role,
                "source": source,
            }))[:16]
        elif not isinstance(part_id, str) or _PART_ID.fullmatch(part_id) is None:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "片段编号无效")
        if part_id in seen:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "片段编号重复")
        seen.add(part_id)
        parts.append({
            "part_id": part_id,
            "page_no": page_no,
            "rect": rect,
            "role": role,
            "block_ids": block_ids,
            "source": source,
            "image_artifact_id": _uuid_text(item.get("image_artifact_id"), "裁剪图片不存在"),
            "image_sha256": _digest(item.get("image_sha256"), "裁剪图片摘要无效"),
            "material_key": item.get("material_key"),
        })
    return parts


def _public_part(part: dict) -> dict:
    return {key: part[key] for key in (
        "part_id", "page_no", "rect", "role", "block_ids", "source", "image_artifact_id", "image_sha256"
    )}


def _part_material(part: object) -> dict:
    if not isinstance(part, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "题目片段无效")
    normalized = _parts(part.get("question_key") or "q", [part])[0]
    # 上面的 question_key 只在缺少 part_id 时参与生成；已有编号必须原样保留。
    if normalized["part_id"] != part.get("part_id"):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "片段编号无效")
    return {key: normalized[key] for key in (
        "part_id", "page_no", "rect", "role", "block_ids", "source", "image_sha256"
    )}


def _shared_refs(raw: object, parts: list[dict], question_key: str) -> list[dict]:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "共享材料无效")
    by_id = {part["part_id"]: part for part in parts}
    refs = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "共享材料无效")
        material_key = item.get("material_key")
        if not isinstance(material_key, str) or _MATERIAL_KEY.fullmatch(material_key) is None or material_key in seen:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "共享材料无效")
        seen.add(material_key)
        part_ids = item.get("part_ids")
        if part_ids is None:
            part_ids = [part["part_id"] for part in parts if part.get("material_key") == material_key]
        if not isinstance(part_ids, list) or not part_ids or any(part_id not in by_id for part_id in part_ids):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "共享材料无效")
        question_keys = item.get("question_keys") or [question_key]
        if not isinstance(question_keys, list) or question_key not in question_keys:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "共享材料无效")
        normalized_keys = sorted({_question_key(key) for key in question_keys})
        content_sha = _content_sha(by_id, part_ids)
        supplied = item.get("content_sha256")
        if supplied is not None and supplied != content_sha:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "共享材料摘要不一致")
        refs.append({
            "material_key": material_key,
            "part_ids": list(part_ids),
            "question_keys": normalized_keys,
            "content_sha256": content_sha,
        })
    return refs


def _shared_material(raw: object, parts: list[dict], question_key: object) -> list[dict]:
    if not isinstance(question_key, str):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "题目编号无效")
    synthetic = [{**part, "question_key": question_key} for part in parts]
    # parts 已经是公开片段，没有 material_key；引用必须自带 part_ids。
    return _shared_refs(raw, synthetic, question_key)


def _content_sha(by_id: dict[str, dict], part_ids: list[str]) -> str:
    body = [
        {
            "block_ids": by_id[part_id]["block_ids"],
            "image_sha256": by_id[part_id]["image_sha256"],
            "page_no": by_id[part_id]["page_no"],
            "part_id": by_id[part_id]["part_id"],
            "rect": by_id[part_id]["rect"],
            "role": by_id[part_id]["role"],
            "source": by_id[part_id]["source"],
        }
        for part_id in part_ids
    ]
    return sha256_hex(canonical_json(body))


def _figure_assets(raw: object, parts: list[dict]) -> list[dict]:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图清单无效")
    by_id = {part["part_id"]: part for part in parts}
    part_shas = {part["image_sha256"] for part in parts}
    figures = []
    seen: set[str] = set()
    for item in raw:
        figure = _figure_record(item, by_id, part_shas)
        if figure["figure_id"] in seen:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图编号重复")
        seen.add(figure["figure_id"])
        figures.append(figure)
    return figures


def _figure_record(item: object, by_id: dict[str, dict], part_shas: set[str]) -> dict:
    if not isinstance(item, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图无效")
    figure_id = item.get("figure_id")
    if not isinstance(figure_id, str) or _FIGURE_ID.fullmatch(figure_id) is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图编号无效")
    part = by_id.get(item.get("source_part_id"))
    if part is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图不属于已确认片段")
    page_no = item.get("page_no")
    rect = _rect(item.get("rect"))
    if page_no != part["page_no"] or not _contains(part["rect"], rect):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图超出已确认片段")
    asset_kind = item.get("asset_kind")
    if asset_kind not in _ASSET_KINDS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图类型无效")
    digest = _digest(item.get("sha256"), "配图摘要无效")
    if asset_kind == "mineru_image" and _impersonates_question(digest, part, part_shas):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图不能使用整题裁图")
    kind = item.get("kind") or "figure"
    if kind not in _FIGURE_KINDS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图类型无效")
    path = item.get("path")
    if not isinstance(path, str) or not path.startswith("/api/v1/imports/") or ".." in path or "\\" in path:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配图路径无效")
    return {
        "figure_id": figure_id,
        "source_part_id": part["part_id"],
        "page_no": page_no,
        "rect": rect,
        "artifact_id": _uuid_text(item.get("artifact_id"), "配图不存在"),
        "sha256": digest,
        "path": path,
        "kind": kind,
        "asset_kind": asset_kind,
        "block_ids": _block_ids(item.get("block_ids")),
    }


def _figure_material(item: object, parts: list[dict]) -> dict:
    by_id = {part["part_id"]: part for part in parts}
    figure = _figure_record(item, by_id, {part["image_sha256"] for part in parts})
    return {key: figure[key] for key in (
        "figure_id", "source_part_id", "page_no", "rect", "sha256", "kind", "asset_kind", "block_ids"
    )}


def _problems(raw: object, part_ids: set[str]) -> list[dict]:
    if raw is None:
        raw = []
    if not isinstance(raw, list):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料问题无效")
    problems = []
    seen: set[tuple] = set()
    for item in raw:
        if not isinstance(item, dict) or item.get("code") != "figure_asset_missing":
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料问题无效")
        source_part_id = item.get("source_part_id")
        if source_part_id is not None and source_part_id not in part_ids:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料问题无效")
        identity = ("figure_asset_missing", source_part_id)
        if identity in seen:
            continue
        seen.add(identity)
        problems.append({"code": "figure_asset_missing", "source_part_id": source_part_id})
    return problems


def _state(parts: list[dict], role: str, explicit: object, source_present: object) -> str:
    if source_present is not None and not isinstance(source_present, bool):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "答案状态无效")
    has = any(part["role"] == role for part in parts)
    if explicit is None:
        if has:
            return "selected"
        if source_present is False:
            return "source_absent"
        if source_present is True:
            return "not_selected"
        return "unknown"
    return _consistent_state(parts, role, explicit)


def _consistent_state(parts: list[dict], role: str, state: object) -> str:
    if state not in _STATES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "答案状态无效")
    has = any(part["role"] == role for part in parts)
    if has != (state == "selected"):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "答案状态与片段不一致")
    return str(state)


def _locate_figure(part: dict, request: dict) -> tuple[int, list[float]] | None:
    page_no = request.get("page_no", part["page_no"])
    if not isinstance(page_no, int) or isinstance(page_no, bool) or page_no != part["page_no"]:
        return None
    if request.get("rect") is None:
        if part["role"] in {"figure", "table"}:
            return part["page_no"], list(part["rect"])
        return None
    try:
        rect = _rect(request.get("rect"))
    except BusinessError:
        return None
    if not _contains(part["rect"], rect):
        return None
    return page_no, rect


def _reuse_mineru(db, job, request: dict, part: dict, part_shas: set[str]):
    artifact_id = request.get("mineru_artifact_id")
    if not artifact_id:
        return None
    try:
        artifact, file_rec, content = read_verified_artifact(
            db,
            job,
            artifact_id,
            expected_types={"mineru_image"},
            expected_file_types={"mineru_image"},
            max_bytes=MAX_ASSET_BYTES,
            mime_types=set(_IMAGE_MIMES),
        )
    except BusinessError:
        return None
    if not _image_magic_ok(file_rec.mime_type, content):
        return None
    digest = sha256_hex(content)
    ensure_image_pixel_budget(content)
    if _impersonates_question(digest, part, part_shas):
        return None
    return artifact, digest


def _impersonates_question(digest: str, part: dict, part_shas: set[str]) -> bool:
    return digest in part_shas and part["role"] not in {"figure", "table"}


def _new_figure_id(question_key: str, source_part_id: str, page_no: int, rect: list[float], kind: str) -> str:
    return "f" + sha256_hex(canonical_json({
        "kind": kind,
        "page_no": page_no,
        "question_key": question_key,
        "rect": rect,
        "source_part_id": source_part_id,
    }))[:16]


def _pdf_for_figures(db, job, pdf_bytes: bytes | None, source_sha: str) -> bytes:
    if pdf_bytes is None:
        outputs = (job.stage_outputs or {}).get("preparing_pdf") or {}
        _artifact, _file_rec, pdf_bytes = read_verified_artifact(
            db,
            job,
            outputs.get("artifact_id"),
            expected_types={"standard_pdf"},
            expected_file_types={"standard_pdf"},
            max_bytes=source_byte_limit(),
            mime_types={PDF_MIME},
            magic=(_PDF_MAGIC,),
        )
    if sha256_hex(pdf_bytes) != source_sha:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "标准 PDF 与确认材料不一致")
    return pdf_bytes


def _active_bundles(regions: dict) -> dict:
    bundles = regions.get("bundles")
    confirmed = bundles.get("confirmed_revision") if isinstance(bundles, dict) else None
    if (
        not isinstance(bundles, dict)
        or bundles.get("active") is not True
        or confirmed is None
        or regions.get("confirmed_revision") is None
        or not isinstance(bundles.get("questions"), dict)
    ):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪确认已重新打开")
    if confirmed != regions.get("confirmed_revision") or confirmed != _revision_value(regions.get("revision")):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪确认已过期")
    if bundles.get("schema_version") != SCHEMA_VERSION:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "裁剪确认已过期")
    return bundles


def _entry(bundles: dict, question_key: str) -> dict:
    entry = bundles["questions"].get(question_key)
    if not isinstance(entry, dict):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "题目确认材料不存在")
    return entry


def _regions(job) -> dict:
    regions = (getattr(job, "stage_outputs", None) or {}).get("regions")
    if not isinstance(regions, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "任务还没有裁剪清单")
    return regions


def _assign_regions(job, regions: dict, **changes) -> None:
    updated = dict(regions)
    updated.update(changes)
    outputs = dict(job.stage_outputs or {})
    outputs["regions"] = updated
    job.stage_outputs = outputs


def _reject_unreadable(job) -> None:
    status = _status_value(job)
    if status == ImportJobStatus.cancelled.value:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "导入任务已取消")
    if status not in _READABLE_STATUSES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "导入任务不能读取确认材料")


def _status_value(job) -> str:
    status = getattr(job, "status", None)
    if status is None:
        return ""
    return status.value if hasattr(status, "value") else str(status)


def _source(item: dict) -> str:
    source = item.get("source")
    if source is None:
        if item.get("manual") is True:
            source = "manual"
        elif item.get("block_ids"):
            source = "block"
        else:
            source = "generated"
    if source not in _SOURCES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "材料来源无效")
    return source


def _block_ids(raw: object) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 40:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "内容块编号无效")
    values = []
    for item in raw:
        if not isinstance(item, str) or _BLOCK_ID.fullmatch(item) is None:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "内容块编号无效")
        values.append(item)
    return sorted(set(values))


def _rect(value: object) -> list[float]:
    if not isinstance(value, list) or len(value) != 4:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪坐标无效")
    numbers = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪坐标无效")
        number = float(item)
        if number < 0 or number > 1000:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪坐标无效")
        numbers.append(round(number, 2))
    x0, y0, x1, y1 = numbers
    if x1 <= x0 or y1 <= y0:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪坐标无效")
    return numbers


def _contains(outer: list[float], inner: list[float]) -> bool:
    return (
        inner[0] >= outer[0] - 0.02
        and inner[1] >= outer[1] - 0.02
        and inner[2] <= outer[2] + 0.02
        and inner[3] <= outer[3] + 0.02
    )


def _render_parameters(value: object) -> dict:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "渲染参数无效")
    merged = dict(_DEFAULT_RENDER)
    for key, item in value.items():
        if not isinstance(key, str) or not 1 <= len(key) <= 40 or not key.replace("_", "").isalnum():
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "渲染参数无效")
        if key in {"path", "storage_key", "artifact_id"}:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "渲染参数无效")
        merged[key] = _json_value(item, 0)
    return merged


def _json_value(value: object, depth: int):
    if depth > 3:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "渲染参数无效")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        if value != value or value in {float("inf"), float("-inf")}:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "渲染参数无效")
        return value
    if isinstance(value, str):
        if len(value) > 80:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "渲染参数无效")
        return value
    if isinstance(value, list):
        if len(value) > 8:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "渲染参数无效")
        return [_json_value(item, depth + 1) for item in value]
    if isinstance(value, dict):
        if len(value) > 8:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "渲染参数无效")
        return {str(key): _json_value(item, depth + 1) for key, item in value.items()}
    raise BusinessError(ErrorCode.VALIDATION_ERROR, "渲染参数无效")


def _question_key(value: object) -> str:
    if not isinstance(value, str) or _QUESTION_KEY.fullmatch(value) is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "题目编号无效")
    return value


def _question_no(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > 32:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "题号无效")
    return value


def _revision_value(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪修订无效")
    return value


def _profile(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 64:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪配置无效")
    return value


def _dpi(value: object) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 72 <= value <= 300:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪分辨率无效")
    return value


def _digest(value: object, message: str) -> str:
    if not isinstance(value, str) or _DIGEST.fullmatch(value) is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, message)
    return value


def _uuid_text(value: object, message: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError) as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, message) from exc


def _source_order(value: object) -> int:
    if type(value) is not int or not 1 <= value < 1_000_000_000:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "题目顺序无效")
    return value


def _actor(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 64:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "确认人无效")
    if any(character.isspace() or ord(character) < 32 or character in {"/", "\\"} for character in value):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "确认人无效")
    return value


def _timestamp(value: object) -> str:
    if not isinstance(value, str) or _TIMESTAMP.fullmatch(value) is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "确认时间无效")
    return value


def _public_binding(value: object):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "精识别绑定无效")
    public = {}
    for key in _BINDING_KEYS:
        if key not in value:
            continue
        if key == "request_parameters":
            public[key] = _public_parameters(value[key])
        else:
            public[key] = _fingerprint_value(value[key])
    return public


def _request_parameters(stage_inputs: dict, layout: dict) -> object:
    if "request_parameters" in stage_inputs:
        return stage_inputs.get("request_parameters")
    return layout.get("request_parameters", layout.get("extract_request", {}))


def _public_parameters(value: object) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 20:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "精识别请求参数无效")
    cleaned = {}
    for key, item in value.items():
        if not isinstance(key, str) or _secret_key(key) or key in _IGNORED_FINGERPRINT_KEYS:
            continue
        cleaned[key] = _fingerprint_value(item)
    return cleaned


def _text_version(stage_inputs: dict, layout: dict, key: str):
    value = stage_inputs.get(key)
    if value is None:
        value = layout.get(key)
    return _optional_text(value)


def _optional_text(value: object):
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > 80:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "精识别输入无效")
    return value


_FINGERPRINT_MAX_ITEMS = 20


def _fingerprint_value(value: object):
    """冻结输入里的可哈希值：标量与标量列表原样保留，其余类型拒绝。

    模型能力会以列表形式进入冻结请求参数（如 ``thinking_levels``）；这些值同样
    影响识别结果，必须参与指纹，不能因为不是标量就跳过。
    """

    if isinstance(value, list):
        if len(value) > _FINGERPRINT_MAX_ITEMS:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "精识别输入无效")
        return [_fingerprint_value(item) for item in value]
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        if value != value or value in {float("inf"), float("-inf")}:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "精识别输入无效")
        return value
    if isinstance(value, str) and len(value) <= 200:
        return value
    raise BusinessError(ErrorCode.VALIDATION_ERROR, "精识别输入无效")


def _secret_key(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in ("secret", "token", "password", "api_key", "authorization", "header"))


def _image_magic_ok(mime: str, content: bytes) -> bool:
    if mime == "image/png":
        return content.startswith(_PNG_MAGIC)
    if mime == "image/jpeg":
        return content.startswith(b"\xff\xd8\xff")
    if mime == "image/gif":
        return content.startswith((b"GIF87a", b"GIF89a"))
    if mime == "image/webp":
        return len(content) >= 12 and content.startswith(b"RIFF") and content[8:12] == b"WEBP"
    return False
