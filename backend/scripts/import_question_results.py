"""离线双卡及教材关联入库。默认只核对文件，--apply 提交，另加 --overwrite-ai 允许替换已有 AI 结果。"""

import argparse
import asyncio
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import quote
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import text  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402

from app.database import AsyncSessionLocal, async_engine  # noqa: E402
from app.models import Question  # noqa: E402
from app.models.question_metadata import QuestionMetadataAssessment, QuestionMetadataRun  # noqa: E402
from app.models.question_processing import QuestionProcessingResult, QuestionProcessingRun  # noqa: E402
from app.schemas.textbook import TextbookModelResult  # noqa: E402
from app.services.metadata.matrix import MATRIX_KEYS, matrix_label  # noqa: E402
from app.services.metadata.snapshot import MetadataRunFailure, current_snapshot_hash  # noqa: E402
from app.services.question_processing.schemas import TeachingSolutionCard  # noqa: E402
from app.services.textbooks.queries import textbook_views  # noqa: E402
from app.utils.errors import BusinessError  # noqa: E402


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def unique_keys(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), '重复 JSON 键')
    return result


def read_json(root, path):
    require(path.is_relative_to(root) and path.resolve(strict=True) == path, '文件路径无效')
    require(path.is_file() and path.stat().st_size <= 8 * 1024 * 1024, '文件类型或大小无效')
    raw = path.read_bytes()
    item = json.loads(raw, object_pairs_hook=unique_keys)
    require(isinstance(item, dict), '需要 JSON 对象')
    return item, hashlib.sha256(raw).hexdigest()


def handoffs(root):
    """支持逐卷和逐题两种验收回执，忽略退修记录和非 UUID 文件。"""
    for path in sorted((root / 'receipts').glob('*.json')):
        try:
            if str(UUID(path.stem)) != path.stem:
                continue
        except ValueError:
            continue
        doc, _ = read_json(root, path)
        if 'questions' in doc:
            require(doc['paper_id'] == path.stem, '整卷回执与卷号不符')
            for row in doc['questions']:
                require(row['paper_id'] == path.stem, '题次与整卷回执不符')
                yield row
        else:
            require(doc['question_id'] == path.stem, '单题回执与题号不符')
            yield doc


def read_result(root, batch, row):
    qid, paper = str(UUID(row['question_id'])), str(UUID(row['paper_id']))
    order = int(row['source_order'])
    # 原始分析及其全部证据由正式服务再校验。单纯来源标签异议可保留为待审建议。
    review = row.get('status') == '待复核' and row.get('analysis_needs_review') is True
    require((review or row.get('status') in {'待入库', '已交付本地预览', '已入库并回读'})
            and not row.get('errors') and not row.get('solver_review_reasons')
            and (review or not row.get('review_reasons')), '验收未通过')
    if 'result_sha256' in row:
        require(row['solution'] == row['analysis'] == '通过' and row['textbook'] == 'linked', '单题待复核')
        path = root / 'results' / f'{qid}.json'
        digest = row['result_sha256']
    else:
        require(all(row[k] is True for k in ('binding_ok', 'solution_pass', 'analysis_pass'))
                and row['textbook_status'] == 'linked' and row['solution_needs_review'] is False
                and (review or row['analysis_needs_review'] is False), '整卷内该题待复核')
        path = root / 'questions' / paper / f'{order}-{qid}.json'
        digest = row['sha256']
    item, actual = read_json(root, path)
    require(actual == digest, '交接后文件已改变')
    binding, supplement = item['binding'], item['supplement']
    require(isinstance(binding, dict) and isinstance(supplement, dict)
            and isinstance(item['card'], dict) and isinstance(supplement['analysis'], dict)
            and isinstance(item['issues'], list), '交接结构不完整')
    require(binding['batch'] == batch and all(binding[k] == row[k] for k in (
        'question_id', 'paper_id', 'source_order', 'question_no', 'version', 'input_hash', 'analysis_input_hash',
    )), '回执与交接版本不符')
    require(not supplement.get('review_reasons') and not supplement.get('review_owner')
            and all(isinstance(x, dict) and (x['blocking'] is False if 'blocking' in x else x.get('judgment') == '不阻断')
                    for x in item['issues']), '存在阻断疑点')
    require(TextbookModelResult.model_validate(supplement['textbook']).outcome == 'linked', '教材待复核')
    if review:
        analysis = supplement['analysis']
        require(analysis['source_tag_check']['verdict'] in {'unmatched', 'conflict'}
                or any(i['type'] in {'missing_solution', 'source_tag_conflict'} and i['severity'] != 'low'
                       for i in analysis['issues']), '仍有待审项')
    binding['result_sha256'] = actual
    return item, actual


