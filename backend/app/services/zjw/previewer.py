"""Question preview generation for ZJW review pages."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import json
import subprocess
from typing import Protocol

from app.models.zjw_source_question import ZjwSourceQuestion
from app.services.zjw.script_runtime import zjw_script_path


class QuestionPreviewRunner(Protocol):
    """Preview renderer boundary implemented by Playwright or tests."""

    def render_png(self, *, html_path: Path, png_path: Path) -> dict:
        """Render one preview HTML file to PNG."""


@dataclass(frozen=True)
class ZjwPlaywrightPreviewRunner:
    """Run the explicit Node Playwright preview script."""

    script_path: Path = zjw_script_path("render-preview.mjs")
    cwd: Path = Path(".")

    def render_png(self, *, html_path: Path, png_path: Path) -> dict:
        report_path = png_path.with_suffix(".preview-report.json")
        command = [
            "node",
            str(self.script_path),
            "--input",
            str(html_path),
            "--output",
            str(png_path),
            "--report",
            str(report_path),
        ]
        subprocess.run(command, cwd=self.cwd, check=True, text=True, capture_output=True, timeout=90)
        return json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}


@dataclass(frozen=True)
class PreviewGenerationResult:
    """Result for one preview generation attempt."""

    succeeded: bool
    html_path: Path
    png_path: Path
    warnings: list[str] = field(default_factory=list)
    error_message: str | None = None


def generate_question_preview(
    *,
    source_question: ZjwSourceQuestion,
    question_html: str,
    preview_html_path: Path,
    preview_png_path: Path,
    runner: QuestionPreviewRunner,
) -> PreviewGenerationResult:
    """Write preview HTML, render PNG, and update the source-question row."""

    preview_html_path.parent.mkdir(parents=True, exist_ok=True)
    preview_html_path.write_text(_wrap_preview_html(source_question, question_html), encoding="utf-8")
    source_question.preview_html_path = str(preview_html_path)

    try:
        runner.render_png(html_path=preview_html_path, png_path=preview_png_path)
    except Exception as exc:
        source_question.error_code = "ZJW_PREVIEW_FAILED"
        source_question.error_message = str(exc)
        source_question.quality_flags_json = [
            *(source_question.quality_flags_json or []),
            "preview_failed",
        ]
        return PreviewGenerationResult(
            succeeded=False,
            html_path=preview_html_path,
            png_path=preview_png_path,
            warnings=["preview_failed"],
            error_message=str(exc),
        )

    source_question.preview_png_path = str(preview_png_path)
    source_question.status = "previewed"
    return PreviewGenerationResult(
        succeeded=True,
        html_path=preview_html_path,
        png_path=preview_png_path,
    )


def _wrap_preview_html(source_question: ZjwSourceQuestion, question_html: str) -> str:
    title = source_question.display_question_no or source_question.question_no or "来源题"
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>题目 {title}</title>
  <style>
    body {{ font-family: "Microsoft YaHei", "Noto Sans CJK SC", sans-serif; margin: 0; padding: 24px; background: white; color: #111; }}
    .question-preview {{ width: 760px; }}
    img {{ max-width: 100%; }}
    table {{ border-collapse: collapse; width: 100%; }}
    td, th {{ border: 1px solid #ccc; padding: 4px 6px; }}
  </style>
</head>
<body><main class="question-preview">{question_html}</main></body>
</html>"""
