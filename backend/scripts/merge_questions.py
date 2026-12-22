"""数学正式题查重。默认只读，实写只接受完整预演组，所有旧号直接指向最终主记录。"""

import argparse
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine, select, text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.config import settings  # noqa: E402
from app.database import sync_engine  # noqa: E402
from app.models import ImportJob, Paper, Question, QuestionCandidate, QuestionSolutionSource  # noqa: E402
from app.services.paper_composer.eligibility import explicit_high_school_math  # noqa: E402
from app.services.question_processing.jobs import SCHEMA_VERSION  # noqa: E402
from app.services.composer_snapshots.storage import read_storage_bytes, validate_image  # noqa: E402
from app.services.questions.merge_identity import (  # noqa: E402
    choose, compatibility_issue, extended_compatibility_issue, formal_identity, formal_options_key, formal_stem_key,
    has_hard_answer_conflict,
)
from app.services.questions.option_figures import require_option_figure_binding  # noqa: E402
from app.services.questions.preview_identity import candidate_display_key, preview_display_key  # noqa: E402
from app.services.questions.publication import bump_question_corpus_revision, lock_question_embedding_purpose  # noqa: E402
from app.services.questions.solution_sources import annotated_job_clause, published_target_clause  # noqa: E402
from app.utils.errors import BusinessError  # noqa: E402

from scripts.review_stem_candidates import PROMPT, build_cases  # noqa: E402

RULE = 'formal-merge-v2'
MERGE_LOCK = '''lock table questions, paper_questions, question_solution_sources, question_candidates,
        question_figure_references, question_processing_runs, question_processing_results, question_metadata_runs,
        question_textbook_revisions, textbook_jobs, zjw_solution_backfill_runs, question_metadata_assessments,
        processing_artifacts, files, import_jobs, papers, audit_events in share row exclusive mode'''

STEMS = """
select id, question_number, stem_text, options_json, question_type, created_by_job_id from questions
where merged_into_id is null and quality_status='active' and subject in ('math','数学')
order by question_number, id
"""

