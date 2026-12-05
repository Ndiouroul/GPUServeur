from datetime import datetime
from zoneinfo import ZoneInfo

from flask import g, url_for
from markupsafe import Markup, escape
from sqlalchemy import func, select

from ..utils import fcfa, fmt_qty, utcnow


def register(app):
    tz = ZoneInfo(app.config.get("TIMEZONE", "Africa/Dakar"))

    @app.template_filter("fcfa")
    def _fcfa(value):
        return fcfa(value or 0)

    @app.template_filter("qty")
    def _qty(value):
        return fmt_qty(value or 0)

    @app.template_filter("dt")
    def _dt(value, fmt="%d/%m/%Y %H:%M"):
        if not value:
            return "—"
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if isinstance(value, datetime):
            value = value.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz) if value.tzinfo is None else value.astimezone(tz)
        return value.strftime(fmt)

    @app.template_filter("media")
    def _media(key):
        return url_for("public.media", key=key) if key else ""

    @app.template_filter("nl2br")
    def _nl2br(text):
        return Markup("<br>".join(escape(text or "").split("\n")))

    @app.template_filter("initials")
    def _initials(name):
        parts = [p for p in (name or "?").replace("-", " ").split() if p]
        return "".join(p[0] for p in parts[:2]).upper() or "?"

    @app.context_processor
    def inject():
        from ..models import Notification
        from ..services import access
        from ..db import Session
        user = getattr(g, "user", None)
        unread = 0
        if user:
            unread = Session.scalar(select(func.count()).select_from(Notification).where(
                Notification.user_id == user.id, Notification.read_at.is_(None))) or 0
        roles = access.role_names(user) if user else set()
        return {"current_user": user, "unread_notifications": unread, "now": utcnow(), "user_roles": roles,
                "is_staff": bool(roles), "is_merchant": bool(user and access.merchant_for(user)),
                "ROLES": access.ROLES, "has_any": lambda *names: bool(roles & set(names))}
