"""后端测试动态 LPT 分组、pytest 收集插件与执行完整性核对工具。

仅依赖 Python 标准库（pytest 仅在插件钩子触发退出时按需导入）。
典型用法：
  1. 收集当前提交清单：
     MA_COLLECTION_OUT=/tmp/run/collection.json python -m pytest --collect-only -q -p tests.shard_plan tests
  2. 生成均衡分组清单：
     python -m tests.shard_plan --collection /tmp/run/collection.json --history <xml_dir> --groups 3 --out /tmp/run/shards
     python -m tests.shard_plan --collection /tmp/run/collection.json --weights tests/shard_weights.json --groups 3 --out /tmp/run/shards
  3. 核对执行完整性（全量多重集 + teardown 错误单列）：
     python -m tests.shard_plan --verify --collection /tmp/run/collection.json --junit 0.xml 1.xml 2.xml
"""

from __future__ import annotations

import argparse
import base64
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from statistics import median
import sys
import xml.etree.ElementTree as ET

COLLECTION_ENV_VAR = "MA_COLLECTION_OUT"
DEFAULT_FALLBACK_SECONDS_PER_ITEM = 1.0

_PDF_TRAILER_ID_RE = re.compile(r"/ID\[<[0-9A-Fa-f]+><[0-9A-Fa-f]+>\]")
_DYNAMIC_PDF_FUNC = "tests/test_import_file_api.py::test_invalid_pdf_creates_no_business_rows"
_DYNAMIC_JWT_FUNCS = frozenset(
    {
        "tests/test_security.py::test_decode_rejects_none_and_algorithm_downgrade",
        "tests/test_security_shared_bank.py::test_decode_rejects_none_and_algorithm_downgrade",
    }
)


@dataclass(frozen=True)
class ShardPlan:
    """分组计算结果（单一事实源，供 API 与 CLI 共享）。"""

    groups: list[list[str]]
    group_estimated_seconds: list[float]
    module_seconds: dict[str, float]
    estimated_modules: dict[str, float]
    median_seconds_per_item: float
    used_fallback_rate: bool


@dataclass
class JUnitTestCase:
    """单条实际 JUnit testcase 记录（合并同一 XML 内失败用例的 teardown 伴随 error）。"""

    module_path: str
    nodeid: str
    seconds: float
    has_failure: bool = False
    has_skipped: bool = False
    has_teardown_error: bool = False
    has_setup_error: bool = False
    has_other_error: bool = False


@dataclass(frozen=True)
class JUnitSummary:
    """一组 JUnit XML 文件的汇总统计。"""

    xml_files: tuple[str, ...]
    header_tests: int
    actual_testcases: int
    total_seconds: float
    module_seconds: dict[str, float]
    module_counts: dict[str, int]
    executed_nodeids: tuple[str, ...]
    passed: int
    failed: int
    skipped: int
    teardown_errors: int
    setup_errors: int
    other_errors: int
    teardown_error_nodeids: tuple[str, ...]


@dataclass(frozen=True)
class EventSummary:
    """events.jsonl 执行事件去重汇总。"""

    started_nodes: int
    passed_nodes: int
    failed_nodes: int
    skipped_nodes: int
    teardown_errors: int
    setup_errors: int
    duplicate_call_events: int
    unfinished_nodes: int
    teardown_error_nodeids: tuple[str, ...]
    nodeids: tuple[str, ...]


@dataclass(frozen=True)
class VerificationResult:
    """收集清单与 JUnit 实际执行多重集的完整性核对结果。"""

    ok: bool
    collected_count: int
    executed_count: int
    exact_matches: int
    dynamic_id_matches: tuple[dict[str, str], ...]
    missing: dict[str, int]
    extra: dict[str, int]
    duplicates: dict[str, int]
    teardown_errors: int
    teardown_error_nodeids: tuple[str, ...]
    outcomes: dict[str, int]


def _normalize_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def module_path_from_nodeid(nodeid: str) -> str:
    """从 pytest nodeid 提取模块路径。"""
    return _normalize_path(nodeid.split("::", 1)[0])


