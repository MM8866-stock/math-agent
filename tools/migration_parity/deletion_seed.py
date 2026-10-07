"""S2-07 试卷删除样本：三张试卷，其中乙的产物被保留题引用，用来测批删的部分提交。"""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from tools.migration_parity.fixtures.build_png import build_png
from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.model import ToolError

PROFILE = "stage2-delete-v1"
FIXTURE_FILES = {PROFILE: "stage2-delete.json"}
EMPTY_TABLES = ("files", "import_batches", "import_jobs", "papers", "questions",
                "paper_questions", "question_figure_references", "processing_artifacts",
                "audit_events")
RESET_TABLES = tuple(dict.fromkeys(EMPTY_TABLES + ("question_embeddings", "question_candidates")))
CREATED = datetime(2026, 1, 1, tzinfo=timezone.utc)

BATCH_INSERT = ("INSERT INTO import_batches(id,created_by,source,input_payload,created_at,updated_at)"
                " VALUES (%s,%s,%s,'{}',%s,%s)")
PAPER_INSERT = ("INSERT INTO papers(id,paper_title,source_provider,subject,standard_file_id,"
                "content_hash,version,created_at,updated_at) VALUES (%s,%s,'local_upload','math',"
                "NULL,NULL,1,%s,%s)")
JOB_INSERT = ("INSERT INTO import_jobs(id,batch_id,paper_id,job_type,status,current_stage,progress,"
              "created_at,updated_at) VALUES (%s,%s,%s,'initial_import',%s,%s,1.0,%s,%s)")
POINTER_UPDATE = "UPDATE papers SET current_result_job_id=%s, created_by_job_id=%s WHERE id=%s"
QUESTION_INSERT = ("INSERT INTO questions(id,question_type,stem_text,content_fingerprint,subject,"
                   "quality_status,version,created_at,updated_at,created_by_job_id)"
                   " VALUES (%s,'subjective',%s,%s,'math','active',1,%s,%s,%s)")
RELATION_INSERT = ("INSERT INTO paper_questions(id,paper_id,question_id,source_order,question_no,"
                   "linked_by_job_id,created_at) VALUES (%s,%s,%s,%s,'1',%s,%s)")
FILE_INSERT = ("INSERT INTO files(id,storage_key,original_filename,mime_type,size_bytes,sha256,"
               "file_type,created_at) VALUES (%s,%s,%s,'image/png',%s,%s,'question_figure',%s)")
ARTIFACT_INSERT = ("INSERT INTO processing_artifacts(id,import_job_id,file_id,stage,artifact_type,"
                   "artifact_version,checksum,metadata,created_at)"
                   " VALUES (%s,%s,%s,'cropping_questions',%s,'1',%s,NULL,%s)")
REFERENCE_INSERT = ("INSERT INTO question_figure_references(question_id,position,artifact_id,path,role)"
                    " VALUES (%s,0,%s,%s,'stem')")


def fixture(profile: str = PROFILE) -> dict:
    """读取固定夹具 JSON。"""
    if profile not in FIXTURE_FILES:
        raise ToolError("INVALID_FIXTURE")
    return json.loads((Path(__file__).parent / "fixtures" / FIXTURE_FILES[profile]).read_text("utf-8"))


def checked(value, profile: str = PROFILE) -> dict:
    """只接受与版本化文件逐字节一致的样本。"""
    if type(value) is not dict or value.get("fixture_set") != profile:
        raise ToolError("INVALID_FIXTURE")
    expected = fixture(profile)
    if canonical_bytes(value) != canonical_bytes(expected):
        raise ToolError("INVALID_FIXTURE")
    if len(expected["papers"]) != 3 or len(expected["image_files"]) != 3:
        raise ToolError("INVALID_FIXTURE")
    return expected


def _location(storage: Path, key: str) -> Path:
    """在专属 storage 内解析相对 key；拒绝越界与已存在目标。"""
    storage = Path(storage).absolute()
    parts = PurePosixPath(key).parts
    if len(parts) != 2 or ".." in parts or not storage.is_dir() or storage.resolve() != storage:
        raise ToolError("UNSAFE_STORAGE_PATH")
    root = storage.resolve()
    parent = root / parts[0]
    parent.mkdir(mode=0o700, exist_ok=True)
    if parent.is_symlink() or parent.resolve() != root / parts[0] or not parent.is_dir():
        raise ToolError("UNSAFE_STORAGE_PATH")
    return parent / parts[1]


