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
REVIEW_PURPOSE = "question_review"
# 历史三用途供旧任务冻结加载与展示；统一审核用途不参与旧继承循环。
RECOGNITION_REVIEW_PURPOSES = (INDEPENDENT_PURPOSE, COMPARE_PURPOSE, RECHECK_PURPOSE)
RECOGNITION_IMAGE_PURPOSES = (INDEPENDENT_PURPOSE, RECHECK_PURPOSE, REVIEW_PURPOSE)

# 先裁题流水线的三个用途：题目定位、视觉识别、逐题文本识别。
REGION_PURPOSES = (LAYOUT_PURPOSE, VISION_PURPOSE, TEXT_PURPOSE, *RECOGNITION_REVIEW_PURPOSES)

# 所有走对话补全的用途：参数快照、连接探测与启用路径都按这个集合分支。
CHAT_PURPOSES = (QUESTION_SPLIT_PURPOSE, *REGION_PURPOSES)

# 题库元数据分析的两个用途：首轮分析与定向复核，只走生产对话补全通道。
METADATA_ANALYZE_PURPOSE = "metadata_analyze"
METADATA_REVIEW_PURPOSE = "metadata_review"
METADATA_PURPOSES = (METADATA_ANALYZE_PURPOSE, METADATA_REVIEW_PURPOSE)

# 所有走对话补全通道的用途（切题/裁剪 + 元数据分析 + 独立审核）：参数快照、
# 连接探测、草稿与启用路径按这个集合分支；切题专用逻辑仍只看 CHAT_PURPOSES。
# 新用途追加到尾部，保持以该顺序派生的历史流程策略咨询锁不变。
QUESTION_ENRICHMENT_PURPOSE = "question_enrichment"
QUESTION_RETRIEVAL_EMBEDDING_PURPOSE = "question_retrieval_embedding"
CHAT_CHANNEL_PURPOSES = (*CHAT_PURPOSES, *METADATA_PURPOSES, REVIEW_PURPOSE, QUESTION_ENRICHMENT_PURPOSE)

# 元数据提示词口径版本：更换提示词结构或目录注入方式时递增。
METADATA_PROMPT_VERSION = "metadata-v1"

# 切题提示词口径版本：更换提示词结构时递增，便于审计定位历史切题结果。
SPLIT_PROMPT_VERSION = "split-v3"