async def verify(db, data, receipt):
    """提交前及提交后分别核实。后一次使用新会话，不能命中写入时的 identity map。"""
    qid = UUID(data['binding']['question_id'])
    question = await db.get(Question, qid)
    projection = await db.get(QuestionProcessingResult, qid)
    run = await db.get(QuestionProcessingRun, UUID(receipt['processing_run_id']))
    analysis_run = await db.get(QuestionMetadataRun, UUID(receipt['metadata_run_id']))
    assessment = await db.get(QuestionMetadataAssessment, UUID(receipt['assessment_id']))
    require(question and projection and projection.valid and run and run.status == 'ready'
            and run.question_id == qid and projection.run_id == run.id
            and projection.input_hash == run.input_hash == data['binding']['input_hash'], '解答记录不一致')
    stored = {k: v for k, v in run.result.items() if k in TeachingSolutionCard.model_fields}
    require(TeachingSolutionCard.model_validate(stored) == TeachingSolutionCard.model_validate(data['card']),
            '解答卡回读不符')
    raw = data['supplement']['analysis']
    scope = raw['assessment_scope']
    require(analysis_run and assessment and analysis_run.status == 'succeeded'
            and assessment.run_id == analysis_run.id and assessment.question_id == analysis_run.question_id == qid
            and analysis_run.course_scope == scope and assessment.input_hash == analysis_run.input_hash
            == await current_snapshot_hash(db, question, course_scope=scope), '分析记录不一致')
    for field in run.result['applied_fields']:
        require(field in ('answer_text', 'solution_text') and getattr(question, field) == analysis_run.input_snapshot[field],
                '解答正文与分析输入不一致')
    expected = matrix_label(*(raw['difficulty'][key]['level'] for key in MATRIX_KEYS))
    require(assessment.evidence.get('external_analysis_payload') == raw
            and assessment.difficulty_label == expected and assessment.evidence['courses']['assessment_scope'] == scope
            and [x['stable_id'] for x in assessment.knowledge_result['entries']] == [x['stable_id'] for x in raw['knowledge']]
            and [x['stable_id'] for x in assessment.evidence['methods']] == [x['stable_id'] for x in raw['methods']],
            '知识点、方法、范围或难度不一致')
    view = (await textbook_views(db, [qid])).get(qid)
    tb = TextbookModelResult.model_validate(data['supplement']['textbook'])
    require(view and view.revision == receipt['textbook_revision'], '教材版本或状态不一致')
    if receipt['textbook_status'].startswith('manual_'):
        require(view.source == 'manual' and receipt['textbook_status'] == 'manual_' + view.state, '人工教材状态不符')
    else:
        require(view.state == 'linked' and view.catalog_version == tb.catalog_version, '教材目录不符')
    def links(values):
        return sorted((v.scope_key, v.node_id, v.role, v.evidence) for v in values)
    if view.source != 'manual':
        require(links(view.links) == links(tb.links), '教材关联回读不符')
    current = all(getattr(question, f'current_{dim}_assessment_id') == assessment.id and
                  getattr(question, f'{dim}_applicability') == 'current' for dim in ('knowledge', 'difficulty'))
    require(current, '本批分析并非当前知识点和难度')
    return {'analysis_current': current, 'analysis_needs_review': bool(assessment.computed_result.get('needs_review')), 'difficulty': expected, 'textbook_source': view.source, 'nodes': [v.node_id for v in view.links]}


async def submit(data, *, existing_only, overwrite_ai=False):
    from app.services.question_processing.offline import save_offline

    require(not (existing_only and overwrite_ai), '仅补教材与覆盖 AI 结果不能同时使用')
    extra = data['supplement']
    async with AsyncSessionLocal.begin() as db:
        receipt = await save_offline(db, binding=data['binding'], card=data['card'], analysis=extra['analysis'],
                                     textbook=extra['textbook'], source='MathAgent offline ' + data['binding']['batch'],
                                     overwrite_ai=overwrite_ai)
        require(not existing_only or receipt['reused'], '仅允许复用已入库双卡')
        await db.flush()
        await verify(db, data, receipt)
    try:
        async with AsyncSessionLocal() as db:
            checked = await verify(db, data, receipt)
    except (ValueError, BusinessError, MetadataRunFailure, SQLAlchemyError) as exc:
        # 写入已提交。保留事务标识供对账，不能把回读冲突当作可直接重试的写入失败。
        if isinstance(exc, (BusinessError, MetadataRunFailure)):
            reason = exc.message
        elif type(exc) is ValueError:
            reason = str(exc)[:120]
        else:
            reason = type(exc).__name__
        return {**receipt, 'status': '已提交待核对', 'reason': reason}
    return {**receipt, **checked, 'status': '已入库并回读'}


