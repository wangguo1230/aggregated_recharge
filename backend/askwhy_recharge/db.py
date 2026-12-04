"""接码服务的 SQLAlchemy 数据库基础设施。"""

from __future__ import annotations

from collections.abc import Iterator
import threading

from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .settings import load_askwhy_settings


class Base(DeclarativeBase):
    pass


_engine = None
_engine_url = ""
_engine_lock = threading.RLock()
SessionLocal = sessionmaker(autoflush=False, autocommit=False, expire_on_commit=False)


def configure_database(database_url: str) -> None:
    global _engine, _engine_url
    selected_url = str(database_url or "").strip()
    if not selected_url:
        raise RuntimeError("数据库连接不能为空")
    if not selected_url.startswith(("postgresql://", "postgresql+psycopg://", "postgresql+psycopg2://")):
        raise RuntimeError("接码服务只支持 PostgreSQL 数据库")
    with _engine_lock:
        if _engine is not None and _engine_url == selected_url:
            return
        if _engine is not None:
            _engine.dispose()
        _engine = create_engine(selected_url, pool_pre_ping=True, future=True)
        _engine_url = selected_url
        SessionLocal.configure(bind=_engine)


def _ensure_engine_current() -> None:
    configure_database(load_askwhy_settings().database_url)


def get_engine():
    _ensure_engine_current()
    return _engine


def init_askwhy_db() -> None:
    from . import models  # noqa: F401

    _ensure_engine_current()
    engine = get_engine()
    Base.metadata.create_all(bind=engine)
    # create_all 不会补建已有表的新索引；PostgreSQL 在线建立，避免阻塞接码写入。
    index = next(index for index in models.SmsReceiveRoundModel.__table__.indexes if index.name == "ix_sms_round_created")
    if engine.dialect.name == "postgresql":
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text('CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_sms_round_created ON sms_receive_rounds (created_at)'))
    else:
        index.create(bind=engine, checkfirst=True)


def get_db_session() -> Iterator[Session]:
    _ensure_engine_current()
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
