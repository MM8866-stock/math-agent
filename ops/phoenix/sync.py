"""按卷同步已定稿题库。以最后一次共同快照做冲突检查，不传账号、配置、任务队列。"""

import base64
import contextlib
import fcntl
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

LOCAL = "7690976983185752102"
PHOENIX = "7718472156856410151"
REV = "0063_question_solution_sources"
STATE = Path.home() / ".local/share/mathagent-phoenix/question-sync"
TABLES = (
    "files",
    "papers",
    "import_jobs",
    "processing_artifacts",
    "questions",
    "question_candidates",
    "question_metadata_runs",
    "question_metadata_assessments",
    "question_metadata_decisions",
    "question_embeddings",
    "question_figure_references",
    "question_solution_sources",
    "paper_questions",
    "audit_events",
)
# 同一逻辑题的向量更新可能重新分配行号。仅替换快照中原来存在的子项。
REPLACE = {
    "question_embeddings",
    "question_figure_references",
    "paper_questions",
    "question_solution_sources",
}
DEFER = {
    "papers": {"current_result_job_id", "created_by_job_id"},
    "questions": {
        "current_knowledge_assessment_id",
        "current_difficulty_assessment_id",
    },
}
FILE_KEY = re.compile(r"uploads/[A-Za-z0-9_.-]+")
ID = re.compile(r"[a-z][a-z0-9_]*")
SSH = [
    "ssh",
    "-T",
    "-oBatchMode=yes",
    "-oStrictHostKeyChecking=yes",
    "-oConnectTimeout=25",
    "-oIdentitiesOnly=yes",
    "-oServerAliveInterval=20",
    "-oServerAliveCountMax=5",
    "-i",
    str(Path.home() / ".ssh/oci_key"),
    # 与 CI 使用相同的 Phoenix 公网 SSH 入口，严格校验本机已固定的服务器密钥。
    "ubuntu@141.148.171.229",
]
REMOTE = """cd "$HOME/mathagent-migration/deployment" && exec flock -w 600 production.lock sudo -n docker exec -i mathagent-node-api-1 python -B -c "$(cat sync.py)" receive"""


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def rows(c, query, args=()):
    c.execute(query, args)
    return c.fetchall()


def one(c, query, args=()):
    return rows(c, query, args)[0][0]


def db(remote):
    sys.path.insert(0, str(Path.cwd()))
    from app.config import settings
    from sqlalchemy.engine import make_url
    import psycopg2

    url = make_url(settings.DATABASE_URL_SYNC)
    require(
        url.host in ("localhost", "127.0.0.1") and url.database == "questionbank",
        "unexpected DSN",
    )
    conn = psycopg2.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False),
        options="-c timezone=UTC -c lock_timeout=5s -c statement_timeout=60s",
        connect_timeout=8,
    )
    conn.set_session(readonly=not remote, isolation_level="REPEATABLE READ")
    with conn, conn.cursor() as c:
        require(
            str(one(c, "SELECT system_identifier FROM pg_control_system()"))
            == (PHOENIX if remote else LOCAL),
            "cluster mismatch",
        )
        require(
            rows(c, "SELECT version_num FROM alembic_version") == [(REV,)],
            "review schema before sync",
        )
    return conn, settings.STORAGE_ROOT.resolve()


def layout(c):
    result = {}
    for t in TABLES:
        cols = rows(
            c,
            """SELECT a.attname,coalesce(a.attnum=ANY(i.indkey),false)
            FROM pg_attribute a JOIN pg_index i ON a.attrelid=i.indrelid AND i.indisprimary
            WHERE a.attrelid=%s::regclass AND a.attnum>0 AND NOT a.attisdropped AND a.attgenerated=''
            ORDER BY a.attnum""",
            (t,),
        )
        keys = [n for n, pk in cols if pk]
        require(keys and all(ID.fullmatch(n) for n, _ in cols), "schema mismatch " + t)
        result[t] = ([n for n, _ in cols], keys)
    return result


def ids(c, sql, args):
    return [str(r[0]) for r in rows(c, sql, args)]


