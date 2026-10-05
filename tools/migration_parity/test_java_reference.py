"""Private reference HTTP bootstrap, never pytest or its destructive parent conftest."""
import json
import os
from pathlib import Path
import sys

# 宿主注入的模型密钥加密键。main() 会清空环境，所以只能在导入时先取出；参考进程没有它就会把
# 请求头一律解成空表，对照会变成「Java 有名字、Python 没名字」的假分歧。
MODEL_SECRET_ENCRYPTION_KEY = os.environ.get('MODEL_SECRET_ENCRYPTION_KEY', '')


def values(manifest, credentials):
    """按清单与凭证生成参考进程的环境变量字典，使用可锁的应用账号而非只读账号。"""
    from tools.migration_parity.test_env_policy import validate_manifest, require
    from tools.migration_parity.test_java_contract import application_credentials
    validate_manifest(manifest)
    require(manifest['format_version'] == 3)
    # 参考进程代表生产 app 行为：必须用可锁的应用账号，而不是 IT 的只读账号。
    application_credentials(credentials, manifest['run_id'])
    authority = 'test_java_app:' + credentials['password'] + '@pg:5432/questionbank_java_test'
    redis = manifest['redis']
    redis_url = 'redis://redis:6379/' + str(redis['db'])
    return dict(POSTGRES_USER='test_java_app', POSTGRES_PASSWORD=credentials['password'],
        POSTGRES_DB='questionbank_java_test', DATABASE_URL_ASYNC='postgresql+asyncpg://' + authority,
        DATABASE_URL_SYNC='postgresql+psycopg2://' + authority, REDIS_URL=redis_url,
        STORAGE_ROOT='/test-storage', JWT_SECRET=credentials['jwt_secret'], AUTH_BYPASS_FOR_TEST='0',
        ENV='test', MODEL_HUB_SPLIT_REDIS_URL=redis_url, MODEL_HUB_SPLIT_REDIS_PREFIX=redis['prefix'],
        MODEL_SECRET_ENCRYPTION_KEY=MODEL_SECRET_ENCRYPTION_KEY)


def main():
    """从 stdin 读清单与凭证，装配隔离配置后用 uvicorn 启动参考 API；失败只输出固定代码并返回 2。"""
    try:
        os.environ.clear()
        sys.path[:0] = ['/workspace', '/workspace/backend']
        from tools.migration_parity.test_env_policy import fields, require
        request = json.loads(sys.stdin.buffer.read(65537))
        fields(request, 'manifest credentials')
        configured = values(request['manifest'], request['credentials'])
        # 缺键就拒绝启动：宁可报错，也不产出「两侧都解不开」的假一致。
        require(MODEL_SECRET_ENCRYPTION_KEY.strip())
        require(Path('/.dockerenv').is_file())
        from app._isolated_settings import arm
        arm(configured, reference=True)
        os.environ.update(configured)
        from app.config import settings
        require(settings.POSTGRES_DB == 'questionbank_java_test')
        require(settings.DATABASE_URL_SYNC == configured['DATABASE_URL_SYNC'])
        require(not any(name.endswith('conftest') or name == 'pytest' for name in sys.modules))
        from app.main import app
        import uvicorn
        uvicorn.run(app, host='127.0.0.1', port=18003, log_level='critical', access_log=False)
    except Exception:
        print('TEST_JAVA_REFERENCE_REFUSED', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
