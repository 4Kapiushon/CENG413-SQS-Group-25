"""Database layer: one shared SQLAlchemy engine, built from DATABASE_URL.

Rules (docs/DECISIONS.md, ADR-001):
  - DATABASE_URL is injected by VibeHub when the Postgres component is linked.
    It is a secret: never log it or return it in a response.
  - Pool size comes from DB_POOL_MAX (default 5); pool_pre_ping reconnects after
    a Postgres restart instead of reusing a dead connection.
  - Connect timeout 5 s, statement timeout 10 s, so a slow database fails fast.
  - The engine is created on first use, so the app (and the tests) start fine
    without a database.
"""
import os
import threading
from collections.abc import Iterator

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

DEFAULT_POOL_MAX = 5
POOL_TIMEOUT_SECONDS = 10
CONNECT_TIMEOUT_SECONDS = 5
STATEMENT_TIMEOUT_MS = 10_000
READINESS_TIMEOUT_MS = 1_000

_engine: Engine | None = None
_session_factory: sessionmaker | None = None
_engine_lock = threading.Lock()


def database_configured() -> bool:
    return bool(os.environ.get("DATABASE_URL"))


def sqlalchemy_url(raw_url: str):
    """DATABASE_URL (postgres:// or postgresql://) -> URL for the psycopg 3 driver."""
    return make_url(raw_url).set(drivername="postgresql+psycopg")


def pool_max(env=os.environ) -> int:
    """DB_POOL_MAX as a positive int; anything else falls back to the default."""
    try:
        value = int(env.get("DB_POOL_MAX", ""))
    except ValueError:
        return DEFAULT_POOL_MAX
    return value if value > 0 else DEFAULT_POOL_MAX


def get_engine() -> Engine:
    """The shared engine, created on first use."""
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                _engine = create_engine(
                    sqlalchemy_url(os.environ["DATABASE_URL"]),
                    pool_size=pool_max(),
                    max_overflow=0,
                    pool_timeout=POOL_TIMEOUT_SECONDS,
                    pool_pre_ping=True,
                    connect_args={
                        "connect_timeout": CONNECT_TIMEOUT_SECONDS,
                        "options": f"-c statement_timeout={STATEMENT_TIMEOUT_MS}",
                    },
                )
    return _engine


def get_session() -> Iterator[Session]:
    """FastAPI dependency: one session per request, closed afterwards.

    Creating the session does not connect; the first query does.
    """
    global _session_factory
    factory = _session_factory
    if factory is None:
        engine = get_engine()  # takes _engine_lock itself; must not be called holding it
        with _engine_lock:
            if _session_factory is None:
                _session_factory = sessionmaker(bind=engine, expire_on_commit=False)
            factory = _session_factory
    with factory() as session:
        yield session


def check_database() -> None:
    """Readiness check: SELECT 1 with a 1 s statement timeout. Raises on failure."""
    with get_engine().connect() as conn:
        # set_config(..., true) is SET LOCAL (this transaction only), with the
        # value as a bound parameter: no SQL is built from strings.
        conn.execute(
            text("SELECT set_config('statement_timeout', :ms, true)"),
            {"ms": str(READINESS_TIMEOUT_MS)},
        )
        conn.execute(text("SELECT 1"))


def dispose_engine() -> None:
    """Close all pooled connections (called on shutdown)."""
    global _engine, _session_factory
    with _engine_lock:
        _session_factory = None
        if _engine is not None:
            _engine.dispose()
            _engine = None