def snapshot(c, spec, paper):
    """仅关联当前发布版本。未定稿卷的摘要只用于识别迁移时两端共同存在的草稿。"""
    p = rows(c, "SELECT current_result_job_id FROM papers WHERE id=%s", (paper,))
    if not p:
        return None
    current = p[0][0]
    if current:
        jobs = ids(
            c,
            """SELECT id FROM import_jobs WHERE paper_id=%s AND status='succeeded'
                     AND (id=%s OR id IN (SELECT linked_by_job_id FROM paper_questions WHERE paper_id=%s))""",
            (paper, current, paper),
        )
    else:
        jobs = ids(
            c,
            "SELECT id FROM import_jobs WHERE paper_id=%s AND status='succeeded'",
            (paper,),
        )
    qs = ids(c, "SELECT question_id FROM paper_questions WHERE paper_id=%s", (paper,))
    cs = ids(
        c,
        """SELECT id FROM question_candidates WHERE import_job_id=ANY(%s::uuid[])
               AND (NOT %s OR id IN (SELECT candidate_id FROM paper_questions WHERE paper_id=%s))""",
        (jobs, bool(current), paper),
    )
    file_ids = ids(
        c,
        """SELECT file_id FROM processing_artifacts WHERE import_job_id=ANY(%s::uuid[])
            UNION SELECT standard_file_id FROM papers WHERE id=%s AND standard_file_id IS NOT NULL""",
        (jobs, paper),
    )
    q = ("question_id=ANY(%s::uuid[])", (qs,))
    filters = {
        "papers": ("id=%s", (paper,)),
        "import_jobs": ("id=ANY(%s::uuid[])", (jobs,)),
        "processing_artifacts": ("import_job_id=ANY(%s::uuid[])", (jobs,)),
        "files": ("id=ANY(%s::uuid[])", (file_ids,)),
        "question_candidates": ("id=ANY(%s::uuid[])", (cs,)),
        "paper_questions": ("paper_id=%s", (paper,)),
        "questions": ("id=ANY(%s::uuid[])", (qs,)),
        "question_embeddings": (
            "question_id=ANY(%s::uuid[]) OR candidate_id=ANY(%s::uuid[])",
            (qs, cs),
        ),
        "question_figure_references": q,
        "question_solution_sources": ("candidate_id=ANY(%s::uuid[])", (cs,)),
        "question_metadata_runs": (q[0] + " AND status='succeeded'", q[1]),
        "question_metadata_assessments": q,
        "question_metadata_decisions": q,
        "audit_events": (
            """(candidate_id=ANY(%s::uuid[]) OR (candidate_id IS NULL AND question_id=ANY(%s::uuid[])) OR import_job_id=ANY(%s::uuid[]))
            AND (action LIKE 'review.%%' OR action LIKE 'question.%%' OR action='import.question_review_finalized')""",
            (cs, qs, jobs),
        ),
    }
    payload = {}
    for t in TABLES:
        cols, keys = spec[t]
        expressions = {n: "b." + n for n in cols}
        # Historical jobs outside the published edition do not travel with new papers.
        if t in ("papers", "import_jobs"):
            key = "created_by_job_id" if t == "papers" else "parent_job_id"
            expressions[key] = c.mogrify(
                "CASE WHEN b." + key + "=ANY(%s::uuid[]) THEN b." + key + " END",
                (jobs,),
            ).decode()
        if t == "import_jobs":
            expressions.update(
                batch_id="NULL::uuid",
                celery_task_id="NULL::varchar",
                detached_batch_creator_id="""CASE WHEN b.job_type='initial_import' THEN
                    coalesce(b.detached_batch_creator_id,(SELECT created_by FROM import_batches WHERE id=b.batch_id)) END""",
            )
        where, params = filters[t]
        sql = (
            f"SELECT {','.join(expressions.values())} FROM {t} b WHERE {where} ORDER BY "
            + ",".join("b." + k for k in keys)
        )
        buf = io.BytesIO()
        c.copy_expert("COPY (" + c.mogrify(sql, params).decode() + ") TO STDOUT", buf)
        payload[t] = buf.getvalue()
    return payload


def fingerprint(payload):
    if payload is None:
        return None
    return digest("".join(digest(payload[t]) for t in TABLES).encode())


def files(payload, spec):
    cols = spec["files"][0]
    result = {}
    for row in payload["files"].decode().splitlines():
        values = dict(zip(cols, row.split("\t"), strict=True))
        name = values["storage_key"]
        require(
            FILE_KEY.fullmatch(name) and Path(name).name not in (".", ".."),
            "unsafe storage key",
        )
        result[name] = values["sha256"]
    return result


