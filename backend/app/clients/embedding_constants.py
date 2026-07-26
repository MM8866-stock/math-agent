"""向量模型、维度与绑定用途的唯一常量出处。

切换向量模型/维度是系统明确支持的操作（有完整 rebuild 机制），
此前这些值散落在 clients、settings、rebuilds 多处独立定义，
切换时漏改任何一处都会造成向量口径不一致。所有模块从这里引用。
"""

EMBEDDING_MODEL = "Qwen/Qwen3-Embedding-8B"
EMBEDDING_DIMENSION = 1024
QUESTION_EMBEDDING_PURPOSE = "question_embedding"
