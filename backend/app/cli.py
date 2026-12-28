"""共享题库后端命令行入口。

提供本机账号管理和数据库优先的模型运维，供 Mac 原生运维显式执行；
命令从项目 Settings 读取 `SILICONFLOW_API_KEY` / `SILICONFLOW_API_URL`，使用固定系统
Identity 记录审计，成功只输出 action / binding id / dimension，失败输出稳定错误码并以
非零退出。任何路径都不读出或打印明文密钥。
"""

import argparse
import asyncio
import getpass
import json
import sys
import uuid
import warnings

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.database import AsyncSessionLocal, SyncSessionLocal
from app.services.settings.model_providers import get_model_http_gateway
from app.services.settings.provider_catalog import list_provider_presets
from app.services.settings.hub_preflight import run_model_hub_preflight
from app.services.settings.runtime_model import (
    RuntimeModelResult,
    configure_runtime_embedding,
    replace_temporary_provider_key,
    runtime_model_status,
)
from app.utils.errors import BusinessError, ErrorCode

# 固定系统操作者身份；审计的 created_by 列非空，需要一个稳定 UUID。
_SYSTEM_IDENTITY = Identity(
    user_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
    role=UserRole.admin,
)


def _print_result(result: RuntimeModelResult) -> None:
    fields = [f"action={result.action}", f"status={result.status}"]
    if result.binding_id is not None:
        fields.append(f"binding_id={result.binding_id}")
    if result.dimension is not None:
        fields.append(f"dimension={result.dimension}")
    print(" ".join(fields))


async def _run_model_status() -> int:
    async with AsyncSessionLocal() as session:
        status = await runtime_model_status(session)
    print(status)
    return 0


async def _run_configure(*, replace_temporary_key: bool) -> int:
    api_key = settings.SILICONFLOW_API_KEY
    api_url = settings.SILICONFLOW_API_URL
    gateway = get_model_http_gateway()
    async with AsyncSessionLocal() as session:
        if replace_temporary_key:
            result = await replace_temporary_provider_key(
                session,
                api_key=api_key,
                actor=_SYSTEM_IDENTITY,
                gateway=gateway,
            )
        else:
            result = await configure_runtime_embedding(
                session,
                api_key=api_key,
                api_url=api_url,
                actor=_SYSTEM_IDENTITY,
                gateway=gateway,
            )
    _print_result(result)
    return 0


async def _run_model_hub_preflight(*, check_network: bool) -> int:
    """输出脱敏预检 JSON；异常数据以退出码 1 供自动化脚本识别。"""

    async with AsyncSessionLocal() as session:
        report = await run_model_hub_preflight(session, check_network=check_network)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report["status"] == "ready" else 1


async def _run_retrieval_reindex(confirmation: str | None) -> int:
    from app.services.question_processing.reindex import reindex

    async with AsyncSessionLocal() as session:
        report = await reindex(session, confirmation=confirmation)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


def _run_backfill_english_vocabulary(*, force: bool) -> int:
    from app.services.questions.english_vocabulary_store import (
        backfill_english_vocabulary,
    )

    with SyncSessionLocal() as session:
        report = backfill_english_vocabulary(
            session,
            force=force,
            commit_batch_size=100,
        )
        session.commit()
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


def _run_top_english_vocabulary(
    *,
    limit: int,
    sort_by: str,
    as_json: bool,
    exclude_level: str = "none",
) -> int:
    if limit <= 0:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "limit must be positive")
    from app.services.questions.english_vocabulary_store import (
        TopWordsSortBy,
        query_top_english_words,
    )

    resolved_sort: TopWordsSortBy = (
        "papers"
        if sort_by == "papers"
        else "occurrences"
        if sort_by == "occurrences"
        else "questions"
    )
    with SyncSessionLocal() as session:
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            session.connection(execution_options={"postgresql_readonly": True})
        report = query_top_english_words(
            session,
            limit=limit,
            sort_by=resolved_sort,
            exclude_level=exclude_level,
        )
        session.rollback()

    if as_json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0

    print(
        f"analyzer_version={report['analyzer_version']} "
        f"analyzed_questions={report['analyzed_questions']} "
        f"exclude_level={report['exclude_level']} excluded_count={report['excluded_count']} "
        f"distinct_words={report['distinct_words']} "
        f"sort_by={report['sort_by']} "
        f"limit={report['limit']}"
    )
    items = report["items"]
    if not items:
        print("（暂无英语词汇统计记录）")
        return 0
    print(
        f"{'#':>4}  {'LEMMA':<20} {'POS':<6} {'LEVEL':<16} {'DERIVED_FROM':<16} "
        f"{'PAPERS':>7} {'QUESTIONS':>9} {'TOTAL':>7}  SURFACE_FORMS"
    )
    for idx, item in enumerate(items, start=1):
        surfaces = ", ".join(item["surface_forms"])
        print(
            f"{idx:>4}  {item['lemma']:<20} {item['pos']:<6} {item['curriculum_level']:<16} {item['derived_from'] or '-':<16} "
            f"{item['paper_count']:>7} {item['question_count']:>9} "
            f"{item['total_count']:>7}  {surfaces}"
        )
    return 0


