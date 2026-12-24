"""One-way published paper replication. Uses only stdlib + the app's psycopg2.

plan/audit never write business data. Bootstrap requires a reviewed target digest:
MATH_SYNC_ADOPT=<target_digest> ... data.py run. No deletions are propagated.
"""

import base64
import contextlib
import fcntl
import hashlib
import heapq
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import uuid
import zlib

import psycopg2

TARGET = os.environ.get("MATH_SYNC_TARGET", "wsl")
HOME = Path.home()
BASE = HOME / ".local/state/mathagent-wsl-sync"
STATE = BASE / ("data" if TARGET == "wsl" else "oracle/data")
SYSTEM = {
    "mac": "7690976983185752102",
    "wsl": "7718922576156434470",
    "oracle": "7718472156856410151",
}
REV = "0096_english_rank_counts"
SCHEMA_DIGEST = "141f248422b6ada6debb05169123894bd75719a774d55cf3f08481f518fc834b"
PAPERS_PER_RUN = int(os.environ.get("MATH_SYNC_PAPERS_PER_RUN", "5"))
BATCH_SIZE = int(os.environ.get("MATH_SYNC_BATCH_SIZE", "1"))
ASSET = re.compile(r"uploads/[A-Za-z0-9_-][A-Za-z0-9_.-]*")
SSH = [
    "ssh",
    "-T",
    "-oBatchMode=yes",
    "-oStrictHostKeyChecking=yes",
    "-oConnectTimeout=12",
    "-oServerAliveInterval=20",
    "-oServerAliveCountMax=4",
]
# Each row belongs to its original publishing paper. A shared question is never
# updated through a referring paper. Keep both canonical and archived originals.
JOB = " JOIN papers p ON p.current_result_job_id=b.import_job_id"
QUESTION = " JOIN questions q ON q.id=b.question_id JOIN papers p ON p.current_result_job_id=q.created_by_job_id"
SCOPES = {
    "files": " JOIN (SELECT a.file_id,p.id FROM processing_artifacts a JOIN papers p ON p.current_result_job_id=a.import_job_id UNION SELECT standard_file_id,id FROM papers WHERE standard_file_id IS NOT NULL) p ON p.file_id=b.id",
    "papers": " JOIN papers p ON p.id=b.id",
    "import_jobs": " JOIN papers p ON p.current_result_job_id=b.id",
    "processing_artifacts": JOB,
    "questions": " JOIN papers p ON p.current_result_job_id=b.created_by_job_id",
    "question_candidates": JOB,
    "question_metadata_runs": QUESTION,
    "question_metadata_assessments": QUESTION,
    "question_metadata_decisions": QUESTION,
    "question_processing_runs": QUESTION,
    "question_processing_results": QUESTION,
    "question_textbook_revisions": QUESTION,
    "question_textbook_links": " JOIN question_textbook_revisions r ON r.id=b.revision_id"
    + QUESTION.replace("b.question_id", "r.question_id"),
    "question_embeddings": " LEFT JOIN questions q ON q.id=b.question_id LEFT JOIN question_candidates c ON c.id=b.candidate_id JOIN papers p ON p.current_result_job_id=coalesce(q.created_by_job_id,c.import_job_id)",
    "question_figure_references": QUESTION,
    "question_solution_sources": " JOIN question_candidates c ON c.id=b.candidate_id JOIN papers p ON p.current_result_job_id=c.import_job_id",
    "paper_questions": " JOIN papers p ON p.id=b.paper_id",
    "audit_events": """ LEFT JOIN questions q ON q.id=b.question_id LEFT JOIN question_candidates c ON c.id=b.candidate_id
        JOIN papers p ON p.current_result_job_id=coalesce(b.import_job_id,c.import_job_id,q.created_by_job_id)
        AND (b.action LIKE 'review.%' OR b.action LIKE 'question.%' OR b.action='import.question_review_finalized')""",
}
DEFER = {
    "papers": {"current_result_job_id", "created_by_job_id"},
    "questions": {
        "current_knowledge_assessment_id",
        "current_difficulty_assessment_id",
    },
}
IMMUTABLE = {
    "files",
    "processing_artifacts",
    "audit_events",
    "question_metadata_decisions",
    "question_metadata_assessments",
    "question_metadata_runs",
    "question_processing_runs",
}
LOCK_TABLES = tuple(SCOPES) + (
    "textbook_jobs",
    "import_batch_items",
    "embedding_rebuild_jobs",
    "model_hub_outbox",
    "zjw_solution_backfill_runs",
    "model_bindings",
)


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def query(c, sql, args=None):
    c.execute(sql, args)
    return c.fetchall()


def ident(c):
    return str(query(c, "SELECT system_identifier FROM pg_control_system()")[0][0])


