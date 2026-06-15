from app.utils.security import validate_file


def test_validate_file_accepts_docx():
    assert validate_file(b"PK\x03\x04fake docx bytes", "worksheet.docx") == ".docx"


def test_validate_file_accepts_pdf():
    assert validate_file(b"%PDF fake pdf bytes", "worksheet.pdf") == ".pdf"
