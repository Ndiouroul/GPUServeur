"""Contrôle des extractions documentaires renvoyées par le serveur GPU (readme_cons §19.13, étape 4).

Le VLM n'est jamais une source de vérité : ce module vérifie le format, les champs obligatoires et les types,
compare les valeurs aux métadonnées déclarées, aux métadonnées natives et au texte OCR, détecte les
contradictions et conserve confiance et provenance. Il propose une suite (accepter, corriger, vérification
humaine, refuser) ; la décision reste celle des règles métier du projet (étape 5).
"""
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

TYPES = ("string", "date", "number", "amount", "identifier", "boolean")


def _norm(value):
    text = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", text)


def _as_date(value):
    if isinstance(value, (date, datetime)):
        return value if isinstance(value, date) else value.date()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(str(value).strip()[:10], fmt).date()
        except ValueError:
            continue
    return None


def _as_number(value):
    try:
        return Decimal(re.sub(r"[\s  ]", "", str(value)).replace(",", "."))
    except (InvalidOperation, ValueError):
        return None


def coerce(value, kind):
    """Valeur typée, ou None si le type ne correspond pas."""
    if value is None or value == "":
        return None
    if kind == "date":
        return _as_date(value)
    if kind in ("number", "amount"):
        return _as_number(value)
    if kind == "boolean":
        return value if isinstance(value, bool) else {"true": True, "false": False, "oui": True,
                                                      "non": False}.get(str(value).lower())
    if kind == "identifier":
        v = str(value).strip()
        return v if re.fullmatch(r"[A-Za-z0-9 ./_-]{1,64}", v) else None
    return str(value).strip()[:2000]


def same(a, b, kind):
    if kind == "date":
        return _as_date(a) == _as_date(b)
    if kind in ("number", "amount"):
        x, y = _as_number(a), _as_number(b)
        return x is not None and y is not None and abs(x - y) <= Decimal("0.01")
    return _norm(a) == _norm(b)


def control(result, schema, declared=None, native=None, ocr_text="", min_confidence=0.6):
    """`result` : sortie de validation « document » du serveur GPU ({fields: [{name, value, type, page, zone,
    confidence, source}], document_type, ...}). `schema` : {"document_type": …, "required": [...],
    "types": {champ: type}}. Retourne un rapport contrôlé, prêt à être enregistré."""
    declared, native = declared or {}, native or {}
    errors, contradictions, fields = [], [], {}
    if not isinstance(result, dict) or not isinstance(result.get("fields"), list):
        return {"valid": False, "errors": ["Sortie du modèle hors format (liste de champs absente)."],
                "fields": {}, "contradictions": [], "proposal": "human_review"}
    types = schema.get("types", {})
    for item in result["fields"][:200]:
        if not isinstance(item, dict) or not item.get("name"):
            errors.append("Champ sans nom ignoré.")
            continue
        name = str(item["name"])[:60]
        kind = types.get(name) or (item.get("type") if item.get("type") in TYPES else "string")
        typed = coerce(item.get("value"), kind)
        try:
            conf = max(0.0, min(1.0, float(item.get("confidence", 0))))
        except (TypeError, ValueError):
            conf = 0.0
        if item.get("value") not in (None, "") and typed is None:
            errors.append(f"{name} : valeur incompatible avec le type {kind}.")
        fields[name] = {"value": typed.isoformat() if isinstance(typed, date) else
                        (str(typed) if isinstance(typed, Decimal) else typed), "type": kind, "confidence": conf,
                        "page": item.get("page"), "zone": item.get("zone"), "source": item.get("source") or "vlm"}
    for name in schema.get("required", []):
        if fields.get(name, {}).get("value") in (None, ""):
            errors.append(f"Champ obligatoire absent : {name}.")
    expected = schema.get("document_type")
    if expected and result.get("document_type") and _norm(result["document_type"]) != _norm(expected):
        contradictions.append({"field": "document_type", "kind": "classification",
                               "extracted": result["document_type"], "expected": expected})
    ocr = _norm(ocr_text)
    for name, info in fields.items():
        kind, value = info["type"], info["value"]
        if value in (None, ""):
            continue
        for origin, ref in (("declared", declared), ("native", native)):
            if name in ref and ref[name] not in (None, "") and not same(value, ref[name], kind):
                contradictions.append({"field": name, "kind": origin, "extracted": value, "reference": ref[name]})
        if ocr and kind in ("string", "identifier") and len(_norm(value)) >= 4:
            info["ocr_confirmed"] = _norm(value) in ocr
            if not info["ocr_confirmed"]:
                contradictions.append({"field": name, "kind": "ocr", "extracted": value})
    low = [n for n, f in fields.items() if f["confidence"] < min_confidence]
    illegible = list(result.get("illegible_zones") or [])[:50]
    if errors and any(e.startswith("Champ obligatoire") for e in errors):
        proposal = "correction"
    elif any(c["kind"] in ("declared", "classification") for c in contradictions):
        proposal = "human_review"
    elif contradictions or low or illegible or errors:
        proposal = "human_review"
    else:
        proposal = "accept"
    return {"valid": not errors, "errors": errors, "fields": fields, "contradictions": contradictions,
            "low_confidence": low, "illegible_zones": illegible, "proposal": proposal,
            "document_type": result.get("document_type"), "model_version": result.get("model_version", ""),
            "status": result.get("status", "")}