ROWS = r"""
select q.id, q.question_number, q.version, q.content_fingerprint, q.subject, q.question_type,
       q.stage, q.grade, q.quality_status,
       q.stem_text, q.options_json, q.figures, q.difficulty_label, q.answer_text, q.formulas,
       q.current_knowledge_assessment_id, q.current_difficulty_assessment_id,
       encode(sha256(convert_to(jsonb_build_array(q.solution_text,q.analysis_text,q.key_point_text,q.notes_text,q.content_provenance)::text,'UTF8')),'hex') as content_stamp,
       case when q.difficulty_applicability='current' then a.difficulty_label end as level,
       (q.knowledge_review_status in ('confirmed','skipped') or q.difficulty_review_status in ('confirmed','skipped')
        or t.source='manual') is true as manual,
       (jsonb_path_exists(q.content_provenance, '$.* ? (@.source == "human")')
        or q.updated_by is not null) is true as edited,
       (r.valid and pr.status='ready' and pr.input_snapshot->>'schema_version'=:schema) is true as ready,
       (q.difficulty_applicability='current' and a.difficulty_label is not null) is true as difficulty,
       (q.knowledge_applicability='current' and q.current_knowledge_assessment_id is not null) is true as knowledge,
       (q.difficulty_applicability='current' and q.knowledge_applicability='current') is true as assessed,
       (t.state='linked') is true as linked,
       coalesce(q.answer_text ~ '\S',false) as has_answer,
       coalesce(q.solution_text ~ '\S',false) as has_solution,
       coalesce(q.analysis_text ~ '\S',false) as has_analysis,
       coalesce(q.key_point_text ~ '\S',false) as has_key_point,
       coalesce(q.notes_text ~ '\S',false) as has_notes,
       (q.content_provenance->'solution'->>'source'='original') is true as original_solution,
       (q.content_provenance->'answer'->>'source'='original') is true as original,
       q.xmin::text as stamp, t.id as revision_id, r.run_id, q.created_by_job_id
from questions q left join question_processing_results r on r.question_id=q.id
left join question_processing_runs pr on pr.id=r.run_id and pr.question_id=q.id
left join question_metadata_assessments a on a.id=q.current_difficulty_assessment_id and a.question_id=q.id
left join question_textbook_revisions t on t.question_id=q.id and t.is_current
where q.merged_into_id is null and q.quality_status='active' and q.subject in ('math','数学')
"""
BUSY = """
with pending_candidates as materialized (
    select c.duplicate_of_question_id, c.split_evidence->>'published_question_id' published_id
    from question_candidates c join import_jobs i on i.id=c.import_job_id where i.status!='succeeded'
)
select question_id from question_processing_runs where status in ('queued','running','awaiting_decision')
union select question_id from question_metadata_runs where status in ('queued','running')
union select question_id from textbook_jobs where state in ('queued','running')
union select question_id from zjw_solution_backfill_runs where status='running'
union select pq.question_id from zjw_solution_backfill_runs b join paper_questions pq on pq.candidate_id=b.candidate_id where b.status='running'
union select pq.question_id from paper_questions pq join import_jobs i on i.id=pq.linked_by_job_id
where i.status!='succeeded'
union select q.id from questions q join import_jobs i on i.id=q.created_by_job_id where i.status!='succeeded'
union select duplicate_of_question_id from pending_candidates where duplicate_of_question_id is not null
union select q.id from question_candidates c join questions q on q.id::text=c.duplicate_evidence->>'published_question_id'
where c.status='approved' and c.duplicate_evidence ? 'published_question_id'
union select q.id from pending_candidates c join questions q on q.id::text=c.published_id
union select a.question_id from audit_events a join import_jobs i on i.id=a.import_job_id
where i.status!='succeeded' and a.action='question.published' and a.question_id is not null
"""
IMAGES = """
select r.question_id,r.position,r.role,r.option_label,r.artifact_id,r.path,f.sha256,f.storage_key,a.checksum,
       a.import_job_id,f.mime_type,f.size_bytes
from question_figure_references r left join processing_artifacts a on a.id=r.artifact_id
left join files f on f.id=a.file_id
"""
ALIASES = """
select id, merged_into_id, version, subject, question_type, stem_text, options_json, figures,
       created_by_job_id, answer_text, formulas
from questions where merged_into_id=any(:ids) order by id
"""
LINKS = """
select question_id, 'paper' kind, id, encode(sha256(convert_to(to_jsonb(p)::text,'UTF8')),'hex') as payload from paper_questions p where question_id=any(:ids)
union all select question_id, 'source', id, encode(sha256(convert_to(to_jsonb(s)::text,'UTF8')),'hex') from question_solution_sources s where question_id=any(:ids)
union all select duplicate_of_question_id, 'candidate', id, version::text from question_candidates
where duplicate_of_question_id=any(:ids) order by 1,2,3
"""


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def images_for(row, refs):
    mirror = row['figures'] if row['figures'] is not None else []
    if not isinstance(mirror, list) or len(mirror) != len(refs) or not all(isinstance(item, dict) for item in mirror):
        return None
    try:
        require_option_figure_binding(row['options_json'], mirror)
    except BusinessError:
        return None
    result = []
    for n, (item, ref) in enumerate(zip(mirror, refs, strict=True)):
        if (n != ref.position or item.get('role') != ref.role or ref.role not in ('stem', 'solution')
                or item.get('option_label') != ref.option_label or item.get('artifact_id') != str(ref.artifact_id)
                or item.get('path') != ref.path or not ref.sha256 or ref.sha256 != ref.checksum
                or not ref.import_job_id or ref.import_job_id != row['created_by_job_id']):
            return None
        if ref.role == 'stem':
            result.append((ref.option_label, ref.sha256))
    return tuple(result)


