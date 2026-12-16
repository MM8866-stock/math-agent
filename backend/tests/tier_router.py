"""后端测试三级分层归类与基于变更路径的自动路由引擎（SSOT）。

仅依赖 Python 标准库，供以下四处统一消费：
1. ``backend/tests/conftest.py`` 的 ``pytest_collection_modifyitems`` 自动分层打标；
2. 本地开发入口 ``scripts/backend-tests.sh``（L1 日常快检 / L2 核心门禁 / L3 全量验收）；
3. GitHub Actions ``.github/workflows/ci.yml`` 的按变更范围条件触发、前后端分流与底座升级；
4. Oracle / 云端三组隔离并行全量验收与完整性核对。
"""

from __future__ import annotations

import argparse
import ast
from collections.abc import Collection, Iterable, Sequence
from dataclasses import asdict, dataclass
from fnmatch import fnmatch
import json
from pathlib import Path
import re
import subprocess
import sys

PRIMARY_TIERS = ("unit", "db", "offline_e2e", "migration")

# 任意命中下列夹具的用例均视为依赖专用 PostgreSQL 测试库。
DB_FIXTURES = frozenset(
    {
        "setup_database",
        "clean_business_tables",
        "db_session",
        "sync_session_factory",
        "committed_case",
        "committed_module_baseline",
        "rollback_db",
        "active_embedding_binding",
        "client",
        "async_client",
        "unauthenticated_client",
        "generate_in_test_db",
        "composer_client",
        "real_jwt",
    }
)

MIGRATION_FIXTURES = frozenset({"temporary_migration_database"})

# 已知重型慢测模块（供开发者需要排除慢测时按 `-m "not slow"` 过滤，不影响 L2/L3 必跑集）。
SLOW_MODULES = frozenset(
    {
        "test_ai_review_current_model_recovery.py",
        "test_ai_review_recovery.py",
        "test_ai_review_engine.py",
        "test_ai_review_retry.py",
        "test_e2e_storage_guard_offline.py",
        "test_e2e_artifact_permissions_offline.py",
        "test_e2e_import_takeover_offline.py",
        "test_e2e_import_transports_offline.py",
    }
)

# 仅修改以下路径前缀/模式时，确认完全不触及后端运行时或共享构建契约，允许跳过后端测试。
NON_BACKEND_ONLY_PATTERNS = (
    "frontend/*",
    "docs/*",
    ".codex/*",
    "*.md",
    ".gitignore",
    ".gitattributes",
    ".editorconfig",
)

# 仅修改以下路径前缀/模式时，确认完全不触及前端构建、浏览器或 E2E 运行时，云端允许跳过前端任务（宁大勿小）。
NON_FRONTEND_ONLY_PATTERNS = (
    "backend/*",
    "docs/*",
    ".codex/*",
    ".githooks/*",
    "*.md",
    ".gitignore",
    ".gitattributes",
    ".editorconfig",
    "scripts/backend*",
    "scripts/check_docs.py",
    "scripts/check_cross_stack_contracts.py",
    "scripts/new_doc.py",
    "scripts/repository_preflight.py",
    "scripts/tests/*",
    "ops/observability/*",
    "compose.observability.yml",
    "tools/migration_parity/*",
)

# 公共底座路径：改动传导面跨全模块，在 L2/auto 模式下必须自动升级至 L3 全量验收（宁大勿小）。
CORE_ESCALATION_PATTERNS = (
    "backend/app/config.py",
    "backend/app/database.py",
    "backend/app/main.py",
    "backend/app/_isolated_settings.py",
    "backend/app/api/dependencies.py",
    "backend/app/utils/security.py",
    "backend/app/utils/errors.py",
    "backend/app/models/__init__.py",
    "backend/app/models/base.py",
    "backend/alembic/env.py",
    "backend/alembic.ini",
    "backend/requirements*.txt",
    "backend/pyproject.toml",
    "backend/pytest.ini",
    "backend/pyrightconfig.json",
    "backend/ruff.toml",
    "backend/tests/conftest.py",
    "backend/tests/db_guard.py",
    "backend/tests/committed_support.py",
    "backend/tests/rollback_support.py",
    "backend/tests/shard_plan.py",
    "backend/tests/tier_router.py",
    ".github/workflows/ci.yml",
    "scripts/backend-tests.sh",
    "scripts/backend_test_report.py",
    "Dockerfile*",
    "docker-compose*.yml",
)

