from functools import lru_cache

from pymongo import MongoClient
from pymongo.collection import Collection

from .config import settings


@lru_cache(maxsize=1)
def _client() -> MongoClient:
    return MongoClient(settings.mongo_uri, serverSelectionTimeoutMS=5000)


def get_collection() -> Collection:
    return _client()[settings.db_name][settings.coll_name]
