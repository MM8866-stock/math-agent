"""整批撤销分级归并。默认仅检查，正式撤销先语义、后严格，保留原审计与单调版本。"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from scripts.merge_questions import (  # noqa: E402
    BUSY, MERGE_LOCK as LOCK, bump_question_corpus_revision, check, digest, lock_question_embedding_purpose,
    save, sync_engine, visible_sources,
)


RULE = 'tiered-stem-v1'
STAGES = {'strict': 1, 'semantic': 2}

# 所有 SQL 标识符均固定。归并前一条旧题可能有多种引用，不能按最终主题号反向更新整组。
REFERENCES = {
    'papers': ('paper', 'question_id', 'update paper_questions p set question_id=u.was'),
    'sources': ('source', 'question_id', 'update question_solution_sources p set question_id=u.was'),
    'candidates': ('candidate', 'duplicate_of_question_id',
                   'update question_candidates p set duplicate_of_question_id=u.was'),
    'aliases': ('alias', 'merged_into_id', 'update questions p set merged_into_id=u.was'),
}
REFERENCE_STATE = """
    select 'paper',id,sha256(convert_to(to_jsonb(p)::text,'UTF8'))
        from paper_questions p where question_id=any(:ids)
    union all select 'source',id,sha256(convert_to(to_jsonb(s)::text,'UTF8'))
        from question_solution_sources s where question_id=any(:ids)
    union all select 'candidate',id,sha256(convert_to(to_jsonb(c)::text,'UTF8'))
        from question_candidates c where duplicate_of_question_id=any(:ids)
    union all select 'figure',question_id,sha256(convert_to(to_jsonb(f)::text,'UTF8'))
        from question_figure_references f where question_id=any(:ids)
    order by 1,2,3
