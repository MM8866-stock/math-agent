"""按卷内出现记录对齐答卷。只对可精确比较的标准答案做程序判分。"""

import hashlib
import json
import re
from fractions import Fraction
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.models import AuditEvent, ImportJob, MetadataTaxonomyEntry, Paper, PaperQuestion, Question, QuestionCandidate
from app.models.import_job import ImportJobStatus
from app.models.question import QuestionQuality
from app.models.question_candidate import CandidateStatus
from app.schemas.learning_grading_items import MAX_ITEMS, GradeItem, RecognizedItem
from app.services.learning_catalog import Catalog
from app.services.imports.query_contracts import SUPERSEDED_SOURCE_ORDER_BASE, active_candidate_clause
from app.services.paper_composer.repository import reference_knowledge_basis
from app.services.questions.figure_duplicates import effective_figures, explicit_figure_tokens
from app.services.questions.normalization import strip_original_question_no
from app.services.questions.option_figures import assert_option_identity
from app.services.questions.queries import paper_original
from app.utils.errors import BusinessError, ErrorCode


def _invalid(message: str) -> BusinessError:
    return BusinessError(ErrorCode.VALIDATION_ERROR, message)


async def _knowledge(db: AsyncSession, question: Question) -> tuple[list[str], list[str]]:
    """返回知识点名称与目录编号。与组卷使用同一份已确认、未过期且题面摘要仍匹配的知识证据。"""
    basis = await reference_knowledge_basis(db, question=question, course_scope="hs_required_plus_selective")
    if not basis:
        return [], []
    ids = {entry["stable_id"] for entry in basis["matched_knowledge"]}
    rows = (await db.execute(
        select(MetadataTaxonomyEntry.stable_id, MetadataTaxonomyEntry.name).where(
            MetadataTaxonomyEntry.taxonomy_version_id == basis["taxonomy_version_id"],
            MetadataTaxonomyEntry.stable_id.in_(ids),
        ).order_by(MetadataTaxonomyEntry.stable_id)
    )).all()
    return list(dict.fromkeys(name for _, name in rows)), [stable_id for stable_id, _ in rows]


async def _lock_paper_questions(db: AsyncSession, paper_id: UUID) -> None:
    # 与审核发布一致，先锁任务再锁试卷。等待锁期间可能发生发布指针切换。
    current = select(Paper.current_result_job_id).where(Paper.id == paper_id)
    job_id = await db.scalar(
        select(ImportJob.id).where(ImportJob.id == current.scalar_subquery(), ImportJob.paper_id == paper_id)
        .with_for_update(read=True)
    )
    if job_id is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "试卷不存在或尚未完成入库")
    if await db.scalar(current.with_for_update(read=True)) != job_id:
        raise BusinessError(ErrorCode.SNAPSHOT_EXPIRED, "试卷已更新，请重新选择标准卷")

    await db.execute(
        select(QuestionCandidate.id).where(QuestionCandidate.import_job_id == job_id, active_candidate_clause())
        .order_by(QuestionCandidate.id).with_for_update(read=True)
    )
    occurrences = (await db.execute(
        select(PaperQuestion.question_id, PaperQuestion.candidate_id).where(PaperQuestion.paper_id == paper_id)
        .order_by(PaperQuestion.id).limit(MAX_ITEMS + 1).with_for_update(read=True)
    )).all()
    if len(occurrences) > MAX_ITEMS:
        raise _invalid(f"每次最多批改 {MAX_ITEMS} 题，请拆分试卷")

    # 多张卷可共用正式题，归并前的原题也可能提供本卷凭证。统一按主键顺序加锁并刷新缓存。
    originals = select(AuditEvent.question_id).where(
        AuditEvent.paper_id == paper_id, AuditEvent.import_job_id == job_id,
        AuditEvent.action == "question.published", AuditEvent.entity_type == "question_candidate",
        AuditEvent.candidate_id.in_([row.candidate_id for row in occurrences if row.candidate_id]),
    )
    await db.execute(
        select(Question).where(
            Question.id.in_([row.question_id for row in occurrences]) | Question.id.in_(originals)
        ).order_by(Question.id).with_for_update(read=True)
        .execution_options(include_merged_questions=True, populate_existing=True)
    )


