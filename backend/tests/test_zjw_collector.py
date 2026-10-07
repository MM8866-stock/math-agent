"""Tests for backend-side ZJW collector report helpers."""

from pathlib import Path

from app.services.zjw.collector import load_collector_report, write_skip_file


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "zjw"


def test_load_fake_collector_report_normalizes_discovered_urls():
    """校验读取采集器报告并归一化发现的详情链接与受阻输入。"""
    report = load_collector_report(FIXTURE_DIR / "collector" / "export-report.json")

    assert report.source == "fake_collector"
    assert report.network_access is False
    assert report.discovered_detail_urls == [
        "https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        "https://zujuan.xkw.com/gzsx/shijuan/10002p1.html",
        "https://zujuan.xkw.com/gzsx/shijuan/10003p1.html",
    ]
    assert [item.blocked_reason for item in report.blocked_inputs] == [
        "login_required",
        "captcha_required",
    ]


def test_write_skip_file_normalizes_dedupes_and_ignores_unsupported(tmp_path):
    """校验跳过文件会归一化、去重并忽略不支持的条目。"""
    target = tmp_path / "skip.txt"
    count = write_skip_file(
        target,
        [
            "https://zujuan.xkw.com/gzsx/shijuan/10001p1.html#top",
            "https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
            "https://example.com/bad.html",
        ],
    )

    assert count == 1
    assert target.read_text(encoding="utf-8") == (
        "https://zujuan.xkw.com/gzsx/shijuan/10001p1.html\n"
    )