def build_collection_payload(nodeids: Sequence[str]) -> dict[str, object]:
    """按收集顺序构建 collection.json 结构。"""
    modules: dict[str, list[str]] = {}
    for raw_nodeid in nodeids:
        nodeid = str(raw_nodeid)
        mod = module_path_from_nodeid(nodeid)
        modules.setdefault(mod, []).append(nodeid)
    counts = {mod: len(items) for mod, items in modules.items()}
    return {
        "schema_version": 1,
        "total_modules": len(modules),
        "total_items": sum(counts.values()),
        "counts": counts,
        "modules": modules,
    }


def load_collection(path: Path) -> tuple[dict[str, list[str]], dict[str, int], list[str]]:
    """读取 collection.json（同时兼容扁平 nodeid 列表格式）。"""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        if not all(isinstance(item, str) for item in raw):
            raise ValueError(f"收集清单格式无效：{path}（列表中存在非字符串项）")
        payload = build_collection_payload(raw)
        modules_raw = payload["modules"]
    elif isinstance(raw, dict) and isinstance(raw.get("modules"), dict):
        modules_raw = raw["modules"]
    else:
        raise ValueError(f"收集清单格式无效：{path}（缺少 modules 映射）")

    modules: dict[str, list[str]] = {}
    counts: dict[str, int] = {}
    all_nodeids: list[str] = []
    for mod, items in modules_raw.items():
        if not isinstance(mod, str) or not isinstance(items, list) or not all(isinstance(x, str) for x in items):
            raise ValueError(f"收集清单模块项无效：{mod!r}")
        norm_mod = _normalize_path(mod)
        modules[norm_mod] = list(items)
        counts[norm_mod] = len(items)
        all_nodeids.extend(items)
    return modules, counts, all_nodeids


def pytest_collection_finish(session) -> None:
    """Pytest 收集完成钩子：仅在设置 MA_COLLECTION_OUT 时写入，遇收集错误拒绝写入并失败退出。"""
    target = os.getenv(COLLECTION_ENV_VAR, "").strip()
    if not target:
        return

    testsfailed = int(getattr(session, "testsfailed", 0) or 0)
    if testsfailed > 0:
        import pytest

        pytest.exit(
            f"拒绝写入收集清单：收集阶段存在 {testsfailed} 项错误（{COLLECTION_ENV_VAR}={target}）",
            returncode=2,
        )

    items = getattr(session, "items", ())
    nodeids = [item.nodeid for item in items]
    payload = build_collection_payload(nodeids)
    output_path = Path(target)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def build_shard_plan(
    counts: Mapping[str, int],
    seconds: Mapping[str, float],
    groups: int = 3,
) -> ShardPlan:
    """基于 LPT 贪心算法生成均衡模块分组，保留估算信息与原始收集顺序。"""
    if groups < 1:
        raise ValueError(f"分组数 groups 必须 >= 1，收到 {groups}")

    order_index: dict[str, int] = {}
    for idx, (mod, count) in enumerate(counts.items()):
        if count < 0:
            raise ValueError(f"模块 {mod!r} 用例数不能为负数：{count}")
        order_index[mod] = idx

    for mod, sec in seconds.items():
        if sec < 0:
            raise ValueError(f"模块 {mod!r} 历史耗时不能为负数：{sec}")

    per_item_rates = [
        float(seconds[mod]) / counts[mod]
        for mod in counts
        if mod in seconds and counts[mod] > 0
    ]
    if per_item_rates:
        median_rate = float(median(per_item_rates))
        used_fallback_rate = False
    else:
        median_rate = DEFAULT_FALLBACK_SECONDS_PER_ITEM
        used_fallback_rate = True

    effective_seconds: dict[str, float] = {}
    estimated_modules: dict[str, float] = {}
    for mod, count in counts.items():
        if mod in seconds:
            effective_seconds[mod] = float(seconds[mod])
        else:
            est = median_rate * count
            effective_seconds[mod] = est
            estimated_modules[mod] = est

    ordered_modules = sorted(counts.keys(), key=lambda mod: (-effective_seconds[mod], mod))
    buckets: list[list[str]] = [[] for _ in range(groups)]
    loads: list[float] = [0.0 for _ in range(groups)]

    for mod in ordered_modules:
        target_group = min(range(groups), key=lambda i: (loads[i], i))
        buckets[target_group].append(mod)
        loads[target_group] += effective_seconds[mod]

    ordered_buckets = [
        sorted(bucket, key=lambda mod: order_index[mod])
        for bucket in buckets
    ]

    return ShardPlan(
        groups=ordered_buckets,
        group_estimated_seconds=loads,
        module_seconds=effective_seconds,
        estimated_modules=estimated_modules,
        median_seconds_per_item=median_rate,
        used_fallback_rate=used_fallback_rate,
    )


