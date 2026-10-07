"""模型调用明细保留期维护角色的独立建立/最小授权/前态种入（J3-2 收尾）。

维护任务 ``maintain_metrics_batch`` 要求连接身份恰好是
``math_agent_audit_maintenance``：三个 append-only 守卫函数与
``model_metric_daily`` 的维护触发器都以 ``current_user`` 判定。迁移不创建角色、
不设口令、不授予 DELETE（见 0029/0034/0037），因此隔离库里必须由 **独立 seed**
以 owner 身份建角色并只授该角色真正需要的最小权限，再用它种入前态。

两个连接身份分工明确：
- owner 连接：建角色/授权；写 ``audit_events``、``model_call_attempts``、
  ``model_call_outcomes``（这三者的 INSERT 守卫只拦 UPDATE/DELETE）。
- maintenance 连接：写 ``model_metric_daily`` —— 它的 BEFORE INSERT 触发器要求
  ``current_user`` 就是维护角色，owner 也写不进去。

口令只从环境变量读，绝不写死；本模块不读取日常 ``.env``，也不连日常库。

本模块在隔离 worker 里以 ``python -I -B`` 运行，因此顶层只依赖标准库：SQLAlchemy
的 ``text()`` 延迟到真正执行的行插入函数里再导入，纯策略函数（``role_statements``/
``maintenance_dsn``）在没有任何第三方包时也能导入与断言。
"""

import os
import re
from datetime import date, datetime, timedelta, timezone

from tools.migration_parity.model import ToolError

MAINTENANCE_ROLE = "math_agent_audit_maintenance"
# 维护角色口令的唯一合法形状：由隔离 runner 用 HMAC-SHA256 派生的 64 位小写十六进制。
# 口令必须先通过这个闭包校验才允许进入任何 SQL 文本，因此不存在任意口令插值。
SECRET_PATTERN = re.compile(r"[a-f0-9]{64}")
# 维护角色需要的表：明细（读+改聚合标记+删）、汇总（读+写+删）、模型配置审计（删）。
READ_TABLES = ("model_call_attempts", "model_call_outcomes", "model_metric_daily",
               "audit_events")
WRITE_TABLES = ("model_call_attempts", "model_call_outcomes", "model_metric_daily")
DELETE_TABLES = ("model_call_attempts", "model_call_outcomes", "model_metric_daily",
                 "audit_events")
# 行锁所需的列级写权限：PostgreSQL 的 `SELECT … FOR UPDATE SKIP LOCKED` 要求被锁关系上
# 有 UPDATE 权限（表级或列级皆可）。审计明细表的清理会先按 id 加行锁，但 audit_events
# 是 append-only 审计表，因此这里只授**列级** UPDATE(id)，够行锁用即可，绝不给整表
# UPDATE。现行触发器会放行维护身份，业务列不可修改由列级权限保证；非模型审计的
# 保留由维护任务的 entity_type 过滤保证，不能误称为触发器对维护身份的额外限制。
LOCK_COLUMNS = {"audit_events": ("id",)}
# 允许建维护角色的库名闭包：库名会拼进 SQL，因此只能是这三个精确值。
IDENTITIES = ("questionbank_parity", "questionbank_java_test", "questionbank_test")


class _Sql(str):
    """参数化 SQL 文本。

    真源是普通字符串（``-S`` 下无需 SQLAlchemy 即可构造与断言）；真正执行时才在
    ``seed_rows``/``seed_unaggregated`` 里交给 ``text()`` 变成可执行子句。
    """


ATTEMPT_INSERT = _Sql(
    "INSERT INTO model_call_attempts(attempt_id,logical_call_id,purpose,model,operation,status,"
    "duration_ms,usage_estimated,created_at,aggregated_at)"
    " VALUES (:id,:logical,:purpose,'global:retention-fixture',:operation,:status,"
    "1,true,:created,:aggregated)")
OUTCOME_INSERT = _Sql(
    "INSERT INTO model_call_outcomes(logical_call_id,purpose,model,operation,status,duration_ms,"
    "created_at,aggregated_at)"
    " VALUES (:id,:purpose,'global:retention-fixture',:operation,:status,1,:created,:aggregated)")
