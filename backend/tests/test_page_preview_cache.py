"""整页缓存不访问业务数据库，所有文件只在 tmp_path。"""
from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import time
from unittest.mock import Mock

import pymupdf
import pytest

from app.config import settings
from app.services.imports import page_preview_cache as cache
from app.services.imports import question_crops as crops


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with pymupdf.open() as doc:
        doc.new_page(width=100, height=120).insert_text((10, 30), "one")
        doc.new_page(width=100, height=120).insert_text((10, 30), "two")
        pdf = doc.tobytes()
    real = crops._render_page_preview
    render = Mock(wraps=real)
    monkeypatch.setattr(crops, "_render_page_preview", render)
    return pdf, render, settings.STORAGE_ROOT / "page-preview-cache"


def test_repeat_and_new_process_reuse_original_png(env):
    pdf, render, root = env
    first = crops.render_page_preview(pdf, 1)
    assert first == crops.render_page_preview(pdf, 1)
    assert render.call_count == 1
    source = root.parent / "source.pdf"
    source.write_bytes(pdf)
    script = """import sys; from pathlib import Path
from app.config import settings
from app.services.imports import question_crops as c
settings.STORAGE_ROOT=Path(sys.argv[1])
def fail(*a): raise AssertionError('cache miss in new process')
c._render_page_preview=fail
sys.stdout.buffer.write(c.render_page_preview(Path(sys.argv[2]).read_bytes(),1))
"""
    assert subprocess.check_output([sys.executable, "-c", script, str(root.parent), str(source)]) == first
    assert (root.stat().st_mode & 0o777) == 0o700
    assert all((p.stat().st_mode & 0o777) == 0o600 for p in root.iterdir())


def test_pdf_page_dpi_and_version_are_distinct(env, monkeypatch):
    pdf, render, _ = env
    crops.render_page_preview(pdf, 1)
    crops.render_page_preview(pdf, 2)
    crops.render_page_preview(pdf + b"\n", 1)
    monkeypatch.setattr(crops, "PAGE_PREVIEW_DPI", 110)
    crops.render_page_preview(pdf, 1)
    monkeypatch.setattr(cache, "_RENDER_VERSION", "test-v2")
    crops.render_page_preview(pdf, 1)
    assert render.call_count == 5


@pytest.mark.parametrize("page", [True, False, 0, -1, 1.0, "1", None])
def test_invalid_page_never_enters_render(env, page):
    pdf, render, _ = env
    with pytest.raises(crops.CropError):
        crops.render_page_preview(pdf, page)
    assert not render.called


def test_bad_pdf_and_out_of_range_not_cached(env):
    pdf, render, root = env
    for data, page in [(b"not-pdf", 1), (pdf, 3)]:
        with pytest.raises(crops.CropError):
            crops.render_page_preview(data, page)
    assert render.call_count == 2
    assert not list(root.glob("*.cache"))


def test_corruption_and_truncation_rebuild(env):
    pdf, render, root = env
    expected = crops.render_page_preview(pdf, 1)
    entry = next(root.glob("*.cache"))
    for bad in [b"broken", entry.read_bytes()[:-10]]:
        entry.write_bytes(bad)
        assert crops.render_page_preview(pdf, 1) == expected
    assert render.call_count == 3


def test_cache_io_unavailable_falls_back_and_render_error_not_repeated(env, monkeypatch):
    pdf, render, _ = env
    monkeypatch.setattr(cache, "_open_directory", Mock(side_effect=OSError("disk")))
    assert crops.render_page_preview(pdf, 1).startswith(b"\x89PNG")
    render.side_effect = OSError("renderer failed")
    with pytest.raises(OSError, match="renderer failed"):
        crops.render_page_preview(pdf, 1)
    assert render.call_count == 2


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo"])
def test_unsafe_entry_never_read(env, kind, tmp_path):
    pdf, render, root = env
    expected = crops.render_page_preview(pdf, 1)
    entry = next(root.glob("*.cache"))
    external = tmp_path / "outside"
    external.write_bytes(b"secret")
    entry.unlink()
    if kind == "symlink":
        entry.symlink_to(external)
    elif kind == "hardlink":
        os.link(external, entry)
    else:
        os.mkfifo(entry)
    assert crops.render_page_preview(pdf, 1) == expected
    assert external.read_bytes() == b"secret"
    assert render.call_count == 2


def test_symlink_directory_not_followed(env, tmp_path):
    pdf, render, root = env
    root.parent.mkdir()
    external = tmp_path / "outside"
    external.mkdir()
    root.symlink_to(external, target_is_directory=True)
    assert crops.render_page_preview(pdf, 1).startswith(b"\x89PNG")
    assert not list(external.iterdir())
    assert render.call_count == 1


@pytest.mark.parametrize("lock_type", ["render", "maintenance"])
def test_busy_locks_return_without_waiting(env, lock_type):
    pdf, render, root = env
    fd = cache._open_directory()
    key = cache._cache_key(pdf, 1, dpi=crops.PAGE_PREVIEW_DPI, max_pixels=crops.MAX_PIXELS, max_image_bytes=crops.MAX_IMAGE_BYTES)
    name = f".render-{int(key[:2], 16) % cache._LOCK_SHARDS:02x}.lock" if lock_type == "render" else ".maintenance.lock"
    lock = cache._open_file(fd, name, os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        started = time.monotonic()
        assert crops.render_page_preview(pdf, 1).startswith(b"\x89PNG")
        assert time.monotonic() - started < 2
    finally:
        os.close(lock)
        os.close(fd)
    assert render.call_count == 1


def test_capacity_and_ttl_pruning(env, monkeypatch):
    pdf, render, root = env
    monkeypatch.setattr(cache, "_MAX_CACHE_ENTRIES", 1)
    crops.render_page_preview(pdf, 1)
    old = next(root.glob("*.cache"))
    old_time = time.time() - cache._MAX_IDLE_SECONDS - 1
    os.utime(old, (old_time, old_time))
    crops.render_page_preview(pdf, 2)
    assert len(list(root.glob("*.cache"))) == 1
    assert not old.exists()
    crops.render_page_preview(pdf, 1)
    assert len(list(root.glob("*.cache"))) == 1
    assert render.call_count == 3


def test_authorization_and_source_hash_checked_before_warm_cache(env, monkeypatch):
    from app.services.imports import region_review
    from app.utils.errors import BusinessError
    pdf, _, _ = env
    crops.render_page_preview(pdf, 1)
    job = Mock(id="job")
    monkeypatch.setattr(region_review, "_job_for_actor", Mock(side_effect=PermissionError("denied")))
    with pytest.raises(PermissionError):
        region_review.page_preview(Mock(), "job", 1, Mock())
    monkeypatch.setattr(region_review, "_job_for_actor", Mock(return_value=job))
    monkeypatch.setattr(region_review, "_read_standard_pdf", Mock(return_value=(pdf, "actual")))
    with pytest.raises(BusinessError):
        region_review.page_preview(Mock(), "job", 1, Mock(), source_sha256="wrong")
