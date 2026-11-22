import csv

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
        geospatial=[prim("country", "NL"), prim("title", "geo title")],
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
    coll.insert_many([{**d, "persistentUrl": f"pid:{i}"} for i, d in enumerate(DOCS)])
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
    assert r.text.splitlines() == ["value,count", "'=SUM(1),1"]
    r = client.get("/api/facet/export", params={"block": "citation", "field": "language"})
    assert r.text.splitlines() == ["value,count", "Dutch,2", "English,2"]


def col(field, child=None, block="citation"):
    return {"block": block, "field": field, **({"child": child} if child else {})}


def test_table_one_row_per_dataset_with_flattened_values(client):
    r = client.post(
        "/api/table",
        json={"columns": [col("language"), col("author", "authorName"), col("country", block="geospatial")]},
    )
    assert r.status_code == 200
    data = r.json()
    assert data["columns"] == ["id", "language", "author.authorName", "country"]
    assert data["totalDatasets"] == 4
    assert data["rows"] == [
        ["pid:0", "English; Dutch", "A; B", "NL"],
        ["pid:1", "English", "C", ""],
        ["pid:2", "Dutch", "", ""],
        ["pid:3", "", "", ""],
    ]


def test_table_paging(client):
    body = {"columns": [col("language")], "limit": 1}
    first = client.post("/api/table", json=body).json()
    second = client.post("/api/table", json={**body, "offset": 1}).json()
    assert first["rows"] == [["pid:0", "English; Dutch"]]
    assert second["rows"] == [["pid:1", "English"]]


def test_table_headers_are_block_qualified_only_on_clash(client):
    data = client.post(
        "/api/table",
        json={"columns": [col("title"), col("title", block="geospatial"), col("language")]},
    ).json()
    assert data["columns"] == ["id", "citation.title", "geospatial.title", "language"]


def test_table_validation(client):
    post = lambda cols: client.post("/api/table", json={"columns": cols})  # noqa: E731
    assert post([col("nope")]).status_code == 404
    assert post([col("author")]).status_code == 400
    assert post([col("language"), col("language")]).status_code == 422
    assert post([]).status_code == 422
    assert post([col("language", block="$citation")]).status_code == 404


def test_table_export_csv(client):
    r = client.post(
        "/api/table/export",
        json={"columns": [col("title"), col("language")]},
    )
    assert r.headers["content-type"].startswith("text/csv")
    assert 'filename="datasets.csv"' in r.headers["content-disposition"]
    assert r.text.splitlines() == [
        "id,title,language",
        "pid:0,,English; Dutch",
        "pid:1,,English",
        "pid:2,'=SUM(1),Dutch",
        "pid:3,,",
    ]


def filtered(client, filters, columns=None, **extra):
    body = {"columns": columns or [col("title")], "filters": filters, **extra}
    return client.post("/api/table", json=body)


def pids(response):
    return [row[0] for row in response.json()["rows"]]


def test_filter_requires_any_value(client):
    r = filtered(client, [col("language")])
    assert pids(r) == ["pid:0", "pid:1", "pid:2"]
    assert r.json()["matchingDatasets"] == 3
    assert r.json()["totalDatasets"] == 4


def test_filter_on_child_of_compound(client):
    r = filtered(client, [col("author", "authorAffiliation")])
    assert pids(r) == ["pid:0"]


def test_filter_values_match_any_of_them(client):
    assert pids(filtered(client, [{**col("language"), "values": ["Dutch"]}])) == ["pid:0", "pid:2"]
    r = filtered(client, [{**col("language"), "values": ["English", "Dutch"]}])
    assert pids(r) == ["pid:0", "pid:1", "pid:2"]
    assert pids(filtered(client, [{**col("language"), "values": ["dutch"]}])) == []


def test_filters_combine_with_and_and_need_not_be_columns(client):
    r = filtered(
        client,
        [{**col("language"), "values": ["Dutch"]}, col("author", "authorName")],
        columns=[col("title")],
    )
    assert pids(r) == ["pid:0"]
    assert r.json()["matchingDatasets"] == 1


def test_filter_applies_before_paging(client):
    body = {"columns": [col("title")], "filters": [col("language")], "limit": 1, "offset": 2}
    r = client.post("/api/table", json=body).json()
    assert [row[0] for row in r["rows"]] == ["pid:2"]
    assert r["matchingDatasets"] == 3