DAILY_INSERT = _Sql(
    "INSERT INTO model_metric_daily(id,day,purpose,revision_id,model,operation,attempts,"
    "duration_sum_ms,total_tokens,known_usage_count,unknown_usage_count,estimated_usage_count,"
    "succeeded_calls,failed_calls,cancelled_calls,rejected_calls,aggregated_at)"
    " VALUES (:id,:day,:purpose,NULL,'global:retention-fixture',:operation,0,0,0,0,0,0,0,0,0,0,"
    ":aggregated)")
AUDIT_INSERT = _Sql(
    "INSERT INTO audit_events(id,entity_type,entity_id,action,created_at)"
    " VALUES (:id,:entity,:entity_id,:action,:created)")


def password() -> str:
    """维护角色口令；缺失即视为配置错误，不退回固定值。"""
    configured = os.environ.get("METRICS_MAINTENANCE_PASSWORD", "")
    if not configured.strip() or len(configured) < 16:
        raise ToolError("METRICS_MAINTENANCE_PASSWORD_MISSING")
    return configured


def _checked_secret(secret: str) -> str:
    """只放行 64 位小写十六进制口令；这是口令进入 SQL 文本前的唯一闸门。"""
    if type(secret) is not str or SECRET_PATTERN.fullmatch(secret) is None:
        raise ToolError("MAINTENANCE_ROLE_PASSWORD_WEAK")
    return secret


def _checked_database(database: str) -> str:
    """只放行闭包内的精确库名，杜绝把库名当标识符注入。"""
    if type(database) is not str or database not in IDENTITIES:
        raise ToolError("WRONG_DATABASE")
    return database


def _lock_grant(table: str, column: str) -> str:
    """列级行锁授权语句：唯一的行锁授权真源，供建角色与重建 schema 两路复用。"""
    return f"GRANT UPDATE ({column}) ON TABLE public.{table} TO {MAINTENANCE_ROLE}"


def schema_grants() -> tuple[str, ...]:
    """重建隔离 schema 后重授同一份表权限；不建角色、不改口令、不授 DDL。"""
    return (
        (f"GRANT USAGE ON SCHEMA public TO {MAINTENANCE_ROLE};",)
        + tuple(f"GRANT SELECT ON TABLE public.{table} TO {MAINTENANCE_ROLE};"
                for table in READ_TABLES)
        + tuple(f"GRANT INSERT, UPDATE ON TABLE public.{table} TO {MAINTENANCE_ROLE};"
                for table in WRITE_TABLES)
        + tuple(f"GRANT DELETE ON TABLE public.{table} TO {MAINTENANCE_ROLE};"
                for table in DELETE_TABLES)
        + tuple(f"{_lock_grant(table, column)};"
                for table, columns in LOCK_COLUMNS.items() for column in columns)
        + tuple(f"REVOKE TRUNCATE, REFERENCES, TRIGGER ON TABLE public.{table} "
                f"FROM {MAINTENANCE_ROLE};" for table in READ_TABLES)
    )


def role_statements(database: str, secret: str) -> str:
    """维护角色的建角色 + 最小授权 SQL（供以 postgres 身份执行的 provision 拼接）。

    幂等：角色不存在时 CREATE，存在时 ALTER 刷新口令与属性；两者都在同一个
    ``DO`` 守卫里按 ``pg_roles`` 判定，重复执行结果一致。授权只到维护任务真正需要的
    粒度（明细/汇总的 SELECT/INSERT/UPDATE/DELETE，模型审计的 SELECT/DELETE，以及
    ``audit_events`` 仅够行锁的列级 ``UPDATE (id)``），并显式 REVOKE
    TRUNCATE/REFERENCES/TRIGGER，不授任何 DDL 或库级写权限。

    口令与库名都必须先通过闭包校验（64 位小写十六进制 / 三个精确库名之一），因此
    这里不存在任意口令或任意标识符的 SQL 插值。
    """

    database = _checked_database(database)
    secret = _checked_secret(secret)
    statements = (
        "DO $retention$\n"
        "BEGIN\n"
        f"  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{MAINTENANCE_ROLE}') THEN\n"
        f"    ALTER ROLE {MAINTENANCE_ROLE} WITH LOGIN NOSUPERUSER NOCREATEDB "
        f"NOCREATEROLE NOINHERIT PASSWORD '{secret}';\n"
        "  ELSE\n"
        f"    CREATE ROLE {MAINTENANCE_ROLE} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
        f"NOINHERIT PASSWORD '{secret}';\n"
        "  END IF;\n"
        "END $retention$;\n"
        f"GRANT CONNECT ON DATABASE {database} TO {MAINTENANCE_ROLE};\n"
        f"\\connect {database}\n"
    )
    return statements + "\n".join(schema_grants()) + "\n"


