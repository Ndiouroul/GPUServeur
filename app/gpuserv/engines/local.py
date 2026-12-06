"""Moteur local de repli (sans GPU) : garde l'API fonctionnelle quand aucune instance n'est démarrée.

Il est explicitement signalé (« engine: local »), n'est jamais facturé, et ne prétend jamais avoir examiné
une image : la validation locale ne porte que sur le texte déclaré et renvoie au mieux une revue humaine.
"""
import re

BANNED = re.compile(r"\b(arnaque|escroquerie|drogue|cannabis|cocaïne|arme à feu|porno|viagra|faux billets?|"
                    r"contrefa[cç]on|bitcoin\s+doubl\w*)\b", re.I)
CONTACT = re.compile(r"(\+?\d[\d .-]{7,}\d|[\w.+-]+@[\w-]+\.[\w.]+|wa\.me/|whatsapp)", re.I)


def chat(messages, app_code=""):
    last = next((m.get("content") for m in reversed(messages) if m.get("role") == "user"), "") or ""
    if isinstance(last, list):
        last = " ".join(p.get("text", "") for p in last if isinstance(p, dict))
    text = (" ".join(str(last).split()))[:300]
    reply = ("Le service d'IA fonctionne actuellement en mode réduit (aucun modèle chargé). "
             "Votre demande a bien été reçue")
    reply += f" : « {text} ». " if text else ". "
    reply += "Reformulez-la avec des critères précis, ou réessayez dans quelques minutes."
    words = len(" ".join(str(m.get("content", "")) for m in messages).split())
    return {"text": reply, "tokens_in": int(words * 1.3), "tokens_out": int(len(reply.split()) * 1.3), "ms": 1}


def validate(entity, context):
    """Analyse textuelle prudente. Aucune observation visuelle : images non examinées."""
    texts = [str(entity.get("description") or "")] + [str(t) for t in (entity.get("texts") or [])][:20]
    data = entity.get("data") or {}
    texts += [f"{k}: {v}" for k, v in list(data.items())[:50] if isinstance(v, (str, int, float))]
    blob = "\n".join(texts)
    findings = []
    if BANNED.search(blob):
        findings.append({"category": "PROHIBITED_CONTENT", "severity": "CRITICAL", "basis": "declared",
                         "description": "Termes associés à un contenu interdit dans la description."})
    if CONTACT.search(blob):
        findings.append({"category": "CONTACT_DETAILS", "severity": "MEDIUM", "basis": "declared",
                         "description": "Coordonnées directes présentes dans le texte."})
    if len((entity.get("description") or "").strip()) < 15:
        findings.append({"category": "INSUFFICIENT_DESCRIPTION", "severity": "LOW", "basis": "declared",
                         "description": "Description absente ou trop courte."})
    coherence = "INCOHERENT" if any(f["severity"] == "CRITICAL" for f in findings) else "UNKNOWN"
    return {"coherence": coherence, "category_match": None, "image_description_match": None,
            "findings": findings, "confidence": 0.5 if findings else 0.3,
            "observations": {"visual": [], "declared_unverifiable": sorted(str(k) for k in data)[:30]},
            "summary": "Analyse de repli : texte uniquement, images non examinées."}


_PATTERNS = {
    "date": re.compile(r"\b(\d{2}[/.-]\d{2}[/.-]\d{4}|\d{4}-\d{2}-\d{2})\b"),
    "amount": re.compile(r"\b(\d{1,3}(?:[ . ]\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)\s*(?:F\s?CFA|FCFA|XOF|€|EUR)",
                         re.I),
}


def document(entity, context):
    """Extraction de repli sur le texte fourni (OCR du projet) : libellé « nom : valeur » ou motif du type.
    Aucune page n'est examinée visuellement ; la confiance reste basse (revue humaine)."""
    pages = [str(t) for t in (entity.get("texts") or [])][:30]
    fields = []
    for spec in (context.get("schema") or {}).get("fields", []):
        label = spec["name"].replace("_", "[ _-]?")
        value, page = None, None
        for i, text in enumerate(pages, 1):
            m = re.search(rf"(?im)^\s*{label}\s*[:=]\s*(.+?)\s*$", text)
            if not m and spec["type"] in _PATTERNS:
                m = _PATTERNS[spec["type"]].search(text)
            if m:
                value, page = m.group(1).strip()[:200], i
                break
        fields.append({"name": spec["name"], "value": value, "page": page, "zone": "", "source": "text",
                       "confidence": 0.4 if value is not None else 0.0})
    return {"document_type": context.get("document_type") or "", "classification_confidence": 0.0,
            "fields": fields, "sections": [], "illegible_zones": [], "inconsistencies": [], "confidence": 0.3}
