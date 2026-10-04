"""高中数学目录与难度规则种子的加载与校验。

种子以 JSON 文件形式随代码发布，模型的正式目录与评分规则只能来自这里，不能由模型
自行扩充。本模块只做纯函数式的读取与结构校验，不接触数据库：发布到数据库由
`publish_catalog_seed` / `publish_rubric_seed` 在显式命令下完成。

来源字段按「拟采用、未联网核验」登记，不能在报告或界面里写成已完成校对。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from app.utils.errors import BusinessError, ErrorCode

SEED_DIR = Path(__file__).resolve().parents[2] / "data" / "metadata"
CATALOG_SEED_PATH = SEED_DIR / "high_school_math_v1.json"
RUBRIC_SEED_PATH = SEED_DIR / "high_school_rubric_v1.json"

CATEGORY_KNOWLEDGE = "knowledge"
CATEGORY_METHOD = "method"
CATEGORY_PITFALL = "pitfall"
ALLOWED_CATEGORIES = (CATEGORY_KNOWLEDGE, CATEGORY_METHOD, CATEGORY_PITFALL)

# 题目请求可选的课程范围。工具性前置知识只能作为目录节点的标记，不能被题目选中。
TAXONOMY_COURSE_SCOPES = ("hs_required", "hs_required_plus_selective")
TOOL_PREREQUISITE_SCOPE = "tool_prerequisite"
ALLOWED_ENTRY_SCOPES = (*TAXONOMY_COURSE_SCOPES, TOOL_PREREQUISITE_SCOPE)

# 首版必须覆盖的 14 个高中主题域；清单用于核对覆盖，不当作粒度充分的证明。
REQUIRED_THEME_IDS = (
    "hs.set_logic",
    "hs.function",
    "hs.exp_log",
    "hs.trig",
    "hs.vector",
    "hs.complex",
    "hs.sequence",
    "hs.inequality",
    "hs.solid",
    "hs.line_circle",
    "hs.conic",
    "hs.derivative",
    "hs.counting",
    "hs.prob_stat",
)

# 需要额外保证叶级粒度的主题域：不能只保留一个过宽的大类节点。
_DEEP_THEME_IDS = ("hs.derivative", "hs.conic")

LEVEL_ORDER = ("L0", "L1", "L2", "L3", "L4")
REQUIRED_DIMENSION_MAX_SCORES = {
    "knowledge_span": 15,
    "reasoning_depth": 20,
    "method_entry": 15,
    "condition_transform": 15,
    "computation_load": 10,
    "case_analysis": 10,
    "representation_switch": 10,
    "pitfall_density": 5,
}
RUBRIC_TOTAL_SCORE = sum(REQUIRED_DIMENSION_MAX_SCORES.values())

_STABLE_ID = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+\Z")
_VERSION_KEY = re.compile(r"[a-z][a-z0-9_]{1,63}\Z")
_CALIBRATION_STATUSES = ("uncalibrated", "calibrated")
_MIN_THEME_DESCENDANTS = 4
_MIN_DEEP_DESCENDANTS = 8


def catalog_error(message: str, **details: object) -> BusinessError:
    """目录种子或版本校验失败。"""

    return BusinessError(ErrorCode.METADATA_CATALOG_INVALID, message, details or None)


@dataclass(frozen=True)
class CatalogEntry:
    stable_id: str
    name: str
    category: str
    parent_stable_id: str | None
    course_scope: str
    aliases: tuple[str, ...]
    source_refs: tuple[str, ...]
    description: str
    sort_order: int


@dataclass(frozen=True)
class CatalogSeed:
    version_key: str
    subject: str
    title: str
    course_scopes: tuple[str, ...]
    source_manifest: dict
    entries: tuple[CatalogEntry, ...]
    content_hash: str

    def entry_ids(self) -> set[str]:
        return {entry.stable_id for entry in self.entries}

    def by_id(self) -> dict[str, CatalogEntry]:
        return {entry.stable_id: entry for entry in self.entries}


@dataclass(frozen=True)
class RubricLevel:
    value: str
    label: str
    description: str
    anchors: tuple[str, ...]
    boundaries: str
    score: Decimal


@dataclass(frozen=True)
class RubricDimension:
    key: str
    name: str
    max_score: Decimal
    sort_order: int
    focus: str
    levels: tuple[RubricLevel, ...]


@dataclass(frozen=True)
class RubricSeed:
    version_key: str
    subject: str
    name: str
    description: str
    total_score: int
    calibration_status: str
    grade_mapping_status: str
    level_ratio: dict[str, int]
    level_order: tuple[str, ...]
    source_manifest: dict
    dimensions: tuple[RubricDimension, ...]
    content_hash: str

    def dimension(self, key: str) -> RubricDimension | None:
        for dimension in self.dimensions:
            if dimension.key == key:
                return dimension
        return None


def _canonical_hash(payload: object) -> str:
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _load_json(path: Path) -> dict:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise catalog_error("目录种子文件不可读", path=str(path)) from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise catalog_error("目录种子不是合法 JSON", path=str(path)) from exc
    if not isinstance(payload, dict):
        raise catalog_error("目录种子顶层必须是对象", path=str(path))
    return payload


def _require_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise catalog_error(f"{field} 必须是非空字符串", field=field)
    return value.strip()


def _require_text_list(
    value: object, field: str, *, allow_empty: bool = False
) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise catalog_error(f"{field} 必须是数组", field=field)
    items: list[str] = []
    for item in value:
        items.append(_require_text(item, field))
    if not items and not allow_empty:
        raise catalog_error(f"{field} 不能为空", field=field)
    if len(set(items)) != len(items):
        raise catalog_error(f"{field} 存在重复项", field=field)
    return tuple(items)


def _require_version_key(value: object, field: str) -> str:
    text = _require_text(value, field)
    if _VERSION_KEY.fullmatch(text) is None:
        raise catalog_error(f"{field} 不是合法的版本标识", field=field, value=text)
    return text


def _validate_source_manifest(value: object, field: str) -> dict:
    if not isinstance(value, dict):
        raise catalog_error(f"{field} 必须是对象", field=field)
    entries = value.get("entries")
    if not isinstance(entries, list) or not entries:
        raise catalog_error(f"{field}.entries 至少需要一条来源", field=field)
    for entry in entries:
        if not isinstance(entry, dict):
            raise catalog_error(f"{field}.entries 条目必须是对象", field=field)
        for key in ("title", "publisher", "edition", "retrieved_on", "retrieval_method"):
            _require_text(entry.get(key), f"{field}.entries.{key}")
    return value


def validate_catalog_payload(payload: object) -> None:
    """校验目录种子：ID 去重、父子无环、类别合法、来源完整与范围覆盖。"""

    if not isinstance(payload, dict):
        raise catalog_error("目录种子顶层必须是对象")
    _require_version_key(payload.get("version_key"), "version_key")
    _require_text(payload.get("subject"), "subject")
    _require_text(payload.get("title"), "title")
    scopes = set(_require_text_list(payload.get("course_scopes"), "course_scopes"))
    if scopes != set(TAXONOMY_COURSE_SCOPES):
        raise catalog_error(
            "course_scopes 必须恰好是首版课程范围",
            field="course_scopes",
            expected=list(TAXONOMY_COURSE_SCOPES),
        )
    _validate_source_manifest(payload.get("source_manifest"), "source_manifest")

    coverage = payload.get("coverage_roots")
    if not isinstance(coverage, list):
        raise catalog_error("coverage_roots 必须是数组", field="coverage_roots")
    coverage_ids: list[str] = []
    for item in coverage:
        if not isinstance(item, dict):
            raise catalog_error("coverage_roots 条目必须是对象", field="coverage_roots")
        coverage_ids.append(_require_text(item.get("stable_id"), "coverage_roots.stable_id"))
        _require_text(item.get("name"), "coverage_roots.name")
    missing_themes = [theme for theme in REQUIRED_THEME_IDS if theme not in coverage_ids]
    if missing_themes:
        raise catalog_error(
            "首版范围覆盖清单缺少主题域",
            field="coverage_roots",
            missing=missing_themes,
        )

    entries = payload.get("entries")
    if not isinstance(entries, list) or not entries:
        raise catalog_error("entries 至少需要一条目录项", field="entries")

    seen: dict[str, dict] = {}
    order: list[str] = []
    for raw in entries:
        if not isinstance(raw, dict):
            raise catalog_error("目录项必须是对象", field="entries")
        stable_id = _require_text(raw.get("stable_id"), "entries.stable_id")
        if _STABLE_ID.fullmatch(stable_id) is None:
            raise catalog_error("stable_id 不是合法业务 ID", value=stable_id)
        if stable_id in seen:
            raise catalog_error("stable_id 重复", value=stable_id)
        category = _require_text(raw.get("category"), "entries.category")
        if category not in ALLOWED_CATEGORIES:
            raise catalog_error(
                "category 不合法", value=category, allowed=list(ALLOWED_CATEGORIES)
            )
        course_scope = _require_text(raw.get("course_scope"), "entries.course_scope")
        if course_scope not in ALLOWED_ENTRY_SCOPES:
            raise catalog_error(
                "course_scope 不合法", value=course_scope, allowed=list(ALLOWED_ENTRY_SCOPES)
            )
        _require_text(raw.get("name"), "entries.name")
        _require_text(raw.get("description"), "entries.description")
        _require_text_list(raw.get("aliases"), "entries.aliases", allow_empty=True)
        _require_text_list(raw.get("source_refs"), "entries.source_refs")
        parent = raw.get("parent")
        if parent is not None:
            parent = _require_text(parent, "entries.parent")
        seen[stable_id] = {"category": category, "parent": parent, "scope": course_scope}
        order.append(stable_id)

    # 先校验主题域根节点，缺根时给出明确的主题错误，而不是被子节点的父引用错误掩盖。
    for theme in REQUIRED_THEME_IDS:
        if theme not in seen:
            raise catalog_error("首版主题域缺少根节点", theme=theme)
        if seen[theme]["category"] != CATEGORY_KNOWLEDGE:
            raise catalog_error("主题域根节点类别必须是 knowledge", theme=theme)

    for stable_id, item in seen.items():
        parent = item["parent"]
        if parent is None:
            continue
        if parent not in seen:
            raise catalog_error("父节点不存在", stable_id=stable_id, parent=parent)
        if parent == stable_id:
            raise catalog_error("目录项不能以自身为父节点", stable_id=stable_id)
        if seen[parent]["category"] != item["category"]:
            raise catalog_error(
                "父节点与子节点类别不一致", stable_id=stable_id, parent=parent
            )

    # 用迭代式遍历检测环，避免深目录触发递归深度限制。
    for stable_id in order:
        visited: set[str] = set()
        cursor: str | None = stable_id
        while cursor is not None:
            if cursor in visited:
                raise catalog_error("目录存在循环父子引用", stable_id=stable_id)
            visited.add(cursor)
            cursor = seen[cursor]["parent"]

    children: dict[str, list[str]] = {}
    for stable_id, item in seen.items():
        if item["parent"] is not None:
            children.setdefault(item["parent"], []).append(stable_id)

    def descendants(root: str) -> list[str]:
        found: list[str] = []
        stack = list(children.get(root, []))
        while stack:
            current = stack.pop()
            found.append(current)
            stack.extend(children.get(current, []))
        return found

    for theme in REQUIRED_THEME_IDS:
        leaves = descendants(theme)
        if len(leaves) < _MIN_THEME_DESCENDANTS:
            raise catalog_error(
                "主题域叶级目录不足，不能只保留过宽的大类节点",
                theme=theme,
                descendants=len(leaves),
            )
    for theme in _DEEP_THEME_IDS:
        if len(descendants(theme)) < _MIN_DEEP_DESCENDANTS:
            raise catalog_error(
                "重点主题域需要更细的叶级目录",
                theme=theme,
                descendants=len(descendants(theme)),
            )

    if not any(item["category"] == CATEGORY_METHOD for item in seen.values()):
        raise catalog_error("目录缺少 method 类别")
    if not any(item["category"] == CATEGORY_PITFALL for item in seen.values()):
        raise catalog_error("目录缺少 pitfall 类别")


def validate_rubric_payload(payload: object) -> None:
    """校验难度规则种子：八维、L0～L4 全量细则、满分合计与来源。"""

    if not isinstance(payload, dict):
        raise catalog_error("规则种子顶层必须是对象")
    _require_version_key(payload.get("version_key"), "version_key")
    _require_text(payload.get("subject"), "subject")
    _require_text(payload.get("name"), "name")
    _require_text(payload.get("description"), "description")
    _validate_source_manifest(payload.get("source_manifest"), "source_manifest")
    calibration_status = _require_text(
        payload.get("calibration_status"), "calibration_status"
    )
    if calibration_status not in _CALIBRATION_STATUSES:
        raise catalog_error(
            "calibration_status 不合法",
            value=calibration_status,
            allowed=list(_CALIBRATION_STATUSES),
        )
    grade_mapping = payload.get("grade_mapping")
    if not isinstance(grade_mapping, list):
        raise catalog_error("grade_mapping 必须是数组", field="grade_mapping")
    total_score = payload.get("total_score")
    if isinstance(total_score, bool) or not isinstance(total_score, int):
        raise catalog_error("total_score 必须是整数", field="total_score")
    if total_score != RUBRIC_TOTAL_SCORE:
        raise catalog_error(
            "total_score 与八维满分合计不一致",
            expected=RUBRIC_TOTAL_SCORE,
            value=total_score,
        )

    level_order = _require_text_list(payload.get("level_order"), "level_order")
    if tuple(level_order) != LEVEL_ORDER:
        raise catalog_error(
            "level_order 必须是 L0～L4", field="level_order", expected=list(LEVEL_ORDER)
        )
    ratio = payload.get("level_ratio")
    if not isinstance(ratio, dict) or set(ratio) != set(LEVEL_ORDER):
        raise catalog_error("level_ratio 必须覆盖 L0～L4", field="level_ratio")
    for level, value in ratio.items():
        if isinstance(value, bool) or not isinstance(value, int):
            raise catalog_error("level_ratio 取值必须是整数", level=level)
    if [ratio[level] for level in LEVEL_ORDER] != [0, 1, 2, 3, 4]:
        raise catalog_error("level_ratio 必须依次为 0,1,2,3,4", field="level_ratio")

    dimensions = payload.get("dimensions")
    if not isinstance(dimensions, list):
        raise catalog_error("dimensions 必须是数组", field="dimensions")
    seen_keys: list[str] = []
    total = 0
    for dimension in dimensions:
        if not isinstance(dimension, dict):
            raise catalog_error("dimension 必须是对象", field="dimensions")
        key = _require_text(dimension.get("key"), "dimensions.key")
        if key in seen_keys:
            raise catalog_error("维度 key 重复", key=key)
        seen_keys.append(key)
        _require_text(dimension.get("name"), "dimensions.name")
        _require_text(dimension.get("focus"), "dimensions.focus")
        max_score = dimension.get("max_score")
        if isinstance(max_score, bool) or not isinstance(max_score, int) or max_score <= 0:
            raise catalog_error("max_score 必须是正整数", key=key)
        total += max_score
        levels = dimension.get("levels")
        if not isinstance(levels, list):
            raise catalog_error("levels 必须是数组", key=key)
        values = [
            _require_text(item.get("value"), "dimensions.levels.value")
            for item in levels
            if isinstance(item, dict)
        ]
        if len(values) != len(levels):
            raise catalog_error("level 必须是对象", key=key)
        if tuple(values) != LEVEL_ORDER:
            raise catalog_error(
                "维度必须完整给出 L0～L4", key=key, values=values
            )
        for item in levels:
            _require_text(item.get("label"), "dimensions.levels.label")
            _require_text(item.get("description"), "dimensions.levels.description")
            _require_text(item.get("boundaries"), "dimensions.levels.boundaries")
            _require_text_list(item.get("anchors"), "dimensions.levels.anchors")

    expected_keys = set(REQUIRED_DIMENSION_MAX_SCORES)
    if set(seen_keys) != expected_keys:
        raise catalog_error(
            "维度集合与首版八维规则不一致",
            missing=sorted(expected_keys - set(seen_keys)),
            unexpected=sorted(set(seen_keys) - expected_keys),
        )
    for dimension in dimensions:
        expected = REQUIRED_DIMENSION_MAX_SCORES[dimension["key"]]
        if dimension["max_score"] != expected:
            raise catalog_error(
                "维度满分与首版规则不一致",
                key=dimension["key"],
                expected=expected,
                value=dimension["max_score"],
            )
    if total != RUBRIC_TOTAL_SCORE:
        raise catalog_error("八维满分合计错误", expected=RUBRIC_TOTAL_SCORE, value=total)
    if calibration_status == "uncalibrated" and grade_mapping:
        raise catalog_error("未校准规则不能发布正式分级映射", field="grade_mapping")


def load_catalog_payload(path: Path | None = None) -> dict:
    return _load_json(path or CATALOG_SEED_PATH)


def load_rubric_payload(path: Path | None = None) -> dict:
    return _load_json(path or RUBRIC_SEED_PATH)


def build_catalog_seed(payload: dict) -> CatalogSeed:
    validate_catalog_payload(payload)
    entries = tuple(
        CatalogEntry(
            stable_id=raw["stable_id"],
            name=raw["name"].strip(),
            category=raw["category"],
            parent_stable_id=raw.get("parent"),
            course_scope=raw["course_scope"],
            aliases=tuple(raw.get("aliases") or ()),
            source_refs=tuple(raw["source_refs"]),
            description=raw["description"].strip(),
            sort_order=index,
        )
        for index, raw in enumerate(payload["entries"])
    )
    return CatalogSeed(
        version_key=payload["version_key"].strip(),
        subject=payload["subject"].strip(),
        title=payload["title"].strip(),
        course_scopes=tuple(payload["course_scopes"]),
        source_manifest=payload["source_manifest"],
        entries=entries,
        content_hash=_canonical_hash(
            {
                "version_key": payload["version_key"],
                "subject": payload["subject"],
                "course_scopes": payload["course_scopes"],
                "entries": [
                    {
                        "stable_id": raw["stable_id"],
                        "name": raw["name"],
                        "category": raw["category"],
                        "parent": raw.get("parent"),
                        "course_scope": raw["course_scope"],
                        "aliases": raw.get("aliases") or [],
                        "source_refs": raw["source_refs"],
                    }
                    for raw in payload["entries"]
                ],
            }
        ),
    )


def build_rubric_seed(payload: dict) -> RubricSeed:
    validate_rubric_payload(payload)
    ratio = payload["level_ratio"]
    dimensions: list[RubricDimension] = []
    for raw in payload["dimensions"]:
        max_score = Decimal(raw["max_score"])
        levels = tuple(
            RubricLevel(
                value=item["value"],
                label=item["label"].strip(),
                description=item["description"].strip(),
                anchors=tuple(item["anchors"]),
                boundaries=item["boundaries"].strip(),
                score=max_score * Decimal(ratio[item["value"]]) / Decimal(4),
            )
            for item in raw["levels"]
        )
        dimensions.append(
            RubricDimension(
                key=raw["key"],
                name=raw["name"].strip(),
                max_score=max_score,
                sort_order=int(raw.get("sort_order", len(dimensions) + 1)),
                focus=raw["focus"].strip(),
                levels=levels,
            )
        )
    return RubricSeed(
        version_key=payload["version_key"].strip(),
        subject=payload["subject"].strip(),
        name=payload["name"].strip(),
        description=payload["description"].strip(),
        total_score=int(payload["total_score"]),
        calibration_status=payload["calibration_status"],
        grade_mapping_status=payload.get("grade_mapping_status", "uncalibrated"),
        level_ratio={level: int(ratio[level]) for level in LEVEL_ORDER},
        level_order=tuple(payload["level_order"]),
        source_manifest=payload["source_manifest"],
        dimensions=tuple(dimensions),
        content_hash=_canonical_hash(
            {
                "version_key": payload["version_key"],
                "subject": payload["subject"],
                "dimensions": [
                    {
                        "key": raw["key"],
                        "max_score": raw["max_score"],
                        "levels": [
                            {
                                "value": item["value"],
                                "label": item["label"],
                                "description": item["description"],
                                "anchors": item["anchors"],
                                "boundaries": item["boundaries"],
                            }
                            for item in raw["levels"]
                        ],
                    }
                    for raw in payload["dimensions"]
                ],
            }
        ),
    )


def load_catalog_seed(path: Path | None = None) -> CatalogSeed:
    """读取并校验目录种子；任何结构问题都抛 METADATA_CATALOG_INVALID。"""

    return build_catalog_seed(load_catalog_payload(path))


def load_rubric_seed(path: Path | None = None) -> RubricSeed:
    """读取并校验难度规则种子；任何结构问题都抛 METADATA_CATALOG_INVALID。"""

    return build_rubric_seed(load_rubric_payload(path))