# 命中以下路径时，在 L2 中动态追加历史迁移契约层（migration）。
MIGRATION_TRIGGER_PATTERNS = (
    "backend/alembic/*",
    "backend/app/models/*",
    "backend/tests/migration_support.py",
    "backend/tests/test_*migration*.py",
)

# 命中以下路径时，在 L2 中动态追加离线端到端工装层（offline_e2e）。
OFFLINE_E2E_TRIGGER_PATTERNS = (
    "scripts/e2e*",
    "scripts/lib/*",
    "scripts/zjw/*",
    "tools/migration_parity/*",
    "backend/app/services/zjw/question_render.py",
    "backend/app/services/zjw/cookie_renew.py",
    "backend/app/services/imports/files.py",
    "backend/app/services/interview/*",
    "backend/app/services/auth/*",
    "backend/tests/*_offline.py",
    "backend/tests/test_e2e_*.py",
    "backend/tests/test_owned_*.py",
    "backend/tests/test_interview_*.py",
    "backend/tests/*_probe.py",
)

# 云端 L2 数据库集成层保底契约集（SSOT，由 ci.yml 统一消费，并动态并入变更受影响的业务测试模块）。
CI_L2_CORE_CONTRACT_PATTERNS = (
    "tests/test_metadata_*.py",
    "tests/test_textbook_contents.py",
    "tests/test_question_textbook.py",
    "tests/test_textbook_jobs.py",
    "tests/test_question_metadata_*.py",
    "tests/test_import_metadata_analysis.py",
    "tests/test_import_metadata_selection.py",
    "tests/test_chat_usage_recording.py",
    "tests/test_three_model_roles_migration.py",
    "tests/test_model_metrics_retention_closeout.py",
    "tests/test_discovery_tasks.py",
    "tests/test_question_source_bundle.py",
    "tests/test_source_material_verification_cache.py",
    "tests/test_source_material_integrity.py",
    "tests/test_source_material_figure_scope.py",
    "tests/test_source_material_read_path.py",
    "tests/test_source_material_route_guards.py",
    "tests/test_source_material_read_concurrency.py",
    "tests/test_security.py",
    "tests/test_recognition_eval.py",
    "tests/test_import_zjw_api.py",
    "tests/test_import_zjw_placeholder_lifecycle.py",
    "tests/test_zjw_paper_renderer.py",
    "tests/test_zjw_reprocessing.py",
    "tests/test_question_figure_deletion.py",
    "tests/test_zjw_asset_localizer.py",
    "tests/test_deletion_services.py",
    "tests/test_zjw_question_mvp.py",
    "tests/test_question_regions.py",
    "tests/test_paper_review_regeneration.py",
    "tests/test_model_usage_api.py",
    "tests/test_deletion_api.py",
)

_DOMAIN_STOP_TOKENS = frozenset(
    {
        "app",
        "api",
        "services",
        "schemas",
        "models",
        "tasks",
        "utils",
        "stages",
        "data",
        "__init__",
        "base",
        "common",
        "helpers",
        "queries",
        "types",
        "contracts",
    }
)

MAX_L1_TARGETED_FILES = 25

# 进程级 AST 导入缓存：key=解析文件绝对路径，value=(st_mtime_ns, st_size, frozenset(imported_modules))。
_IMPORT_AST_CACHE: dict[Path, tuple[int, int, frozenset[str]]] = {}


@dataclass(frozen=True)
class TierPlan:
    """三级分层回归路由决策结果（供本地脚本、CI 与单测统一消费）。"""

    requested_tier: str
    effective_tier: str
    run_backend: bool
    run_unit: bool
    run_db: bool
    run_offline_e2e: bool
    run_migration: bool
    require_completeness_verify: bool
    pytest_mark_expr: str
    targeted_files: tuple[str, ...]
    changed_files: tuple[str, ...]
    escalation_reasons: tuple[str, ...]
    trigger_reasons: tuple[str, ...]
    run_frontend: bool = True
    ci_l2_db_files: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def normalize_repo_path(path: str) -> str:
    """将路径规范化为相对仓库根的正斜杠路径。"""
    cleaned = path.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _matches_any(path: str, patterns: Sequence[str]) -> bool:
    for pattern in patterns:
        if fnmatch(path, pattern):
            return True
    return False


def _should_run_frontend(normalized_tier: str, cleaned_changes: Sequence[str]) -> bool:
    """判断云端 CI 是否需要执行前端任务（无变更清单或显式 L3 始终执行）。"""
    if normalized_tier == "l3" or not cleaned_changes:
        return True
    return not all(_matches_any(path, NON_FRONTEND_ONLY_PATTERNS) for path in cleaned_changes)


