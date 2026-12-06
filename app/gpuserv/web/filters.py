"""Filtres d'affichage Jinja."""
from datetime import datetime
from decimal import Decimal

from markupsafe import Markup, escape

STATUS = {
    "active": ("Active", "ok"), "disabled": ("Désactivée", "muted"), "running": ("En service", "ok"),
    "starting": ("Démarrage", "info"), "stopping": ("Arrêt", "info"), "stopped": ("Arrêtée", "muted"),
    "failed": ("Échec", "bad"), "queued": ("En file", "info"), "pending": ("En attente", "info"),
    "deferred": ("Différé", "warn"), "completed": ("Terminé", "ok"), "cancelled": ("Annulé", "muted"),
    "ready": ("Prêt", "ok"), "evaluated": ("Évalué", "ok"), "published": ("Publié", "ok"),
    "archived": ("Archivé", "muted"), "registered": ("Enregistré", "muted"), "downloading": ("Téléchargement", "info"),
    "uploaded": ("Importé", "info"), "processing": ("Préparation", "info"), "invalid": ("Invalide", "bad"),
    "delivered": ("Livré", "info"), "verified": ("Vérifié", "ok"), "firing": ("Active", "bad"),
    "resolved": ("Résolue", "ok"), "warning": ("Attention", "warn"), "critical": ("Critique", "bad"),
    "paused": ("En pause", "warn"), "revoked": ("Révoquée", "muted"), "sent": ("Créditée", "ok"),
    "improved": ("Amélioré", "ok"), "regressed": ("Dégradé", "bad"), "inconclusive": ("Non concluant", "warn"),
    "info": ("Info", "info"), "error": ("Erreur", "bad"), "none": ("—", "muted"),
}


def status(value):
    label, kind = STATUS.get(value or "", (value or "—", "muted"))
    return Markup(f'<span class="badge {kind}">{escape(label)}</span>')


def dt(value, fmt="%d/%m/%Y %H:%M"):
    if not value:
        return "—"
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.rstrip("Z"))
        except ValueError:
            return value
    return value.strftime(fmt) + " UTC"


def mb(value):
    if value is None:
        return "—"
    value = float(value)
    return f"{value / 1024:.1f} Go" if value >= 1024 else f"{value:.0f} Mo"


def size(value):
    value = float(value or 0)
    for unit in ("o", "Ko", "Mo", "Go", "To"):
        if value < 1024 or unit == "To":
            return f"{value:.0f} {unit}" if unit == "o" else f"{value:.1f} {unit}"
        value /= 1024


def num(value, digits=0):
    if value is None or value == "":
        return "—"
    try:
        value = float(value)
    except (TypeError, ValueError):
        return str(value)
    text = f"{value:,.{digits}f}".replace(",", " ")
    return text.replace(".", ",")


def fcfa(value):
    try:
        amount = Decimal(str(value or 0))
    except Exception:
        return f"{value} F"
    text = f"{amount:,.2f}".replace(",", " ").replace(".", ",")
    return (text[:-3] if text.endswith(",00") else text) + " F"


def pct_class(value):
    """Classe de largeur w-0…w-100 (pas de style en ligne : CSP stricte)."""
    try:
        v = max(0, min(100, float(value or 0)))
    except (TypeError, ValueError):
        v = 0
    return f"w-{int(round(v / 5) * 5)}"


def register(app):
    app.jinja_env.filters.update(status=status, dt=dt, mb=mb, size=size, num=num, fcfa=fcfa, pct=pct_class)