def _run_top_english_collocations(
    *,
    include: str,
    limit: int,
    category: str | None,
    sort_by: str,
    as_json: bool,
) -> int:
    if limit <= 0:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "limit must be positive")
    from app.services.questions.english_vocabulary_store import (
        TopWordsSortBy,
        query_top_english_collocations,
    )

    resolved_sort: TopWordsSortBy = (
        "papers"
        if sort_by == "papers"
        else "occurrences"
        if sort_by == "occurrences"
        else "questions"
    )
    with SyncSessionLocal() as session:
        if session.bind is not None and session.bind.dialect.name == "postgresql":
            session.connection(execution_options={"postgresql_readonly": True})
        report = query_top_english_collocations(
            session,
            limit=limit,
            category=category,
            include=include,
            sort_by=resolved_sort,
        )
        session.rollback()

    if as_json:
        print(json.dumps(report, ensure_ascii=False, sort_keys=True))
        return 0

    print(
        f"analyzer_version={report['analyzer_version']} "
        f"analyzed_questions={report['analyzed_questions']} "
        f"category={report['category'] or 'all'} "
        f"include={report['include']} ungraded_count={report['ungraded_count']} "
        f"distinct_collocations={report['distinct_collocations']} "
        f"sort_by={report['sort_by']} "
        f"limit={report['limit']}"
    )
    items = report["items"]
    if not items:
        print("（暂无英语固定搭配统计记录）")
        return 0
    print(
        f"{'#':>4}  {'DISPLAY':<28} {'CATEGORY':<15} "
        f"{'PAPERS':>7} {'QUESTIONS':>9} {'TOTAL':>7}  KEY"
    )
    for idx, item in enumerate(items, start=1):
        print(
            f"{idx:>4}  {item['display']:<28} {item['category']:<15} "
            f"{item['paper_count']:>7} {item['question_count']:>9} "
            f"{item['total_count']:>7}  {item['collocation_key']}"
        )
    return 0


async def _run_account(args, password: str | None) -> int:
    from app.auth.store import create_user, disable_user, set_password, set_role

    async with AsyncSessionLocal() as session:
        async with session.begin():
            if args.command == "account-create":
                assert password is not None
                result = await create_user(session, args.username, args.display_name, UserRole(args.role), password)
            elif args.command == "account-password":
                assert password is not None
                result = await set_password(session, args.username, password)
            elif args.command == "account-disable":
                result = await disable_user(session, args.username)
            else:
                result = await set_role(session, args.username, UserRole(args.role))
            if not result:
                print("error=account_exists" if args.command == "account-create" else "error=account_not_found", file=sys.stderr)
                return 2
    print(f"action={args.command} status=ok")
    return 0


def _read_new_password() -> str:
    # getpass may otherwise fall back to echoing input on a redirected stream.
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError("terminal required")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        password = getpass.getpass("Password: ")
        confirmation = getpass.getpass("Confirm password: ")
    if password != confirmation:
        raise ValueError("password confirmation mismatch")
    return password


