"""DOCX preprocessing for MinerU.

MinerU does not accept DOCX directly, so DOCX uploads are converted to PDF
with LibreOffice before the normal MinerU pipeline runs.
"""

import shutil
import subprocess
from pathlib import Path

from app.config import settings


class DocxConversionError(RuntimeError):
    """Raised when DOCX to PDF conversion cannot be completed."""


def _candidate_binaries() -> list[str]:
    # DOCX 兜底转换优先使用显式 LIBREOFFICE_PATH，其次尝试 PATH 和 Windows 常见安装路径。
    candidates: list[str] = []
    if settings.LIBREOFFICE_PATH:
        candidates.append(settings.LIBREOFFICE_PATH)

    for name in ("soffice", "libreoffice"):
        resolved = shutil.which(name)
        if resolved:
            candidates.append(resolved)

    candidates.extend(
        [
            r"C:\Program Files\LibreOffice\program\soffice.exe",
            r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        ]
    )
    seen: set[str] = set()
    return [item for item in candidates if not (item in seen or seen.add(item))]


def _find_libreoffice() -> str:
    for candidate in _candidate_binaries():
        path = Path(candidate)
        if path.exists() or shutil.which(candidate):
            return candidate
    raise DocxConversionError(
        "DOCX 转 PDF 需要安装 LibreOffice，或通过 LIBREOFFICE_PATH 配置 soffice 可执行文件路径。"
    )


def convert_docx_to_pdf(source_path: Path, output_dir: Path) -> Path:
    """Convert one DOCX file to PDF and return the generated PDF path."""
    # 只在 MinerU 原生 DOCX 解析疑似格式失败时调用；转换出的 PDF 会继续走同一套 MinerU 流水线。
    source_path = source_path.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    # 使用独立 LibreOffice profile，避免并发转换时共享用户配置导致锁冲突。
    profile_dir = output_dir / "lo-profile"
    profile_dir.mkdir(parents=True, exist_ok=True)

    executable = _find_libreoffice()
    command = [
        executable,
        f"-env:UserInstallation={profile_dir.resolve().as_uri()}",
        "--headless",
        "--convert-to",
        "pdf",
        "--outdir",
        str(output_dir),
        str(source_path),
    ]
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=settings.DOCX_CONVERSION_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        raise DocxConversionError("DOCX 转 PDF 超时，请检查文件复杂度或 LibreOffice 状态。") from exc
    except OSError as exc:
        raise DocxConversionError(f"无法启动 LibreOffice：{exc}") from exc

    if result.returncode != 0:
        message = (result.stderr or result.stdout or "").strip()
        raise DocxConversionError(f"DOCX 转 PDF 失败：{message or result.returncode}")

    # LibreOffice 通常按源文件名生成 PDF；若文件名被改写，则取输出目录最新 PDF 兜底。
    expected = output_dir / f"{source_path.stem}.pdf"
    if expected.exists():
        return expected

    generated = sorted(output_dir.glob("*.pdf"), key=lambda item: item.stat().st_mtime, reverse=True)
    if generated:
        return generated[0]

    message = (result.stderr or result.stdout or "").strip()
    raise DocxConversionError(f"DOCX 转 PDF 未生成 PDF 文件：{message}")
