"""用已封存的完整题面组生成单层计划。只读，严格子组不得由语义层代为归并。"""

import json
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy import text

from scripts import merge_questions as merge
from scripts.review_stem_candidates import Decision, build_cases, evaluate, load_cases


# 第二层还原第一层归档前的成员次序，防止把当前主记录当成当时的送审代表。
_SNAPSHOT = """
select id, question_number, stem_text, options_json, question_type, created_by_job_id,
       merged_into_id, version, xmin::text as stamp
from questions
where (merged_into_id is null or id=any(:archived))
  and quality_status='active' and subject in ('math','数学')
order by question_number, id
"""


def _members(group):
    return tuple((UUID(str(q['id'])), q['question_number']) for q in group)


def _strict_redirects(strict_pairs, strict):
    redirects = {}
    groups = defaultdict(set)
    for p in strict_pairs:
        old, new = UUID(str(p['old_id'])), UUID(str(p['new_id']))
        merge.check(p['stage'] == 1 and new == UUID(str(p['final_id'])) and p['new_no'] == p['final_no']
                    and old != new and old not in redirects, '第一层映射重复或目标不符')
        redirects[old] = p
        groups[new].update(((old, p['old_no']), (new, p['new_no'])))
    authorized = {frozenset(group) for group in strict}
    merge.check(not groups.keys() & redirects.keys() and all(frozenset(g) in authorized for g in groups.values()),
                '第一层映射必须对应快照中的完整严格组')
    return redirects


def _snapshot(db, refs, redirects, rows, representatives):
    archived = set()
    for row in db.execute(text(_SNAPSHOT), {'archived': list(redirects)}):
        if row.id in redirects:
            pair = redirects[row.id]
            merge.check(row.merged_into_id == UUID(str(pair['new_id'])) and row.question_number == pair['old_no']
                        and row.version == pair['version'] + 1, '第一层归档状态与映射不一致')
            archived.add(row.id)
        else:
            rows[row.id] = dict(id=row.id, stamp=row.stamp, image_refs=tuple(map(tuple, refs.get(row.id, ()))))
        if row.id in representatives:
            representatives[row.id] = row
        yield row._mapping
    merge.check(archived == redirects.keys() and all(UUID(str(p['new_id'])) in rows for p in redirects.values()),
                '第一层归档记录不齐全或主记录已失效')


def _approved_groups(db, source, tier, strict_pairs, refs, rows, skipped):
    summary = json.loads((source / 'summary.json').read_bytes())
    strict = [_members(g) for g in json.loads((source / 'stem_groups.json').read_bytes())]
    ids = [qid for g in strict for qid, _ in g]
    merge.check(summary['apply'] is False and summary['stems_only'] is True and summary['includes_options'] is True
                and len(strict) == summary['groups'] and all(len(g) > 1 for g in strict)
                and len(ids) == len(set(ids)) == summary['matched'], '严格组文件与预演统计不符')
    redirects = _strict_redirects(strict_pairs, strict)
    cases, decisions = [], {}
    if tier == 'semantic':
        cases = load_cases(source / 'semantic_cases.jsonl')
        receipts = [Decision.model_validate_json(line) for line in (source / 'decisions.jsonl').read_bytes().splitlines()]
        evaluate(cases, receipts)
        decisions = {d.case_id: d for d in receipts}

    representatives = {part.members[0]: None for case in cases for part in case.parts}
    option_refs = {qid: [r for r in files if r.role == 'stem' and r.option_label is not None]
                   for qid, files in refs.items()}
    preview = merge.stem_groups(_snapshot(db, refs, redirects, rows, representatives), option_refs)
    if tier == 'strict':
        current = {_members(group) for group in preview.matches}
        for group in strict:
            if group in current:
                yield [qid for qid, _ in group], None
            else:
                skipped.append(dict(reason='strict_group_changed', question_numbers=[n for _, n in group]))
        return

    candidates = json.loads((source / 'review_candidates.json').read_bytes())
    current = {tuple(map(_members, group)): group for group in preview.review}
    for candidate, case in zip(candidates, cases, strict=True):
        parts = tuple(map(_members, candidate))
        merge.check([[qid for qid, _ in g] for g in parts] == [p.members for p in case.parts],
                    '送审题号与候选成员不符')
        detail = dict(case_id=case.case_id, question_numbers=[n for g in parts for _, n in g])
        decision = decisions[case.case_id]
        if decision.verdict != 'same':
            skipped.append(dict(detail, reason=decision.verdict, review_reason=decision.reason))
            continue
        if parts not in current or build_cases([current[parts]], representatives, option_refs)[0] != case:
            skipped.append(dict(detail, reason='semantic_group_changed'))
            continue
        # 原始各子组必须分别收敛到唯一的、本组内的存活题号。
        winners = []
        for part in parts:
            live = [qid for qid, _ in part if qid in rows]
            if len(live) != 1 or any(UUID(str(redirects[qid]['new_id'])) != live[0]
                                     for qid, _ in part if qid not in rows):
                break
            winners.append(live[0])
        if len(winners) != len(parts):
            skipped.append(dict(detail, reason='strict_group_not_consolidated'))
        else:
            yield winners, detail