def connect(side, write=False):
    here = {
        "mac": Path(
            os.environ.get("MATH_SYNC_ROOT", "/Users/mac/Documents/project/MathAgent")
        ),
        "wsl": Path("/home/meng/projects/math-agent"),
        "oracle": Path("/workspace"),
    }[side]
    os.chdir(here / "backend")
    sys.path.insert(0, str(Path.cwd()))
    from app.config import settings
    from sqlalchemy.engine import make_url

    url = make_url(settings.DATABASE_URL_SYNC)
    require(
        url.host in ("localhost", "127.0.0.1")
        and url.port == (15432 if side == "wsl" else 5432)
        and url.database == "questionbank",
        "wrong endpoint",
    )
    root = settings.STORAGE_ROOT.resolve()
    expected = (
        Path("/home/meng/mac-deploy/ma/main/state/storage")
        if side == "wsl"
        else here / "backend/storage"
    )
    require(root == expected, "wrong storage")
    dsn = url.set(drivername="postgresql").render_as_string(hide_password=False)
    require(
        (root / "uploads").is_dir()
        and (root / "uploads").resolve() == root / "uploads",
        "storage unavailable",
    )
    conn = psycopg2.connect(
        dsn,
        connect_timeout=10,
        options="-c timezone=UTC -c lock_timeout=5s -c statement_timeout=300s -c search_path=public -c DateStyle=ISO,MDY -c extra_float_digits=3",
    )
    conn.set_session(
        readonly=not write,
        isolation_level="SERIALIZABLE" if write else "REPEATABLE READ",
    )
    with conn, conn.cursor() as c:
        require(ident(c) == SYSTEM[side], "wrong cluster")
        schema(c)
    return conn, root


def schema(c):
    require(
        query(c, "SELECT version_num FROM alembic_version") == [(REV,)],
        "schema upgrade requires review",
    )
    result = {}
    for name, cols, keys in query(
        c,
        """SELECT t.relname,array_agg(a.attname ORDER BY a.attnum),
      array_agg(a.attname ORDER BY a.attnum) FILTER (WHERE a.attnum=ANY(i.indkey))
      FROM pg_class t JOIN pg_attribute a ON a.attrelid=t.oid JOIN pg_index i ON i.indrelid=t.oid AND i.indisprimary
      WHERE t.relnamespace='public'::regnamespace AND t.relname=ANY(%s) AND a.attnum>0 AND NOT a.attisdropped AND a.attgenerated=''
      GROUP BY t.relname""",
        (list(SCOPES),),
    ):
        require(
            keys and all(re.fullmatch("[a-z][a-z0-9_]*", x) for x in cols),
            "invalid columns",
        )
        result[name] = (cols, keys)
    require(set(result) == set(SCOPES), "missing table")
    return result


def relation(t, spec, papers=None):
    fields = {n: "b." + n for n in spec[t][0]}
    if t == "import_jobs":
        fields.update(
            batch_id="NULL::uuid",
            celery_task_id="NULL::varchar",
            parent_job_id="NULL::uuid",
            detached_batch_creator_id="CASE WHEN b.job_type='initial_import' THEN coalesce(b.detached_batch_creator_id,(SELECT created_by FROM import_batches WHERE id=b.batch_id)) END",
        )
    if t == "papers":
        fields["created_by_job_id"] = (
            "CASE WHEN b.created_by_job_id=b.current_result_job_id THEN b.created_by_job_id END"
        )
    suffix = (
        ""
        if papers is None
        else " WHERE p.id=ANY(ARRAY["
        + ",".join("'" + str(uuid.UUID(pid)) + "'::uuid" for pid in papers)
        + "])"
    )
    return f"SELECT p.id AS owner,{','.join(v + ' AS ' + k for k, v in fields.items())} FROM {t} b{SCOPES[t]}{suffix}"


def fingerprints(c, spec, papers=None, tables=None):
    result = {}
    for t in tables or SCOPES:
        sql = relation(t, spec, papers)
        # Hash on PostgreSQL so the 1+ GiB vector table never traverses SSH.
        keys = ",".join("r." + k for k in spec[t][1])
        for pid, h in query(
            c,
            f"""SELECT owner::text,encode(sha256(string_agg(sha256(convert_to(r::text,'UTF8')),''::bytea ORDER BY {keys})),'hex')
            FROM ({sql}) r GROUP BY owner""",
        ):
            result.setdefault(pid, {})[t] = h
    return result


def ineligible(c):
    return {
        r[0]
        for r in query(
            c,
            """SELECT p.id::text FROM papers p LEFT JOIN import_jobs j ON j.id=p.current_result_job_id
      WHERE j.status IS DISTINCT FROM 'succeeded' OR j.stage_outputs#>>'{question_review,status}' IS DISTINCT FROM 'finalized'
      OR NOT EXISTS(SELECT FROM paper_questions pq WHERE pq.paper_id=p.id)
      UNION SELECT paper_id::text FROM import_jobs WHERE status IN ('queued','running','awaiting_region_review')
      UNION SELECT paper_id::text FROM import_batch_items WHERE status IN ('queued','running','discovered')
      UNION SELECT p.id::text FROM papers p JOIN question_candidates c ON c.import_job_id=p.current_result_job_id
        WHERE c.status::text NOT IN ('approved','duplicate','superseded','rejected') OR c.embedding_status='stale'
          OR coalesce(c.split_evidence#>>'{regeneration,status}','completed') NOT IN ('completed','failed','cancelled')
      UNION SELECT p.id::text FROM papers p JOIN questions q ON q.created_by_job_id=p.current_result_job_id
        WHERE q.quality_status<>'active' OR q.id IN (
          SELECT question_id FROM question_metadata_runs WHERE status NOT IN ('succeeded','failed','cancelled') OR lease_owner IS NOT NULL OR lease_expires_at IS NOT NULL
          UNION SELECT question_id FROM question_processing_runs WHERE status NOT IN ('ready','failed','needs_review','cancelled') OR lease_expires_at IS NOT NULL
          UNION SELECT question_id FROM textbook_jobs WHERE state::text NOT IN ('linked','unlinked','failed','unknown','superseded') OR lease_expires_at IS NOT NULL
          UNION SELECT question_id FROM zjw_solution_backfill_runs WHERE status::text IN ('running','queued'))
      """,
        )
        if r[0]
    }


