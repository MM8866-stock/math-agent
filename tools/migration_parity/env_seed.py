"""只供受保护的专属容器调用：固定样本入库及独立 SQL/文件读回。"""

import hashlib
import json
import os
import stat
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from tools.migration_parity.fixtures.build_pdf import build_pdf
from tools.migration_parity.format import canonical_bytes, loads_strict
from tools.migration_parity.model import ToolError

DATABASE = "questionbank_parity"
# 版本化样本集合及其固定文件名；默认集仍是 papers.json。
# S2-02 的三份审核读取夹具共用 review_seed，只在容器内按 profile 选择。
# S2-03 的编辑夹具与 questions-v1 共用 questions_seed，后者的前态上追加正式题旧向量行。
QUESTIONS_PROFILES = ("questions-v1", "stage2-edit-v1")
REVIEW_PROFILES = ("stage2-review-read-v1", "stage2-review-quarantine-v1",
                   "stage2-review-unbound-v1", "stage2-review-write-v1")
# S2-06 的审核策略前态：空策略库，单独一个 seed 模块。
POLICY_PROFILES = ("stage2-policy-v1",)
FIXTURE_FILES = {"questions-v1": "questions.json",
                 "stage2-edit-v1": "stage2-edit.json",
                 "stage2-policy-v1": "stage2-policy.json",
                 "stage2-review-read-v1": "stage2-review-read.json",
                 "stage2-review-quarantine-v1": "stage2-review-quarantine.json",
                 "stage2-review-unbound-v1": "stage2-review-unbound.json",
                 "stage2-review-write-v1": "stage2-review-write.json"}
STORAGE_KEY = "parity/fixed.pdf"
FILE_INSERT = """INSERT INTO files (id, storage_key, original_filename, mime_type,
                   size_bytes, sha256, file_type, created_at)
VALUES (%s, %s, %s, 'application/pdf', %s, %s, 'standard_pdf', %s)"""
PAPER_INSERT = """INSERT INTO papers (id, paper_title, source_provider, subject,
                    standard_file_id, content_hash, version, created_at, updated_at)
VALUES (%s, %s, 'local_upload', 'math', %s, %s, 1, %s, %s)"""


def _fixture(fixture: dict) -> tuple[dict, list[dict], datetime]:
    if (
        type(fixture) is not dict
        or fixture.keys() != {"fixture_set", "created_at", "file", "papers"}
        or fixture["fixture_set"] != "papers-v1"
    ):
        raise ToolError("INVALID_FIXTURE")
    file, papers = fixture["file"], fixture["papers"]
    if (
        type(file) is not dict
        or file.keys() != {"id", "storage_key", "filename"}
        or file["storage_key"] != STORAGE_KEY
        or file["filename"] != "parity-fixed.pdf"
        or type(papers) is not list
        or len(papers) != 2
    ):
        raise ToolError("INVALID_FIXTURE")
    try:
        ids = [str(uuid.UUID(file["id"]))]
        for paper in papers:
            if (
                type(paper) is not dict
                or paper.keys() != {"id", "paper_title", "with_pdf"}
                or type(paper["paper_title"]) is not str
                or not paper["paper_title"]
                or type(paper["with_pdf"]) is not bool
            ):
                raise ValueError
            ids.append(str(uuid.UUID(paper["id"])))
        if (
            len(set(ids)) != 3
            or [paper["with_pdf"] for paper in papers] != [True, False]
            or any(
                ids[index] != value
                for index, value in enumerate(
                    (
                        "10000000-0000-0000-0000-000000000001",
                        "20000000-0000-0000-0000-000000000001",
                        "20000000-0000-0000-0000-000000000002",
                    )
                )
            )
        ):
            raise ValueError
        created = datetime.fromisoformat(fixture["created_at"])
        if created.tzinfo is None or created.astimezone(timezone.utc) != datetime(
            2026, 1, 1, tzinfo=timezone.utc
        ):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise ToolError("INVALID_FIXTURE") from None
    return file, papers, created


