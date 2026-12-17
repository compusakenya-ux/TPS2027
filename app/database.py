"""SQLAlchemy 2.0 database engine, WAL configuration, and session management."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import DATA_DIR, UPLOADS_DIR, settings


class Base(DeclarativeBase):
    """Base declarative class for all Decision 2027 ORM models."""


def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: Any) -> None:
    """Enable WAL mode, foreign keys, and safe busy timeout on every SQLite connection."""
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA temp_store=MEMORY;")
        cursor.execute("PRAGMA busy_timeout=30000;")
    finally:
        cursor.close()


def create_engine_for_url(database_url: str, *, echo: bool = False) -> Engine:
    """Create a SQLAlchemy 2.0 engine compatible with SQLite (WAL) and PostgreSQL."""
    is_sqlite = database_url.startswith("sqlite")
    if is_sqlite:
        is_memory = database_url in ("sqlite://", "sqlite:///:memory:") or "mode=memory" in database_url
        kwargs: dict[str, Any] = {
            "echo": echo,
            "connect_args": {"check_same_thread": False, "timeout": 30},
            "future": True,
        }
        if is_memory:
            kwargs["poolclass"] = StaticPool
        else:
            raw_path = database_url.replace("sqlite:///", "", 1)
            db_file = Path(raw_path)
            if db_file.parent:
                db_file.parent.mkdir(parents=True, exist_ok=True)
        eng = create_engine(database_url, **kwargs)
        event.listen(eng, "connect", _configure_sqlite_connection)
        return eng

    return create_engine(
        database_url,
        echo=echo,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
        future=True,
    )


engine: Engine = create_engine_for_url(settings.DATABASE_URL)
SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
    class_=Session,
)


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a scoped database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db(bind_engine: Engine | None = None) -> None:
    """Create required directories and initialize all ORM tables."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

    # Ensure all model classes are registered on Base.metadata before create_all
    import app.models  # noqa: F401

    target_engine = bind_engine or engine
    Base.metadata.create_all(bind=target_engine)