def links(c):
    return query(
        c,
        """SELECT DISTINCT pq.paper_id::text,j.paper_id::text FROM paper_questions pq JOIN questions q ON q.id=pq.question_id
        JOIN import_jobs j ON j.id=q.created_by_job_id WHERE pq.paper_id<>j.paper_id ORDER BY 1,2""",
    )


def read_asset(root, key, digest):
    require(ASSET.fullmatch(key), "unsafe file key")
    path = root / key
    require(path.resolve() == path and path.is_file(), "missing or unsafe attachment")
    content = path.read_bytes()
    require(sha(content) == digest, "file checksum")
    return content


def inventory(conn, root, audit):
    with conn, conn.cursor() as c:
        spec = schema(c)
        manifest = fingerprints(c, spec)
        result = dict(
            schema=sha(canonical(spec)),
            papers=manifest,
            blocked=sorted(ineligible(c)),
            active=[
                r[0]
                for r in query(
                    c,
                    """SELECT paper_id::text FROM import_jobs WHERE status IN ('queued','running','awaiting_region_review')
                UNION SELECT paper_id::text FROM import_batch_items WHERE status IN ('queued','running','discovered')""",
                )
                if r[0]
            ],
            identities={
                sha(canonical([provider, field, value])): pid
                for pid, provider, ext, url, content in query(
                    c,
                    "SELECT id::text,source_provider,source_external_id,canonical_url,content_hash FROM papers",
                )
                for field, value in (
                    ("external", ext),
                    ("url", url),
                    ("content", content if provider == "local_upload" else None),
                )
                if value is not None
            },
            links=links(c),
            final=[
                r[0]
                for r in query(
                    c,
                    "SELECT id::text FROM papers WHERE current_result_job_id IS NOT NULL",
                )
            ],
        )
        if audit:
            assets = query(c, "SELECT storage_key,sha256 FROM files")
    if audit:
        failed = []
        for key, digest in assets:
            try:
                read_asset(root, key, digest)
            except (OSError, RuntimeError):
                failed.append(sha(key.encode()))
        result["bad_assets"] = failed
        result["checked_assets"] = len(assets)
    return spec, result


def send(stream, obj):
    data = base64.b64encode(zlib.compress(canonical(obj), 2))
    stream.write(data + b"\n")
    stream.flush()
    return len(data)


def receive(stream):
    line = stream.readline()
    require(line, "receiver disconnected")
    return json.loads(zlib.decompress(base64.b64decode(line)))


def send_files(root, stream, wanted):
    packet = {}
    total = 0
    size = 0
    for key, digest in wanted.items():
        data = read_asset(root, key, digest)
        if size and size + len(data) > 5 * 1024**2:
            total += send(stream, packet)
            packet = {}
            size = 0
        packet[key] = base64.b64encode(data).decode()
        size += len(data)
    if packet:
        total += send(stream, packet)
    return total


def install(root, key, content, digest):
    require(ASSET.fullmatch(key) and sha(content) == digest, "bad file")
    path = root / key
    require(path.resolve() == path, "unsafe path")
    with tempfile.NamedTemporaryFile(dir=path.parent) as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
        try:
            os.link(f.name, path)
        except FileExistsError:
            read_asset(root, key, digest)


def missing_assets(conn, root, assets):
    wanted = {}
    aliases = {}
    candidates = {}
    with conn, conn.cursor() as c:
        for key, h in (
            query(
                c,
                "SELECT storage_key,sha256 FROM files WHERE sha256=ANY(%s)",
                (list(set(assets.values())),),
            )
            if assets
            else []
        ):
            candidates[h] = key
    for key, h in assets.items():
        require(ASSET.fullmatch(key) and re.fullmatch("[0-9a-f]{64}", h), "unsafe file")
        if os.path.lexists(root / key):
            read_asset(root, key, h)
        elif h in candidates:
            aliases[key] = candidates[h]
        else:
            wanted[key] = h
            candidates[h] = key
    return wanted, aliases


def export(c, spec, changes):
    result = {}
    assets = {}
    for t, pids in changes.items():
        sql = relation(t, spec, pids)
        cols = ",".join(spec[t][0])
        buf = io.BytesIO()
        c.copy_expert(
            f"COPY (SELECT DISTINCT ON ({','.join(spec[t][1])}) {cols} FROM ({sql}) scoped) TO STDOUT",
            buf,
        )
        result[t] = base64.b64encode(buf.getvalue()).decode()
        if t == "files":
            assets = dict(query(c, f"SELECT storage_key,sha256 FROM ({sql}) f"))
    return result, assets


def stage(c, spec, payload):
    for t in SCOPES:
        if t not in payload:
            continue
        cols = ",".join(spec[t][0])
        c.execute(
            f"CREATE TEMP TABLE incoming_{t} ON COMMIT DROP AS SELECT {cols} FROM {t} WITH NO DATA"
        )
        c.copy_expert(
            f"COPY incoming_{t} FROM STDIN",
            io.BytesIO(base64.b64decode(payload[t], validate=True)),
        )


