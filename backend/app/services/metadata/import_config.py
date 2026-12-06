"""新导入分析快照的严格边界；不沿用旧手动任务的缺字段兼容规则。"""

import uuid
from typing import NoReturn

from pydantic import ValidationError

from app.clients.split_constants import METADATA_ANALYZE_PURPOSE, METADATA_REVIEW_PURPOSE
from app.schemas.settings import MetadataChatParameters
from app.services.metadata.snapshot import MetadataRunFailure
from app.services.settings.model_capabilities import RUNTIME_FIELDS


def validate_import_model_config(config: dict) -> None:
    """只校验冻结值，不读当前配置；显式 None 是不可用，不是缺损的用途快照。"""
    if not isinstance(config, dict) or config.get("model_config_schema") != "metadata-model-config-v1":
        _invalid_snapshot()
    for key, purpose in (("model", METADATA_ANALYZE_PURPOSE), ("review_model", METADATA_REVIEW_PURPOSE)):
        if key not in config:
            _invalid_snapshot()
        value = config[key]
        if value is None:
            continue
        if not isinstance(value, dict) or value.get("purpose") != purpose:
            _invalid_snapshot()
        for field in ("binding_id", "provider_id"):
            identity = value.get(field)
            if not isinstance(identity, str):
                _invalid_snapshot()
            try:
                uuid.UUID(identity)
            except ValueError:
                _invalid_snapshot()
        for field in ("config_version", "provider_version", "process_policy_version"):
            version = value.get(field)
            if type(version) is not int or version < 1:
                _invalid_snapshot()
        if not isinstance(value.get("model_name"), str) or not value["model_name"].strip():
            _invalid_snapshot()
        if type(value.get("supports_images")) is not bool:
            _invalid_snapshot()
        parameters = value.get("request_parameters")
        # 验证前先检查完整字段，避免 Pydantic 默认值或 _load_call 的旧兼容路径补值；
        # thinking_level 为后增可选覆盖字段，历史快照缺省表示沿用模型默认。
        policy_fields = MetadataChatParameters.model_fields
        required_policy_fields = set(policy_fields) - {"thinking_level"}
        if not isinstance(parameters, dict) or not (required_policy_fields | set(RUNTIME_FIELDS)).issubset(parameters):
            _invalid_snapshot()
        try:
            MetadataChatParameters.model_validate(
                {field: parameters[field] for field in policy_fields if field in parameters}
            )
        except ValidationError:
            _invalid_snapshot()
        if type(parameters["context_window"]) is not int or parameters["context_window"] < 1:
            _invalid_snapshot()
        if type(parameters["supports_reasoning"]) is not bool:
            _invalid_snapshot()
        levels = parameters["thinking_levels"]
        if not isinstance(levels, list) or any(not isinstance(level, str) or not level for level in levels):
            _invalid_snapshot()
        default_level = parameters["default_thinking_level"]
        if default_level is not None and (not isinstance(default_level, str) or default_level not in levels):
            _invalid_snapshot()


def _invalid_snapshot() -> NoReturn:
    raise MetadataRunFailure(
        "metadata_import_config_invalid",
        "导入元数据模型快照不完整或无效，未使用当前配置；请显式新建分析",
    )