def provision_role(connection) -> None:
    """以数据库管理员（postgres）连接幂等建立维护角色并只授最小权限。

    迁移不创建角色，因此这是隔离库里唯一的角色来源；重复调用只刷新口令与授权，
    不产生第二份事实源。**不是超级用户就没有建角色权限**，因此这里显式拒绝。
    """
    secret = password()
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_database(), current_user")
        database, user = cursor.fetchone()
        if database not in IDENTITIES:
            raise ToolError("WRONG_DATABASE")
        cursor.execute("SELECT rolsuper FROM pg_roles WHERE rolname=%s", (user,))
        row = cursor.fetchone()
        if row is None or row[0] is not True:
            raise ToolError("MAINTENANCE_ROLE_REQUIRES_OWNER")
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (MAINTENANCE_ROLE,))
        if cursor.fetchone() is None:
            cursor.execute(
                f"CREATE ROLE {MAINTENANCE_ROLE} LOGIN NOSUPERUSER NOCREATEDB "
                f"NOCREATEROLE NOINHERIT PASSWORD %s", (secret,))
        else:
            cursor.execute(f"ALTER ROLE {MAINTENANCE_ROLE} WITH LOGIN NOSUPERUSER "
                           f"NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD %s", (secret,))
        cursor.execute(f"GRANT CONNECT ON DATABASE {database} TO {MAINTENANCE_ROLE}")
        cursor.execute(f"GRANT USAGE ON SCHEMA public TO {MAINTENANCE_ROLE}")
        for table in READ_TABLES:
            cursor.execute(f"GRANT SELECT ON TABLE public.{table} TO {MAINTENANCE_ROLE}")
        for table in WRITE_TABLES:
            cursor.execute(f"GRANT INSERT, UPDATE ON TABLE public.{table} TO {MAINTENANCE_ROLE}")
        for table in DELETE_TABLES:
            cursor.execute(f"GRANT DELETE ON TABLE public.{table} TO {MAINTENANCE_ROLE}")
        # 行锁列级授权复用与 schema_grants/role_statements 同一份真源，避免路径漂移。
        for table, columns in LOCK_COLUMNS.items():
            for column in columns:
                cursor.execute(_lock_grant(table, column))
        for table in READ_TABLES:
            cursor.execute(f"REVOKE TRUNCATE, REFERENCES, TRIGGER ON TABLE public.{table} "
                           f"FROM {MAINTENANCE_ROLE}")
    connection.commit()


def maintenance_dsn(host: str, port: int, database: str, secret: str) -> str:
    """维护角色的同步 DSN；字段形状与 ``maintenance_database_url()`` 的校验一致。"""
    database = _checked_database(database)
    secret = _checked_secret(secret)
    return (f"postgresql+psycopg2://{MAINTENANCE_ROLE}:{secret}"
            f"@{host}:{port}/{database}")


def _closed_before(now: datetime | None) -> datetime:
    moment = (now or datetime(2026, 10, 8, 12, 0, tzinfo=timezone.utc)).astimezone(timezone.utc)
    return moment.replace(hour=0, minute=0, second=0, microsecond=0)


