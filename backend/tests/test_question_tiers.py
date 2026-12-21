"""题库分级归并的批准、整组边界与撤销凭据。仅使用内存数据。"""

from hashlib import sha256
import json
from uuid import uuid4

import pytest

from scripts import merge_question_tiers as cli
from scripts import question_tier_plan as planner
from scripts import rollback_question_tiers as undo

pytestmark = pytest.mark.unit


def test_approval_binds_layer_and_participants(tmp_path):
    plan = dict(tier='semantic', participants='checked', first='first', source='snapshot')
    path = tmp_path / 'plan.json'
    path.write_text(json.dumps(plan))
    summary = dict(apply=False, plan_sha256=sha256(path.read_bytes()).hexdigest())
    (tmp_path / 'summary.json').write_text(json.dumps(summary))
    cli.approved(path, plan)
    for k in plan:
        with pytest.raises(RuntimeError):
            cli.approved(path, dict(plan, **{k: 'other'}))
    path.write_text(json.dumps(dict(plan, tier='strict')))
    with pytest.raises(RuntimeError):
        cli.approved(path, dict(plan, tier='strict'))


def test_strict_history_requires_complete_groups():
    a, b, c = uuid4(), uuid4(), uuid4()
    strict = [((a, 1), (b, 2), (c, 3))]
    first = dict(stage=1, old_id=a, old_no=1, new_id=b, new_no=2, final_id=b, final_no=2)
    second = dict(first, old_id=c, old_no=3)
    assert set(planner._strict_redirects([first, second], strict)) == {a, c}
    for items in [[first], [first, first], [first, dict(second, stage=2)], [first, dict(second, old_no=999)]]:
        with pytest.raises(RuntimeError):
            planner._strict_redirects(items, strict)


def _question(n):
    return dict(id=uuid4(), question_number=n, question_type='fill_blank', subject='math', stem_text='看图求值',
                options_json=None, manual=False, edited=False, original=False, original_solution=False, ready=False,
                knowledge=False, difficulty=False, assessed=False, level=None, linked=False, difficulty_label=None,
                has_answer=True, has_solution=True, answer_text=str(n))


def test_images_require_one_complete_proof_and_ignore_answers(monkeypatch):
    a, b = _question(1), _question(2)
    monkeypatch.setattr(planner.merge, 'explicit_high_school_math', lambda row: True)
    monkeypatch.setattr(planner, '_stem_images', lambda row, refs: ((None, str(row['question_number'])),))
    def select(proofs, **overrides):
        args = dict(group=[a, b], aliases={}, refs={}, busy=set(), protected=set(), pinned=set(),
                    verified_figures=proofs, archived=set())
        return planner._select(**(args | overrides))
    left = {1: [[None, '1']]}
    right = {2: [[None, '2']]}
    proof = [left | right]
    assert select([left, right]) == (None, 'stem_image_review_required')
    assert select([{1: [[None, 'x']]} | right]) == (None, 'stem_image_review_required')
    assert select(proof) == (a, None)
    assert select(proof, busy={a['id']}) == (None, 'busy')
    assert select(proof, protected={str(b['id'])}) == (None, 'in_flight_offline')
    assert select(proof, pinned={a['id'], b['id']}) == (None, 'publication_conflict')
    b['edited'] = True
    assert select(proof) == (b, None)
    a['manual'] = True
    assert select(proof) == (None, 'manual_conflict')


def test_semantic_preflight_checks_strict_before_image(tmp_path):
    (tmp_path / 'pairs.json').write_text('[]')
    (tmp_path / 'rollback.json').write_text('{}')
    with pytest.raises(FileNotFoundError, match='before.json'):
        cli.first_batch(None, tmp_path)


def test_corrupt_reference_manifest_is_rejected(tmp_path):
    (tmp_path / 'pairs.json').write_text('[]')
    (tmp_path / 'before.json').write_text('{}')
    (tmp_path / 'rollback.json').write_text(json.dumps(dict(trace=str(uuid4()), rule=undo.RULE, tier='strict',
        pairs_sha256=sha256(b'[]').hexdigest(), before_sha256='bad')))
    with pytest.raises(RuntimeError, match='凭据版本或文件摘要不匹配'):
        undo.rollback(None, tmp_path)


def test_restore_by_link_id_when_several_sources_share_one_target():
    before = dict(papers=[dict(id='p1', question_id='a'), dict(id='p2', question_id='b')],
                  aliases=[dict(id='old', merged_into_id='a')], sources=[], candidates=[])
    assert list(undo._redirects(before, {'a': 'c', 'b': 'c'})) == [
        ('paper', 'p1', 'a', 'c'), ('paper', 'p2', 'b', 'c'), ('alias', 'old', 'a', 'c')]


def test_strict_version_increment_needs_semantic_undo_audit():
    qid = uuid4()
    class Audit:
        def execute(self, query, params):
            return [(qid, dict(original_version=3, restored_version=5))]
    undo._check_versions(Audit(), 'strict', {str(qid): 3}, {str(qid): 5})
    for layer, old, new in [('strict', 1, 3), ('semantic', 3, 5), ('strict', 3, 4)]:
        with pytest.raises(RuntimeError):
            undo._check_versions(Audit(), layer, {str(qid): old}, {str(qid): new})
