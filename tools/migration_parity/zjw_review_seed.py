"""J2-3 组卷网逐题候选样本：带 zjw_questions 材料包与 zjw_question_image 片段产物。

组卷网片段不是从 bundle 取字节，而是按 `part.image_artifact_id` 查产物行，因此夹具必须为
每个片段建一行文件加一行产物，并把 question_key / part_id / bundle_hash 写进产物 metadata。
"""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from tools.migration_parity.fixtures.build_png import build_png
from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.model import ToolError

PROFILE = "stage2-zjw-review-v1"
FIXTURE_FILES = {PROFILE: "stage2-zjw-review.json"}
EMPTY_TABLES = ("files", "import_batches", "import_jobs", "papers", "questions",
                "paper_questions", "question_figure_references", "processing_artifacts",
                "audit_events", "question_candidates")
RESET_TABLES = tuple(dict.fromkeys(EMPTY_TABLES + ("question_embeddings",)))
CREATED = datetime(2026, 1, 1, tzinfo=timezone.utc)

BATCH_INSERT = ("INSERT INTO import_batches(id,created_by,source,input_payload,created_at,updated_at)"
                " VALUES (%s,%s,%s,'{}',%s,%s)")
PAPER_INSERT = ("INSERT INTO papers(id,paper_title,source_provider,subject,standard_file_id,"
                "content_hash,version,created_at,updated_at) VALUES (%s,%s,'zjw','math',NULL,NULL,1,"
                "%s,%s)")
JOB_INSERT = ("INSERT INTO import_jobs(id,batch_id,paper_id,job_type,status,current_stage,progress,"
              "stage_inputs,stage_states,stage_outputs,created_at,updated_at)"
              " VALUES (%s,%s,%s,%s,%s,%s,1.0,CAST(%s AS jsonb),CAST(%s AS jsonb),"
              "CAST(%s AS jsonb),%s,%s)")
POINTER_UPDATE = "UPDATE papers SET current_result_job_id=%s, created_by_job_id=%s WHERE id=%s"
FILE_INSERT = ("INSERT INTO files(id,storage_key,original_filename,mime_type,size_bytes,sha256,"
               "file_type,created_at) VALUES (%s,%s,%s,'image/png',%s,%s,'zjw_question_image',%s)")
ARTIFACT_INSERT = ("INSERT INTO processing_artifacts(id,import_job_id,file_id,stage,artifact_type,"
                   "artifact_version,checksum,metadata,created_at)"
                   " VALUES (%s,%s,%s,'extracting_questions','zjw_question_image',%s,%s,"
                   "CAST(%s AS jsonb),%s)")
QUESTION_INSERT = ("INSERT INTO questions(id,question_type,stem_text,content_fingerprint,subject,"
                   "quality_status,version,created_at,updated_at,created_by_job_id)"
                   " VALUES (%s,'subjective',%s,%s,'math','active',1,%s,%s,%s)")
CANDIDATE_INSERT = ("INSERT INTO question_candidates(id,import_job_id,source_order,question_no,"
                    "question_type,stem_text,answer_text,solution_text,content_fingerprint,"
                    "split_evidence,status,version,created_at,updated_at)"
                    " VALUES (%s,%s,%s,'1',%s,%s,%s,%s,%s,CAST(%s AS jsonb),%s,1,%s,%s)")


def fixture(profile: str = PROFILE) -> dict:
    """读取固定夹具 JSON。"""
    if profile not in FIXTURE_FILES:
        raise ToolError("INVALID_FIXTURE")
    return json.loads((Path(__file__).parent / "fixtures" / FIXTURE_FILES[profile]).read_text("utf-8"))


def checked(value, profile: str = PROFILE) -> dict:
    """只接受与版本化文件逐字节一致的样本，并校验 bundle 与片段摘要自洽。"""
    if type(value) is not dict or value.get("fixture_set") != profile:
        raise ToolError("INVALID_FIXTURE")
    expected = fixture(profile)
    if canonical_bytes(value) != canonical_bytes(expected):
        raise ToolError("INVALID_FIXTURE")
    bundle = expected["bundle"]
    if (bundle.get("source_type") != "zjw_question" or len(bundle.get("parts", [])) != 2
            or len(expected["parts"]) != 2 or len(expected.get("candidates", [])) != 4):
        raise ToolError("INVALID_FIXTURE")
    for item in expected["parts"]:
        part = next((p for p in bundle["parts"] if p["part_id"] == item["part_id"]), None)
        raw = build_png(item["png"]["width"], item["png"]["height"], tuple(item["png"]["rgb"]))
        if part is None or hashlib.sha256(raw).hexdigest() != part["image_sha256"]:
            raise ToolError("INVALID_FIXTURE")
    return expected


