"""Schéma de bootstrap propre à gpuserv (reconstruction).

⚠️  Hypothèse : noms de collections, arêtes et topics déduits du domaine.
À confirmer avec les sources réelles.
"""
from __future__ import annotations

from .schema import ArangoSchema, EdgeDefinition, GraphDefinition

# Laisser None tant qu'un alembic.ini réel n'est pas présent.
ALEMBIC_INI: str | None = None

ARANGO_SCHEMA = ArangoSchema(
    collections=('models', 'datasets', 'jobs',),
    edge_collections=('derive_de', 'utilise',),
    graphs=(
        GraphDefinition(
            name='lineage',
            edges=(
                EdgeDefinition('derive_de', ('models',), ('models',)),
                EdgeDefinition('utilise', ('jobs',), ('datasets',))
            ),
        ),
    ),
)

BUCKETS = ('gpuserv-models', 'gpuserv-datasets',)
TOPICS = ()
