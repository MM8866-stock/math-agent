"""完整执行配置冻结、白名单摘要与只读重处理预览。"""

from copy import deepcopy
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from app.clients.split_constants import (
    LAYOUT_PURPOSE, QUESTION_SPLIT_PURPOSE, REVIEW_PURPOSE, SECONDARY_REVIEW_PURPOSE, VISION_PURPOSE,
)
from app.models import ReviewPolicy
from app.services.imports.ai_review_config import (
    PDF_THINKING_POLICY,
    SECONDARY_REVIEW_POLICY_ADJUDICATE,
    SECONDARY_REVIEW_POLICY_OFF,
    SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF,
    ZJW_PERFORMANCE_POLICIES,
    ZJW_RESOLUTION_POLICY,
    ai_review_enabled,
    requires_mineru,
    single_vision_enabled,
)
from app.services.imports.reuse_versions import block_fields_enabled
from app.services.questions.quality_router import ReviewPolicySnapshot
from app.services.settings.review_policy import DEFAULT_REVIEW_POLICY
from app.services.subjects import (
    is_shanghai_rollout_subject,
    shanghai_rollout_label,
    shanghai_rollout_subject_code,
)
from app.utils.errors import BusinessError, ErrorCode

CONFIG_KEYS = (
    "pipeline_version",
    "recognition_mode",
    "recognition_strategy",
    "ai_review",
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
    "solution_locator",
    *ZJW_PERFORMANCE_POLICIES,
    "execution_config_schema",
    "configuration_mode",
    "metadata_analysis",
)
MODEL_KEYS = ("layout_binding", "extract_binding", "split_binding")


async def freeze_execution_config(db, selection):
    from app.services.imports.embedding_snapshot import (
        freeze_embedding_binding_snapshot,
    )
    from app.services.imports.mineru_snapshot import mineru_config_snapshot
    from app.services.imports.recognition import (
        PIPELINE_LEGACY,
        PIPELINE_ZJW_QUESTION,
        _freeze_binding,
        validate_zjw_extract_prompt_version,
    )

    result = deepcopy(selection)
    if result.get("pipeline_version") == PIPELINE_ZJW_QUESTION and "extract_prompt_version" in result:
        validate_zjw_extract_prompt_version(result["extract_prompt_version"])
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
    if requires_mineru(result) and "mineru_config" not in result:
        result["mineru_config"] = mineru_config_snapshot()
    if result.get("pipeline_version") == PIPELINE_LEGACY:
        result["split_binding"] = await _freeze_binding(
            db, QUESTION_SPLIT_PURPOSE, images=False
        )
    result.update(
        execution_config_schema="execution-config-v1", configuration_mode="current"
    )
    return result