def before_image(c, spec, payload):
    # Capture exact DB values by incoming primary key, including unpublished
    # isolated rows and local-only fields omitted by the transport projection.
    result = {}
    for t in payload:
        cols, keys = spec[t]
        join = " AND ".join(f"b.{k}=s.{k}" for k in keys)
        for label, select in (
            (
                "previous",
                f"SELECT {','.join('b.' + n for n in cols)} FROM {t} b JOIN incoming_{t} s ON {join}",
            ),
            (
                "inserted",
                f"SELECT {','.join('s.' + n for n in keys)} FROM incoming_{t} s WHERE NOT EXISTS (SELECT FROM {t} b WHERE {join})",
            ),
        ):
            buf = io.BytesIO()
            c.copy_expert(f"COPY ({select}) TO STDOUT", buf)
            result.setdefault(t, {})[label] = base64.b64encode(buf.getvalue()).decode()
    return result


def apply_rows(c, spec, payload, changes):
    # A standby seed can contain the cancelled copy of this very import. Only
    # the exact isolated job may become the first published result. An unrelated
    # existing job (even a cancelled one) remains outside the write scope.
    if TARGET == "wsl" and "import_jobs" in payload and "papers" in payload:
        c.execute("""UPDATE papers p SET current_result_job_id=j.id
          FROM incoming_papers incoming JOIN incoming_import_jobs s
            ON s.id=incoming.current_result_job_id AND s.paper_id=incoming.id
          JOIN import_jobs j ON j.id=s.id AND j.paper_id=s.paper_id
          WHERE p.id=incoming.id AND p.current_result_job_id IS NULL
            AND j.status='cancelled' AND j.error_code='STANDBY_ISOLATED'
            AND j.cancel_requested AND j.celery_task_id IS NULL
            AND NOT EXISTS (SELECT FROM paper_questions pq WHERE pq.paper_id=p.id)""")
    for t in SCOPES:
        if t not in payload:
            continue
        cols, keys = spec[t]
        join = " AND ".join(f"b.{k}=s.{k}" for k in keys)
        projection = ",".join(
            "NULL" if n in DEFER.get(t, set()) else "s." + n for n in cols
        )
        if t not in IMMUTABLE:
            owned = relation(t, spec, changes[t])
            match = " AND ".join(f"x.{k}=s.{k}" for k in keys)
            # A PK already belonging to an unrelated paper must not be claimed.
            require(
                not query(
                    c,
                    f"SELECT 1 FROM incoming_{t} s JOIN {t} b ON {join} WHERE NOT EXISTS(SELECT FROM ({owned}) x WHERE {match}) LIMIT 1",
                ),
                "owner conflict",
            )
        if t == "question_textbook_revisions":
            # uq_question_textbook_current is immediate. Retire only an old
            # revision explicitly present as historical in this snapshot.
            c.execute("""UPDATE question_textbook_revisions b SET is_current=false
                FROM incoming_question_textbook_revisions s
                WHERE b.id=s.id AND b.question_id=s.question_id AND b.textbook_key=s.textbook_key
                  AND b.is_current AND NOT s.is_current""")
        c.execute(
            f"INSERT INTO {t} ({','.join(cols)}) SELECT {projection} FROM incoming_{t} s ON CONFLICT ({','.join(keys)}) DO NOTHING"
        )
    for t in SCOPES:
        if t not in payload or t in IMMUTABLE:
            continue
        cols, keys = spec[t]
        mutable = (
            set(cols)
            - set(keys)
            - {
                "batch_id",
                "celery_task_id",
                "detached_batch_creator_id",
                "question_number",
                "parent_job_id",
            }
        )
        if not mutable:
            continue
        join = " AND ".join(f"b.{k}=s.{k}" for k in keys)
        assignments = ",".join(
            (
                f"{n}=coalesce(s.{n},b.{n})"
                if t == "papers" and n == "created_by_job_id"
                else f"{n}=s.{n}"
            )
            for n in sorted(mutable)
        )
        changed = " OR ".join(
            f"b.{n}::text IS DISTINCT FROM s.{n}::text" for n in sorted(mutable)
        )
        c.execute(
            f"UPDATE {t} b SET {assignments} FROM incoming_{t} s WHERE {join} AND ({changed})"
        )
    if "questions" in payload:
        high = query(c, "SELECT max(question_number) FROM incoming_questions")[0][0]
        if (
            high
            and high
            >= query(c, "SELECT last_value FROM questions_question_number_seq")[0][0]
        ):
            c.execute(
                "ALTER SEQUENCE questions_question_number_seq RESTART WITH %s",
                (high + 1,),
            )


def subset(manifest, pids):
    return {p: manifest.get(p, {}) for p in pids}


def adjacency(links):
    out = {}
    incoming = {}
    for a, b in links:
        out.setdefault(a, set()).add(b)
        incoming.setdefault(b, set()).add(a)
    return out, incoming


def absorb(remote, local, manifests, pids, remote_adj=None):
    for pid in pids:
        remote["papers"][pid] = manifests[pid]
    remote["final"] = sorted(set(remote.get("final", [])) | set(pids))
    known = set(manifests)
    edges = {tuple(edge) for edge in remote["links"]}
    for a, b in local["links"]:
        if a in known and b in known and (a, b) not in edges:
            edges.add((a, b))
            if remote_adj is not None:
                remote_adj[0].setdefault(a, set()).add(b)
                remote_adj[1].setdefault(b, set()).add(a)
    remote["links"] = [list(edge) for edge in sorted(edges)]


