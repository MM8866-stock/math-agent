"""组卷网批次开跑前统一检查。

失败原因在启动前给出，而不是跑到中途才暂停。检查只读取本机状态，不访问组卷网、
不调用模型。任一 fail 项都会拒绝启动或恢复；warn 项只提示，不阻止。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import func, select

from app.models import ImportBatch, ImportBatchItem, ImportBatchItemStatus
from app.utils.errors import BusinessError, ErrorCode

CheckStatus = Literal["ok", "warn", "fail"]

# 组卷网服务端登录态实际约 6 小时过期，与磁盘 Cookie 自带的 expires 无关
# （见《组卷网持续导入缺陷与审核异常记录》第 7 条的实测）。
SERVER_SESSION_TTL = timedelta(hours=6)
# 剩余时间低于该值直接拒绝启动：一个条目的完整执行都可能跑不完。
MIN_REMAINING = timedelta(minutes=20)
# 单个待执行条目的保守耗时估算，用来判断剩余登录时间能否跑完整批。
PER_ITEM_ESTIMATE = timedelta(minutes=3)


@dataclass(frozen=True)
class PreflightCheck:
    """一项检查的结论；message 面向使用者，不含凭证、路径或 Cookie 内容。"""

    key: str
    status: CheckStatus
    message: str


def _login_check(batch_payload: dict, owner_id, pending: int, now: datetime) -> PreflightCheck | None:
    """解析版才需要组卷网登录；学生版不下载解析，不检查。"""
    if batch_payload.get("source_edition") != "annotated":
        return None
    from app.services.zjw.cookie_session import get_cookie_session

    view = get_cookie_session(owner_id)
    if view.status != "valid":
        return PreflightCheck(
            "zjw_login", "fail",
            view.reason or "组卷网登录态不可用，请先在设置页重新登录并检测。",
        )
    logged_in = max(
        (stamp for stamp in (view.refreshed_at, view.cookie_updated_at) if stamp is not None), default=None,
    )
    if logged_in is None:
        return PreflightCheck("zjw_login", "warn", "无法确定上次登录时间，无法估算登录态还能保持多久。")
    remaining = logged_in + SERVER_SESSION_TTL - now
    if remaining < MIN_REMAINING:
        minutes = max(0, int(remaining.total_seconds() // 60))
        return PreflightCheck(
            "zjw_login", "fail",
            f"组卷网登录态预计约 {minutes} 分钟后过期（服务端约 6 小时失效），请先重新登录再启动。",
        )
    needed = PER_ITEM_ESTIMATE * pending
    if remaining < needed:
        return PreflightCheck(
            "zjw_login", "warn",
            f"登录态预计还能保持约 {int(remaining.total_seconds() // 60)} 分钟，"
            f"{pending} 份试卷预计需要约 {int(needed.total_seconds() // 60)} 分钟，中途可能需要重新登录。",
        )
    return PreflightCheck("zjw_login", "ok", "组卷网登录态有效，剩余时间足够。")


def _source_gate_check() -> PreflightCheck:
    from app.services.zjw import source_gate

    gate = source_gate.status()
    if gate.paused:
        wait = f"，来源要求至少再等待 {gate.retry_after_seconds} 秒" if gate.retry_after_seconds else ""
        return PreflightCheck("source_gate", "fail", f"组卷网采集已暂停{wait}，请确认来源可用后在设置页恢复。")
    return PreflightCheck("source_gate", "ok", "组卷网采集未暂停。")


def _locator_check(batch_payload: dict) -> PreflightCheck | None:
    """解析版配图定位依赖 MinerU 服务地址与凭证；缺失会让每个条目在中途失败。"""
    from app.services.imports.recognition import require_zjw_solution_locator

    try:
        needed = require_zjw_solution_locator(batch_payload)
    except BusinessError as exc:
        return PreflightCheck("mineru", "fail", exc.message)
    return PreflightCheck("mineru", "ok", "MinerU 配置可用。") if needed else None


async def run_preflight(db, batch: ImportBatch, *, now: datetime | None = None) -> list[PreflightCheck]:
    """对一个批次执行全部检查，返回按固定顺序排列的结果。"""
    now = now or datetime.now(timezone.utc)
    payload = batch.input_payload or {}
    pending = int(await db.scalar(
        select(func.count(ImportBatchItem.id)).where(
            ImportBatchItem.batch_id == batch.id,
            ImportBatchItem.status.in_((ImportBatchItemStatus.discovered, ImportBatchItemStatus.queued)),
        )
    ) or 0)
    checks = [_source_gate_check()]
    for check in (_login_check(payload, batch.created_by, pending, now), _locator_check(payload)):
        if check is not None:
            checks.append(check)
    return checks


def assert_preflight(checks: list[PreflightCheck]) -> None:
    """存在 fail 项即拒绝，并把全部失败原因一次说清。"""
    failed = [check for check in checks if check.status == "fail"]
    if failed:
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE,
            "开跑前检查未通过：" + "；".join(check.message for check in failed),
        )
