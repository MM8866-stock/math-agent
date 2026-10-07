"""模型服务密钥的加密、解密和展示掩码。"""

from dataclasses import dataclass

from cryptography.fernet import Fernet, InvalidToken

from app.config import settings


class ModelSecretConfigurationError(RuntimeError):
    """模型密钥加密配置缺失或格式无效。"""


class ModelSecretDecryptionError(RuntimeError):
    """模型密钥无法使用当前主密钥解密。"""


@dataclass(frozen=True)
class DecryptedModelSecret:
    """解密后的模型密钥：明文与是否需要轮换标记。"""
    plaintext: str
    needs_rotation: bool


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

    return decrypt_secret_with_rotation(
        ciphertext,
        encryption_key=encryption_key,
    ).plaintext


def decrypt_secret_with_rotation(
    ciphertext: bytes,
    *,
    encryption_key: str | None = None,
    previous_encryption_keys: list[str] | tuple[str, ...] | None = None,
) -> DecryptedModelSecret:
    """依次使用当前及历史 Fernet 密钥解密，并标记是否需要轮换。"""

    current_fernet = _build_fernet(encryption_key)
    try:
        plaintext = current_fernet.decrypt(ciphertext)
        return DecryptedModelSecret(
            plaintext=plaintext.decode(),
            needs_rotation=False,
        )
    except InvalidToken:
        pass

    configured_previous_keys = (
        settings.MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS
        if previous_encryption_keys is None
        else previous_encryption_keys
    )
    for previous_key in configured_previous_keys:
        try:
            plaintext = _build_fernet(previous_key).decrypt(ciphertext)
        except InvalidToken:
            continue
        return DecryptedModelSecret(
            plaintext=plaintext.decode(),
            needs_rotation=True,
        )
    raise ModelSecretDecryptionError(
        "Stored model secret cannot be decrypted with the configured keys"
    )


def mask_secret(secret: str) -> str:
    """仅展示密钥末四位。"""

    return f"****{secret[-4:]}"
