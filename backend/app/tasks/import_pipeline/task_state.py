"""ImportJob 调度状态的窄兼容导出。"""

from app.tasks.import_pipeline.dispatcher import STAGE_ORDER, next_stage

__all__ = ["STAGE_ORDER", "next_stage"]
