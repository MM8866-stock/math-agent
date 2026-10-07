"""试卷元数据编辑事务。"""

from app.api.dependencies import Identity
from app.models import Paper
from app.services.audit import append_audit_event
from app.utils.errors import BusinessError, ErrorCode


def assert_version(paper: Paper, version: int) -> None:
    """校验试卷版本号，不一致时抛版本冲突。"""
    if paper.version != version:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Paper version conflict")


async def update_paper(db, *, paper: Paper, values: dict, identity: Identity) -> Paper:
    """更新试卷字段并记录变更审计，返回更新后的试卷。"""
    changes = {}
    for field, value in values.items():
        old_value = getattr(paper, field)
        if old_value != value:
            changes[field] = {"old": old_value, "new": value}
            setattr(paper, field, value)
    await append_audit_event(
        db,
        entity_type="paper",
        entity_id=paper.id,
        action="paper.updated",
        actor=identity,
        changes=changes or None,
        context={"paper_id": paper.id},
    )
    await db.flush()
    return paper
