"""数据库引擎、会话工厂和 FastAPI 依赖。"""

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

# 异步引擎供 FastAPI 接口使用。
async_engine = create_async_engine(
    settings.DATABASE_URL_ASYNC,
    echo=settings.DEBUG,
    pool_size=20,
    max_overflow=10,
)

AsyncSessionLocal = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


# 同步引擎供 Celery 任务使用，避免后台任务里额外处理事件循环。
sync_engine = create_engine(
    settings.DATABASE_URL_SYNC,
    echo=settings.DEBUG,
    pool_size=10,
    max_overflow=5,
)

SyncSessionLocal = sessionmaker(
    bind=sync_engine,
    class_=Session,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """所有 ORM 模型共享的声明式基类。"""
    pass


async def get_async_session():
    """为每个 FastAPI 请求提供一个异步数据库会话。

    返回:
    可在接口中通过依赖注入使用的异步会话。

    说明:
    请求正常结束时提交事务，出现异常时回滚事务。
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def get_sync_session() -> Session:
    """创建同步数据库会话。

    返回:
    Celery 任务和同步服务函数可直接使用的 Session。
    """
    return SyncSessionLocal()
