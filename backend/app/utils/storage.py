"""本地文件存储适配器。"""

import shutil
import uuid
from pathlib import Path

from app.config import settings


def save_upload(file_content: bytes, original_name: str, subdir: str = "uploads") -> Path:
    """把上传文件保存到本地存储目录。

    参数:
        file_content: 上传文件的原始字节。
        original_name: 原始文件名，用于提取扩展名。
        subdir: 存储根目录下的子目录。

    返回:
        保存后的绝对路径。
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
    """把数据库中的相对存储路径解析为绝对路径。

    参数:
        relative_path: 相对 STORAGE_ROOT 的路径。

    返回:
        本机绝对路径。
    """
    # 数据库只保存相对路径，读取时统一收敛到 STORAGE_ROOT。
    return settings.STORAGE_ROOT / relative_path


def delete_file(file_path: Path) -> None:
    """删除本地文件，文件不存在时不报错。

    参数:
        file_path: 要删除的本地文件路径。
    """
    if file_path.exists():
        file_path.unlink()


def delete_directory(dir_path: Path) -> None:
    """删除本地目录树。

    参数:
        dir_path: 要删除的目录路径。
    """
    if dir_path.exists():
        shutil.rmtree(dir_path, ignore_errors=True)
