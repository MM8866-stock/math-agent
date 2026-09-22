"""切题大模型用途与默认参数的唯一常量出处。

切题 LLM 与题目向量共用 model_providers / model_bindings 两张表，靠
purpose 区分用途。向量切换需要重建全部向量，切题模型只影响后续导入任务，
因此启用路径不触发任何重建，直接原子切换当前生效版本。
"""

QUESTION_SPLIT_PURPOSE = "question_split"

# 切题提示词口径版本：更换提示词结构时递增，便于审计定位历史切题结果。
SPLIT_PROMPT_VERSION = "split-v3"
