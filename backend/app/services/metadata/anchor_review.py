"""从只读题库生成确认页。在 backend 运行 python -m app.services.metadata.anchor_review --main 主树目录。"""

import argparse
import json
from hashlib import sha256
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import create_engine, text

from app.services.knowledge_research.corpus import ROOT
from app.services.knowledge_research.gold.build import data_url, katex_assets
from app.services.metadata.anchors import load_anchors
from app.services.metadata.matrix import load_matrix_seed, matrix_snapshot
from app.services.metadata.prompts import ALLOWED_IMAGE_MIME_TYPES

PAGE = ROOT / ".runtime/difficulty/锚题确认_v1.html"


def review_rows(db, storage: Path) -> list[dict]:
    anchors = load_anchors()
    ids = [a.question_id for a in anchors]
    questions = {
        q.id: q
        for q in db.execute(
            text("""
                SELECT id, stem_text, options_json, answer_text, solution_text, figures
                FROM questions WHERE id = ANY(:ids) AND subject = 'math'
            """),
            {"ids": ids},
        )
    }
    files = {
        (r.question_id, str(r.artifact_id)): r
        for r in db.execute(
            text("""
                SELECT ref.question_id, ref.artifact_id, f.storage_key, f.mime_type, f.sha256
                FROM question_figure_references ref
                JOIN processing_artifacts a ON a.id = ref.artifact_id
                JOIN files f ON f.id = a.file_id
                WHERE ref.question_id = ANY(:ids)
            """),
            {"ids": ids},
        )
    }
    rows = []
    for anchor in anchors:
        q = questions[anchor.question_id]
        if not all((q.stem_text, q.answer_text, q.solution_text)):
            raise ValueError(f"锚题题面或答解缺失 {q.id}")
        raw = q.options_json or []
        if isinstance(raw, dict):
            raw = raw["options"]
        options = [
            f"{chr(65 + i)}. {value}"
            if isinstance(value, str)
            else f"{value['label']}. {value['text']}"
            for i, value in enumerate(raw)
        ]
        answer = q.answer_text.strip()
        if (
            answer.startswith("\\")
            and not answer.startswith((r"\(", r"\["))
            and "$" not in answer
        ):
            answer = f"${answer}$"
        images = {"stem_images": [], "solution_images": []}
        for ref in q.figures or []:
            file = files[q.id, ref["artifact_id"]]
            path = (storage / file.storage_key).resolve()
            if (
                not path.is_relative_to(storage)
                or file.mime_type not in ALLOWED_IMAGE_MIME_TYPES
            ):
                raise ValueError(f"锚题配图路径或格式无效 {q.id}")
            content = path.read_bytes()
            if sha256(content).hexdigest() != file.sha256:
                raise ValueError(f"锚题配图摘要不符 {q.id}")
            images[ref["role"] + "_images"].append(data_url(content, file.mime_type))
        rows.append(
            dict(
                **anchor.model_dump(mode="json"),
                stem=q.stem_text,
                options=options,
                answer=answer,
                solution=q.solution_text,
                **images,
            )
        )
    return rows


def render_page(rows: list[dict], main: Path) -> str:
    css, js, license_text = katex_assets(main)
    rubric = matrix_snapshot()
    for dim in load_matrix_seed().dimensions:
        rubric[dim.key]["focus"] = dim.focus
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    return (
        template.replace("__KATEX_CSS__", css)
        .replace("__KATEX_JS__", js + "\n/* " + license_text + " */")
        .replace("__RUBRIC_JSON__", json.dumps(rubric, ensure_ascii=False))
        .replace(
            "__ROWS_JSON__",
            json.dumps(rows, ensure_ascii=False).replace("<", r"\u003c"),
        )
    )


def build(main: Path) -> None:
    engine = create_engine(
        dotenv_values(main / "backend/.env")["DATABASE_URL_SYNC"],
        connect_args={"options": "-c default_transaction_read_only=on"},
    )
    with engine.connect() as db:
        db.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        if db.exec_driver_sql("SHOW transaction_read_only").scalar_one() != "on":
            raise RuntimeError("只允许使用只读事务")
        rows = review_rows(db, (main / "backend/storage").resolve())
    PAGE.parent.mkdir(parents=True, exist_ok=True)
    PAGE.write_text(render_page(rows, main), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--main", required=True, type=Path)
    build(parser.parse_args().main)
