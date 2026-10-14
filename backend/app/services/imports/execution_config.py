"""完整执行配置冻结、白名单摘要与只读重处理预览。"""

from copy import deepcopy
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from app.models import ReviewPolicy
from app.services.imports.reuse_versions import block_fields_enabled
from app.services.questions.quality_router import ReviewPolicySnapshot
from app.services.settings.review_policy import DEFAULT_REVIEW_POLICY
from app.utils.errors import BusinessError, ErrorCode

CONFIG_KEYS = (
    "pipeline_version",
    "recognition_mode",
    "review_mode",
    "review_policy",
    "source_edition",
    "layout_binding",
    "extract_binding",
    "split_binding",
    "recognition_review",
    "render_limits",
    "layout_config",
    "mineru_config",
    "embedding_binding_snapshot",
    "review_policy_snapshot",
    "reuse_policy",
    "reuse_extraction_version",
    "extract_prompt_version",
    "execution_config_schema",
    "configuration_mode",
)
MODEL_KEYS = ("layout_binding", "extract_binding", "split_binding")


async def freeze_execution_config(db, selection):
    from app.services.imports.embedding_snapshot import (
        freeze_embedding_binding_snapshot,
    )
    from app.services.imports.mineru_snapshot import mineru_config_snapshot
    from app.services.imports.recognition import _freeze_binding, PIPELINE_LEGACY

    result = deepcopy(selection)
    policy = await db.scalar(
        select(ReviewPolicy).where(ReviewPolicy.is_current.is_(True))
    )
    if policy is None:
        # No write-on-read; these are documented application defaults, explicitly version 0.
        review = {"version": 0, **DEFAULT_REVIEW_POLICY.model_dump(mode="json")}
    else:
        review = ReviewPolicySnapshot.from_policy(policy).to_state()
    result["review_policy_snapshot"] = review
    result["embedding_binding_snapshot"] = await freeze_embedding_binding_snapshot(db)
    result.setdefault("mineru_config", mineru_config_snapshot())
    if result.get("pipeline_version") == PIPELINE_LEGACY:
        result["split_binding"] = await _freeze_binding(
            db, "question_split", images=False
        )
    result.update(
        execution_config_schema="execution-config-v1", configuration_mode="current"
    )
    return result


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _mineru_layout_record_complete(layout) -> bool:
    """MinerU 布局快照的字段是否齐全（含历史协议快照）；不代表仍可执行。"""

    from app.services.imports.layout_config import mineru_layout_config

    template = mineru_layout_config()
    budgets = layout.get("budgets") if isinstance(layout, dict) else None
    required = set(template) - {"label_schema_version", "budgets"}
    return isinstance(budgets, dict) and required <= set(layout) and set(template["budgets"]) <= set(budgets)


def _locating_retired_reason(inputs):
    from app.services.imports.recognition import locating_execution_error

    return locating_execution_error(inputs)


def snapshot_bindings(inputs):
    assembled = block_fields_enabled(inputs)
    for key in (("layout_binding",) if assembled else MODEL_KEYS):
        if isinstance(inputs.get(key), dict):
            yield key, inputs[key]
    if assembled:
        return
    review = _mapping(inputs.get("recognition_review"))
    for purpose, binding in _mapping(review.get("bindings")).items():
        if isinstance(binding, dict):
            yield f"recognition_review.{purpose}", binding