def expected_edges(local_adj, remote, remote_adj, affected, group, fresh):
    after = fresh | set(group)
    local_out, local_in = local_adj
    remote_out, remote_in = remote_adj
    edges = set()
    for pid in affected:
        for nxt in remote_out.get(pid, ()):
            if nxt in remote["papers"]:
                edges.add((pid, nxt))
        for prev in remote_in.get(pid, ()):
            if prev in remote["papers"]:
                edges.add((prev, pid))
        for nxt in local_out.get(pid, ()):
            if nxt in after:
                edges.add((pid, nxt))
        for prev in local_in.get(pid, ()):
            if prev in after:
                edges.add((prev, pid))
    return sorted([list(edge) for edge in edges])


def shared_edges(edges, group):
    group = set(group)
    return sorted([list(e) for e in edges if e[0] in group or e[1] in group])


def commit(conn, spec, req, payload, root=None):
    pids = sorted(req["new"])
    require(
        set(payload) == set(req["changes"]) and set(payload) <= set(SCOPES),
        "unexpected table",
    )
    require(
        all(set(ids) <= set(pids) and ids for ids in req["changes"].values()),
        "outside group",
    )
    with (BASE / "target.lock").open("a") as lock, conn, conn.cursor() as c:
        fcntl.flock(lock, fcntl.LOCK_EX)
        c.execute(
            "LOCK TABLE " + ",".join(LOCK_TABLES) + " IN SHARE ROW EXCLUSIVE MODE"
        )
        require(schema(c) == spec, "schema changed")
        require(
            not query(
                c,
                "SELECT FROM embedding_rebuild_jobs WHERE status::text NOT IN ('completed','failed','cancelled') LIMIT 1",
            ),
            "embedding rebuild active",
        )
        require(
            not query(
                c,
                "SELECT FROM model_hub_outbox WHERE state::text NOT IN ('sent','failed','cancelled') LIMIT 1",
            ),
            "outbox active",
        )
        require(
            not (
                ineligible(c)
                & set(pids)
                & set(
                    r[0]
                    for r in query(
                        c,
                        "SELECT id::text FROM papers WHERE current_result_job_id IS NOT NULL",
                    )
                )
            ),
            "active work",
        )
        require(
            not query(
                c,
                "SELECT 1 FROM import_jobs WHERE paper_id=ANY(%s::uuid[]) AND status IN ('queued','running','awaiting_region_review') LIMIT 1",
                (pids,),
            ),
            "active import",
        )
        require(
            not query(
                c,
                "SELECT FROM import_batch_items WHERE paper_id=ANY(%s::uuid[]) AND status IN ('queued','running','discovered') LIMIT 1",
                (pids,),
            ),
            "active batch",
        )
        require(shared_edges(links(c), pids) == req["edges"], "local reference changed")
        before = fingerprints(c, spec, pids)
        require(subset(before, pids) == req["old"], "target changed")
        stage(c, spec, payload)
        backup = before_image(c, spec, payload)
        if "files" in payload:
            require(
                dict(query(c, "SELECT storage_key,sha256 FROM incoming_files"))
                == req["assets"],
                "attachment mismatch",
            )
        if "import_jobs" in payload:
            require(
                not query(
                    c,
                    "SELECT FROM incoming_import_jobs WHERE status<>'succeeded' OR stage_outputs#>>'{question_review,status}' IS DISTINCT FROM 'finalized' OR batch_id IS NOT NULL OR celery_task_id IS NOT NULL LIMIT 1",
                ),
                "nonfinal job",
            )
        apply_rows(c, spec, payload, req["changes"])
        require(not (ineligible(c) & set(pids)), "not finalized")
        require(
            not query(
                c,
                """SELECT 1 FROM papers p JOIN questions q ON q.created_by_job_id=p.current_result_job_id
           WHERE p.id=ANY(%s::uuid[]) AND q.merged_into_id IS NULL AND NOT EXISTS (
              SELECT FROM question_embeddings e JOIN model_bindings m ON m.embedding_version=e.embedding_version
              WHERE e.question_id=q.id AND m.status='active' AND m.purpose='question_embedding') LIMIT 1""",
                (pids,),
            ),
            "incomplete vector",
        )
        require(
            subset(fingerprints(c, spec, pids), pids) == req["new"],
            "post-write mismatch",
        )
        if root is not None:
            # Recheck all post-write references, including unchanged file rows.
            files = relation("files", spec, pids)
            for key, digest in query(
                c, f"SELECT DISTINCT storage_key,sha256 FROM ({files}) f"
            ):
                read_asset(root, key, digest)
        c.execute("CREATE SCHEMA IF NOT EXISTS mathagent_replica")
        c.execute("""CREATE TABLE IF NOT EXISTS mathagent_replica.receipts (
            id text PRIMARY KEY, committed_at timestamptz NOT NULL DEFAULT now(), before_image bytea NOT NULL, result jsonb NOT NULL)""")
        c.execute(
            "INSERT INTO mathagent_replica.receipts(id,before_image,result) VALUES(%s,%s,%s)",
            (
                req["receipt"],
                zlib.compress(canonical(backup), 3),
                json.dumps(req["new"]),
            ),
        )


