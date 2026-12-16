"""只归并题面一致的正式题，默认只读。先按指纹分组，再跨指纹按完整题面归并。"""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.config import settings  # noqa: E402
from app.database import sync_engine  # noqa: E402
from app.services.question_processing.jobs import SCHEMA_VERSION  # noqa: E402
from app.services.questions.merge_identity import choose, identity  # noqa: E402
from app.services.questions.publication import bump_question_corpus_revision, lock_question_embedding_purpose  # noqa: E402

ROWS = """
select q.id, q.question_number, q.version, q.content_fingerprint, q.subject, q.question_type,
       q.stem_text, q.options_json, q.figures, q.difficulty_label,
       case when q.difficulty_applicability='current' then a.difficulty_label end as level,
       (q.knowledge_review_status in ('confirmed','skipped') or q.difficulty_review_status in ('confirmed','skipped')
        or t.source='manual') is true as manual,
       (q.content_provenance @> '{"answer":{"source":"human"}}'::jsonb
        or q.content_provenance @> '{"solution":{"source":"human"}}'::jsonb
        or q.updated_by is not null) is true as edited,
       (r.valid and pr.status='ready' and pr.input_snapshot->>'schema_version'=:schema) is true as ready,
       (q.difficulty_applicability='current' and a.difficulty_label is not null) is true as difficulty,
       (q.knowledge_applicability='current' and q.current_knowledge_assessment_id is not null) is true as knowledge,
       (q.difficulty_applicability='current' and q.knowledge_applicability='current') is true as assessed,
       (t.state='linked') is true as linked, (q.solution_text is not null) as has_solution,
       (q.content_provenance->'answer'->>'source'='original') is true as original,
       q.xmin::text as stamp, t.id as revision_id, r.run_id, q.created_by_job_id
from questions q left join question_processing_results r on r.question_id=q.id
left join question_processing_runs pr on pr.id=r.run_id and pr.question_id=q.id
left join question_metadata_assessments a on a.id=q.current_difficulty_assessment_id and a.question_id=q.id
left join question_textbook_revisions t on t.question_id=q.id and t.is_current
where q.merged_into_id is null and q.quality_status='active'
"""
BUSY = """
select question_id from question_processing_runs where status in ('queued','running','awaiting_decision')
union select question_id from question_metadata_runs where status in ('queued','running')
union select question_id from textbook_jobs where state in ('queued','running')
union select pq.question_id from zjw_solution_backfill_runs b join paper_questions pq on pq.candidate_id=b.candidate_id where b.status='running'
union select pq.question_id from paper_questions pq join import_jobs i on i.id=pq.linked_by_job_id
where i.status!='succeeded'
"""
IMAGES = """
select r.question_id,r.position,r.role,r.option_label,r.artifact_id,r.path,f.sha256,f.storage_key,a.checksum
from question_figure_references r left join processing_artifacts a on a.id=r.artifact_id
left join files f on f.id=a.file_id order by r.question_id,r.position
"""


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def images_for(row, refs):
    mirror = row['figures'] or []
    if len(mirror) != len(refs):
        return None
    result = []
    for n, (item, ref) in enumerate(zip(mirror, refs, strict=True)):
        if (n != ref.position or item.get('role') != ref.role or ref.role not in ('stem', 'solution')
                or item.get('option_label') != ref.option_label or item.get('artifact_id') != str(ref.artifact_id)
                or item.get('path') != ref.path or not ref.sha256 or ref.sha256 != ref.checksum):
            return None
        if ref.role == 'stem':
            result.append((ref.option_label, ref.sha256))
    return tuple(result)


def verify_files(refs):
    root = settings.STORAGE_ROOT.resolve()
    for ref in refs:
        path = (root / ref.storage_key).resolve()
        if not path.is_relative_to(root) or not path.is_file() or sha256(path.read_bytes()).hexdigest() != ref.sha256:
            return False
    return True