def test_filter_without_matches(client):
    r = filtered(client, [{**col("language"), "values": ["Klingon"]}])
    assert r.json()["rows"] == []
    assert r.json()["matchingDatasets"] == 0


def test_filter_values_are_literals_not_expressions(client):
    r = filtered(client, [{**col("language"), "values": ["$language", "$$ROOT"]}])
    assert r.status_code == 200
    assert r.json()["matchingDatasets"] == 0


def test_filter_validation(client):
    assert filtered(client, [col("nope")]).status_code == 404
    assert filtered(client, [col("author")]).status_code == 400
    assert filtered(client, [col("language"), col("language")]).status_code == 422
    assert filtered(client, [{**col("language"), "values": [""]}]).status_code == 422


def test_table_export_honours_filters(client):
    r = client.post(
        "/api/table/export",
        json={"columns": [col("language")], "filters": [{**col("language"), "values": ["Dutch"]}]},
    )
    assert r.text.splitlines() == ["id,language", "pid:0,English; Dutch", "pid:2,Dutch"]


def test_status_connected(client):
    data = client.get("/api/status").json()
    assert data["connected"] is True
    assert data["database"] == "dvagg_test"
    assert data["collection"] == "docs"
    assert data["uri"].startswith("mongodb://")


def test_status_reports_connection_failure(client):
    unreachable = MongoClient("mongodb://127.0.0.1:1", serverSelectionTimeoutMS=200)
    previous = app.dependency_overrides[get_collection]
    app.dependency_overrides[get_collection] = lambda: unreachable["x"]["y"]
    try:
        data = client.get("/api/status").json()
    finally:
        app.dependency_overrides[get_collection] = previous
    assert data["connected"] is False
    assert data["error"]
    assert (data["database"], data["collection"]) == ("x", "y")


def test_status_masks_credentials():
    from dvagg.api import _mask_credentials

    assert _mask_credentials("mongodb://user:secret@host:27017/db") == "mongodb://***@host:27017/db"
    assert _mask_credentials("mongodb://localhost:27017") == "mongodb://localhost:27017"


def _collection():
    return app.dependency_overrides[get_collection]()


def test_table_pipeline_reproduces_the_export(client):
    body = {
        "columns": [col("language"), col("author", "authorName")],
        "filters": [col("language")],
    }
    data = client.post("/api/table/pipeline", json=body).json()
    assert (data["database"], data["collection"]) == ("dvagg_test", "docs")

    docs = list(_collection().aggregate(data["pipeline"]))
    assert docs == [
        {"id": "pid:0", "language": "English; Dutch", "author_authorName": "A; B"},
        {"id": "pid:1", "language": "English", "author_authorName": "C"},
        {"id": "pid:2", "language": "Dutch", "author_authorName": ""},
    ]
    exported = list(csv.reader(client.post("/api/table/export", json=body).text.splitlines()))
    assert exported[1:] == [list(d.values()) for d in docs]


def test_facet_pipeline_reproduces_the_facet(client):
    params = {"block": "citation", "field": "language"}
    data = client.get("/api/facet/pipeline", params=params).json()
    docs = list(_collection().aggregate(data["pipeline"]))
    assert docs == [{"_id": "Dutch", "count": 2}, {"_id": "English", "count": 2}]
    occurrences = client.get("/api/facet/pipeline", params={**params, "mode": "occurrences"}).json()
    assert occurrences["pipeline"] != data["pipeline"]


def test_pipeline_endpoints_validate(client):
    assert client.get("/api/facet/pipeline", params={"block": "citation", "field": "nope"}).status_code == 404
    assert client.get("/api/facet/pipeline", params={"block": "citation", "field": "author"}).status_code == 400
    assert client.post("/api/table/pipeline", json={"columns": [col("nope")]}).status_code == 404
    assert client.post("/api/table/pipeline", json={"columns": []}).status_code == 422


def test_output_names_are_safe_and_unique():
    from dvagg.api import _output_names

    assert _output_names(["id", "a.b", "a_b", "title", "$x"]) == ["id_2", "a_b", "a_b_2", "title", "_x"]


def test_ui_files_must_be_revalidated_by_browsers(client):
    for url in ("/", "/static/app.js", "/static/index.html", "/static/style.css"):
        r = client.get(url)
        assert r.status_code == 200
        assert r.headers["cache-control"] == "no-cache"
