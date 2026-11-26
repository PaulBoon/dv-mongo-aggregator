from functools import lru_cache
from typing import Annotated, Any

from fastapi import Depends, HTTPException, Query
from pymongo import MongoClient
from pymongo.collection import Collection
from pymongo.database import Database

from . import pipelines
from .config import settings

MAX_COLLECTIONS = 20


@lru_cache(maxsize=1)
def _client() -> MongoClient:
    return MongoClient(settings.mongo_uri, serverSelectionTimeoutMS=5000)


def get_collection() -> Collection:
    """The configured (default) collection."""
    return _client()[settings.db_name][settings.coll_name]


def collection_names(database: Database) -> list[str]:
    return sorted(n for n in database.list_collection_names() if not n.startswith("system."))


class Source:
    """The collection(s) a request works on, used like one collection.

    With several collections the pipeline runs on the first and the others are added with
    ``$unionWith`` (see :func:`pipelines.source_stages`), so the pipeline builders need
    not know about it.
    """

    def __init__(self, database: Database, names: list[str]) -> None:
        self.database = database
        self.names = names

    @property
    def name(self) -> str:
        return self.names[0]

    def pipeline(self, pipeline: pipelines.Pipeline) -> pipelines.Pipeline:
        """The complete pipeline, including the stages that combine the collections."""
        return [*pipelines.source_stages(self.names), *pipeline]

    def aggregate(self, pipeline: pipelines.Pipeline, **kwargs: Any):
        return self.database[self.name].aggregate(self.pipeline(pipeline), **kwargs)

    def estimated_document_count(self) -> int:
        return sum(self.database[n].estimated_document_count() for n in self.names)


def get_source(
    default: Annotated[Collection, Depends(get_collection)],
    collection: Annotated[list[str] | None, Query(max_length=MAX_COLLECTIONS)] = None,
) -> Source:
    """The collections chosen with repeated ``collection`` parameters (default: the configured one)."""
    names = list(dict.fromkeys(collection or [default.name]))
    unknown = [n for n in names if n != default.name]
    if unknown:
        existing = set(collection_names(default.database))
        for n in unknown:
            if n not in existing:
                raise HTTPException(404, f"Unknown collection: {n}")
    return Source(default.database, names)