def assign_modules(
    counts: dict[str, int],
    seconds: dict[str, float],
    groups: int = 3,
) -> list[list[str]]:
    """按历史耗时降序贪心分给当前最轻组，每组输出保持原收集顺序。"""
    return build_shard_plan(counts=counts, seconds=seconds, groups=groups).groups


def _is_teardown_error_element(element: ET.Element) -> bool:
    message = (element.attrib.get("message") or "").strip().lower()
    return message.startswith("failed on teardown")


def _is_setup_error_element(element: ET.Element) -> bool:
    message = (element.attrib.get("message") or "").strip().lower()
    return message.startswith("failed on setup")


def _resolve_testcase_target(
    classname: str,
    name: str,
    *,
    file_attr: str = "",
    known_modules: Collection[str] | None = None,
    root_dir: Path | None = None,
) -> tuple[str, str]:
    """将 JUnit testcase 的 classname/name 还原为 (module_path, pytest_nodeid)。"""
    if file_attr:
        mod_path = _normalize_path(file_attr)
        mod_dotted = (mod_path[:-3] if mod_path.endswith(".py") else mod_path).replace("/", ".")
        if classname == mod_dotted or not classname:
            cls_parts: list[str] = []
        elif classname.startswith(mod_dotted + "."):
            cls_parts = classname[len(mod_dotted) + 1:].split(".")
        else:
            cls_parts = []
        nodeid = "::".join([mod_path, *cls_parts, name])
        return mod_path, nodeid

    if not classname:
        return "", name

    parts = classname.split(".")
    mod_path: str | None = None
    cls_parts = []

    if known_modules:
        for i in range(len(parts), 0, -1):
            candidate = "/".join(parts[:i]) + ".py"
            if candidate in known_modules:
                mod_path = candidate
                cls_parts = parts[i:]
                break

    if mod_path is None and root_dir is not None:
        for i in range(len(parts), 0, -1):
            candidate = "/".join(parts[:i]) + ".py"
            if (root_dir / candidate).is_file():
                mod_path = candidate
                cls_parts = parts[i:]
                break

    if mod_path is None:
        split_at = len(parts)
        for idx, segment in enumerate(parts):
            if idx > 0 and segment and segment[0].isupper():
                split_at = idx
                break
        mod_path = "/".join(parts[:split_at]) + ".py"
        cls_parts = parts[split_at:]

    nodeid = "::".join([mod_path, *cls_parts, name])
    return mod_path, nodeid


def _discover_files(paths: Sequence[Path], pattern: str) -> list[Path]:
    discovered: list[Path] = []
    for path in paths:
        if not path.exists():
            raise FileNotFoundError(f"路径不存在：{path}")
        if path.is_dir():
            discovered.extend(sorted(path.rglob(pattern)))
        else:
            discovered.append(path)
    return discovered


