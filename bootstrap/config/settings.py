"""Settings de bootstrap (reconstruction).

Lecture de l'environnement uniquement : aucune connexion réseau ici.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


def env(name: str, default: str | None = None, *, required: bool = False) -> str:
    value = os.getenv(name, default)
    if value is None:
        if required:
            raise RuntimeError(f"Variable d'environnement manquante : {name}")
        value = ""
    return value


@dataclass(frozen=True)
class PostgresSettings:
    dsn: str
    echo: bool = False

    @classmethod
    def from_env(cls) -> "PostgresSettings":
        return cls(
            dsn=env("POSTGRES_DSN", required=True),
            echo=env("POSTGRES_ECHO", "false").lower() == "true",
        )


@dataclass(frozen=True)
class ArangoSettings:
    url: str
    username: str
    password: str
    database: str

    @classmethod
    def from_env(cls) -> "ArangoSettings":
        return cls(
            url=env("ARANGO_URL", "http://arangodb:8529"),
            username=env("ARANGO_USER", "root"),
            password=env("ARANGO_PASSWORD", required=True),
            database=env("ARANGO_DB", required=True),
        )


@dataclass(frozen=True)
class SeaweedSettings:
    endpoint: str
    access_key: str
    secret_key: str
    region: str = "us-east-1"

    @classmethod
    def from_env(cls) -> "SeaweedSettings":
        return cls(
            endpoint=env("SEAWEED_ENDPOINT", "http://seaweedfs:8333"),
            access_key=env("SEAWEED_ACCESS_KEY", required=True),
            secret_key=env("SEAWEED_SECRET_KEY", required=True),
            region=env("SEAWEED_REGION", "us-east-1"),
        )


@dataclass(frozen=True)
class KafkaSettings:
    brokers: str

    @classmethod
    def from_env(cls) -> "KafkaSettings":
        return cls(brokers=env("KAFKA_BROKERS", "redpanda:9092"))


@dataclass(frozen=True)
class Settings:
    project: str
    postgres: PostgresSettings
    arango: ArangoSettings
    seaweed: SeaweedSettings
    kafka: KafkaSettings

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            project=env("PROJECT_NAME", "app"),
            postgres=PostgresSettings.from_env(),
            arango=ArangoSettings.from_env(),
            seaweed=SeaweedSettings.from_env(),
            kafka=KafkaSettings.from_env(),
        )