def is_offline_e2e_filename(filename: str) -> bool:
    return (
        filename.endswith("_offline.py")
        or filename.startswith("test_e2e_")
        or filename.startswith("test_owned_")
        or filename.startswith("test_interview_")
    )


def is_migration_filename(filename: str) -> bool:
    if is_offline_e2e_filename(filename):
        return False
    return "migration" in filename or "alembic" in filename


def classify_test_item(
    file_path: str | Path,
    fixturenames: Collection[str],
    existing_markers: Collection[str] = (),
) -> tuple[str, bool]:
    """返回单个 pytest 用例的 (主分层标记, 是否慢测)。

    不变量：每个用例恰好属于 PRIMARY_TIERS 之一；若用例已手工标注冲突的主分层，直接报错失败。
    """
    explicit = [m for m in PRIMARY_TIERS if m in existing_markers]
    if len(explicit) > 1:
        raise ValueError(f"用例 {file_path} 同时声明了多个互斥主分层标记: {explicit}")

    filename = Path(file_path).name
    is_slow = "slow" in existing_markers or filename in SLOW_MODULES

    if explicit:
        return explicit[0], is_slow

    fixture_set = set(fixturenames)
    if is_offline_e2e_filename(filename):
        return "offline_e2e", is_slow
    if (fixture_set & MIGRATION_FIXTURES) or is_migration_filename(filename):
        return "migration", is_slow
    if fixture_set & DB_FIXTURES:
        return "db", is_slow
    return "unit", is_slow


def _module_name_for_python_file(rel_path: str) -> str | None:
    """将 backend/app/... 或 backend/tests/... 转换为 Python 模块名。"""
    if not rel_path.endswith(".py"):
        return None
    if rel_path.startswith("backend/"):
        inner = rel_path.removeprefix("backend/")
    else:
        return None
    inner = inner.removesuffix(".py")
    parts = inner.split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts or parts[0] not in {"app", "tests"}:
        return None
    return ".".join(parts)


def _extract_imported_modules(file_path: Path) -> frozenset[str]:
    """用标准库 AST 静态提取文件引用的 app.* / tests.* 模块路径，并按 mtime+size 缓存。"""
    try:
        resolved = file_path.resolve()
        stat = resolved.stat()
    except OSError:
        return frozenset()

    cached = _IMPORT_AST_CACHE.get(resolved)
    if cached is not None and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]

    try:
        source = resolved.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(resolved))
    except (OSError, SyntaxError, UnicodeDecodeError):
        return frozenset()

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if name.startswith(("app.", "tests.")) or name in {"app", "tests"}:
                    imported.add(name)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if not (base.startswith(("app.", "tests.")) or base in {"app", "tests"}):
                continue
            imported.add(base)
            for alias in node.names:
                if alias.name != "*":
                    imported.add(f"{base}.{alias.name}")

    frozen = frozenset(imported)
    _IMPORT_AST_CACHE[resolved] = (stat.st_mtime_ns, stat.st_size, frozen)
    return frozen


def find_impacted_test_files(
    changed_files: Iterable[str],
    *,
    repo_root: Path,
) -> tuple[str, ...]:
    """基于静态导入图与直接改动，计算受影响的后端测试文件清单（相对 backend/ 目录）。"""
    tests_root = repo_root / "backend" / "tests"
    if not tests_root.is_dir():
        return ()

    normalized = [normalize_repo_path(p) for p in changed_files if p.strip()]
    direct_tests: set[str] = set()
    changed_modules: set[str] = set()

    for rel in normalized:
        if rel.startswith("backend/tests/") and rel.endswith(".py"):
            candidate = repo_root / rel
            if candidate.is_file() and candidate.name.startswith("test_"):
                direct_tests.add(rel.removeprefix("backend/"))
        mod = _module_name_for_python_file(rel)
        if mod:
            changed_modules.add(mod)

    if not changed_modules:
        return tuple(sorted(direct_tests))

    impacted = set(direct_tests)
    for test_file in sorted(tests_root.rglob("test_*.py")):
        if not test_file.is_file():
            continue
        rel_backend = str(test_file.relative_to(repo_root / "backend")).replace("\\", "/")
        if rel_backend in impacted:
            continue
        imports = _extract_imported_modules(test_file)
        if not imports:
            continue
        for changed_mod in changed_modules:
            if changed_mod in imports or any(
                imp.startswith(changed_mod + ".") for imp in imports
            ):
                impacted.add(rel_backend)
                break

    return tuple(sorted(impacted))


