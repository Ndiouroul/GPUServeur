"""Connexions du service comptable : sa propre base, et une lecture seule de l'outbox opérationnelle."""
from sqlalchemy.orm import scoped_session, sessionmaker

from ..db import make_engine

AccSession = scoped_session(sessionmaker(autoflush=True, expire_on_commit=False))
_engine = None


def init(url, echo=False):
    global _engine
    _engine = make_engine(url, echo)
    AccSession.remove()
    AccSession.configure(bind=_engine)
    return _engine


def engine():
    return _engine


def create_all():
    from .models import AccBase
    AccBase.metadata.create_all(_engine)


def drop_all():
    from .models import AccBase
    AccBase.metadata.drop_all(_engine)


def is_postgres():
    return _engine is not None and _engine.dialect.name == "postgresql"
