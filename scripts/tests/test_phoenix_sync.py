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

    def test_post_payload_conflict_preserves_baseline_and_commits_next_paper(self):
        sync.save({self.pid: "before"})
        self.proc.stdout = stream([], "conflict", [], self.sha)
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
        self.assertIsInstance(sync.get(self.proc.stdin), dict)
        self.assertEqual(sync.get(self.proc.stdin)["paper"], self.other)
        self.assertIsInstance(sync.get(self.proc.stdin), dict)
        self.assertEqual(sync.get(self.proc.stdin), "end")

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

    def test_server_unique_violation_rolls_back_single_paper_and_continues(self):
        from psycopg2.errors import UniqueViolation

        before = {table: b"" for table in sync.TABLES}
        base = sync.fingerprint(before)
        encoded = {table: sync.encode(data) for table, data in self.payload.items()}
        req1 = {"paper": self.pid, "base": base, "next": self.sha, "assets": {}}
        req2 = {"paper": self.other, "base": base, "next": self.sha, "assets": {}}
        replies = io.BytesIO()
        with (
            patch.object(sync, "snapshot", return_value=before),
            patch.object(sync, "one", return_value=False),
            patch.object(sync, "merge", side_effect=[UniqueViolation("dup"), None]) as merge,
        ):
            sync.server(
                self.conn,
                self.root,
                stream(req1, encoded, req2, encoded, "end"),
                replies,
            )
        replies.seek(0)
        self.assertEqual(sync.get(replies), [])
        self.assertEqual(sync.get(replies), "conflict")
        self.assertEqual(sync.get(replies), [])
        self.assertEqual(sync.get(replies), self.sha)
        self.assertEqual(merge.call_count, 2)
        self.assertEqual(
            [call.args[0] for call in self.conn.__exit__.call_args_list],
            [None, UniqueViolation, None, None],
        )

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

    def test_target_paper_rewrites_only_link_columns_and_preserves_evidence(self):
        target = str(uuid4())
        other_job = str(uuid4())
        evidence = json.dumps({"paper_id": self.pid, "note": f"paper={self.pid}"})
        spec = {
            "papers": (["id", "source_provider", "source_external_id", "canonical_url"], []),
            "import_jobs": (["id", "paper_id", "stage_outputs"], []),
            "paper_questions": (["id", "paper_id", "question_id"], []),
            "audit_events": (["id", "paper_id", "evidence"], []),
        }
        payload = {
            "papers": f"{self.pid}\tzjw\text-1\thttps://example.invalid/p/1\n".encode(),
            "import_jobs": f"{other_job}\t{self.pid}\t{evidence}\n".encode(),
            "paper_questions": f"{uuid4()}\t{self.pid}\t{uuid4()}\n".encode(),
            "audit_events": (
                f"{uuid4()}\t{self.pid}\t{evidence}\n"
                f"{uuid4()}\t{self.other}\t{evidence}\n"
            ).encode(),
        }
        (self.root / "approved-mappings.json").write_text(
            json.dumps(
                {
                    self.pid: {
                        "target": target,
                        "provider": "zjw",
                        "external_id": "ext-1",
                        "url": "https://example.invalid/p/1",
                        "approved_base": "approved-base-sha",
                    }
                }
            )
        )

        got_target, got_base = sync.target_paper(self.pid, spec, payload)

        self.assertEqual((got_target, got_base), (target, "approved-base-sha"))
        self.assertEqual(
            payload["papers"].decode(),
            f"{target}\tzjw\text-1\thttps://example.invalid/p/1\n",
        )
        self.assertEqual(
            payload["import_jobs"].decode(),
            f"{other_job}\t{target}\t{evidence}\n",
        )
        self.assertEqual(
            payload["paper_questions"].decode().split("\t")[1],
            target,
        )
        audit_rows = [row.split("\t") for row in payload["audit_events"].decode().splitlines()]
        self.assertEqual(audit_rows[0][1], target)
        self.assertEqual(audit_rows[0][2], evidence)
        self.assertEqual(audit_rows[1][1], self.other)
        self.assertEqual(audit_rows[1][2], evidence)

    def test_target_paper_rejects_source_mismatch_and_leaves_unmatched_unchanged(self):
        target = str(uuid4())
        spec = {
            "papers": (["id", "source_provider", "source_external_id", "canonical_url"], []),
            "import_jobs": (["id", "paper_id"], []),
            "paper_questions": (["id", "paper_id"], []),
            "audit_events": (["id", "paper_id", "evidence"], []),
        }
        evidence = json.dumps({"paper_id": self.pid})
        original = {
            "papers": f"{self.pid}\tzjw\text-1\thttps://example.invalid/p/1\n".encode(),
            "import_jobs": f"{uuid4()}\t{self.pid}\n".encode(),
            "paper_questions": f"{uuid4()}\t{self.pid}\n".encode(),
            "audit_events": f"{uuid4()}\t{self.pid}\t{evidence}\n".encode(),
        }

        payload = dict(original)
        self.assertEqual(sync.target_paper(self.pid, spec, payload), (self.pid, None))
        self.assertEqual(payload, original)

        (self.root / "approved-mappings.json").write_text(
            json.dumps(
                {
                    self.other: {
                        "target": target,
                        "provider": "zjw",
                        "external_id": "ext-2",
                        "url": "https://example.invalid/p/2",
                        "approved_base": "base-2",
                    }
                }
            )
        )
        payload = dict(original)
        self.assertEqual(sync.target_paper(self.pid, spec, payload), (self.pid, None))
        self.assertEqual(payload, original)

        (self.root / "approved-mappings.json").write_text(
            json.dumps(
                {
                    self.pid: {
                        "target": target,
                        "provider": "zjw",
                        "external_id": "ext-other",
                        "url": "https://example.invalid/p/1",
                        "approved_base": "base-1",
                    }
                }
            )
        )
        payload = dict(original)
        with self.assertRaisesRegex(RuntimeError, "approved mapping source changed"):
            sync.target_paper(self.pid, spec, payload)
        self.assertEqual(payload, original)

    def test_server_locked_recheck_change_rolls_back_without_merge(self):
        before = {table: b"" for table in sync.TABLES}
        changed = {**before, "papers": b"concurrent\n"}
        base = sync.fingerprint(before)
        encoded = {table: sync.encode(data) for table, data in self.payload.items()}
        request = {"paper": self.pid, "base": base, "next": self.sha, "assets": {}}
        replies = io.BytesIO()
        with (
            patch.object(sync, "snapshot", side_effect=[before, changed]),
            patch.object(sync, "merge") as merge,
        ):
            sync.server(self.conn, self.root, stream(request, encoded, "end"), replies)
        replies.seek(0)
        self.assertEqual(sync.get(replies), [])
        self.assertEqual(sync.get(replies), "conflict")
        merge.assert_not_called()
        self.assertEqual(
            [call.args[0] for call in self.conn.__exit__.call_args_list],
            [None, sync.PaperConflict],
        )