def read_asset(root, name, sha):
    path = root / name
    require(
        path.resolve() == path and path.is_file(), "missing or unsafe image " + name
    )
    data = path.read_bytes()
    require(digest(data) == sha, "invalid file hash " + name)
    return data


def stage(c, spec, payload, prefix):
    for t in TABLES:
        columns = ",".join(spec[t][0])
        c.execute(
            f"CREATE TEMP TABLE {prefix}{t} ON COMMIT DROP AS SELECT {columns} FROM {t} WITH NO DATA"
        )
        if payload:
            c.copy_expert(f"COPY {prefix}{t} FROM STDIN", io.BytesIO(payload[t]))


def merge(c, spec, paper, before, after):
    """单卷原子提交。新行遇到既有主键只允许相同内容，整卷回读不符会中止。"""
    stage(c, spec, before, "old_")
    stage(c, spec, after, "new_")
    require(
        rows(
            c,
            """SELECT p.id::text FROM new_papers p JOIN new_import_jobs j ON j.id=p.current_result_job_id
        WHERE j.status='succeeded' AND j.stage_outputs#>>'{question_review,status}'='finalized'""",
        )
        == [(paper,)],
        "not finalized",
    )
    require(
        not one(
            c,
            """SELECT EXISTS(SELECT FROM new_import_jobs WHERE status<>'succeeded')
        OR EXISTS(SELECT FROM new_question_candidates WHERE status NOT IN ('approved','duplicate'))
        OR EXISTS(SELECT FROM new_questions WHERE quality_status<>'active')
        OR NOT EXISTS(SELECT FROM new_paper_questions)
        OR EXISTS(SELECT FROM new_question_metadata_runs WHERE status<>'succeeded')""",
        ),
        "non-final records",
    )
    require(
        not one(
            c,
            """SELECT EXISTS(SELECT FROM new_questions q WHERE NOT EXISTS(
        SELECT FROM new_question_embeddings e JOIN model_bindings m ON m.embedding_version=e.embedding_version
        WHERE q.id=e.question_id AND m.status='active' AND m.purpose='question_embedding'))""",
        ),
        "missing production embedding",
    )
    for t in REPLACE:
        keys = spec[t][1]
        join = " AND ".join(f"b.{k}=o.{k}" for k in keys)
        if t == "paper_questions":
            # A new edition may replace the relation, never the older question itself.
            scope = "TRUE"
        elif t == "question_embeddings":
            scope = "(b.question_id IN (SELECT id FROM new_questions) OR b.candidate_id IN (SELECT id FROM new_question_candidates))"
        else:
            scope = "b.question_id IN (SELECT id FROM new_questions)"
        c.execute(f"DELETE FROM {t} b USING old_{t} o WHERE {join} AND {scope}")
    for t in TABLES:
        cols, keys = spec[t]
        select = ",".join("NULL" if n in DEFER.get(t, set()) else n for n in cols)
        c.execute(
            f"INSERT INTO {t} ({','.join(cols)}) SELECT {select} FROM new_{t} ON CONFLICT ({','.join(keys)}) DO NOTHING"
        )
    for t in ("import_jobs", "question_candidates", "questions", "papers"):
        cols, keys = spec[t]
        mutable = (
            set(cols)
            - set(keys)
            - {
                "batch_id",
                "celery_task_id",
                "detached_batch_creator_id",
                "question_number",
            }
        )
        assignments = ",".join(f"{n}=s.{n}" for n in sorted(mutable))
        history_key = {
            "papers": "created_by_job_id",
            "import_jobs": "parent_job_id",
        }.get(t)
        if history_key:
            assignments = assignments.replace(
                history_key + "=s." + history_key,
                history_key + "=coalesce(s." + history_key + ",b." + history_key + ")",
            )
        c.execute(f"""UPDATE {t} b SET {assignments} FROM new_{t} s
            WHERE b.id=s.id AND EXISTS (SELECT FROM old_{t} o WHERE o.id=b.id)""")
    # Only finish deferred references of newly inserted rows, never claim a pre-existing shared question.
    for t, deferred in DEFER.items():
        assignments = ",".join(f"{n}=s.{n}" for n in sorted(deferred))
        c.execute(
            f"UPDATE {t} b SET {assignments} FROM new_{t} s WHERE b.id=s.id AND b.xmin::text=pg_current_xact_id()::xid::text AND NOT EXISTS(SELECT FROM old_{t} o WHERE o.id=b.id)"
        )
    high = one(c, "SELECT max(question_number) FROM new_questions")
    if high >= one(c, "SELECT last_value FROM questions_question_number_seq"):
        c.execute(
            "ALTER SEQUENCE questions_question_number_seq RESTART WITH %s", (high + 1,)
        )
    require(snapshot(c, spec, paper) == after, "post-merge mismatch")


