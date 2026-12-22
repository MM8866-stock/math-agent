"""按封存题面预演逐层归并。先 strict 后 semantic，每一层都需独立预演、显式批准与撤销凭据。"""

import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from scripts import merge_questions as merge  # noqa: E402
from scripts.question_tier_plan import build_tier  # noqa: E402
from scripts.rollback_question_tiers import RULE, STAGES, capture_rollback, rollback  # noqa: E402


def source_digest(source):
    files = ('summary.json', 'stem_groups.json', 'review_candidates.json', 'semantic_cases.jsonl', 'decisions.jsonl')
    return merge.digest({f: sha256((source / f).read_bytes()).hexdigest() for f in files})


def first_batch(db, directory):
    """从同库已提交、尚未撤销的第一批读取映射，拒绝手工删减子组。"""
    raw = (directory / 'pairs.json').read_bytes()
    checkpoint = rollback(db, directory, apply=False)
    merge.check(checkpoint['tier'] == 'strict' and raw == (directory / 'pairs.json').read_bytes(),
                '第一层凭据无效或已被替换')
    return json.loads(raw)


def approved(path, plan):
    summary = json.loads(path.with_name('summary.json').read_bytes())
    raw = path.read_bytes()
    merge.check(summary['apply'] is False and summary['plan_sha256'] == sha256(raw).hexdigest()
                and json.loads(raw) == plan, '原始快照、分层计划或参与者已变化，拒绝写入')


def run(args):
    url = merge.sync_engine.url
    merge.check(url.host in ('localhost', '127.0.0.1', '::1')
                and (args.database == url.database or args.database.endswith('_test')), '数据库不在本机许可范围')
    merge.check(args.apply == bool(args.approved_plan), '实写必须同时指定 --apply 和 --approved-plan')
    merge.check((args.tier == 'semantic') == bool(args.strict_batch), '仅语义层必须输入已完成的严格批次')
    os.umask(0o077)
    args.report.mkdir(parents=True, mode=0o700)
    trace = str(uuid4())
    figures = json.loads(args.figures.read_bytes()) if args.figures else []
    verified = [{int(k): v for k, v in proof['figures'].items()} for proof in figures if proof['same'] is True]
    protected = {str(UUID(q)) for q in json.loads(args.protect_ids.read_bytes())} if args.protect_ids else set()
    snapshot = source_digest(args.source)
    engine = create_engine(url.set(database=args.database), hide_parameters=True)
    with Session(engine) as db, db.begin():
        db.execute(text('set transaction isolation level repeatable read, read only'))
        merge.check(db.scalar(text('select current_database()')) == args.database, '数据库身份错误')
        first = first_batch(db, args.strict_batch) if args.strict_batch else []
        rows, pairs, skipped = build_tier(db, args.source, args.tier, first, protected, verified)
    merge.check(snapshot == source_digest(args.source), '扫描期间题面快照已变更')
    ids = {p[k] for p in pairs for k in ('old_id', 'new_id')}
    participants = [{k: v for k, v in rows[qid].items() if k != 'stamp'} for qid in sorted(ids)]
    plan = dict(rule=RULE, tier=args.tier, source=snapshot, first=merge.digest(first),
                protected=merge.digest(sorted(protected)), figures=merge.digest(figures),
                pairs=merge.digest(pairs), participants=merge.digest(participants), skipped=merge.digest(skipped))
    summary = dict(trace=trace, database=args.database, tier=args.tier, apply=args.apply,
                   groups=len({p['new_id'] for p in pairs}), archived=len(pairs), scanned=len(rows),
                   skipped=dict(Counter(g['reason'] for g in skipped)))
    if args.apply:
        merge.check(pairs, '空批次不可实写')
        approved(args.approved_plan, plan)
    for name, data in [('pairs', pairs), ('skipped', skipped), ('plan', plan)]:
        merge.save(args.report / (name + '.json'), data)
    summary['plan_sha256'] = sha256((args.report / 'plan.json').read_bytes()).hexdigest()
    if args.apply:
        with Session(engine) as db, db.begin():
            db.execute(text('set transaction isolation level read committed'))
            db.execute(text("set local lock_timeout='5s'"))
            merge.check(db.scalar(text('select current_database()')) == args.database, '数据库身份错误')
            if args.strict_batch:
                merge.lock_question_embedding_purpose(db)
                db.execute(text(merge.MERGE_LOCK))
                merge.check(first_batch(db, args.strict_batch) == first, '第一批凭据已变更')
            summary.update(merge.apply_plan(db, rows, pairs, args.report, trace, rule=RULE))
            summary['rollback_digest'] = capture_rollback(db, args.report, trace, pairs, args.tier)
    merge.save(args.report / 'summary.json', summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path, help='封存的 --stems-only 报告目录，含逐组回执')
    parser.add_argument('--tier', required=True, choices=STAGES)
    parser.add_argument('--database', required=True)
    parser.add_argument('--report', required=True, type=Path, help='本批新目录，必须尚不存在')
    parser.add_argument('--strict-batch', type=Path)
    parser.add_argument('--figures', type=Path, help='已按整组核对的题号及有序图件摘要')
    parser.add_argument('--protect-ids', type=Path)
    parser.add_argument('--approved-plan', type=Path)
    parser.add_argument('--apply', action='store_true')
    sys.stdout.write(json.dumps(run(parser.parse_args()), ensure_ascii=False) + '\n')


if __name__ == '__main__':
    main()
