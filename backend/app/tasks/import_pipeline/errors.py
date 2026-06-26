"""导入流水线内部异常类型。"""


class PipelineCanceled(Exception):
    """导入流水线被用户取消时使用的内部控制异常。"""

    pass


class LlmSplitPipelineError(RuntimeError):
    """大模型切题阶段失败时抛出的业务流水线异常。"""

    pass


class LlmClassificationPipelineError(RuntimeError):
    """大模型分类阶段失败时抛出的业务流水线异常。"""

    pass
