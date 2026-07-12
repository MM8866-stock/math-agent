import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from app.config import Settings
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import validate_file, validate_file_metadata


def test_validate_file_accepts_docx():
    assert validate_file(b"PK\x03\x04fake docx bytes", "worksheet.docx") == ".docx"


def test_validate_file_accepts_pdf():
    assert validate_file(b"%PDF fake pdf bytes", "worksheet.pdf") == ".pdf"


def test_validate_file_metadata_accepts_streamed_header():
    assert validate_file_metadata(19, "worksheet.pdf", b"%PDF fake pdf bytes") == ".pdf"


def test_validate_file_metadata_rejects_mismatched_header():
    with pytest.raises(BusinessError) as exc_info:
        validate_file_metadata(18, "worksheet.pdf", b"\x89PNG fake bytes")

    assert exc_info.value.code == ErrorCode.MIME_MISMATCH


def test_model_secret_encryption_key_may_be_empty_in_development():
    configured = Settings(
        _env_file=None,
        ENV="development",
        MODEL_SECRET_ENCRYPTION_KEY="",
    )

    assert configured.MODEL_SECRET_ENCRYPTION_KEY == ""


def test_production_rejects_empty_model_secret_encryption_key():
    with pytest.raises(ValidationError, match="MODEL_SECRET_ENCRYPTION_KEY"):
        Settings(
            _env_file=None,
            ENV="production",
            JWT_SECRET="production-jwt-secret-at-least-64-bytes-long-1234567890",
            MODEL_SECRET_ENCRYPTION_KEY="",
        )


def test_model_secret_encrypts_roundtrip_and_masks_only_last_four():
    from app.services.secrets import decrypt_secret, encrypt_secret, mask_secret

    encryption_key = Fernet.generate_key().decode()
    ciphertext = encrypt_secret("sk-live-sensitive-1234", encryption_key=encryption_key)

    assert ciphertext != b"sk-live-sensitive-1234"
    assert decrypt_secret(ciphertext, encryption_key=encryption_key) == "sk-live-sensitive-1234"
    assert mask_secret("sk-live-sensitive-1234") == "****1234"


def test_model_secret_operations_reject_missing_or_invalid_keys():
    from app.services.secrets import ModelSecretConfigurationError, encrypt_secret

    with pytest.raises(ModelSecretConfigurationError, match="MODEL_SECRET_ENCRYPTION_KEY"):
        encrypt_secret("sk-live-sensitive-1234", encryption_key="")
    with pytest.raises(ModelSecretConfigurationError, match="MODEL_SECRET_ENCRYPTION_KEY"):
        encrypt_secret("sk-live-sensitive-1234", encryption_key="not-a-fernet-key")


def test_model_secret_decryption_rejects_a_different_key_without_leaking_plaintext():
    from app.services.secrets import (
        ModelSecretDecryptionError,
        decrypt_secret,
        encrypt_secret,
    )

    ciphertext = encrypt_secret(
        "sk-live-sensitive-1234",
        encryption_key=Fernet.generate_key().decode(),
    )

    with pytest.raises(ModelSecretDecryptionError) as exc_info:
        decrypt_secret(ciphertext, encryption_key=Fernet.generate_key().decode())

    assert "sk-live-sensitive-1234" not in str(exc_info.value)
