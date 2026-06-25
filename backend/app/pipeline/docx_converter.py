"""DOCX 导入前置转换工具。

MinerU 不能直接稳定处理 DOCX，因此 DOCX 上传后会先通过 LibreOffice 转成 PDF，
再继续走普通 MinerU 解析流水线。
"""

import shutil
import subprocess
from pathlib import Path

from app.config import settings


class DocxConversionError(RuntimeError):
    """DOCX 转 PDF 无法完成时抛出的异常。"""


def _candidate_binaries() -> list[str]:
    """收集可尝试的 LibreOffice 可执行文件路径。

    返回:
    按优先级去重后的 soffice 或 libreoffice 候选路径列表。
    """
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
    """查找可用的 LibreOffice 可执行文件。

    返回:
    可直接传给 subprocess 的可执行文件路径或命令名。

    异常:
    DocxConversionError: 没有找到可用的 LibreOffice。
    """
    for candidate in _candidate_binaries():
        path = Path(candidate)
        if path.exists() or shutil.which(candidate):
            return candidate
    raise DocxConversionError(
        "DOCX 转 PDF 需要安装 LibreOffice，或通过 LIBREOFFICE_PATH 配置 soffice 可执行文件路径。"
    )


def convert_docx_to_pdf(source_path: Path, output_dir: Path) -> Path:
    """把单个 DOCX 文件转换成 PDF。

    参数:
    source_path: 原始 DOCX 文件路径。
    output_dir: 转换产物输出目录。

    返回:
    生成的 PDF 文件路径。

    异常:
    DocxConversionError: LibreOffice 不可用、转换超时、返回失败或未生成 PDF。
    """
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
