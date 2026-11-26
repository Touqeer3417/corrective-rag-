"""Security utilities for file handling and input validation."""
import os
import unicodedata
import uuid
import zipfile
from pathlib import Path
from typing import Optional

from app.config import get_settings
from app.core.constants import SUPPORTED_MIME_TYPES
from app.core.exceptions import DocumentValidationError, PayloadTooLargeError, UnsupportedMediaTypeError

# Windows reserved names
FORBIDDEN_NAMES = {
    "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5",
    "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5",
    "LPT6", "LPT7", "LPT8", "LPT9",
}

_DOCX_REQUIRED_MEMBERS = {"[Content_Types].xml", "word/document.xml"}
_MAX_ZIP_ENTRIES = 10_000
_MAX_COMPRESSION_RATIO = 200  # a legitimate DOCX is nowhere near this


def sanitize_filename(filename: str) -> str:
    """Sanitise a client supplied filename (path traversal, control chars, reserved names)."""
    filename = unicodedata.normalize("NFC", filename or "")
    filename = filename.replace("\\", "/")
    filename = os.path.basename(filename)
    forbidden = '<>:"/\\|?*' + "".join(chr(i) for i in range(32)) + "\x7f"
    for char in forbidden:
        filename = filename.replace(char, "")
    filename = filename.strip().lstrip(".")  # no hidden files / "..", no trailing spaces
    if Path(filename).stem.upper() in FORBIDDEN_NAMES:
        filename = f"doc_{filename}"
    if len(filename) > 200:
        ext = Path(filename).suffix[:16]
        filename = filename[: 200 - len(ext)] + ext
    return filename or "unnamed_document"


def generate_secure_filename(original_name: str) -> str:
    """A unique, safe stored name that keeps the (sanitised) original for readability."""
    return f"{uuid.uuid4().hex[:8]}_{sanitize_filename(original_name)}"


def get_extension(filename: str) -> str:
    return Path(filename).suffix.lower().lstrip(".")


def validate_file_type(filename: str, content_type: Optional[str] = None) -> str:
    """Validate by extension allow-list and (when declared) MIME consistency.

    Returns the extension, or raises ``UnsupportedMediaTypeError``.
    """
    settings = get_settings()
    ext = get_extension(filename)
    if ext not in settings.allowed_extensions:
        raise UnsupportedMediaTypeError(
            f"File type '.{ext}' is not allowed. Supported: {', '.join(settings.allowed_extensions)}"
        )
    if content_type and content_type != "application/octet-stream":
        declared = SUPPORTED_MIME_TYPES.get(content_type.split(";")[0].strip().lower())
        if declared and declared != ext:
            raise UnsupportedMediaTypeError("The file content type does not match its extension")
    return ext


def validate_file_size(file_size: int) -> None:
    settings = get_settings()
    if file_size <= 0:
        raise DocumentValidationError("The file is empty")
    if file_size > settings.max_file_size_bytes:
        raise PayloadTooLargeError(f"File exceeds the maximum size of {settings.max_file_size_mb} MB")


def _validate_docx(path: str) -> None:
    settings = get_settings()
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                raise DocumentValidationError("The DOCX archive contains too many entries")
            names = {i.filename for i in infos}
            if not _DOCX_REQUIRED_MEMBERS <= names:
                raise DocumentValidationError("File does not appear to be a valid DOCX document")
            total = sum(i.file_size for i in infos)
            if total > settings.max_docx_uncompressed_mb * 1024 * 1024:
                raise DocumentValidationError("The DOCX expands to an unreasonable size")
            packed = sum(i.compress_size for i in infos) or 1
            if total / packed > _MAX_COMPRESSION_RATIO:
                raise DocumentValidationError("The DOCX archive has a suspicious compression ratio")
            if any(i.filename.startswith(("/", "..")) or ".." in i.filename.split("/") for i in infos):
                raise DocumentValidationError("The DOCX archive contains unsafe paths")
    except zipfile.BadZipFile as exc:
        raise DocumentValidationError("File does not appear to be a valid DOCX document") from exc


def validate_magic_bytes(file_path: str, expected_ext: str) -> None:
    """Verify that the *content* matches the extension (never trust the name alone)."""
    try:
        with open(file_path, "rb") as f:
            head = f.read(8192)
    except OSError as exc:
        raise DocumentValidationError("The uploaded file could not be read") from exc

    if expected_ext == "pdf":
        if b"%PDF-" not in head[:1024]:
            raise DocumentValidationError("File does not appear to be a valid PDF")
    elif expected_ext == "docx":
        if not head.startswith(b"PK\x03\x04"):
            raise DocumentValidationError("File does not appear to be a valid DOCX document")
        _validate_docx(file_path)
    elif expected_ext in ("txt", "md"):
        if b"\x00" in head:
            raise DocumentValidationError("The file looks binary, not text")
        decoded = head.decode("utf-8", errors="replace")
        if decoded and decoded.count("�") / len(decoded) > 0.05:
            raise DocumentValidationError("The file is not valid UTF-8 text")


def validate_upload(filename: str, file_size: int, content_type: Optional[str] = None) -> str:
    """Name/size/type validation that needs no file content."""
    validate_file_size(file_size)
    return validate_file_type(filename, content_type)


def get_safe_path(upload_dir: str, secure_filename: str) -> Path:
    """Resolve ``secure_filename`` inside ``upload_dir`` or raise (path traversal guard).

    Uses ``is_relative_to``: the original ``str.startswith`` check accepted
    sibling directories that merely share a prefix (``uploads`` vs ``uploads_evil``).
    """
    base = Path(upload_dir).resolve()
    target = (base / secure_filename).resolve()
    if not target.is_relative_to(base):
        raise DocumentValidationError("Invalid file path")
    return target