class _ArgumentParser(argparse.ArgumentParser):
    """Suppress user-supplied argument values in account-command errors."""

    sensitive_errors = False

    def error(self, message: str) -> None:
        if self.sensitive_errors:
            self.exit(2, "error=invalid_account_input\n")
        super().error(message)


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="app.cli", description="共享题库后端运维命令。"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("zjw-source-resume", help="确认来源可用后恢复组卷网采集，遵守 Retry-After。")
    subparsers.add_parser(
        "model-provider-presets",
        help="只读列出公网预设及已登记目标 ID，不连接网络或数据库。",
    )

    subparsers.add_parser(
        "model-status",
        help="只读返回题目向量模型状态：active / bootstrap-required / "
        "rebuild-required / configuration-error。",
    )

    preflight = subparsers.add_parser(
        "model-hub-preflight",
        help="只读检查迁移、控制行与出站目标；默认不联网、不调用模型。",
    )
    preflight.add_argument(
        "--check-network",
        action="store_true",
        help="仅做已验证 IP 的 DNS/TLS 诊断；不发送 HTTP 或模型请求。",
    )

    configure = subparsers.add_parser(
        "configure-model",
        help="在空库中创建并激活临时向量绑定；已有 active 绑定时零副作用。",
    )
    configure.add_argument(
        "--replace-temporary-key",
        action="store_true",
        help="只替换固定名称临时 provider 的密钥，不创建或激活绑定。",
    )
    reindex = subparsers.add_parser(
        "reindex-question-retrieval",
        help="预览派生语义索引重建。确认目标后向量模型每个投影调用一次。",
    )
    reindex.add_argument("--confirm", help="提交预览返回的 confirmation，确认模型与处理范围。")
    subparsers.add_parser("rebuild-english-rankings", help="从出现记录重建词族与搭配排行，无需重新分词。")
    vocab_backfill = subparsers.add_parser(
        "backfill-english-vocabulary",
        help="回填全部符合统计范围的英语正式题分词与词形还原结果。",
    )
    vocab_backfill.add_argument(
        "--force",
        action="store_true",
        help="忽略既有 text_hash 与 analyzer_version，强制重算全部符合条件的英语正式题。",
    )
    vocab_top = subparsers.add_parser(
        "top-english-vocabulary",
        help="只读打印英语正式题高频词前 N（支持按出现卷数、题数或总次数排序）。",
    )
    vocab_top.add_argument(
        "--limit",
        type=int,
        default=50,
        help="打印前 N 条高频词（默认 50）。",
    )
    vocab_top.add_argument(
        "--sort-by",
        choices=("papers", "questions", "occurrences"),
        default="questions",
        help="排序口径：papers 按出现卷数优先，questions 按出现题数优先（默认），occurrences 按总出现次数优先。",
    )
    vocab_top.add_argument(
        "--exclude-level", choices=("none", "primary", "junior"), default="none",
        help="排除基础词汇：primary 小学，junior 小学和初中，none 不排除。",
    )
    vocab_top.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="以 JSON 格式输出聚合结果。",
    )
    from app.models.english_vocabulary import ENGLISH_COLLOCATION_CATEGORIES

    grade = subparsers.add_parser("grade-english-collocations", help="批量调用独立模型分级，可能产生费用。")
    grade.add_argument("--dry-run", action="store_true", help="仅统计待分级条目和预计调用次数")
    grade.add_argument("--regrade-rare", action="store_true", help="带真题语境复评模型判为生僻的搭配（跳过人工改判）")
    colloc_top = subparsers.add_parser(
        "top-english-collocations",
        help="只读打印英语正式题高频固定搭配前 N（支持按类别过滤及按卷数、题数或总次数排序）。",
    )
    colloc_top.add_argument("--include", choices=("gaokao", "rare", "ungraded"), default="gaokao")
    colloc_top.add_argument(
        "--limit",
        type=int,
        default=50,
        help="打印前 N 条高频固定搭配（默认 50）。",
    )
    colloc_top.add_argument(
        "--category",
        choices=ENGLISH_COLLOCATION_CATEGORIES,
        default=None,
        help="可选搭配类别过滤。",
    )
    colloc_top.add_argument(
        "--sort-by",
        choices=("papers", "questions", "occurrences"),
        default="questions",
        help="排序口径：papers 按出现卷数优先，questions 按出现题数优先（默认），occurrences 按总出现次数优先。",
    )
    colloc_top.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="以 JSON 格式输出聚合结果。",
    )
    create = subparsers.add_parser("account-create", help="创建本机账号；密码从终端安全输入。")
    create.sensitive_errors = True
    create.add_argument("username")
    create.add_argument("--display-name", required=True)
    create.add_argument("--role", required=True, choices=[role.value for role in UserRole])

    password = subparsers.add_parser("account-password", help="显式改密并撤销所有浏览器会话。")
    password.sensitive_errors = True
    password.add_argument("username")
    disable = subparsers.add_parser("account-disable", help="禁用账号并撤销所有浏览器会话。")
    disable.sensitive_errors = True
    disable.add_argument("username")
    role = subparsers.add_parser("account-role", help="修改账号角色。")
    role.sensitive_errors = True
    role.add_argument("username")
    role.add_argument("--role", required=True, choices=[role.value for role in UserRole])
    return parser


