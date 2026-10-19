"""区分新 AI 审核策略与历史审核方式；无标记的旧任务不升级。"""

from app.services.imports.ai_review_config import ai_review_enabled, rule_assembly_enabled

RULES_POLICY = "rules-v1"


def recognition_requires_human(inputs: object) -> bool:
    """只有合法规则组装策略免除旧复用人工门禁；未知/损坏合同不降级。"""
    if rule_assembly_enabled(inputs):
        return False
    return isinstance(inputs, dict) and ("recognition_review" in inputs or "reuse_policy" in inputs)


def automatic_review_enabled(job: object) -> bool:
    """有效新策略支持 PDF/逐题自动审核；历史规则判据保持原样。"""
    inputs = getattr(job, "stage_inputs", None)
    if ai_review_enabled(inputs):
        return True
    return (
        isinstance(inputs, dict)
        and not recognition_requires_human(inputs)
        and inputs.get("pipeline_version") == "mineru-region-v1"
        and inputs.get("review_mode") == "automatic"
    )
