import csv
import io
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pymongo.collection import Collection

from . import pipelines
from .config import settings
from .db import get_collection

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="dv-mongo-aggregator")

Coll = Annotated[Collection, Depends(get_collection)]
Name = Annotated[str, Query(min_length=1, max_length=200)]
Mode = Literal["datasets", "occurrences"]


def _run(coll: Collection, pipeline: pipelines.Pipeline) -> list[dict]:
    return list(
        coll.aggregate(pipeline, allowDiskUse=True, maxTimeMS=settings.max_time_ms)
    )


def _require_leaf(
    coll: Collection, block: str, field: str, child: str | None
) -> dict:
    meta = _run(coll, pipelines.field_meta(block, field, child))
    if not meta:
        raise HTTPException(404, "Field not found")
    if meta[0].get("typeClass") == "compound":
        raise HTTPException(400, "Compound field has no values; select one of its children")
    return meta[0]


@app.get("/api/blocks")
def get_blocks(coll: Coll):
    return {
        "total": coll.estimated_document_count(),
        "blocks": _run(coll, pipelines.blocks()),
    }


@app.get("/api/fields")
def get_fields(coll: Coll, block: Name, parent: Name | None = None):
    pipeline = (
        pipelines.fields(block) if parent is None else pipelines.children(block, parent)
    )
    return {"fields": _run(coll, pipeline)}


@app.get("/api/facet")
def get_facet(
    coll: Coll,
    block: Name,
    field: Name,
    child: Name | None = None,
    limit: Annotated[int, Query(ge=1, le=10_000)] = 10,
    offset: Annotated[int, Query(ge=0)] = 0,
    mode: Mode = "datasets",
):
    meta = _require_leaf(coll, block, field, child)
    pipeline = pipelines.facet(
        block, field, child, offset=offset, limit=limit, by_dataset=mode == "datasets"
    )
    result = _run(coll, pipeline)[0]
    first = lambda key: result[key][0]["n"] if result[key] else 0  # noqa: E731
    total = coll.estimated_document_count()
    with_value = first("datasets")
    return {
        "typeClass": meta.get("typeClass"),
        "multiple": meta.get("multiple"),
        "mode": mode,
        "offset": offset,
        "limit": limit,
        "distinctValues": first("distinct"),
        "datasetsWithValue": with_value,
        "datasetsWithoutValue": total - with_value,
        "totalDatasets": total,
        "values": [{"value": v["_id"], "count": v["count"]} for v in result["values"]],
    }


@app.get("/api/facet/export")
def export_facet(
    coll: Coll,
    block: Name,
    field: Name,
    child: Name | None = None,
    mode: Mode = "datasets",
):
    _require_leaf(coll, block, field, child)
    pipeline = pipelines.facet_all(block, field, child, by_dataset=mode == "datasets")

    def rows() -> Iterator[str]:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["value", "count"])
        yield buf.getvalue()
        cursor = coll.aggregate(
            pipeline, allowDiskUse=True, maxTimeMS=settings.max_time_ms
        )
        for doc in cursor:
            buf.seek(0)
            buf.truncate()
            writer.writerow([doc["_id"], doc["count"]])
            yield buf.getvalue()

    name = "-".join([block, field, *([child] if child else [])])
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)
    return StreamingResponse(
        rows(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="facet-{safe}.csv"'},
    )


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
