"""Versioned S1 read fixture; v1 and its approved recordings stay unchanged."""
import hashlib
import json
import os
from pathlib import Path

from . import env_seed
from .format import canonical_bytes
from .model import ToolError

PROFILE = 'papers-read-v2'
BATCH = '40000000-0000-0000-0000-000000000001'


def fixture():
    """读取并返回 papers-read-v2 固定夹具的 JSON 内容。"""
    return json.loads((Path(__file__).parent / 'fixtures/papers-read-v2.json').read_text())


def checked(value):
    """校验传入夹具与 fixtures 文件完全一致，否则抛 INVALID_FIXTURE。"""
    if value != fixture():
        raise ToolError('INVALID_FIXTURE')
    return value


def identity(cursor):
    """确认当前库与用户属于允许的四个身份之一，否则抛 WRONG_DATABASE。"""
    cursor.execute('SELECT current_database(), current_user')
    if cursor.fetchone() not in (
        ('questionbank_parity', 'postgres'), ('questionbank_parity', 'parity_java_read'),
        ('questionbank_java_test', 'test_java'), ('questionbank_java_test', 'test_java_read'),
    ):
        raise ToolError('WRONG_DATABASE')


def seed(connection, storage, value):
    """在空库写入固定 PDF 与文件/批次/试卷/作业行并提交；失败时回滚并删除刚建的文件。"""
    value = checked(value)
    file = value['file']
    created_file = False
    pdf = env_seed.build_pdf()
    digest = hashlib.sha256(pdf).hexdigest()
    path = None
    try:
        with connection.cursor() as cursor:
            identity(cursor)
            for table in ('papers', 'files', 'import_jobs', 'import_batches', 'audit_events'):
                cursor.execute(f'SELECT count(*) FROM {table}')
                if cursor.fetchone() != (0,):
                    raise ToolError('DATABASE_NOT_EMPTY')
            path = env_seed._location(storage, file['storage_key'], create_parent=True)
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'wb') as output:
                created_file = True
                output.write(pdf)
            cursor.execute(env_seed.FILE_INSERT, (file['id'], file['storage_key'], file['filename'], len(pdf), digest, value['created_at']))
            cursor.execute('INSERT INTO import_batches(id,created_by,source,input_payload,created_at,updated_at) '
                           "VALUES (%s,%s,'local_upload','{}',%s,%s)",
                           (BATCH, '11111111-1111-1111-1111-111111111111', value['created_at'], value['created_at']))
            for paper in value['papers']:
                cursor.execute('INSERT INTO papers(id,paper_title,source_provider,subject,standard_file_id,content_hash,version,created_at,updated_at) '
                               "VALUES (%s,%s,'local_upload','math',%s,%s,%s,%s,%s)",
                               (paper['id'], paper['paper_title'], file['id'] if paper['with_pdf'] else None,
                                digest if paper['with_pdf'] else None, 1 if paper['job_id'] else 7,
                                value['created_at'], value['created_at'] if paper['job_id'] else '2026-01-02T00:00:00+00:00'))
                if paper['job_id']:
                    cursor.execute('INSERT INTO import_jobs(id,batch_id,paper_id,job_type,status,created_at,updated_at) '
                                   "VALUES (%s,%s,%s,'initial_import','succeeded',%s,%s)",
                                   (paper['job_id'], BATCH, paper['id'], value['created_at'], value['created_at']))
                    cursor.execute('UPDATE papers SET current_result_job_id=%s,created_by_job_id=%s WHERE id=%s',
                                   (paper['job_id'], paper['job_id'], paper['id']))
        connection.commit()  # Deferred current-result constraints must pass, not be disabled.
    except Exception:
        connection.rollback()
        if created_file:
            path.unlink()
        raise
    return {'status': 'ok'}


def readback(connection, storage, value):
    """核对 schema 版本、试卷指针与磁盘字节，返回可作指纹的读回证据。"""
    value = checked(value)
    with connection.cursor() as cursor:
        identity(cursor)
        cursor.execute('SELECT version_num FROM alembic_version ORDER BY version_num')
        heads = [row[0] for row in cursor.fetchall()]
        cursor.execute('SELECT p.id::text,p.paper_title,p.current_result_job_id::text,j.paper_id::text,j.status::text,p.standard_file_id::text '
                       'FROM papers p LEFT JOIN import_jobs j ON j.id=p.current_result_job_id ORDER BY p.id')
        pointers = cursor.fetchall()
        expected = sorted((p['id'], p['paper_title'], p['job_id'], p['id'] if p['job_id'] else None,
                           'succeeded' if p['job_id'] else None, value['file']['id'] if p['with_pdf'] else None) for p in value['papers'])
        if pointers != expected:
            raise ToolError('SAMPLE_MISMATCH')
        tables = {}
        for table in ('papers', 'files', 'import_jobs', 'import_batches'):
            cursor.execute(f'SELECT row_to_json(t)::text FROM {table} t ORDER BY row_to_json(t)::text')
            tables[table] = [json.loads(row[0]) for row in cursor.fetchall()]
    data = env_seed._file_bytes(env_seed._location(storage, value['file']['storage_key']))
    digest = hashlib.sha256(data).hexdigest()
    if data != env_seed.build_pdf() or len(tables['files']) != 1 or tables['files'][0]['sha256'] != digest:
        raise ToolError('SAMPLE_MISMATCH')
    facts = dict(tables=tables, file=dict(sha256=digest, size_bytes=len(data)))
    return dict(schema_heads=heads, fixture_sha256=hashlib.sha256(canonical_bytes(facts)).hexdigest(), readback=facts)
