import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from dvagg.api import app
from dvagg.db import get_collection


def prim(name, value, multiple=False):
    return {"typeName": name, "multiple": multiple, "typeClass": "primitive", "value": value}


def cv(name, value):
    return {
        "typeName": name,
        "multiple": isinstance(value, list),
        "typeClass": "controlledVocabulary",
        "value": value,
    }


def compound(name, objs):
    return {
        "typeName": name,
        "multiple": True,
        "typeClass": "compound",
        "value": [{k: v for k, v in o.items()} for o in objs],
    }


def author(name, affiliation=None):
    obj = {"authorName": prim("authorName", name)}
    if affiliation:
        obj["authorAffiliation"] = prim("authorAffiliation", affiliation)
    return obj


def doc(citation_fields, **other_blocks):
    blocks = {"citation": {"fields": citation_fields}}
    blocks.update({k: {"fields": v} for k, v in other_blocks.items()})
    return {"datasetVersion": {"metadataBlocks": blocks}}


DOCS = [
    doc(
        [
            cv("language", ["English", "Dutch"]),
            compound("author", [author("A", "UvA"), author("B", "UvA")]),
        ],
        geospatial=[prim("country", "NL")],
    ),
    doc([cv("language", ["English"]), compound("author", [author("C")])]),
    doc([cv("language", "Dutch"), prim("title", "=SUM(1)")]),
    {"datasetVersion": {}},  # no metadata blocks at all
]


@pytest.fixture(scope="module")
def client():
    mongo = MongoClient("mongodb://localhost:27017", serverSelectionTimeoutMS=1000)
    try:
        mongo.admin.command("ping")
    except PyMongoError:
        pytest.skip("MongoDB not available on localhost")
    coll = mongo["dvagg_test"]["docs"]
    coll.drop()
    coll.insert_many([dict(d) for d in DOCS])
    app.dependency_overrides[get_collection] = lambda: coll
    yield TestClient(app)
    app.dependency_overrides.clear()
    mongo.drop_database("dvagg_test")


def test_blocks(client):
    data = client.get("/api/blocks").json()
    assert data["total"] == 4
    assert data["blocks"] == [
        {"name": "citation", "count": 3},
        {"name": "geospatial", "count": 1},
    ]


def test_fields_and_children(client):
    fields = client.get("/api/fields", params={"block": "citation"}).json()["fields"]
    by_name = {f["name"]: f for f in fields}
    assert by_name["language"]["count"] == 3
    assert by_name["author"]["typeClass"] == "compound"

    children = client.get(
        "/api/fields", params={"block": "citation", "parent": "author"}
    ).json()["fields"]
    # authorName in 2 datasets (not 3 occurrences); affiliation in 1
    assert {c["name"]: c["count"] for c in children} == {"authorName": 2, "authorAffiliation": 1}


def test_facet_normalises_single_and_array_values(client):
    data = client.get("/api/facet", params={"block": "citation", "field": "language"}).json()
    assert data["values"] == [
        {"value": "Dutch", "count": 2},
        {"value": "English", "count": 2},
    ]
    assert data["distinctValues"] == 2
    assert data["datasetsWithValue"] == 3
    assert data["datasetsWithoutValue"] == 1


def test_facet_counts_datasets_not_occurrences_by_default(client):
    params = {"block": "citation", "field": "author", "child": "authorAffiliation"}
    by_dataset = client.get("/api/facet", params=params).json()
    by_occurrence = client.get("/api/facet", params={**params, "mode": "occurrences"}).json()
    assert by_dataset["values"] == [{"value": "UvA", "count": 1}]
    assert by_occurrence["values"] == [{"value": "UvA", "count": 2}]


def test_facet_paging(client):
    params = {"block": "citation", "field": "language", "limit": 1}
    first = client.get("/api/facet", params=params).json()
    second = client.get("/api/facet", params={**params, "offset": 1}).json()
    assert first["values"][0]["value"] == "Dutch"
    assert second["values"][0]["value"] == "English"
    assert second["distinctValues"] == 2


def test_facet_errors(client):
    assert client.get("/api/facet", params={"block": "citation", "field": "nope"}).status_code == 404
    assert client.get("/api/facet", params={"block": "nope", "field": "language"}).status_code == 404
    assert client.get("/api/facet", params={"block": "citation", "field": "author"}).status_code == 400


def test_names_are_not_interpreted_as_operators(client):
    r = client.get("/api/facet", params={"block": "$citation", "field": "language"})
    assert r.status_code == 404


def test_export_csv(client):
    r = client.get("/api/facet/export", params={"block": "citation", "field": "title"})
    assert r.headers["content-type"].startswith("text/csv")
    assert r.text.splitlines() == ["value,count", "=SUM(1),1"]
    r = client.get("/api/facet/export", params={"block": "citation", "field": "language"})
    assert r.text.splitlines() == ["value,count", "Dutch,2", "English,2"]