def _domain_tokens_for_backend_path(rel_path: str) -> set[str]:
    """提取后端业务文件路径中的领域词，覆盖 HTTP 路由与服务子模块到 test_<domain>_*.py 的映射。"""
    if not rel_path.startswith("backend/app/") or not rel_path.endswith(".py"):
        return set()
    parts = rel_path.removeprefix("backend/app/").removesuffix(".py").split("/")
    tokens: set[str] = set()
    for part in parts:
        candidates = [part, *part.split("_")]
        for raw in candidates:
            if len(raw) < 3 or raw in _DOMAIN_STOP_TOKENS:
                continue
            tokens.add(raw)
            if raw.endswith("s") and len(raw) >= 5:
                tokens.add(raw[:-1])
            if raw == "publishing":
                tokens.add("publish")
    return tokens


def find_domain_related_test_files(
    changed_files: Iterable[str],
    *,
    repo_root: Path,
) -> tuple[str, ...]:
    """按后端业务领域命名约定匹配关联测试文件，弥补纯 HTTP 客户端测试不直接 import 路由模块的盲区。"""
    backend_root = repo_root / "backend"
    tests_root = backend_root / "tests"
    if not tests_root.is_dir():
        return ()

    tokens: set[str] = set()
    for path in changed_files:
        norm = normalize_repo_path(path)
        if norm:
            tokens.update(_domain_tokens_for_backend_path(norm))
    if not tokens:
        return ()

    escaped = "|".join(re.escape(tok) for tok in sorted(tokens))
    pattern = re.compile(rf"(?:^|_)({escaped})(?:s)?(?:_|\.py$)")

    matched: list[str] = []
    for test_file in sorted(tests_root.rglob("test_*.py")):
        if not test_file.is_file():
            continue
        if pattern.search(test_file.name):
            matched.append(test_file.relative_to(backend_root).as_posix())
    return tuple(matched)


def find_ci_l2_db_files(
    changed_files: Iterable[str],
    *,
    repo_root: Path,
) -> tuple[str, ...]:
    """计算云端 L2 数据库集成门禁应执行的测试文件集合（保底核心契约集 ∪ AST 受影响集 ∪ 领域关联集）。"""
    backend_root = repo_root / "backend"
    if not (backend_root / "tests").is_dir():
        return ()

    selected: set[str] = set()
    for pattern in CI_L2_CORE_CONTRACT_PATTERNS:
        for matched in backend_root.glob(pattern):
            if matched.is_file():
                selected.add(matched.relative_to(backend_root).as_posix())

    cleaned = [normalize_repo_path(p) for p in changed_files if p and p.strip()]
    if cleaned:
        for candidate in (
            *find_impacted_test_files(cleaned, repo_root=repo_root),
            *find_domain_related_test_files(cleaned, repo_root=repo_root),
        ):
            fname = Path(candidate).name
            # 离线端到端与历史迁移各有独立门禁步骤，不混入 L2 常规 DB 列表。
            if is_offline_e2e_filename(fname) or is_migration_filename(fname):
                continue
            selected.add(candidate)

    return tuple(sorted(selected))


def _compose_mark_expr(
    *,
    run_unit: bool,
    run_db: bool,
    run_offline_e2e: bool,
    run_migration: bool,
) -> str:
    selected = []
    if run_unit:
        selected.append("unit")
    if run_db:
        selected.append("db")
    if run_offline_e2e:
        selected.append("offline_e2e")
    if run_migration:
        selected.append("migration")
    if len(selected) == len(PRIMARY_TIERS):
        return ""
    return " or ".join(selected)


