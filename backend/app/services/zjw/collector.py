"""Collector report helpers for ZJW imports.

The real collector is a low-frequency Playwright script. This module keeps the
backend-side contract small: read reports, normalize discovered URLs, and build
skip lists. It does not perform network access.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any, Literal

from app.services.zjw.url_rules import UnsupportedSourceUrl, make_collector_detail_url, normalize_url


CollectorInputStatus = Literal["discovered", "blocked", "failed", "skipped"]


@dataclass(frozen=True)
class CollectorInputReport:
    """One input item from a collector report."""

    submitted_url: str
    page_type: str
    status: CollectorInputStatus
    discovered_urls: list[str] = field(default_factory=list)
    blocked_reason: str | None = None
    error_message: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CollectorReport:
    """Parsed collector report."""

    source: str
    network_access: bool
    inputs: list[CollectorInputReport]
    saved_files: list[str]
    raw: dict[str, Any]

    @property
    def discovered_detail_urls(self) -> list[str]:
        """Return discovered detail URLs in report order without duplicates."""

        seen: set[str] = set()
        urls: list[str] = []
        for item in self.inputs:
            for url in item.discovered_urls:
                if url in seen:
                    continue
                seen.add(url)
                urls.append(url)
        return urls

    @property
    def blocked_inputs(self) -> list[CollectorInputReport]:
        """Return inputs blocked by login/captcha/paywall/access limits."""

        return [item for item in self.inputs if item.status == "blocked"]


def load_collector_report(path: str | Path) -> CollectorReport:
    """Read and validate a collector ``export-report.json`` file."""

    report_path = Path(path)
    data = json.loads(report_path.read_text(encoding="utf-8"))
    inputs = [_parse_input(item) for item in data.get("inputs", [])]
    saved_files = [str(item) for item in data.get("saved_files", [])]
    return CollectorReport(
        source=str(data.get("source") or "unknown"),
        network_access=bool(data.get("network_access")),
        inputs=inputs,
        saved_files=saved_files,
        raw=data,
    )


def normalize_skip_urls(urls: list[str]) -> list[str]:
    """Normalize URLs for a collector skip file, ignoring unsupported entries."""

    normalized: list[str] = []
    seen: set[str] = set()
    for url in urls:
        try:
            value = normalize_url(url)
        except UnsupportedSourceUrl:
            continue
        if value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    return normalized


def write_skip_file(path: str | Path, urls: list[str]) -> int:
    """Write normalized skip URLs, one URL per line."""

    normalized = normalize_skip_urls(urls)
    skip_path = Path(path)
    skip_path.parent.mkdir(parents=True, exist_ok=True)
    skip_path.write_text("\n".join(normalized) + ("\n" if normalized else ""), encoding="utf-8")
    return len(normalized)


def _parse_input(item: dict[str, Any]) -> CollectorInputReport:
    discovered_urls = []
    for raw_url in item.get("discovered_urls", []) or []:
        try:
            classification = make_collector_detail_url(str(raw_url))
        except UnsupportedSourceUrl:
            continue
        if classification.normalized_url:
            discovered_urls.append(classification.normalized_url)

    status = str(item.get("status") or "failed")
    if status not in {"discovered", "blocked", "failed", "skipped"}:
        status = "failed"
    return CollectorInputReport(
        submitted_url=str(item.get("submitted_url") or ""),
        page_type=str(item.get("page_type") or "unknown"),
        status=status,  # type: ignore[arg-type]
        discovered_urls=discovered_urls,
        blocked_reason=item.get("blocked_reason"),
        error_message=item.get("error_message"),
        raw=item,
    )
