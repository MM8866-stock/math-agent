import pytest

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