def parse_junit_files(
    xml_paths: Sequence[Path],
    *,
    known_modules: Collection[str] | None = None,
    root_dir: Path | None = None,
) -> JUnitSummary:
    """解析一份或多份 JUnit XML，按实际 <testcase> 累加耗时并区分 teardown 错误。"""
    files = _discover_files(xml_paths, "*.xml")
    header_tests = 0
    records: list[JUnitTestCase] = []

    for xml_path in files:
        root = ET.parse(xml_path).getroot()
        suites = [root] if root.tag == "testsuite" else root.findall(".//testsuite")
        for suite in suites:
            raw_tests = suite.attrib.get("tests")
            if raw_tests is not None and raw_tests != "":
                header_tests += int(raw_tests)

        last_in_file: dict[str, JUnitTestCase] = {}
        for testcase in root.findall(".//testcase"):
            classname = testcase.attrib.get("classname", "")
            name = testcase.attrib.get("name", "")
            file_attr = testcase.attrib.get("file", "")
            seconds = float(testcase.attrib.get("time", "0") or 0.0)
            mod_path, nodeid = _resolve_testcase_target(
                classname,
                name,
                file_attr=file_attr,
                known_modules=known_modules,
                root_dir=root_dir,
            )

            failures = testcase.findall("failure")
            errors = testcase.findall("error")
            skips = testcase.findall("skipped")

            has_failure = bool(failures)
            has_skipped = bool(skips)
            has_teardown_error = any(_is_teardown_error_element(err) for err in errors)
            has_setup_error = any(_is_setup_error_element(err) for err in errors)
            has_other_error = any(
                not _is_teardown_error_element(err) and not _is_setup_error_element(err)
                for err in errors
            )

            # 同一 XML 内当用例 call 失败且 teardown 也出错时，pytest 会输出两条同 nodeid 的 testcase；
            # 合并 teardown 伴随条目，避免把单次执行的清理错误误报为重复执行。
            is_teardown_only = (
                has_teardown_error
                and not has_failure
                and not has_skipped
                and not has_setup_error
                and not has_other_error
            )
            prev = last_in_file.get(nodeid)
            if (
                is_teardown_only
                and prev is not None
                and (prev.has_failure or prev.has_skipped or prev.has_setup_error)
                and not prev.has_teardown_error
            ):
                prev.seconds += seconds
                prev.has_teardown_error = True
                continue

            record = JUnitTestCase(
                module_path=mod_path,
                nodeid=nodeid,
                seconds=seconds,
                has_failure=has_failure,
                has_skipped=has_skipped,
                has_teardown_error=has_teardown_error,
                has_setup_error=has_setup_error,
                has_other_error=has_other_error,
            )
            records.append(record)
            last_in_file[nodeid] = record

    module_seconds: dict[str, float] = defaultdict(float)
    module_counts: dict[str, int] = defaultdict(int)
    executed_nodeids: list[str] = []
    passed = 0
    failed = 0
    skipped = 0
    teardown_errors = 0
    setup_errors = 0
    other_errors = 0
    teardown_error_nodeids: list[str] = []

    for rec in records:
        module_seconds[rec.module_path] += rec.seconds
        module_counts[rec.module_path] += 1
        executed_nodeids.append(rec.nodeid)

        if rec.has_teardown_error:
            teardown_errors += 1
            teardown_error_nodeids.append(rec.nodeid)
        if rec.has_setup_error:
            setup_errors += 1
        if rec.has_other_error:
            other_errors += 1

        has_any_error = rec.has_teardown_error or rec.has_setup_error or rec.has_other_error
        if rec.has_failure:
            failed += 1
        elif rec.has_skipped and not has_any_error:
            skipped += 1
        elif not has_any_error:
            passed += 1

    return JUnitSummary(
        xml_files=tuple(str(p) for p in files),
        header_tests=header_tests,
        actual_testcases=len(records),
        total_seconds=sum(module_seconds.values(), 0.0),
        module_seconds=dict(module_seconds),
        module_counts=dict(module_counts),
        executed_nodeids=tuple(executed_nodeids),
        passed=passed,
        failed=failed,
        skipped=skipped,
        teardown_errors=teardown_errors,
        setup_errors=setup_errors,
        other_errors=other_errors,
        teardown_error_nodeids=tuple(teardown_error_nodeids),
    )