def incomplete_reason(inputs):
    if (
        not isinstance(inputs, dict)
        or inputs.get("execution_config_schema") != "execution-config-v1"
    ):
        return "历史记录缺少完整执行配置，无法可靠继承；请选择 current（当前配置）创建新任务"
    try:
        assembled = block_fields_enabled(inputs)
    except BusinessError as exc:
        return exc.message
    required = ["review_policy_snapshot", "embedding_binding_snapshot", "mineru_config"]
    pipeline = inputs.get("pipeline_version")
    if pipeline == "legacy_markdown":
        required.append("split_binding")
    elif pipeline in {"region-v1", "mineru-region-v1"}:
        required.extend(["layout_binding", "layout_config"])
        if not assembled:
            required.append("extract_binding")
    elif pipeline == "zjw-question-llm-v1":
        required.append("extract_binding")
    else:
        return "原流水线配置不受支持，请显式选择当前配置"
    if any(not isinstance(inputs.get(key), dict) for key in required):
        return "原任务完整配置存在缺项，请显式选择当前配置"
    review = inputs["review_policy_snapshot"]
    if not {
        "version",
        "auto_approve_enabled",
        "auto_approve_min_confidence",
        "provisional_min_confidence",
        "random_sample_rate",
    }.issubset(review):
        return "原任务审核策略不完整，请显式选择当前配置"
    from app.schemas.settings import ReviewPolicyValues
    from pydantic import ValidationError

    try:
        review_values = {key: value for key, value in review.items() if key != "version"}
        # Persisted snapshots encode Decimal ratios as strings; the HTTP request
        # schema remains strict. Normalize only known internal ratio fields.
        for key in ("auto_approve_min_confidence", "provisional_min_confidence", "random_sample_rate",
                    "similar_candidate_threshold", "auto_duplicate_threshold"):
            if isinstance(review_values.get(key), str):
                review_values[key] = Decimal(review_values[key])
        ReviewPolicyValues.model_validate(review_values)
    except (ValidationError, TypeError, InvalidOperation):
        return "原任务审核策略无效，请显式选择当前配置"
    if pipeline in {"region-v1", "mineru-region-v1"}:
        from app.services.imports.layout_config import new_layout_config

        layout = inputs["layout_config"]
        if pipeline == "mineru-region-v1":
            # 只判断记录是否完整；能否继续执行定位由 locating_execution_error 单独判定。
            if not _mineru_layout_record_complete(layout):
                return "原任务布局或阶段预算不完整，请显式选择当前配置"
        elif (
            not set(new_layout_config()).issubset(layout)
            or not isinstance(inputs.get("render_limits"), dict)
            or not inputs["render_limits"]
        ):
            return "原任务布局或渲染配置不完整，请显式选择当前配置"
    if pipeline != "legacy_markdown" and not inputs.get("reuse_policy"):
        from app.services.imports.recognition import (
            RECOGNITION_REVIEW_PURPOSES,
            TEXT_PURPOSE,
        )

        recognition = _mapping(inputs.get("recognition_review"))
        bindings = _mapping(recognition.get("bindings"))
        if (
            recognition.get("schema") != "recognition-review-v1"
            or any(
                not isinstance(bindings.get(key), dict)
                for key in (*RECOGNITION_REVIEW_PURPOSES, TEXT_PURPOSE)
            )
            or recognition.get("mineru_config") != inputs["mineru_config"]
        ):
            return "原任务双路识别配置不完整，请显式选择当前配置"
    from app.services.questions.embeddings import (
        EmbeddingBindingSnapshot,
        EmbeddingRepositoryError,
    )

    try:
        EmbeddingBindingSnapshot.from_stage_state(inputs["embedding_binding_snapshot"])
    except (ValueError, TypeError, KeyError, EmbeddingRepositoryError):
        return "原任务向量快照不完整，请显式选择当前配置"
    ocr = inputs["mineru_config"]
    if not {
        "config_ref",
        "config_revision",
        "request_parameters",
        "max_submits",
        "max_polls",
        "artifact_schema_version",
        "parser_version",
    }.issubset(ocr):
        return "原任务 OCR 快照不完整，请显式选择当前配置"
    if (
        any(
            type(ocr.get(key)) is not int or ocr[key] < 1
            for key in ("max_submits", "max_polls")
        )
        or not isinstance(ocr.get("request_parameters"), dict)
        or not {"is_ocr", "model_version"}.issubset(ocr["request_parameters"])
    ):
        return "原任务 OCR 预算或请求快照无效，请显式选择当前配置"
    for _, binding in snapshot_bindings(inputs):
        parameters = binding.get("request_parameters")
        if (
            not isinstance(parameters, dict)
            or not {
                "max_input_chars",
                "timeout_seconds",
                "max_output_tokens",
                "temperature",
                "top_p",
                "max_attempts",
                "response_format",
                "prompt_version",
                "api_path",
            }.issubset(parameters)
            or not all(
                binding.get(key)
                for key in (
                    "binding_id",
                    "config_version",
                    "provider_version",
                    "provider_id",
                    "process_policy_version",
                    "model_name",
                )
            )
            or not isinstance(binding.get("model_capabilities"), dict)
        ):
            return "原任务模型或流程快照不完整，请显式选择当前配置"
    return None