def plan(db, protected=()):
    rows = {r['id']: r for r in db.execute(text(ROWS), {'schema':SCHEMA_VERSION}).mappings()}
    busy = set(db.scalars(text(BUSY)))
    refs = defaultdict(list)
    for ref in db.execute(text(IMAGES)):
        refs[ref.question_id].append(ref)
    by_key = defaultdict(list)
    hashes = defaultdict(set)
    excluded = defaultdict(list)
    for qid, row in rows.items():
        images = images_for(row, refs[qid])
        key = identity(row, images) if images is not None else None
        hashes[row['content_fingerprint']].add(key or qid)
        if key is None:
            excluded['incomplete'].append(qid)
        else:
            by_key[key].append(row)
    stages = [[], []]
    for group in by_key.values():
        if len(group) < 2:
            continue
        # 同组还有未参与在途任务的题次时，仍能安全归并这些独立记录。
        waiting = [r for r in group if r['id'] in busy or str(r['id']) in protected]
        for r in waiting:
            excluded['busy' if r['id'] in busy else 'in_flight_offline'].append(r['id'])
        group = [r for r in group if r not in waiting]
        if len(group) < 2:
            continue
        if sum(r['manual'] for r in group) > 1:
            excluded['manual_conflict'].extend(r['id'] for r in group)
            continue
        if not all(verify_files(refs[r['id']]) for r in group):
            excluded['image_mismatch'].extend(r['id'] for r in group)
            continue
        winner = choose(group)
        if any(r[k] and not winner[k] for k in ('ready','knowledge','difficulty','linked') for r in group):
            excluded['complementary_results'].extend(r['id'] for r in group)
            continue
        buckets = defaultdict(list)
        for r in group:
            buckets[r['content_fingerprint']].append(r)
        for bucket in buckets.values():
            keep = winner if winner in bucket else choose(bucket)
            stages[0].extend((r, keep) for r in bucket if r != keep)
            if keep != winner:
                stages[1].append((keep, winner))
    return rows, stages, excluded, sum(len(keys) > 1 for keys in hashes.values())


def save(path, data):
    with path.open('x', encoding='utf-8') as output:
        json.dump(data, output, ensure_ascii=False, default=str, indent=2)
        output.flush()
        os.fsync(output.fileno())


def mappings(stages):
    last = {a['id']: b for a, b in stages[1]}
    return [dict(stage=n, old_id=a['id'], new_id=b['id'], final_id=final['id'],
                 old_no=a['question_number'], new_no=b['question_number'], final_no=final['question_number'],
                 version=a['version'], old_level=a['level'], final_level=final['level'])
            for n, stage in enumerate(stages, 1) for a, b in stage for final in [last.get(b['id'], b)]]


# 不修改归档题的答解、评估、图片与发布凭证。只重定向当前引用。
REDIRECT = (
    'update paper_questions p set question_id=m.new_id from merge_map m where p.question_id=m.old_id and m.stage=:stage',
    'update question_solution_sources s set question_id=m.new_id from merge_map m where s.question_id=m.old_id and m.stage=:stage',
    'update question_candidates c set duplicate_of_question_id=m.new_id from merge_map m where c.duplicate_of_question_id=m.old_id and m.stage=:stage',
    'update questions q set merged_into_id=m.new_id from merge_map m where q.merged_into_id=m.old_id and m.stage=:stage',
)
PREIMAGE = {
    'papers': 'select p.id,p.question_id,p.paper_id,p.source_order,p.candidate_id from paper_questions p join merge_map m on p.question_id=m.old_id',
    'sources': 'select s.* from question_solution_sources s join merge_map m on s.question_id=m.old_id',
    'candidates': 'select c.id,c.duplicate_of_question_id from question_candidates c join merge_map m on c.duplicate_of_question_id=m.old_id',
    'aliases': 'select q.id,q.merged_into_id from questions q join merge_map m on q.merged_into_id=m.old_id',
}


