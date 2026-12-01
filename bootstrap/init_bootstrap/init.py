"""Initialisation du bootstrap (reconstruction).

Ordre : PostgreSQL → ArangoDB → SeaweedFS → Kafka, puis schémas et buckets.
Toutes les opérations sont idempotentes (rejouables).
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TypeVar

from arango.database import StandardDatabase
from botocore.client import BaseClient
from botocore.exceptions import ClientError
from sqlalchemy import Engine, text

from ..config.project import ALEMBIC_INI, ARANGO_SCHEMA, BUCKETS, TOPICS
from ..config.schema import ArangoSchema
from ..config.settings import Settings
from ..factory.clients import (
    create_arango_database,
    create_postgres_engine,
    create_session_factory,
    create_seaweed_client,
)

logger = logging.getLogger(__name__)
T = TypeVar("T")


@dataclass
class Bootstrap:
    settings: Settings
    engine: Engine
    arango: StandardDatabase
    s3: BaseClient
    session_factory: object


def retry(
    label: str,
    factory: Callable[[], T],
    *,
    attempts: int = 30,
    delay: float = 2.0,
) -> T:
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return factory()
        except Exception as exc:  # noqa: BLE001 - sonde de démarrage
            last_error = exc
            logger.warning(
                "%s indisponible (tentative %s/%s) : %s",
                label,
                attempt,
                attempts,
                exc,
            )
            time.sleep(delay)
    raise RuntimeError(
        f"{label} indisponible après {attempts} tentatives"
    ) from last_error


def connect_postgres(settings: Settings) -> Engine:
    engine = create_postgres_engine(settings.postgres)
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return engine


def run_migrations(alembic_ini: str) -> None:
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config(alembic_ini), "head")
    logger.info("Migrations Alembic appliquées : %s", alembic_ini)


def _seaweed_factory(settings: Settings) -> Callable[[], BaseClient]:
    def factory() -> BaseClient:
        client = create_seaweed_client(settings.seaweed)
        client.list_buckets()  # provoque la connexion
        return client

    return factory


def _create_collection(
    database: StandardDatabase, name: str, *, edge: bool = False
) -> None:
    if database.has_collection(name):
        return
    try:
        database.create_collection(name, edge=edge)
        logger.info(
            "%s Arango créée : %s",
            "Edge collection" if edge else "Collection",
            name,
        )
    except Exception:  # noqa: BLE001 - course entre replicas
        if not database.has_collection(name):
            raise


def ensure_arango_schema(
    database: StandardDatabase, schema: ArangoSchema
) -> None:
    for name in schema.collections:
        _create_collection(database, name)

    for name in schema.edge_collections:
        _create_collection(database, name, edge=True)

    for graph in schema.graphs:
        if database.has_graph(graph.name):
            continue
        try:
            database.create_graph(
                graph.name,
                edge_definitions=[
                    {
                        "edge_collection": edge.edge_collection,
                        "from_vertex_collections": list(
                            edge.from_vertex_collections
                        ),
                        "to_vertex_collections": list(
                            edge.to_vertex_collections
                        ),
                    }
                    for edge in graph.edges
                ],
            )
            logger.info("Graphe Arango créé : %s", graph.name)
        except Exception:  # noqa: BLE001 - course entre replicas
            if not database.has_graph(graph.name):
                raise


def ensure_buckets(s3: BaseClient, buckets: Iterable[str]) -> None:
    for bucket in buckets:
        try:
            s3.head_bucket(Bucket=bucket)
            continue
        except ClientError:
            pass
        try:
            s3.create_bucket(Bucket=bucket)
            logger.info("Bucket SeaweedFS créé : %s", bucket)
        except ClientError as exc:
            # Un autre replica a pu créer le bucket entre-temps.
            try:
                s3.head_bucket(Bucket=bucket)
            except ClientError:
                raise exc


def ensure_topics(settings: Settings, topics: Iterable[str]) -> None:
    topics = list(topics)
    if not topics:
        return

    from confluent_kafka.admin import AdminClient, NewTopic

    admin = AdminClient({"bootstrap.servers": settings.kafka.brokers})
    existing = set(admin.list_topics(timeout=10).topics)
    missing = [
        NewTopic(topic, num_partitions=1, replication_factor=1)
        for topic in topics
        if topic not in existing
    ]
    if not missing:
        return

    for topic, future in admin.create_topics(missing).items():
        try:
            future.result()
            logger.info("Topic Kafka créé : %s", topic)
        except Exception as exc:  # noqa: BLE001 - topic déjà créé / ACL
            logger.warning("Topic %s non créé : %s", topic, exc)


def initialize(
    settings: Settings | None = None,
    *,
    arango_schema: ArangoSchema = ARANGO_SCHEMA,
    buckets: Iterable[str] = BUCKETS,
    topics: Iterable[str] = TOPICS,
    alembic_ini: str | None = ALEMBIC_INI,
) -> Bootstrap:
    settings = settings or Settings.from_env()

    engine = retry("PostgreSQL", lambda: connect_postgres(settings))
    if alembic_ini:
        run_migrations(alembic_ini)

    arango = retry(
        "ArangoDB", lambda: create_arango_database(settings.arango)
    )
    s3 = retry("SeaweedFS", _seaweed_factory(settings))

    ensure_arango_schema(arango, arango_schema)
    ensure_buckets(s3, buckets)
    ensure_topics(settings, topics)

    logger.info("Bootstrap terminé pour %s", settings.project)
    return Bootstrap(
        settings=settings,
        engine=engine,
        arango=arango,
        s3=s3,
        session_factory=create_session_factory(engine),
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    initialize()