def verify_files(refs):
    for ref in refs:
        try:
            data = read_storage_bytes(storage_root=settings.STORAGE_ROOT, storage_key=ref.storage_key)
            validate_image(raw=data, expected_sha256=ref.sha256, expected_size=ref.size_bytes, mime_type=ref.mime_type)
        except BusinessError:
            return False
    return True


def group_issue(group, aliases, busy, protected, *, preview_import_rules=False):
    history = [a for r in group for a in aliases.get(r['id'], ())]
    members = [*group, *history]
    if any(r['id'] in busy for r in members):
        return 'busy'
    if any(str(r['id']) in protected for r in members):
        return 'in_flight_offline'
    if any(a['subject'] != group[0]['subject'] for a in history):
        return 'alias_subject_conflict'
    if any(a['question_type'] != group[0]['question_type'] for a in history):
        return 'alias_type_conflict'
    if sum(r['manual'] or r['edited'] for r in group) > 1:
        return 'manual_conflict'
    if preview_import_rules:
        # 兼容检查遇到无效字段会提前返回，固定成员顺序以稳定冲突原因。
        members.sort(key=lambda row: str(row['id']))
        qtype = group[0]['question_type']
        if getattr(qtype, 'value', qtype) != 'choice':
            return extended_compatibility_issue(members, question_type=qtype)
        # 同题面键的选项原文未必有相同的答案键。每种主记录写法都须通过，答案冲突优先。
        options = {}
        for row in group:
            value = row.get('options_json')
            options[json.dumps(value, sort_keys=True, ensure_ascii=False)] = value
        issue = None
        for value in options.values():
            if has_hard_answer_conflict(members, question_type=qtype, options_json=value):
                return 'answer_conflict'
            current = extended_compatibility_issue(members, question_type=qtype, options_json=value)
            if current == 'answer_conflict':
                return current
            issue = issue or current
        return issue
    return compatibility_issue(members)


def complete_winner(group):
    # 对整组有过的成果取并集。仅在已有记录能独立覆盖全部成果时沿用原有排序，不拼接字段。
    fields = ('manual', 'edited', 'ready', 'knowledge', 'difficulty', 'linked', 'has_answer', 'has_solution',
              'has_analysis', 'has_key_point', 'has_notes', 'original', 'original_solution', 'solution_images',
              'composer_eligible')
    required = [field for field in fields if any(r[field] for r in group)]
    eligible = [r for r in group if all(r[field] for field in required)]
    return choose(eligible) if eligible else None


def image_refs(db, *, options_only=False):
    refs = defaultdict(list)
    clause = " where r.role='stem' and r.option_label is not null" if options_only else ""
    for ref in db.execute(text(IMAGES + clause + ' order by r.question_id,r.position')):
        refs[ref.question_id].append(ref)
    return refs


def aliases_for(db, ids):
    aliases = defaultdict(list)
    if ids:
        for alias in db.execute(text(ALIASES), {'ids': list(ids)}).mappings():
            aliases[alias['merged_into_id']].append(dict(alias))
    return aliases


def aliases_match(key, history, refs):
    """旧题归档后主记录可能已被编辑。不能让过时的旧号连到新的不同题面。"""
    if key is None:
        return False
    for alias in history:
        files = refs.get(alias['id'], ())
        images = images_for(alias, files)
        if images is None or formal_identity(alias, images) != key or not verify_files(files):
            return False
    return True


def alias_digest(history, refs, links):
    return digest([(a, [tuple(ref) for ref in refs.get(a['id'], ())], links.get(a['id'], ())) for a in history])


def all_members(ids, aliases):
    return ids | {a['id'] for qid in ids for a in aliases.get(qid, ())}


def links_for(db, ids):
    links = defaultdict(list)
    if ids:
        for link in db.execute(text(LINKS), {'ids': list(ids)}):
            links[link.question_id].append(tuple(link))
    return links