def serve(mode):
    src, dst = sys.stdin.buffer, sys.stdout.buffer
    conn, root = connect(TARGET, mode == "run")
    if mode == "run":
        BASE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.closing(conn):
        send(dst, "connected")
        spec, remote = inventory(conn, root, mode == "audit")
        send(dst, remote)
        while True:
            req = receive(src)
            if req == "end":
                return
            require(mode == "run", "read only")
            if "lookup" in req:
                with conn, conn.cursor() as c:
                    rows = []
                    if query(c, "SELECT to_regclass('mathagent_replica.receipts')")[0][
                        0
                    ]:
                        rows = query(
                            c,
                            "SELECT result FROM mathagent_replica.receipts WHERE id=%s",
                            (req["lookup"],),
                        )
                send(dst, rows[0][0] if rows else None)
                continue
            try:
                wanted, aliases = missing_assets(conn, root, req["assets"])
            except (OSError, RuntimeError):
                send(dst, {"blocked": "file conflict"})
                continue
            send(dst, {"wanted": wanted})
            while wanted:
                packet = receive(src)
                require(packet and set(packet) <= set(wanted), "unexpected file")
                for name, encoded in packet.items():
                    install(
                        root,
                        name,
                        base64.b64decode(encoded, validate=True),
                        wanted.pop(name),
                    )
            for key, original in aliases.items():
                digest = req["assets"][key]
                install(root, key, read_asset(root, original, digest), digest)
            payload = receive(src)
            try:
                commit(conn, spec, req, payload, root)
            except (
                OSError,
                RuntimeError,
                psycopg2.IntegrityError,
                psycopg2.errors.SerializationFailure,
                psycopg2.errors.LockNotAvailable,
            ) as exc:
                send(
                    dst,
                    {
                        "blocked": str(exc)
                        if isinstance(exc, RuntimeError)
                        else type(exc).__name__
                    },
                )
                continue
            send(dst, {"receipt": req["receipt"]})


def remote_command(mode):
    encoded = base64.b64encode(zlib.compress(Path(__file__).read_bytes())).decode()
    bootstrap = f''' -B -c 'import zlib,base64;exec(zlib.decompress(base64.b64decode("{encoded}")))' receive {mode}'''
    if TARGET == "wsl":
        return "cd ~/projects/math-agent/backend && exec .venv/bin/python" + bootstrap
    if os.environ.get("MATH_SYNC_ROUTE") in ("phoenix-node", "public"):
        return (
            'cd "$HOME/mathagent-migration/deployment" && test -f production.lock && '
            "exec flock -w 600 production.lock sudo -n docker exec -i -e MATH_SYNC_TARGET=oracle "
            "mathagent-node-api-1 python" + bootstrap
        )
    return "mathagent-receive " + mode


@contextlib.contextmanager
def receiver(mode):
    command = remote_command(mode)
    route = os.environ.get("MATH_SYNC_ROUTE")
    if TARGET == "oracle":
        routes = (
            [["phoenix-node"]]
            if route == "phoenix-node"
            else [["-oHostName=141.148.171.229", "phoenix-node"]]
            if route == "public"
            else [
                [
                    "-oIdentitiesOnly=yes",
                    "-oUserKnownHostsFile="
                    + str(HOME / ".local/share/mathagent-wsl-sync/known_hosts"),
                    "-i",
                    str(HOME / ".ssh/mathagent-oracle-sync"),
                    "ubuntu@phoenix-node",
                ]
            ]
        )
    else:
        routes = [
            ["-oHostKeyAlias=100.77.148.127", "-J", "meng-win", "meng@127.0.0.1"],
            ["meng-wsl"],
        ]
    for route in routes:
        with subprocess.Popen(
            SSH + route + [command], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        ) as proc:
            try:
                hello = receive(proc.stdout)
            except RuntimeError:
                continue
            require(hello == "connected", "invalid handshake")
            try:
                yield proc.stdout, proc.stdin
                send(proc.stdin, "end")
                require(proc.wait(timeout=45) == 0, "receiver failed")
            finally:
                if proc.poll() is None:
                    proc.terminate()
            return
    raise RuntimeError("no available route")


def alias_conflicts(local, remote):
    source = local.get("identities", {})
    target = remote.get("identities", {})
    return {
        pid
        for key in source.keys() & target.keys()
        if source[key] != target[key]
        for pid in (source[key], target[key])
    }


def _components(nodes, links):
    adj = {node: set() for node in nodes}
    reverse = {node: set() for node in nodes}
    for a, b in links:
        if a in adj and b in adj:
            adj[a].add(b)
            reverse[b].add(a)
    seen = set()
    order = []
    for start in sorted(nodes):
        if start in seen:
            continue
        seen.add(start)
        stack = [(start, iter(adj[start]))]
        while stack:
            node, children = stack[-1]
            for child in children:
                if child not in seen:
                    seen.add(child)
                    stack.append((child, iter(adj[child])))
                    break
            else:
                stack.pop()
                order.append(node)
    assigned = set()
    components = []
    for start in reversed(order):
        if start in assigned:
            continue
        assigned.add(start)
        component = []
        todo = [start]
        while todo:
            node = todo.pop()
            component.append(node)
            for child in reverse[node]:
                if child not in assigned:
                    assigned.add(child)
                    todo.append(child)
        components.append(sorted(component))
    return components


