"""绑定参数响应投影的黄金向量生成器。

用法：`backend/.venv/bin/python tools/migration_parity/fixtures/build_binding_parameters.py > \
backend-java/src/test/resources/binding-parameters.json`

要复现的是 Python 的两步，顺序不能换：

1. `_response_parameters`：对话补全用途只保留 `QuestionSplitParameters` 的字段，其余用途原样透传。
2. 响应模型的 `QuestionEmbeddingParameters | QuestionSplitParameters` 智能并集：**取第一个能通过
   校验的成员**。两个模型都是 `extra="forbid"`，所以「键全在 embedding 字段集里且取值合法」就选
   embedding，否则退到 split；两个都不过就是校验错（Python 侧 500）。

因此这不是「按用途选模型」，而是「按过滤后的键值能不能过第一个模型」—— 同一个 purpose 下
`timeout_seconds=300` 给 embedding、`301` 给 split。
"""

import json
import sys
from datetime import datetime, timezone

sys.path.insert(0, 'backend')

from pydantic import ValidationError  # noqa: E402

from app.clients.split_constants import CHAT_PURPOSES  # noqa: E402
from app.schemas.settings import ModelBindingResponse, QuestionSplitParameters  # noqa: E402

CREATED = datetime(2026, 1, 1, tzinfo=timezone.utc)
PROVIDER = '5a000000-0000-0000-0000-000000000001'
BINDING = '5c000000-0000-0000-0000-000000000001'

CASES = [
    # 向量用途：不过滤，原样进并集。
    ('embedding_empty', 'question_embedding', {}),
    ('embedding_overrides', 'question_embedding', {'batch_size': 32, 'max_concurrency': 8}),
    ('embedding_extra_key', 'question_embedding', {'temperature': 0.5}),
    ('embedding_budget_below_input', 'question_embedding',
     {'batch_token_budget': 100, 'max_input_tokens': 8192}),
    ('embedding_unknown_key', 'question_embedding', {'nope': 1}),
    # 切题：先按 QuestionSplitParameters 的字段过滤，再进并集。
    ('split_empty_picks_embedding', 'question_split', {}),
    ('split_only_key_picks_split', 'question_split', {'temperature': 0.5}),
    ('split_mixed_filtered_to_split', 'question_split', {'temperature': 0.5, 'batch_size': 8}),
    ('split_shared_key_picks_embedding', 'question_split', {'timeout_seconds': 300}),
    ('split_shared_key_over_embedding_limit', 'question_split', {'timeout_seconds': 301}),
    ('split_shared_key_over_embedding_max', 'question_split', {'timeout_seconds': 600}),
    ('split_max_attempts_five', 'question_split', {'max_attempts': 5}),
    ('split_api_path_shared', 'question_split', {'api_path': '/chat/completions'}),
    ('split_int_temperature_coerced', 'question_split', {'temperature': 1}),
    ('split_top_p_only', 'question_extract_text', {'top_p': 0.9}),
    ('split_max_output_tokens_only', 'question_split', {'max_output_tokens': 1000}),
    ('split_response_format_text', 'question_layout',
     {'response_format': 'text', 'prompt_version': 'split-v1'}),
]


def filtered(purpose, parameters):
    """复刻 `_response_parameters`：对话补全用途只留 QuestionSplitParameters 的字段。"""
    if purpose not in CHAT_PURPOSES:
        return parameters
    return {key: value for key, value in parameters.items()
            if key in QuestionSplitParameters.model_fields}


def resolve(purpose, parameters):
    """先过滤再进并集；成功返回参数对象，失败返回 None。"""
    try:
        response = ModelBindingResponse(
            id=BINDING, purpose=purpose, provider_id=PROVIDER, model_name='fixture-model',
            parameters=filtered(purpose, parameters), config_version=1, status='draft',
            namespace_state='trusted', enabled=True, created_at=CREATED, updated_at=CREATED)
    except ValidationError:
        return None
    return response.model_dump(mode='json')['parameters']


vectors = []
for name, purpose, parameters in CASES:
    resolved = resolve(purpose, parameters)
    entry = dict(name=name, purpose=purpose, stored=parameters)
    if resolved is None:
        entry['error'] = 'validation'
    else:
        entry['resolved'] = resolved
        # 供 Java 侧断言选了哪个成员。
        entry['member'] = 'embedding' if 'vector_text_version' in resolved else 'split'
    vectors.append(entry)

json.dump({'cases': vectors}, sys.stdout, ensure_ascii=False, indent=2, sort_keys=False)
sys.stdout.write('\n')