async def refresh_chat_model_snapshots(
    db,
    inputs: dict | None,
    *,
    include_ai_review: bool = True,
) -> tuple[dict, list[dict[str, object]]]:
    """将阶段配置中的对话模型快照刷新为当前最新生效配置，返回新配置与变更明细。"""
    if not isinstance(inputs, dict):
        return {}, []
    from app.services.imports.recognition import (
        PIPELINE_MINERU_REGION,
        _freeze_binding,
        _resolve_binding,
        extraction_purpose,
        pipeline_version,
    )

    updated = deepcopy(inputs)
    refreshed: list[dict[str, object]] = []

    def _identity(snapshot: object) -> tuple[object, ...]:
        data = _mapping(snapshot)
        return (
            data.get("binding_id"),
            data.get("config_version"),
            data.get("provider_version"),
            data.get("process_policy_version"),
        )

    def _record(slot: str, old: object, new: object) -> None:
        old_map, new_map = _mapping(old), _mapping(new)
        if _identity(old_map) != _identity(new_map):
            refreshed.append(
                {
                    "slot": slot,
                    "old_binding_id": old_map.get("binding_id"),
                    "new_binding_id": new_map.get("binding_id"),
                    "model_name": new_map.get("model_name"),
                }
            )

    if isinstance(updated.get("layout_binding"), dict):
        old_layout = updated["layout_binding"]
        new_layout = await _freeze_binding(db, LAYOUT_PURPOSE, images=False)
        updated["layout_binding"] = new_layout
        _record("layout_binding", old_layout, new_layout)

    if isinstance(updated.get("extract_binding"), dict):
        old_extract = updated["extract_binding"]
        extract_purpose = extraction_purpose(updated)
        new_extract = await _freeze_binding(
            db, extract_purpose, images=(extract_purpose == VISION_PURPOSE)
        )
        updated["extract_binding"] = new_extract
        _record("extract_binding", old_extract, new_extract)

    if isinstance(updated.get("split_binding"), dict):
        old_split = updated["split_binding"]
        new_split = await _freeze_binding(db, QUESTION_SPLIT_PURPOSE, images=False)
        updated["split_binding"] = new_split
        _record("split_binding", old_split, new_split)

    review = updated.get("ai_review")
    if (
        include_ai_review
        and isinstance(review, dict)
        and isinstance(review.get("binding"), dict)
    ):
        review_pipeline = pipeline_version(updated)
        old_review = review["binding"]
        new_review = await _freeze_binding(
            db, REVIEW_PURPOSE, images=True, review_pipeline=review_pipeline
        )
        if _identity(old_review) != _identity(new_review):
            if review_pipeline == PIPELINE_MINERU_REGION:
                if new_review.get("pdf_dynamic_thinking") is True:
                    review["initial_thinking_policy"] = PDF_THINKING_POLICY
                    new_review = {
                        key: value
                        for key, value in new_review.items()
                        if key != "pdf_dynamic_thinking"
                    }
                else:
                    review.pop("initial_thinking_policy", None)
            review["binding"] = new_review
            _record("ai_review.binding", old_review, new_review)

        tracks_secondary = (
            "secondary_review" in review
            or "secondary_review_skip_reason" in review
            or "secondary_review_policy" in review
        )
        old_secondary = review.get("secondary_review")
        old_skip_reason = review.get("secondary_review_skip_reason")
        old_sec_policy = review.get("secondary_review_policy")
        from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
        from app.services.imports.recognition import import_secondary_review_enabled

        supports_sec_policy = review.get("response_schema") == TRANSCRIPTION_V7_SCHEMA
        auto_secondary = (await import_secondary_review_enabled(db)) if supports_sec_policy else True
        if supports_sec_policy and not auto_secondary:
            secondary = None
            new_skip_reason = SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF
            new_sec_policy = SECONDARY_REVIEW_POLICY_OFF
        else:
            secondary, secondary_reason = await _resolve_binding(
                db, SECONDARY_REVIEW_PURPOSE, images=True
            )
            if isinstance(secondary, dict) and isinstance(secondary.get("request_parameters"), dict):
                secondary = {
                    **secondary,
                    "request_parameters": {**secondary["request_parameters"], "max_attempts": 2},
                }
            new_skip_reason = (
                secondary_reason
                if secondary_reason
                in {"secondary_review_unconfigured", "secondary_review_disabled"}
                else "secondary_review_unavailable" if secondary is None else None
            )
            new_sec_policy = SECONDARY_REVIEW_POLICY_ADJUDICATE if supports_sec_policy else old_sec_policy
        secondary_changed = (
            _identity(old_secondary) != _identity(secondary)
            or (tracks_secondary and (old_skip_reason != new_skip_reason or old_sec_policy != new_sec_policy))
        )
        if secondary_changed:
            review["secondary_review"] = secondary
            review["secondary_review_skip_reason"] = new_skip_reason
            if supports_sec_policy:
                review["secondary_review_policy"] = new_sec_policy
            refreshed.append(
                {
                    "slot": "ai_review.secondary_review",
                    "old_binding_id": _mapping(old_secondary).get("binding_id"),
                    "new_binding_id": _mapping(secondary).get("binding_id"),
                    "model_name": _mapping(secondary).get("model_name"),
                }
            )

    return updated, refreshed


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _mineru_layout_record_complete(layout) -> bool:
    """MinerU 布局快照的字段是否齐全（含历史协议快照）；不代表仍可执行。"""

    from app.services.imports.layout_config import mineru_layout_config_v4

    # 完整性按历史基础字段判断；新契约是否可执行由完整模板白名单另行判断。
    template = mineru_layout_config_v4()
    budgets = layout.get("budgets") if isinstance(layout, dict) else None
    required = set(template) - {"label_schema_version", "budgets"}
    return isinstance(budgets, dict) and required <= set(layout) and set(template["budgets"]) <= set(budgets)


def _locating_retired_reason(inputs):
    from app.services.imports.recognition import locating_execution_error

    return locating_execution_error(inputs)


def snapshot_bindings(inputs):
    ai_review = ai_review_enabled(inputs)
    assembled = block_fields_enabled(inputs)
    for key in (("layout_binding",) if assembled else MODEL_KEYS):
        if isinstance(inputs.get(key), dict):
            yield key, inputs[key]
    if ai_review:
        yield "ai_review.binding", inputs["ai_review"]["binding"]
    if assembled:
        return
    review = _mapping(inputs.get("recognition_review"))
    for purpose, binding in _mapping(review.get("bindings")).items():
        if isinstance(binding, dict):
            yield f"recognition_review.{purpose}", binding