def seed(connection, storage: Path, value) -> dict:
    """写入三张试卷、任务、题目、关联、产物与题图引用；乙的产物被共享题引用。"""
    data = checked(value)
    created_files = []
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            for table in EMPTY_TABLES:
                cursor.execute(f"SELECT COUNT(*) FROM {table}")
                if cursor.fetchone() != (0,):
                    raise ToolError("DATABASE_NOT_EMPTY")
            batch = data["import_batch"]
            cursor.execute(BATCH_INSERT, (batch["id"], batch["created_by"], batch["source"],
                                          CREATED, CREATED))
            digests = {}
            for item in data["image_files"]:
                raw = build_png(item["png"]["width"], item["png"]["height"], tuple(item["png"]["rgb"]))
                digest = hashlib.sha256(raw).hexdigest()
                digests[item["id"]] = digest
                path = _location(Path(storage), item["storage_key"])
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                descriptor = os.open(path, flags, 0o600)
                created_files.append(path)
                with os.fdopen(descriptor, "wb") as output:
                    output.write(raw)
                cursor.execute(FILE_INSERT, (item["id"], item["storage_key"], item["filename"],
                                             len(raw), digest, CREATED))
            for paper in data["papers"]:
                job, question = paper["job"], paper["question"]
                artifact = paper["artifact"]
                cursor.execute(PAPER_INSERT, (paper["id"], paper["paper_title"], CREATED, CREATED))
                cursor.execute(JOB_INSERT, (job["id"], batch["id"], paper["id"], job["status"],
                                            job["stage"], CREATED, CREATED))
                cursor.execute(POINTER_UPDATE, (job["id"], job["id"], paper["id"]))
                cursor.execute(QUESTION_INSERT, (
                    question["id"], question["stem_text"], "4d" * 32, CREATED, CREATED, job["id"]))
                relation = paper["relation"]
                cursor.execute(RELATION_INSERT, (relation["id"], paper["id"], question["id"],
                                                 relation["source_order"], job["id"], CREATED))
                cursor.execute(ARTIFACT_INSERT, (artifact["id"], job["id"], artifact["file_id"],
                                                 artifact["artifact_type"],
                                                 digests[artifact["file_id"]], CREATED))
            shared = data["shared_question"]
            cursor.execute(QUESTION_INSERT, (shared["id"], shared["stem_text"], "4e" * 32,
                                             CREATED, CREATED,
                                             data["papers"][1]["job"]["id"]))
            by_paper = {paper["id"]: paper["job"]["id"] for paper in data["papers"]}
            for index, paper_id in enumerate(shared["paper_ids"]):
                # 每条关联挂到**它自己那张试卷**的任务上：否则产物引用保护会把它误判为
                # 「随本次删除一起消失」，而外键其实还挡着。
                cursor.execute(RELATION_INSERT, (
                    f"40000000-0000-0000-0000-0000000004{10 + index:02d}", paper_id, shared["id"],
                    index + 2, by_paper[paper_id], CREATED))
            reference = shared["reference"]
            cursor.execute(REFERENCE_INSERT, (shared["id"], reference["artifact_id"],
                                              "uploads/del-b.png"))
        connection.commit()
        return {"status": "ok"}
    except Exception:
        connection.rollback()
        for path in created_files:
            try:
                path.unlink()
            except OSError:
                pass
        raise


def readback(connection, storage: Path, value) -> dict:
    """独立读回试卷、任务、题目、关联、产物与题图引用，并给出唯一 schema head。"""
    checked(value)
    with connection.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        heads = [row[0] for row in cursor.fetchall()]
        if not heads or len(set(heads)) != len(heads):
            raise ToolError("INVALID_SCHEMA_HEADS")
        cursor.execute("SELECT id::text FROM papers ORDER BY id::text")
        papers = [row[0] for row in cursor.fetchall()]
        cursor.execute("SELECT id::text, status::text FROM import_jobs ORDER BY id::text")
        jobs = [list(row) for row in cursor.fetchall()]
        cursor.execute("SELECT id::text FROM questions ORDER BY id::text")
        questions = [row[0] for row in cursor.fetchall()]
        cursor.execute("SELECT id::text FROM paper_questions ORDER BY id::text")
        relations = [row[0] for row in cursor.fetchall()]
        cursor.execute("SELECT id::text FROM processing_artifacts ORDER BY id::text")
        artifacts = [row[0] for row in cursor.fetchall()]
        cursor.execute("SELECT question_id::text, artifact_id::text FROM question_figure_references")
        references = [list(row) for row in cursor.fetchall()]
        cursor.execute("SELECT id::text, storage_key, sha256 FROM files ORDER BY id::text")
        files = [list(row) for row in cursor.fetchall()]
    if len(papers) != 3 or len(questions) != 4 or len(artifacts) != 3 or len(references) != 1:
        raise ToolError("INVALID_DATABASE_ROW")
    for row in files:
        raw = (Path(storage) / row[1]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != row[2]:
            raise ToolError("INVALID_DATABASE_ROW")
    facts = {"papers": papers, "jobs": jobs, "questions": questions, "relations": relations,
             "artifacts": artifacts, "references": references, "files": files}
    return {"schema_heads": heads,
            "fixture_sha256": hashlib.sha256(canonical_bytes(facts)).hexdigest(),
            "readback": facts}
