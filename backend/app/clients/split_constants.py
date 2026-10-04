"""切题与裁剪大模型用途的唯一常量出处。

切题、裁剪 LLM 与题目向量共用 model_providers / model_bindings 两张表，靠
purpose 区分用途。向量切换需要重建全部向量；切题与裁剪模型只影响后续导入任务，
因此启用路径不触发任何重建，直接原子切换当前生效版本。

先裁题流水线的三个裁剪用途也都走对话补全，与切题共用同一套参数契约，但各自独立
启停：题目定位与视觉识别需要能接收图片的模型，逐题文本识别只需要文本模型。
"""

QUESTION_SPLIT_PURPOSE = "question_split"
LAYOUT_PURPOSE = "question_layout"
VISION_PURPOSE = "question_extract_vision"
TEXT_PURPOSE = "question_extract_text"
INDEPENDENT_PURPOSE = "question_recognize_independent"
COMPARE_PURPOSE = "question_recognition_compare"
RECHECK_PURPOSE = "question_recognition_recheck"
RECOGNITION_REVIEW_PURPOSES = (INDEPENDENT_PURPOSE, COMPARE_PURPOSE, RECHECK_PURPOSE)
RECOGNITION_IMAGE_PURPOSES = (INDEPENDENT_PURPOSE, RECHECK_PURPOSE)

# 先裁题流水线的三个用途：题目定位、视觉识别、逐题文本识别。
REGION_PURPOSES = (LAYOUT_PURPOSE, VISION_PURPOSE, TEXT_PURPOSE, *RECOGNITION_REVIEW_PURPOSES)

# 所有走对话补全的用途：参数快照、连接探测与启用路径都按这个集合分支。
CHAT_PURPOSES = (QUESTION_SPLIT_PURPOSE, *REGION_PURPOSES)

# 切题提示词口径版本：更换提示词结构时递增，便于审计定位历史切题结果。
SPLIT_PROMPT_VERSION = "split-v3"
