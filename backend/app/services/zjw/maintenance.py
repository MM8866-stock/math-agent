"""组卷网维护记录只保存受控状态和时间。调度与展示使用同一 UTC 周期。"""

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, field_validator

CHECK_INTERVAL_HOURS = 2
CHECK_MINUTE = 17
HISTORY_LIMIT = 30
DUPLICATE_WINDOW = timedelta(minutes=2)
_OVERDUE = timedelta(hours=CHECK_INTERVAL_HOURS, minutes=10)

BackgroundSource = Literal["scheduled", "startup", "wake", "update"]
Source = Literal[BackgroundSource, "manual", "login", "renew"]
Action = Literal["check", "renew", "login"]
Outcome = Literal[
    "valid", "expired", "pending", "restricted", "failed", "cancelled", "timeout", "skipped",
]


class Event(BaseModel):
    at: AwareDatetime
    action: Action
    source: Source
    outcome: Outcome
    reason: str | None = None

    @field_validator("reason")
    @classmethod
    def safe_reason(cls, value: str | None) -> str | None:
        # 重新读取本地文件时同样只接受预设文案。
        if value is not None and value not in MESSAGES:
            raise ValueError("unknown maintenance reason")
        return value


class MaintenanceView(BaseModel):
    health: Literal["disabled", "unknown", "healthy", "overdue", "error"]
    last_background_at: AwareDatetime | None
    next_scheduled_at: AwareDatetime | None
    history: list[Event]


class Journal(BaseModel):
    owner: UUID
    last_background_at: AwareDatetime | None = None
    background_error: bool = False
    history: list[Event] = Field(default_factory=list, max_length=HISTORY_LIMIT)

    def append(self, event: Event) -> None:
        self.history = [event, *self.history[:HISTORY_LIMIT - 1]]
        if event.action == "check" and event.source in ("scheduled", "startup", "wake", "update"):
            self.last_background_at = event.at
            self.background_error = event.outcome == "failed"

    def project(self, enabled: bool, now: datetime, *, unreadable: bool = False) -> MaintenanceView:
        now = now.astimezone(UTC)
        planned = now.replace(hour=now.hour - now.hour % CHECK_INTERVAL_HOURS,
                              minute=CHECK_MINUTE, second=0, microsecond=0)
        if planned <= now:
            planned += timedelta(hours=CHECK_INTERVAL_HOURS)
        last = self.last_background_at
        if not enabled:
            health = "disabled"
        elif unreadable or self.background_error or (last and last > now):
            health = "error"
        elif last is None:
            health = "unknown"
        elif now - last > _OVERDUE or self._only_skipped_recently(now):
            health = "overdue"
        else:
            health = "healthy"
        return MaintenanceView(
            health=health, last_background_at=last,
            next_scheduled_at=planned if enabled else None, history=self.history,
        )

    def _only_skipped_recently(self, now: datetime) -> bool:
        # 跳过仍记录触发时间用于去重，但不能让一直没实际检测的任务看似正常。
        checks = [
            item for item in self.history
            if item.action == "check" and item.source in ("scheduled", "startup", "wake", "update")
        ]
        return bool(checks) and not any(
            item.outcome != "skipped" and now - item.at <= _OVERDUE for item in checks
        )


ProbeReason = Literal[
    "login_required", "captcha_required", "javascript_challenge", "access_restricted",
    "rate_limited", "unexpected_redirect", "unconfirmed", "request_failed",
    "credentials_invalid", "credentials_unconfigured", "renew_failed",
    "untrusted_login_origin",
]
PROBE_REASONS: dict[ProbeReason, str] = {
    "login_required": "组卷网登录态已失效，请在本机重新登录。",
    "captcha_required": "组卷网要求人工完成验证。",
    "javascript_challenge": "组卷网返回了浏览器校验页，请在本机处理。",
    "access_restricted": "组卷网限制了本次访问。",
    "rate_limited": "组卷网限制了访问频率。",
    "unexpected_redirect": "组卷网返回了意外的跳转，暂未确认登录态。",
    "unconfirmed": "组卷网返回的内容未能确认登录态。",
    "request_failed": "组卷网连接失败或响应超出巡检限制。",
    "credentials_invalid": "组卷网账号或密码校验失败，请重新核对本机凭据后重试。",
    "credentials_unconfigured": "未配置本机组卷网账号凭据，请先在本机配置凭据或手动登录。",
    "renew_failed": "自动续登未能完成，请在本机手动登录或稍后重试。",
    "untrusted_login_origin": "组卷网登录页来源校验未通过，已中止自动填充与写入，请检查网络环境后重试。",
}
LOGIN_REASONS: dict[str, str] = {
    "running": "组卷网实时登录画面已就绪，请在当前网页弹窗中完成扫码、短信或人机验证，成功后将自动保存并关闭。",
    "window_closed": "登录窗口已关闭，未完成组卷网登录。",
    "login_timeout": "等待组卷网登录超时，登录窗口已自动关闭，请重新尝试。",
    "browser_launch_failed": "无法打开组卷网登录窗口，请检查本机 Playwright Chromium 和网络后重试。",
    "cookie_write_failed": "登录已完成但未能安全写入本机登录态文件，请检查文件权限后重试。",
    "session_probe_failed": "已保存组卷网登录态，但复核连通性未确认，请点击「立即检测」。",
    "login_failed": "网页登录未能完成，请重试。",
    "interrupted": "登录窗口进程已中断，请重新点击「打开网页登录」。",
}
MISSING = "尚未保存登录态。"
SKIPPED = "根据上次结果暂停检测，未发起在线请求。"
SOURCE_BLOCKED = "组卷网采集受限，本次未检测登录态。确认来源可用后可单独检测，采集仍会保持暂停。"
SOURCE_COOLDOWN = "组卷网要求等待，本次未访问组卷网。请在等待结束后检测登录态。"
UNAVAILABLE = "登录态文件不可用，未能完成操作。"
BUSY = "其他操作正在处理登录态，本次已跳过。"
MESSAGES = frozenset((*PROBE_REASONS.values(), *LOGIN_REASONS.values(), MISSING, SKIPPED, SOURCE_BLOCKED,
                      SOURCE_COOLDOWN, UNAVAILABLE, BUSY))
