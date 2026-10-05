"""模型清单解析的黄金向量生成器。

用法：`backend/.venv/bin/python tools/migration_parity/fixtures/build_model_list.py > \
backend-java/src/test/resources/model-list.json`

覆盖 `_parse_model_list` 与 `_models_path`：上游形状千差万别（OpenAI 兼容的 {data:[…]}、
部分自建网关的 {models:[…]}、还有直接给字符串数组的），去重按首次出现、顺序保留、
超出上限即截断。这些都必须逐值对齐。
"""

import json
import sys

sys.path.insert(0, 'backend')

from app.services.settings.model_providers import _models_path, _parse_model_list  # noqa: E402

PAYLOADS = [
    {'data': [{'id': 'a'}, {'id': 'b'}]},
    {'models': [{'name': 'x'}, {'model': 'y'}]},
    [{'id': 'a'}, {'id': 'b'}],
    ['s1', 's2'],
    {'data': ['s1', {'id': 's2', 'owned_by': 'org'}]},
    {'data': [{'id': 'dup'}, {'id': 'dup'}, {'id': 'other'}]},
    {'data': [{'id': '  padded  '}, {'id': ''}, {'id': 'ok'}]},
    {'data': [{'id': 'a', 'owned_by': '  org  '}, {'id': 'b', 'owned_by': ''}]},
    {'data': [{'id': 'a'}, 'raw', 42, None, {'nope': 1}]},
    {'data': []},
    {'models': 'not-a-list'},
    {},
    [],
    None,
    'a-string',
    {'data': [{'id': 'a'}] * 600},
    {'data': [{'id': 'm%d' % i} for i in range(600)]},
]


def as_dict(model):
    """ProviderModelInfo 可能是 dataclass 或 pydantic 模型，两种都转成普通字典。"""
    if hasattr(model, 'model_dump'):
        return model.model_dump()
    return {'id': model.id, 'owned_by': model.owned_by}


def outcome(call):
    """跑一次并返回 {'ok': 结果} 或 {'error': True}。"""
    try:
        return {'ok': call()}
    except Exception:
        return {'error': True}


cases = []
for payload in PAYLOADS:
    parsed = outcome(lambda p=payload: [as_dict(m) for m in _parse_model_list(p, max_items=500)[0]])
    entry = dict(payload=payload, parsed=parsed)
    if 'ok' in parsed:
        entry['truncated'] = _parse_model_list(payload, max_items=500)[1]
        entry['ids'] = [m['id'] for m in parsed['ok']]
    cases.append(entry)

paths = [dict(api_style=style, api_key='k', path=_models_path(style, 'k'))
         for style in ('chat_completions', 'responses', 'anthropic_messages',
                       'google_generative_ai')]

json.dump({'cases': cases, 'paths': paths}, sys.stdout, ensure_ascii=False, indent=2, sort_keys=False)
sys.stdout.write('\n')
