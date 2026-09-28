"""每次导入显式选择的审核方式；缺省永远保留人工门禁。"""

RULES_POLICY = "rules-v1"


def automatic_review_enabled(job: object) -> bool:
    inputs = getattr(job, "stage_inputs", None)
    return (
        isinstance(inputs, dict)
        and inputs.get("pipeline_version") == "mineru-region-v1"
        and inputs.get("review_mode") == "automatic"
    )
