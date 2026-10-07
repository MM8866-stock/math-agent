#!/usr/bin/env python
"""离线校验元数据响应并与可选人工参考比较；不连接数据库、不请求模型。

输入为 JSON 数组，每项含 id、response，可选 figure_positions 和 expected：
expected.knowledge_ids 为人工标准 ID 列表；expected.difficulty_levels 为维度到
L0～L4/uncertain 的映射。未提供参考的项目不计入一致性指标。

用法：python scripts/evaluate_question_metadata.py --input cases.json
退出码：0 全部结构有效，1 存在无效响应，2 输入文件/参考格式错误。
结果只打印到 stdout，不保留题干或模型原始响应。此检查不等于统计校准或发布审核。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.services.metadata.catalog import load_catalog_seed, load_rubric_seed  # noqa: E402
from app.services.metadata.schemas import validate_analysis_payload  # noqa: E402
from app.services.metadata.scoring import summarize_scores  # noqa: E402
from app.services.metadata.snapshot import MetadataRunFailure  # noqa: E402
from app.utils.errors import BusinessError  # noqa: E402


def evaluate_cases(cases: object) -> dict:
    if not isinstance(cases, list) or not cases:
        raise ValueError("输入必须是非空案例数组")
    catalog, rubric = load_catalog_seed(), load_rubric_seed()
    categories = {entry.stable_id: entry.category for entry in catalog.entries}
    dimension_keys = [dimension.key for dimension in rubric.dimensions]
    seen: set[str] = set()
    results: list[dict] = []
    matched = predicted = referenced = agreements = dimension_references = 0
    knowledge_reference_cases = 0
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip():
            raise ValueError("每个案例必须有非空字符串 id")
        case_id = case["id"]
        if case_id in seen or "response" not in case:
            raise ValueError("案例 id 必须唯一且必须包含 response")
        seen.add(case_id)
        positions = case.get("figure_positions", [])
        if not isinstance(positions, list) or any(type(p) is not int or p < 0 for p in positions):
            raise ValueError("figure_positions 必须是非负整数数组")
        expected = case.get("expected", {})
        if not isinstance(expected, dict) or set(expected) - {"knowledge_ids", "difficulty_levels"}:
            raise ValueError("人工参考只支持 knowledge_ids 与 difficulty_levels")
        ids = expected.get("knowledge_ids")
        if ids is not None and (
            not isinstance(ids, list)
            or any(not isinstance(key, str) or categories.get(key) != "knowledge" for key in ids)
            or len(ids) != len(set(ids))
        ):
            raise ValueError("knowledge_ids 必须是无重复的有效知识目录 ID 数组")
        levels = expected.get("difficulty_levels", {})
        if not isinstance(levels, dict) or any(
            key not in dimension_keys or value not in ("L0", "L1", "L2", "L3", "L4", "uncertain")
            for key, value in levels.items()
        ):
            raise ValueError("人工参考难度维度或等级无效")
        try:
            analysis = validate_analysis_payload(
                case["response"], catalog_categories=categories,
                dimension_keys=dimension_keys, figure_positions=positions,
            )
            score = summarize_scores(rubric, analysis.difficulty_levels)
        except (MetadataRunFailure, BusinessError):
            results.append({"id": case_id, "valid": False, "error": "响应未通过本地目录、证据或维度校验"})
            continue
        result = {
            "id": case_id, "valid": True, "final_score": score.rounded_total,
            "calibration_status": score.calibration_status, "label": score.label,
            "uncertain_dimensions": list(score.uncertain_dimensions),
        }
        if ids is not None:
            actual_ids = {entry["stable_id"] for entry in analysis.knowledge_entries}
            reference_ids = set(ids)
            hit = len(actual_ids & reference_ids)
            matched += hit
            predicted += len(actual_ids)
            referenced += len(reference_ids)
            knowledge_reference_cases += 1
            result["knowledge_exact_match"] = actual_ids == reference_ids
        if levels:
            count = sum(
                ("uncertain" if analysis.difficulty_levels[key].get("uncertain") else analysis.difficulty_levels[key].get("level")) == value
                for key, value in levels.items()
            )
            agreements += count
            dimension_references += len(levels)
            result["difficulty_agreed_dimensions"] = count
            result["difficulty_reference_dimensions"] = len(levels)
        results.append(result)
    valid = sum(result["valid"] for result in results)
    return {
        "mode": "offline", "note": "无模型调用；结构有效不代表内容正确或已校准。无效响应不计入人工参考指标。",
        "catalog_version": catalog.version_key, "rubric_version": rubric.version_key,
        "total": len(results), "valid": valid, "invalid": len(results) - valid,
        "knowledge_reference_cases": knowledge_reference_cases,
        "knowledge_precision": matched / predicted if predicted else None,
        "knowledge_recall": matched / referenced if referenced else None,
        "difficulty_reference_dimensions": dimension_references,
        "difficulty_level_agreement": agreements / dimension_references if dimension_references else None,
        "cases": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="本地案例 JSON 数组")
    args = parser.parse_args(argv)
    try:
        report = evaluate_cases(json.loads(args.input.read_text(encoding="utf-8")))
    except (OSError, UnicodeError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if report["invalid"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
