"""出站操作路径与凭据校验的黄金向量生成器。

用法：`backend/.venv/bin/python tools/migration_parity/fixtures/build_provider_operations.py > \
backend-java/src/test/resources/provider-operations.json`

覆盖 `validate_operation_path`、`target_reference`、`reference_target_id` 与
`validate_credential` 的公开路径分支。部署目标（`target://`）不在模型提供方路由的可达面上，
不生成向量，Java 侧对应位置显式拒绝而不是静默放行。
"""

import json
import sys

sys.path.insert(0, 'backend')

from app.clients.provider_targets import (  # noqa: E402
    reference_target_id, target_reference, validate_credential, validate_operation_path,
)

OPERATIONS = ['models', 'embedding', 'chat', 'unknown', '', 'MODELS', 'models ']
API_PATHS = [None, '/models', '/embeddings', '/chat/completions', '/other', '']

TARGET_IDS = ['abc', 'a', 'a-b_c', 'A', 'a' * 64, 'a' * 65, '-lead', 'trail-', 'has space',
              'dot.id', '', 'target://abc']

REFERENCES = ['https://api.example.com/v1', 'target://abc', 'target://A', 'target://', 'target://a/b']

CREDENTIALS = ['sk-abc', '', '   ', 'with\nnewline', 'with\x7fdel', 'normal-key-123']


def outcome(call):
    """跑一次并返回 {'ok': 结果} 或 {'error': True}。"""
    try:
        return {'ok': call()}
    except Exception:
        return {'error': True}


vectors = {
    'operation_paths': [
        dict(operation=op, api_path=path, **outcome(lambda o=op, p=path: validate_operation_path(o, p)))
        for op in OPERATIONS for path in API_PATHS
    ],
    'target_references': [dict(target_id=value, **outcome(lambda v=value: target_reference(v)))
                          for value in TARGET_IDS],
    'reference_ids': [dict(reference=value, **outcome(lambda v=value: reference_target_id(v)))
                      for value in REFERENCES],
    # 凭据校验只覆盖公开路径：非部署目标引用一律要求非空凭据。
    'credentials': [dict(credential=value, **outcome(lambda v=value: validate_credential('https://api.example.com', v)))
                    for value in CREDENTIALS],
}
json.dump(vectors, sys.stdout, ensure_ascii=False, indent=2, sort_keys=False)
sys.stdout.write('\n')