def incomplete_reason(inputs):
    try:
        ai_review = ai_review_enabled(inputs)
        single_vision = single_vision_enabled(inputs)
        needs_ocr = requires_mineru(inputs)
    except BusinessError as exc:
        return exc.message
    if (
        not isinstance(inputs, dict)
        or inputs.get("execution_config_schema") != "execution-config-v1"
    ):
        return "历史记录缺少完整执行配置，无法可靠继承；请选择 current（当前配置）创建新任务"
    try:
        assembled = block_fields_enabled(inputs)
    except BusinessError as exc:
        return exc.message
    required = ["review_policy_snapshot", "embedding_binding_snapshot"]
    if needs_ocr:
        required.append("mineru_config")
    pipeline = inputs.get("pipeline_version")
    if pipeline == "legacy_markdown":
        required.append("split_binding")
    elif pipeline in {"region-v1", "mineru-region-v1"}:
        required.extend(["layout_binding", "layout_config"])
        if not assembled:
            required.append("extract_binding")
    elif pipeline == "zjw-question-llm-v1":
        required.append("extract_binding")
        if "solution_locator" in inputs:
            from app.services.imports.recognition import require_zjw_solution_locator

            try:
                require_zjw_solution_locator(inputs, require_token=False)
            except BusinessError as exc:
                return exc.message
        if ai_review and inputs.get("source_edition") not in ("student", "annotated"):
            return "原任务缺少明确原卷版本，请新建组卷网逐题导入并选择学生版或解析版"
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
    if pipeline != "legacy_markdown" and not inputs.get("reuse_policy") and not (ai_review or single_vision):
        return "原任务双路识别已退役，请使用当前配置新建任务"
    from app.services.questions.embeddings import (
        EmbeddingBindingSnapshot,
        EmbeddingRepositoryError,
    )

    try:
        EmbeddingBindingSnapshot.from_stage_state(inputs["embedding_binding_snapshot"])
    except (ValueError, TypeError, KeyError, EmbeddingRepositoryError):
        return "原任务向量快照不完整，请显式选择当前配置"
    if needs_ocr:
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
    from app.services.imports.recognition import PIPELINE_ZJW_QUESTION, retired_recognition_error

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
        "recognition_strategy",
        "extract_prompt_version",
        "solution_locator",
        "review_mode",
        "review_policy",
        "configuration_mode",
        "reuse_policy",
        "reuse_extraction_version",
    ):
        add(key, key, inputs.get(key))
    if "subject" in inputs:
        add("subject", "学科", inputs.get("subject"))
    if "grade" in inputs:
        add("grade", "批次年级", inputs.get("grade"))
    for key, (policy, _) in ZJW_PERFORMANCE_POLICIES.items():
        if key in inputs:
            add(key, key, policy if inputs[key] == policy else "unsupported")
    metadata = _mapping(inputs.get("metadata_analysis"))
    add("metadata_analysis.enabled", "发布后知识点与难度建议", metadata.get("enabled") is True)
    add("metadata_analysis.course_scope", "分析课程范围", metadata.get("course_scope"))
    for key, label in (("model", "分析模型"), ("review_model", "定向复核模型")):
        binding = _mapping(_mapping(metadata.get("model_config")).get(key))
        for field in ("model_name", "config_version", "provider_version", "process_policy_version"):
            add(f"metadata_analysis.{key}.{field}", f"{label} · {field}", binding.get(field))
    review = _mapping(inputs.get("ai_review"))
    for field in ("schema", "prompt_version"):
        add(f"ai_review.{field}", f"AI 审核 · {field}", review.get(field))
    if "initial_thinking_policy" in review:
        add("ai_review.initial_thinking_policy", "PDF 动态初审",
            "开启（显式档位为上限）" if review["initial_thinking_policy"] == PDF_THINKING_POLICY else "unsupported")
    if "resolution_policy" in review:
        add("ai_review.resolution_policy", "AI 审核 · 参考解析与修后复核策略",
            ZJW_RESOLUTION_POLICY if review["resolution_policy"] == ZJW_RESOLUTION_POLICY else "unsupported")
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
            "purpose",
            "requested_purpose",
        ):
            add(f"{key}.{field}", f"{key} · {field}", binding.get(field))
        for field in (
            "max_input_chars",
            "timeout_seconds",
            "max_output_tokens",
            "temperature",
            "top_p",
            "max_attempts",
            "thinking_level",
            "response_format",
            "prompt_version",
        ):
            raw_val = _mapping(binding.get("request_parameters")).get(field)
            if field == "thinking_level" and raw_val is None:
                raw_val = "inherit"
            label = f"{key} · {field}"
            if key == "ai_review.binding" and field == "thinking_level":
                label = "组卷网审核思考强度" if inputs.get("pipeline_version") == PIPELINE_ZJW_QUESTION else "PDF 审核思考强度"
            add(
                f"{key}.{field}",
                label,
                raw_val,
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
            "duplicate_detection_enabled",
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
    for field in ("label_schema_version", "label_contract_version"):
        add(f"layout_config.{field}", f"定位契约 · {field}", _mapping(inputs.get("layout_config")).get(field))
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
    retired_model = retired_recognition_error(inputs)
    if retired_model and retired_model not in warnings:
        warnings.append(retired_model)
    review = inputs.get("review_policy_snapshot")
    if isinstance(review, dict):
        if "duplicate_detection_enabled" not in review:
            add(
                "review_policy_snapshot.duplicate_detection_enabled",
                "duplicate_detection_enabled",
                True,
                "legacy-fixed-default",
            )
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


async def inherit_config(
    db, inputs, target_pipeline, *, requested_pipeline=None, require_mineru_token: bool = True,
):
    from app.services.imports.recognition import (
        PIPELINE_ZJW_QUESTION,
        extraction_purpose,
        load_frozen_model,
        retired_recognition_error,
        validate_zjw_extract_prompt_version,
    )

    retired_model = retired_recognition_error(inputs)
    if retired_model:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, retired_model)
    if inputs.get("pipeline_version") == PIPELINE_ZJW_QUESTION and "extract_prompt_version" in inputs:
        validate_zjw_extract_prompt_version(inputs["extract_prompt_version"])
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
    if (
        requested_pipeline == target_pipeline == "mineru-region-v1"
        and not inputs.get("reuse_policy")
        and not ai_review_enabled(inputs)
        and not single_vision_enabled(inputs)
    ):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR, "所选整卷复用流程与原配置不兼容，请显式选择 current"
        )
    from app.services.imports.embedding_snapshot import (
        freeze_embedding_binding_snapshot,
    )
    from app.services.imports.mineru_snapshot import require_mineru_snapshot

    if "solution_locator" in inputs:
        from app.services.imports.recognition import require_zjw_solution_locator

        require_zjw_solution_locator(inputs, require_token=require_mineru_token)
    elif requires_mineru(inputs):
        require_mineru_snapshot(inputs["mineru_config"])
        from app.config import settings

        if require_mineru_token and not settings.MINERU_TOKEN:
            raise BusinessError(
                ErrorCode.MODEL_NOT_CONFIGURED, "原 OCR 凭证不可用，请配置后重试预览"
            )
    from app.services.imports.llm_question_split import SplitModelError

    purposes = {
        "layout_binding": LAYOUT_PURPOSE,
        "extract_binding": extraction_purpose(inputs),
        "split_binding": QUESTION_SPLIT_PURPOSE,
        "ai_review.binding": REVIEW_PURPOSE,
    }
    try:
        for key, binding in snapshot_bindings(inputs):
            purpose = purposes[key]
            await db.run_sync(
                lambda sync, frozen=binding, operation=purpose: load_frozen_model(
                    sync, frozen, purpose=operation, images=operation in {VISION_PURPOSE, REVIEW_PURPOSE}
                )
            )
    except SplitModelError:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED, "冻结模型凭证不可用，请检查配置后显式重处理"
        ) from None
    # 此处只核对命名空间，凭据随后按原任务的冻结 revision 单独校验；
    # 当前清单移除模型不能阻断仍可使用历史连接的 inherit 任务。
    current_vector = await freeze_embedding_binding_snapshot(
        db, require_configured_model=False
    )
    if current_vector.get("embedding_version") != inputs[
        "embedding_binding_snapshot"
    ].get("embedding_version"):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "原向量命名空间与当前题库不兼容，请显式选择 current；未自动重建",
        )
    from app.services.imports.metadata_analysis import selected_course_scope

    if is_shanghai_rollout_subject(inputs.get("subject")) and selected_course_scope(inputs) is not None:
        raise BusinessError(
            ErrorCode.METADATA_SCOPE_UNSUPPORTED,
            f"{shanghai_rollout_label(inputs.get('subject'))}导入暂不支持数学知识点与难度课程范围",
        )
    await db.run_sync(
        lambda sync: _check_vector_credentials(
            sync, inputs["embedding_binding_snapshot"]
        )
    )
    inherited = {
        **{key: deepcopy(inputs[key]) for key in CONFIG_KEYS if key in inputs},
        "configuration_mode": "inherit",
    }
    rollout_subject = shanghai_rollout_subject_code(inputs.get("subject"))
    if rollout_subject is not None:
        inherited["subject"] = rollout_subject
    if isinstance(inputs.get("grade"), str) and inputs["grade"].strip():
        inherited["grade"] = inputs["grade"].strip()
    return inherited


