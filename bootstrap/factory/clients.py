"""Fabriques de clients (reconstruction).

Aucune création de schéma ici : voir init_bootstrap/init.py.
"""
from __future__ import annotations

import boto3
from arango import ArangoClient
from arango.database import StandardDatabase
from botocore.client import BaseClient
from botocore.config import Config
from confluent_kafka import Producer
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from ..config.settings import (
    ArangoSettings,
    KafkaSettings,
    PostgresSettings,
    SeaweedSettings,
)


def create_postgres_engine(settings: PostgresSettings) -> Engine:
    return create_engine(settings.dsn, echo=settings.echo, pool_pre_ping=True)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def create_arango_database(settings: ArangoSettings) -> StandardDatabase:
    client = ArangoClient(hosts=settings.url)
    sys_db = client.db(
        "_system", username=settings.username, password=settings.password
    )
    if not sys_db.has_database(settings.database):
        try:
            sys_db.create_database(settings.database)
        except Exception:  # noqa: BLE001 - course entre replicas
            if not sys_db.has_database(settings.database):
                raise
    return client.db(
        settings.database,
        username=settings.username,
        password=settings.password,
    )


def create_seaweed_client(settings: SeaweedSettings) -> BaseClient:
    """Client S3 compatible SeaweedFS (path-style obligatoire)."""
    return boto3.client(
        "s3",
        endpoint_url=settings.endpoint,
        aws_access_key_id=settings.access_key,
        aws_secret_access_key=settings.secret_key,
        region_name=settings.region,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
        ),
    )


def create_kafka_producer(settings: KafkaSettings) -> Producer:
    return Producer({"bootstrap.servers": settings.brokers})