def plan(local, remote, state, adopt):
    source = local["papers"]
    target = remote["papers"]
    baseline = state["baseline"]
    blocked = set(local["blocked"]) | (set(remote["blocked"]) & set(remote["final"]))
    blocked.update(remote.get("active", []))
    aliases = alias_conflicts(local, remote)
    blocked.update(aliases)
    conflicts = {}
    changes = set()
    final = set(local["final"])
    for pid in sorted(source.keys() | target.keys() | baseline.keys()):
        a, b = source.get(pid), target.get(pid)
        if pid in aliases:
            continue
        if a == b and a:
            baseline[pid] = sha(canonical(a))
        elif TARGET == "oracle" and b and pid not in state.get("owned", []):
            # Never replace pre-existing Phoenix results from an older WSL snapshot.
            blocked.add(pid)
        elif not a:
            conflicts[pid] = "target_only_or_deleted"
        elif pid not in final:
            blocked.add(pid)
        elif pid in baseline:
            if sha(canonical(b)) == baseline[pid]:
                changes.add(pid)
            else:
                conflicts[pid] = "target_changed"
        elif (
            (TARGET == "oracle" and not b)
            or adopt
            or (state["initialized"] and not b and pid not in state["unresolved"])
        ):
            changes.add(pid)
        else:
            conflicts[pid] = "initial_difference"
    # Questions are owned by their creating paper. A referencing paper must be
    # synced after its owners, and cycles must commit atomically.
    links = local["links"] + remote["links"]
    components = _components(changes, links)
    owner = {pid: index for index, group in enumerate(components) for pid in group}
    dependencies = {index: set() for index in range(len(components))}
    dependents = {index: set() for index in range(len(components))}
    for a, b in links:
        if a in owner and b in owner:
            ca, cb = owner[a], owner[b]
            if ca != cb:
                dependencies[ca].add(cb)
                dependents[cb].add(ca)
    ready = [
        (components[index][0], index)
        for index in range(len(components))
        if not dependencies[index]
    ]
    heapq.heapify(ready)
    ordered = []
    while ready:
        _, index = heapq.heappop(ready)
        ordered.append(index)
        for child in sorted(dependents[index]):
            dependencies[child].discard(index)
            if not dependencies[child]:
                heapq.heappush(ready, (components[child][0], child))
    outgoing = {}
    for a, b in links:
        outgoing.setdefault(a, set()).add(b)
    remote_neighbours = {}
    for a, b in remote["links"]:
        remote_neighbours.setdefault(a, set()).add(b)
        remote_neighbours.setdefault(b, set()).add(a)
    groups = []
    for index in ordered:
        group = components[index]
        if any(pid in conflicts or pid in blocked for pid in group):
            continue
        members = set(group)
        required = set().union(*(outgoing.get(pid, ()) for pid in group)) - members
        neighbours = (
            set().union(*(remote_neighbours.get(pid, ()) for pid in group)) - members
        )
        affected = members | required | neighbours
        if affected & conflicts.keys():
            conflicts.update(dict.fromkeys(group, "related_conflict"))
        elif affected & blocked:
            blocked.update(group)
        else:
            groups.append((group, sorted(affected)))
    return groups, conflicts, sorted(blocked)

def next_batch(groups, remaining, batch_size, ready, compatible):
    # Keep dependency order, never split an atomic group, and merge only
    # independent ready groups into one commit.
    batch = []
    deferred = []
    pids = set()
    budget = remaining
    for group, affected in groups:
        if len(group) > budget or len(pids) >= batch_size:
            deferred.append((group, affected))
            continue
        if not ready(group, affected) or not compatible(group, affected, pids):
            deferred.append((group, affected))
            continue
        batch.append((group, affected))
        pids |= set(group)
        budget -= len(group)
    return batch, deferred