def target_paper(pid, spec, payload):
    """仅使用逐卷明确批准的映射。保留原始审计证据，不对文本或 JSON 做替换。"""
    path = STATE / "approved-mappings.json"
    if not path.exists():
        return pid, None
    rule = json.loads(path.read_text()).get(pid)
    if not rule:
        return pid, None
    target = str(uuid.UUID(rule["target"]))
    require(target != pid and payload is not None, "invalid paper mapping")
    cols = spec["papers"][0]
    paper = dict(
        zip(cols, payload["papers"].decode().rstrip("\n").split("\t"), strict=True)
    )
    require(
        paper["id"] == pid
        and paper["source_provider"] == rule["provider"]
        and paper["source_external_id"] == rule["external_id"]
        and paper["canonical_url"] == rule["url"],
        "approved mapping source changed",
    )
    for table in ("papers", "import_jobs", "paper_questions", "audit_events"):
        field = spec[table][0].index("id" if table == "papers" else "paper_id")
        result = []
        for row in payload[table].splitlines():
            values = row.split(b"\t")
            if values[field] == pid.encode():
                values[field] = target.encode()
            result.append(b"\t".join(values) + b"\n")
        payload[table] = b"".join(result)
    return target, rule["approved_base"]


def index(conn, root, *, include_pending=False, check_files=False):
    result = {}
    with conn, conn.cursor() as c:
        spec = layout(c)
        targets = rows(
            c,
            """SELECT DISTINCT p.id::text,p.current_result_job_id IS NOT NULL FROM papers p
            LEFT JOIN import_jobs j ON p.id=j.paper_id AND j.status='succeeded'
            WHERE (j.id=p.current_result_job_id AND j.stage_outputs#>>'{question_review,status}'='finalized')
              OR (%s AND p.current_result_job_id IS NULL)
            ORDER BY 1""",
            (include_pending,),
        )
        for pid, final in targets:
            payload = snapshot(c, spec, pid)
            target_paper(pid, spec, payload)
            if check_files:
                for name, sha in files(payload, spec).items():
                    read_asset(root, name, sha)
            result[pid] = [fingerprint(payload), final]
    return result


def encode(b):
    return base64.b64encode(gzip.compress(b, compresslevel=2)).decode("ascii")


def decode(s):
    return gzip.decompress(base64.b64decode(s, validate=True))


def send(stream, body):
    stream.write(json.dumps(body, separators=(",", ":")).encode() + b"\n")
    stream.flush()


def get(stream):
    line = stream.readline()
    require(bool(line), "sync transport closed")
    return json.loads(line)


def install_asset(root, name, sha, content):
    require(digest(content) == sha, "asset checksum mismatch")
    path = root / name
    require(path.resolve() == path, "unsafe path")
    with tempfile.NamedTemporaryFile(dir=path.parent) as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
        # Hard-link installation never overwrites a conflicting local file.
        os.link(f.name, path)


class PaperConflict(RuntimeError):
    """单卷目标变化或有在途导入，仅跳过这一卷。"""


