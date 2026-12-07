"""Compte de l'administrateur système « dashwood » (commun à tous les projets Cons).

- **créé une seule fois, au bootstrap** : le compte propriétaire défini par l'environnement (DASH_* / ADMIN_*) est
  promu compte système et prend le nom d'utilisateur « dashwood » ; s'il existe déjà un compte système, rien n'est
  modifié (jamais de réinitialisation du mot de passe) ;
- **jamais manuellement** : un garde au niveau de la session SQLAlchemy refuse, hors bootstrap, toute création ou tout
  renommage vers « dashwood », toute modification du marqueur système et toute suppression de ce compte — quel que
  soit le chemin (inscription, invitation, profil, administration, API) ;
- **invisible** : pendant une requête web, toute recherche d'utilisateurs (listes, recherche, comptages, fiche par
  identifiant, jointures) exclut le compte système, sauf pour l'authentification (blueprint « auth ») et pour
  « dashwood » lui-même. Son nom affiché est « Système » pour les autres. Les tâches de fond (worker, bootstrap,
  alertes) le voient normalement.
"""
from contextlib import contextmanager
from contextvars import ContextVar

from sqlalchemy import event, func, inspect, select
from sqlalchemy.orm import Session as OrmSession, with_loader_criteria

SYSTEM_PSEUDO = "dashwood"
PUBLIC_NAME = "Système"
RESERVED_MESSAGE = "Ce nom d'utilisateur est réservé."
PROTECTED_MESSAGE = "Ce compte est protégé."

_CREATING = ContextVar("sysaccount_creating", default=False)
_BYPASS = ContextVar("sysaccount_bypass", default=False)
_INSTALLED = set()
_HIDE_KEY = "socle.sysaccount.hide"


def reserved(pseudo):
    return (pseudo or "").strip().lower() == SYSTEM_PSEUDO


@contextmanager
def creating():
    """Seul contexte où le compte système peut être créé ou promu (bootstrap)."""
    t1, t2 = _CREATING.set(True), _BYPASS.set(True)
    try:
        yield
    finally:
        _CREATING.reset(t1)
        _BYPASS.reset(t2)


@contextmanager
def visible():
    """Recherche explicite incluant le compte système (ex. authentification hors blueprint « auth »)."""
    t = _BYPASS.set(True)
    try:
        yield
    finally:
        _BYPASS.reset(t)


def viewer_is_system():
    try:
        from flask import g, has_app_context
        return bool(has_app_context() and getattr(g.get("user"), "is_system", False))
    except Exception:
        return False


def display_name(user, name):
    """Nom affiché : « Système » pour tout autre utilisateur que dashwood lui-même."""
    if getattr(user, "is_system", False) and not viewer_is_system():
        try:
            from flask import has_request_context
            if has_request_context():
                return PUBLIC_NAME
        except Exception:
            pass
    return name


def _hidden_now():
    if _BYPASS.get():
        return False
    try:
        from flask import g, has_request_context, request
    except Exception:
        return False
    if not has_request_context() or not request.environ.get(_HIDE_KEY):
        return False
    if request.blueprint == "auth":
        return False
    return not getattr(g.get("user"), "is_system", False)


def promote(session, User, user):
    """Bootstrap : fait de `user` (le propriétaire défini par l'environnement) le compte système « dashwood »,
    une seule fois. Doit être appelé dans `creating()`. Retourne le compte système ou None."""
    existing = session.scalar(select(User).where(User.is_system.is_(True)).limit(1))
    if existing is not None:
        return existing
    if user is None:
        return None
    other = session.scalar(select(User).where(func.lower(User.pseudo) == SYSTEM_PSEUDO, User.id != user.id))
    if other is not None:
        raise RuntimeError("Le nom « dashwood » est déjà porté par un autre compte : compte système non créé.")
    user.pseudo = SYSTEM_PSEUDO
    user.is_system = True
    session.flush()
    return user


def install(app, User, error_cls):
    """À appeler à la fin de create_app (après le chargement de l'utilisateur connecté)."""
    @app.before_request
    def _activate_filter():
        # Rattaché à la requête (et non à `g`, qui peut survivre à plusieurs requêtes dans un même contexte
        # d'application) : l'utilisateur connecté est déjà chargé par les before_request précédents.
        from flask import request
        request.environ[_HIDE_KEY] = True

    if User in _INSTALLED:
        return
    _INSTALLED.add(User)

    @event.listens_for(OrmSession, "do_orm_execute")
    def _hide(state):
        if not state.is_select or state.is_column_load or state.is_relationship_load:
            return
        if not _hidden_now():
            return
        state.statement = state.statement.options(with_loader_criteria(
            User, lambda cls: cls.is_system.is_(False), include_aliases=True, propagate_to_loaders=False))

    @event.listens_for(OrmSession, "before_flush")
    def _guard(session, flush_context, instances):
        if _CREATING.get():
            return
        for obj in session.new:
            if isinstance(obj, User) and (getattr(obj, "is_system", False) or reserved(obj.pseudo)):
                raise error_cls(RESERVED_MESSAGE)
        for obj in session.dirty:
            if not isinstance(obj, User):
                continue
            attrs = inspect(obj).attrs
            if attrs.is_system.history.has_changes():
                raise error_cls(PROTECTED_MESSAGE)
            h = attrs.pseudo.history
            if h.has_changes() and any(reserved(v) for v in list(h.added) + list(h.deleted)):
                raise error_cls(RESERVED_MESSAGE)
        for obj in session.deleted:
            if isinstance(obj, User) and getattr(obj, "is_system", False):
                raise error_cls(PROTECTED_MESSAGE)
