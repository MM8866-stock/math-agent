"""Unified Docker CLI, with a separate resource-free v1 injection API.

CLI commands exclusively use the Docker journal. The injection functions retain
their explicit adapter/executor requirement and never auto-detect journal files.
"""

import argparse
import copy
import json
import sys
from pathlib import Path

from .test_env_io import (
    MANIFEST as MANIFEST,
    directory,
    lease,
    read_manifest,
    validate_runtime as validate_runtime,
    write_manifest as write_manifest,
)

from .model import ToolError
from .test_env_policy import (
    checked_args as checked_args,
    check_profile,
    validate_identity as validate_identity,
    validate_manifest as validate_manifest,
)


def create_runtime(profile, runtime, adapter=None, root=None):
    """创建专属 runtime；需要真实资源的动作必须由 adapter 提供。"""
    check_profile(profile)
    if adapter is None:
        raise ToolError("TEST_ENV_ADAPTER")
    # Adapter owns atomic creation and real resource verification, not this core.
    return adapter.create(profile, Path(runtime), root)


def run_checked(runtime, runner, args, verifier=None, executor=None):
    """Synchronous injection seam, not a subprocess command builder.

    Executor receives (runner, immutable args, manifest) under a nonblocking
    directory lease. It must choose a locked backend interpreter (NOT this
    process's sys.executable), sanitize env/cwd, disable dotenv before imports,
    verify resource ownership and test counts/skips, and join all children before
    returning/raising. CLI execution uses the separate Docker adapter API.
    """
    checked_args(runner, args)
    args = tuple(args)
    with directory(runtime) as fd, lease(fd):
        manifest = read_manifest(fd)
        if manifest["active_lease_id"] is not None:
            raise ToolError("TEST_ENV_LEASE")
        if verifier is None or executor is None:
            raise ToolError("TEST_ENV_ADAPTER")
        try:
            verifier(copy.deepcopy(manifest))
            result = executor(runner, args, manifest)
            if type(result) is not int or not 0 <= result <= 255:
                raise ToolError("TEST_ENV_EXECUTION")
            return result
        except Exception:
            raise ToolError("TEST_ENV_EXECUTION") from None


def destroy_runtime(runtime, adapter=None):
    """销毁专属 runtime；租约未释放或缺少 adapter 时拒绝。"""
    with directory(runtime) as fd, lease(fd):
        manifest = read_manifest(fd)
        if manifest["active_lease_id"] is not None:
            raise ToolError("TEST_ENV_LEASE")
        if adapter is None:
            raise ToolError("TEST_ENV_ADAPTER")
        return adapter.destroy(manifest, Path(runtime))


class _Parser(argparse.ArgumentParser):
    """参数错误不打印用法文本，只抛出稳定错误码。"""

    def __init__(self, *args, **kwargs):
        kwargs['allow_abbrev'] = False
        super().__init__(*args, **kwargs)

    def error(self, message):
        """参数错误统一抛 TEST_ENV_USAGE，不打印用法文本。"""
        raise ToolError("TEST_ENV_USAGE")


def _build_parser():
    parser = _Parser(prog="test_environment", add_help=False,
                     description="Isolated backend-tests Docker runtime: create/run/destroy/recover.")
    subcommands = parser.add_subparsers(dest="command")
    create = subcommands.add_parser("create", add_help=False)
    create.add_argument("--runtime", required=True)
    create.add_argument("--profile", required=True)
    run = subcommands.add_parser("run", add_help=False)
    run.add_argument("--runtime", required=True)
    run.add_argument("argv", nargs=argparse.REMAINDER)
    for command in ('destroy', 'recover'):
        action = subcommands.add_parser(command, add_help=False)
        action.add_argument("--runtime", required=True)
    return parser


def _dispatch(namespace):
    from . import test_docker_environment as docker
    if namespace.command == "create":
        check_profile(namespace.profile)
        result = docker.create(namespace.runtime, namespace.profile)
    elif namespace.command == "run":
        argv = list(namespace.argv)
        if argv[:1] != ["--"] or len(argv) < 2:
            raise ToolError("TEST_ENV_USAGE")
        checked_args(argv[1], argv[2:])
        result = docker.run(namespace.runtime, argv[1], argv[2:])
    elif namespace.command in ('destroy', 'recover'):
        result = getattr(docker, namespace.command)(namespace.runtime)
    else:
        raise ToolError("TEST_ENV_USAGE")
    print(json.dumps(result, sort_keys=True))
    return 0


def main(argv=None):
    """处理 -h/--help 与子命令分发，失败按工具错误码或 TEST_ENV_IO 返回 2。"""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if args in (["-h"], ["--help"]):
            _build_parser().print_help()
            return 0
        return _dispatch(_build_parser().parse_args(args))
    except ToolError as error:
        print(error.code, file=sys.stderr)
        return 2
    except Exception:
        print("TEST_ENV_IO", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())