def plan_regression(
    *,
    tier: str = "auto",
    changed_files: Sequence[str] = (),
    repo_root: Path | None = None,
) -> TierPlan:
    """根据目标层级与变更文件列表，确定性地生成三级回归执行计划。"""
    normalized_tier = tier.strip().lower()
    if normalized_tier not in {"auto", "l1", "l2", "l3"}:
        raise ValueError(f"不支持的回归层级: {tier!r}（仅允许 auto / l1 / l2 / l3）")

    root = repo_root or Path(__file__).resolve().parents[2]
    cleaned_changes = tuple(
        sorted({normalize_repo_path(p) for p in changed_files if p and p.strip()})
    )
    run_frontend = _should_run_frontend(normalized_tier, cleaned_changes)

    # 显式 L3 始终执行完整四层与完整性核对，绝不跳过。
    if normalized_tier == "l3":
        return TierPlan(
            requested_tier=normalized_tier,
            effective_tier="l3",
            run_backend=True,
            run_unit=True,
            run_db=True,
            run_offline_e2e=True,
            run_migration=True,
            require_completeness_verify=True,
            pytest_mark_expr="",
            targeted_files=(),
            changed_files=cleaned_changes,
            escalation_reasons=(),
            trigger_reasons=("explicit_l3_full",),
            run_frontend=True,
            ci_l2_db_files=(),
        )

    # 若提供了变更清单且全部命中非后端白名单，直接判定跳过后端测试。
    if cleaned_changes and all(
        _matches_any(path, NON_BACKEND_ONLY_PATTERNS) for path in cleaned_changes
    ):
        return TierPlan(
            requested_tier=normalized_tier,
            effective_tier="skip",
            run_backend=False,
            run_unit=False,
            run_db=False,
            run_offline_e2e=False,
            run_migration=False,
            require_completeness_verify=False,
            pytest_mark_expr="",
            targeted_files=(),
            changed_files=cleaned_changes,
            escalation_reasons=(),
            trigger_reasons=("non_backend_only_changes",),
            run_frontend=run_frontend,
            ci_l2_db_files=(),
        )

    # L1：日常改动快检（优先跑直接受影响测试文件；无直接匹配或范围过大则回落到纯单测 unit 层）。
    if normalized_tier == "l1":
        impacted = find_impacted_test_files(cleaned_changes, repo_root=root) if cleaned_changes else ()
        if impacted and len(impacted) <= MAX_L1_TARGETED_FILES:
            return TierPlan(
                requested_tier=normalized_tier,
                effective_tier="l1",
                run_backend=True,
                run_unit=True,
                run_db=any(
                    not is_offline_e2e_filename(Path(f).name)
                    and not is_migration_filename(Path(f).name)
                    for f in impacted
                ),
                run_offline_e2e=any(is_offline_e2e_filename(Path(f).name) for f in impacted),
                run_migration=any(is_migration_filename(Path(f).name) for f in impacted),
                require_completeness_verify=False,
                pytest_mark_expr="",
                targeted_files=impacted,
                changed_files=cleaned_changes,
                escalation_reasons=(),
                trigger_reasons=(f"l1_impacted_files:{len(impacted)}",),
                run_frontend=run_frontend,
                ci_l2_db_files=(),
            )
        reason = (
            f"l1_unit_fallback_too_many_impacted:{len(impacted)}"
            if len(impacted) > MAX_L1_TARGETED_FILES
            else "l1_unit_default"
        )
        return TierPlan(
            requested_tier=normalized_tier,
            effective_tier="l1",
            run_backend=True,
            run_unit=True,
            run_db=False,
            run_offline_e2e=False,
            run_migration=False,
            require_completeness_verify=False,
            pytest_mark_expr="unit",
            targeted_files=(),
            changed_files=cleaned_changes,
            escalation_reasons=(),
            trigger_reasons=(reason,),
            run_frontend=run_frontend,
            ci_l2_db_files=(),
        )

    # L2 / auto：合入核心门禁（默认 unit + db，按路径动态追加 migration / offline_e2e，
    # 命中公共底座或未知根目录运行时文件时自动升级为 L3 全量）。
    escalation_reasons: list[str] = []
    trigger_reasons: list[str] = ["l2_core_unit_and_db"]
    run_migration = False
    run_offline_e2e = False

    for path in cleaned_changes:
        if _matches_any(path, CORE_ESCALATION_PATTERNS):
            escalation_reasons.append(f"core_foundation:{path}")
            continue
        if _matches_any(path, MIGRATION_TRIGGER_PATTERNS):
            run_migration = True
            trigger_reasons.append(f"migration:{path}")
        if _matches_any(path, OFFLINE_E2E_TRIGGER_PATTERNS):
            run_offline_e2e = True
            trigger_reasons.append(f"offline_e2e:{path}")

    if escalation_reasons:
        return TierPlan(
            requested_tier=normalized_tier,
            effective_tier="l3",
            run_backend=True,
            run_unit=True,
            run_db=True,
            run_offline_e2e=True,
            run_migration=True,
            require_completeness_verify=True,
            pytest_mark_expr="",
            targeted_files=(),
            changed_files=cleaned_changes,
            escalation_reasons=tuple(escalation_reasons),
            trigger_reasons=tuple(trigger_reasons),
            run_frontend=run_frontend,
            ci_l2_db_files=(),
        )

    mark_expr = _compose_mark_expr(
        run_unit=True,
        run_db=True,
        run_offline_e2e=run_offline_e2e,
        run_migration=run_migration,
    )
    effective = "l3" if not mark_expr else "l2"
    l2_db_files = (
        find_ci_l2_db_files(cleaned_changes, repo_root=root)
        if effective == "l2"
        else ()
    )
    return TierPlan(
        requested_tier=normalized_tier,
        effective_tier=effective,
        run_backend=True,
        run_unit=True,
        run_db=True,
        run_offline_e2e=run_offline_e2e,
        run_migration=run_migration,
        require_completeness_verify=(effective == "l3"),
        pytest_mark_expr=mark_expr,
        targeted_files=(),
        changed_files=cleaned_changes,
        escalation_reasons=(),
        trigger_reasons=tuple(trigger_reasons),
        run_frontend=run_frontend,
        ci_l2_db_files=l2_db_files,
    )


