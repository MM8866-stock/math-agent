"""Fresh PostgreSQL account identity and effective privilege checks (no app imports).

两个账号职责分离：
- `test_java_read`：IT 验证连接、前后快照与零写读回，必须拒绝一切写。
- `test_java_app`：生产等价的应用/参考连接，SELECT 全部业务表，且**只**在行锁
  所需表上持有 UPDATE；INSERT/DELETE/DDL 仍由服务器 ACL 以 42501 拒绝。
"""
from .test_env_policy import require

APPLICATION = 'test_java_app'
READ_ONLY = 'test_java_read'
# 行锁表由 test_docker_environment.APPLICATION_LOCK_TABLES 定义；这里独立重复一次，
# 使两侧不一致时读回检查失败，而不是静默放宽。
LOCK_TABLES = ('import_jobs', 'papers', 'questions', 'files', 'model_purpose_controls',
               'processing_artifacts', 'review_policies', 'question_candidates',
               'paper_questions', 'model_providers',
               'model_provider_revisions', 'model_bindings', 'model_provider_models',
               'model_call_attempts', 'import_batches', 'import_batch_items')
# 应用账号仅在这些表上持有 INSERT（追加审计、替换配图引用）；其余 INSERT 由服务器拒绝。
INSERT_TABLES = ('audit_events', 'question_figure_references', 'review_policies',
                'questions', 'paper_questions', 'question_embeddings',
                'model_provider_revisions', 'model_providers', 'model_provider_models',
                'model_bindings', 'import_batches', 'import_jobs')
# 应用账号仅在这些表上持有 DELETE（删除旧向量行、替换前的旧引用行）。
DELETE_TABLES = ('question_embeddings', 'question_figure_references', 'question_candidates',
                'paper_questions', 'questions', 'processing_artifacts', 'import_split_windows',
                'import_jobs', 'papers', 'files', 'import_batches', 'model_providers',
                'model_bindings', 'embedding_rebuild_jobs', 'embedding_refresh_failures')


def _connect(name, user, password):
    import psycopg2
    return psycopg2.connect(host='pg', port=5432, dbname=name, user=user,
                            password=password, connect_timeout=5)


def _common_role_checks(cursor, user, head):
    cursor.execute('SELECT current_database(),current_user,version_num FROM public.alembic_version')
    require(cursor.fetchall() == [('questionbank_java_test', user, head)])
    cursor.execute('SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,rolinherit '
                   'FROM pg_roles WHERE rolname=current_user')
    require(cursor.fetchone() == (False,) * 6)
    cursor.execute('SELECT count(*) FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname=current_user)')
    require(cursor.fetchone() == (0,))
    cursor.execute("SELECT has_database_privilege(current_user,current_database(),'CREATE'), "
                   "has_database_privilege(current_user,current_database(),'TEMP')")
    require(cursor.fetchone() == (False, False))
    cursor.execute("SELECT count(*) FROM pg_namespace WHERE nspname !~ '^pg_' "
                   "AND nspname <> 'information_schema' AND has_schema_privilege(current_user,oid,'CREATE')")
    require(cursor.fetchone() == (0,))
    cursor.execute("SELECT count(*) FROM pg_database WHERE datname <> current_database() "
                   "AND has_database_privilege(current_user,oid,'CONNECT')")
    require(cursor.fetchone() == (0,))
    cursor.execute("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace "
                   "WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND p.prosecdef "
                   "AND has_function_privilege(current_user,p.oid,'EXECUTE')")
    require(cursor.fetchone() == (0,))
    cursor.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                   "WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' AND c.relkind='S' "
                   "AND has_sequence_privilege(current_user,c.oid,'USAGE,UPDATE')")
    require(cursor.fetchone() == (0,))


def _read_only(manifest, credentials):
    with _connect('questionbank_java_test', READ_ONLY, credentials['password']) as connection, connection.cursor() as cursor:
        _common_role_checks(cursor, READ_ONLY, manifest['databases']['schema_head'])
        cursor.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                       "WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' "
                       "AND c.relkind IN ('r','p','v','m','f') AND ((n.nspname='public' AND NOT has_table_privilege(current_user,c.oid,'SELECT')) "
                       "OR has_table_privilege(current_user,c.oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER') "
                       "OR has_any_column_privilege(current_user,c.oid,'INSERT,UPDATE,REFERENCES'))")
        require(cursor.fetchone() == (0,))
        cursor.execute('SELECT count(*) FROM public.papers')
        cursor.fetchone()
    return dict(database='questionbank_java_test', user=READ_ONLY, read_only=True)


