"""流程参数只从版本化策略读取；GET 与冻结均不补种、不测试模型。"""

from dataclasses import dataclass
from sqlalchemy import select

from app.clients.split_constants import CHAT_MODEL_ROLES, METADATA_REVIEW_PURPOSE, REVIEW_PURPOSE, SECONDARY_REVIEW_PURPOSE
from app.models.process_policy import ProcessPolicy
from app.schemas.process_policy import (
    ProcessPolicyDto,
    REVIEW_THINKING_FIELDS,
    parameter_defaults,
    validate_parameters,
)
from app.utils.errors import BusinessError, ErrorCode


def _require_chat_role(role):
    if role not in CHAT_MODEL_ROLES:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "此用途没有独立的流程设置")


def _editable(role):
    if role == REVIEW_PURPOSE:
        return (*REVIEW_THINKING_FIELDS, "pdf_dynamic_thinking")
    if role == SECONDARY_REVIEW_PURPOSE:
        return ("thinking_level", "import_secondary_review_enabled")
    return ("thinking_level",)


def _effective_parameters(purpose, row):
    values = parameter_defaults(purpose)
    if row.purpose == SECONDARY_REVIEW_PURPOSE and purpose == METADATA_REVIEW_PURPOSE:
        # 元数据复核共享二审角色，但保留自己的提示词和超时，不继承导入自动二审开关。
        secondary_defaults = parameter_defaults(SECONDARY_REVIEW_PURPOSE)
        values.update({key: value for key, value in secondary_defaults.items()
                       if key not in {"prompt_version", "timeout_seconds", "import_secondary_review_enabled"}})
    if row.purpose != REVIEW_PURPOSE or purpose == REVIEW_PURPOSE:
        fields = (
            REVIEW_THINKING_FIELDS if row.purpose == REVIEW_PURPOSE
            else ("thinking_level",) if row.purpose == SECONDARY_REVIEW_PURPOSE
            else _editable(row.purpose)
        )
        if not isinstance(row.parameters, dict) or not all(isinstance(row.parameters.get(key), str) for key in fields):
            raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, "当前角色缺少思考强度设置，请检查数据库迁移")
        values.update({key: row.parameters[key] for key in fields})
        if purpose == REVIEW_PURPOSE:
            # 旧策略行无需迁移或补写；缺值不启用，不能把字符串 "false" 当成真值。
            dynamic = row.parameters.get("pdf_dynamic_thinking", False)
            if type(dynamic) is not bool:
                raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, "PDF 动态初审开关无效")
            values["pdf_dynamic_thinking"] = dynamic
        if purpose == SECONDARY_REVIEW_PURPOSE:
            # 历史策略行缺失该键时默认开启，保持既有导入行为；非严格布尔直接报错。
            enabled = row.parameters.get("import_secondary_review_enabled", True)
            if type(enabled) is not bool:
                raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, "导入自动二次审核开关无效")
            values["import_secondary_review_enabled"] = enabled
    return values


def to_dto(row):
    _require_chat_role(row.purpose)
    editable = _editable(row.purpose)
    params = _effective_parameters(row.purpose, row)
    return ProcessPolicyDto(
        purpose=row.purpose,
        version=row.version,
        parameters=params,
        editable_fields=list(editable),
        fixed_parameters={key: value for key, value in params.items() if key not in editable},
        initialization_source=row.initialization_source,
        created_at=row.created_at,
    )


def _statement(role):
    _require_chat_role(role)
    return select(ProcessPolicy).where(
        ProcessPolicy.purpose == role
    )


def require_policy(row):
    if row is None:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE, "流程设置尚未初始化，请完成数据库迁移"
        )
    return row


@dataclass(frozen=True)
class OperationPolicy:
    version: int
    parameters: dict


async def role_policy(db, role):
    return require_policy(await db.scalar(_statement(role)))


async def current_policy(db, role, *, operation=None):
    row = await role_policy(db, role)
    return OperationPolicy(row.version, _effective_parameters(operation or role, row))


def current_policy_sync(db, role, *, operation=None):
    row = require_policy(db.scalar(_statement(role)))
    return OperationPolicy(row.version, _effective_parameters(operation or role, row))


async def list_policies(db):
    rows = (
        await db.scalars(
            select(ProcessPolicy)
            .where(ProcessPolicy.purpose.in_(CHAT_MODEL_ROLES))
            .order_by(ProcessPolicy.purpose)
        )
    ).all()
    if {row.purpose for row in rows} != set(CHAT_MODEL_ROLES):
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE, "流程设置尚未完整初始化，请完成数据库迁移"
        )
    return [to_dto(row) for row in rows]


async def patch_policy(db, purpose, body, actor):
    _require_chat_role(purpose)
    if set(body.parameters) - set(_editable(purpose)):
        raise BusinessError(ErrorCode.PROCESS_POLICY_INVALID, "流程设置仅允许调整受支持的字段")
    row = require_policy(await db.scalar(_statement(purpose).with_for_update().execution_options(populate_existing=True)))
    if row.version != body.version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "流程设置版本已变化，请刷新后重试",
            details={"current_version": row.version},
        )
    current_values = _effective_parameters(purpose, row)
    values = validate_parameters(purpose, {**current_values, **body.parameters})
    if (purpose == REVIEW_PURPOSE and values["pdf_dynamic_thinking"]
            and values["pdf_thinking_level"] in {"inherit", "off", "minimal"}):
        raise BusinessError(ErrorCode.PROCESS_POLICY_INVALID, "开启 PDF 动态初审前请明确选择 low 或更高的思考上限")
    if values == current_values:
        return to_dto(row)
    row.parameters = {key: values[key] for key in _editable(purpose)}
    row.version += 1
    await db.flush()
    return to_dto(row)
