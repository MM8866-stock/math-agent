"""S2-08 资产读取样本：固定题图产物与其文件字节，独立于其他 profile。

题图读取要求 `processing_artifacts.file_id` 指向 `image/*` 的文件行，并且 `question_figure` 分支还要求
`checksum == files.sha256`、实读字节摘要一致、`size_bytes == len(raw)`。因此字节不能写死在 JSON 里：
本模块按夹具给出的尺寸与颜色生成 PNG，再由它自己算出摘要与长度写库，读回时重新计算比对。
"""

import hashlib
import json
import os
import stat
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from tools.migration_parity.fixtures.build_image_pdf import build_image_pdf
from tools.migration_parity.fixtures.build_pdf import build_pdf
from tools.migration_parity.fixtures.build_png import build_png
from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.model import ToolError

PROFILE = "stage2-assets-v1"
FIXTURE_FILES = {PROFILE: "stage2-assets.json"}
EMPTY_TABLES = ("files", "import_batches", "import_jobs", "papers", "questions", "paper_questions",
                "question_figure_references", "processing_artifacts", "audit_events")
SIDE_EFFECT_TABLES = ("question_embeddings", "question_candidates")
RESET_TABLES = tuple(dict.fromkeys(EMPTY_TABLES + SIDE_EFFECT_TABLES))

CREATED = datetime(2026, 1, 1, tzinfo=timezone.utc)
BATCH_INSERT = ("INSERT INTO import_batches(id,created_by,source,input_payload,created_at,updated_at) "
                "VALUES (%s,%s,%s,'{}',%s,%s)")
PAPER_INSERT = ("INSERT INTO papers(id,paper_title,source_provider,subject,standard_file_id,content_hash,"
                "version,created_at,updated_at,exam_year,region,exam_type) "
                "VALUES (%s,%s,'local_upload','math',NULL,NULL,1,%s,%s,%s,%s,%s)")
JOB_INSERT = ("INSERT INTO import_jobs(id,batch_id,paper_id,job_type,status,current_stage,progress,"
              "created_at,updated_at,started_at,finished_at) VALUES (%s,%s,%s,%s,%s,%s,1.0,%s,%s,%s,%s)")
POINTER_UPDATE = "UPDATE papers SET current_result_job_id=%s, created_by_job_id=%s WHERE id=%s"
STAGE_STATE_UPDATE = ("UPDATE import_jobs SET stage_inputs=CAST(%s AS jsonb),"
                      " stage_outputs=CAST(%s AS jsonb) WHERE id=%s")
QUESTION_INSERT = ("INSERT INTO questions(id,question_type,stem_text,options_json,answer_text,"
                   "solution_text,formulas,figures,content_fingerprint,subject,stage,grade,"
                   "knowledge_points,difficulty_score,difficulty_label,quality_status,version,"
                   "created_at,updated_at,created_by_job_id) "
                   "VALUES (%s,%s,%s,NULL,%s,%s,NULL,NULL,%s,'math',NULL,NULL,NULL,NULL,NULL,"
                   "%s,%s,%s,%s,%s)")
RELATION_INSERT = ("INSERT INTO paper_questions(id,paper_id,question_id,source_order,question_no,"
                   "linked_by_job_id,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s)")
FILE_INSERT = ("INSERT INTO files (id, storage_key, original_filename, mime_type, size_bytes, sha256,"
               " file_type, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)")
ARTIFACT_INSERT = ("INSERT INTO processing_artifacts(id,import_job_id,file_id,stage,artifact_type,"
                   "artifact_version,checksum,metadata,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)")
REFERENCE_INSERT = ("INSERT INTO question_figure_references(question_id,position,artifact_id,path,role) "
                    "VALUES (%s,%s,%s,%s,%s)")
# 候选只写本切片读得到的列：figures 里的 artifact_id 必须指向同一个 job 的产物。
CANDIDATE_INSERT = ("INSERT INTO question_candidates(id,import_job_id,source_order,question_no,"
                    "question_type,stem_text,figures,split_evidence,content_fingerprint,status,"
                    "version,created_at,updated_at)"
                    " VALUES (%s,%s,%s,%s,%s,%s,%s,CAST(%s AS jsonb),%s,%s,%s,%s,%s)")