def execution_summary(inputs):
    inputs = inputs if isinstance(inputs, dict) else {}
    reason = incomplete_reason(inputs)
    source = (
        "recorded"
        if inputs.get("execution_config_schema") == "execution-config-v1"
        else "legacy"
    )
    values = []

    def add(key, label, value, origin=source):
        if isinstance(value, (str, int, float, bool)):
            values.append(
                {"key": key, "label": label, "value": str(value), "source": origin}
            )

    for key in (
        "pipeline_version",
        "recognition_mode",
        "review_mode",
        "review_policy",
        "configuration_mode",
        "reuse_policy",
        "reuse_extraction_version",
    ):
        add(key, key, inputs.get(key))
    try:
        bindings = list(snapshot_bindings(inputs))
    except BusinessError as exc:
        # A read-only preview must still show the rejected version and its reason,
        # without presenting any guessed route's models as effective configuration.
        reason = exc.message
        bindings = []
    for key, binding in bindings:
        for field in (
            "model_name",
            "config_version",
            "provider_version",
            "process_policy_version",
        ):
            add(f"{key}.{field}", f"{key} · {field}", binding.get(field))
        for field in (
            "max_input_chars",
            "timeout_seconds",
            "max_output_tokens",
            "temperature",
            "top_p",
            "max_attempts",
            "response_format",
            "prompt_version",
        ):
            add(
                f"{key}.{field}",
                f"{key} · {field}",
                _mapping(binding.get("request_parameters")).get(field),
            )
        for field in (
            "supports_images",
            "supports_reasoning",
            "context_window",
            "max_output_tokens",
        ):
            add(
                f"{key}.capability.{field}",
                f"模型能力 · {field}",
                _mapping(binding.get("model_capabilities")).get(field),
            )
    for key, fields in {
        "review_policy_snapshot": (
            "version",
            "auto_approve_enabled",
            "auto_approve_min_confidence",
            "provisional_min_confidence",
            "random_sample_rate",
            "similar_candidate_threshold",
            "auto_duplicate_threshold",
        ),
        "embedding_binding_snapshot": (
            "model_name",
            "binding_config_version",
            "embedding_version",
            "dimension",
            "timeout_seconds",
            "max_input_tokens",
        ),
        "mineru_config": (
            "config_ref",
            "config_revision",
            "artifact_schema_version",
            "max_submits",
            "max_polls",
        ),
    }.items():
        for field in fields:
            add(
                f"{key}.{field}",
                f"{key} · {field}",
                _mapping(inputs.get(key)).get(field),
            )
    for field in ("model_version", "is_ocr"):
        add(
            f"mineru_config.request_parameters.{field}",
            f"OCR · {field}",
            _mapping(
                _mapping(inputs.get("mineru_config")).get("request_parameters")
            ).get(field),
        )
    for field in (
        "max_pages",
        "max_questions",
        "max_blocks",
        "max_input_chars",
        "label_attempts",
        "extract_attempts",
    ):
        add(
            f"layout_config.budgets.{field}",
            f"阶段预算 · {field}",
            _mapping(_mapping(inputs.get("layout_config")).get("budgets")).get(field),
        )
    warnings = [reason] if reason else []
    # 记录完整与可执行是两件事：历史定位协议照常展示记录值，另提示已不能再执行定位。
    retired = _locating_retired_reason(inputs)
    if retired and retired not in warnings:
        warnings.append(retired)
    review = inputs.get("review_policy_snapshot")
    if isinstance(review, dict):
        for key, value in (
            ("similar_candidate_threshold", "0.92"),
            ("auto_duplicate_threshold", "0.98"),
        ):
            if key not in review:
                add(f"review_policy_snapshot.{key}", key, value, "legacy-fixed-default")
                warnings.append("历史去重阈值缺项使用原执行常量 " + key + "=" + value)
    return {
        "schema": "execution-config-v1",
        "complete": reason is None,
        "source": source,
        "values": values,
        "warnings": warnings,
    }