def summarize_events(events: Iterable[Sequence[str] | Mapping[str, str]]) -> EventSummary:
    """汇总执行事件流，对重复 call 去重，并确保 teardown 错误不被计为通过。"""
    per_node: dict[str, dict[str, list[str]]] = {}
    for event in events:
        if isinstance(event, Mapping):
            nodeid = str(event["nodeid"])
            stage = str(event.get("stage", event.get("when", "")))
            outcome = str(event.get("outcome", ""))
        else:
            if len(event) != 3:
                raise ValueError(f"事件记录必须包含 (nodeid, stage, outcome) 三元组：{event!r}")
            nodeid, stage, outcome = str(event[0]), str(event[1]), str(event[2])
        stages = per_node.setdefault(nodeid, defaultdict(list))
        stages[stage].append(outcome)

    passed_nodes = 0
    failed_nodes = 0
    skipped_nodes = 0
    teardown_errors = 0
    setup_errors = 0
    duplicate_call_events = 0
    unfinished_nodes = 0
    teardown_error_nodeids: list[str] = []

    for nodeid, stages in per_node.items():
        calls = stages["call"]
        if len(calls) > 1:
            duplicate_call_events += len(calls) - 1

        has_teardown_error = any(o in {"failed", "error"} for o in stages["teardown"])
        has_setup_error = any(o in {"failed", "error"} for o in stages["setup"])
        has_call_fail = any(o in {"failed", "error"} for o in calls)
        has_skip = any(o == "skipped" for o in stages["setup"]) or any(o == "skipped" for o in calls)
        has_call_pass = bool(calls) and all(o in {"passed", "xpassed"} for o in calls)
        has_terminal = bool(calls or has_setup_error or has_teardown_error or has_skip)

        if has_teardown_error:
            teardown_errors += 1
            teardown_error_nodeids.append(nodeid)
        if has_setup_error:
            setup_errors += 1

        if has_call_fail:
            failed_nodes += 1
        elif has_skip and not has_teardown_error and not has_setup_error:
            skipped_nodes += 1
        elif has_call_pass and not has_teardown_error and not has_setup_error:
            passed_nodes += 1
        elif not has_terminal:
            unfinished_nodes += 1

    return EventSummary(
        started_nodes=len(per_node),
        passed_nodes=passed_nodes,
        failed_nodes=failed_nodes,
        skipped_nodes=skipped_nodes,
        teardown_errors=teardown_errors,
        setup_errors=setup_errors,
        duplicate_call_events=duplicate_call_events,
        unfinished_nodes=unfinished_nodes,
        teardown_error_nodeids=tuple(teardown_error_nodeids),
        nodeids=tuple(per_node.keys()),
    )


def parse_events_files(event_paths: Sequence[Path]) -> EventSummary:
    """读取并汇总一份或多份 events.jsonl 文件。"""
    files = _discover_files(event_paths, "events.jsonl")
    events: list[Sequence[str] | Mapping[str, str]] = []
    for path in files:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                events.append(json.loads(stripped))
            except json.JSONDecodeError as exc:
                raise ValueError(f"无法解析事件文件 {path}:{lineno}") from exc
    return summarize_events(events)