async def paper_questions(db: AsyncSession, paper_id: UUID) -> list[dict]:
    """锁定后用新快照重读当前结果和原卷题序。漏链、旧链和未完成审核均不得生成残卷。"""
    await _lock_paper_questions(db, paper_id)
    candidate_count = (
        select(func.count(QuestionCandidate.id))
        .where(QuestionCandidate.import_job_id == ImportJob.id, active_candidate_clause())
        .correlate(ImportJob).scalar_subquery()
    )
    rows = (await db.execute(
        select(ImportJob.id, ImportJob.stage_outputs["question_review"], candidate_count,
               PaperQuestion, QuestionCandidate, Question)
        .select_from(Paper)
        .join(ImportJob, ImportJob.id == Paper.current_result_job_id)
        .outerjoin(PaperQuestion, PaperQuestion.paper_id == Paper.id)
        .outerjoin(QuestionCandidate, QuestionCandidate.id == PaperQuestion.candidate_id)
        .outerjoin(Question, Question.id == PaperQuestion.question_id)
        .where(Paper.id == paper_id, ImportJob.paper_id == paper_id, ImportJob.status == ImportJobStatus.succeeded)
        .options(
            load_only(PaperQuestion.id, PaperQuestion.linked_by_job_id, PaperQuestion.candidate_id,
                      PaperQuestion.source_order, PaperQuestion.question_no),
            load_only(QuestionCandidate.import_job_id, QuestionCandidate.source_order,
                      QuestionCandidate.status, QuestionCandidate.duplicate_of_question_id),
        )
        .order_by(PaperQuestion.source_order)
        .limit(MAX_ITEMS + 1)
        .execution_options(populate_existing=True)
    )).all()
    if not rows:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "试卷不存在或尚未完成入库")
    if rows[0][3] is None:
        raise _invalid("试卷尚无正式题目，请先完成导入和审核")
    if len(rows) > MAX_ITEMS:
        raise _invalid(f"每次最多批改 {MAX_ITEMS} 题，请拆分试卷")
    job_id, review, count = rows[0][:3]
    if (count and count != len(rows)) or (
        review is not None and (
            not isinstance(review, dict) or review.get("status") != "finalized"
            or review.get("partial") or review.get("rejected_count")
            or review.get("published_count") != len(rows) or review.get("current_result_replaced") is False
        )
    ):
        raise _invalid("试卷仍有未入库的题目，请先完成整卷审核")
    questions = []
    for _, _, _, occurrence, candidate, question in rows:
        if (
            question is None or question.quality_status != QuestionQuality.active
            or not question.stem_text.strip() or occurrence.source_order >= SUPERSEDED_SOURCE_ORDER_BASE
            or occurrence.linked_by_job_id not in (None, job_id)
            or (candidate is None and (count or occurrence.linked_by_job_id is None))
            or (candidate is not None and (
                candidate.import_job_id != job_id or candidate.source_order != occurrence.source_order
                or candidate.status not in (CandidateStatus.approved, CandidateStatus.duplicate)
                or (candidate.status == CandidateStatus.duplicate and candidate.duplicate_of_question_id != question.id)
            ))
        ):
            raise _invalid("试卷题目未正式入库或与当前导入结果不符，请先核对原卷")
        # 正式题可能归并到其他试卷的主记录，优先读取本卷此次建题的原始凭证。
        original = await paper_original(db, question.id, paper_id, occurrence.source_order)
        raw_options = original["options_json"] if original else question.options_json
        options = raw_options
        assert_option_identity(options)
        if options is not None:
            # 只发送选项内容，旧版数组保留原顺序，不推断未声明的标签。
            entries = options["options"] if isinstance(options, dict) else options
            options = {"options": [
                {key: value for key, value in entry.items() if key in {"label", "text", "key"}}
                if isinstance(entry, dict) else entry for entry in entries
            ]}
        stem = original["stem_text"] if original else question.stem_text
        figures = effective_figures(original["figures"] if original else question.figures)
        # 模型收到的参考卷只有文字，不能用答题卡上的答案补全缺失图形。
        requires_figure = bool(explicit_figure_tokens([stem, raw_options])) or any(
            not isinstance(figure, dict) or figure.get("role") != "solution"
            for figure in figures or []
        ) or any(
            not (entry if isinstance(entry, str) else entry["text"]).strip()
            for entry in (options or {}).get("options", [])
        )
        reference = ((original["answer_text"] if original else question.answer_text) or "").strip() or None
        provenance = original["content_provenance"] if original else question.content_provenance
        answer_source = provenance.get("answer") if isinstance(provenance, dict) else None
        if isinstance(answer_source, dict) and answer_source.get("source") == "ai_generated":
            # 题库中另行生成的解答没有原卷答案的权威性。
            reference = None
        if not stem.strip():
            raise _invalid("原卷题面不完整，请先核对题库中的原题")
        revision = json.dumps([stem, raw_options, figures], ensure_ascii=False, sort_keys=True)
        knowledge, knowledge_ids = await _knowledge(db, question)
        questions.append({
            "_revision": hashlib.sha256(revision.encode()).hexdigest(),
            "key": str(occurrence.id),
            "number": (occurrence.question_no or "").strip() or str(occurrence.source_order),
            "kind": question.question_type.value,
            "stem": strip_original_question_no(stem, occurrence.question_no).strip(),
            "reference": reference,
            "options": options,
            "knowledge": knowledge,
            "knowledge_ids": knowledge_ids,
            "requires_figure": requires_figure,
        })
    return questions


