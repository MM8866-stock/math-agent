"""模型服务密钥的加密、解密和展示掩码。"""

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings


class ModelSecretConfigurationError(RuntimeError):
    """模型密钥加密配置缺失或格式无效。"""


class ModelSecretDecryptionError(RuntimeError):
    """模型密钥无法使用当前主密钥解密。"""


def _build_fernet(encryption_key: str | None) -> Fernet:
    configured_key = (
        settings.MODEL_SECRET_ENCRYPTION_KEY
        if encryption_key is None
        else encryption_key
    )
    if not configured_key.strip():
        raise ModelSecretConfigurationError(
            "MODEL_SECRET_ENCRYPTION_KEY is required for model secret operations"
        )
    try:
        return Fernet(configured_key.encode())
    except (TypeError, ValueError) as exc:
        raise ModelSecretConfigurationError(
            "MODEL_SECRET_ENCRYPTION_KEY must be a valid Fernet key"
        ) from exc


def encrypt_secret(secret: str, *, encryption_key: str | None = None) -> bytes:
    """使用 Fernet 加密明文密钥。"""

    return _build_fernet(encryption_key).encrypt(secret.encode())


def decrypt_secret(ciphertext: bytes, *, encryption_key: str | None = None) -> str:
    """使用 Fernet 解密数据库密文。"""

    try:
        plaintext = _build_fernet(encryption_key).decrypt(ciphertext)
    except InvalidToken as exc:
        raise ModelSecretDecryptionError(
            "Stored model secret cannot be decrypted with the configured key"
        ) from exc
    return plaintext.decode()


def mask_secret(secret: str) -> str:
    """仅展示密钥末四位。"""

    return f"****{secret[-4:]}"