def _location(storage: Path, key: str, *, create_parent: bool = False) -> Path:
    """固定相对 key，在专属 storage 内，禁止 symlink 和现有目标覆写。"""
    storage = Path(storage).absolute()
    parts = PurePosixPath(key).parts
    if (
        key != STORAGE_KEY
        or ".." in parts
        or not storage.is_dir()
        or storage.resolve() != storage
    ):
        raise ToolError("UNSAFE_STORAGE_PATH")
    root = storage.resolve()
    parent = root / parts[0]
    if create_parent:
        parent.mkdir(mode=0o700, exist_ok=True)
    if (
        parent.is_symlink()
        or parent.resolve() != root / parts[0]
        or not parent.is_dir()
    ):
        raise ToolError("UNSAFE_STORAGE_PATH")
    result = parent / parts[1]
    if not result.parent.is_relative_to(root) or result.is_symlink():
        raise ToolError("UNSAFE_STORAGE_PATH")
    return result


def _check_database(cursor) -> None:
    if os.environ.get("PGDATABASE") != DATABASE:
        raise ToolError("WRONG_DATABASE")
    cursor.execute("SELECT current_database()")
    if cursor.fetchone() != (DATABASE,):
        raise ToolError("WRONG_DATABASE")


def seed(connection, storage: Path, fixture: dict) -> dict:
    """仅在 Alembic 建好的空专属库中写样本；失败撤销事务及本次文件。"""
    if type(fixture) is dict and fixture.get('fixture_set') == 'papers-read-v2':
        from .read_seed import seed as seed_read
        return seed_read(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') == 'stage1-rpc-v1':
        from .rpc_seed import seed as seed_rpc
        # rpc_seed 自原页预览起需要 storage（要落盘标准 PDF），这里是它的第二个参数。
        return seed_rpc(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') in QUESTIONS_PROFILES:
        from .questions_seed import seed as seed_questions
        return seed_questions(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') in REVIEW_PROFILES:
        from .review_seed import seed as seed_review
        return seed_review(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') in POLICY_PROFILES:
        from .policy_seed import seed as seed_policy
        return seed_policy(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') == 'stage2-assets-v1':
        from .assets_seed import seed as seed_assets
        return seed_assets(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') == 'stage2-delete-v1':
        from .deletion_seed import seed as seed_deletion
        return seed_deletion(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') == 'stage2-zjw-review-v1':
        from .zjw_review_seed import seed as seed_zjw
        return seed_zjw(connection, storage, fixture)
    file, papers, created = _fixture(fixture)
    created_file = None
    try:
        with connection.cursor() as cursor:
            _check_database(cursor)
            for table in ("files", "papers", "import_jobs", "audit_events"):
                cursor.execute(f"SELECT COUNT(*) FROM {table}")
                if cursor.fetchone() != (0,):
                    raise ToolError("DATABASE_NOT_EMPTY")
            path = _location(storage, file["storage_key"], create_parent=True)
            pdf = build_pdf()
            digest = hashlib.sha256(pdf).hexdigest()
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            descriptor = os.open(path, flags, 0o600)
            created_file = path
            with os.fdopen(descriptor, "wb") as output:
                output.write(pdf)
            cursor.execute(
                FILE_INSERT,
                (
                    file["id"],
                    file["storage_key"],
                    file["filename"],
                    len(pdf),
                    digest,
                    created,
                ),
            )
            for paper in papers:
                linked = paper["with_pdf"]
                cursor.execute(
                    PAPER_INSERT,
                    (
                        paper["id"],
                        paper["paper_title"],
                        file["id"] if linked else None,
                        digest if linked else None,
                        created,
                        created,
                    ),
                )
        connection.commit()
        return {"status": "ok"}
    except Exception:
        connection.rollback()
        if created_file is not None:
            created_file.unlink()
        raise


def _iso(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ToolError("INVALID_DATABASE_ROW")
    return value.astimezone(timezone.utc).isoformat()


def _file_bytes(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > 8 * 1024 * 1024:
            raise ToolError("INVALID_SAMPLE_FILE")
        return source.read(8 * 1024 * 1024 + 1)


def readback(connection, storage: Path, fixture: dict) -> dict:
    """独立 SELECT 与读盘后对照样本；只有实际值进入指纹。"""
    if type(fixture) is dict and fixture.get('fixture_set') == 'papers-read-v2':
        from .read_seed import readback as readback_read
        return readback_read(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') == 'stage1-rpc-v1':
        from .rpc_seed import readback as readback_rpc
        return readback_rpc(connection, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') in QUESTIONS_PROFILES:
        from .questions_seed import readback as readback_questions
        return readback_questions(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') in REVIEW_PROFILES:
        from .review_seed import readback as readback_review
        return readback_review(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') in POLICY_PROFILES:
        from .policy_seed import readback as readback_policy
        return readback_policy(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') == 'stage2-assets-v1':
        from .assets_seed import readback as readback_assets
        return readback_assets(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') == 'stage2-delete-v1':
        from .deletion_seed import readback as readback_deletion
        return readback_deletion(connection, storage, fixture)
    if type(fixture) is dict and fixture.get('fixture_set') == 'stage2-zjw-review-v1':
        from .zjw_review_seed import readback as readback_zjw
        return readback_zjw(connection, storage, fixture)
    file_fixture, paper_fixtures, created = _fixture(fixture)
    pdf = build_pdf()
    expected_hash = hashlib.sha256(pdf).hexdigest()
    with connection.cursor() as cursor:
        _check_database(cursor)
        cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        heads = [row[0] for row in cursor.fetchall()]
        if (
            not heads
            or any(type(head) is not str or not head for head in heads)
            or len(set(heads)) != len(heads)
        ):
            raise ToolError("INVALID_SCHEMA_HEADS")
        cursor.execute("""SELECT id, storage_key, original_filename, mime_type, size_bytes,
                       sha256, file_type, created_at FROM files ORDER BY id""")
        files = [
            dict(
                zip(
                    (
                        "id",
                        "storage_key",
                        "original_filename",
                        "mime_type",
                        "size_bytes",
                        "sha256",
                        "file_type",
                        "created_at",
                    ),
                    row,
                )
            )
            for row in cursor.fetchall()
        ]
        cursor.execute("""SELECT id, paper_title, source_provider, subject, standard_file_id,
                       content_hash, version, created_at, updated_at, source_external_id,
                       source_url, canonical_url, source_title, original_filename, stage, grade,
                       semester, exam_year, region, exam_type, current_result_job_id,
                       created_by_job_id FROM papers ORDER BY id""")
        paper_keys = (
            "id",
            "paper_title",
            "source_provider",
            "subject",
            "standard_file_id",
            "content_hash",
            "version",
            "created_at",
            "updated_at",
            "source_external_id",
            "source_url",
            "canonical_url",
            "source_title",
            "original_filename",
            "stage",
            "grade",
            "semester",
            "exam_year",
            "region",
            "exam_type",
            "current_result_job_id",
            "created_by_job_id",
        )
        papers = [dict(zip(paper_keys, row)) for row in cursor.fetchall()]
        cursor.execute("""SELECT purpose, mode, generation, corpus_revision, active_binding_id,
                       updated_by FROM model_purpose_controls ORDER BY purpose""")
        controls = [
            dict(
                zip(
                    (
                        "purpose",
                        "mode",
                        "generation",
                        "corpus_revision",
                        "active_binding_id",
                        "updated_by",
                    ),
                    row,
                )
            )
            for row in cursor.fetchall()
        ]
        counts = {}
        for table in ("import_jobs", "audit_events", "model_providers"):
            cursor.execute(f"SELECT COUNT(*) FROM {table}")
            counts[table] = cursor.fetchone()[0]
    if any(value != 0 for value in counts.values()):
        raise ToolError("DATABASE_NOT_EMPTY")
    if len(files) != 1 or len(papers) != 2:
        raise ToolError("SAMPLE_MISMATCH")
    actual_file = files[0]
    if (
        str(actual_file["id"]) != file_fixture["id"]
        or actual_file["storage_key"] != file_fixture["storage_key"]
        or actual_file["original_filename"] != file_fixture["filename"]
        or actual_file["mime_type"] != "application/pdf"
        or actual_file["file_type"] != "standard_pdf"
        or type(actual_file["size_bytes"]) is not int
        or actual_file["size_bytes"] != len(pdf)
        or actual_file["sha256"] != expected_hash
        or _iso(actual_file["created_at"]) != _iso(created)
    ):
        raise ToolError("SAMPLE_MISMATCH")
    actual_file["id"] = str(actual_file["id"])
    actual_file["created_at"] = _iso(actual_file["created_at"])
    for expected, actual in zip(paper_fixtures, papers):
        linked = expected["with_pdf"]
        if (
            str(actual["id"]) != expected["id"]
            or actual["paper_title"] != expected["paper_title"]
            or actual["source_provider"] != "local_upload"
            or actual["subject"] != "math"
            or (
                str(actual["standard_file_id"])
                if actual["standard_file_id"] is not None
                else None
            )
            != (file_fixture["id"] if linked else None)
            or actual["content_hash"] != (expected_hash if linked else None)
            or type(actual["version"]) is not int
            or actual["version"] != 1
            or _iso(actual["created_at"]) != _iso(created)
            or _iso(actual["updated_at"]) != _iso(created)
            or any(actual[key] is not None for key in paper_keys[9:])
        ):
            raise ToolError("SAMPLE_MISMATCH")
        actual["id"] = str(actual["id"])
        actual["standard_file_id"] = str(actual["standard_file_id"]) if linked else None
        actual["created_at"] = _iso(actual["created_at"])
        actual["updated_at"] = _iso(actual["updated_at"])
    if [row["purpose"] for row in controls] != sorted(
        ("question_embedding", "llm_analyzer", "llm_auditor", "mineru_ocr")
    ) or any(
        row["mode"] != "legacy"
        or type(row["generation"]) is not int
        or row["generation"] < 0
        or type(row["corpus_revision"]) is not int
        or row["corpus_revision"] < 0
        or row["active_binding_id"] is not None
        or row["updated_by"] is not None
        for row in controls
    ):
        raise ToolError("INVALID_MODEL_CONTROLS")
    try:
        disk_bytes = _file_bytes(_location(storage, actual_file["storage_key"]))
    except OSError:
        raise ToolError("INVALID_SAMPLE_FILE") from None
    disk_hash = hashlib.sha256(disk_bytes).hexdigest()
    if (
        len(disk_bytes) != actual_file["size_bytes"]
        or disk_hash != actual_file["sha256"]
        or disk_bytes != pdf
    ):
        raise ToolError("SAMPLE_MISMATCH")
    file_fact = {
        "storage_key": actual_file["storage_key"],
        "size_bytes": len(disk_bytes),
        "sha256": disk_hash,
    }
    # 不将 fixture 输入、凭据、容器时刻或控制行自动 updated_at 写入指纹。
    facts = {
        "files": files,
        "papers": papers,
        "model_purpose_controls": controls,
        "file": file_fact,
    }
    fingerprint = hashlib.sha256(canonical_bytes(facts)).hexdigest()
    return {
        "schema_heads": heads,
        "fixture_sha256": fingerprint,
        "readback": {**facts, "counts": counts},
    }


def main(argv: list[str] | None = None) -> int:
    """按 seed/readback 与 profile 参数载入夹具并执行，失败只输出固定错误码并返回 2。"""
    args = sys.argv[1:] if argv is None else argv
    profiles = ("papers-read-v2", "stage1-rpc-v1", *QUESTIONS_PROFILES,
                *POLICY_PROFILES, *REVIEW_PROFILES)
    allowed = [["seed"], ["readback"]] + [[command, profile] for profile in profiles
                                          for command in ("seed", "readback")]
    if args not in allowed:
        sys.stderr.write('{"error":{"code":"INVALID_ARGUMENTS"}}\n')
        return 2
    connection = None
    try:
        if os.environ.get("PGDATABASE") != DATABASE:
            raise ToolError("WRONG_DATABASE")
        name = ("papers.json" if len(args) == 1
                else FIXTURE_FILES.get(args[1], args[1] + ".json"))
        fixture_path = Path(__file__).resolve().parent / "fixtures" / name
        fixture = loads_strict(fixture_path.read_bytes())
        # 唯一允许导入后端驱动的位置；宿主单测 import 不需要数据库驱动。
        import psycopg2

        connection = psycopg2.connect(
            host=os.environ["PGHOST"],
            port=os.environ["PGPORT"],
            dbname=os.environ["PGDATABASE"],
            user=os.environ["PGUSER"],
            password=os.environ["PGPASSWORD"],
        )
        output = (seed if args[0] == "seed" else readback)(
            connection, Path("/workspace/backend/storage"), fixture
        )
        sys.stdout.write(json.dumps(output, ensure_ascii=False, sort_keys=True) + "\n")
        return 0
    except Exception as exc:
        code = exc.code if isinstance(exc, ToolError) else "SEED_ENVIRONMENT_ERROR"
        sys.stderr.write(json.dumps({"error": {"code": code}}) + "\n")
        return 2
    finally:
        if connection is not None:
            connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
