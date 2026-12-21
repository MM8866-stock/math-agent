"""从主树的研究快照和只读题库构建独立盲标页。

在当前树 backend 目录运行
python -B -m app.services.knowledge_research.gold.build --main /path/to/MathAgent
首次冻结或有意更新样本时加 --freeze。默认复算并核对已提交清单。
"""

import argparse
from base64 import b64encode
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import random
import re

from dotenv import dotenv_values
from sqlalchemy import create_engine, text

from app.services.metadata.matrix import load_matrix_seed
from ..catalog import DATA, load_s5b
from ..corpus import ROOT
from .sample import GRADES, FIELDS, MANIFEST, SEED, candidates, rows, s7_dir, sample

OUT = ROOT / ".runtime/gold/单调性_v1"


def data_url(content, mime):
    return f"data:{mime};base64," + b64encode(content).decode("ascii")


def materials(main, selected):
    """只取清单题，核对快照与正式题、配图文件。事务退出时回滚。"""
    engine = create_engine(
        dotenv_values(main / "backend/.env")["DATABASE_URL_SYNC"],
        connect_args={"options": "-c default_transaction_read_only=on"},
    )
    args = {"ids": [x["题目ID"] for x in selected]}
    with engine.connect() as db:
        db.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if db.exec_driver_sql("SHOW transaction_read_only").scalar_one() != "on":
            raise RuntimeError("需只读事务")
        live = {
            r["id"]: r
            for r in db.execute(
                text("""
            SELECT q.id::text, q.stem_text,q.options_json,q.answer_text,q.solution_text,q.figures,
                   a.difficulty_label, q.difficulty_applicability, a.source
            FROM questions q LEFT JOIN question_metadata_assessments a
              ON a.id=q.current_difficulty_assessment_id AND a.question_id=q.id
            WHERE q.id=ANY(CAST(:ids AS uuid[])) AND q.merged_into_id IS NULL
        """),
                args,
            ).mappings()
        }
        files = {
            str(r["artifact_id"]): r
            for r in db.execute(
                text("""
            SELECT ref.artifact_id,f.storage_key,f.mime_type,f.sha256 FROM question_figure_references ref
            JOIN processing_artifacts a ON ref.artifact_id=a.id JOIN files f ON f.id=a.file_id
            WHERE ref.question_id=ANY(CAST(:ids AS uuid[]))
        """),
                args,
            ).mappings()
        }
    storage = (main / "backend/storage").resolve()
    for x in selected:
        q = x["question"]
        row = live.get(x["题目ID"])
        if not row or any(
            q[k] != row[k] for k in ("stem_text", "options_json", "figures")
        ):
            raise ValueError(f"题面已变或已合并 #{x['题库号']}")
        if not row["answer_text"] or not row["solution_text"]:
            raise ValueError(f"答解缺失 #{x['题库号']}")
        pred = x["prediction"]
        if (
            row["difficulty_applicability"] == "current"
            and row["source"] == "model"
            and row["difficulty_label"] in GRADES
        ):
            if x["小问"] == "whole":
                pred.update(
                    difficulty=row["difficulty_label"], difficulty_source="库内模型"
                )
            else:
                pred["whole_difficulty"] = row["difficulty_label"]
        images = []
        for ref in q["figures"] or []:
            f = files[ref["artifact_id"]]
            path = (storage / f["storage_key"]).resolve()
            if not path.is_relative_to(storage) or f["mime_type"] not in {
                "image/png",
                "image/jpeg",
                "image/webp",
                "image/gif",
            }:
                raise ValueError("无效题图")
            content = path.read_bytes()
            if sha256(content).hexdigest() != f["sha256"]:
                raise ValueError("题图摘要不一致")
            images.append(
                dict(
                    role=ref["role"],
                    option=ref.get("option_label"),
                    src=data_url(content, f["mime_type"]),
                )
            )
        raw = q["options_json"] or []
        if isinstance(raw, dict):
            raw = raw["options"]
        options = [
            dict(label=chr(i + 65), text=v)
            if isinstance(v, str)
            else dict(label=v["label"], text=v["text"])
            for i, v in enumerate(raw)
        ]
        # 严格白名单，绝不序列化含分层、来源、推荐或处理记录的原始对象。
        x["public"] = dict(
            id=x["题目ID"] + "/" + x["小问"],
            part=x["小问"],
            stem=q["stem_text"],
            options=options,
            images=images,
            answer=row["answer_text"],
            solution=row["solution_text"],
        )


