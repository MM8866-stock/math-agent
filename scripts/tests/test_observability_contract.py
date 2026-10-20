"""本机日志平台（Alloy + Loki + Grafana）契约与隔离端到端测试。

覆盖三层：

1. 静态契约：Compose 隔离边界、Loki 保留/Compactor、Alloy 严格允许列表与
   安全投影、Grafana 关闭匿名与遥测、数据源/仪表板与查询形状。
2. 管理脚本：`scripts/observability.sh init|credentials|config` 的秘密强度、
   权限、幂等、不打印与拒绝路径（不需要 Docker）。
3. 隔离端到端：独立 Compose 项目（自有 project/volume/network）验证真实
   Alloy→Loki 链路；需要 Docker，且必须显式设置
   `MATH_AGENT_OBSERVABILITY_E2E=1` 才运行，默认不启动任何容器。

只读产品文件；需要 Docker 的用例在缺依赖时跳过而不是失败。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request

try:  # 后端虚拟环境自带 PyYAML；缺依赖时相关用例跳过而不是引入新依赖。
    import yaml
except ImportError:  # pragma: no cover - 仅在没有 PyYAML 的解释器上触发
    yaml = None


REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = REPO_ROOT / "compose.observability.yml"
MANAGEMENT_SCRIPT = REPO_ROOT / "scripts" / "observability.sh"
OPS_DIR = REPO_ROOT / "ops" / "observability"
ALLOY_CONFIG = OPS_DIR / "alloy" / "config.alloy"
LOKI_CONFIG = OPS_DIR / "loki" / "config.yml"
DATASOURCE_FILE = OPS_DIR / "grafana" / "provisioning" / "datasources" / "loki.yml"
DASHBOARD_PROVIDER_FILE = OPS_DIR / "grafana" / "provisioning" / "dashboards" / "local.yml"
DASHBOARD_FILE = OPS_DIR / "grafana" / "dashboards" / "math-agent-logs.json"

PROJECT_NAME = "math-agent-observability"
SECRET_RELATIVE_PATH = Path(".runtime") / "observability" / "grafana-admin-password"
E2E_ENV = "MATH_AGENT_OBSERVABILITY_E2E"
# 测试自己的隔离项目名；与正式项目严格区分，清理只针对它。
E2E_PROJECT = "mathagent-obstest-contract"

ALLOWED_LABELS = ["app", "service", "level"]
DANGEROUS_SENTINELS = (
    "LEAK_SQL_WHERE_CLAUSE",
    "LEAK_BOUND_PARAMS",
    "LEAK_PROMPT_TEXT",
    "LEAK_SECRET_TOKEN",
    "LEAK_EXTERNAL_URL",
    "LEAK_QUERY_STRING",
    "LEAK_EXCEPTION_MESSAGE",
)


def _require_yaml(reason: str = "需要 PyYAML 解析配置（backend/.venv 已提供）"):
    return unittest.skipUnless(yaml is not None, reason)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _load_yaml(path: Path) -> dict:
    assert yaml is not None  # 由 _require_yaml 保证
    return yaml.safe_load(_read(path))


def _run(
    command: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=str(cwd or REPO_ROOT),
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=None if env is None else {**os.environ, **env},
    )


def _docker_cli_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    completed = _run(["docker", "info", "--format", "{{.ServerVersion}}"], timeout=30)
    return completed.returncode == 0


def _free_loopback_port() -> int:
    with socket.socket() as candidate:
        candidate.bind(("127.0.0.1", 0))
        return int(candidate.getsockname()[1])


def _project_containers(project: str) -> list[str]:
    completed = _run(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--format",
            "{{.Names}}",
        ],
        timeout=60,
    )
    return [line for line in completed.stdout.splitlines() if line.strip()]


def _wait_until(predicate, *, timeout: float, interval: float = 1.0):
    """有界轮询，不用固定 sleep 猜时序。"""
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    return last


class ComposeContractTests(unittest.TestCase):
    """独立 Compose 项目的隔离与安全边界。"""

    @classmethod
    def setUpClass(cls) -> None:
        if yaml is None:
            raise unittest.SkipTest("需要 PyYAML 解析 compose.observability.yml")
        if not COMPOSE_FILE.is_file():
            raise unittest.SkipTest("compose.observability.yml 尚未实现")
        cls.compose = _load_yaml(COMPOSE_FILE)
        cls.services = cls.compose.get("services") or {}

    def test_project_is_independent_and_complete(self) -> None:
        self.assertEqual(self.compose.get("name"), PROJECT_NAME)
        self.assertEqual(set(self.services), {"loki", "alloy", "grafana"})
        # 不 include 业务 Compose，避免与 db/redis/app 建立启停耦合。
        self.assertNotIn("include", self.compose)

    def test_images_are_pinned(self) -> None:
        pinned = re.compile(r"^grafana/(loki|alloy|grafana):v?\d+\.\d+\.\d+$")
        for name, service in self.services.items():
            image = service.get("image", "")
            self.assertRegex(image, pinned, f"{name} 镜像未固定到具体版本：{image}")
            self.assertNotIn(":latest", image)

    def test_only_grafana_publishes_a_loopback_port(self) -> None:
        self.assertEqual(self.services["grafana"].get("ports"), ["127.0.0.1:3001:3000"])
        for name in ("loki", "alloy"):
            self.assertNotIn("ports", self.services[name], f"{name} 不应发布任何宿主端口")

    def test_backend_network_is_internal_and_only_grafana_has_host_access(self) -> None:
        networks = self.compose.get("networks") or {}
        self.assertEqual(set(networks), {"observability", "grafana-access"})
        self.assertIs(networks["observability"].get("internal"), True)
        # Docker 29 不再为 internal 网络发布宿主端口；只有 Grafana 额外接入普通桥接，
        # 且该桥接不承载 Loki/Alloy 之间的采集流量。
        self.assertNotIn("internal", networks["grafana-access"])
        self.assertEqual(self.services["grafana"].get("networks"), ["observability", "grafana-access"])
        for name in ("loki", "alloy"):
            self.assertEqual(self.services[name].get("networks"), ["observability"], name)

    def test_each_service_is_hardened(self) -> None:
        for name, service in self.services.items():
            with self.subTest(service=name):
                self.assertIs(service.get("read_only"), True)
                self.assertIn("ALL", service.get("cap_drop") or [])
                self.assertNotIn("privileged", service)
                self.assertTrue(
                    any("no-new-privileges" in item for item in service.get("security_opt") or []),
                    f"{name} 缺少 no-new-privileges",
                )

    def test_no_docker_socket_or_business_config_mounts(self) -> None:
        for name, service in self.services.items():
            for volume in service.get("volumes") or []:
                read_only = False
                if isinstance(volume, str):
                    source, _, remainder = volume.partition(":")
                    text = volume
                    read_only = remainder.endswith(":ro")
                    is_bind = source.startswith((".", "/"))
                else:
                    source = str(volume.get("source", ""))
                    text = f"{source}->{volume.get('target', '')}"
                    read_only = bool(volume.get("read_only"))
                    is_bind = volume.get("type") == "bind"
                    self.assertIn(volume.get("type"), {"bind", "volume"}, text)
                with self.subTest(service=name, mount=text):
                    self.assertNotIn("docker.sock", source)
                    self.assertNotIn("backend/.env", source)
                    self.assertNotIn("compose.integration", source)
                    if is_bind:
                        self.assertTrue(read_only, f"{name} 的绑定挂载必须只读：{text}")

    def test_business_logs_are_mounted_read_only(self) -> None:
        alloy_volumes = self.services["alloy"]["volumes"]
        log_mount = next(
            item for item in alloy_volumes
            if isinstance(item, dict) and item.get("target") == "/var/log/math-agent"
        )
        self.assertEqual(log_mount["source"], "./.runtime/logs")
        self.assertIs(log_mount["read_only"], True)

    def test_alloy_position_storage_is_a_named_volume(self) -> None:
        volumes = self.compose.get("volumes") or {}
        self.assertEqual(set(volumes), {"loki-data", "alloy-positions", "grafana-data"})
        targets = set()
        for item in self.services["alloy"]["volumes"]:
            if isinstance(item, str):
                source, _, target = item.partition(":")
                if source in volumes:
                    targets.add(target.split(":")[0])
            elif item.get("type") == "volume":
                targets.add(item.get("target"))
        self.assertIn("/alloy-data", targets)

    def test_secret_is_a_file_secret_not_an_env_password(self) -> None:
        secrets_block = self.compose.get("secrets") or {}
        self.assertEqual(set(secrets_block), {"grafana_admin_password"})
        self.assertEqual(
            secrets_block["grafana_admin_password"].get("file"),
            "./.runtime/observability/grafana-admin-password",
        )
        self.assertEqual(self.services["grafana"].get("secrets"), ["grafana_admin_password"])
        environment = self.services["grafana"].get("environment") or {}
        self.assertNotIn("GF_SECURITY_ADMIN_PASSWORD", environment)
        self.assertEqual(
            environment.get("GF_SECURITY_ADMIN_PASSWORD__FILE"),
            "/run/secrets/grafana_admin_password",
        )

    def test_grafana_disables_anonymous_access_and_telemetry(self) -> None:
        environment = self.services["grafana"].get("environment") or {}
        expected = {
            "GF_AUTH_ANONYMOUS_ENABLED": "false",
            "GF_USERS_ALLOW_SIGN_UP": "false",
            "GF_ANALYTICS_REPORTING_ENABLED": "false",
            "GF_ANALYTICS_CHECK_FOR_UPDATES": "false",
            "GF_ANALYTICS_CHECK_FOR_PLUGIN_UPDATES": "false",
            "GF_PLUGINS_PREINSTALL_DISABLED": "true",
        }
        for key, value in expected.items():
            with self.subTest(key=key):
                self.assertEqual(environment.get(key), value)

    def test_grafana_is_reachable_on_the_documented_loopback_url(self) -> None:
        environment = self.services["grafana"].get("environment") or {}
        self.assertEqual(environment.get("GF_SERVER_ROOT_URL"), "http://127.0.0.1:3001")
        self.assertEqual(self.services["grafana"].get("user"), "0:0")

    def test_alloy_disables_reporting_and_binds_only_the_internal_network(self) -> None:
        command = " ".join(self.services["alloy"]["command"])
        self.assertIn("--disable-reporting", command)
        self.assertIn("--storage.path=/alloy-data", command)
        self.assertIn("--server.http.enable-pprof=false", command)
        # 需要被同网络的 Grafana 访问就绪端点，因此监听容器内全部地址而无宿主端口。
        self.assertIn("--server.http.listen-addr=0.0.0.0:12345", command)

    def test_loki_runs_single_binary_target(self) -> None:
        command = " ".join(self.services["loki"]["command"])
        self.assertIn("-config.file=/etc/loki/config.yml", command)
        self.assertIn("-target=all", command)


class LokiRetentionTests(unittest.TestCase):
    """7 天保留、查询回溯与 Compactor 删除。"""

    @classmethod
    def setUpClass(cls) -> None:
        if yaml is None:
            raise unittest.SkipTest("需要 PyYAML 解析 loki/config.yml")
        if not LOKI_CONFIG.is_file():
            raise unittest.SkipTest("ops/observability/loki/config.yml 尚未实现")
        cls.loki = _load_yaml(LOKI_CONFIG)

    def test_retention_and_lookback_are_seven_days(self) -> None:
        limits = self.loki["limits_config"]
        self.assertEqual(limits["retention_period"], "168h")
        self.assertEqual(limits["max_query_lookback"], "168h")
        self.assertIs(limits["reject_old_samples"], True)
        self.assertEqual(limits["reject_old_samples_max_age"], "168h")

    def test_compactor_deletes_expired_chunks(self) -> None:
        compactor = self.loki["compactor"]
        self.assertIs(compactor["retention_enabled"], True)
        self.assertEqual(compactor["delete_request_store"], "filesystem")
        self.assertIn("working_directory", compactor)

    def test_schema_is_tsdb_v13_with_24h_index(self) -> None:
        configs = self.loki["schema_config"]["configs"]
        self.assertEqual(len(configs), 1)
        schema = configs[0]
        self.assertEqual(schema["store"], "tsdb")
        self.assertEqual(schema["object_store"], "filesystem")
        self.assertEqual(schema["schema"], "v13")
        self.assertEqual(schema["index"]["period"], "24h")

    def test_analytics_and_unknown_metadata_discovery_are_off(self) -> None:
        self.assertIs(self.loki["analytics"]["reporting_enabled"], False)
        limits = self.loki["limits_config"]
        # 标签契约固定为 app/service/level，不自动发现服务名或级别。
        self.assertEqual(limits["discover_service_name"], [])
        self.assertIs(limits["discover_log_levels"], False)


class AlloyAllowlistTests(unittest.TestCase):
    """严格允许列表与安全投影：原文默认 DROP。"""

    @classmethod
    def setUpClass(cls) -> None:
        if not ALLOY_CONFIG.is_file():
            raise unittest.SkipTest("ops/observability/alloy/config.alloy 尚未实现")
        cls.text = _read(ALLOY_CONFIG)

    def test_starts_from_end_and_recovers_corruption_from_end(self) -> None:
        self.assertRegex(self.text, r"tail_from_end\s*=\s*true")
        self.assertRegex(self.text, r'on_positions_file_error\s*=\s*"restart_from_end"')

    def test_labels_are_limited_to_app_service_level(self) -> None:
        match = re.search(r"stage\.label_keep\s*\{[^}]*values\s*=\s*\[([^\]]*)\]", self.text)
        self.assertIsNotNone(match, "缺少 label_keep 约束")
        labels = re.findall(r'"([^"]+)"', match.group(1))
        self.assertEqual(labels, ALLOWED_LABELS)
        # trace 是 JSON 检索字段而非高基数索引标签。
        self.assertNotIn("trace", labels)

    def test_no_template_interpolates_the_raw_entry_or_message(self) -> None:
        template_lines = [line for line in self.text.splitlines() if "template =" in line and "{{" in line]
        self.assertTrue(template_lines, "缺少安全投影模板")
        for line in template_lines:
            with self.subTest(line=line.strip()[:80]):
                self.assertNotRegex(line, r"\.\s*Entry\b")
                self.assertNotRegex(line, r"\.\s*message\b")

    def test_unknown_events_fall_back_to_a_drop_sentinel(self) -> None:
        self.assertIn("__DROP__", self.text)
        self.assertRegex(
            self.text,
            r"stage\.drop\s*\{[^}]*source\s*=\s*\"safe_json\"[^}]*expression\s*=\s*`\^__DROP__\$`",
        )

    def test_oversize_and_multiline_lines_are_dropped_before_parsing(self) -> None:
        self.assertRegex(self.text, r"longer_than\s*=\s*\"4KB\"")

    def test_projection_keeps_only_safe_enumerated_fields(self) -> None:
        for field in ('"event"', '"level"', '"trace"', '"task"', '"stage"'):
            self.assertIn(field, self.text, f"投影缺少字段 {field}")
        for field in ('"status"', '"duration_ms"'):
            self.assertIn(field, self.text)
        # 不采集 SQL/参数/正文/秘密/URL/查询串。
        for forbidden in ("sql", "params", "prompt", "password", "secret", "url", "query"):
            with self.subTest(forbidden=forbidden):
                self.assertNotRegex(
                    self.text, rf'"\w*{forbidden}\w*"\s*:', f"投影出现可疑字段 {forbidden}"
                )

    def test_writes_only_to_the_internal_loki_endpoint(self) -> None:
        self.assertEqual(
            re.findall(r'url\s*=\s*"([^"]+)"', self.text), ["http://loki:3100/loki/api/v1/push"]
        )

    def test_trace_and_task_captures_are_uuid_or_hex_shaped(self) -> None:
        self.assertIn("[0-9a-f]{32}", self.text, "trace 必须是 32 位小写十六进制")
        self.assertIn("[0-9a-fA-F]{8}-[0-9a-fA-F]{4}", self.text, "task 必须是 UUID 形状")


class GrafanaProvisioningTests(unittest.TestCase):
    """数据源、仪表板与查询形状。"""

    @classmethod
    def setUpClass(cls) -> None:
        for path in (DATASOURCE_FILE, DASHBOARD_PROVIDER_FILE, DASHBOARD_FILE):
            if not path.is_file():
                raise unittest.SkipTest(f"{path.relative_to(REPO_ROOT)} 尚未实现")
        if yaml is None:
            raise unittest.SkipTest("需要 PyYAML 解析 provisioning 配置")

    def test_datasource_points_at_internal_loki(self) -> None:
        datasources = _load_yaml(DATASOURCE_FILE)["datasources"]
        self.assertEqual(len(datasources), 1)
        datasource = datasources[0]
        self.assertEqual(datasource["type"], "loki")
        self.assertEqual(datasource["url"], "http://loki:3100")
        self.assertEqual(datasource["uid"], "math-agent-loki")
        self.assertIs(datasource["isDefault"], True)
        self.assertIs(datasource["editable"], False)

    def test_dashboard_provider_loads_the_dashboards_directory(self) -> None:
        providers = _load_yaml(DASHBOARD_PROVIDER_FILE)["providers"]
        self.assertEqual(len(providers), 1)
        provider = providers[0]
        self.assertEqual(provider["options"]["path"], "/etc/grafana/dashboards")
        self.assertIs(provider["editable"], False)

    def test_dashboard_uid_and_panels(self) -> None:
        dashboard = json.loads(_read(DASHBOARD_FILE))
        self.assertEqual(dashboard["uid"], "math-agent-local-logs")
        self.assertEqual(dashboard["title"], "Math Agent — 本机安全日志")
        targets = [
            target
            for panel in dashboard.get("panels", [])
            for target in panel.get("targets", [])
            if target.get("expr")
        ]
        self.assertGreaterEqual(len(targets), 2, "仪表板至少要有一览与错误摘要两个查询")
        for target in targets:
            with self.subTest(expr=target["expr"][:60]):
                self.assertIn('{app="math-agent",service=~"${service:regex}"}', target["expr"])
                self.assertIn('json | __error__=""', target["expr"])
                # trace 以过滤而非标签方式参与查询。
                self.assertNotIn('trace="', target["expr"].split("{", 1)[0])
            self.assertEqual(target.get("datasource", {}).get("uid"), "math-agent-loki")

    def test_error_panel_selects_events_without_a_status_field(self) -> None:
        dashboard = json.loads(_read(DASHBOARD_FILE))
        exprs = [
            target["expr"]
            for panel in dashboard.get("panels", [])
            for target in panel.get("targets", [])
            if target.get("expr")
        ]
        error_expr = next((expr for expr in exprs if 'level="error"' in expr), None)
        self.assertIsNotNone(error_expr, "缺少错误摘要查询")
        # 无 status 字段的 Celery/导入失败事件也必须被选入错误摘要。
        for predicate in ('status>=400', 'event="celery_task_raised"', 'state="FAILURE"'):
            with self.subTest(predicate=predicate):
                self.assertIn(predicate, error_expr)


class ManagementScriptTests(unittest.TestCase):
    """管理脚本 init/credentials 的秘密强度、权限、幂等与拒绝路径（无需 Docker）。"""

    def setUp(self) -> None:
        if not MANAGEMENT_SCRIPT.is_file():
            self.skipTest("scripts/observability.sh 尚未实现")
        self.addCleanup(self._cleanup_temp)
        self._temp = tempfile.TemporaryDirectory(prefix="mathagent-observability-script-")
        self.root = Path(self._temp.name)
        (self.root / "scripts").mkdir()
        shutil.copy2(MANAGEMENT_SCRIPT, self.root / "scripts" / "observability.sh")
        for name in ("compose.observability.yml",):
            source = REPO_ROOT / name
            if source.is_file():
                shutil.copy2(source, self.root / name)
        if OPS_DIR.is_dir():
            shutil.copytree(OPS_DIR, self.root / "ops" / "observability")
        self.private_dir = self.root / SECRET_RELATIVE_PATH.parent
        self.password_file = self.root / SECRET_RELATIVE_PATH

    def _cleanup_temp(self) -> None:
        self._temp.cleanup()

    def _script(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return _run(["bash", "scripts/observability.sh", *arguments], cwd=self.root)

    def _mode(self, path: Path) -> int:
        return path.stat().st_mode & 0o777

    def test_script_is_executable_and_parses(self) -> None:
        self.assertTrue(os.access(MANAGEMENT_SCRIPT, os.X_OK), "脚本必须可执行")
        completed = _run(["bash", "-n", str(MANAGEMENT_SCRIPT)])
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_init_creates_a_strong_secret_with_tight_permissions(self) -> None:
        completed = self._script("init")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(self.password_file.is_file())
        secret = self.password_file.read_text(encoding="utf-8").strip()
        self.assertGreaterEqual(len(secret), 32, "秘密至少 32 个有效字符")
        self.assertRegex(secret, r"^[0-9a-f]{64}$")
        self.assertEqual(self._mode(self.private_dir), 0o700)
        self.assertEqual(self._mode(self.password_file), 0o600)
        # 初始化不得把秘密写到任何输出流。
        self.assertNotIn(secret, completed.stdout + completed.stderr)

    def test_init_is_idempotent_and_never_overwrites(self) -> None:
        self.assertEqual(self._script("init").returncode, 0)
        secret = self.password_file.read_text(encoding="utf-8")
        second = self._script("init")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(self.password_file.read_text(encoding="utf-8"), secret)
        self.assertNotIn(secret.strip(), second.stdout + second.stderr)

    def test_init_rejects_world_readable_secret_without_modifying_it(self) -> None:
        self.assertEqual(self._script("init").returncode, 0)
        self.password_file.chmod(0o644)
        secret = self.password_file.read_text(encoding="utf-8")
        completed = self._script("init")
        self.assertNotEqual(completed.returncode, 0, "错误权限必须被拒绝")
        self.assertEqual(self._mode(self.password_file), 0o644, "不得自动放宽/收紧既有权限")
        self.assertEqual(self.password_file.read_text(encoding="utf-8"), secret)

    def test_init_rejects_loose_private_directory_without_modifying_it(self) -> None:
        self.assertEqual(self._script("init").returncode, 0)
        self.private_dir.chmod(0o755)
        completed = self._script("init")
        self.assertNotEqual(completed.returncode, 0, "0700 之外必须被拒绝")
        self.assertEqual(self._mode(self.private_dir), 0o755)

    def test_init_rejects_weak_or_malformed_secret(self) -> None:
        self.assertEqual(self._script("init").returncode, 0)
        for weak in ("short-secret", "A" * 64, "g" * 64, "a" * 63):
            with self.subTest(secret=weak[:8]):
                self._write_secret(weak)
                completed = self._script("init")
                self.assertNotEqual(completed.returncode, 0, f"弱秘密必须被拒绝：{weak[:8]}")
                self.assertEqual(self.password_file.read_text(encoding="utf-8").strip(), weak)

    def test_init_and_credentials_reject_symlinked_private_paths(self) -> None:
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (self.root / ".runtime").mkdir()
        (self.root / ".runtime" / "observability").symlink_to(elsewhere)
        for command in ("init", "credentials"):
            with self.subTest(command=command):
                completed = self._script(command)
                self.assertNotEqual(completed.returncode, 0, "符号链接必须被拒绝")
                self.assertEqual(list(elsewhere.iterdir()), [], "不得通过符号链接写入")

    def test_credentials_prints_the_secret_but_init_does_not(self) -> None:
        self.assertEqual(self._script("init").returncode, 0)
        secret = self.password_file.read_text(encoding="utf-8").strip()
        completed = self._script("credentials")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn(secret, completed.stdout)
        self.assertIn("127.0.0.1:3001", completed.stdout)
        self.assertIn("admin", completed.stdout)

    def test_credentials_requires_initialised_secret(self) -> None:
        completed = self._script("credentials")
        self.assertNotEqual(completed.returncode, 0)

    def test_usage_errors_use_exit_code_64(self) -> None:
        for arguments in (("deploy",), ("logs", "tempo"), ("status", "extra")):
            with self.subTest(arguments=arguments):
                completed = self._script(*arguments)
                self.assertEqual(completed.returncode, 64, completed.stderr)
        self.assertEqual(self._script("--help").returncode, 0)

    def test_start_requires_the_regular_runtime_log_directory(self) -> None:
        self.assertEqual(self._script("init").returncode, 0)
        completed = self._script("start")
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn(".runtime/logs", completed.stderr + completed.stdout)

    def _write_secret(self, value: str) -> None:
        self.private_dir.mkdir(parents=True, exist_ok=True)
        self.private_dir.chmod(0o700)
        self.password_file.write_text(value + "\n", encoding="utf-8")
        self.password_file.chmod(0o600)


@unittest.skipUnless(_docker_cli_ready(), "需要可用的 Docker CLI 与守护进程")
class NativeConfigValidationTests(unittest.TestCase):
    """用官方镜像自带的校验入口验证原生配置（不启动长期容器）。"""

    def test_compose_config_is_valid_and_publishes_only_one_loopback_port(self) -> None:
        completed = _run(["docker", "compose", "-f", str(COMPOSE_FILE), "config", "--format", "json"])
        self.assertEqual(completed.returncode, 0, completed.stderr)
        config = json.loads(completed.stdout)
        self.assertEqual(config["name"], PROJECT_NAME)
        published = {
            name: service.get("ports") or [] for name, service in config["services"].items()
        }
        self.assertEqual(published["loki"], [])
        self.assertEqual(published["alloy"], [])
        self.assertEqual(len(published["grafana"]), 1)
        port = published["grafana"][0]
        self.assertEqual(port["host_ip"], "127.0.0.1")
        self.assertEqual(str(port["published"]), "3001")
        self.assertEqual(port["target"], 3000)
        self.assertIs(config["networks"]["observability"]["internal"], True)
        self.assertFalse(config["networks"]["grafana-access"].get("internal", False))
        self.assertEqual(
            set(config["services"]["grafana"]["networks"]), {"observability", "grafana-access"}
        )
        for name in ("loki", "alloy"):
            self.assertEqual(set(config["services"][name]["networks"]), {"observability"})

    def test_alloy_native_validation(self) -> None:
        if not ALLOY_CONFIG.is_file():
            self.skipTest("Alloy 配置尚未实现")
        completed = _run(
            [
                "docker", "run", "--rm", "--network", "none",
                "-v", f"{ALLOY_CONFIG}:/etc/alloy/config.alloy:ro",
                "grafana/alloy:v1.21.0", "validate", "/etc/alloy/config.alloy",
            ],
            timeout=180,
        )
        self.assertEqual(completed.returncode, 0, (completed.stdout + completed.stderr)[-2000:])

    def test_loki_native_validation(self) -> None:
        if not LOKI_CONFIG.is_file():
            self.skipTest("Loki 配置尚未实现")
        completed = _run(
            [
                "docker", "run", "--rm", "--network", "none", "--entrypoint", "/usr/bin/loki",
                "-v", f"{LOKI_CONFIG}:/etc/loki/config.yml:ro",
                "grafana/loki:3.7.8", "-verify-config", "-config.file=/etc/loki/config.yml",
            ],
            timeout=180,
        )
        self.assertEqual(completed.returncode, 0, (completed.stdout + completed.stderr)[-2000:])

    def test_management_script_config_hides_the_secret(self) -> None:
        if not MANAGEMENT_SCRIPT.is_file():
            self.skipTest("管理脚本尚未实现")
        with tempfile.TemporaryDirectory(prefix="mathagent-observability-config-") as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            shutil.copy2(MANAGEMENT_SCRIPT, root / "scripts" / "observability.sh")
            shutil.copy2(COMPOSE_FILE, root / "compose.observability.yml")
            shutil.copytree(OPS_DIR, root / "ops" / "observability")
            secret = secrets.token_hex(32)
            private = root / SECRET_RELATIVE_PATH.parent
            private.mkdir(parents=True)
            private.chmod(0o700)
            password_file = root / SECRET_RELATIVE_PATH
            password_file.write_text(secret + "\n", encoding="utf-8")
            password_file.chmod(0o600)
            completed = _run(["bash", "scripts/observability.sh", "config"], cwd=root)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertNotIn(secret, completed.stdout + completed.stderr)
            self.assertIn("math-agent-observability", completed.stdout)


@unittest.skipUnless(
    os.environ.get(E2E_ENV) == "1",
    f"隔离端到端需要显式设置 {E2E_ENV}=1（需要 Docker）",
)
@unittest.skipUnless(_docker_cli_ready(), "需要可用的 Docker CLI 与守护进程")
class IsolatedStackEndToEndTests(unittest.TestCase):
    """在自有 Compose 项目里验证真实 Alloy→Loki→Grafana 行为。

    只使用临时根目录、自有 project/volume/network，不接管正式栈，
    不发布 Loki/Alloy 端口，Grafana 使用临时空闲 loopback 端口。
    """

    @classmethod
    def setUpClass(cls) -> None:
        for path in (COMPOSE_FILE, ALLOY_CONFIG, LOKI_CONFIG):
            if not path.is_file():
                raise unittest.SkipTest(f"{path.name} 尚未实现")
        if _project_containers(E2E_PROJECT):
            raise unittest.SkipTest(f"隔离项目 {E2E_PROJECT} 已有容器，先手动清理")
        cls.root_dir = tempfile.TemporaryDirectory(prefix="mathagent-observability-e2e-")
        cls.root = Path(cls.root_dir.name)
        shutil.copy2(COMPOSE_FILE, cls.root / "compose.observability.yml")
        shutil.copytree(OPS_DIR, cls.root / "ops" / "observability")
        cls.logs_dir = cls.root / ".runtime" / "logs"
        cls.logs_dir.mkdir(parents=True)
        private = cls.root / SECRET_RELATIVE_PATH.parent
        private.mkdir(parents=True)
        private.chmod(0o700)
        cls.secret = secrets.token_hex(32)
        password_file = cls.root / SECRET_RELATIVE_PATH
        password_file.write_text(cls.secret + "\n", encoding="utf-8")
        password_file.chmod(0o600)
        cls.grafana_port = _free_loopback_port()
        cls.override = cls.root / "test-override.yml"
        # 只改 Grafana 宿主端口以避让正式栈的 3001；其余契约保持产品原样。
        cls.override.write_text(
            "services:\n"
            "  grafana:\n"
            f'    ports: !override ["127.0.0.1:{cls.grafana_port}:3000"]\n',
            encoding="utf-8",
        )
        cls.api_log = cls.logs_dir / "api.log"
        cls.worker_log = cls.logs_dir / "worker.log"
        # Alloy 在启动时按 glob 匹配文件；worker.log 必须先存在，否则后续追加不被跟踪。
        cls.worker_log.write_text("", encoding="utf-8")
        cls.trace = secrets.token_hex(16)
        cls.worker_trace = secrets.token_hex(16)
        # 「启用前」的历史行必须在栈启动前写入，用于验证 tail_from_end 不补读。
        # 必须是可通过允许列表的行，否则被拒收无法证明“从末尾开始”而非“被过滤”。
        cls.legacy_trace = secrets.token_hex(16)
        cls.api_log.write_text(
            "INFO:app.utils.tracing_middleware:HTTP request completed method=GET "
            f"path=/imports status=200 duration_ms=3.00 "
            f"[trace={cls.legacy_trace} task=- stage=-]\n",
            encoding="utf-8",
        )

        cls.up = cls._compose("up", "--detach", timeout=900)
        cls.alloy_ready = cls.up.returncode == 0 and _wait_until(
            lambda: cls._exec_in("grafana", "curl", "--fail", "--silent",
                                 "http://alloy:12345/-/ready").returncode == 0,
            timeout=300, interval=3.0,
        )
        cls.loki_ready = bool(cls.alloy_ready) and _wait_until(
            lambda: cls._exec_in("grafana", "curl", "--fail", "--silent",
                                 "http://loki:3100/ready").returncode == 0,
            timeout=180, interval=3.0,
        )
        cls.startup_diagnostics = None
        if not (cls.alloy_ready and cls.loki_ready):
            cls.startup_diagnostics = {
                service: cls._compose("logs", "--tail", "15", service).stdout[-1200:]
                for service in ("alloy", "loki", "grafana")
            }

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls._compose("down", "--volumes", "--remove-orphans", timeout=300)
        finally:
            cls.root_dir.cleanup()

    def _require_ready(self) -> None:
        if not (type(self).alloy_ready and type(self).loki_ready):
            self.fail(
                "隔离日志栈未就绪："
                + json.dumps(type(self).startup_diagnostics, ensure_ascii=False)
            )

    @classmethod
    def _compose(cls, *arguments: str, timeout: int = 300) -> subprocess.CompletedProcess[str]:
        return _run(
            [
                "docker", "compose",
                "--project-name", E2E_PROJECT,
                "--project-directory", str(cls.root),
                "--env-file", "/dev/null",
                "--file", str(cls.root / "compose.observability.yml"),
                "--file", str(cls.override),
                *arguments,
            ],
            cwd=cls.root,
            timeout=timeout,
        )

    @classmethod
    def _exec_in(cls, service: str, *command: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
        return cls._compose("exec", "-T", service, *command, timeout=timeout)

    @classmethod
    def _loki_query(cls, query: str, *, limit: int = 500) -> dict:
        completed = cls._exec_in(
            "grafana",
            "curl", "--fail", "--silent", "--show-error", "--max-time", "20",
            "--get", "http://loki:3100/loki/api/v1/query_range",
            "--data-urlencode", f"query={query}",
            "--data-urlencode", f"limit={limit}",
            "--data-urlencode", f"start={int((time.time() - 3600) * 1e9)}",
            "--data-urlencode", f"end={int(time.time() * 1e9)}",
        )
        if completed.returncode != 0:
            raise AssertionError(
                f"Loki 查询失败：{completed.stderr.strip()[:800] or completed.stdout.strip()[:800]}"
            )
        payload = json.loads(completed.stdout)
        if payload.get("status") != "success":
            raise AssertionError(f"Loki 返回非 success：{json.dumps(payload)[:800]}")
        return payload

    SELECTOR = '{app="math-agent"} | json | __error__=""'

    @classmethod
    def _loki_lines(cls, query: str | None = None, *, limit: int = 500) -> list[str]:
        payload = cls._loki_query(query or cls.SELECTOR, limit=limit)
        return [line for stream in payload["data"]["result"] for _, line in stream["values"]]

    def _write_log(self, path: Path, *lines: str) -> None:
        with path.open("a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def _wait_for_line(self, needle: str, *, timeout: float = 90) -> list[str]:
        return _wait_until(lambda: [line for line in self._loki_lines() if needle in line] or None,
                           timeout=timeout, interval=2.0) or []

    def _count_for_trace(self, trace: str) -> int:
        """trace 是 JSON 字段而非标签，必须经 json 解析后再过滤。"""
        return len(self._loki_lines(f'{self.SELECTOR} | trace="{trace}"', limit=500))

    def test_a_stack_is_ready_and_exposes_no_loki_or_alloy_host_port(self) -> None:
        self._require_ready()
        published = _run(
            ["docker", "ps", "--filter", f"label=com.docker.compose.project={E2E_PROJECT}",
             "--format", "{{.Names}}\t{{.Ports}}"],
            timeout=60,
        ).stdout
        for name in ("alloy", "loki"):
            self.assertNotRegex(published, rf"{E2E_PROJECT}-{name}-\d+\t[^\n]*->", "不得发布宿主端口")

    def test_b_enabled_before_history_is_not_backfilled(self) -> None:
        self._require_ready()
        self.assertEqual(
            self._count_for_trace(self.legacy_trace), 0,
            "启用前的历史日志不得被采入（tail_from_end）",
        )

    def test_c_safe_events_are_projected_and_dangerous_lines_dropped(self) -> None:
        self._require_ready()
        worker_trace = type(self).worker_trace
        self._write_log(
            self.api_log,
            f"INFO:app.utils.tracing_middleware:HTTP request completed method=GET "
            f"path=/imports status=200 duration_ms=42.15 [trace={self.trace} task=- stage=-]",
            f"INFO:app.utils.tracing_middleware:HTTP request completed method=POST "
            f"path=/imports/file status=500 duration_ms=9.99 [trace={self.trace} task=- stage=-]",
            f"ERROR:app.utils.tracing_middleware:HTTP request failed "
            f"[trace={self.trace} task=- stage=-]",
            # 以下全部必须默认 DROP。
            f"SELECT * FROM questions WHERE id = '{DANGEROUS_SENTINELS[0]}' [trace={self.trace} task=- stage=-]",
            f"INFO:app.utils.tracing_middleware:HTTP request completed method=GET "
            f"path=/imports/abc/preview?token={DANGEROUS_SENTINELS[5]} status=200 "
            f"duration_ms=1.00 [trace={self.trace} task=- stage=-]",
            f"SELECT * FROM llm_calls WHERE prompt = '{DANGEROUS_SENTINELS[2]}' "
            f"params={DANGEROUS_SENTINELS[1]} [trace={self.trace} task=- stage=-]",
            f"DEBUG:app.utils.tracing_middleware:HTTP request completed method=GET path=/imports "
            f"status=200 duration_ms=1.00 secret={DANGEROUS_SENTINELS[3]} "
            f"url=https://{DANGEROUS_SENTINELS[4]}.example.com [trace={self.trace} task=- stage=-]",
            f"RuntimeError: {DANGEROUS_SENTINELS[6]} [trace={self.trace} task=- stage=-]",
            f"INFO:app.utils.tracing_middleware:HTTP request completed method=GET path=/imports "
            f"status=200 duration_ms=1.00 [trace={self.trace} task=not-a-uuid stage=-]",
        )
        self._write_log(
            self.worker_log,
            f"[2026-10-20 10:30:00,100: INFO/ForkPoolWorker-3] Task app.tasks.reconcile_import_jobs"
            f"[11111111-2222-3333-4444-555555555555] raised unexpected: <omitted> "
            f"[trace={worker_trace} task=11111111-2222-3333-4444-555555555555 "
            f"stage=app.tasks.reconcile_import_jobs]",
            f"[2026-10-20 10:30:00,200: INFO/ForkPoolWorker-3] Celery task finished state=FAILURE "
            f"[trace={worker_trace} task=11111111-2222-3333-4444-555555555555 "
            f"stage=app.tasks.reconcile_import_jobs]",
        )

        api_lines = self._wait_for_line(self.trace)
        self.assertTrue(api_lines, "安全 HTTP 事件未入库")
        worker_lines = self._wait_for_line(worker_trace)
        self.assertTrue(worker_lines, "安全 Celery 事件未入库")
        lines = api_lines + worker_lines
        for line in lines:
            with self.subTest(line=line[:80]):
                self.assertIsInstance(json.loads(line), dict, "入库行必须是投影后的 JSON")
                for sentinel in DANGEROUS_SENTINELS:
                    self.assertNotIn(sentinel, line, f"危险内容泄漏：{sentinel}")

        projected = [json.loads(line) for line in lines]
        self.assertTrue(
            any(item.get("event") == "http_completed" and item.get("status") == 200 for item in projected),
            "正常 HTTP 事件未投影",
        )
        self.assertTrue(
            any(item.get("event") == "http_completed" and item.get("status") == 500 for item in projected),
            "错误状态码 HTTP 事件未投影",
        )
        self.assertTrue(
            any(item.get("event") == "http_failed" and item.get("level") == "error" for item in projected),
            "HTTP 失败事件未投影为 error",
        )
        self.assertTrue(
            any(item.get("event") == "celery_task_raised" for item in projected),
            "Celery 异常事件未投影",
        )
        self.assertTrue(
            any(item.get("state") == "FAILURE" for item in projected),
            "Celery FAILURE 状态未投影",
        )
        for item in projected:
            self.assertLessEqual(set(item) - {"event", "level", "trace", "task", "stage",
                                              "method", "route", "status", "duration_ms",
                                              "job", "error_type", "continue", "task_name",
                                              "duration_seconds", "state"},
                                 set(), f"投影出现未允许字段：{sorted(item)}")

        for sentinel in DANGEROUS_SENTINELS:
            with self.subTest(raw=sentinel):
                self.assertFalse(self._wait_for_line(sentinel, timeout=5),
                                 f"危险原文入库：{sentinel}")

    def test_d_labels_are_only_app_service_level(self) -> None:
        self._require_ready()
        payload = self._loki_query('{app="math-agent"}', limit=200)
        self.assertTrue(payload["data"]["result"], "没有任何入库流")
        for stream in payload["data"]["result"]:
            self.assertLessEqual(set(stream["stream"]), set(ALLOWED_LABELS),
                                 f"出现未允许标签：{sorted(stream['stream'])}")

    def test_e_restart_continues_from_the_persisted_position(self) -> None:
        self._require_ready()
        self.assertEqual(self._compose("stop", "alloy", timeout=120).returncode, 0)
        marker = secrets.token_hex(16)
        self._write_log(
            self.api_log,
            f"INFO:app.utils.tracing_middleware:HTTP request completed method=GET path=/papers "
            f"status=201 duration_ms=7.00 [trace={marker} task=- stage=-]",
        )
        self.assertEqual(self._compose("start", "alloy", timeout=180).returncode, 0)
        self.assertTrue(
            self._wait_for_line(marker), "停机期间追加的行未在重启后续读"
        )

    def _rewrite_positions(self, content: str) -> None:
        """经只读挂载拷入卷，避免把内容拼进 shell 引号导致转义问题。"""
        with tempfile.TemporaryDirectory(prefix="mathagent-positions-") as directory:
            staged = Path(directory) / "positions.yml"
            staged.write_text(content, encoding="utf-8")
            staged.chmod(0o600)
            completed = _run(
                [
                    "docker", "run", "--rm",
                    "--volume", f"{E2E_PROJECT}_alloy-positions:/data",
                    "--volume", f"{staged}:/staged/positions.yml:ro",
                    "alpine:3.20", "sh", "-c",
                    "for f in $(find /data -name positions.yml); do "
                    'cp /staged/positions.yml "$f"; done',
                ],
                timeout=120,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr[-800:])

    def _stop_alloy(self) -> None:
        """改/坏位置文件前必须先停 Alloy，否则运行中的 flush 会覆盖测试写入。"""
        self.assertEqual(self._compose("stop", "alloy", timeout=120).returncode, 0)

    def _start_alloy_and_wait_ready(self) -> bool:
        self.assertEqual(self._compose("start", "alloy", timeout=180).returncode, 0)
        return bool(
            _wait_until(
                lambda: self._exec_in("grafana", "curl", "--fail", "--silent",
                                      "http://alloy:12345/-/ready").returncode == 0,
                timeout=180, interval=3.0,
            )
        )

    def test_f_bad_offset_value_restarts_from_tail_without_backfill(self) -> None:
        self._require_ready()
        historical = secrets.token_hex(16)
        self._write_log(
            self.api_log,
            f"INFO:app.utils.tracing_middleware:HTTP request completed method=GET path=/imports "
            f"status=200 duration_ms=1.00 [trace={historical} task=- stage=-]",
        )
        self.assertTrue(self._wait_for_line(historical), "损坏前的行未先完成采集")
        self.assertEqual(self._count_for_trace(historical), 1)

        # 停 Alloy → 写入“合法 YAML、非法 position 值” → 起 Alloy → 等就绪。
        self._stop_alloy()
        self._rewrite_positions(
            "positions:\n  ? path: /var/log/math-agent/api.log\n"
            "    labels: '{app=\"math-agent\", service=\"api\"}'\n  : \"not-a-number\"\n"
        )
        self.assertTrue(self._start_alloy_and_wait_ready(), "位置值损坏后 Alloy 未恢复就绪")

        # 必须等就绪后再追加，否则新行可能落在跳尾位置之前而被正确跳过。
        fresh = secrets.token_hex(16)
        self._write_log(
            self.api_log,
            f"INFO:app.utils.tracing_middleware:HTTP request completed method=GET path=/papers "
            f"status=200 duration_ms=2.00 [trace={fresh} task=- stage=-]",
        )
        self.assertTrue(self._wait_for_line(fresh), "位置值损坏后未从末尾恢复采集")
        # 从末尾恢复意味着旧行不会被再次读出：计数保持 1。
        self.assertEqual(self._count_for_trace(historical), 1, "位置损坏后补读了历史")

    def test_g_whole_positions_file_corruption_fails_closed(self) -> None:
        self._require_ready()
        historical = secrets.token_hex(16)
        self._write_log(
            self.api_log,
            f"INFO:app.utils.tracing_middleware:HTTP request completed method=GET path=/health "
            f"status=200 duration_ms=0.50 [trace={historical} task=- stage=-]",
        )
        self.assertTrue(self._wait_for_line(historical), "损坏前的行未先完成采集")

        self._stop_alloy()
        self._rewrite_positions("positions: [broken")
        # 整体 YAML 损坏按已确认语义 fail closed：Alloy 拒绝启动并报错，而不是静默补读历史。
        completed = self._compose("start", "alloy", timeout=180)
        self.assertEqual(completed.returncode, 0, completed.stderr[-800:])
        crashed = _wait_until(
            lambda: (
                self._compose("ps", "--all", "--format", "{{.Service}} {{.State}}").stdout
            ).count("alloy running") == 0,
            timeout=120, interval=3.0,
        )
        marker = secrets.token_hex(16)
        self._write_log(
            self.api_log,
            f"INFO:app.utils.tracing_middleware:HTTP request completed method=GET path=/health "
            f"status=200 duration_ms=0.60 [trace={marker} task=- stage=-]",
        )
        self.assertFalse(self._wait_for_line(marker, timeout=20), "整体损坏后仍继续采集新行")
        self.assertEqual(self._count_for_trace(historical), 1, "整体损坏后补读了历史")
        if crashed:
            logs = self._compose("logs", "--tail", "10", "alloy").stdout
            self.assertRegex(
                logs, r"(?i)(position|yaml|error|fail)",
                "整体损坏后 Alloy 未给出可诊断的失败信息",
            )

    def test_h_unauthenticated_grafana_reads_are_denied(self) -> None:
        self._require_ready()
        base = f"http://127.0.0.1:{self.grafana_port}"
        for path in (
            "/api/ds/query",
            "/api/search",
            "/api/admin/settings",
            "/api/datasources/proxy/uid/math-agent-loki/loki/api/v1/query?query=%7Bapp%3D%22math-agent%22%7D",
        ):
            with self.subTest(path=path):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    urllib.request.urlopen(base + path, timeout=10)
                error = caught.exception
                try:
                    self.assertIn(error.code, {401, 403})
                finally:
                    error.close()
        # 健康端点可作为无认证存活探针，不泄露配置。
        health = urllib.request.urlopen(base + "/api/health", timeout=10)
        self.assertEqual(health.status, 200)

    def test_i_dashboard_error_query_selects_events_without_status(self) -> None:
        self._require_ready()
        dashboard = json.loads(_read(DASHBOARD_FILE))
        exprs = [
            target["expr"]
            for panel in dashboard.get("panels", [])
            for target in panel.get("targets", [])
            if target.get("expr")
        ]
        error_expr = next(expr for expr in exprs if 'level="error"' in expr)
        resolved = error_expr.replace("${service:regex}", ".*").replace("${trace:regex}", "")
        events = [json.loads(line).get("event") for line in self._loki_lines(resolved, limit=500)]
        self.assertIn("celery_task_raised", events, "无 status 的 Celery 失败事件未被错误摘要选中")
        self.assertIn("http_completed", events, "HTTP>=400 事件未被错误摘要选中")


if __name__ == "__main__":
    unittest.main()
