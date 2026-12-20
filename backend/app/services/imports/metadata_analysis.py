"""导入后的独立元数据分析选择：只冻结配置，不调用模型、不改变入库门禁。"""

from sqlalchemy import select

from app.config import settings
from app.models import DifficultyRubric, MetadataTaxonomyVersion
from app.services.metadata.catalog import TAXONOMY_COURSE_SCOPES, load_catalog_seed
from app.services.metadata.pipeline import freeze_run_models
from app.services.subjects import (
    is_math_subject,
    is_shanghai_rollout_subject,
    shanghai_rollout_label,
    subject_zh_name,
)
from app.utils.errors import BusinessError, ErrorCode

NAMESPACE = "metadata_analysis"
SCHEMA = "import-metadata-analysis-v1"


def disabled_selection() -> dict:
    return {"schema": SCHEMA, "enabled": False, "course_scope": None, "model_config": {}}


def selected_course_scope(inputs) -> str | None:
    """历史缺字段与明确关闭都不启用；损坏的显式选择不能被 current 猜测修复。"""
    value = (inputs or {}).get(NAMESPACE)
    if value is None:
        return None
    if not isinstance(value, dict) or value.get("schema") != SCHEMA or type(value.get("enabled")) is not bool:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "导入元数据分析快照无效，请显式新建导入")
    if not value["enabled"]:
        return None
    scope = value.get("course_scope")
    if scope not in TAXONOMY_COURSE_SCOPES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "导入元数据分析课程范围无效")
    return scope


async def freeze_metadata_analysis(
    db,
    course_scope: str | None,
    *,
    subject: str = "math",
) -> dict:
    """null/缺失关闭；非数学学科显式传数学课程范围时报错；模型不可用冻结为不可用。"""
    if is_shanghai_rollout_subject(subject) or not is_math_subject(subject):
        if course_scope is not None:
            label = (
                shanghai_rollout_label(subject)
                if is_shanghai_rollout_subject(subject)
                else subject_zh_name(subject)
            )
            raise BusinessError(
                ErrorCode.METADATA_SCOPE_UNSUPPORTED,
                f"{label}导入暂不支持数学知识点与难度课程范围",
            )
        return disabled_selection()
    if course_scope is None:
        return disabled_selection()
    if course_scope not in TAXONOMY_COURSE_SCOPES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "元数据分析课程范围必须是高中必修或高中必修＋选择性必修")
    config = await freeze_run_models(db, {})
    result = {"schema": SCHEMA, "enabled": True, "course_scope": course_scope, "model_config": config}
    # 创建时安全开关关闭的请求不会在稍后开启开关后意外产生付费调用。
    if not settings.METADATA_ANALYSIS_ENABLED:
        result["creation_error"] = {"code": "metadata_config_disabled", "message": "创建导入时题目元数据分析功能未开启，请显式新建分析"}
    return result


async def describe_metadata_analysis(db, *, subject: str = "math") -> dict:
    """只读可用性；不初始化目录/流程配置，不探测网络，不泄露凭据。"""
    if not is_math_subject(subject):
        return {
            "available": False,
            "reason": f"{subject_zh_name(subject)}暂未开放数学知识点与难度分析；仍可正常导入",
            "scopes": [],
            "model_name": None,
            "review_model_name": None,
        }
    scopes = [
        {"value": "hs_required", "label": "高中必修"},
        {"value": "hs_required_plus_selective", "label": "高中必修＋选择性必修"},
    ]
    if not settings.METADATA_ANALYSIS_ENABLED:
        return {"available": False, "reason": "题目元数据分析功能未开启；仍可正常导入", "scopes": scopes, "model_name": None, "review_model_name": None}
    config = await freeze_run_models(db, {})
    model, review = config.get("model"), config.get("review_model")
    reason = None
    if not model:
        reason = "审核与分析模型尚未配置或不可用"
    elif not review:
        reason = "审核与分析模型的元数据复核配置不可用"
    if reason is None:
        try:
            seed = load_catalog_seed()
            catalog = await db.scalar(select(MetadataTaxonomyVersion).where(MetadataTaxonomyVersion.version_key == seed.version_key))
            if catalog is None or catalog.status != "published" or catalog.content_hash != seed.content_hash:
                reason = "知识点目录尚未发布或与当前目录不一致"
            rubric = await db.scalar(select(DifficultyRubric.id).where(DifficultyRubric.version_key.is_not(None), DifficultyRubric.is_published.is_(True)).limit(1))
            if rubric is None:
                reason = reason or "难度规则尚未发布"
        except BusinessError:
            reason = "元数据目录配置不可用"
    return {"available": reason is None, "reason": reason, "scopes": scopes, "model_name": (model or {}).get("model_name"), "review_model_name": (review or {}).get("model_name")}
