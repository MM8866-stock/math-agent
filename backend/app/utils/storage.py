"""Local file storage adapter — save/load/delete with UUID renaming."""

import shutil
import uuid
from pathlib import Path

from app.config import settings


def save_upload(file_content: bytes, original_name: str, subdir: str = "uploads") -> Path:
    """Save uploaded file content to disk with UUID naming.

    Args:
        file_content: Raw file bytes.
        original_name: Original filename (for extension extraction).
        subdir: Subdirectory under STORAGE_ROOT.

    Returns:
        Absolute path to the saved file.
    """
    # 存储层使用 UUID 文件名，既避免同名覆盖，也不让原始文件名参与磁盘路径。
    ext = Path(original_name).suffix.lower()
    new_name = f"{uuid.uuid4()}{ext}"
    dest_dir = settings.STORAGE_ROOT / subdir
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / new_name
    dest_path.write_bytes(file_content)
    return dest_path


def get_file_path(relative_path: str) -> Path:
    """Resolve a relative storage path to absolute."""
    # 数据库只保存相对路径，读取时统一收敛到 STORAGE_ROOT。
    return settings.STORAGE_ROOT / relative_path


def delete_file(file_path: Path) -> None:
    """Delete a file from disk (safe, no error if missing)."""
    if file_path.exists():
        file_path.unlink()


def delete_directory(dir_path: Path) -> None:
    """Delete an entire directory tree."""
    if dir_path.exists():
        shutil.rmtree(dir_path, ignore_errors=True)
