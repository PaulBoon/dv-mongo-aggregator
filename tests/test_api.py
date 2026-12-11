import csv

import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient
from pymongo.errors import PyMongoError

from dvagg import pipelines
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


def doc(citation_fields, files=None, version=None, **other_blocks):
    blocks = {"citation": {"fields": citation_fields}}
    blocks.update({k: {"fields": v} for k, v in other_blocks.items()})
    dataset_version = {"metadataBlocks": blocks, **(version or {})}
    if files is not None:
        dataset_version["files"] = files
    return {"datasetVersion": dataset_version}


FILE_IDS = {"a.txt": 1001, "b.csv": 1002, "d.txt": 1003, "c.txt": 1004}


def file(label, content_type, size, restricted=False, categories=None, md5=None):
    result = {
        "label": label,
        "restricted": restricted,
        "dataFile": {
            "id": FILE_IDS[label],
            "contentType": content_type,
            "filesize": size,
            "checksum": {"type": "MD5", "value": md5 or f"md5-{label}"},
        },
    }
    if categories:
        result["categories"] = categories
    return result


DOCS = [
    doc(
        [
            cv("language", ["English", "Dutch"]),
            compound("author", [author("A", "UvA"), author("B", "UvA")]),
        ],
        files=[
            file("a.txt", "text/plain", 10, categories=["Data", "Code"]),
            file("b.csv", "text/csv", 20, restricted=True),
            file("d.txt", "text/plain", 30),
        ],
        version={"id": 201, "versionState": "RELEASED", "license": {"name": "CC0", "uri": "http://cc0"}},
        geospatial=[prim("country", "NL"), prim("title", "geo title")],
    ),
    doc(
        [cv("language", ["English"]), compound("author", [author("C")])],
        files=[file("c.txt", "text/plain", 5)],
        version={"id": 202, "versionState": "DRAFT", "license": {"name": "CC0"}},
    ),
    doc(
        [cv("language", "Dutch"), prim("title", "=SUM(1)")],
        files=[],
        version={"id": 203, "versionState": "RELEASED"},
    ),
    {"datasetVersion": {}},  # no metadata blocks at all
]

