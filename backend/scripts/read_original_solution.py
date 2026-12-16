"""供有 MathAgent 本机访问权限的操作者按正式题 UUID 只读核对原卷答解。"""

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from uuid import UUID

BACKEND = Path(__file__).resolve().parents[1]
if __name__ == '__main__':
    # Settings 的 .env 与封存图片的相对路径均以 backend 为基准。
    os.chdir(BACKEND)
sys.path.insert(0, str(BACKEND))

from sqlalchemy import select, text  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402

from app.database import AsyncSessionLocal  # noqa: E402
from app.models import (  # noqa: E402
    CandidateStatus, ImportJob, PaperQuestion, Question, QuestionCandidate, QuestionQuality, QuestionSolutionSource,
)
from app.services.questions.content_provenance import question_content_provenance  # noqa: E402
from app.services.questions.solution_sources import list_solution_sources, read_solution_source  # noqa: E402
from app.utils.errors import BusinessError  # noqa: E402

RUNTIME = BACKEND.parent / '.runtime'


async def lookup(db, question_id: UUID, *, paper_id=None, source_order=None, source_id=None, image=False):
    """文字属于正式题。原图按发布来源区分，不能把另一卷的答解当成本题次原文。"""
    if (paper_id is None) != (source_order is None) or (source_order is not None and source_order <= 0):
        raise ValueError('请同时指定试卷 UUID 和正整数卷内题序')
    question = await db.scalar(select(Question).where(
        Question.id == question_id, Question.quality_status == QuestionQuality.active,
    ))
    if question is None:
        raise ValueError('未找到有效正式题')
    items = (await list_solution_sources(db, question))['items']
    if paper_id is not None:
        items = [s for s in items if s['paper_id'] == paper_id and s['source_order'] == source_order]
    if source_id is not None:
        items = [s for s in items if s['id'] == source_id]
        if len(items) != 1:
            raise ValueError('原解析来源与题目或题次不匹配')
    if source_id is not None or (image and len(items) == 1):
        paper_id, source_order = items[0]['paper_id'], items[0]['source_order']

    text_matches = True
    if paper_id is not None:
        occurrence = await db.scalar(select(PaperQuestion).where(
            PaperQuestion.question_id == question.id, PaperQuestion.paper_id == paper_id,
            PaperQuestion.source_order == source_order,
        ))
        # 历史部分发布的原图可以有独立的发布凭证，未必有 PaperQuestion。
        if occurrence is None and not items:
            raise ValueError('题目与试卷题次不匹配')
        # 同一建题任务也会包含重复题。正式题文字只属于真正建题的那一次。
        text_matches = False
        if occurrence and occurrence.candidate_id and question.created_by_job_id:
            original_candidate = select(QuestionCandidate.id).join(
                ImportJob, ImportJob.id == QuestionCandidate.import_job_id,
            ).where(
                QuestionCandidate.id == occurrence.candidate_id,
                QuestionCandidate.status == CandidateStatus.approved,
                QuestionCandidate.source_order == source_order,
                ImportJob.paper_id == paper_id,
                ImportJob.id == question.created_by_job_id,
                ImportJob.id == occurrence.linked_by_job_id,
            )
            if items:
                original_candidate = original_candidate.join(
                    QuestionSolutionSource, QuestionSolutionSource.candidate_id == QuestionCandidate.id,
                ).where(QuestionSolutionSource.id.in_([s['id'] for s in items]))
            text_matches = await db.scalar(original_candidate) is not None

    provenance = question_content_provenance(question)
    result = {
        'question_id': str(question.id), 'version': question.version,
        'text_scope': 'question' if paper_id is None else 'occurrence' if text_matches else 'unverified_occurrence',
        'sources': [{**s, 'id': str(s['id']), 'paper_id': str(s['paper_id'])} for s in items],
        'image_status': 'not_requested' if items else 'no_source',
    }
    for key in ('answer', 'analysis', 'solution'):
        field = f'{key}_text'
        original = text_matches and provenance.get(key, {}).get('source') == 'original'
        result[field] = getattr(question, field) if original else None
    png = None
    if image and len(items) > 1:
        result['image_status'] = 'select_source'
    elif image and items:
        png = await db.run_sync(read_solution_source, question_id, items[0]['id'])
        result.update(image_status='verified', image_sha256=hashlib.sha256(png).hexdigest())
    return result, png


async def read_only(question_id, **options):
    async with AsyncSessionLocal(autoflush=False) as db:
        if db.bind.url.host not in {'127.0.0.1', 'localhost', '::1'}:
            raise ValueError('只支持本机 MathAgent 题库')
        try:
            await db.execute(text('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'))
            return await lookup(db, question_id, **options)
        finally:
            await db.rollback()


def save_image(png: bytes) -> Path:
    """仅在要求看图时创建私有临时副本，调用者不可指定任意写入路径。"""
    folder = RUNTIME / 'original-solution-images'
    for path in (RUNTIME, folder):
        path.mkdir(mode=0o700, exist_ok=True)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError('原图临时目录不安全')
    with tempfile.NamedTemporaryFile(dir=folder, suffix='.png', delete=False) as file:
        file.write(png)
    return Path(file.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('question_id', type=UUID, help='单道正式题 UUID')
    parser.add_argument('--paper-id', type=UUID, help='限定试卷，须同时指定 --source-order')
    parser.add_argument('--source-order', type=int, help='卷内题序，从 1 开始')
    parser.add_argument('--source-id', type=UUID, help='从 sources 中选择一个已发布来源')
    parser.add_argument('--image', action='store_true', help='将唯一匹配的已核验原图保存为本机临时 PNG')
    args = parser.parse_args()
    try:
        result, png = asyncio.run(read_only(**vars(args)))
        if png is not None:
            result['image_path'] = str(save_image(png))
    except (ValueError, BusinessError, SQLAlchemyError, OSError) as exc:
        if isinstance(exc, BusinessError):
            reason = exc.message
        elif type(exc) is ValueError:
            reason = str(exc)
        else:
            reason = type(exc).__name__
        sys.stderr.write(json.dumps({'error': reason}, ensure_ascii=False) + '\n')
        return 1
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