def _literal(text: str) -> str:
    # 只脱去整项的数学定界符，不做 NFKC（如 2² 不能被折成 22）。
    text = text.strip()
    for left, right in (("$$", "$$"), ("$", "$"), (r"\(", r"\)"), (r"\[", r"\]")):
        if text.startswith(left) and text.endswith(right):
            text = text[len(left):-len(right)].strip()
            break
    return text.translate(str.maketrans("０１２３４５６７８９．＋－−／", "0123456789.+--/"))


def _number(text: str) -> Fraction | None:
    value = _literal(text)
    if re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", value):
        return Fraction(value)
    ratio = re.fullmatch(r"([+-]?[0-9]+)\s*/\s*([0-9]+)", value)
    if not ratio:
        ratio = re.fullmatch(r"([+-]?)\\[dt]?frac\s*\{([0-9]+)\}\s*\{([0-9]+)\}", value)
        if not ratio:
            return None
        sign, numerator, denominator = ratio.groups()
        numerator = sign + numerator
    else:
        numerator, denominator = ratio.groups()
    return Fraction(int(numerator), int(denominator)) if int(denominator) else None


def _choices(text: str) -> frozenset[str] | None:
    value = _literal(text).translate(str.maketrans("ＡＢＣＤＥＦＧＨａｂｃｄｅｆｇｈ", "ABCDEFGHabcdefgh"))
    if not re.fullmatch(r"[a-hA-H](?:[\s,，、]*[a-hA-H]){0,7}", value):
        return None
    letters = re.findall(r"[A-H]", value.upper())
    return frozenset(letters) if len(set(letters)) == len(letters) else None


def _multiple_choice_mismatch(answer: str, reference: str) -> bool:
    chosen, expected = _choices(answer), _choices(reference)
    return bool(chosen and expected and chosen != expected and max(len(chosen), len(expected)) > 1)


def _compare(kind: str, answer: str, reference: str) -> bool | None:
    if max(len(answer), len(reference)) > 128:
        return None
    if kind == "choice":
        chosen, expected = _choices(answer), _choices(reference)
        if not chosen or not expected:
            return None
        if chosen == expected:
            return True
        # 多选漏选是否有分取决于评分细则，不能按单选题规则判零。
        return False if len(chosen) == len(expected) == 1 else None
    if kind == "fill_blank":
        actual, expected_number = _number(answer), _number(reference)
        if actual is not None and expected_number is not None:
            return actual == expected_number
    return None


def _review(row: GradeItem, reason: str) -> GradeItem:
    return GradeItem.model_validate({
        **row.model_dump(), "status": "uncertain", "score": None, "source": "review",
        "diagnosis": reason, "advice": "请对照原卷核对作答和评分依据，再确认本题得分。",
    })


def _rule(row: GradeItem, correct: bool) -> GradeItem:
    """判对时清除错因；判错时保留模型给出的错因，缺失则显示未分类。"""
    choice = row.kind == "choice"
    field = "所选选项" if choice else "填写的数值"
    advice = "可复述所选选项成立的理由。" if choice else "可将结果代入原条件验算。"
    if not correct:
        advice = "逐项核对题设条件，排除不成立的选项。" if choice else "检查计算步骤、正负号与分母，再代入验算。"
    return GradeItem.model_validate({
        **row.model_dump(), "source": "rule", "status": "correct" if correct else "incorrect",
        "score": (row.full_score if correct else 0) if row.full_score is not None else None,
        "diagnosis": f"{field}与标准答案{'一致' if correct else '不一致'}。", "advice": advice,
        **({"error_cause": None, "pitfall_ids": [], "pitfalls": []} if correct else {}),
    })