def receipt_folder(root, database):
    if database == 'questionbank':
        return root / 'bank-receipts'
    return root / ('bank-receipts-' + quote(database, safe=''))


def write_receipt(folder, qid, record):
    folder.mkdir(mode=0o700, exist_ok=True)
    require(not folder.is_symlink(), '回执目录不允许符号链接')
    with tempfile.NamedTemporaryFile(mode='w', dir=folder, delete=False) as tmp:
        json.dump(record, tmp, ensure_ascii=False, indent=2)
        tmp.flush()
        os.fsync(tmp.fileno())
    if record['overwritten']:
        # 按写入任务及教材版本留存首次覆盖证据，重放只刷新最新状态。
        history = folder / 'history'
        history.mkdir(mode=0o700, exist_ok=True)
        require(not history.is_symlink(), '历史回执目录不允许符号链接')
        name = f"{qid}-{record['processing_run_id']}-{record['textbook_revision']}.json"
        os.link(tmp.name, history / name)
    os.replace(tmp.name, folder / f'{qid}.json')


async def execute(args):
    root = args.batch_dir.resolve(strict=True)
    require((root / 'receipts').is_dir(), '缺少 receipts 目录')
    if args.apply:
        require(async_engine.url.host in {'127.0.0.1', 'localhost', '::1'} and
                async_engine.url.database == args.database, '目标数据库不符')
        async with AsyncSessionLocal() as db:
            require(await db.scalar(text('SELECT current_database()')) == args.database, '实际库名不符')
    counts = Counter()
    folder = receipt_folder(root, args.database or async_engine.url.database)
    rows = list(handoffs(root))
    for row in rows:
        qid = str(UUID(row['question_id']))
        if args.question_id and qid not in args.question_id:
            continue
        if args.existing_only and row.get('status') != '已入库并回读':
            # 逐题交接文件保持原状，已保存状态以独立回执为准。事务内仍会核实双卡同源。
            if not (folder / f'{qid}.json').is_file():
                continue
            saved, _ = read_json(root, folder / f'{qid}.json')
            if (saved.get('status') != '已入库并回读' or saved.get('batch') != args.batch_id
                    or saved.get('question_id') != qid or saved.get('paper_id') != row['paper_id']
                    or saved.get('source_order') != row['source_order']):
                continue
        record = {'batch': args.batch_id, 'question_id': qid, 'paper_id': row['paper_id'], 'source_order': row['source_order']}
        try:
            data, digest = read_result(root, args.batch_id, row)
            record.update(result_sha256=digest, status='文件核对通过')
        except (KeyError, TypeError, ValueError, OSError) as exc:
            record.update(status='待复核', reason=str(exc)[:120] if type(exc) is ValueError else type(exc).__name__)
        else:
            if args.apply:
                try:
                    record.update(await submit(data, existing_only=args.existing_only, overwrite_ai=args.overwrite_ai))
                except (BusinessError, MetadataRunFailure) as exc:
                    record.update(status='待复核', reason=exc.message)
                except ValueError as exc:
                    record.update(status='待复核', reason=str(exc)[:120] if type(exc) is ValueError else type(exc).__name__)
        if record['status'] in ('已入库并回读', '已提交待核对'):
            record['database'] = args.database
            write_receipt(folder, qid, record)
        counts[record['status']] += 1
        sys.stdout.write(json.dumps(record, ensure_ascii=False) + '\n')
        sys.stdout.flush()
    require(counts, '未找到匹配的验收回执')
    sys.stderr.write(json.dumps(counts, ensure_ascii=False) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--batch-dir', type=Path, required=True)
    parser.add_argument('--batch-id', required=True)
    parser.add_argument('--question-id', action='append', help='可重复指定，仅处理这些题')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--existing-only', action='store_true', help='仅给已入库并回读的同源双卡补教材关联')
    mode.add_argument('--overwrite-ai', action='store_true', help='配合 --apply 用已校验结果替换旧 AI 内容，保留原卷及人工记录')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--database', help='提交时必须显式指定本机目标库名')
    args = parser.parse_args()
    if args.overwrite_ai and not args.apply:
        parser.error('--overwrite-ai 必须与 --apply 一起使用')
    if args.apply and not args.database:
        parser.error('--apply 必须指定 --database')
    asyncio.run(execute(args))


if __name__ == '__main__':
    main()
