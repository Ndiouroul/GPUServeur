"""Types de schéma ArangoDB (communs à tous les projets)."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EdgeDefinition:
    edge_collection: str
    from_vertex_collections: tuple[str, ...] = ()
    to_vertex_collections: tuple[str, ...] = ()


@dataclass(frozen=True)
class GraphDefinition:
    name: str
    edges: tuple[EdgeDefinition, ...] = ()


@dataclass(frozen=True)
class ArangoSchema:
    collections: tuple[str, ...] = ()
    edge_collections: tuple[str, ...] = ()
    graphs: tuple[GraphDefinition, ...] = ()
