"""Projection des relations dans ArangoDB, commune aux projets Cons.

Rôle (règle du propriétaire, 2026-12-06) : ArangoDB porte les **relations entre entités**, par exemple boutique,
abonnement, gérant, vendeur, produit, commande. PostgreSQL reste la seule source de vérité transactionnelle,
notamment pour l'argent. Le graphe est une projection : il peut être vidé et reconstruit à tout moment.

Chaque projet déclare son modèle de graphe (`services/graph_model.py`) avec des `Vertex` (une table, un nombre
limité de champs **non sensibles**, jamais d'e-mail, de téléphone ni de secret) et des `Edge` (une relation tirée
d'une clé étrangère ou d'une table d'association). `sync()` réconcilie entièrement la projection :

- insertion et remplacement en masse ;
- suppression de ce qui n'existe plus, en marquant chaque document avec l'identifiant de passage `_sync`.

Le graphe nommé (`GRAPH_NAME`) permet les parcours AQL (`neighbors`). Sans ARANGO_URL, tout est désactivé.
"""
import json
import logging
import os
import time
import uuid
from datetime import date, datetime
from decimal import Decimal

from flask import current_app

log = logging.getLogger("cons.graph")
_state = {"last": 0.0, "db": None, "key": None}


class Vertex:
    def __init__(self, name, model, fields=(), where=None):
        self.name, self.model, self.fields, self.where = name, model, tuple(fields), where


class Edge:
    """Relation `frm` → `to`. `frm_attr` / `to_attr` : attributs de la ligne donnant les clés des sommets."""

    def __init__(self, name, model, frm, frm_attr, to, to_attr, fields=(), where=None):
        self.name, self.model, self.frm, self.frm_attr = name, model, frm, frm_attr
        self.to, self.to_attr, self.fields, self.where = to, to_attr, tuple(fields), where


def key(value):
    k = "".join(ch for ch in str(value) if ch.isalnum() or ch in "_-:.@()+,=;$!*'%")[:250]
    return k or "x"


def _value(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, (list, dict)):
        return json.loads(json.dumps(v, default=str))
    return str(v)


def enabled():
    return bool(current_app.config.get("ARANGO_URL") or os.getenv("ARANGO_URL"))


def connect():
    """Base du projet (créée au besoin), ou None si ArangoDB n'est pas configuré."""
    cfg = current_app.config
    url = cfg.get("ARANGO_URL") or os.getenv("ARANGO_URL", "")
    if not url:
        return None
    name = cfg.get("ARANGO_DB") or os.getenv("ARANGO_DB", "")
    user = cfg.get("ARANGO_USER") or os.getenv("ARANGO_USER", "root")
    pwd = cfg.get("ARANGO_PASSWORD") or os.getenv("ARANGO_PASSWORD", "")
    ident = (url, name, user)
    if _state["db"] is not None and _state["key"] == ident:
        return _state["db"]
    from arango import ArangoClient
    client = ArangoClient(hosts=url, request_timeout=30)
    sys_db = client.db("_system", username=user, password=pwd)
    if not sys_db.has_database(name):
        sys_db.create_database(name)
    db = client.db(name, username=user, password=pwd)
    _state.update(db=db, key=ident)
    return db


def ensure_schema(db, graph_name, vertices, edges):
    for v in vertices:
        if not db.has_collection(v.name):
            db.create_collection(v.name)
    definitions = {}
    for e in edges:
        if not db.has_collection(e.name):
            db.create_collection(e.name, edge=True)
        d = definitions.setdefault(e.name, {"edge_collection": e.name, "from_vertex_collections": set(),
                                            "to_vertex_collections": set()})
        d["from_vertex_collections"].add(e.frm)
        d["to_vertex_collections"].add(e.to)
    if not db.has_graph(graph_name):
        db.create_graph(graph_name, edge_definitions=[
            {**d, "from_vertex_collections": sorted(d["from_vertex_collections"]),
             "to_vertex_collections": sorted(d["to_vertex_collections"])} for d in definitions.values()])
    else:
        g = db.graph(graph_name)
        existing = {d["edge_collection"] for d in g.edge_definitions()}
        for name, d in definitions.items():
            spec = dict(from_vertex_collections=sorted(d["from_vertex_collections"]),
                        to_vertex_collections=sorted(d["to_vertex_collections"]))
            if name in existing:
                g.replace_edge_definition(edge_collection=name, **spec)
            else:
                g.create_edge_definition(edge_collection=name, **spec)


def _rows(session, model, where, batch):
    from sqlalchemy import select
    q = select(model)
    if where is not None:
        q = q.where(where)
    return session.execute(q.execution_options(yield_per=batch)).scalars()


def _flush(coll, docs):
    if docs:
        coll.import_bulk(docs, on_duplicate="replace", halt_on_error=True)
        docs.clear()