async def current_config(
    db,
    inputs,
    target_pipeline,
    *,
    requested_pipeline=None,
    source_provider=None,
    require_mineru_token: bool = True,
):
    from app.services.imports.recognition import (
        freeze_region_selection,
        MODE_VISION,
        PIPELINE_LEGACY,
        PIPELINE_MINERU_REGION,
        PIPELINE_ZJW_QUESTION,
    )

    new_pipeline = target_pipeline in {PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION}
    try:
        already_ai = ai_review_enabled(inputs)
    except BusinessError:
        # 损坏合同只能在显式选择新版流程时重新冻结，不能把 current 当成隐式修复或旧流程。
        if not new_pipeline or requested_pipeline != target_pipeline:
            raise
        already_ai = False
    if new_pipeline:
        if requested_pipeline is None and (
            not already_ai or inputs.get("pipeline_version") != target_pipeline
        ):
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "使用当前配置会改变原流程或审核策略；请显式选择新版流程并使用 current，未自动升级历史任务",
            )
        if requested_pipeline is not None and requested_pipeline != target_pipeline:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "所选流水线与当前配置目标不一致")
        if source_provider is not None:
            expected = {"local_upload": PIPELINE_MINERU_REGION, "zjw": PIPELINE_ZJW_QUESTION}.get(source_provider)
            if target_pipeline != expected:
                message = (
                    "组卷网来源不能使用 PDF AI 流程；请显式选择组卷网逐题新版流程并使用 current"
                    if source_provider == "zjw"
                    else "当前新版流程与原试卷来源不符，请重新选择"
                )
                raise BusinessError(ErrorCode.VALIDATION_ERROR, message)
        if target_pipeline == PIPELINE_ZJW_QUESTION and source_provider is not None:
            from app.services.imports.reprocessing import _zjw_reprocess_source

            _zjw_reprocess_source(inputs)
    rollout_subject = shanghai_rollout_subject_code(inputs.get("subject"))
    frozen_subject = rollout_subject if rollout_subject is not None else "math"
    frozen = await freeze_region_selection(
        db,
        None if target_pipeline == PIPELINE_LEGACY else MODE_VISION,
        version=target_pipeline,
        source_edition=inputs.get("source_edition"),
        subject=frozen_subject,
        require_mineru_token=require_mineru_token,
    )
    from app.services.imports.metadata_analysis import freeze_metadata_analysis, selected_course_scope

    # current 只刷新原先明确选择的独立分析模型，历史任务仍关闭，不扩大付费范围。
    frozen["metadata_analysis"] = await freeze_metadata_analysis(
        db, selected_course_scope(inputs), subject=frozen_subject,
    )
    if rollout_subject is not None:
        frozen["subject"] = rollout_subject
    if isinstance(inputs.get("grade"), str) and inputs["grade"].strip():
        frozen["grade"] = inputs["grade"].strip()
    # Same local availability checks as inherit; no probe, write, or dispatch.
    await inherit_config(db, frozen, target_pipeline, require_mineru_token=require_mineru_token)
    return frozen


async def reprocess_preview(
    db, inputs, *, mode="reparse", pipeline_version=None, source_provider=None,
):
    from app.services.imports.reprocessing import reprocess_plan

    result = {
        "original": execution_summary(inputs),
        "current": None,
        "current_error": None,
        "can_inherit": False,
        "inherit_reason": None,
    }
    try:
        target = reprocess_plan(
            inputs, pipeline_version, mode, source_provider=source_provider,
        )["pipeline_version"]
    except BusinessError as exc:
        result.update(current_error=exc.message, inherit_reason=exc.message)
        return result
    require_ocr_token = mode != "relocate"
    try:
        await inherit_config(
            db, inputs, target, requested_pipeline=pipeline_version, require_mineru_token=require_ocr_token,
        )
        result["can_inherit"] = True
    except BusinessError as exc:
        result["inherit_reason"] = exc.message
    try:
        result["current"] = execution_summary(await current_config(
            db,
            inputs,
            target,
            requested_pipeline=pipeline_version,
            source_provider=source_provider,
            require_mineru_token=require_ocr_token,
        ))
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
