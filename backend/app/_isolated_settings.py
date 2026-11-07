"""Process-local bootstrap context, deliberately not an environment switch.

Only the trusted bootstrap arms this in a fresh dedicated worker. This is not a
security boundary against arbitrary Python code executing in the same process.
The context cannot be reset: later Settings() must not fall back to host dotenv.
"""
import sys
from types import MappingProxyType

_VALUES = None
REQUIRED = frozenset({
    'POSTGRES_USER', 'POSTGRES_PASSWORD', 'POSTGRES_DB', 'DATABASE_URL_ASYNC',
    'DATABASE_URL_SYNC', 'REDIS_URL', 'STORAGE_ROOT', 'JWT_SECRET',
    'AUTH_BYPASS_FOR_TEST', 'ENV', 'MODEL_HUB_SPLIT_REDIS_URL',
    'MODEL_HUB_SPLIT_REDIS_PREFIX',
})
# 唯一允许额外携带的引导项：只有需要解模型密钥的参考进程会带上它。其余键仍然闭合，
# 宿主配置不得借「多给一项」混进来。
OPTIONAL = frozenset({'MODEL_SECRET_ENCRYPTION_KEY'})


def arm(values, *, reference=False):
    """在 app.config 尚未导入前校验并冻结完整引导配置，不满足任一约束即抛 RuntimeError。"""
    global _VALUES
    if (_VALUES is not None or 'app.config' in sys.modules or
            type(values) is not dict or set(values) - OPTIONAL != REQUIRED or
            not all(type(value) is str and value for value in values.values()) or
            values['POSTGRES_DB'] != ('questionbank_java_test' if reference else 'questionbank') or
            values['AUTH_BYPASS_FOR_TEST'] != '0' or values['ENV'] != 'test'):
        raise RuntimeError('TEST_BOOTSTRAP_CONTEXT')
    if reference:
        # 参考进程代表生产 app 行为：必须用生产等价的可锁应用账号；只读账号只留给
        # IT 自身的验证连接、前后快照与零写读回，不得作为参考进程的连接。
        authority = 'test_java_app:' + values['POSTGRES_PASSWORD'] + '@pg:5432/questionbank_java_test'
        if (values['POSTGRES_USER'] != 'test_java_app' or
                values['DATABASE_URL_SYNC'] != 'postgresql+psycopg2://' + authority or
                values['DATABASE_URL_ASYNC'] != 'postgresql+asyncpg://' + authority):
            raise RuntimeError('TEST_BOOTSTRAP_CONTEXT')
    _VALUES = MappingProxyType(dict(values))


def arm_e2e(values):
    """Freeze only the exact trusted E2E bootstrap mapping, before any app import.

    This is a process-local bootstrap seam, NOT an env-selected configuration
    mode. Standalone callers cannot arm it without the supervisor context.
    """
    global _VALUES
    from e2e_backend import require_backend_context, _settings
    grant = require_backend_context()
    if (_VALUES is not None or 'app.config' in sys.modules or
            type(values) is not dict or values != _settings(grant)):
        raise RuntimeError('E2E_BOOTSTRAP_CONTEXT')
    _VALUES = MappingProxyType(dict(values))


def current():
    """返回已冻结的引导配置；未被 arm 时返回 None。"""
    return _VALUES
