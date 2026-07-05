"""Versioned storage path helpers for ZJW source artifacts."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import uuid

from app.config import settings


class ZjwStoragePathError(ValueError):
    """Raised when a ZJW storage path argument is invalid."""


@dataclass(frozen=True)
class ZjwArtifactPaths:
    """Resolved paths for one ZJW artifact scope."""

    base_dir: Path

    @classmethod
    def from_settings(cls) -> "ZjwArtifactPaths":
        """Build paths below the configured storage root."""

        return cls(settings.STORAGE_ROOT)

    def batch_report_path(self, tenant_id: uuid.UUID | str, import_batch_id: uuid.UUID | str) -> Path:
        """Return the collector report path for one import batch."""

        return self._inside_base(
            self._tenant_root(tenant_id) / "batches" / _uuid_part(import_batch_id) / "export-report.json"
        )

    def paper_raw_html_path(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        source_version: int,
    ) -> Path:
        """Return the raw detail-page HTML path for one source version."""

        return self._version_root(tenant_id, paper_id, source_version) / "raw.html"

    def question_raw_html_path(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        source_version: int,
        source_question_id: uuid.UUID | str,
    ) -> Path:
        """Return the raw source-question HTML path for one source version."""

        return self._question_root(tenant_id, paper_id, source_version, source_question_id) / "raw.html"

    def question_answer_html_path(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        source_version: int,
        source_question_id: uuid.UUID | str,
    ) -> Path:
        """Return the source answer HTML path for one source question."""

        return self._question_root(tenant_id, paper_id, source_version, source_question_id) / "answer.html"

    def question_solution_html_path(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        source_version: int,
        source_question_id: uuid.UUID | str,
    ) -> Path:
        """Return the source solution HTML path for one source question."""

        return self._question_root(tenant_id, paper_id, source_version, source_question_id) / "solution.html"

    def question_preview_html_path(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        source_version: int,
        source_question_id: uuid.UUID | str,
    ) -> Path:
        """Return the review preview HTML path for one source question."""

        return self._question_root(tenant_id, paper_id, source_version, source_question_id) / "preview.html"

    def question_preview_png_path(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        source_version: int,
        source_question_id: uuid.UUID | str,
    ) -> Path:
        """Return the review preview PNG path for one source question."""

        return self._question_root(tenant_id, paper_id, source_version, source_question_id) / "preview.png"

    def render_normalized_html_path(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        render_id: uuid.UUID | str,
    ) -> Path:
        """Return the normalized whole-paper HTML path for one render run."""

        return self._render_root(tenant_id, paper_id, render_id) / "normalized-paper.html"

    def render_asset_dir(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        render_id: uuid.UUID | str,
    ) -> Path:
        """Return the local asset directory for one render run."""

        return self._render_root(tenant_id, paper_id, render_id) / "assets"

    def render_pdf_path(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        render_id: uuid.UUID | str,
    ) -> Path:
        """Return the whole-paper PDF path for one render run."""

        return self._render_root(tenant_id, paper_id, render_id) / "paper.pdf"

    def split_report_path(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        split_run_id: uuid.UUID | str,
    ) -> Path:
        """Return the split report path for one split run."""

        return self._split_run_root(tenant_id, paper_id, split_run_id) / "split-report.json"

    def split_question_markdown_path(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        split_run_id: uuid.UUID | str,
        source_question_id: uuid.UUID | str,
    ) -> Path:
        """Return the per-question split Markdown path for one split run."""

        filename = f"question-{_uuid_part(source_question_id)}.md"
        return self._split_run_root(tenant_id, paper_id, split_run_id) / filename

    def _tenant_root(self, tenant_id: uuid.UUID | str) -> Path:
        return self._inside_base(self.base_dir / "zjw" / "tenants" / _uuid_part(tenant_id))

    def _paper_root(self, tenant_id: uuid.UUID | str, paper_id: uuid.UUID | str) -> Path:
        return self._tenant_root(tenant_id) / "papers" / _uuid_part(paper_id)

    def _version_root(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        source_version: int,
    ) -> Path:
        return self._paper_root(tenant_id, paper_id) / "versions" / _version_part(source_version)

    def _question_root(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        source_version: int,
        source_question_id: uuid.UUID | str,
    ) -> Path:
        return (
            self._version_root(tenant_id, paper_id, source_version)
            / "questions"
            / _uuid_part(source_question_id)
        )

    def _render_root(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        render_id: uuid.UUID | str,
    ) -> Path:
        return self._paper_root(tenant_id, paper_id) / "renders" / _uuid_part(render_id)

    def _split_run_root(
        self,
        tenant_id: uuid.UUID | str,
        paper_id: uuid.UUID | str,
        split_run_id: uuid.UUID | str,
    ) -> Path:
        return self._paper_root(tenant_id, paper_id) / "split-runs" / _uuid_part(split_run_id)

    def _inside_base(self, path: Path) -> Path:
        base = self.base_dir.resolve()
        resolved = path.resolve()
        if resolved != base and base not in resolved.parents:
            raise ZjwStoragePathError("ZJW artifact path escaped storage root")
        return resolved


def _uuid_part(value: uuid.UUID | str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except ValueError as exc:
        raise ZjwStoragePathError(f"Invalid UUID path segment: {value}") from exc


def _version_part(value: int) -> str:
    if not isinstance(value, int) or value < 1:
        raise ZjwStoragePathError("source_version must be a positive integer")
    return str(value)