def main(argv: list[str] | None = None) -> int:
    """解析参数并分发子命令；业务错误输出稳定错误码返回 2，未知命令返回 2。"""
    parser = _build_parser()
    arguments = sys.argv[1:] if argv is None else argv
    # Unknown arguments left by a subparser are reported by the *root* parser.
    # Protect those errors as well as the account subparser's own errors.
    command_index = 1 if arguments and arguments[0] == "--" else 0
    if len(arguments) > command_index and arguments[command_index] in {
        "account-create", "account-password", "account-disable", "account-role",
    }:
        parser.sensitive_errors = True
    args = parser.parse_args(arguments)
    try:
        if args.command == "zjw-source-resume":
            from app.services.zjw.source_gate import resume

            if not resume():
                print("来源要求的等待时间尚未结束，采集仍暂停", file=sys.stderr)
                return 2
            print("组卷网采集已开放，排队任务由对账继续派发。失败条目仍需单独确认重试。")
            return 0
        if args.command in {"account-create", "account-password", "account-disable", "account-role"}:
            try:
                password = _read_new_password() if args.command in {"account-create", "account-password"} else None
                return asyncio.run(_run_account(args, password))
            except (ValueError, getpass.GetPassWarning):
                print("error=invalid_account_input", file=sys.stderr)
                return 2
        if args.command == "model-provider-presets":
            print(
                json.dumps(
                    [
                        preset.model_dump(mode="json")
                        for preset in list_provider_presets()
                    ],
                    ensure_ascii=False,
                )
            )
            return 0
        if args.command == "model-status":
            return asyncio.run(_run_model_status())
        if args.command == "model-hub-preflight":
            return asyncio.run(
                _run_model_hub_preflight(check_network=args.check_network)
            )
        if args.command == "reindex-question-retrieval":
            return asyncio.run(_run_retrieval_reindex(args.confirm))
        if args.command == "rebuild-english-rankings":
            from app.services.questions.english_rank_counts import rebuild

            with SyncSessionLocal() as db:
                families, phrases = rebuild(db)
                db.commit()
            print(f"词族逐题记录 {families}，固定搭配逐题记录 {phrases}")
            return 0
        if args.command == "backfill-english-vocabulary":
            return _run_backfill_english_vocabulary(force=args.force)
        if args.command == "top-english-vocabulary":
            return _run_top_english_vocabulary(
                exclude_level=args.exclude_level,
                limit=args.limit,
                sort_by=args.sort_by,
                as_json=args.as_json,
            )
        if args.command == "grade-english-collocations":
            from app.services.questions.english_grading import grade_collocations

            with SyncSessionLocal() as session:
                result = grade_collocations(
                    session,
                    dry_run=args.dry_run,
                    regrade_rare=args.regrade_rare,
                )
            print(json.dumps(result, ensure_ascii=False))
            return 2 if result.get("invalid") else 0
        if args.command == "top-english-collocations":
            return _run_top_english_collocations(
                include=args.include,
                limit=args.limit,
                category=args.category,
                sort_by=args.sort_by,
                as_json=args.as_json,
            )
        if args.command == "configure-model":
            return asyncio.run(
                _run_configure(replace_temporary_key=args.replace_temporary_key)
            )
    except BusinessError as exc:
        if args.command == "grade-english-collocations" and exc.code == ErrorCode.MODEL_NOT_CONFIGURED:
            print("请在模型服务中心配置并启用英语固定搭配分级 english_collocation_grading", file=sys.stderr)
        # 只输出稳定错误码，绝不泄露密钥或底层 provider 异常。
        print(f"error={exc.code.value}", file=sys.stderr)
        return 2
    except Exception:
        # CLI 不能把数据库、连接或配置异常的原文带到终端；详细排查留给受控日志。
        print(f"error={ErrorCode.INTERNAL_ERROR.value}", file=sys.stderr)
        return 2
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
