"""向量模型、维度与绑定用途的唯一常量出处。

此前这些值散落在 clients、settings、models 多处独立定义，切换时漏改
任何一处都会造成向量口径不一致。所有模块从这里引用。同维度模型切换
可通过 rebuild 重建数据；维度变化还必须先用 Alembic 迁移 pgvector 列类型
和数据库约束，rebuild 本身不负责修改表结构。
"""

EMBEDDING_MODEL = "Qwen/Qwen3-Embedding-8B"
EMBEDDING_DIMENSION = 1024
QUESTION_EMBEDDING_PURPOSE = "question_embedding"