def collect_git_changed_files(
    *,
    repo_root: Path,
    git_base: str | None = None,
    include_working_tree: bool = False,
) -> list[str]:
    """从 git diff / 工作区收集变更文件清单。"""
    changed: set[str] = set()
    if git_base:
        for expr in (f"{git_base}...HEAD", f"{git_base}..HEAD"):
            proc = subprocess.run(
                ["git", "-C", str(repo_root), "diff", "--name-only", expr],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                changed.update(
                    normalize_repo_path(line) for line in proc.stdout.splitlines() if line.strip()
                )
                break
    if include_working_tree:
        for cmd in (
            ["git", "-C", str(repo_root), "diff", "--name-only"],
            ["git", "-C", str(repo_root), "diff", "--name-only", "--cached"],
            ["git", "-C", str(repo_root), "ls-files", "--others", "--exclude-standard"],
        ):
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode == 0:
                changed.update(
                    normalize_repo_path(line) for line in proc.stdout.splitlines() if line.strip()
                )
    return sorted(changed)


def _write_github_outputs(plan: TierPlan, output_path: Path) -> None:
    lines = [
        f"effective_tier={plan.effective_tier}",
        f"run_backend={'true' if plan.run_backend else 'false'}",
        f"run_frontend={'true' if plan.run_frontend else 'false'}",
        f"run_unit={'true' if plan.run_unit else 'false'}",
        f"run_db={'true' if plan.run_db else 'false'}",
        f"run_offline_e2e={'true' if plan.run_offline_e2e else 'false'}",
        f"run_migration={'true' if plan.run_migration else 'false'}",
        f"require_completeness_verify={'true' if plan.require_completeness_verify else 'false'}",
        f"pytest_mark_expr={plan.pytest_mark_expr}",
        f"ci_l2_db_files={' '.join(plan.ci_l2_db_files)}",
    ]
    with output_path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="后端三级分层回归路由工具")
    parser.add_argument(
        "--tier",
        choices=("auto", "l1", "l2", "l3"),
        default="auto",
        help="回归层级：l1(日常快检) / l2(合入核心门禁) / l3(全量兜底) / auto(按路径路由)",
    )
    parser.add_argument(
        "--changed-files",
        nargs="*",
        default=(),
        help="显式指定变更文件路径（相对仓库根）",
    )
    parser.add_argument(
        "--git-base",
        default=None,
        help="使用 git diff <base>...HEAD 自动采集变更文件",
    )
    parser.add_argument(
        "--include-working-tree",
        action="store_true",
        help="同时计入当前工作区未提交与未跟踪文件",
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help="仓库根目录路径（默认自动推断）",
    )
    parser.add_argument(
        "--github-output",
        default=None,
        help="将布尔与层级变量写入 GITHUB_OUTPUT 文件",
    )
    args = parser.parse_args(argv)

    repo_root = Path(args.repo_root).resolve() if args.repo_root else Path(__file__).resolve().parents[2]
    changed = list(args.changed_files)
    if args.git_base or args.include_working_tree:
        changed.extend(
            collect_git_changed_files(
                repo_root=repo_root,
                git_base=args.git_base,
                include_working_tree=args.include_working_tree,
            )
        )

    plan = plan_regression(tier=args.tier, changed_files=changed, repo_root=repo_root)
    if args.github_output:
        _write_github_outputs(plan, Path(args.github_output))
    sys.stdout.write(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