@dataclass
class StemPreview:
    matches: list
    incomplete: list
    unique: int
    baseline: list
    review: list


def _normalize_question(key, normalize):
    stem, options, images = key
    return normalize(stem), tuple((label, normalize(body)) for label, body in options), images


def stem_groups(rows, option_refs):
    """按题干和有序选项归组。题型只用于检查选择题是否缺选项。"""
    buckets = defaultdict(list)
    incomplete = []
    for row in rows:
        stem = formal_stem_key(row['stem_text'])
        member = dict(id=row['id'], question_number=row['question_number'])
        files = option_refs.get(row['id'], ())
        if files and (any(not f.sha256 or f.sha256 != f.checksum or not f.import_job_id
                          or f.import_job_id != row['created_by_job_id'] for f in files) or not verify_files(files)):
            incomplete.append(dict(member, reason='invalid_option_image'))
            continue
        # 跨选项的文件存放次序不影响题意，同一选项内的图序仍须保留。
        images = tuple((f.option_label, f.sha256) for f in sorted(files, key=lambda f: f.option_label))
        options = formal_options_key(row['options_json'], choice=row['question_type'] == 'choice', images=images)
        if stem is None or options is None:
            incomplete.append(dict(member, reason='invalid_stem' if stem is None else 'invalid_options'))
        else:
            buckets[stem, options, images].append(member)
    # 每层都以完整上层组为单位。候选只供复核，不把相似关系传递到查重结果。
    baseline = [group for group in buckets.values() if len(group) > 1]
    normalized = defaultdict(list)
    for key, group in buckets.items():
        normalized[_normalize_question(key, preview_display_key)].extend(group)
    buckets.clear()
    matches = []
    candidates = defaultdict(list)
    for key, group in normalized.items():
        if len(group) > 1:
            group.sort(key=lambda row: row['question_number'])
            matches.append(group)
        candidates[_normalize_question(key, candidate_display_key)].append(group)
    review = [parts for parts in candidates.values() if len(parts) > 1]
    return StemPreview(matches, incomplete, len(normalized) - len(matches), baseline, review)


def plan(db, protected=(), *, preview_import_rules=False, comparison=None):
    rows = {r['id']: dict(r) for r in db.execute(text(ROWS), {'schema':SCHEMA_VERSION}).mappings()}
    busy = set(db.scalars(text(BUSY)))
    refs = image_refs(db)
    by_key = defaultdict(list)
    hashes = defaultdict(set)
    excluded = defaultdict(list)
    for qid, row in rows.items():
        files = refs.get(qid, ())
        images = images_for(row, files)
        row['image_refs'] = tuple(tuple(ref) for ref in files)
        row['solution_images'] = any(ref.role == 'solution' for ref in files)
        key = formal_identity(row, images) if images is not None else None
        hashes[row['content_fingerprint']].add(key or qid)
        if key is None:
            excluded['incomplete'].append(qid)
        else:
            by_key[key].append(row)
    mixed = sum(len(keys) > 1 for keys in hashes.values())
    del hashes
    by_key = {key: group for key, group in by_key.items() if len(group) > 1}
    aliases = aliases_for(db, {r['id'] for group in by_key.values() for r in group})
    stages = [[], []]
    for key, group in by_key.items():
        if not all(aliases_match(key, aliases.get(r['id'], ()), refs) for r in group):
            excluded['alias_identity_conflict'].extend(r['id'] for r in group)
            continue
        before = group_issue(group, aliases, busy, protected)
        issue = group_issue(group, aliases, busy, protected, preview_import_rules=True) if preview_import_rules else before
        # 任一规则初筛通过时，都要核完图片与主记录，才能判定最终放行差异。
        if not before or not issue:
            shared_issue = None
            if not all(verify_files(refs.get(r['id'], ())) for r in group):
                shared_issue = 'image_mismatch'
            else:
                for r in group:
                    r['composer_eligible'] = explicit_high_school_math(SimpleNamespace(**r))
                winner = complete_winner(group)
                if winner is None:
                    shared_issue = 'complementary_results'
            before = before or shared_issue
            issue = issue or shared_issue
        if comparison is not None and before != issue:
            comparison.append(dict(question_numbers=sorted(r['question_number'] for r in group),
                                   before=before, after=issue))
        if issue:
            excluded[issue].extend(r['id'] for r in group)
            continue
        for r in group:
            if r is not winner:
                stages[int(r['content_fingerprint'] != winner['content_fingerprint'])].append((r, winner))
    for stage in stages:
        stage.sort(key=lambda pair: pair[0]['question_number'])
    ids = {row['id'] for stage in stages for pair in stage for row in pair}
    links = links_for(db, all_members(ids, aliases))
    for qid in ids:
        rows[qid]['alias_digest'] = alias_digest(aliases.get(qid, ()), refs, links)
        rows[qid]['links'] = links[qid]
    return rows, stages, excluded, mixed


