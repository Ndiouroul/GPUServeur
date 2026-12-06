"""Conventions d'événements interservices (readme_cons §22, §32).

Enveloppe publiée pour chaque événement de l'outbox :
  id (UUID, clé de déduplication), type (« domaine.action », minuscules), schema_version, source (service
  émetteur), occurred_at (UTC ISO 8601, suffixe Z), correlation_id, entity_id, seq, data (données strictement
  nécessaires).
Un type d'événement dont le schéma change de façon incompatible change de `schema_version` (déclaré dans
SCHEMA_VERSIONS du projet) ; les consommateurs ignorent les versions qu'ils ne connaissent pas.
"""
import re

TYPE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
ENVELOPE_VERSION = 1


def envelope(ev, source, schema_versions=None):
    occurred = ev.occurred_at.isoformat(timespec="seconds") + "Z" if ev.occurred_at else None
    return {"id": ev.id, "type": ev.event_type, "schema_version": int((schema_versions or {}).get(ev.event_type, 1)),
            "envelope_version": ENVELOPE_VERSION, "source": source, "occurred_at": occurred,
            "correlation_id": ev.correlation_id or ev.id, "entity_id": ev.entity_id, "seq": ev.seq,
            "data": ev.payload}


def valid_type(event_type):
    return bool(TYPE_RE.match(event_type or ""))
