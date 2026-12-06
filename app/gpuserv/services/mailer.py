"""Envoi des e-mails d'alerte à l'administrateur (README §19.3, §19.4).

Sans configuration SMTP, le message est journalisé (sans secret) : le développement reste possible.
"""
import logging
import smtplib
import ssl
from email.message import EmailMessage

from flask import current_app

log = logging.getLogger("gpuserv.mail")


def configured():
    cfg = current_app.config
    return bool(cfg.get("MAIL_SERVER") and cfg.get("ALERT_EMAIL_TO") and not cfg.get("TESTING"))


def send(subject, text, to=None):
    cfg = current_app.config
    to = to or cfg.get("ALERT_EMAIL_TO")
    if not configured() or not to:
        log.warning("[e-mail non envoyé — SMTP non configuré] sujet=%s", subject)
        return False
    msg = EmailMessage()
    msg["Subject"] = subject[:200]
    msg["From"] = cfg.get("MAIL_DEFAULT_SENDER") or cfg.get("MAIL_USERNAME")
    msg["To"] = to
    msg.set_content(text)
    try:
        if cfg.get("MAIL_USE_SSL"):
            server = smtplib.SMTP_SSL(cfg["MAIL_SERVER"], cfg["MAIL_PORT"], context=ssl.create_default_context(),
                                      timeout=20)
        else:
            server = smtplib.SMTP(cfg["MAIL_SERVER"], cfg["MAIL_PORT"], timeout=20)
        with server as s:
            if cfg.get("MAIL_USE_TLS") and not cfg.get("MAIL_USE_SSL"):
                s.starttls(context=ssl.create_default_context())
            if cfg.get("MAIL_USERNAME"):
                s.login(cfg["MAIL_USERNAME"], cfg.get("MAIL_PASSWORD") or "")
            s.send_message(msg)
        return True
    except Exception as exc:  # l'échec d'envoi ne casse jamais la supervision
        log.error("Échec d'envoi de l'alerte : %s", type(exc).__name__)
        return False