def client(mode):
    path = STATE / "baseline.json"
    state = (
        json.loads(path.read_text())
        if path.exists()
        else dict(initialized=False, baseline={}, unresolved=[])
    )
    started = time.time()
    source = os.environ.get("MATH_SYNC_SOURCE", "wsl" if TARGET == "oracle" else "mac")
    conn, root = connect(source)
    with contextlib.closing(conn), receiver(mode) as (src, dst):
        spec, local = inventory(conn, root, mode == "audit")
        local_adj = adjacency(local["links"])
        remote = receive(src)
        remote_adj = adjacency(remote["links"])
        require(
            remote["schema"] == local["schema"] == SCHEMA_DIGEST,
            "unreviewed schema",
        )
        digest = sha(canonical(remote["papers"]))
        approval = os.environ.get("MATH_SYNC_ADOPT")
        if approval:
            require(
                approval == digest and not state["initialized"],
                "adoption target changed or initialized",
            )
        if mode == "run" and "inflight" in state:
            pending = state["inflight"]
            send(dst, {"lookup": pending["receipt"]})
            result = receive(src)
            if result is not None:
                require(sha(canonical(result)) == pending["digest"], "receipt mismatch")
                for pid in pending["group"]:
                    state["baseline"][pid] = sha(canonical(result[pid]))
                if TARGET == "oracle":
                    state["owned"] = sorted(
                        set(state.get("owned", [])) | set(pending["group"])
                    )
                absorb(remote, local, result, pending["group"], remote_adj)
            del state["inflight"]
            atomic(path, canonical(state))
        groups, conflicts, blocked = plan(local, remote, state, bool(approval))
        summary = dict(
            target=TARGET,
            mode=mode,
            target_digest=digest,
            source_final=len(local["final"]),
            target_final=len(remote["final"]),
            common=sum(
                1 for p, v in local["papers"].items() if remote["papers"].get(p) == v
            ),
            pending=sum(len(g) for g, _ in groups),
            conflicts=len(conflicts),
            deferred=len(blocked),
            identity_conflicts=len(alias_conflicts(local, remote)),
            attempted=0,
            oversized=sum(len(g) for g, _ in groups if len(g) > PAPERS_PER_RUN),
            committed=0,
            uploaded_bytes=0,
            uploaded_files=0,
            source_bad_assets=len(local.get("bad_assets", [])),
            target_bad_assets=len(remote.get("bad_assets", [])),
        )
        print(json.dumps(summary), flush=True)
        report = {
            "summary": summary,
            "conflicts": conflicts,
            "deferred": blocked,
            "identity_conflicts": sorted(alias_conflicts(local, remote)),
            "pending": [g for g, _ in groups],
            "source_bad_assets": local.get("bad_assets", []),
            "target_bad_assets": remote.get("bad_assets", []),
        }
        atomic(STATE / (mode + ".json"), canonical(report))
        if mode != "run":
            require(
                not summary["source_bad_assets"] and not summary["target_bad_assets"],
                "asset audit failed",
            )
            return
        if not state["initialized"]:
            if TARGET == "oracle":
                state["owned"] = []
            state["unresolved"] = sorted(
                conflicts.keys() | (local["papers"].keys() - remote["papers"].keys())
            )
            state["initialized"] = True
            if TARGET == "oracle":
                state["unresolved"] = []
            if approval:
                for pid in local["papers"].keys() - alias_conflicts(local, remote):
                    state["baseline"].setdefault(
                        pid, sha(canonical(remote["papers"].get(pid)))
                    )
        atomic(path, canonical(state))
        if os.environ.get("MATH_SYNC_BASELINE_ONLY") == "1":
            return
        pending_papers = {pid for group, _ in groups for pid in group}
        fresh = {
            pid
            for pid, manifest in remote["papers"].items()
            if local["papers"].get(pid) == manifest
        }

        with conn, conn.cursor() as c:
            source_ineligible = ineligible(c)

        def ready(group, affected):
            return not any(
                pid in conflicts or pid in blocked for pid in affected
            ) and all(pid in remote["papers"] for pid in affected if pid not in group)

        def compatible(group, affected, pids):
            return not (set(affected) & pids)

        remaining = PAPERS_PER_RUN
        pending_groups = groups
        while remaining > 0 and pending_groups:
            batch, pending_groups = next_batch(
                pending_groups, remaining, BATCH_SIZE, ready, compatible
            )
            if not batch:
                break
            group = sorted({pid for item, _ in batch for pid in item})
            affected = sorted({pid for _, item in batch for pid in item})
            if (BASE / "paused").exists():
                break
            # Advance before network or database work, including failed attempts.
            state["cursor"] = group[0]
            atomic(path, canonical(state))
            summary["attempted"] += len(group)
            changes = {
                t: [
                    p
                    for p in group
                    if local["papers"][p].get(t) != remote["papers"].get(p, {}).get(t)
                ]
                for t in SCOPES
            }
            changes = {t: v for t, v in changes.items() if v}
            old = subset(remote["papers"], affected)
            new = subset(local["papers"], affected)
            with conn, conn.cursor() as c:
                if (
                    source_ineligible & set(affected)
                    or subset(fingerprints(c, spec, affected), affected) != new
                ):
                    conflicts.update(dict.fromkeys(group, "source_changed"))
                    summary["conflicts"] = len(conflicts)
                    atomic(STATE / "run.json", canonical(report))
                    remaining -= len(group)
                    continue
                payload, assets = export(c, spec, changes)
            req = dict(
                changes=changes,
                old=old,
                new=new,
                assets=assets,
                edges=expected_edges(
                    local_adj, remote, remote_adj, affected, group, fresh
                ),
                receipt=sha(canonical([started, group, new])),
            )
            state["inflight"] = dict(
                receipt=req["receipt"], group=group, digest=sha(canonical(new))
            )
            atomic(path, canonical(state))
            send(dst, req)
            answer = receive(src)
            if "wanted" in answer:
                wanted = answer["wanted"]
                require(
                    all(assets.get(k) == h for k, h in wanted.items()),
                    "unrequested file",
                )
                summary["uploaded_files"] += len(wanted)
                summary["uploaded_bytes"] += send_files(root, dst, wanted) + send(
                    dst, payload
                )
                answer = receive(src)
            if "blocked" in answer:
                conflicts.update(dict.fromkeys(group, answer["blocked"]))
            else:
                require(answer["receipt"] == req["receipt"], "unconfirmed group")
                for pid in group:
                    state["baseline"][pid] = sha(canonical(new[pid]))
                if TARGET == "oracle":
                    state["owned"] = sorted(set(state.get("owned", [])) | set(group))
                absorb(remote, local, new, group, remote_adj)
                pending_papers -= set(group)
                fresh |= set(group)
                summary["committed"] += len(group)
                summary["pending"] -= len(group)
                for item, _ in batch:
                    report["pending"].remove(item)
            del state["inflight"]
            atomic(path, canonical(state))
            summary["conflicts"] = len(conflicts)
            atomic(STATE / "run.json", canonical(report))
            remaining -= len(group)
        print(json.dumps(summary), flush=True)
        require(not conflicts, "unresolved papers")


def main():
    os.umask(0o077)
    require(TARGET in ("wsl", "oracle"), "unrecognized target")
    mode = sys.argv[-1]
    require(mode in ("run", "plan", "audit"), "use plan, run or audit")
    if sys.argv[1] == "receive":
        serve(mode)
        return
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "running.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        client(mode)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(
            json.dumps(
                {
                    "error": str(exc)
                    if isinstance(exc, RuntimeError)
                    else type(exc).__name__
                }
            ),
            file=sys.stderr,
            flush=True,
        )
        sys.exit(1)
