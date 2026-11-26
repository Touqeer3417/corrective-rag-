"""File-name sanitising and content validation (type, size, structure)."""
import io
import zipfile

import pytest

from app.core.exceptions import DocumentValidationError, PayloadTooLargeError, UnsupportedMediaTypeError
from app.core.security import (
    generate_secure_filename,
    get_safe_path,
    sanitize_filename,
    validate_file_size,
    validate_file_type,
    validate_magic_bytes,
)


@pytest.mark.parametrize(
    "raw, expected_fragment",
    [
        ("../../etc/passwd", "passwd"),
        ("..\\..\\windows\\system32\\evil.pdf", "evil.pdf"),
        ("/abs/path/report.pdf", "report.pdf"),
        (".hidden.txt", "hidden.txt"),
        ("na\x00me\x1f.txt", "name.txt"),
        ("CON.txt", "doc_CON.txt"),
    ],
)
def test_sanitize_filename_removes_traversal_and_control_chars(raw, expected_fragment):
    cleaned = sanitize_filename(raw)
    assert expected_fragment in cleaned
    assert "/" not in cleaned and "\\" not in cleaned and ".." not in cleaned and "\x00" not in cleaned


def test_secure_filename_is_unique_and_keeps_extension():
    a, b = generate_secure_filename("report.pdf"), generate_secure_filename("report.pdf")
    assert a != b and a.endswith("_report.pdf")


def test_safe_path_blocks_prefix_sibling(tmp_path):
    """The old ``str.startswith`` check accepted ``uploads_evil`` for base ``uploads``."""
    base = tmp_path / "uploads"
    base.mkdir()
    (tmp_path / "uploads_evil").mkdir()
    assert get_safe_path(str(base), "ok.txt").parent == base.resolve()
    with pytest.raises(DocumentValidationError):
        get_safe_path(str(base), "../uploads_evil/x.txt")


def test_extension_allow_list_and_mime_consistency(env):
    assert validate_file_type("a.PDF", "application/pdf") == "pdf"
    assert validate_file_type("a.txt", "application/octet-stream") == "txt"
    with pytest.raises(UnsupportedMediaTypeError):
        validate_file_type("evil.exe", "application/octet-stream")
    with pytest.raises(UnsupportedMediaTypeError):
        validate_file_type("a.txt", "application/pdf")  # declared type contradicts the extension


def test_size_limits(env):
    env(MAX_FILE_SIZE_MB="1")
    validate_file_size(1024)
    with pytest.raises(PayloadTooLargeError):
        validate_file_size(2 * 1024 * 1024)
    with pytest.raises(DocumentValidationError):
        validate_file_size(0)


def _write(tmp_path, name, data: bytes) -> str:
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


def _docx_bytes(members=None, payload=b"x") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in members or ["[Content_Types].xml", "word/document.xml"]:
            z.writestr(name, payload)
    return buf.getvalue()


def test_pdf_magic_bytes(tmp_path):
    validate_magic_bytes(_write(tmp_path, "a.pdf", b"%PDF-1.7\nrest"), "pdf")
    with pytest.raises(DocumentValidationError):
        validate_magic_bytes(_write(tmp_path, "b.pdf", b"MZ\x90\x00 this is an exe"), "pdf")


def test_docx_structure_and_zip_bomb(tmp_path, env):
    validate_magic_bytes(_write(tmp_path, "ok.docx", _docx_bytes()), "docx")
    with pytest.raises(DocumentValidationError):  # a zip, but not a docx
        validate_magic_bytes(_write(tmp_path, "zip.docx", _docx_bytes(members=["a.txt"])), "docx")
    with pytest.raises(DocumentValidationError):  # not even a zip
        validate_magic_bytes(_write(tmp_path, "fake.docx", b"PK\x03\x04garbage-not-a-zip"), "docx")
    bomb = _docx_bytes(payload=b"\x00" * (5 * 1024 * 1024))  # compresses ~1000:1
    with pytest.raises(DocumentValidationError):
        validate_magic_bytes(_write(tmp_path, "bomb.docx", bomb), "docx")


def test_text_files_must_be_text(tmp_path):
    validate_magic_bytes(_write(tmp_path, "ok.txt", "héllo wörld\n".encode()), "txt")
    with pytest.raises(DocumentValidationError):
        validate_magic_bytes(_write(tmp_path, "bin.txt", b"abc\x00\x01\x02def"), "txt")
    with pytest.raises(DocumentValidationError):
        validate_magic_bytes(_write(tmp_path, "latin.md", bytes(range(128, 256)) * 20), "md")