def save(path, data):
    with path.open('x', encoding='utf-8') as output:
        json.dump(data, output, ensure_ascii=False, default=str, indent=2)
        output.flush()
        os.fsync(output.fileno())


def mappings(stages):
    return [dict(stage=n, old_id=a['id'], new_id=b['id'], final_id=b['id'],
                 old_no=a['question_number'], new_no=b['question_number'], final_no=b['question_number'],
                 version=a['version'], old_level=a['level'], final_level=b['level'])
            for n, stage in enumerate(stages, 1) for a, b in stage]


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


def group_digests(rows, stages):
    # xmin 仅用于同库锁内复核，pg_restore 后应能用原预演文件重放。
    groups = defaultdict(list)
    for pair in mappings(stages):
        groups[pair['final_id']].append(pair)
    result = {}
    for winner, pairs in groups.items():
        ids = [winner, *(p['old_id'] for p in pairs)]
        content = [{k: v for k, v in rows[qid].items() if k != 'stamp'} for qid in ids]
        result[str(winner)] = digest([pairs, content])
    return result


def approved_stages(path, database, protected, stages, groups):
    raw = path.read_bytes()
    summary = json.loads(path.with_name('summary.json').read_text())
    approval = json.loads(raw)
    check(summary['apply'] is False and summary['plan_sha256'] == sha256(raw).hexdigest()
          and approval['rule'] == RULE and approval['trace'] == summary['trace']
          and approval['database'] in {database, sync_engine.url.database}
          and approval['protected'] == digest(sorted(protected)), '预演文件、数据库或保护名单不符')
    approved = approval['groups']
    check(isinstance(approved, dict) and approved, '没有获准归并的完整组')
    stale = [qid for qid, value in approved.items() if qid not in groups or groups[qid] != value]
    check(not stale, f'预演后有 {len(stale)} 组发生变化，请重新预演：{stale[:5]}')
    selected = [[(a, b) for a, b in stage if str(b['id']) in approved] for stage in stages]
    return selected, summary['plan_sha256']


