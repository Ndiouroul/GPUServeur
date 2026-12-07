"""Migrations contrôlées de Y-GPU (readme_cons §24) : create_all crée les nouvelles tables, les modifications de
tables existantes passent ici, une seule fois, tracées dans schema_migrations."""
from sqlalchemy import text

from ..db import get_engine
from ..socle import migrations


def _internal_nodes(conn):
    """Workshop Cloud → machines internes : rattachement à une application facultatif, capacités, moteur local."""
    migrations.add_column(conn, "worker_nodes", "capabilities", "JSON")
    migrations.add_column(conn, "worker_nodes", "agent_version", "VARCHAR(20) NOT NULL DEFAULT ''")
    migrations.add_column(conn, "worker_nodes", "engine", "VARCHAR(80) NOT NULL DEFAULT ''")
    migrations.add_column(conn, "worker_nodes", "location", "VARCHAR(80) NOT NULL DEFAULT ''")
    if conn.dialect.name == "postgresql":
        conn.execute(text("ALTER TABLE worker_nodes ALTER COLUMN app_id DROP NOT NULL"))
    conn.execute(text("UPDATE worker_nodes SET capabilities = '[\"chat\", \"validate\"]' WHERE capabilities IS NULL"))


MIGRATIONS = [
    ("0001_internal_nodes", "Machines internes (application desktop) en renfort du serveur vast.ai", _internal_nodes),
]


def upgrade():
    return migrations.run(get_engine(), MIGRATIONS)