def manifest(selected):
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, FIELDS, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(sorted(selected, key=lambda x: x["题目ID"]))
    return buf.getvalue()


def rubric():
    old = json.loads((DATA.parent / "metadata/high_school_rubric_v1.json").read_text())
    dims = {d["key"]: d for d in old["dimensions"]}
    seed = load_matrix_seed()
    return dict(
        grades=seed.source_manifest["labels"],
        dimensions=[
            dict(
                name=d.name,
                focus=d.focus,
                levels=[v.description for v in d.levels],
                detail=[v["description"] for v in dims[key]["levels"]],
            )
            for d, key in zip(
                seed.dimensions,
                ("knowledge_span", "computation_load", "condition_transform"),
                strict=True,
            )
        ],
    )


def template(main):
    dist = main / "frontend/node_modules/katex/dist"

    def font(m):
        return (
            "src:url("
            + data_url((dist / m[1]).read_bytes(), "font/woff2")
            + ') format("woff2")'
        )

    css = re.sub(
        r"src:url\((fonts/[^)]+\.woff2)\)[^}]*",
        font,
        (dist / "katex.min.css").read_text(),
    )
    js = "\n".join(
        (dist / f).read_text() for f in ("katex.min.js", "contrib/auto-render.min.js")
    )
    return (
        Path(__file__)
        .with_name("page.html")
        .read_text()
        .replace("/*KATEX_CSS*/", css)
        .replace("/*KATEX_JS*/", js)
        .replace(
            "<!--LICENSE-->", "<!--" + (dist.parent / "LICENSE").read_text() + "-->"
        )
    )


def generate(main, selected, catalog):
    root = main / ".runtime/reports"
    types = [
        dict(code=t["编号"], branch=t["教学分支"], name=t["研究项"], note=t["判别依据"])
        for t in rows(s7_dir(root).parent / "函数单调性14项考频研究清单.csv")
    ]
    if [t["code"] for t in types] != [f"M{i:02}" for i in range(1, 15)]:
        raise ValueError("清单不完整")
    families = [
        dict(
            code=f["family_id"],
            name=f["canonical_name"],
            topic=f["topic"],
            aliases=f["handout_aliases"],
        )
        for f in catalog
    ]
    html = template(main)
    OUT.mkdir(parents=True, exist_ok=True)
    for i, name in enumerate(("初标", "复标")):
        items = [x["public"] for x in selected if not i or x["复标"]]
        random.Random(SEED + 1 + i).shuffle(items)
        payload = dict(
            name=name, items=items, types=types, families=families, rubric=rubric()
        )
        data = json.dumps(payload, ensure_ascii=False).replace("<", r"\u003c")
        (OUT / f"{name}.html").write_text(html.replace("/*DATA*/", data))
    ai = {
        x["public"]["id"]: {
            **x["prediction"],
            "family_source": "S5-B 288 族题干规则离线重放（recommend_14m）",
        }
        for x in selected
    }
    (OUT / "predictions.json").write_text(json.dumps(ai, ensure_ascii=False, indent=2))
    with (OUT / "难度缺口.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["题库号", "小问", "题目ID", "仅供核对的整题档"])
        writer.writerows(
            [
                x["题库号"],
                x["小问"],
                x["题目ID"],
                x["prediction"].get("whole_difficulty"),
            ]
            for x in selected
            if not x["prediction"]["difficulty"]
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main", type=Path, required=True)
    parser.add_argument(
        "--freeze", action="store_true", help="更新版本库内的纯 ID 清单"
    )
    args = parser.parse_args()
    reports = args.main / ".runtime/reports"
    catalog = load_s5b()[1]
    selected = sample(
        candidates(reports, catalog),
        rows(reports / "上海高三知识体系P0_20261218/重放1/近重复待核.csv"),
    )
    content = manifest(selected)
    if not args.freeze and MANIFEST.read_text() != content:
        raise ValueError("样本重放与清单不一致")
    materials(args.main, selected)
    generate(args.main, selected, catalog)
    if args.freeze:
        MANIFEST.write_text(content)


if __name__ == "__main__":
    main()
