"""按卷同步的离线回归测试。仅使用临时文件和内存中的收发流。"""

from __future__ import annotations

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from ops.phoenix import sync


def stream(*messages):
    data = io.BytesIO()
    for message in messages:
        sync.send(data, message)
    data.seek(0)
    return data


class PhoenixSyncTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "uploads").mkdir()
        self.state = self.root / "baseline.json"
        self.conn = MagicMock()
        self.payload = {table: b"" for table in sync.TABLES}
        self.payload["papers"] = b"updated\n"
        self.sha = sync.fingerprint(self.payload)
        self.spec = {"files": (["storage_key", "sha256"], ["storage_key"])}
        self.pid = str(uuid4())
        self.other = str(uuid4())
        for target, value in (("STATE", self.root), ("layout", lambda _: self.spec)):
            p = patch.object(sync, target, value)
            p.start()
            self.addCleanup(p.stop)
        ssh = patch.object(sync.subprocess, "Popen")
        self.ssh = ssh.start()
        self.addCleanup(ssh.stop)
        self.proc = self.ssh.return_value.__enter__.return_value
        self.proc.stdin = io.BytesIO()
        self.proc.wait.return_value = 0

    def test_pending_and_unchanged_papers_do_not_open_ssh(self):
        sync.save({self.pid: self.sha})
        index = {self.pid: [self.sha, True], self.other: ["draft", False]}
        with patch.object(sync, "index", return_value=index):
            sync.client(self.conn, self.root, "run")
        self.ssh.assert_not_called()
        self.assertEqual(json.loads(self.state.read_text()), {self.pid: self.sha})

    def test_conflict_skips_one_paper_and_saves_only_confirmed_success(self):
        sync.save({self.pid: "before"})
        self.proc.stdout = stream("conflict", [], self.sha)
        index = {self.pid: [self.sha, True], self.other: [self.sha, True]}
        with (
            patch.object(sync, "index", return_value=index),
            patch.object(sync, "snapshot", return_value=self.payload),
            self.assertRaisesRegex(RuntimeError, self.pid),
        ):
            sync.client(self.conn, self.root, "run")
        self.assertEqual(
            json.loads(self.state.read_text()),
            {self.pid: "before", self.other: self.sha},
        )
        self.proc.stdin.seek(0)
        self.assertEqual(sync.get(self.proc.stdin)["paper"], self.pid)
        self.assertEqual(sync.get(self.proc.stdin)["paper"], self.other)

    def test_wrong_ack_preserves_baseline(self):
        sync.save({self.pid: "before"})
        self.proc.stdout = stream([], "wrong")
        with (
            patch.object(sync, "index", return_value={self.pid: [self.sha, True]}),
            patch.object(sync, "snapshot", return_value=self.payload),
            self.assertRaisesRegex(RuntimeError, "unconfirmed"),
        ):
            sync.client(self.conn, self.root, "run")
        self.assertEqual(json.loads(self.state.read_text()), {self.pid: "before"})

    def test_server_conflict_prevents_both_asset_and_database_writes(self):
        request = {
            "paper": self.pid,
            "base": "previous",
            "next": "other",
            "assets": {"uploads/a": "hash"},
        }
        replies = io.BytesIO()
        with (
            patch.object(sync, "snapshot", return_value=self.payload),
            patch.object(sync, "merge") as merge,
        ):
            sync.server(self.conn, self.root, stream(request, "end"), replies)
        replies.seek(0)
        self.assertEqual(sync.get(replies), "conflict")
        merge.assert_not_called()
        self.assertEqual(list((self.root / "uploads").iterdir()), [])

    def test_invalid_paths_corrupt_and_existing_files(self):
        for unsafe in ("uploads/..", "uploads/../private", "/tmp/file", "other/path"):
            with self.subTest(key=unsafe), self.assertRaises(RuntimeError):
                sync.files({"files": f"{unsafe}\thash\n".encode()}, self.spec)
        key = "uploads/image.png"
        sha = sync.digest(b"original")
        with self.assertRaisesRegex(RuntimeError, "checksum"):
            sync.install_asset(self.root, key, sha, b"damaged")
        self.assertFalse((self.root / key).exists())
        sync.install_asset(self.root, key, sha, b"original")
        with self.assertRaises(FileExistsError):
            sync.install_asset(self.root, key, sync.digest(b"new"), b"new")
        self.assertEqual(sync.read_asset(self.root, key, sha), b"original")
        with self.assertRaisesRegex(RuntimeError, "hash"):
            sync.read_asset(self.root, key, sync.digest(b"wrong"))
        (self.root / "uploads/link").symlink_to(self.root / key)
        with self.assertRaises(RuntimeError):
            sync.read_asset(self.root, "uploads/link", sha)
