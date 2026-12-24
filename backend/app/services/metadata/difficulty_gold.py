"""用冻结题单和实验题面重建离线盲标页，不读预测或数据库。

在 backend 运行 python -m app.services.metadata.difficulty_gold --main 主工作树目录。
v1 的 60 个 ID 按分歧度排列，页面另行打乱。抽样依据留在实验目录。
"""

import argparse
from base64 import b64decode
from hashlib import sha256
import json
from pathlib import Path
from random import Random
import re
from uuid import UUID

from app.services.knowledge_research.corpus import ROOT
from app.services.knowledge_research.gold.build import katex_assets
from app.services.metadata.anchors import load_anchors
from app.services.metadata.catalog import SEED_DIR
from app.services.metadata.matrix import load_matrix_seed, matrix_snapshot
from app.services.metadata.prompts import ALLOWED_IMAGE_MIME_TYPES

MANIFEST = SEED_DIR / "difficulty_gold_v1.json"
SAMPLE = ROOT / ".runtime/reports/难度一致性_20261224/sample.json"
PAGE = ROOT / ".runtime/difficulty/难度金标_v1.html"


def load_manifest() -> list[str]:
    ids = json.loads(MANIFEST.read_bytes())
    if (
        not isinstance(ids, list)
        or len(ids) != 60
        or any(not isinstance(q, str) or str(UUID(q)) != q for q in ids)
        or len(set(ids)) != 60
    ):
        raise ValueError("金标题单须含 60 个不同的题目 UUID")
    if set(ids).intersection(str(a.question_id) for a in load_anchors(confirmed=True)):
        raise ValueError("金标题单与锚题重叠")
    return ids


def _math(text: str) -> str:
    # 部分原始答解未给独立的 LaTeX 片段添加定界符，仅补排版。
    if "$" in text or "\\(" in text or "\\[" in text:
        return text
    return re.sub(
        r"[a-zA-Z0-9=+\[\](), \\-]*\\[a-zA-Z][a-zA-Z0-9=+\[\](), \\-]*",
        lambda m: f"${m[0].strip()}$",
        text,
    )


def blind_row(entry: dict) -> dict:
    """仅返回展示所需字段，不向浏览器传递整条实验记录。"""
    q = entry["snapshot"]
    uid = q["question_id"]
    if entry["id"] != uid + "/whole" or not all(
        (q[field] or "").strip()
        for field in ("stem_text", "answer_text", "solution_text")
    ):
        raise ValueError(f"题目不匹配或题面、答解缺失 {uid}")
    images = entry["images"]
    for figure, url in zip(q["figures"], images, strict=True):
        mime = figure["mime_type"]
        prefix = f"data:{mime};base64,"
        if (
            figure["role"] != "stem"
            or mime not in ALLOWED_IMAGE_MIME_TYPES
            or not url.startswith(prefix)
            or sha256(b64decode(url[len(prefix) :], validate=True)).hexdigest()
            != figure["content_checksum"]
        ):
            raise ValueError(f"题图格式、位置或摘要不符 {uid}")
    options = (q["options_json"] or {}).get("options", [])
    return {
        "id": uid,
        "stem": q["stem_text"],
        "options": [{"label": o["label"], "text": o["text"]} for o in options],
        "images": images,
        "answer": _math(q["answer_text"]),
        "solution": _math(q["solution_text"]),
    }


def _place_images(row: dict, figures: list, layout: dict) -> None:
    # 原快照把选项图也记作题干图。只用离线核对过的图片摘要绑定，不能猜测图序。
    by_label = {
        layout["option_labels"][f["content_checksum"]]: i
        for i, f in enumerate(figures)
        if f["content_checksum"] in layout["option_labels"]
    }
    for option in row["options"]:
        if not option["text"].strip():
            if option["label"] not in by_label:
                raise ValueError(f"缺少已核对的图形选项 {row['id']}")
            option["imageIndex"] = by_label[option["label"]]
    if row["id"] in layout["folded_questions"]:
        row["foldImages"] = True


def build_rows(sample: Path) -> list[dict]:
    ids = load_manifest()
    pool = {}
    for entry in json.loads(sample.read_bytes()):
        if entry["layer"] not in ("高考", "模考"):
            continue
        uid = entry["id"].removesuffix("/whole")
        if uid in pool:
            raise ValueError("实验题目重复")
        pool[uid] = entry
    if len(pool) != 200 or not set(ids) <= pool.keys():
        raise ValueError("冻结清单与 200 题实验样本不匹配")
    if sum(pool[q]["layer"] == "高考" for q in ids) != 30:
        raise ValueError("高考与模考应各 30 题")
    Random(20261224).shuffle(ids)
    layout = json.loads(sample.with_name("金标配图_v1.json").read_bytes())
    rows = []
    for uid in ids:
        row = blind_row(pool[uid])
        _place_images(row, pool[uid]["snapshot"]["figures"], layout)
        rows.append(row)
    return rows


def render_page(rows: list[dict], main: Path) -> str:
    css, js, license_text = katex_assets(main)
    rubric = matrix_snapshot()
    for dim in load_matrix_seed().dimensions:
        rubric[dim.key]["focus"] = dim.focus
    anchors = [
        a.model_dump(exclude={"question_id"}) for a in load_anchors(confirmed=True)
    ]
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    assets = {"KATEX_CSS": css, "KATEX_JS": js + "\n/* " + license_text + " */"}
    for key, data in (("ROWS", rows), ("RUBRIC", rubric), ("ANCHORS", anchors)):
        assets[key + "_JSON"] = json.dumps(data, ensure_ascii=False).replace(
            "<", r"\u003c"
        )
    return re.sub(r"__([A-Z_]+)__", lambda m: assets[m[1]], template)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main", required=True, type=Path)
    parser.add_argument("--sample", default=SAMPLE, type=Path)
    args = parser.parse_args()
    html = render_page(build_rows(args.sample), args.main)
    PAGE.parent.mkdir(parents=True, exist_ok=True)
    PAGE.write_text(html, encoding="utf-8")