async def inherit_config(db, inputs, target_pipeline, *, requested_pipeline=None):
    reason = incomplete_reason(inputs)
    if reason:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, reason)
    # 区域流水线的重新处理必然重新定位：继承已退役定位协议的快照在预览、建任务和排队前拒绝，
    # 不刷新历史协议，也不把它当成可继承的 v4 配置。
    retired = _locating_retired_reason(inputs)
    if retired:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, retired)
    if inputs.get("pipeline_version") != target_pipeline:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR, "目标流水线与原配置不兼容，请显式选择 current"
        )
    if requested_pipeline == target_pipeline == "mineru-region-v1" and not inputs.get("reuse_policy"):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR, "所选整卷复用流程与原配置不兼容，请显式选择 current"
        )
    from app.services.imports.recognition import load_frozen_model
    from app.services.imports.embedding_snapshot import (
        freeze_embedding_binding_snapshot,
    )
    from app.services.imports.mineru_snapshot import require_mineru_snapshot

    require_mineru_snapshot(inputs["mineru_config"])
    from app.config import settings

    if not settings.MINERU_TOKEN:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED, "原 OCR 凭证不可用，请配置后重试预览"
        )
    from app.services.imports.llm_question_split import SplitModelError

    try:
        for _, binding in snapshot_bindings(inputs):
            await db.run_sync(
                lambda sync, frozen=binding: load_frozen_model(
                    sync, frozen, images=False
                )
            )
    except SplitModelError:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED, "冻结模型凭证不可用，请检查配置后显式重处理"
        ) from None
    current_vector = await freeze_embedding_binding_snapshot(db)
    if current_vector.get("embedding_version") != inputs[
        "embedding_binding_snapshot"
    ].get("embedding_version"):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "原向量命名空间与当前题库不兼容，请显式选择 current；未自动重建",
        )
    await db.run_sync(
        lambda sync: _check_vector_credentials(
            sync, inputs["embedding_binding_snapshot"]
        )
    )
    return {
        **{key: deepcopy(inputs[key]) for key in CONFIG_KEYS if key in inputs},
        "configuration_mode": "inherit",
    }


async def current_config(db, inputs, target_pipeline, *, requested_pipeline=None):
    from app.services.imports.recognition import (
        freeze_region_selection,
        MODE_VISION,
        MODE_MINERU,
    )

    mode = inputs.get("recognition_mode")
    reuse = bool(inputs.get("reuse_policy")) or requested_pipeline == target_pipeline == "mineru-region-v1"
    if target_pipeline == "legacy_markdown":
        mode = None
    elif target_pipeline == "mineru-region-v1":
        mode = MODE_MINERU if reuse else MODE_VISION
    else:
        mode = mode or MODE_VISION
    frozen = await freeze_region_selection(
        db,
        mode,
        version=target_pipeline,
        source_edition=inputs.get("source_edition"),
        reuse_strategy=reuse,
    )
    # Same local availability checks as inherit; no probe, write, or dispatch.
    await inherit_config(db, frozen, target_pipeline)
    return frozen


async def reprocess_preview(db, inputs, *, mode="reparse", pipeline_version=None):
    from app.services.imports.reprocessing import reprocess_plan

    result = {
        "original": execution_summary(inputs),
        "current": None,
        "current_error": None,
        "can_inherit": False,
        "inherit_reason": None,
    }
    try:
        target = reprocess_plan(inputs, pipeline_version, mode)["pipeline_version"]
    except BusinessError as exc:
        result.update(current_error=exc.message, inherit_reason=exc.message)
        return result
    try:
        await inherit_config(db, inputs, target, requested_pipeline=pipeline_version)
        result["can_inherit"] = True
    except BusinessError as exc:
        result["inherit_reason"] = exc.message
    try:
        result["current"] = execution_summary(await current_config(db, inputs, target, requested_pipeline=pipeline_version))
    except BusinessError as exc:
        result["current_error"] = exc.message
    return result


def _check_vector_credentials(db, value):
    from app.services.questions.embeddings import (
        EmbeddingBindingSnapshot,
        EmbeddingRepositoryError,
        _assert_embedding_snapshot_binding,
        _resolve_embedding_provider,
    )
    from app.models import ModelProviderRevision

    try:
        snapshot = EmbeddingBindingSnapshot.from_stage_state(value)
        binding = _assert_embedding_snapshot_binding(db, snapshot)
        revision = db.get(ModelProviderRevision, snapshot.provider_revision_id)
        if (
            revision is None
            or revision.revoked_at is not None
            or not binding.is_enabled
        ):
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR, "原向量配置已停用或吊销，请选择 current"
            )
        _resolve_embedding_provider(db, snapshot, binding=binding)
    except EmbeddingRepositoryError:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR, "原向量配置或凭证不可用，请选择 current"
        ) from None
