"""本机准备内置视觉模型输入，不发请求、不拷贝教材。

用法：从 backend 执行 python -m scripts.render_textbook_contents 七册所在目录 新输出目录
输出目录请放在仓库外；其中仅有经核验的 12 张目录 PNG，不接受任意选页。
"""

import argparse
import json
from hashlib import sha256
from pathlib import Path

import pymupdf


_CATALOG = Path(__file__).resolve().parents[1] / "app/data/textbooks/sh_hs_math_v1.json"
# 只锁定核验过的 (册 ID → 原件摘要、总页数、目录页序)，不受标题排版、节点调整影响。
# 若教材换版，须重新核验各目录原页后再修改；切勿仅凭书签自动更新。
_MANIFEST_SHA256 = "0cd3e1fcb8a1b72d26ec66404331ffe3a9204f2ce801b5b93a4a353170b53244"
_MAX_SOURCE_BYTES = 64 * 1024 * 1024


def _sources() -> dict[str, tuple[str, int, list[int]]]:
    catalog = json.loads(_CATALOG.read_text(encoding="utf-8"))
    volumes = catalog["volumes"]
    sources = {
        v["id"]: (v["source_sha256"], v["page_count"], v["contents_pdf_pages"])
        for v in volumes
    }
    canonical = json.dumps(sources, sort_keys=True, separators=(",", ":")).encode()
    if (
        catalog["catalog_version"] != "sh-hs-math-v1"
        or len(volumes) != len(sources)
        or sha256(canonical).hexdigest() != _MANIFEST_SHA256
    ):
        raise ValueError("教材目录页授权清单不匹配")
    return sources


def render_contents(volume_id: str, source: bytes) -> dict[int, bytes]:
    """仅返回一册经核准的目录页序和无附加元数据的 RGB PNG。"""
    expected, count, pages = _sources()[volume_id]
    if len(source) > _MAX_SOURCE_BYTES or sha256(source).hexdigest() != expected:
        raise ValueError(f"{volume_id} 教材原件摘要不匹配")
    with pymupdf.open(stream=source, filetype="pdf") as document:
        if document.page_count != count:
            raise ValueError(f"{volume_id} 原件页数不匹配")
        return {
            n: document[n - 1].get_pixmap(
                matrix=pymupdf.Matrix(1.5, 1.5), colorspace=pymupdf.csRGB,
                alpha=False, annots=False,
            ).tobytes("png")
            for n in pages
        }


def collect_contents(source_dir: Path) -> dict[str, bytes]:
    # 所有原件都通过校验之后才创建新目录，避免复用夹杂正文、旧版或其他文件的目录。
    images: dict[str, bytes] = {}
    for volume_id in _sources():
        series, number = volume_id.split("-")
        title = "必修" if series == "required" else "选择性必修"
        source = source_dir / f"{title} 第{'一二三四'[int(number) - 1]}册.pdf"
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"{volume_id} 原件必须是本地普通文件")
        with source.open("rb") as stream:
            pages = render_contents(volume_id, stream.read(_MAX_SOURCE_BYTES + 1))
        for page_num, image in pages.items():
            images[f"{volume_id}_{page_num}.png"] = image
    return images


def prepare(source_dir: Path, output_dir: Path) -> None:
    images = collect_contents(source_dir)
    output_dir.mkdir(mode=0o700, exist_ok=False)
    for name, image in images.items():
        with (output_dir / name).open("xb") as stream:
            stream.write(image)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="只渲染沪教版七册教材目录页")
    parser.add_argument("source_dir", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    prepare(args.source_dir, args.output_dir)