"""


def _read(path):
    raw = path.read_bytes()
    return json.loads(raw), sha256(raw).hexdigest()


def _state(db, ids):
    # TO_JSONB 的时间戳依赖会话时区。只签名内容摘要，不向清单导出原题或候选正文。
    db.execute(text("set local time zone 'UTC'"))
    rows = db.execute(text("""
        select q.id, q.version, sha256(convert_to((to_jsonb(q)-'version')::text,'UTF8'))
        from questions q where q.id=any(:ids) or q.merged_into_id=any(:ids) order by q.id
    """), {'ids': list(ids)}).all()
    members = {r.id for r in rows}
    check(ids <= members, '参与题目已缺失')
    check(members.isdisjoint(db.scalars(text(BUSY))), '参与题目有在途任务')
    refs = db.execute(text(REFERENCE_STATE), {'ids': list(members)})
    return {
        'questions': digest([(qid, bytes(h).hex()) for qid, _, h in rows]),
        'versions': {str(r.id): r.version for r in rows},
        'references': digest([(kind, rid, bytes(h).hex()) for kind, rid, h in refs]),
        'visible': digest(sorted(visible_sources(db, ids))),
    }


def _redirects(before, targets):
    check(before.keys() == REFERENCES.keys(), '归并前引用清单不完整')
    for name, (kind, column, _) in REFERENCES.items():
        for row in before[name]:
            old = row[column]
            yield kind, row['id'], old, targets[old]


def _event(db, trace, verb, event_trace, payload):
    db.execute(text("""
        insert into audit_events(id,entity_type,entity_id,action,trace_id,rule_version,changes)
        values(gen_random_uuid(),'question_merge_batch',cast(:trace as uuid),:action,:event_trace,
               :rule,cast(:changes as jsonb))
    """), dict(trace=trace, action=verb, event_trace=event_trace, rule=RULE, changes=json.dumps(payload)))


def capture_rollback(db, report: Path, trace: str, pairs: list, tier: str):
    """在 apply_plan 同一事务、同一把锁内，绑定磁盘凭据、实际归并映射和归并后的数据库状态。"""
    trace = str(UUID(str(trace)))
    saved, pairs_hash = _read(report / 'pairs.json')
    before, before_hash = _read(report / 'before.json')
    check(saved and digest(saved) == digest(pairs), '落盘映射与实际归并不一致')
    targets = {p['old_id']: p['new_id'] for p in saved}
    actual = {(str(a), str(b), stage) for a, b, stage in db.execute(text('select old_id,new_id,stage from merge_map'))}
    check(len(targets) == len(saved) and actual == {(a, b, STAGES[tier]) for a, b in targets.items()}
          and all(p['stage'] == STAGES[tier] and p['final_id'] == p['new_id'] for p in saved), '归并批次或层级不符')
    expected = sorted((kind, str(rid), str(old), str(dest)) for kind, rid, old, dest in db.execute(
        text('select kind,id,old_id,final_id from expected_refs')))
    check(expected == sorted(_redirects(before, targets)), '归并前引用与实际重定向不一致')
    ids = {UUID(i) for i in targets.keys() | set(targets.values())}
    manifest = dict(rule=RULE, database=db.scalar(text('select current_database()')), trace=trace, tier=tier,
                    pairs_sha256=pairs_hash, before_sha256=before_hash, state=_state(db, ids))
    save(report / 'rollback.json', manifest)
    fd = os.open(report, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    _event(db, trace, 'question.merge_checkpoint', trace, {'tier': tier, 'manifest': digest(manifest)})
    return digest(manifest)


def _check_versions(db, tier, previous, current):
    # 语义归并再撤销会给原严格组主记录增加两个版本。只接纳有相应撤销审计的版本跃迁。
    changed = {UUID(q): (v, current[q]) for q, v in previous.items() if current[q] != v}
    if not changed:
        return
    check(tier == 'strict' and all(after == before + 2 for before, after in changed.values()), '题目版本已改变')
    restored = db.execute(text("""
        select entity_id,changes from audit_events where entity_type='question'
          and action='question.merge_reverted' and rule_version=:rule and changes->>'tier'='semantic'
          and entity_id=any(:ids)
    """), dict(rule=RULE, ids=list(changed)))
    proofs = {(qid, c['original_version'], c['restored_version']) for qid, c in restored}
    check(all((qid, *versions) in proofs for qid, versions in changed.items()), '版本变化没有对应的语义层撤销审计')


def _restore(db, pairs, before, targets, manifest, trace):
    # 先解开归档指针，再按原始引用主键接回各自的旧题。保留其余字段和全部已发生的审计。
    result = db.execute(text("""
        with restored as (
            update questions q set merged_into_id=null, version=q.version+1
            from jsonb_to_recordset(cast(:pairs as jsonb)) as u(old_id uuid,new_id uuid,version int)
            where q.id=u.old_id and q.merged_into_id=u.new_id and q.version=u.version+1
            returning q.id,q.version,u.new_id,u.version as original_version
        )
        insert into audit_events(id,entity_type,entity_id,action,question_id,trace_id,rule_version,changes)
        select gen_random_uuid(),'question',id,'question.merge_reverted',id,:trace,:rule,
            jsonb_build_object('batch',cast(:batch as text),'tier',cast(:tier as text),'former_target',new_id,
                               'original_version',original_version,'restored_version',version)
        from restored
    """), dict(pairs=json.dumps(pairs), trace=trace, rule=RULE, batch=manifest['trace'], tier=manifest['tier']))
    check(result.rowcount == len(pairs), '归档版本、还原目标或数量不符')
    for name, (_, column, statement) in REFERENCES.items():
        data = [{'id': r['id'], 'was': r[column], 'dest': targets[r[column]]} for r in before[name]]
        if not data:
            continue
        query = statement + """
            from jsonb_to_recordset(cast(:data as jsonb)) as u(id uuid,was uuid,dest uuid)
            where p.id=u.id and p.""" + column + '=u.dest'
        check(db.execute(text(query), {'data': json.dumps(data)}).rowcount == len(data), f'{name} 还原数量不符')
    check(not db.scalar(text("""select exists(select 1 from questions q join questions a on a.id=q.merged_into_id
                                             where a.merged_into_id is not null)""")), '撤销产生多级归并链')


def rollback(db, report: Path, *, apply=False):
    """在调用方事务中检查或撤销一批，不自行提交。"""
    manifest, _ = _read(report / 'rollback.json')
    pairs, pairs_hash = _read(report / 'pairs.json')
    before, before_hash = _read(report / 'before.json')
    batch = str(UUID(manifest['trace']))
    check(manifest['rule'] == RULE and manifest['tier'] in STAGES and manifest['pairs_sha256'] == pairs_hash
          and manifest['before_sha256'] == before_hash, '凭据版本或文件摘要不匹配')
    if apply:
        lock_question_embedding_purpose(db)
        db.execute(text(LOCK))
    check(manifest['database'] == db.scalar(text('select current_database()')), '凭据与数据库不符')
    audit = db.execute(text("""
        select action,changes->>'manifest' from audit_events where entity_type='question_merge_batch'
          and entity_id=cast(:batch as uuid) and rule_version=:rule
    """), dict(batch=batch, rule=RULE)).all()
    check(audit == [('question.merge_checkpoint', digest(manifest))], '批次没有已提交的唯一凭据、已撤销或凭据被改动')
    targets = {p['old_id']: p['new_id'] for p in pairs}
    ids = {UUID(i) for i in targets.keys() | set(targets.values())}
    current = _state(db, ids)
    previous = manifest['state']
    check(current['questions'] == previous['questions'] and current['references'] == previous['references']
          and current['visible'] == previous['visible'], '题目、别名、引用或可见原解析有变更，请先核对后续批次')
    _check_versions(db, manifest['tier'], previous['versions'], current['versions'])
    summary = dict(batch=batch, tier=manifest['tier'], apply=apply, questions=len(pairs),
                   references={k: len(v) for k, v in before.items()})
    if apply:
        trace = str(uuid4())
        _restore(db, pairs, before, targets, manifest, trace)
        check(digest(sorted(visible_sources(db, ids))) == previous['visible'], '撤销会改变可见原解析集合')
        summary.update(trace=trace, corpus_revision=bump_question_corpus_revision(db))
        _event(db, batch, 'question.merge_batch_reverted', trace, summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    parser.add_argument('--batch', required=True, type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    url = sync_engine.url
    check(url.host in {'localhost', '127.0.0.1', '::1'}
          and (args.database == url.database or args.database.endswith('_test')), '仅允许本机配置库或测试库')
    engine = create_engine(url.set(database=args.database), hide_parameters=True)
    with Session(engine) as db, db.begin():
        if not args.apply:
            db.execute(text('set transaction isolation level repeatable read, read only'))
        db.execute(text("set local lock_timeout='3000ms'"))
        check(db.scalar(text('select current_database()')) == args.database, '数据库身份错误')
        result = rollback(db, args.batch, apply=args.apply)
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + '\n')


if __name__ == '__main__':
    main()