def revalidate(db, rows, ids, *, frozen=False):
    # 只重算参与者和扫描后发生变化的记录，防止并发新增或修订把其他题带入已批准组。
    refs, aliases = image_refs(db), aliases_for(db, ids)
    stamps = dict(db.execute(text("""select id, xmin::text from questions
        where merged_into_id is null and quality_status='active' and subject in ('math','数学')""")).tuples().all())
    check(ids <= stamps.keys(), '参与题目已失效，请重新预演')
    changed = {qid for qid, stamp in stamps.items() if qid not in rows or stamp != rows[qid]['stamp']
               or tuple(tuple(ref) for ref in refs.get(qid, ())) != rows[qid]['image_refs']}
    if frozen:
        check(not changed and stamps.keys() == rows.keys(), '分级归并扫描后题库已变化，请重新预演')
    check(not (changed & ids), '参与题目或图件已改变，请重新预演')
    keys = {formal_identity(rows[qid], images_for(rows[qid], refs[qid])) for qid in ids} if changed else set()
    current = db.execute(text(ROWS + ' and q.id = any(:ids)'),  # noqa: S608 - 固定谓词
                         {'schema': SCHEMA_VERSION, 'ids': list(ids | changed)}).mappings()
    members = all_members(ids, aliases)
    links = links_for(db, members)
    seen = set()
    for row in current:
        qid = row['id']
        if qid in changed:
            images = images_for(row, refs[qid])
            check(images is None or formal_identity(row, images) not in keys, '预演期间同组新增题目，请重新预演')
            continue
        seen.add(qid)
        check(all(rows[qid][k] == v for k, v in row.items())
              and rows[qid]['alias_digest'] == alias_digest(aliases.get(qid, ()), refs, links)
              and rows[qid]['links'] == links[qid],
              '参与题目、历史别名或引用已改变，请重新预演')
    check(seen == ids, '参与题目不齐全，请重新预演')
    check(members.isdisjoint(db.scalars(text(BUSY))), '参与题目有在途任务')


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


def visible_sources(db, ids):
    """复用题库原解析列表的发布凭证、版本和归属校验。"""
    return set(db.scalars(
        select(QuestionSolutionSource.id)
        .select_from(QuestionSolutionSource)
        .join(QuestionCandidate, QuestionCandidate.id == QuestionSolutionSource.candidate_id)
        .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .join(Question, Question.id == QuestionSolutionSource.question_id)
        .where(QuestionSolutionSource.question_id.in_(ids), annotated_job_clause(), published_target_clause())
    ))


