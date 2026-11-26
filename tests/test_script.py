import json
import shutil
import subprocess

import pytest

from dvagg import pipelines
from dvagg.script import render

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

# Runs a rendered script against a fake ``db`` that just returns the pipeline it is given.
HARNESS = """
let captured;
const db = {getSiblingDB: () => ({getCollection: () => ({aggregate: (p) => { captured = p; }})})};
%s
process.stdout.write(JSON.stringify(captured));
"""

COLUMNS = [
    ("citation", "language", None),
    ("citation", "author", "authorName"),
    ("@files", "dataFile.checksum.type", None),
    ("@datasetVersion", "license.name", None),
]
NAMES = ["language", "author_authorName", "dataFile_checksum_type", "license_name"]
FILTERS = [
    ("citation", "language", None, ("English", "Dutch")),
    ("@dataset", "publisher", None, ()),
    ("@files", "dataFile.contentType", None, ("text/csv",)),
    ("citation", "author", "authorName", ()),
]
HOSTILE = "x\nprocess.exit(3)//\u2028process.exit(4)"


def evaluate(pipeline):
    script = render(pipeline, database="db", collection="docs")
    run = subprocess.run(["node", "-e", HARNESS % script], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


PIPELINES = {
    "dataset table": pipelines.table(COLUMNS, NAMES, filters=FILTERS, offset=10, limit=10),
    "file table": pipelines.table(COLUMNS, NAMES, filters=FILTERS, rows="file"),
    "facet of a child": pipelines.facet_all("citation", "author", "authorName"),
    "facet of a file attribute": pipelines.facet_all("@files", "dataFile.checksum.type", by_dataset=False),
    "several collections": [
        *pipelines.source_stages(["docs", "life", "phys"]),
        *pipelines.table(COLUMNS[:2], NAMES[:2], filters=FILTERS[:1], limit=5),
    ],
    "hostile names": pipelines.table(
        [("citation", HOSTILE, None)], ["a"], filters=[("citation", HOSTILE, None, (HOSTILE,))]
    ),
}


@needs_node
@pytest.mark.parametrize("pipeline", PIPELINES.values(), ids=PIPELINES.keys())
def test_script_evaluates_to_the_same_pipeline(pipeline):
    assert evaluate(pipeline) == json.loads(json.dumps(pipeline))


def test_script_is_commented_and_broken_into_parts():
    script = render(PIPELINES["dataset table"], database="json_inspect", collection="docs")
    assert 'db.getSiblingDB("json_inspect").getCollection("docs").aggregate([' in script
    assert "// 1. Keep the datasets that match every filter" in script
    # Filters and columns are named parts, and repeated logic is a helper defined once.
    assert "const filter_1 = hasOneOf(" in script
    assert "const col_author_authorName = " in script
    assert script.count("const joinValues = ") == 1
    assert "{ $match: { $expr: { $and: [filter_1, filter_2, filter_3, filter_4] } } }" in script


def test_comments_cannot_contain_code():
    script = render(PIPELINES["hostile names"], database="db", collection="docs")
    # Newlines and Unicode line separators in names are flattened inside comments.
    assert all("\u2028" not in line for line in script.splitlines())
    assert not any(line.startswith("process.exit") for line in script.splitlines())
