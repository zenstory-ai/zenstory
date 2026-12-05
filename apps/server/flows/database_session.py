"""
数据库会话管理

提供 Prefect 任务中使用的数据库会话上下文管理器
"""
import os
from contextlib import contextmanager

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlmodel import Session

# 加载 .env 文件（Prefect worker 不会自动加载）
load_dotenv()

# 创建专用于 Prefect flows 的数据库引擎（仅支持 PostgreSQL）
DATABASE_URL = os.getenv("DATABASE_URL", "")
if not DATABASE_URL.startswith("postgresql"):
    raise RuntimeError(
        "PostgreSQL DATABASE_URL is required for Prefect flows (SQLite is no longer supported)."
    )
is_postgres: bool = True

# 拆解流程可运行数十分钟：取连接前探活，并在服务端/代理断开空闲连接之前
# 主动回收（与 API 端 database.py 的 pool_recycle 一致）。
POSTGRES_POOL_RECYCLE_SECONDS = 1800


def _build_engine(database_url: str):
    if not database_url.startswith("postgresql"):
        raise ValueError(
            "Prefect flows require a PostgreSQL DATABASE_URL (SQLite is no longer supported)."
        )
    # PostgreSQL - use psycopg3 (psycopg) driver
    pg_url = database_url.replace("postgresql://", "postgresql+psycopg://", 1)
    if pg_url.startswith("postgresql+asyncpg://"):
        pg_url = pg_url.replace("postgresql+asyncpg://", "postgresql+psycopg://", 1)
    existing_options = make_url(pg_url).query.get("options", "")
    if isinstance(existing_options, tuple):
        existing_options = " ".join(existing_options)
    sync_options = " ".join(part for part in (existing_options.strip(), "-c timezone=UTC") if part)
    return create_engine(
        pg_url,
        connect_args={"options": sync_options},
        pool_size=5,
        max_overflow=0,
        pool_pre_ping=True,
        pool_recycle=POSTGRES_POOL_RECYCLE_SECONDS,
    )


_prefect_engine = _build_engine(DATABASE_URL)


@contextmanager
def get_prefect_db_session():
    """为 Prefect flows 提供数据库会话"""
    with Session(_prefect_engine) as session:
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise


def create_prefect_session() -> Session:
    """独立 session（调用方负责 close），供用量记账等不能复用任务 session 的写入。"""
    return Session(_prefect_engine)


# 别名，兼容旧代码
get_db_session = get_prefect_db_session