def apply_plan(db, rows, pairs, report, trace):
    db.execute(text('''create temporary table merge_map(
        old_id uuid primary key, new_id uuid not null, final_id uuid not null, stage int not null,
        check(old_id<>new_id and old_id<>final_id and stage in (1,2))) on commit drop'''))
    db.execute(text('''insert into merge_map select * from jsonb_to_recordset(cast(:data as jsonb))
        as p(old_id uuid,new_id uuid,final_id uuid,stage int)'''), {'data': json.dumps(pairs, default=str)})
    db.execute(text('analyze merge_map'))
    lock_question_embedding_purpose(db)
    # 扫描和图片核验在锁外。锁内按当前读重新核对所有参与记录，拒绝并发改题或抢占。
    db.execute(text('''lock table questions, paper_questions, question_solution_sources, question_candidates,
        question_figure_references, question_processing_runs, question_processing_results, question_metadata_runs,
        question_textbook_revisions, textbook_jobs, zjw_solution_backfill_runs in share row exclusive mode'''))
    ids = {p[k] for p in pairs for k in ('old_id', 'new_id')}
    current = db.execute(text(ROWS + ' and q.id = any(:ids)'),  # noqa: S608 - 仅拼接固定谓词
                         {'schema': SCHEMA_VERSION, 'ids': list(ids)}).mappings().all()
    check(len(current) == len(ids) and all(row == rows[row['id']] for row in current), '参与题目已改变，请重新预演')
    check(ids.isdisjoint(db.scalars(text(BUSY))), '参与题目有在途任务')
    check(not db.scalar(text('''select exists(select 1 from merge_map m join merge_map n on n.old_id=m.final_id)''')), '归并链异常')
    before = {name: [dict(r) for r in db.execute(text(stmt)).mappings()] for name, stmt in PREIMAGE.items()}
    save(report / 'before.json', before)
    # 逐项比较新旧记录，确保除题目外每个题次、候选、证据和图件均原样保留。
    db.execute(text('''create temporary table expected_refs on commit drop as
        select p.id,m.final_id,to_jsonb(p)-'question_id' payload,'paper' kind from paper_questions p join merge_map m on p.question_id=m.old_id
        union all select s.id,m.final_id,to_jsonb(s)-'question_id','source' from question_solution_sources s join merge_map m on s.question_id=m.old_id'''))
    count = db.scalar(text('select count(*) from questions where merged_into_id is null'))
    for stage in (1, 2):
        params = {'stage': stage}
        for statement in REDIRECT:
            db.execute(text(statement), params)
        changed = db.execute(text('''update questions q set merged_into_id=m.new_id,version=q.version+1
            from merge_map m where m.stage=:stage and q.id=m.old_id and q.merged_into_id is null'''), params)
        check(changed.rowcount == sum(p['stage'] == stage for p in pairs), '归并数量不符')
    check(db.scalar(text('select count(*) from questions where merged_into_id is null')) == count - len(pairs), '题库总量不符')
    check(not db.scalar(text('''select exists(
        select 1 from merge_map m join questions q on q.id=m.old_id where q.merged_into_id is distinct from m.final_id
        union all select 1 from questions q join questions a on q.merged_into_id=a.id where a.merged_into_id is not null
        union all select 1 from expected_refs e left join paper_questions p on e.id=p.id
          where kind='paper' and (p.question_id is distinct from e.final_id or to_jsonb(p)-'question_id' is distinct from payload)
        union all select 1 from expected_refs e left join question_solution_sources s on e.id=s.id
          where kind='source' and (s.question_id is distinct from e.final_id or to_jsonb(s)-'question_id' is distinct from payload))''')), '题次或原解析校验失败')
    db.execute(text('''insert into audit_events(id,entity_type,entity_id,action,question_id,trace_id,changes,rule_version)
        select gen_random_uuid(),'question',old_id,'question.merged',final_id,:trace,
        jsonb_build_object('stage',stage,'target',new_id,'merged_into_id',final_id),'formal-merge-v1' from merge_map'''), {'trace': trace})
    return {'before': count, 'after': count - len(pairs), 'redirected': {k: len(v) for k,v in before.items()},
            'corpus_revision': bump_question_corpus_revision(db)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    parser.add_argument('--report-dir', type=Path, required=True)
    parser.add_argument('--protect-ids', type=Path, help='在途离线任务的题目 UUID 列表（JSON）')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    url = sync_engine.url
    check(url.host in {'localhost','127.0.0.1','::1'} and (args.database == url.database or args.database.endswith('_test')), '仅允许本机配置库或测试库')
    engine = create_engine(url.set(database=args.database), hide_parameters=True)
    trace = str(uuid4())
    report = args.report_dir / trace
    report.mkdir(mode=0o700, parents=True)
    protected = set(json.loads(args.protect_ids.read_text())) if args.protect_ids else set()
    with Session(engine) as db, db.begin():
        if not args.apply:
            db.execute(text('set transaction isolation level repeatable read, read only'))
        db.execute(text("set local lock_timeout='3000ms'"))
        check(db.scalar(text('select current_database()')) == args.database, '数据库身份错误')
        rows, stages, excluded, mixed = plan(db, protected)
        pairs = mappings(stages)
        summary = dict(database=args.database, apply=args.apply, trace=trace, scanned=len(rows), mixed_fingerprints=mixed,
                       excluded={k:len(v) for k,v in excluded.items()},
                       stages=[{'groups':len({b['id'] for a,b in stage}), 'archived':len(stage)} for stage in stages])
        save(report / 'pairs.json', pairs)
        save(report / 'excluded.json', excluded)
        if args.apply and pairs:
            summary.update(apply_plan(db, rows, pairs, report, trace))
    save(report / 'summary.json', summary)
    sys.stdout.write(json.dumps(summary, ensure_ascii=False) + '\n')


if __name__ == '__main__':
    main()