def _stem_images(row, refs):
    # 图片文件只校验题面，不以解析图等派生资源的可用性作为判同依据。
    stem_refs = [r for r in refs if r.role == 'stem']
    figures = row['figures'] if row['figures'] is not None else []
    if not isinstance(figures, list) or any(not isinstance(f, dict) for f in figures):
        return None
    projected = [f for f in figures if f.get('role') == 'stem']
    if any(r.position < 0 or r.position >= len(figures) or figures[r.position] != f
           for r, f in zip(stem_refs, projected)):
        return None
    ordered = [r if r.position == i else SimpleNamespace(**dict(r._mapping, position=i))
               for i, r in enumerate(stem_refs)]
    images = merge.images_for(dict(row, figures=projected), ordered)
    return images if images is not None and merge.verify_files(stem_refs) else None


def _winner(group):
    # 只选择已存在的一条完整记录。答解和加工状态仅用于同题后的选主。
    def score(r):
        return (r['manual'] or r['edited'], r['has_figure'], r['composer_eligible'],
                r['ready'] and r['assessed'], r['has_answer'] and r['has_solution'],
                r['has_answer'], r['original'], r['original_solution'], r['has_solution'])
    best = max(map(score, group))
    return merge.choose([r for r in group if score(r) == best])


def _select(group, aliases, refs, busy, protected, pinned, verified_figures, archived):
    ids = {r['id'] for r in group}
    members = merge.all_members(ids, aliases)
    if members & busy:
        return None, 'busy'
    if any(str(qid) in protected for qid in members):
        return None, 'in_flight_offline'
    if len({r['question_type'] for r in group}) > 1 or group[0]['question_type'] in (None, 'unknown'):
        return None, 'question_type_conflict'
    if sum(r['manual'] or r['edited'] for r in group) > 1:
        return None, 'manual_conflict'

    images = {}
    for r in group:
        qid = r['id']
        pics = _stem_images(r, refs.get(qid, ()))
        if pics is None:
            return None, 'invalid_stem_image'
        key = merge.formal_identity(r, pics)
        if key is None:
            return None, 'incomplete_material'
        # 本轮严格归档的成员已经通过原始子组重建，其余旧别名须与原主记录相符。
        for a in aliases.get(qid, ()):
            if a['id'] in archived:
                continue
            old_pics = _stem_images(a, refs.get(a['id'], ()))
            if old_pics is None or merge.formal_identity(a, old_pics) != key:
                return None, 'alias_identity_conflict'
        images[r['question_number']] = pics
        r['has_figure'] = any(label is None for label, _ in pics)
        r['composer_eligible'] = merge.explicit_high_school_math(SimpleNamespace(**r))

    if len({tuple(h for label, h in pics if label is None) for pics in images.values()}) > 1:
        if not any(all(proof.get(no) == [list(p) for p in pics] for no, pics in images.items())
                   for proof in verified_figures):
            return None, 'stem_image_review_required'
    winner = _winner(group)
    if pinned & ids:
        fixed = [r for r in group if r['id'] in pinned]
        if len(fixed) != 1 or (fixed[0] is not winner and (winner['manual'] or winner['edited']
                                                        or winner['has_figure'] and not fixed[0]['has_figure'])):
            return None, 'publication_conflict'
        winner = fixed[0]
    return winner, None


def build_tier(db, source: Path, tier: str, strict_pairs: list, protected: set[str],
               verified_figures: list[dict[int, list]] | None = None):
    """在同一只读快照内重建上次预演，返回供 apply_plan 锁内核验的 rows、pairs 和逐组跳过原因。"""
    merge.check(tier in ('strict', 'semantic') and (tier == 'semantic' or not strict_pairs), '归并层级不符')
    rows, skipped = {}, []
    refs = merge.image_refs(db)
    groups = list(_approved_groups(db, source, tier, strict_pairs, refs, rows, skipped))
    ids = {qid for group, _ in groups for qid in group}
    if not ids:
        return rows, [], skipped
    participants = db.execute(text(merge.ROWS + ' and q.id=any(:ids)'),
                              {'ids': list(ids), 'schema': merge.SCHEMA_VERSION}).mappings()
    loaded = set()
    for r in participants:
        qid = r['id']
        merge.check(qid not in loaded and rows[qid]['stamp'] == r['stamp'], '主记录重复或在扫描中发生变更')
        loaded.add(qid)
        rows[qid].update(r)
    merge.check(loaded == ids, '归并参与者不完整')
    aliases = merge.aliases_for(db, ids)
    busy = set(db.scalars(text(merge.BUSY)))
    # duplicate 的发布目标记录在不可改写的候选证据里，重定向会让这条原解析不可见。
    pinned = set(db.scalars(text("""
        select s.question_id from question_solution_sources s join question_candidates c on c.id=s.candidate_id
        where s.question_id=any(:ids) and c.status='duplicate'
          and c.split_evidence->>'published_question_id'=s.question_id::text
    """), {'ids': list(ids)}))
    archived = {UUID(str(p['old_id'])) for p in strict_pairs}
    stage = []
    for group_ids, detail in groups:
        group = [rows[qid] for qid in group_ids]
        winner, issue = _select(group, aliases, refs, busy, protected, pinned, verified_figures or [], archived)
        if issue:
            detail = detail or dict(question_numbers=[r['question_number'] for r in group])
            skipped.append(dict(detail, reason=issue))
        else:
            stage.extend((r, winner) for r in group if r is not winner)
    stage.sort(key=lambda pair: pair[0]['question_number'])
    ids = {r['id'] for pair in stage for r in pair}
    links = merge.links_for(db, merge.all_members(ids, aliases))
    for qid in ids:
        rows[qid]['links'] = links[qid]
        rows[qid]['alias_digest'] = merge.alias_digest(aliases.get(qid, ()), refs, links)
    return rows, merge.mappings([stage, []] if tier == 'strict' else [[], stage]), skipped