# top-level attributes of the dataset documents, in the same order as DOCS
TOP_LEVEL = [
    {"id": 101, "publisher": "DANS", "locks": ["Ingest", "Workflow"]},
    {"id": 102, "publisher": "DANS"},
    {"id": 103, "publisher": "Other"},
    {},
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
    coll.insert_many(
        [
            {**d, **TOP_LEVEL[i], "persistentUrl": f"pid:{i}"}
            for i, d in enumerate(DOCS)
        ]
    )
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
    assert r.json()["matchingRows"] == 3
    assert r.json()["totalRows"] == 4
    assert r.json()["rowUnit"] == "datasets"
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
    assert r.json()["matchingRows"] == 1


def test_filter_applies_before_paging(client):
    body = {"columns": [col("title")], "filters": [col("language")], "limit": 1, "offset": 2}
    r = client.post("/api/table", json=body).json()
    assert [row[0] for row in r["rows"]] == ["pid:2"]
    assert r["matchingRows"] == 3


def test_filter_without_matches(client):
    r = filtered(client, [{**col("language"), "values": ["Klingon"]}])
    assert r.json()["rows"] == []
    assert r.json()["matchingRows"] == 0


def test_filter_values_are_literals_not_expressions(client):
    r = filtered(client, [{**col("language"), "values": ["$language", "$$ROOT"]}])
    assert r.status_code == 200
    assert r.json()["matchingRows"] == 0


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
    assert "// 1. Keep the datasets that match every filter" in data["script"]
    assert 'getSiblingDB("dvagg_test").getCollection("docs").aggregate([' in data["script"]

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


FILES = "@files"


def files_col(path):
    return {"block": FILES, "field": path}


def test_files_attributes_are_discovered_per_level(client):
    def fields(parent=None):
        params = {"block": FILES, **({"parent": parent} if parent else {})}
        return {f["name"]: f for f in client.get("/api/fields", params=params).json()["fields"]}

    top = fields()
    # counted once per dataset: 2 datasets have files
    assert {k: v["count"] for k, v in top.items()} == {
        "label": 2, "restricted": 2, "dataFile": 2, "categories": 1,
    }
    assert top["dataFile"]["typeClass"] == "compound"
    assert top["restricted"]["valueType"] == "boolean"
    assert top["categories"]["multiple"] is True
    assert top["label"]["typeClass"] == "primitive"

    data_file = fields("dataFile")
    assert data_file["filesize"]["valueType"] == "number"
    assert data_file["checksum"]["typeClass"] == "compound"
    assert set(fields("dataFile.checksum")) == {"type", "value"}
    assert fields("label") == {}  # not an object
    assert fields("nope") == {}


def test_file_attribute_discovery_folds_each_dataset_before_unwinding_keys():
    pipeline = pipelines.section_fields(FILES, ["dataFile"])
    folded = pipeline[0]["$project"]["o"]
    assert "$reduce" in folded
    assert all(stage.get("$unwind") != "$f" for stage in pipeline)


def test_files_facet_counts_datasets_or_occurrences(client):
    params = {"block": FILES, "field": "dataFile.contentType"}
    by_dataset = client.get("/api/facet", params=params).json()
    by_file = client.get("/api/facet", params={**params, "mode": "occurrences"}).json()
    assert by_dataset["values"] == [
        {"value": "text/plain", "count": 2},
        {"value": "text/csv", "count": 1},
    ]
    assert by_file["values"] == [
        {"value": "text/plain", "count": 3},
        {"value": "text/csv", "count": 1},
    ]
    assert by_dataset["datasetsWithValue"] == 2
    assert by_dataset["datasetsWithoutValue"] == 2


def test_files_facet_handles_arrays_booleans_and_numbers(client):
    def values(field):
        r = client.get("/api/facet", params={"block": FILES, "field": field}).json()
        return {v["value"]: v["count"] for v in r["values"]}

    assert values("categories") == {"Code": 1, "Data": 1}
    assert values("restricted") == {False: 2, True: 1}
    assert values("dataFile.filesize") == {10: 1, 20: 1, 30: 1, 5: 1}


def test_files_facet_errors(client):
    get = lambda **p: client.get("/api/facet", params={"block": FILES, **p})  # noqa: E731
    assert get(field="nope").status_code == 404
    assert get(field="dataFile.nope").status_code == 404
    assert get(field="label.deeper").status_code == 404
    assert get(field="dataFile").status_code == 400
    assert get(field="dataFile.checksum").status_code == 400
    assert get(field="label", child="x").status_code == 400
    assert get(field="$label").status_code == 404
    assert get(field="").status_code == 422


def test_files_columns_join_all_files_of_a_dataset(client):
    r = client.post(
        "/api/table",
        json={"columns": [files_col("label"), files_col("dataFile.contentType"), files_col("categories")]},
    ).json()
    assert r["columns"] == ["id", "label", "dataFile.contentType", "categories"]
    assert r["rows"] == [
        ["pid:0", "a.txt; b.csv; d.txt", "text/plain; text/csv; text/plain", "Data; Code"],
        ["pid:1", "c.txt", "text/plain", ""],
        ["pid:2", "", "", ""],
        ["pid:3", "", "", ""],
    ]


def test_files_headers_are_qualified_without_the_marker_on_clash(client):
    r = client.post(
        "/api/table", json={"columns": [col("title"), files_col("title"), files_col("label")]}
    )
    assert r.status_code == 404  # no file has a "title"
    r = client.post(
        "/api/table", json={"columns": [files_col("label"), {"block": "geospatial", "field": "title"}]}
    ).json()
    assert r["columns"] == ["id", "label", "title"]


def test_files_filters_need_at_least_one_matching_file(client):
    def matching(*filters):
        r = filtered(client, list(filters), columns=[col("title")])
        assert r.status_code == 200, r.text
        return pids(r)

    assert matching(files_col("label")) == ["pid:0", "pid:1"]
    assert matching({**files_col("dataFile.contentType"), "values": ["text/csv"]}) == ["pid:0"]
    assert matching({**files_col("restricted"), "values": ["true"]}) == ["pid:0"]
    assert matching({**files_col("dataFile.filesize"), "values": ["5"]}) == ["pid:1"]
    assert matching({**files_col("categories"), "values": ["Code", "Nope"]}) == ["pid:0"]
    assert matching({**files_col("label"), "values": ["a.txt", "c.txt"]}) == ["pid:0", "pid:1"]
    # all filters must match, and a filter can mix metadata and file attributes
    assert matching(files_col("label"), {**col("language"), "values": ["Dutch"]}) == ["pid:0"]
    # each filter is checked on its own: different files may satisfy different filters
    both = [
        {**files_col("dataFile.contentType"), "values": ["text/csv"]},
        {**files_col("dataFile.filesize"), "values": ["10"]},
    ]
    assert matching(*both) == ["pid:0"]
    assert matching(
        {**files_col("dataFile.contentType"), "values": ["text/csv"]},
        {**files_col("dataFile.filesize"), "values": ["5"]},
    ) == []


def test_files_pipeline_reproduces_the_export(client):
    body = {
        "columns": [files_col("label"), files_col("dataFile.checksum.value")],
        "filters": [{**files_col("dataFile.contentType"), "values": ["text/plain"]}],
    }
    data = client.post("/api/table/pipeline", json=body).json()
    docs = list(_collection().aggregate(data["pipeline"]))
    assert docs == [
        {"id": "pid:0", "label": "a.txt; b.csv; d.txt",
         "dataFile_checksum_value": "md5-a.txt; md5-b.csv; md5-d.txt"},
        {"id": "pid:1", "label": "c.txt", "dataFile_checksum_value": "md5-c.txt"},
    ]
    exported = list(csv.reader(client.post("/api/table/export", json=body).text.splitlines()))
    assert exported[0] == ["id", "label", "dataFile.checksum.value"]
    assert exported[1:] == [list(d.values()) for d in docs]


DATASET = "@dataset"
VERSION = "@datasetVersion"


def attr(block, path):
    return {"block": block, "field": path}


def test_top_level_and_version_attributes_are_discovered(client):
    def fields(block, parent=None):
        params = {"block": block, **({"parent": parent} if parent else {})}
        return {f["name"]: f for f in client.get("/api/fields", params=params).json()["fields"]}

    top = fields(DATASET)
    # `_id` and the sections shown elsewhere (`datasetVersion`) are not listed
    assert {k: v["count"] for k, v in top.items()} == {"id": 3, "publisher": 3, "persistentUrl": 4, "locks": 1}
    assert top["locks"]["multiple"] is True
    assert top["id"]["valueType"] == "number"

    version = fields(VERSION)
    # `metadataBlocks` and `files` are not listed
    assert {k: v["count"] for k, v in version.items()} == {"id": 3, "versionState": 3, "license": 2}
    assert version["license"]["typeClass"] == "compound"
    assert {k: v["count"] for k, v in fields(VERSION, "license").items()} == {"name": 2, "uri": 1}
    assert fields(DATASET, "publisher") == {}


def test_top_level_and_version_facets(client):
    def facet(block, field, **extra):
        r = client.get("/api/facet", params={"block": block, "field": field, **extra})
        assert r.status_code == 200, r.text
        return r.json()

    publisher = facet(DATASET, "publisher")
    assert publisher["values"] == [{"value": "DANS", "count": 2}, {"value": "Other", "count": 1}]
    assert (publisher["datasetsWithValue"], publisher["datasetsWithoutValue"]) == (3, 1)
    assert [v["value"] for v in facet(DATASET, "locks")["values"]] == ["Ingest", "Workflow"]
    assert facet(VERSION, "license.name")["values"] == [{"value": "CC0", "count": 2}]
    states = facet(VERSION, "versionState", mode="occurrences")["values"]
    assert states == [{"value": "RELEASED", "count": 2}, {"value": "DRAFT", "count": 1}]


def test_top_level_and_version_validation(client):
    get = lambda block, field: client.get("/api/facet", params={"block": block, "field": field})  # noqa: E731
    assert get(DATASET, "datasetVersion").status_code == 400  # an object
    assert get(VERSION, "license").status_code == 400
    assert get(VERSION, "metadataBlocks").status_code == 400
    assert get(DATASET, "nope").status_code == 404
    assert get(VERSION, "license.nope").status_code == 404
    assert get(DATASET, "$publisher").status_code == 404


def test_top_level_and_version_columns_and_filters(client):
    body = {
        "columns": [attr(DATASET, "publisher"), attr(VERSION, "license.name"), col("title")],
    }
    r = client.post("/api/table", json=body).json()
    assert r["columns"] == ["id", "publisher", "license.name", "title"]
    assert r["rows"] == [
        ["pid:0", "DANS", "CC0", ""],
        ["pid:1", "DANS", "CC0", ""],
        ["pid:2", "Other", "", "=SUM(1)"],
        ["pid:3", "", "", ""],
    ]
    locks = client.post("/api/table", json={"columns": [attr(DATASET, "locks")]}).json()
    assert locks["rows"][0] == ["pid:0", "Ingest; Workflow"]

    def matching(*filters):
        r = filtered(client, list(filters), columns=[col("title")])
        assert r.status_code == 200, r.text
        return pids(r)

    assert matching({**attr(DATASET, "publisher"), "values": ["DANS"]}) == ["pid:0", "pid:1"]
    assert matching(attr(VERSION, "license.name")) == ["pid:0", "pid:1"]
    assert matching({**attr(VERSION, "versionState"), "values": ["RELEASED"]}) == ["pid:0", "pid:2"]
    assert matching(
        {**attr(VERSION, "versionState"), "values": ["RELEASED"]},
        {**attr(DATASET, "publisher"), "values": ["DANS"]},
        files_col("label"),
    ) == ["pid:0"]


def test_id_columns_do_not_clash_with_the_dataset_id_column(client):
    r = client.post(
        "/api/table", json={"columns": [attr(DATASET, "id"), attr(VERSION, "id")]}
    ).json()
    assert r["columns"] == ["id", "dataset.id", "datasetVersion.id"]
    assert r["rows"][0] == ["pid:0", "101", "201"]
    assert r["rows"][3] == ["pid:3", "", ""]


def test_top_level_pipeline_reproduces_the_export(client):
    body = {
        "columns": [attr(DATASET, "publisher"), attr(VERSION, "id")],
        "filters": [{**attr(VERSION, "versionState"), "values": ["RELEASED"]}],
    }
    data = client.post("/api/table/pipeline", json=body).json()
    docs = list(_collection().aggregate(data["pipeline"]))
    assert docs == [
        {"id": "pid:0", "publisher": "DANS", "datasetVersion_id": "201"},
        {"id": "pid:2", "publisher": "Other", "datasetVersion_id": "203"},
    ]
    exported = list(csv.reader(client.post("/api/table/export", json=body).text.splitlines()))
    assert exported[1:] == [list(d.values()) for d in docs]


def per_file(client, columns, filters=None, **extra):
    body = {"columns": columns, "filters": filters or [], "rows": "file", **extra}
    r = client.post("/api/table", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_one_row_per_file_repeats_dataset_values(client):
    r = per_file(
        client, [col("language"), files_col("label"), files_col("dataFile.contentType"), files_col("categories")]
    )
    # the dataset id and the file id (dataFile.id) always come first
    assert r["columns"] == ["id", "dataFile.id", "language", "label", "dataFile.contentType", "categories"]
    assert r["rows"] == [
        ["pid:0", "1001", "English; Dutch", "a.txt", "text/plain", "Data; Code"],
        ["pid:0", "1002", "English; Dutch", "b.csv", "text/csv", ""],
        ["pid:0", "1003", "English; Dutch", "d.txt", "text/plain", ""],
        ["pid:1", "1004", "English", "c.txt", "text/plain", ""],
    ]  # datasets without files have no rows
    assert (r["rowUnit"], r["totalRows"], r["matchingRows"], r["totalDatasets"]) == ("files", 4, 4, 4)


def test_file_id_is_not_duplicated_when_selected_and_not_added_per_dataset(client):
    selected = per_file(client, [files_col("label"), files_col("dataFile.id")])
    assert selected["columns"] == ["id", "label", "dataFile.id"]  # stays where it was put
    assert selected["rows"][0] == ["pid:0", "a.txt", "1001"]

    per_dataset = client.post("/api/table", json={"columns": [files_col("label")]}).json()
    assert per_dataset["columns"] == ["id", "label"]
    assert per_dataset["rows"][0] == ["pid:0", "a.txt; b.csv; d.txt"]


def test_one_row_per_file_with_only_dataset_columns_repeats_rows(client):
    r = per_file(client, [attr(DATASET, "publisher")])
    assert [row[2] for row in r["rows"]] == ["DANS", "DANS", "DANS", "DANS"]
    assert [row[:2] for row in r["rows"]] == [
        ["pid:0", "1001"], ["pid:0", "1002"], ["pid:0", "1003"], ["pid:1", "1004"],
    ]


def test_one_row_per_file_paging(client):
    columns = [files_col("label")]
    first = per_file(client, columns, limit=2)
    second = per_file(client, columns, limit=2, offset=2)
    assert [r[2] for r in first["rows"]] == ["a.txt", "b.csv"]
    assert [r[2] for r in second["rows"]] == ["d.txt", "c.txt"]
    assert second["matchingRows"] == 4


def test_file_filters_keep_only_the_matching_files(client):
    columns = [files_col("label")]
    csv_only = per_file(client, columns, [{**files_col("dataFile.contentType"), "values": ["text/csv"]}])
    assert [r[2] for r in csv_only["rows"]] == ["b.csv"]
    assert csv_only["matchingRows"] == 1

    plain = per_file(client, columns, [{**files_col("dataFile.contentType"), "values": ["text/plain"]}])
    assert [r[2] for r in plain["rows"]] == ["a.txt", "d.txt", "c.txt"]

    # unlike one row per dataset, two file filters must both hold for the same file
    same_file = per_file(
        client,
        columns,
        [
            {**files_col("dataFile.contentType"), "values": ["text/csv"]},
            {**files_col("dataFile.filesize"), "values": ["10"]},
        ],
    )
    assert same_file["rows"] == []
    assert same_file["matchingRows"] == 0


def test_dataset_and_file_filters_combine_in_file_mode(client):
    r = per_file(
        client,
        [files_col("label"), col("language")],
        [
            {**col("language"), "values": ["Dutch"]},
            {**files_col("dataFile.contentType"), "values": ["text/plain"]},
        ],
    )
    # pid:2 is Dutch but has no files; pid:1 has a text/plain file but is not Dutch
    assert r["rows"] == [
        ["pid:0", "1001", "a.txt", "English; Dutch"],
        ["pid:0", "1003", "d.txt", "English; Dutch"],
    ]
    assert r["matchingRows"] == 2


def test_file_mode_export_and_pipeline_match(client):
    body = {
        "columns": [col("language"), files_col("label"), files_col("dataFile.checksum.value")],
        "filters": [{**files_col("dataFile.contentType"), "values": ["text/plain"]}],
        "rows": "file",
    }
    data = client.post("/api/table/pipeline", json=body).json()
    docs = list(_collection().aggregate(data["pipeline"]))
    assert docs[0] == {
        "id": "pid:0", "dataFile_id": "1001", "language": "English; Dutch", "label": "a.txt",
        "dataFile_checksum_value": "md5-a.txt",
    }
    assert len(docs) == 3
    exported = list(csv.reader(client.post("/api/table/export", json=body).text.splitlines()))
    assert exported[0] == ["id", "dataFile.id", "language", "label", "dataFile.checksum.value"]
    assert exported[1:] == [list(d.values()) for d in docs]


def test_row_mode_is_validated(client):
    r = client.post("/api/table", json={"columns": [col("title")], "rows": "row"})
    assert r.status_code == 422
    # the default stays one row per dataset
    assert client.post("/api/table", json={"columns": [col("title")]}).json()["rowUnit"] == "datasets"


@pytest.fixture
def more(client):
    """A second collection; its first document has the same _id as one in ``docs``."""
    database = _collection().database
    clashing_id = _collection().find_one({"persistentUrl": "pid:1"})["_id"]
    database["more"].insert_many(
        [
            {**doc([cv("language", ["English"])]), "_id": clashing_id, "persistentUrl": "pid:m0"},
            {**doc([cv("language", "French")]), "persistentUrl": "pid:m1"},
        ]
    )
    database["notes"].insert_one({"text": "not a Dataverse export"})
    yield database["more"]
    database["more"].drop()
    database["notes"].drop()


def several(*names):
    return [("collection", n) for n in names]


def test_collections_are_listed(client, more):
    data = client.get("/api/collections").json()
    assert (data["database"], data["default"]) == ("dvagg_test", "docs")
    assert {c["name"]: (c["count"], c["dataverse"]) for c in data["collections"]} == {
        "docs": (4, True),
        "more": (2, True),
        "notes": (1, False),
    }


def test_unknown_collections_are_rejected(client, more):
    for name in ("nope", "system.views", "$cmd"):
        assert client.get("/api/blocks", params={"collection": name}).status_code == 404
    assert client.get("/api/blocks", params=several("docs", "nope")).status_code == 404


def test_one_collection_is_not_combined(client, more):
    assert client.get("/api/blocks", params={"collection": "more"}).json()["total"] == 2
    assert client.get("/api/blocks", params={"collection": "docs"}).json() == client.get("/api/blocks").json()
    path = {"block": "citation", "field": "language"}
    for params in ({}, {"collection": "docs"}):
        data = client.get("/api/facet/pipeline", params={**path, **params}).json()
        assert data["collections"] == ["docs"]
        assert not any("$unionWith" in stage for stage in data["pipeline"])
        assert not any("_collection" in str(stage) for stage in data["pipeline"])


def test_facet_over_several_collections(client, more):
    data = client.get(
        "/api/facet", params=[("block", "citation"), ("field", "language"), *several("docs", "more")]
    ).json()
    assert data["values"] == [
        {"value": "English", "count": 3},
        {"value": "Dutch", "count": 2},
        {"value": "French", "count": 1},
    ]
    # The document of ``more`` that has the _id of one in ``docs`` is still its own dataset.
    assert (data["totalDatasets"], data["datasetsWithValue"], data["datasetsWithoutValue"]) == (6, 5, 1)

    blocks = client.get("/api/blocks", params=several("docs", "more")).json()
    assert blocks["total"] == 6
    assert blocks["blocks"][0] == {"name": "citation", "count": 5}


def test_collection_is_an_attribute_when_combined(client, more):
    fields = client.get("/api/fields", params=[("block", "@dataset"), *several("docs", "more")]).json()["fields"]
    assert [f["count"] for f in fields if f["name"] == "_collection"] == [6]
    single = client.get("/api/fields", params={"block": "@dataset"}).json()["fields"]
    assert "_collection" not in [f["name"] for f in single]

    facet = client.get(
        "/api/facet", params=[("block", "@dataset"), ("field", "_collection"), *several("docs", "more")]
    ).json()
    assert facet["values"] == [{"value": "docs", "count": 4}, {"value": "more", "count": 2}]


def test_table_over_several_collections(client, more):
    body = {
        "columns": [col("language"), {"block": "@dataset", "field": "_collection"}],
        "filters": [col("language")],
    }
    params = several("docs", "more")
    data = client.post("/api/table", params=params, json=body).json()
    assert data["columns"] == ["id", "language", "_collection"]
    assert data["rows"] == [
        ["pid:0", "English; Dutch", "docs"],
        ["pid:1", "English", "docs"],
        ["pid:2", "Dutch", "docs"],
        ["pid:m0", "English", "more"],
        ["pid:m1", "French", "more"],
    ]
    assert (data["matchingRows"], data["totalRows"], data["totalDatasets"]) == (5, 6, 6)

    page = client.post("/api/table", params=params, json={**body, "limit": 2, "offset": 3}).json()
    assert [r[0] for r in page["rows"]] == ["pid:m0", "pid:m1"]

    pipeline = client.post("/api/table/pipeline", params=params, json=body).json()
    assert pipeline["collections"] == ["docs", "more"]
    assert "$unionWith" in str(pipeline["pipeline"][1])
    assert "Add the documents of collection 'more'" in pipeline["script"]
    docs = list(_collection().aggregate(pipeline["pipeline"]))
    assert [d["id"] for d in docs] == [r[0] for r in data["rows"]]

    exported = list(csv.reader(client.post("/api/table/export", params=params, json=body).text.splitlines()))
    assert exported[1:] == data["rows"]


def test_files_over_several_collections(client, more):
    body = {"columns": [files_col("label")], "rows": "file"}
    one = client.post("/api/table", json=body).json()
    both = client.post("/api/table", params=several("docs", "more"), json=body).json()
    assert both["totalRows"] == one["totalRows"] == 4  # ``more`` has no files