def apply_plan(db, rows, pairs, report, trace, *, rule=RULE):
    db.execute(text('''create temporary table merge_map(
        old_id uuid primary key, new_id uuid not null, final_id uuid not null, stage int not null,
        check(old_id<>new_id and new_id=final_id and stage in (1,2))) on commit drop'''))
    db.execute(text('''insert into merge_map select * from jsonb_to_recordset(cast(:data as jsonb))
        as p(old_id uuid,new_id uuid,final_id uuid,stage int)'''), {'data': json.dumps(pairs, default=str)})
    db.execute(text('analyze merge_map'))
    lock_question_embedding_purpose(db)
    # 扫描和图片核验在锁外。锁内按当前读重新核对所有参与记录，拒绝并发改题或抢占。
    db.execute(text(MERGE_LOCK))
    ids = {p[k] for p in pairs for k in ('old_id', 'new_id')}
    revalidate(db, rows, ids, frozen=rule != RULE)
    visible = visible_sources(db, ids)
    check(not db.scalar(text('''select exists(select 1 from merge_map m join merge_map n on n.old_id=m.final_id)''')), '归并链异常')
    before = {name: [dict(r) for r in db.execute(text(stmt)).mappings()] for name, stmt in PREIMAGE.items()}
    save(report / 'before.json', before)
    # 逐项比较新旧记录，确保除题目外每个题次、候选、证据和图件均原样保留。
    db.execute(text('''create temporary table expected_refs on commit drop as
        select p.id,m.final_id,to_jsonb(p)-'question_id' payload,'paper' kind,m.old_id from paper_questions p join merge_map m on p.question_id=m.old_id
        union all select s.id,m.final_id,to_jsonb(s)-'question_id','source',m.old_id from question_solution_sources s join merge_map m on s.question_id=m.old_id
        union all select c.id,m.final_id,null,'candidate',m.old_id from question_candidates c join merge_map m on c.duplicate_of_question_id=m.old_id
        union all select q.id,m.final_id,null,'alias',m.old_id from questions q join merge_map m on q.merged_into_id=m.old_id'''))
    count = db.scalar(text('select count(*) from questions where merged_into_id is null'))
    for stage in (1, 2):
        params = {'stage': stage}
        for statement in REDIRECT:
            db.execute(text(statement), params)
        changed = db.execute(text('''update questions q set merged_into_id=m.new_id,version=q.version+1
            from merge_map m where m.stage=:stage and q.id=m.old_id and q.merged_into_id is null'''), params)
        check(changed.rowcount == sum(p['stage'] == stage for p in pairs), '归并数量不符')
    check(db.scalar(text('select count(*) from questions where merged_into_id is null')) == count - len(pairs), '题库总量不符')
    check(visible_sources(db, ids) == visible, '参与题目的可见原解析集合已改变')
    check(not db.scalar(text('''select exists(
        select 1 from merge_map m join questions q on q.id=m.old_id where q.merged_into_id is distinct from m.final_id
        union all select 1 from questions q join questions a on q.merged_into_id=a.id where a.merged_into_id is not null
        union all select 1 from expected_refs e left join paper_questions p on e.id=p.id
          where kind='paper' and (p.question_id is distinct from e.final_id or to_jsonb(p)-'question_id' is distinct from payload)
        union all select 1 from expected_refs e left join question_candidates c on e.id=c.id
          where kind='candidate' and c.duplicate_of_question_id is distinct from e.final_id
        union all select 1 from expected_refs e left join questions q on e.id=q.id
          where kind='alias' and q.merged_into_id is distinct from e.final_id
        union all select 1 from expected_refs e left join question_solution_sources s on e.id=s.id
          where kind='source' and (s.question_id is distinct from e.final_id or to_jsonb(s)-'question_id' is distinct from payload))''')), '题次或原解析校验失败')
    db.execute(text('''insert into audit_events(id,entity_type,entity_id,action,question_id,trace_id,changes,rule_version)
        select gen_random_uuid(),'question',old_id,'question.merged',final_id,:trace,
        jsonb_build_object('stage',stage,'target',new_id,'merged_into_id',final_id),:rule from merge_map'''), {'trace': trace, 'rule': rule})
    return {'before': count, 'after': count - len(pairs), 'redirected': {k: len(v) for k,v in before.items()},
            'visible_sources': len(visible), 'corpus_revision': bump_question_corpus_revision(db)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', required=True)
    parser.add_argument('--report-dir', type=Path, required=True)
    parser.add_argument('--protect-ids', type=Path, help='在途离线任务的题目 UUID 列表（JSON）')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--stems-only', action='store_true',
                        help='按题干正文、内嵌公式和有序选项查重，不生成归并计划')
    parser.add_argument('--preview-import-rules', action='store_true',
                        help='只读对比导入确定性规则，不生成可执行的归并计划')
    parser.add_argument('--approved-plan', type=Path, help='只读预演生成的 plan.json，须保留同目录 summary.json')
    args = parser.parse_args()
    if args.stems_only and (args.apply or args.approved_plan or args.preview_import_rules or args.protect_ids):
        parser.error('--stems-only 仅用于只读查重，不能与归并参数一起使用')
    if args.preview_import_rules and (args.apply or args.approved_plan):
        parser.error('--preview-import-rules 仅限只读，不能与 --apply 或 --approved-plan 一起使用')
    if args.apply != bool(args.approved_plan):
        parser.error('--apply 和 --approved-plan 必须一起使用')
    url = sync_engine.url
    check(url.host in {'localhost','127.0.0.1','::1'} and (args.database == url.database or args.database.endswith('_test')), '仅允许本机配置库或测试库')
    engine = create_engine(url.set(database=args.database), hide_parameters=True)
    trace = str(uuid4())
    report = args.report_dir / trace
    report.mkdir(mode=0o700, parents=True)
    entries = json.loads(args.protect_ids.read_text()) if args.protect_ids else []
    check(isinstance(entries, list) and all(isinstance(i, str) for i in entries), '保护名单应为 UUID 字符串列表')
    protected = {str(UUID(i)) for i in entries}
    comparison = []
    with Session(engine) as db, db.begin():
        db.execute(text('set transaction isolation level repeatable read, read only'))
        db.execute(text("set local lock_timeout='3000ms'"))
        check(db.scalar(text('select current_database()')) == args.database, '数据库身份错误')
        if args.stems_only:
            option_refs = image_refs(db, options_only=True)
            preview = stem_groups(db.execute(text(STEMS)).mappings(), option_refs)
            ids = [part[0]['id'] for group in preview.review for part in group]
            representatives = {row.id: row for row in db.execute(
                text('select id, stem_text, options_json from questions where id=any(:ids)'), {'ids': ids}
            )} if ids else {}
            cases = build_cases(preview.review, representatives, option_refs)
        else:
            rows, stages, excluded, mixed = plan(db, protected, preview_import_rules=args.preview_import_rules,
                                                 comparison=comparison)
    if args.stems_only:
        matched = sum(map(len, preview.matches))
        summary = dict(database=args.database, apply=False, trace=trace, stems_only=True, includes_options=True,
                       scanned=matched + preview.unique + len(preview.incomplete),
                       groups=len(preview.matches), matched=matched, excess=matched - len(preview.matches),
                       unique=preview.unique, incomplete=len(preview.incomplete),
                       baseline_groups=len(preview.baseline),
                       baseline_excess=sum(len(g) - 1 for g in preview.baseline),
                       review_groups=len(preview.review))
        save(report / 'stem_groups.json', preview.matches)
        save(report / 'baseline_groups.json', preview.baseline)
        save(report / 'review_candidates.json', preview.review)
        with (report / 'semantic_cases.jsonl').open('x', encoding='utf-8') as output:
            for case in cases:
                output.write(case.model_dump_json() + '\n')
        summary['cases_sha256'] = sha256((report / 'semantic_cases.jsonl').read_bytes()).hexdigest()
        (report / 'semantic_prompt.txt').write_text(PROMPT, encoding='utf-8')
        save(report / 'incomplete.json', preview.incomplete)
        save(report / 'summary.json', summary)
        sys.stdout.write(json.dumps(summary, ensure_ascii=False) + '\n')
        return
    groups = {} if args.preview_import_rules else group_digests(rows, stages)
    if args.apply:
        stages, approved_digest = approved_stages(args.approved_plan, args.database, protected, stages, groups)
    pairs = mappings(stages)
    summary = dict(database=args.database, apply=args.apply, trace=trace, scanned=len(rows), mixed_fingerprints=mixed,
                   excluded={k:len(v) for k,v in excluded.items()}, groups=len({p['final_id'] for p in pairs}),
                   stages=[{'groups':len({b['id'] for a,b in stage}), 'archived':len(stage)} for stage in stages])
    save(report / 'pairs.json', pairs)
    save(report / 'excluded.json', excluded)
    if args.preview_import_rules:
        comparison.sort(key=lambda item: item['question_numbers'])
        save(report / 'comparison.json', comparison)
        summary.update(preview_import_rules=True,
                       newly_allowed_groups=sum(item['after'] is None for item in comparison),
                       newly_blocked_groups=sum(item['before'] is None for item in comparison))
    elif args.apply:
        summary['plan_sha256'] = approved_digest
        summary['unapproved_groups'] = len(groups) - summary['groups']
        with Session(engine) as db, db.begin():
            db.execute(text('set transaction isolation level read committed'))
            db.execute(text("set local lock_timeout='3000ms'"))
            check(db.scalar(text('select current_database()')) == args.database, '数据库身份错误')
            summary.update(apply_plan(db, rows, pairs, report, trace))
    else:
        save(report / 'plan.json', dict(rule=RULE, trace=trace, database=args.database,
                                        protected=digest(sorted(protected)), groups=groups))
        summary['plan_sha256'] = sha256((report / 'plan.json').read_bytes()).hexdigest()
    save(report / 'summary.json', summary)
    sys.stdout.write(json.dumps(summary, ensure_ascii=False) + '\n')


if __name__ == '__main__':
    main()