def seed_rows(owner, maintenance, *, now: datetime | None = None) -> dict:
    """种入保留期前态；时间戳相对固定 now，使断言与运行日期无关。

    ``owner``（SQLAlchemy Session）写明细/审计，``maintenance`` 写每日汇总 —— 汇总表的
    BEFORE INSERT 触发器只放行维护角色，owner 也写不进去。

    覆盖：已聚合的过期诊断明细、未聚合的过期诊断明细、生产对话明细（聚合与否）、
    未过期的诊断明细、未聚合的未来明细、以及模型配置审计与题库审计（后者不可删）。
    """
    from sqlalchemy import text  # 延迟导入：纯策略函数在 -S 下也必须可导入

    closed_before = _closed_before(now)
    old = closed_before - timedelta(days=60)      # 早于 raw_before（默认 30 天）
    recent = closed_before - timedelta(days=7)    # 晚于 raw_before，未过期
    future = closed_before + timedelta(days=1)    # 晚于 closed_before，永不聚合
    attempts = [
        ("a0000000-0000-4000-8000-00000000a001", "provider_test", old, old),
        ("a0000000-0000-4000-8000-00000000a002", "production_chat", old, old),
        ("a0000000-0000-4000-8000-00000000a003", "provider_test", recent, recent),
        ("a0000000-0000-4000-8000-00000000a004", "provider_test", old, None),
        ("a0000000-0000-4000-8000-00000000a005", "provider_test", future, None),
    ]
    outcomes = [
        ("a0000000-0000-4000-8000-00000000b001", "provider_test", old, old),
        ("a0000000-0000-4000-8000-00000000b002", "production_chat", old, old),
        ("a0000000-0000-4000-8000-00000000b003", "provider_test", recent, None),
    ]
    daily = [
        ("a0000000-0000-4000-8000-00000000c001", date(2020, 1, 1), "provider_test", old),
        # 与 b003 的聚合日错开一天，避免 upsert 合并掩盖各自断言。
        ("a0000000-0000-4000-8000-00000000c002", date(2026, 10, 2), "provider_test", recent),
    ]
    audit = [
        ("a0000000-0000-4000-8000-00000000d001", "model_provider", date(2020, 1, 1)),
        ("a0000000-0000-4000-8000-00000000d002", "paper", date(2020, 1, 1)),
        ("a0000000-0000-4000-8000-00000000d003", "model_binding", date(2026, 10, 1)),
    ]
    for identifier, operation, created, aggregated in attempts:
        owner.execute(text(ATTEMPT_INSERT), {
            "id": identifier, "logical": identifier,
            "purpose": "question_split" if operation == "production_chat" else "llm_analyzer",
            "operation": operation, "status": "succeeded",
            "created": created, "aggregated": aggregated})
    for identifier, operation, created, aggregated in outcomes:
        owner.execute(text(OUTCOME_INSERT), {
            "id": identifier,
            "purpose": "question_split" if operation == "production_chat" else "llm_analyzer",
            "operation": operation, "status": "succeeded",
            "created": created, "aggregated": aggregated})
    for identifier, entity, day in audit:
        owner.execute(text(AUDIT_INSERT), {
            "id": identifier, "entity": entity,
            "entity_id": "a0000000-0000-4000-8000-00000000e001", "action": "fixture.seed",
            "created": datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)})
    owner.commit()
    for identifier, day, operation, aggregated in daily:
        maintenance.execute(text(DAILY_INSERT), {
            "id": identifier, "day": day, "purpose": "llm_analyzer",
            "operation": operation, "aggregated": aggregated})
    maintenance.commit()
    return {"seeded": {"attempts": len(attempts), "outcomes": len(outcomes),
                       "daily": len(daily), "audit": len(audit)},
            "closed_before": closed_before.isoformat()}


def seed_unaggregated(owner, *, count: int = 3, now: datetime | None = None) -> dict:
    """只种入若干「过期未聚合」诊断明细，用于批量与幂等验收。"""
    from sqlalchemy import text  # 延迟导入：纯策略函数在 -S 下也必须可导入

    closed_before = _closed_before(now)
    old = closed_before - timedelta(days=60)
    identifiers = [f"a0000000-0000-4000-8000-0000000f{i:04d}" for i in range(count)]
    for identifier in identifiers:
        owner.execute(text(ATTEMPT_INSERT), {
            "id": identifier, "logical": identifier, "purpose": "llm_analyzer",
            "operation": "provider_test", "status": "succeeded",
            "created": old, "aggregated": None})
    owner.commit()
    return {"seeded": {"attempts": len(identifiers)}, "closed_before": closed_before.isoformat()}
