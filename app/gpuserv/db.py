"""Accès base de données : SQLAlchemy 2.0, une session par requête/tâche."""
from contextlib import contextmanager

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, scoped_session, sessionmaker


class Base(DeclarativeBase):
    pass


_engine = None
Session = scoped_session(sessionmaker(autoflush=True, expire_on_commit=False))


def make_engine(url, echo=False):
    kwargs = {"echo": echo, "future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    else:
        kwargs.update(pool_pre_ping=True, pool_size=10, max_overflow=20)
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()
    return engine


def init_engine(url, echo=False):
    global _engine
    _engine = make_engine(url, echo)
    Session.remove()
    Session.configure(bind=_engine)
    return _engine


def get_engine():
    return _engine


def is_postgres():
    return _engine is not None and _engine.dialect.name == "postgresql"


def create_all():
    from . import models  # noqa: F401  (enregistre les tables)
    Base.metadata.create_all(_engine)


def drop_all():
    from . import models  # noqa: F401
    Base.metadata.drop_all(_engine)


@contextmanager
def advisory_lock(engine, key):
    """Verrou inter-processus : consultatif sous PostgreSQL, verrou de fichier sous SQLite (développement)."""
    if engine is None:
        yield
        return
    if engine.dialect.name == "sqlite":
        path = engine.url.database
        if not path or path == ":memory:":
            yield
            return
        import fcntl
        with open(f"{path}.init.lock", "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)
        return
    if engine.dialect.name != "postgresql":
        yield
        return
    with engine.connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": key})
        conn.commit()
        try:
            yield
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
            conn.commit()


def lock_row(query, skip_locked=False):
    """SELECT … FOR UPDATE sur PostgreSQL (ignoré par SQLite, qui sérialise les écritures).
    ``skip_locked`` : plusieurs workers se partagent une file sans se bloquer ni traiter deux fois."""
    return query.with_for_update(skip_locked=skip_locked) if is_postgres() else query
