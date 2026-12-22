"""从严格归并归档向数据库签发题组核图凭证。

部署时先在 backend 执行 python -m alembic upgrade head，再运行
python -m scripts.build_reviewed_figure_pairs 归档目录 只读预演，复核后追加 --apply 写入。
"""

from collections import Counter
from itertools import combinations
import argparse
from hashlib import sha256
import json
import logging
from pathlib import Path
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert

from app.database import SyncSessionLocal
from app.models import Question, ReviewedFigurePairProof
from app.services.questions.figure_identity import FIGURE_IDENTITY_VERSION, is_math_subject
from app.services.questions.import_identity import (
    IDENTITY_VERSION,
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
    members = {}
    for pair in load("live-strict/pairs.json"):
        if pair["stage"] != 1 or pair["new_id"] != pair["final_id"] or pair["new_no"] != pair["final_no"]:
            raise ValueError("严格批次不允许二次重定向")
        for side in ("old", "final"):
            number = str(pair[f"{side}_no"])
            qid = pair[f"{side}_id"]
            member = UUID(qid), UUID(pair["final_id"]), versions[qid]
            if members.setdefault(number, member) != member:
                raise ValueError(f"严格归并映射冲突 {number}")
    for record in load("figures.json"):
        if record["same"] is True:
            for a, b in combinations(record["figures"], 2):
                yield tuple((int(n), members.get(n), record["figures"][n]) for n in (a, b))


def build(db, archive: Path, *, apply: bool = False):
    skipped = Counter()

    def skip(pair, reason):
        skipped[reason] += 1
        logging.info("跳过 %s / %s：%s", pair[0][0], pair[1][0], reason)

    pairs = []
    for pair in _reviewed_pairs(archive):
        if len(pair[0][2]) == len(pair[1][2]):
            skip(pair, "图数相同")
        elif any(member is None for _, member, _ in pair):
            skip(pair, "未参与严格归并")
        else:
            pairs.append(pair)
    if not pairs:
        logging.info("待签发 0 条，跳过统计 %s", dict(skipped))
        return 0, 0, dict(skipped)

    ids = {qid for pair in pairs for _, member, _ in pair for qid in member[:2]}
    rows = {q.id: q for q in db.scalars(
        select(Question).where(Question.id.in_(ids)).execution_options(include_merged_questions=True)
    )}
    refs = batch_load_figure_rows(db, ids)
    ctx = _get_ctx(db)
    proofs = {}

    def inspect_pair(pair):
        keys = []
        roots = set()
        for number, member, expected in pair:
            qid, root_id, version = member
            q, root = rows.get(qid), rows.get(root_id)
            if q is None or root is None or root.merged_into_id or (q.merged_into_id or q.id) != root_id:
                return "已删除、重定向或撤销"
            roots.add(root_id)
            actual = [[r.option_label, r.sha256] for r in refs[qid] if r.role == "stem"]
            if (q.question_number, q.version, actual) != (number, version, expected):
                return "归档后版本或核图记录已变更"
            images = verify_question_images(db, q, ctx=ctx, prefetched_refs=refs[qid])
            if images is None:
                raise ValueError(f"题图文件未通过校验 {number}")
            if not is_math_subject(q.subject):
                return "非数学"
            if any(label is not None for label, _ in images):
                return "选项图"
            key = _key(db, q, ctx=ctx, images_override=images)
            if key is None:
                return "严格键不可用"
            keys.append((qid, key))
        if len(roots) != 1:
            return "严格归并主记录不同"
        (short_id, short), (long_id, long) = sorted(keys, key=lambda item: len(item[1][-1]))
        if short[:-1] != long[:-1]:
            return "题面不一致"
        digest = reviewed_figure_pair_digest(short, short[-1], long[-1])
        if digest in proofs:
            return "批次内摘要重复"
        proofs[digest] = dict(
            digest=digest, short_question_id=short_id, long_question_id=long_id,
            short_figure_count=len(short[-1]), long_figure_count=len(long[-1]),
            identity_version=IDENTITY_VERSION, figure_version=FIGURE_IDENTITY_VERSION,
            source=archive.resolve().name,
        )
        return None

    for pair in pairs:
        reason = inspect_pair(pair)
        if reason:
            skip(pair, reason)
    logging.info("待签发 %d 条，跳过统计 %s", len(proofs), dict(skipped))
    if apply and proofs:
        stmt = insert(ReviewedFigurePairProof).on_conflict_do_nothing(index_elements=["digest"])
        added = len(db.scalars(stmt.returning(ReviewedFigurePairProof.id), list(proofs.values())).all())
    else:
        existing = db.scalars(select(ReviewedFigurePairProof.digest).where(
            ReviewedFigurePairProof.digest.in_(proofs)
        )).all() if proofs else []
        added = len(proofs) - len(existing)
    return added, len(proofs) - added, dict(skipped)


def main():
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    with SyncSessionLocal.begin() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ" if args.apply else
                        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        added, existing, _ = build(db, args.archive, apply=args.apply)
    logging.info("%s %d 条，已存在 %d 条", "新增" if args.apply else "预演将新增", added, existing)


if __name__ == "__main__":
    main()
