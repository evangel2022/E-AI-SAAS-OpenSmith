"""Database engine / session plumbing (SQLAlchemy 2.x + psycopg 3)."""

from __future__ import annotations

import logging
from collections.abc import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings

# Never let SQLAlchemy emit SQL statements/parameters to logs: bound values
# can contain run payloads or credentials.  Errors are logged explicitly by
# the application without payload data.
logging.getLogger("sqlalchemy").setLevel(logging.WARNING)
logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
logging.getLogger("sqlalchemy.pool").setLevel(logging.WARNING)


class Base(DeclarativeBase):
    pass


def _build_engine():
    settings = get_settings()
    connect_args: dict = {"connect_timeout": 5, "application_name": "opensmith"}
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_size=10,
        max_overflow=20,
        pool_recycle=1800,
        connect_args=connect_args,
        future=True,
    )


#: Process-wide engine.  Created lazily enough that importing the app does not
#: open a database connection (``/health`` and the settings validation work
#: even when PostgreSQL is down).
engine = _build_engine()

SessionLocal = sessionmaker(
    bind=engine,
    autoflush=False,
    autocommit=False,
    expire_on_commit=False,
    future=True,
)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: yield a request-scoped session and always close it."""

    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
