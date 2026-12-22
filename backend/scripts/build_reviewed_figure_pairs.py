"""从已核图的严格归并归档生成图数差异凭证。只读查库，输出到指定的新文件。

在 backend 下运行 python -m scripts.build_reviewed_figure_pairs 归档目录 新文件。
复核输出后部署到 STORAGE_ROOT/dedup/reviewed_figure_pairs_v1.json。
"""

import argparse
from hashlib import sha256
import json
import logging
from pathlib import Path
from uuid import UUID

from sqlalchemy import select, text

from app.database import SyncSessionLocal
from app.models import Question
from app.services.questions.import_identity import (
    _get_ctx,
    _key,
    batch_load_figure_rows,
    reviewed_figure_pair_digest,
    verify_question_images,
)


def _reviewed_pairs(archive: Path):
    checksums = {}
    for line in (archive / "SHA256SUMS").read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        checksums[name.removeprefix("./")] = digest

    def load(name):
        data = (archive / name).read_bytes()
        if sha256(data).hexdigest() != checksums[name]:
            raise ValueError(f"归档校验失败 {name}")
        return json.loads(data)

    rollback = load("live-strict/rollback.json")
    if rollback["tier"] != "strict" or rollback["pairs_sha256"] != checksums["live-strict/pairs.json"]:
        raise ValueError("严格归并批次不一致")
    versions = rollback["state"]["versions"]
    proofs = {}
    for record in load("figures.json"):
        if record["same"] is True:
            for number in record["figures"]:
                proofs.setdefault(number, []).append(record["figures"])
    for pair in load("live-strict/pairs.json"):
        a, b = str(pair["old_no"]), str(pair["final_no"])
        if pair["stage"] != 1 or pair["new_id"] != pair["final_id"] or pair["new_no"] != pair["final_no"]:
            raise ValueError("严格批次不允许二次重定向")
        for group in proofs.get(a, ()):
            if b in group and len(group[a]) != len(group[b]):
                yield tuple(
                    (UUID(pair[field]), int(number), versions[pair[field]], group[number])
                    for field, number in (("old_id", a), ("final_id", b))
                )


def build(db, archive: Path) -> set[str]:
    pairs = list(_reviewed_pairs(archive))
    ids = {item[0] for pair in pairs for item in pair}
    rows = {q.id: q for q in db.scalars(
        select(Question).where(Question.id.in_(ids)).execution_options(include_merged_questions=True)
    )}
    refs = batch_load_figure_rows(db, ids)
    ctx = _get_ctx(db)
    digests = set()
    for left, right in pairs:
        if rows[left[0]].merged_into_id != right[0] or rows[right[0]].merged_into_id is not None:
            logging.warning("跳过已重定向或已撤销的映射 %s / %s", left[1], right[1])
            continue
        keys = []
        for qid, number, version, expected in (left, right):
            q = rows[qid]
            actual = [[r.option_label, r.sha256] for r in refs[qid] if r.role == "stem"]
            if (q.question_number, q.version, actual) != (number, version, expected):
                raise ValueError(f"题目版本或核图记录已变更 {number}")
            images = verify_question_images(db, q, ctx=ctx, prefetched_refs=refs[qid])
            if images is None:
                raise ValueError(f"题图文件未通过校验 {number}")
            if q.subject not in ("数学", "math") or any(label is not None for label, _ in images):
                break
            key = _key(db, q, ctx=ctx, images_override=images)
            if key is None:
                break
            keys.append(key)
        if len(keys) == 2 and keys[0][:-1] == keys[1][:-1]:
            digests.add(reviewed_figure_pair_digest(keys[0], keys[0][-1], keys[1][-1]))
    return digests


def main():
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with SyncSessionLocal() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        pairs = build(db, args.archive)
    if not pairs:
        raise ValueError("未找到符合条件的已核图题对")
    with args.output.open("x", encoding="utf-8") as out:
        json.dump({"version": 1, "pairs": sorted(pairs)}, out, indent=2)
    logging.info("生成 %d 条去重后的题图凭证", len(pairs))


if __name__ == "__main__":
    main()