def _b64url_json_dict(segment: str) -> dict[str, object] | None:
    padding = "=" * (-len(segment) % 4)
    try:
        decoded = base64.urlsafe_b64decode(segment + padding)
        parsed = json.loads(decoded.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _canonicalize_verified_dynamic_nodeid(nodeid: str) -> str | None:
    """仅对已核实含运行期动态参数的 2 个测试函数生成稳定内容指纹，其余一律返回 None。"""
    base_name, sep, rest = nodeid.partition("[")
    if not sep or not rest.endswith("]"):
        return None
    param = rest[:-1]

    if base_name == _DYNAMIC_PDF_FUNC:
        if not _PDF_TRAILER_ID_RE.search(param):
            return None
        normalized_param = _PDF_TRAILER_ID_RE.sub("/ID[<DYNAMIC_PDF_ID>]", param)
        return f"{base_name}[{normalized_param}]"

    if base_name in _DYNAMIC_JWT_FUNCS:
        parts = param.split(".")
        if len(parts) != 3:
            return None
        header = _b64url_json_dict(parts[0])
        payload = _b64url_json_dict(parts[1])
        if header is None or payload is None:
            return None
        if "alg" not in header or not isinstance(payload.get("exp"), (int, float)):
            return None
        canonical_payload = dict(payload)
        canonical_payload["exp"] = "<DYNAMIC_EXP>"
        canonical_repr = json.dumps(
            {"header": header, "payload": canonical_payload, "has_sig": bool(parts[2])},
            sort_keys=True,
            separators=(",", ":"),
        )
        return f"{base_name}[jwt:{canonical_repr}]"

    return None


def verify_execution(
    collected_nodeids: Sequence[str],
    executed_nodeids: Sequence[str],
    *,
    junit_summary: JUnitSummary | None = None,
) -> VerificationResult:
    """核对 Counter(executed) == Counter(collected)，显式列出缺失/多余/重复项与 teardown 错误。"""
    collected_counter = Counter(collected_nodeids)
    executed_counter = Counter(executed_nodeids)

    exact_overlap = collected_counter & executed_counter
    exact_matches = sum(exact_overlap.values())

    rem_collected = collected_counter - exact_overlap
    rem_executed = executed_counter - exact_overlap

    dynamic_id_matches: list[dict[str, str]] = []
    if rem_collected and rem_executed:
        collected_by_key: dict[str, list[str]] = defaultdict(list)
        for nid, count in rem_collected.items():
            key = _canonicalize_verified_dynamic_nodeid(nid)
            if key is not None:
                collected_by_key[key].extend([nid] * count)

        executed_by_key: dict[str, list[str]] = defaultdict(list)
        for nid, count in rem_executed.items():
            key = _canonicalize_verified_dynamic_nodeid(nid)
            if key is not None:
                executed_by_key[key].extend([nid] * count)

        for key in sorted(set(collected_by_key) & set(executed_by_key)):
            c_list = collected_by_key[key]
            e_list = executed_by_key[key]
            pair_count = min(len(c_list), len(e_list))
            for idx in range(pair_count):
                c_nid = c_list[idx]
                e_nid = e_list[idx]
                rem_collected[c_nid] -= 1
                if rem_collected[c_nid] <= 0:
                    del rem_collected[c_nid]
                rem_executed[e_nid] -= 1
                if rem_executed[e_nid] <= 0:
                    del rem_executed[e_nid]
                dynamic_id_matches.append(
                    {"collected": c_nid, "executed": e_nid, "canonical_key": key}
                )

    missing = dict(sorted(rem_collected.items()))
    extra = dict(sorted(rem_executed.items()))

    canonical_collected_counts = Counter(
        key
        for nid in collected_nodeids
        if (key := _canonicalize_verified_dynamic_nodeid(nid)) is not None
    )
    canonical_executed_counts = Counter(
        key
        for nid in executed_nodeids
        if (key := _canonicalize_verified_dynamic_nodeid(nid)) is not None
    )
    duplicates: dict[str, int] = {}
    for nid, count in sorted(executed_counter.items()):
        if count > 1 and count > collected_counter.get(nid, 0):
            duplicates[nid] = count
    for nid in extra:
        key = _canonicalize_verified_dynamic_nodeid(nid)
        if (
            key is not None
            and canonical_executed_counts[key] > 1
            and canonical_executed_counts[key] > canonical_collected_counts.get(key, 0)
        ):
            duplicates[nid] = canonical_executed_counts[key]

    if junit_summary is not None:
        teardown_errors = junit_summary.teardown_errors
        teardown_error_nodeids = junit_summary.teardown_error_nodeids
        outcomes = {
            "passed": junit_summary.passed,
            "failed": junit_summary.failed,
            "skipped": junit_summary.skipped,
            "teardown_errors": junit_summary.teardown_errors,
            "setup_errors": junit_summary.setup_errors,
            "other_errors": junit_summary.other_errors,
        }
    else:
        teardown_errors = 0
        teardown_error_nodeids = ()
        outcomes = {}

    ok = not missing and not extra and not duplicates
    return VerificationResult(
        ok=ok,
        collected_count=len(collected_nodeids),
        executed_count=len(executed_nodeids),
        exact_matches=exact_matches,
        dynamic_id_matches=tuple(dynamic_id_matches),
        missing=missing,
        extra=extra,
        duplicates=duplicates,
        teardown_errors=teardown_errors,
        teardown_error_nodeids=teardown_error_nodeids,
        outcomes=outcomes,
    )


def _load_weight_map(path: Path) -> dict[str, float]:
    """读取 JSON 格式的模块基准耗时权重映射（module_path -> seconds）。"""
    if not path.is_file():
        raise FileNotFoundError(f"权重文件不存在：{path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"权重文件格式无效（期望 JSON 对象）：{path}")
    weights: dict[str, float] = {}
    for mod, sec in raw.items():
        if not isinstance(mod, str) or not isinstance(sec, (int, float)) or isinstance(sec, bool):
            raise ValueError(f"权重条目类型无效：{mod!r} -> {sec!r}")
        if sec < 0:
            raise ValueError(f"模块 {mod!r} 权重耗时不能为负数：{sec}")
        weights[_normalize_path(mod)] = float(sec)
    return weights


def write_shard_files(
    *,
    collection_path: Path,
    out_dir: Path,
    groups: int = 3,
    history_path: Path | None = None,
    weights_path: Path | None = None,
) -> dict[str, object]:
    """生成 <out_dir>/0.txt..{groups-1}.txt 与 plan_summary.json。"""
    modules, counts, _ = load_collection(collection_path)
    known_modules = set(counts)
    root_dir = Path.cwd()

    history_info: dict[str, object] | None = None
    history_seconds: dict[str, float] = {}
    if history_path is not None:
        if not history_path.exists():
            raise FileNotFoundError(f"历史目录或文件不存在：{history_path}")
        junit_summary = parse_junit_files(
            [history_path],
            known_modules=known_modules,
            root_dir=root_dir,
        )
        history_seconds = junit_summary.module_seconds

        event_files = _discover_files([history_path], "events.jsonl") if history_path.is_dir() else []
        events_payload: dict[str, object] | None = None
        events_match_xml_count: bool | None = None
        if event_files:
            ev = parse_events_files(event_files)
            events_payload = {
                "started_nodes": ev.started_nodes,
                "passed_nodes": ev.passed_nodes,
                "failed_nodes": ev.failed_nodes,
                "skipped_nodes": ev.skipped_nodes,
                "teardown_errors": ev.teardown_errors,
                "setup_errors": ev.setup_errors,
                "duplicate_call_events": ev.duplicate_call_events,
                "unfinished_nodes": ev.unfinished_nodes,
                "teardown_error_nodeids": list(ev.teardown_error_nodeids),
            }
            events_match_xml_count = ev.started_nodes == junit_summary.actual_testcases

        history_info = {
            "source": str(history_path),
            "xml_files": list(junit_summary.xml_files),
            "xml_header_tests": junit_summary.header_tests,
            "xml_actual_testcases": junit_summary.actual_testcases,
            "xml_total_seconds": round(junit_summary.total_seconds, 6),
            "xml_outcomes": {
                "passed": junit_summary.passed,
                "failed": junit_summary.failed,
                "skipped": junit_summary.skipped,
                "teardown_errors": junit_summary.teardown_errors,
                "setup_errors": junit_summary.setup_errors,
                "other_errors": junit_summary.other_errors,
            },
            "xml_teardown_error_nodeids": list(junit_summary.teardown_error_nodeids),
            "event_files": [str(p) for p in event_files],
            "events": events_payload,
            "events_match_xml_count": events_match_xml_count,
        }
    elif weights_path is not None:
        history_seconds = _load_weight_map(weights_path)
        history_info = {
            "source": str(weights_path),
            "weights_module_count": len(history_seconds),
        }

    plan = build_shard_plan(counts=counts, seconds=history_seconds, groups=groups)

    flat_assigned = [mod for bucket in plan.groups for mod in bucket]
    disjoint = len(flat_assigned) == len(set(flat_assigned))
    union_matches = set(flat_assigned) == set(counts)
    if not disjoint or not union_matches:
        raise RuntimeError(
            f"分组不变量校验失败：disjoint={disjoint}, union_matches={union_matches}"
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    group_summaries: list[dict[str, object]] = []
    for index, (bucket, est_sec) in enumerate(zip(plan.groups, plan.group_estimated_seconds, strict=True)):
        shard_file = out_dir / f"{index}.txt"
        content = ("\n".join(bucket) + "\n") if bucket else ""
        shard_file.write_text(content, encoding="utf-8")
        group_summaries.append(
            {
                "index": index,
                "file": shard_file.name,
                "module_count": len(bucket),
                "item_count": sum(counts[mod] for mod in bucket),
                "estimated_seconds": round(est_sec, 6),
                "estimated_module_count": sum(1 for mod in bucket if mod in plan.estimated_modules),
            }
        )

    summary: dict[str, object] = {
        "schema_version": 1,
        "groups_count": groups,
        "total_modules": len(modules),
        "total_items": sum(counts.values()),
        "total_estimated_seconds": round(sum(plan.group_estimated_seconds, 0.0), 6),
        "median_seconds_per_item": round(plan.median_seconds_per_item, 6),
        "used_fallback_rate": plan.used_fallback_rate,
        "disjoint": disjoint,
        "union_matches_collection": union_matches,
        "estimated_modules": {
            mod: {
                "items": counts[mod],
                "estimated_seconds": round(est_sec, 6),
            }
            for mod, est_sec in plan.estimated_modules.items()
        },
        "groups": group_summaries,
        "history": history_info,
    }
    (out_dir / "plan_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tests.shard_plan",
        description="按历史 JUnit 耗时或基准权重生成动态 LPT 测试分组，或核对执行完整性。",
    )
    parser.add_argument("--verify", action="store_true", help="切换到执行完整性核对模式")
    parser.add_argument("--collection", type=Path, required=True, help="收集清单 collection.json 路径")
    parser.add_argument("--history", type=Path, default=None, help="历史 JUnit XML（及可选 events.jsonl）所在目录或文件")
    parser.add_argument("--weights", type=Path, default=None, help="模块基准耗时权重 JSON 文件（无 --history 时生效）")
    parser.add_argument("--groups", type=int, default=3, help="分组数量（默认 3）")
    parser.add_argument("--out", type=Path, default=None, help="分组输出目录（生成模式必填；核对模式可选保存 JSON 报告）")
    parser.add_argument(
        "--junit",
        type=Path,
        nargs="+",
        action="extend",
        default=None,
        help="核对模式输入的 JUnit XML 文件或目录（可传入多个）",
    )
    parser.add_argument(
        "--events",
        type=Path,
        nargs="+",
        action="extend",
        default=None,
        help="核对模式可选输入的 events.jsonl 文件或目录",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    if args.verify:
        if not args.junit:
            parser.error("--verify 模式必须提供 --junit <xml1> [<xml2> ...]")
        _, counts, collected_nodeids = load_collection(args.collection)
        junit_summary = parse_junit_files(
            args.junit,
            known_modules=set(counts),
            root_dir=Path.cwd(),
        )
        result = verify_execution(
            collected_nodeids,
            junit_summary.executed_nodeids,
            junit_summary=junit_summary,
        )
        report: dict[str, object] = {
            "ok": result.ok,
            "collected_count": result.collected_count,
            "executed_count": result.executed_count,
            "exact_matches": result.exact_matches,
            "dynamic_id_matches": list(result.dynamic_id_matches),
            "missing": result.missing,
            "extra": result.extra,
            "duplicates": result.duplicates,
            "xml_header_tests": junit_summary.header_tests,
            "xml_actual_testcases": junit_summary.actual_testcases,
            "xml_total_seconds": round(junit_summary.total_seconds, 6),
            "teardown_errors": result.teardown_errors,
            "teardown_error_nodeids": list(result.teardown_error_nodeids),
            "outcomes": result.outcomes,
        }
        if args.events:
            ev = parse_events_files(args.events)
            report["events"] = {
                "started_nodes": ev.started_nodes,
                "passed_nodes": ev.passed_nodes,
                "failed_nodes": ev.failed_nodes,
                "skipped_nodes": ev.skipped_nodes,
                "teardown_errors": ev.teardown_errors,
                "setup_errors": ev.setup_errors,
                "duplicate_call_events": ev.duplicate_call_events,
                "unfinished_nodes": ev.unfinished_nodes,
                "teardown_error_nodeids": list(ev.teardown_error_nodeids),
            }

        rendered = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(rendered, encoding="utf-8")
        sys.stdout.write(rendered)
        return 0 if result.ok else 1

    if args.out is None:
        parser.error("生成分组模式必须提供 --out <shards_dir>")
    summary = write_shard_files(
        collection_path=args.collection,
        out_dir=args.out,
        groups=args.groups,
        history_path=args.history,
        weights_path=args.weights,
    )
    sys.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