# 题目指纹只求稳定；本切片不涉及指纹语义。
FINGERPRINTS = ("2a" * 32, "2b" * 32)


def fixture(profile: str = PROFILE) -> dict:
    """读取固定夹具 JSON。"""
    if profile not in FIXTURE_FILES:
        raise ToolError("INVALID_FIXTURE")
    path = Path(__file__).parent / "fixtures" / FIXTURE_FILES[profile]
    return json.loads(path.read_text(encoding="utf-8"))


def checked(value, profile: str = PROFILE) -> dict:
    """只接受与版本化文件逐字节一致的样本，并返回本模块自己的解析结果。"""
    if type(value) is not dict or profile not in FIXTURE_FILES:
        raise ToolError("INVALID_FIXTURE")
    if value.get("fixture_set") != profile:
        raise ToolError("INVALID_FIXTURE")
    try:
        same = canonical_bytes(value) == canonical_bytes(fixture(profile))
    except ToolError:
        raise ToolError("INVALID_FIXTURE") from None
    if not same:
        raise ToolError("INVALID_FIXTURE")
    expected = fixture(profile)
    _validate(expected)
    return expected


def _uuid(value) -> str:
    import uuid as uuid_module

    try:
        return str(uuid_module.UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise ToolError("INVALID_FIXTURE") from None


def _validate(value: dict) -> None:
    """结构、ID 前缀与引用一致性；任何不符都拒绝，不做部分修补。"""
    expected_keys = {"fixture_set", "created_at", "import_batch", "job", "papers", "questions",
                     "image_files", "artifacts", "figure_references", "candidates", "bundle"}
    if set(value) != expected_keys:
        raise ToolError("INVALID_FIXTURE")
    try:
        if datetime.fromisoformat(value["created_at"]).astimezone(timezone.utc) != CREATED:
            raise ValueError
        questions = [_uuid(item["id"]) for item in value["questions"]]
        if len(questions) != 2 or len(set(questions)) != 2:
            raise ValueError
        if any(not item["id"].startswith("30000000-") for item in value["questions"]):
            raise ValueError
        files = {}
        for item in value["image_files"]:
            # 字节来源三选一：生成 PNG、固定 PDF，或字面文本。
            if set(item) - {"png", "pdf", "content"} != {"id", "storage_key", "filename"}:
                raise ValueError
            # 逐题 PDF 需要 png 提供像素参数，因此允许 pdf 与 png 同时出现。
            if item.get("pdf") == "image":
                if set(item) != {"id", "storage_key", "filename", "pdf", "png"}:
                    raise ValueError
            elif len({"png", "pdf", "content"} & set(item)) != 1:
                raise ValueError
            if not item["id"].startswith("10000000-") or item["storage_key"] in files:
                raise ValueError
            parts = PurePosixPath(item["storage_key"]).parts
            if len(parts) != 2 or ".." in parts or item["storage_key"].startswith("/"):
                raise ValueError
            files[_uuid(item["id"])] = item
        artifacts = {}
        for item in value["artifacts"]:
            if set(item) - {"checksum", "file_type"} != {"id", "file", "artifact_type",
                                                         "artifact_version", "stage", "metadata"}:
                raise ValueError
            if not item["id"].startswith("70000000-") or _uuid(item["file"]) not in files:
                raise ValueError
            if item["artifact_type"] not in {
                    "mineru_image", "question_figure", "question_crop_preview",
                    "question_crop_pdf", "mineru_raw_json", "mineru_content_list",
                    "standard_pdf", "question_source_bundle"}:
                raise ValueError
            if item["artifact_type"] == "question_figure":
                # 只要求来源类型合法；其余元数据与 checksum 正是要被拒绝路径覆盖的变量，
                # 校验器不能把它们当成必填而把反例夹具挡在门外。
                metadata = item["metadata"]
                if (type(metadata) is not dict
                        or metadata.get("derived_from") not in {"confirmed_part_png", "zjw_content_asset"}):
                    raise ValueError
                if "checksum" in item and (type(item["checksum"]) is not str
                                           or len(item["checksum"]) != 64):
                    raise ValueError
            artifacts[_uuid(item["id"])] = item
        if len(artifacts) != 12:
            raise ValueError
        for candidate in value["candidates"]:
            if set(candidate) != {"id", "import_job_id", "source_order", "question_no",
                                  "question_type", "stem_text", "figures",
                                  "content_fingerprint", "status", "version",
                                  "split_evidence"}:
                raise ValueError
            if not candidate["id"].startswith("80000000-"):
                raise ValueError
            if _uuid(candidate["import_job_id"]) != _uuid(value["job"]["id"]):
                raise ValueError
            if type(candidate["figures"]) is not list or not candidate["figures"]:
                raise ValueError
            # 候选配图必须指向同一 job 的产物，否则可见性判定在 Python 侧直接 404。
            evidence = candidate["split_evidence"]
            # 候选的来源材料读取要先按 question_key + bundle_hash 定位材料包。
            if (type(evidence) is not dict
                    or evidence.get("question_key") != value["bundle"].get("question_key")
                    or evidence.get("bundle_hash") != value["bundle"].get("bundle_hash")):
                raise ValueError
            for figure in candidate["figures"]:
                if set(figure) != {"artifact_id", "path"}:
                    raise ValueError
                artifact = artifacts.get(_uuid(figure["artifact_id"]))
                if artifact is None or _uuid(artifact["file"]) not in files:
                    raise ValueError
        referenced = []
        for item in value["figure_references"]:
            if set(item) != {"question_id", "position", "artifact_id", "path", "role"}:
                raise ValueError
            if _uuid(item["question_id"]) not in questions or _uuid(item["artifact_id"]) not in artifacts:
                raise ValueError
            referenced.append(_uuid(item["question_id"]))
        # 第二题必须完全没有配图引用，否则「未关联 → 404」这条用例不成立。
        if questions[1] in referenced or questions[0] not in referenced:
            raise ValueError
        paper = value["papers"]
        if _uuid(paper["relation"]["question_id"]) != questions[0]:
            raise ValueError
        job = value["job"]
        if (type(job.get("stage_inputs")) is not dict or type(job.get("stage_outputs")) is not dict
                or type(job["stage_outputs"].get("regions")) is not dict):
            raise ValueError
        bundle = value["bundle"]
        if (type(bundle) is not dict or bundle.get("question_key") != "q-crop-1"
                or bundle.get("schema_version") != "question-source-bundle-v1"
                or not isinstance(bundle.get("bundle_hash"), str)
                or len(bundle["bundle_hash"]) != 64):
            raise ValueError
        regions = job["stage_outputs"]["regions"]
        # 冻结的 regions 必须真的装着这份 bundle，且三个修订号一致。
        entry = regions.get("bundles", {}).get("questions", {}).get("q-crop-1")
        # questions[key] 是指向存储 bundle 的产物的条目，不是 bundle 本身。
        if (type(entry) is not dict
                or entry.get("bundle_hash") != bundle.get("bundle_hash")
                or _uuid(entry.get("artifact_id")) not in artifacts
                or regions.get("confirmed_revision") != regions.get("revision")
                or regions["bundles"].get("confirmed_revision") != regions.get("revision")):
            raise ValueError
    except (KeyError, TypeError, ValueError):
        raise ToolError("INVALID_FIXTURE") from None


def _file_bytes(item: dict) -> bytes:
    """按夹具声明的来源生成字节：逐题 PDF、固定 PDF、PNG 或字面文本。"""
    if item.get("pdf") == "image":
        # 必须排在 png 之前：这一项同时带 png（像素参数）与 pdf（容器类型）。
        spec = item["png"]
        return build_image_pdf(spec["width"], spec["height"], tuple(spec["rgb"]))
    if "png" in item:
        spec = item["png"]
        if type(spec) is not dict or set(spec) != {"width", "height", "rgb"}:
            raise ToolError("INVALID_FIXTURE")
        try:
            return build_png(spec["width"], spec["height"], tuple(spec["rgb"]))
        except (TypeError, ValueError):
            raise ToolError("INVALID_FIXTURE") from None
    if "pdf" in item:
        if item["pdf"] != "sample":
            raise ToolError("INVALID_FIXTURE")
        return build_pdf()
    content = item["content"]
    if type(content) is not str:
        raise ToolError("INVALID_FIXTURE")
    return content.encode("utf-8")


def _mime(item: dict) -> str:
    """按字节来源给出 MIME：读校验会核它，不能写死。"""
    if item.get("pdf") == "image":
        # 与 _file_bytes 同一顺序：这一项同时带 png 与 pdf，MIME 由 pdf 决定。
        return "application/pdf"
    if "png" in item:
        return "image/png"
    if "pdf" in item:
        return "application/pdf"
    return "application/json"


def _location(storage: Path, key: str) -> Path:
    """在专属 storage 内解析相对 key；拒绝 symlink、越界与已存在的目标。"""
    storage = Path(storage).absolute()
    parts = PurePosixPath(key).parts
    if len(parts) != 2 or ".." in parts or not storage.is_dir() or storage.resolve() != storage:
        raise ToolError("UNSAFE_STORAGE_PATH")
    root = storage.resolve()
    parent = root / parts[0]
    parent.mkdir(mode=0o700, exist_ok=True)
    if parent.is_symlink() or parent.resolve() != root / parts[0] or not parent.is_dir():
        raise ToolError("UNSAFE_STORAGE_PATH")
    result = parent / parts[1]
    if not result.parent.is_relative_to(root) or result.is_symlink():
        raise ToolError("UNSAFE_STORAGE_PATH")
    return result


def seed(connection, storage: Path, value) -> dict:
    """在空的专属库与专属 storage 中写样本；失败撤销事务并清理本次新建的文件。"""
    fixture_value = checked(value)
    created_files = []
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            for table in EMPTY_TABLES:
                cursor.execute(f"SELECT COUNT(*) FROM {table}")
                if cursor.fetchone() != (0,):
                    raise ToolError("DATABASE_NOT_EMPTY")
            batch, job, paper = fixture_value["import_batch"], fixture_value["job"], fixture_value["papers"]
            cursor.execute(BATCH_INSERT, (batch["id"], batch["created_by"], batch["source"],
                                          CREATED, CREATED))
            # 顺序固定：job 的 paper_id 与 batch_id 都是外键，必须等 papers/import_batches 就位。
            cursor.execute(PAPER_INSERT, (paper["id"], paper["paper_title"], CREATED, CREATED,
                                          paper["exam_year"], paper["region"], paper["exam_type"]))
            cursor.execute(JOB_INSERT, (job["id"], batch["id"], paper["id"], job["job_type"],
                                        job["status"], job["stage"], CREATED, CREATED,
                                        datetime.fromisoformat(job["started_at"]),
                                        datetime.fromisoformat(job["finished_at"])))
            # 逐题确认材料与 MinerU 解析状态都在 stage_outputs 里；bundle 由本地生成器冻结后原样写入。
            cursor.execute(STAGE_STATE_UPDATE, (
                json.dumps(job["stage_inputs"]), json.dumps(job["stage_outputs"]), job["id"]))
            cursor.execute(POINTER_UPDATE, (job["id"], job["id"], paper["id"]))
            for index, question in enumerate(fixture_value["questions"]):
                cursor.execute(QUESTION_INSERT, (
                    question["id"], question["question_type"], question["stem_text"],
                    question["answer_text"], question["solution_text"], FINGERPRINTS[index],
                    question["quality_status"], question["version"], CREATED, CREATED, job["id"]))
            # 关联行同时引用 papers 与 questions，必须等两者都写完之后。
            relation = paper["relation"]
            cursor.execute(RELATION_INSERT, (relation["id"], paper["id"], relation["question_id"],
                                             relation["source_order"], relation["question_no"],
                                             relation["linked_by_job_id"], CREATED))
            # 文件类型由引用它的产物决定；读校验会同时核 artifact_type 与 files.file_type。
            file_types = {}
            for artifact in fixture_value["artifacts"]:
                file_types[artifact["file"]] = artifact.get("file_type", "question_figure")
            digests = {}
            for item in fixture_value["image_files"]:
                raw = _file_bytes(item)
                digest = hashlib.sha256(raw).hexdigest()
                digests[item["id"]] = digest
                path = _location(Path(storage), item["storage_key"])
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                descriptor = os.open(path, flags, 0o600)
                created_files.append(path)
                with os.fdopen(descriptor, "wb") as output:
                    output.write(raw)
                cursor.execute(FILE_INSERT, (item["id"], item["storage_key"], item["filename"],
                                             _mime(item), len(raw), digest, file_types[item["id"]],
                                             CREATED))
            for artifact in fixture_value["artifacts"]:
                # 夹具显式给出 checksum 时照用（用于覆盖「与 files.sha256 不符」的拒绝路径），否则按实际字节
                # 算出。两种产物类型都要算：题图入口不核 mineru 的 checksum，但候选配图入口（reviews-12）
                # 会核，缺了就会在前置校验上直接 409。
                checksum = artifact.get("checksum", digests[artifact["file"]])
                metadata = artifact["metadata"]
                cursor.execute(ARTIFACT_INSERT, (
                    artifact["id"], job["id"], artifact["file"], artifact["stage"],
                    artifact["artifact_type"], artifact["artifact_version"], checksum,
                    json.dumps(metadata) if metadata is not None else None, CREATED))
            for reference in fixture_value["figure_references"]:
                cursor.execute(REFERENCE_INSERT, (
                    reference["question_id"], reference["position"], reference["artifact_id"],
                    reference["path"], reference["role"]))
            for candidate in fixture_value["candidates"]:
                cursor.execute(CANDIDATE_INSERT, (
                    candidate["id"], candidate["import_job_id"], candidate["source_order"],
                    candidate["question_no"], candidate["question_type"], candidate["stem_text"],
                    json.dumps(candidate["figures"]), json.dumps(candidate["split_evidence"]),
                    candidate["content_fingerprint"], candidate["status"], candidate["version"],
                    CREATED, CREATED))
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
    """独立读回文件行、产物行、题图关联、候选与磁盘字节，并给出唯一 schema head。"""
    fixture_value = checked(value)
    with connection.cursor() as cursor:
        cursor.execute("SELECT version_num FROM alembic_version ORDER BY version_num")
        heads = [row[0] for row in cursor.fetchall()]
        if (not heads or any(type(head) is not str or not head for head in heads)
                or len(set(heads)) != len(heads)):
            raise ToolError("INVALID_SCHEMA_HEADS")
        cursor.execute("SELECT id::text, storage_key, original_filename, mime_type, size_bytes, sha256,"
                       " file_type FROM files ORDER BY id::text")
        files = [list(row) for row in cursor.fetchall()]
        cursor.execute("SELECT id::text, file_id::text, artifact_type, artifact_version, stage,"
                       " checksum, metadata::text FROM processing_artifacts ORDER BY id::text")
        artifacts = [list(row) for row in cursor.fetchall()]
        cursor.execute("SELECT question_id::text, position, artifact_id::text, path, role"
                       " FROM question_figure_references ORDER BY question_id::text, position")
        references = [list(row) for row in cursor.fetchall()]
        cursor.execute("SELECT id::text FROM questions ORDER BY id::text")
        questions = [row[0] for row in cursor.fetchall()]
        cursor.execute("SELECT id::text, import_job_id::text, status, version, figures::text"
                       " FROM question_candidates ORDER BY id::text")
        candidates = [list(row) for row in cursor.fetchall()]
    for row in files:
        path = Path(storage) / row[1]
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            raise ToolError("INVALID_DATABASE_ROW")
        raw = path.read_bytes()
        # 摘要与长度相等是真正的保证；魔数按文件类型各异（PNG/PDF/JSON），不在这里写死。
        if hashlib.sha256(raw).hexdigest() != row[5] or len(raw) != row[4]:
            raise ToolError("INVALID_DATABASE_ROW")
    if len(files) != len(fixture_value["image_files"]):
        raise ToolError("INVALID_DATABASE_ROW")
    if len(artifacts) != len(fixture_value["artifacts"]):
        raise ToolError("INVALID_DATABASE_ROW")
    if len(references) != len(fixture_value["figure_references"]):
        raise ToolError("INVALID_DATABASE_ROW")
    if len(questions) != 2:
        raise ToolError("INVALID_DATABASE_ROW")
    if len(candidates) != len(fixture_value["candidates"]):
        raise ToolError("INVALID_DATABASE_ROW")
    facts = {"files": files, "artifacts": artifacts, "figure_references": references,
             "questions": questions, "candidates": candidates}
    return {"schema_heads": heads,
            "fixture_sha256": hashlib.sha256(canonical_bytes(facts)).hexdigest(),
            "readback": facts}