def server(conn, root, src, dst):
    while True:
        req = get(src)
        if req == "end":
            return
        if req == "baseline":
            send(dst, index(conn, root, include_pending=True, check_files=True))
            continue
        pid = str(uuid.UUID(req["paper"]))
        with conn, conn.cursor() as c:
            spec = layout(c)
            old = fingerprint(snapshot(c, spec, pid))
        if old not in (req["base"], req["next"]):
            send(dst, "conflict")
            continue
        missing = []
        for key, sha in req["assets"].items():
            require(
                FILE_KEY.fullmatch(key) and Path(key).name not in (".", ".."),
                "unsafe file key",
            )
            if os.path.lexists(root / key):
                read_asset(root, key, sha)
            else:
                missing.append(key)
        send(dst, missing)
        for key in missing:
            install_asset(root, key, req["assets"][key], decode(get(src)))
        incoming = {t: decode(b) for t, b in get(src).items()}
        require(
            fingerprint(incoming) == req["next"]
            and files(incoming, spec) == req["assets"],
            "payload mismatch",
        )
        from psycopg2.errors import UniqueViolation

        try:
            with conn, conn.cursor() as c:
                # The first statement takes the locks before acquiring the repeatable-read snapshot.
                c.execute(
                    "LOCK TABLE " + ",".join(TABLES) + " IN SHARE ROW EXCLUSIVE MODE"
                )
                before = snapshot(c, spec, pid)
                now = fingerprint(before)
                if now != req["next"]:
                    if now != req["base"] or one(
                        c,
                        """SELECT EXISTS(SELECT FROM import_jobs WHERE paper_id=%s AND
                        status IN ('queued','running','awaiting_region_review'))""",
                        (pid,),
                    ):
                        raise PaperConflict(pid)
                    merge(c, spec, pid, before, incoming)
        except (UniqueViolation, PaperConflict):
            # 目标同来源不同主键等冲突已由事务回滚，不让一套卷阻塞其余卷。
            send(dst, "conflict")
            continue
        send(dst, req["next"])


def save(state):
    with tempfile.NamedTemporaryFile(dir=STATE, mode="w", delete=False) as f:
        json.dump(state, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, STATE / "baseline.json")


def client(conn, root, mode):
    path = STATE / "baseline.json"
    init = mode == "init"
    require(path.exists() != init, "baseline required, do not reinitialize")
    state = {} if init else json.loads(path.read_text())
    local = index(conn, root, include_pending=init, check_files=init)
    changed = [p for p, (sha, final) in local.items() if final and sha != state.get(p)]
    print(
        f"finalized={sum(v[1] for v in local.values())} pending_changes={len(changed)}",
        flush=True,
    )
    if not init and not changed:
        return
    with subprocess.Popen(
        SSH + [REMOTE], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    ) as proc:
        dst, src = proc.stdin, proc.stdout
        if init:
            send(dst, "baseline")
            remote = get(src)
            state = {p: v[0] for p, v in local.items() if remote.get(p) == v}
            unequal = [
                p for p in local if p in remote and p not in state and local[p][1]
            ]
            require(not unequal, f"baseline differs: {unequal}")
            require(bool(state), "no matching baseline")
            print(
                f"common={len(state)} local_only={len(local) - len(state)} remote_only={len(remote) - len(state)}"
            )
            save(state)
        else:
            conflicts = []
            for pid in changed:
                with conn, conn.cursor() as c:
                    spec = layout(c)
                    payload = snapshot(c, spec, pid)
                target, approved_base = target_paper(pid, spec, payload)
                sha = fingerprint(payload)
                require(sha == local[pid][0], "local snapshot changed " + pid)
                assets = files(payload, spec)
                for key, h in assets.items():
                    read_asset(root, key, h)
                send(
                    dst,
                    dict(
                        paper=target,
                        base=state.get(pid, approved_base),
                        next=sha,
                        assets=assets,
                    ),
                )
                missing = get(src)
                if missing == "conflict":
                    conflicts.append(pid)
                    continue
                for key in missing:
                    send(dst, encode(read_asset(root, key, assets[key])))
                send(dst, {t: encode(b) for t, b in payload.items()})
                ack = get(src)
                if ack == "conflict":
                    conflicts.append(pid)
                    continue
                require(ack == sha, "commit unconfirmed")
                state[pid] = sha
                save(state)
                print(f"committed {pid} new_files={len(missing)}", flush=True)
        send(dst, "end")
        require(proc.wait(timeout=60) == 0, "receiver failed")
        if not init:
            require(not conflicts, f"production conflict, skipped papers: {conflicts}")


def main():
    os.umask(0o077)
    mode = sys.argv[1]
    require(mode in ("receive", "init", "run"), "use init or run")
    if mode == "receive":
        conn, root = db(True)
        with contextlib.closing(conn):
            server(conn, root, sys.stdin.buffer, sys.stdout.buffer)
        return
    os.chdir(Path(__file__).resolve().parents[2] / "backend")
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "running.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        conn, root = db(False)
        with contextlib.closing(conn):
            client(conn, root, mode)


if __name__ == "__main__":
    main()