def sync(session, graph_name, vertices, edges, batch=2000):
    """Réconciliation complète PostgreSQL → ArangoDB. Renvoie {collection: nombre de documents}."""
    db = connect()
    if db is None:
        return "disabled"
    ensure_schema(db, graph_name, vertices, edges)
    run = uuid.uuid4().hex[:12]
    report = {}
    for v in vertices:
        coll, docs, n = db.collection(v.name), [], 0
        for row in _rows(session, v.model, v.where, batch):
            docs.append({"_key": key(row.id), "_sync": run, **{f: _value(getattr(row, f, None)) for f in v.fields}})
            n += 1
            if len(docs) >= batch:
                _flush(coll, docs)
        _flush(coll, docs)
        db.aql.execute("FOR d IN @@c FILTER d._sync != @run REMOVE d IN @@c", bind_vars={"@c": v.name, "run": run})
        report[v.name] = n
    for e in edges:
        coll, docs, n = db.collection(e.name), [], 0
        for row in _rows(session, e.model, e.where, batch):
            a, b = getattr(row, e.frm_attr, None), getattr(row, e.to_attr, None)
            if not a or not b:
                continue
            rid = getattr(row, "id", None)
            docs.append({"_key": key(f"{rid}-{b}" if rid is not None else f"{a}-{b}"),
                         "_from": f"{e.frm}/{key(a)}", "_to": f"{e.to}/{key(b)}", "_sync": run,
                         **{f: _value(getattr(row, f, None)) for f in e.fields}})
            n += 1
            if len(docs) >= batch:
                _flush(coll, docs)
        _flush(coll, docs)
        db.aql.execute("FOR d IN @@c FILTER d._sync != @run REMOVE d IN @@c", bind_vars={"@c": e.name, "run": run})
        report[e.name] = n
    # Arêtes pendantes (sommet supprimé ou filtré) : retirées pour garder un graphe cohérent.
    for e in edges:
        db.aql.execute("FOR d IN @@c FILTER DOCUMENT(d._from) == null OR DOCUMENT(d._to) == null REMOVE d IN @@c",
                       bind_vars={"@c": e.name})
    return report


def scheduled(session, graph_name, vertices, edges, every=None):
    """Appelée à chaque tick du worker : réconciliation toutes les GRAPH_SYNC_SECONDS (300 s par défaut)."""
    if not enabled():
        return "disabled"
    every = every or int(current_app.config.get("GRAPH_SYNC_SECONDS") or os.getenv("GRAPH_SYNC_SECONDS", "300"))
    if time.time() - _state["last"] < every:
        return None
    _state["last"] = time.time()
    try:
        return sync(session, graph_name, vertices, edges)
    except Exception as exc:  # ArangoDB indisponible : PostgreSQL n'est pas affecté, nouvel essai au prochain cycle
        _state["db"] = None
        log.warning("Projection ArangoDB interrompue : %s", exc)
        return f"error: {type(exc).__name__}"


def rebuild(session, graph_name, vertices, edges):
    db = connect()
    if db is None:
        return "disabled"
    for c in [v.name for v in vertices] + [e.name for e in edges]:
        if db.has_collection(c):
            db.collection(c).truncate()
    return sync(session, graph_name, vertices, edges)


def stats(vertices, edges):
    db = connect() if enabled() else None
    if db is None:
        return {}
    return {c: db.collection(c).count() for c in [v.name for v in vertices] + [e.name for e in edges]
            if db.has_collection(c)}


def neighbors(graph_name, start, depth=1, direction="ANY", limit=100):
    """Sommets reliés à `start` (« collection/clé ») jusqu'à `depth` sauts — lecture des relations."""
    db = connect()
    if db is None:
        return []
    if direction not in ("ANY", "OUTBOUND", "INBOUND"):
        raise ValueError("direction")
    aql = (f"FOR v, e IN 1..@depth {direction} @start GRAPH @graph LIMIT @limit "
           "RETURN {id: v._id, relation: PARSE_IDENTIFIER(e._id).collection}")
    return list(db.aql.execute(aql, bind_vars={"depth": int(depth), "start": start, "graph": graph_name,
                                               "limit": int(limit)}))


def export(dest_dir, vertices, edges):
    """Copie JSONL de chaque collection (sauvegarde chiffrée par le socle, readme_cons §26)."""
    db = connect()
    if db is None:
        return 0
    os.makedirs(dest_dir, exist_ok=True)
    total = 0
    for c in [v.name for v in vertices] + [e.name for e in edges]:
        if not db.has_collection(c):
            continue
        with open(os.path.join(dest_dir, f"{c}.jsonl"), "w", encoding="utf-8") as fh:
            for doc in db.collection(c).all():
                fh.write(json.dumps(doc, ensure_ascii=False, default=str) + "\n")
                total += 1
    return total
