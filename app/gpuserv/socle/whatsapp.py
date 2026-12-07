"""Envoi d'un code de vérification par WhatsApp (API officielle WhatsApp Business « Cloud API » de Meta).

Le message est un modèle (« template ») de catégorie AUTHENTIFICATION, validé par Meta, avec un paramètre : le code
(et, pour un modèle à bouton « Copier le code », le même code en paramètre du bouton). Le serveur appelle Meta ; il n'a
pas besoin d'être joignable depuis Internet.

Configuration (environnement) :
- WHATSAPP_TOKEN            jeton d'accès permanent (utilisateur système Meta) — secret, jamais journalisé ;
- WHATSAPP_PHONE_NUMBER_ID  identifiant du numéro WhatsApp Business émetteur ;
- WHATSAPP_OTP_TEMPLATE     nom du modèle d'authentification (défaut « code_verification ») ;
- WHATSAPP_TEMPLATE_LANG    langue du modèle (défaut « fr ») ;
- WHATSAPP_OTP_BUTTON       « true » si le modèle a un bouton « Copier le code » (défaut true) ;
- WHATSAPP_API_VERSION      version de l'API Graph (défaut « v23.0 ») ;
- WHATSAPP_DEFAULT_COUNTRY  indicatif ajouté aux numéros nationaux (défaut « 221 », Sénégal).

Sécurité : le code et le jeton ne sont jamais journalisés ; numéro journalisé tronqué ; délai d'attente court ;
seul l'hôte graph.facebook.com est appelé (pas d'URL configurable vers un hôte arbitraire).
"""
import json
import logging
import re
import urllib.error
import urllib.request

log = logging.getLogger(__name__)
API_HOST = "https://graph.facebook.com"
_SAFE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")


def _get(cfg, key, default=""):
    value = cfg.get(key) if hasattr(cfg, "get") else None
    if value in (None, ""):
        import os
        value = os.getenv(key, default)
    return value


def configured(cfg):
    return bool(_get(cfg, "WHATSAPP_TOKEN") and _get(cfg, "WHATSAPP_PHONE_NUMBER_ID"))


def international(phone, default_country="221"):
    """Numéro au format attendu par WhatsApp : chiffres seuls, indicatif inclus (ex. 221770001122)."""
    raw = (phone or "").strip()
    digits = re.sub(r"\D", "", raw)
    if raw.startswith("+"):
        return digits
    if digits.startswith("00"):
        return digits[2:]
    if default_country and not digits.startswith(default_country) and 8 <= len(digits) <= 10:
        return default_country + digits.lstrip("0") if len(digits) == 10 and digits.startswith("0") \
            else default_country + digits
    return digits


def mask(phone):
    p = re.sub(r"\D", "", phone or "")
    return (p[:5] + "…" + p[-2:]) if len(p) > 7 else "…"


def payload(cfg, phone, code):
    to = international(phone, str(_get(cfg, "WHATSAPP_DEFAULT_COUNTRY", "221")))
    components = [{"type": "body", "parameters": [{"type": "text", "text": code}]}]
    if str(_get(cfg, "WHATSAPP_OTP_BUTTON", "true")).lower() in ("1", "true", "yes", "oui", "on"):
        components.append({"type": "button", "sub_type": "url", "index": "0",
                           "parameters": [{"type": "text", "text": code}]})
    return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "template",
            "template": {"name": _get(cfg, "WHATSAPP_OTP_TEMPLATE", "code_verification"),
                         "language": {"code": _get(cfg, "WHATSAPP_TEMPLATE_LANG", "fr")},
                         "components": components}}


def send_code(cfg, phone, code, timeout=15):
    """Envoie le code. Retourne True si Meta a accepté le message ; False sinon (jamais d'exception)."""
    if not configured(cfg):
        return False
    if not re.fullmatch(r"\d{4,10}", code or ""):
        log.error("WhatsApp : code de vérification mal formé, envoi annulé.")
        return False
    version = _get(cfg, "WHATSAPP_API_VERSION", "v23.0")
    number_id = _get(cfg, "WHATSAPP_PHONE_NUMBER_ID")
    if not _SAFE.match(version) or not _SAFE.match(number_id):
        log.error("WhatsApp : configuration invalide (version d'API ou identifiant du numéro).")
        return False
    body = payload(cfg, phone, code)
    if len(body["to"]) < 8:
        log.error("WhatsApp : numéro invalide (%s).", mask(phone))
        return False
    req = urllib.request.Request(f"{API_HOST}/{version}/{number_id}/messages", method="POST",
                                 data=json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {_get(cfg, 'WHATSAPP_TOKEN')}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (hôte fixe, HTTPS)
            data = json.loads(resp.read() or b"{}")
        if data.get("messages"):
            log.info("WhatsApp : code envoyé à %s.", mask(phone))
            return True
        log.error("WhatsApp : réponse inattendue pour %s.", mask(phone))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err = json.loads(exc.read() or b"{}").get("error", {})
            detail = f"{err.get('code', '')} {str(err.get('message', ''))[:160]}"
        except Exception:
            pass
        log.error("WhatsApp : envoi refusé (HTTP %s) pour %s : %s", exc.code, mask(phone), detail)
    except Exception as exc:  # réseau, délai, JSON : l'appelant passe au canal suivant
        log.error("WhatsApp indisponible pour %s : %s", mask(phone), type(exc).__name__)
    return False
