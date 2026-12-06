"""Migrations de schéma documentées et contrôlées (readme_cons §24).

Chaque projet déclare une liste ordonnée `MIGRATIONS = [(identifiant, description, fonction(conn))]`.
Le registre `schema_migrations` garde l'identifiant, la description et la date d'application ; une migration
n'est jamais rejouée. Les fonctions sont idempotentes (une base neuve créée par create_all a déjà les colonnes :
`add_column` ne fait alors rien). Exécution au démarrage, sous le verrou de démarrage du projet.
"""
import logging

from sqlalchemy import inspect, text

log = logging.getLogger("cons.migrations")


def _ensure_registry(conn):
    conn.execute(text("CREATE TABLE IF NOT EXISTS schema_migrations (id VARCHAR(60) PRIMARY KEY, "
                      "description VARCHAR(255) NOT NULL, applied_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)"))


def applied(conn):
    _ensure_registry(conn)
    return {r[0] for r in conn.execute(text("SELECT id FROM schema_migrations"))}


def has_column(conn, table, column):
    insp = inspect(conn)
    return insp.has_table(table) and column in {c["name"] for c in insp.get_columns(table)}


def add_column(conn, table, column, ddl):
    """ALTER TABLE … ADD COLUMN si absente. `ddl` : type et défaut, ex. "VARCHAR(8) NOT NULL DEFAULT 'fr'"."""
    if not inspect(conn).has_table(table) or has_column(conn, table, column):
        return False
    conn.execute(text(f'ALTER TABLE {table} ADD COLUMN {column} {ddl}'))
    return True


def run(engine, migrations):
    """Applique les migrations manquantes, chacune dans sa transaction. Retourne les identifiants appliqués."""
    done = []
    with engine.begin() as conn:
        already = applied(conn)
    for mig_id, description, fn in migrations:
        if mig_id in already:
            continue
        with engine.begin() as conn:
            fn(conn)
            conn.execute(text("INSERT INTO schema_migrations (id, description) VALUES (:i, :d)"),
                         {"i": mig_id, "d": description[:255]})
        log.info("Migration appliquée : %s — %s", mig_id, description)
        done.append(mig_id)
    return done


def history(engine):
    with engine.begin() as conn:
        _ensure_registry(conn)
        return [dict(r._mapping) for r in conn.execute(
            text("SELECT id, description, applied_at FROM schema_migrations ORDER BY applied_at, id"))]
