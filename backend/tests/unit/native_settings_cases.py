"""Native Settings cases, executed only in a fresh scratch subprocess by test_native_settings."""
import pytest
from cryptography.fernet import Fernet

TEST_JWT_SECRET = 'test-jwt-secret-at-least-64-bytes-long-for-all-hmac-algorithms-1234'


def test_weak_jwt_secret_rejected_in_production():
    """校验生产环境拒绝弱 JWT 密钥。"""
    from app.config import Settings, WEAK_JWT_SECRET
    with pytest.raises(ValueError) as exc_info:
        Settings(ENV='production', JWT_SECRET=WEAK_JWT_SECRET)
    assert 'JWT_SECRET' in str(exc_info.value)


@pytest.mark.parametrize('secret', ['', '   ', 'short-secret'], ids=['empty', 'whitespace', 'short'])
def test_empty_or_short_jwt_secret_rejected_in_production(secret):
    """校验生产环境拒绝空或过短的 JWT 密钥。"""
    from app.config import Settings
    with pytest.raises(ValueError) as exc_info:
        Settings(_env_file=None, ENV='production', JWT_SECRET=secret,
                 MODEL_SECRET_ENCRYPTION_KEY=Fernet.generate_key().decode())
    assert 'JWT_SECRET' in str(exc_info.value)


def test_weak_jwt_secret_allowed_in_development():
    """校验开发环境允许弱 JWT 密钥。"""
    from app.config import Settings, WEAK_JWT_SECRET
    development_settings = Settings(ENV='development', JWT_SECRET=WEAK_JWT_SECRET)
    assert development_settings.JWT_SECRET == WEAK_JWT_SECRET


def test_strong_jwt_secret_allowed_in_production():
    """校验生产环境接受强 JWT 密钥。"""
    from app.config import Settings
    production_settings = Settings(ENV='production', JWT_SECRET=TEST_JWT_SECRET,
                                   MODEL_SECRET_ENCRYPTION_KEY=Fernet.generate_key().decode())
    assert production_settings.JWT_SECRET == TEST_JWT_SECRET


def test_settings_accept_complete_native_env_without_extra_fields(tmp_path, monkeypatch):
    """校验完整的原生环境变量可被加载且无多余字段。"""
    from app.config import Settings
    for key in ('POSTGRES_USER', 'POSTGRES_PASSWORD', 'POSTGRES_DB', 'DATABASE_URL_ASYNC',
                'DATABASE_URL_SYNC', 'REDIS_URL', 'AUTH_BYPASS_FOR_TEST', 'MINERU_TOKEN',
                'SILICONFLOW_API_KEY', 'LLM_ANALYZER_API_KEY', 'MODEL_SECRET_ENCRYPTION_KEY'):
        monkeypatch.delenv(key, raising=False)
    env_path = tmp_path / '.env'
    env_path.write_text(
        'POSTGRES_USER=postgres\nPOSTGRES_PASSWORD=fixture-password\nPOSTGRES_DB=questionbank\n'
        'DATABASE_URL_ASYNC=postgresql+asyncpg://postgres:fixture-password@127.0.0.1:5432/questionbank\n'
        'DATABASE_URL_SYNC=postgresql+psycopg2://postgres:fixture-password@127.0.0.1:5432/questionbank\n'
        'REDIS_URL=redis://127.0.0.1:6379/0\nAUTH_BYPASS_FOR_TEST=1\n'
        'MINERU_TOKEN=fixture-mineru\nSILICONFLOW_API_KEY=fixture-siliconflow\n'
        'LLM_ANALYZER_API_KEY=fixture-siliconflow\n'
        f'MODEL_SECRET_ENCRYPTION_KEY={Fernet.generate_key().decode()}\n', encoding='utf-8')
    native_settings = Settings(_env_file=env_path)
    assert native_settings.POSTGRES_USER == 'postgres'
    assert native_settings.POSTGRES_PASSWORD == 'fixture-password'
    assert native_settings.POSTGRES_DB == 'questionbank'
    assert native_settings.AUTH_BYPASS_FOR_TEST == '1'
    assert native_settings.SILICONFLOW_API_KEY == 'fixture-siliconflow'


def test_settings_still_reject_unknown_env_keys(tmp_path):
    """校验未知的环境变量键仍被拒绝。"""
    from app.config import Settings
    env_path = tmp_path / '.env'
    env_path.write_text('MISSPELLED_DATABASE_SETTING=value\n', encoding='utf-8')
    with pytest.raises(ValueError):
        Settings(_env_file=env_path)
