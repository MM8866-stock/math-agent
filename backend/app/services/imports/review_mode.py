"""每次导入显式选择的审核方式；缺省永远保留人工门禁。"""

RULES_POLICY = "rules-v1"


def recognition_requires_human(inputs: object) -> bool:
    """识别复核命名空间一旦存在即关闭自动批准，包括未知/损坏版本。"""
    return isinstance(inputs, dict) and ("recognition_review" in inputs or "reuse_policy" in inputs)


def automatic_review_enabled(job: object) -> bool:
    """判断任务是否为 MinerU 区域流水线的自动审核模式。"""
    inputs = getattr(job, "stage_inputs", None)
    return (
        isinstance(inputs, dict)
        and not recognition_requires_human(inputs)
        and inputs.get("pipeline_version") == "mineru-region-v1"
        and inputs.get("review_mode") == "automatic"
    )