def regrade_item(item: GradeItem, answer: str | None, full_score: float | None) -> GradeItem:
    """更正后仅重算有标准卷依据的客观题，不保留已失效的旧分数与模型诊断。"""
    row = GradeItem.model_validate({
        **item.model_dump(), "answer": answer, "full_score": full_score, "score": None,
    })
    if item.source != "manual" and row.answer == item.answer and row.full_score == item.full_score:
        return item
    if row.answer == item.answer and item.source == "review":
        return row
    if row.reference_source == "paper" and row.answer and row.reference:
        correct = _compare(row.kind, row.answer, row.reference)
        if correct is not None:
            return _rule(row, correct)
    if item.source == "manual":
        return _review(row, "已清除人工评分，缺少可自动核算的标准答案或评分细则。")
    return _review(row, "作答或满分已更正，原有判分依据需重新核对。")


def _grade(row: GradeItem) -> GradeItem:
    if row.status == "uncertain" or row.page is None:
        return _review(row, row.diagnosis or "无法可靠定位或辨认本题作答。")
    if not row.stem or not row.reference or row.kind == "unknown":
        return _review(row, "缺少可信题面、题型或参考答案，暂不判分。")
    if row.status == "blank":
        if row.answer or row.score not in (None, 0):
            return _review(row, "空白判定与已识别的作答或分数冲突。")
    elif not row.answer:
        return _review(row, "没有可核对的作答，不能确定是否空白。")
    elif row.kind == "choice" and _multiple_choice_mismatch(row.answer, row.reference):
        return _review(row, "多选题作答与参考答案不一致，请按原卷评分细则核定得分。")
    elif row.reference_source == "paper":
        correct = _compare(row.kind, row.answer, row.reference)
        if correct is not None:
            result = _rule(row, correct)
            if row.status != result.status or (row.score is not None and row.score != result.score):
                return _review(row, "识别建议与标准答案核算结果冲突。")
            # 分值依照标准卷核算，具体的失误和订正建议保留为模型分析。
            if row.diagnosis and row.advice:
                result.diagnosis = row.diagnosis
                result.advice = row.advice
            return result
    if not row.diagnosis or not row.advice:
        return _review(row, "缺少可复核的判分说明或针对本题的建议。")
    if row.full_score is None and row.score is None:
        # 作业等未标分值的题按对错出结果；入档成绩前由老师补齐分值。
        if row.status in ("incorrect", "partial") and row.error_cause is None:
            return _review(row, "模型未给出错因，请核对后选择错因。")
        return _model_reference_note(row)
    if row.full_score is None or row.score is None:
        return _review(row, "未能确认本题满分或得分。")
    if (
        (row.status == "correct" and row.score != row.full_score)
        or (row.status == "partial" and not 0 < row.score < row.full_score)
        or (row.status in ("incorrect", "blank") and row.score != 0)
    ):
        return _review(row, "识别建议与分值不符。")
    if row.status in ("incorrect", "partial") and row.error_cause is None:
        return _review(row, "模型未给出错因，请核对后选择错因。")
    return _model_reference_note(row)


def _model_reference_note(row: GradeItem) -> GradeItem:
    if row.reference_source == "model":
        # 自行推导的参考答案即使可按字面比较，也只能作为待教师确认的建议。
        if row.answer:
            same = _compare(row.kind, row.answer, row.reference)
            if same is not None and (row.status == "correct") != same:
                return _review(row, "建议得分与模型推导的参考答案不符，请核对。")
        prefix = "参考答案由模型推导，请复核。"
        if len(prefix) + len(row.diagnosis) <= 4_000:
            row.diagnosis = prefix + row.diagnosis
    return row


def _display_stem(question: dict) -> str:
    """沿用原卷显式选项标签，旧文本选项只展示原文。"""
    lines = [question["stem"]]
    for entry in (question.get("options") or {}).get("options", []):
        if isinstance(entry, str):
            lines.append(entry)
        else:
            label = entry.get("label", entry.get("key"))
            lines.append(f"{label}. {entry['text'].strip() or '（请查看原卷配图）'}")
    return "\n".join(lines)


def _suggestion(item: RecognizedItem, catalog: Catalog, paper: dict | None = None) -> GradeItem:
    values = item.model_dump()
    if paper:
        values.update(paper)
    # 标准答案、确认过的知识点分别优先，不将模型建议伪装成题库元数据。
    reference = values["reference"] or item.reference
    from_paper = bool(paper and paper["knowledge"])
    knowledge_ids = paper["knowledge_ids"] if from_paper else list(dict.fromkeys(item.knowledge_ids))
    knowledge = paper["knowledge"] if from_paper else [catalog.knowledge[key] for key in knowledge_ids]
    pitfall_ids = list(dict.fromkeys(item.pitfall_ids))
    if values["status"] in ("correct", "blank") and (item.error_cause or pitfall_ids):
        # 单题判定自相矛盾只影响这一题：保留模型的错因建议，交老师复核。
        label = "全对" if values["status"] == "correct" else "未作答"
        values.update(status="uncertain", score=None, diagnosis=f"模型判为{label}却给出错因，判定自相矛盾，请核对。"
                      + values["diagnosis"])
    return GradeItem.model_validate({
        **values, "source": "model", "reference": reference, "knowledge": knowledge, "knowledge_ids": knowledge_ids,
        "pitfall_ids": pitfall_ids, "pitfalls": [catalog.pitfalls[key] for key in pitfall_ids],
        "reference_source": "paper" if paper and paper["reference"] else "model" if reference else "none",
        "knowledge_source": "paper" if from_paper else "model" if knowledge else "none",
    })