def _location(storage: Path, key: str) -> Path:
    """在专属 storage 内解析相对 key；拒绝越界。"""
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
    """写入组卷网任务、材料包、片段文件与产物、以及待审候选。"""
    data = checked(value)
    created_files = []
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            for table in EMPTY_TABLES:
                cursor.execute(f"SELECT COUNT(*) FROM {table}")
                if cursor.fetchone() != (0,):
                    raise ToolError("DATABASE_NOT_EMPTY")
            batch, paper, job = data["import_batch"], data["paper"], data["job"]
            bundle = data["bundle"]
            cursor.execute(BATCH_INSERT, (batch["id"], batch["created_by"], batch["source"],
                                          CREATED, CREATED))
            cursor.execute(PAPER_INSERT, (paper["id"], paper["paper_title"], CREATED, CREATED))
            stage_inputs = {"pipeline_version": job["pipeline_version"]}
            stage_states = {"extracting_questions": {"status": "succeeded"}}
            stage_outputs = {
                "zjw_questions": {"questions": {data["question_key"]: {"bundle": bundle}}}}
            cursor.execute(JOB_INSERT, (job["id"], batch["id"], paper["id"], job["job_type"],
                                        job["status"], job["stage"],
                                        json.dumps(stage_inputs), json.dumps(stage_states),
                                        json.dumps(stage_outputs), CREATED, CREATED))
            cursor.execute(POINTER_UPDATE, (job["id"], job["id"], paper["id"]))
            for ordinal, item in enumerate(data["parts"], 1):
                raw = build_png(item["png"]["width"], item["png"]["height"],
                                tuple(item["png"]["rgb"]))
                digest = hashlib.sha256(raw).hexdigest()
                path = _location(Path(storage), item["storage_key"])
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                descriptor = os.open(path, flags, 0o600)
                created_files.append(path)
                with os.fdopen(descriptor, "wb") as output:
                    output.write(raw)
                cursor.execute(FILE_INSERT, (item["file_id"], item["storage_key"], item["filename"],
                                             len(raw), digest, CREATED))
                metadata = {"question_key": bundle["question_key"], "part_id": item["part_id"],
                            "bundle_hash": bundle["bundle_hash"]}
                # 产物对 (job, type, version) 唯一：同一任务的多个片段必须用不同版本号。
                cursor.execute(ARTIFACT_INSERT, (item["artifact_id"], job["id"], item["file_id"],
                                                 str(ordinal), digest, json.dumps(metadata),
                                                 CREATED))
            evidence = {"pipeline_version": job["pipeline_version"],
                        "question_key": bundle["question_key"],
                        "bundle_hash": bundle["bundle_hash"],
                        "materials": {"image_sha256": [p["image_sha256"] for p in bundle["parts"]]}}
            # 四个候选各供一条写路径用例：共用会让先跑的用例改掉状态，后跑的就失败。
            for ordinal, candidate in enumerate(data["candidates"], 1):
                cursor.execute(CANDIDATE_INSERT, (
                    candidate["id"], job["id"], ordinal, candidate["question_type"],
                    candidate["stem_text"], candidate["answer_text"], candidate["solution_text"],
                    "5a" * 32, json.dumps(evidence), candidate["status"], CREATED, CREATED))
            formal = data["formal_question"]
            cursor.execute(QUESTION_INSERT, (formal["id"], formal["stem_text"], "5b" * 32,
                                             CREATED, CREATED, job["id"]))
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
    """独立读回任务、候选、产物与磁盘字节，并给出唯一 schema head。"""
    checked(value)
    with connection.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        heads = [row[0] for row in cursor.fetchall()]
        if not heads or len(set(heads)) != len(heads):
            raise ToolError("INVALID_SCHEMA_HEADS")
        cursor.execute("SELECT id::text, stage_inputs->>'pipeline_version',"
                       " stage_outputs->'zjw_questions'->'questions'->%(key)s->'bundle'->>'bundle_hash'"
                       " FROM import_jobs", {"key": value["question_key"]})
        jobs = [list(row) for row in cursor.fetchall()]
        cursor.execute("SELECT id::text, status::text, split_evidence->>'bundle_hash'"
                       " FROM question_candidates ORDER BY id::text")
        candidates = [list(row) for row in cursor.fetchall()]
        cursor.execute("SELECT id::text, artifact_type, checksum, metadata->>'part_id',"
                       " metadata->>'bundle_hash' FROM processing_artifacts ORDER BY id::text")
        artifacts = [list(row) for row in cursor.fetchall()]
        cursor.execute("SELECT id::text, storage_key, sha256 FROM files ORDER BY id::text")
        files = [list(row) for row in cursor.fetchall()]
    if len(jobs) != 1 or len(candidates) != 4 or len(artifacts) != 2:
        raise ToolError("INVALID_DATABASE_ROW")
    for row in files:
        raw = (Path(storage) / row[1]).read_bytes()
        if hashlib.sha256(raw).hexdigest() != row[2]:
            raise ToolError("INVALID_DATABASE_ROW")
    facts = {"jobs": jobs, "candidates": candidates, "artifacts": artifacts, "files": files}
    return {"schema_heads": heads,
            "fixture_sha256": hashlib.sha256(canonical_bytes(facts)).hexdigest(),
            "readback": facts}
