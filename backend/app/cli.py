"""共享题库后端命令行入口。

当前只提供数据库优先的临时向量模型初始化与只读状态查询，供 Mac 原生运维显式执行；
命令从项目 Settings 读取 `SILICONFLOW_API_KEY` / `SILICONFLOW_API_URL`，使用固定系统
Identity 记录审计，成功只输出 action / binding id / dimension，失败输出稳定错误码并以
非零退出。任何路径都不读出或打印明文密钥。
"""

import argparse
import asyncio
import json
import sys
import uuid

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.database import AsyncSessionLocal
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


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="app.cli", description="共享题库后端运维命令。"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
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
    return parser


def main(argv: list[str] | None = None) -> int:
    """解析参数并分发子命令；业务错误输出稳定错误码返回 2，未知命令返回 2。"""
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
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
        if args.command == "configure-model":
            return asyncio.run(
                _run_configure(replace_temporary_key=args.replace_temporary_key)
            )
    except BusinessError as exc:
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