def _application(manifest, credentials):
    """应用账号：可加锁，但除行锁表外没有任何写权限，也没有 DDL。"""
    connection = _connect('questionbank_java_test', APPLICATION, credentials['password'])
    try:
        connection.autocommit = True
        with connection.cursor() as cursor:
            _common_role_checks(cursor, APPLICATION, manifest['databases']['schema_head'])
            # 所有 public 业务表都必须可 SELECT，否则生产读路径会在隔离环境假红。
            cursor.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                           "WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f') "
                           "AND NOT has_table_privilege(current_user,c.oid,'SELECT')")
            require(cursor.fetchone() == (0,))
            # UPDATE 只允许出现在行锁表上，逐表列出而不是只数个数。
            cursor.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                           "WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' "
                           "AND c.relkind IN ('r','p','v','m','f') AND has_table_privilege(current_user,c.oid,'UPDATE') "
                           "ORDER BY c.relname")
            require(cursor.fetchall() == [(name,) for name in sorted(LOCK_TABLES)])
            # 除允许的两类表外，其余写权限与列级写权限都不存在。
            cursor.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                           "WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' "
                           "AND c.relkind IN ('r','p','v','m','f') "
                           "AND has_table_privilege(current_user,c.oid,'INSERT') ORDER BY c.relname")
            require(cursor.fetchall() == [(name,) for name in sorted(INSERT_TABLES)])
            # DELETE 同样逐表列出；TRUNCATE/REFERENCES/TRIGGER 一律不得存在。
            cursor.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                           "WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' "
                           "AND c.relkind IN ('r','p','v','m','f') "
                           "AND has_table_privilege(current_user,c.oid,'DELETE') ORDER BY c.relname")
            require(cursor.fetchall() == [(name,) for name in sorted(DELETE_TABLES)])
            cursor.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                           "WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' "
                           "AND c.relkind IN ('r','p','v','m','f') "
                           "AND has_table_privilege(current_user,c.oid,'TRUNCATE,REFERENCES,TRIGGER')")
            require(cursor.fetchone() == (0,))
            cursor.execute("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                           "WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema' "
                           "AND c.relkind IN ('r','p','v','m','f') AND c.relname <> ALL(%s) "
                           "AND has_any_column_privilege(current_user,c.oid,'INSERT,UPDATE,REFERENCES')",
                           (list(LOCK_TABLES) + list(INSERT_TABLES) + list(DELETE_TABLES),))
            require(cursor.fetchone() == (0,))
            # 行锁必须真实生效：与 Python 题目详情、审核候选变更、用途控制与配图校验的
            # SELECT ... FOR UPDATE 等价。各表主键列不同（model_purpose_controls 用 purpose），
            # 因此按整行取一行加锁，不假设统一的 id 列。
            for table in LOCK_TABLES:
                cursor.execute(f'SELECT * FROM public.{table} LIMIT 1 FOR UPDATE')
                cursor.fetchall()
            # audit_events.id 无服务器默认值（Python 由客户端生成 uuid4），因此不做插入探针；
            # 上面的权限矩阵已逐表断言 INSERT 恰好只出现在 APPL INSERT 表上。
        # 被拒绝的写操作必须由服务器 ACL 以 42501 拒绝，而不是客户端 DSN 白名单。
        denials = (
            # model_providers/model_provider_models 现在有创建路径所需的 INSERT；
            # 仍必须拒绝未授权表的写入。
            "INSERT INTO public.embedding_rebuild_jobs (id, old_binding_id, new_binding_id,"
            " status, total_count, processed_count, failed_count, progress, cancel_requested,"
            " retry_count, created_by) VALUES (gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),"
            " 'queued',0,0,0,0,false,0,gen_random_uuid())",
            # model_bindings 现在有绑定删除所需的 DELETE；仍必须拒绝未授权表的删除。
            "DELETE FROM public.model_provider_revisions WHERE false",
            # question_candidates 现在有批量删除所需的 DELETE；仍必须拒绝 TRUNCATE。
            "TRUNCATE public.question_candidates",
            # import_batches 现在有删除空批次所需的 DELETE；改用仍未授权的表做探针。
            "DELETE FROM public.model_provider_models WHERE false",
            "TRUNCATE public.audit_events",
        )
        for statement in denials:
            try:
                with connection.cursor() as denied:
                    denied.execute(statement)
            except Exception as error:
                require(getattr(error, 'pgcode', None) == '42501')
            else:
                require(False)
    finally:
        connection.close()
    return dict(application_user=APPLICATION, application_lock=True)


def verify(manifest, credentials, application_credentials):
    """校验只读与应用两个账号的身份、权限矩阵与跨槽拒绝，返回读回结果。"""
    head = manifest['databases']['schema_head']
    result = _read_only(manifest, credentials)
    result.update(_application(manifest, application_credentials))
    # 两个账号都不得连到本槽之外的库。
    for name in ('questionbank', 'questionbank_test'):
        for user, password in ((READ_ONLY, credentials['password']),
                               (APPLICATION, application_credentials['password'])):
            try:
                unexpected = _connect(name, user, password)
            except Exception:
                continue
            unexpected.close()
            require(False)
    result['schema_head'] = head
    result['cross_slot_denied'] = True
    return result