def _from_paper(question: dict, recognized: RecognizedItem | None, catalog: Catalog | None, *, uploaded: bool) -> GradeItem:
    fixed = {name: question[name] for name in ("key", "number", "stem", "kind", "reference", "knowledge", "knowledge_ids")}
    fixed["stem"] = _display_stem(question)
    if recognized is None:
        return GradeItem(
            **fixed, answer=None, full_score=None, score=None, status="uncertain", source="review", page=None,
            error_cause=None, pitfall_ids=[], pitfalls=[],
            reference_source="paper" if fixed["reference"] else "none",
            knowledge_source="paper" if fixed["knowledge"] else "none",
            diagnosis="答卷未能匹配此题，未计为零分。" if uploaded else "等待录入学生作答及本题满分。",
            advice="请对照原卷补充作答和分值。",
        )
    if recognized.kind != fixed["kind"] or recognized.number != fixed["number"]:
        # 无法对应的作答、知识点、分数、参考解都不能挂到另一道题上。
        return _review(_from_paper(question, None, catalog, uploaded=True), "识别的题号或题型与标准卷不符，请核对是否选错试卷。")
    row = _suggestion(recognized, catalog, fixed)
    if (fixed["reference"] and recognized.reference and fixed["reference"] != recognized.reference
            and _compare(row.kind, fixed["reference"], recognized.reference) is not True):
        return _review(row, "模型引用的答案与标准卷不符。")
    if row.reference_source == "model" and not recognized.stem:
        return _review(row, "未识别到完整题面，无法核验模型推导的参考答案。")
    if question.get("requires_figure") and not (
        row.reference_source == "paper" and row.answer and row.reference
        and _compare(row.kind, row.answer, row.reference) is not None
    ):
        return _review(row, "原卷包含题干或选项配图，当前无法核实完整图形，请对照原卷判分。")
    return _grade(row)


def grade_items(
    questions: list[dict], recognized: list[dict], page_count: int, catalog: Catalog | None = None,
) -> list[GradeItem]:
    """按 occurrence 而非数组位置对齐。缺项保留待核对行，多余项显式返回失败。

    catalog 是识别时附给模型的知识目录，有识别结果时必须提供，用于把编号换成名称。
    """
    if recognized and catalog is None:
        raise ValueError("识别结果必须连同所用知识目录一起判分")
    if (type(page_count) is not int or page_count < 0 or (not page_count and recognized)
            or not (questions or recognized) or max(len(questions), len(recognized)) > MAX_ITEMS):
        raise _invalid("请提供有效的标准卷或可识别的学生答卷，并核对题目数量")
    try:
        rows = [RecognizedItem.model_validate(raw) for raw in recognized]
        if any(row.page is not None and row.page > page_count for row in rows):
            raise _invalid("识别结果指向不存在的答卷页，请重新核对")
        if not questions:
            if any(row.key is not None for row in rows) or len({row.number for row in rows}) != len(rows):
                raise _invalid("答卷题号重复或关联来源不明，请核对原卷")
            items = [_grade(_suggestion(row, catalog)) for row in rows]
        else:
            keys = {question["key"] for question in questions}
            by_key = {row.key: row for row in rows}
            if len(keys) != len(questions) or len(by_key) != len(rows) or not by_key.keys() <= keys:
                raise _invalid("答卷包含重复题目或不属于标准卷的题目，请核对所选试卷")
            items = [_from_paper(q, by_key.get(q["key"]), catalog, uploaded=page_count > 0) for q in questions]
        if rows and all(row.status == "blank" for row in rows):
            return [
                _review(item, "整份答卷未识别到作答，请核对是否上传了空卷或选错了试卷。")
                if item.status == "blank" else item for item in items
            ]
        return items
    except ValidationError:
        raise _invalid("答卷题目或分值格式不正确，请核对后重试") from None
