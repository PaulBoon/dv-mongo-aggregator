import re
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator
from pymongo.collection import Collection
from pymongo.errors import PyMongoError

from . import pipelines
from .config import settings
from .csvutil import safe_filename, stream_csv
from .db import Source, collection_names, get_collection, get_source
from .script import render as render_script

STATIC_DIR = Path(__file__).parent / "static"
MAX_COLUMNS = 20
MAX_FILTERS = 10
MAX_FILTER_VALUES = 100
FILE_ID_FIELD = "dataFile.id"  # always a column when there is one row per file

app = FastAPI(title="dv-mongo-aggregator")

Coll = Annotated[Source, Depends(get_source)]
Name = Annotated[str, Query(min_length=1, max_length=200)]
Mode = Literal["datasets", "occurrences"]
RowMode = Literal["dataset", "file"]  # what one row of the table is


def _run(coll: Source, pipeline: pipelines.Pipeline) -> list[dict]:
    return list(
        coll.aggregate(pipeline, allowDiskUse=True, maxTimeMS=settings.max_time_ms)
    )


_VALUE_TYPES = {"int": "number", "long": "number", "double": "number", "decimal": "number", "bool": "boolean"}


def _value_type(bson_type: str) -> str:
    return _VALUE_TYPES.get(bson_type, bson_type)


def _require_leaf(
    coll: Source, block: str, field: str, child: str | None
) -> dict:
    if pipelines.is_section(block):
        if child is not None:
            raise HTTPException(400, "Attributes are addressed by one dotted path")
        found = _run(coll, pipelines.section_meta(block, pipelines.section_path(field)))
        if not found:
            raise HTTPException(404, "Field not found")
        if found[0]["type"] == "object":
            raise HTTPException(400, "Object attribute has no values; select one of its attributes")
        return {"typeClass": "primitive", "multiple": found[0]["type"] == "array"}
    meta = _run(coll, pipelines.field_meta(block, field, child))
    if not meta:
        raise HTTPException(404, "Field not found")
    if meta[0].get("typeClass") == "compound":
        raise HTTPException(400, "Compound field has no values; select one of its children")
    return meta[0]


def _mask_credentials(uri: str) -> str:
    return re.sub(r"//[^/@]*@", "//***@", uri)


@app.get("/api/status")
def get_status(coll: Annotated[Collection, Depends(get_collection)]):
    info = {
        "uri": _mask_credentials(settings.mongo_uri),
        "database": coll.database.name,
        "collection": coll.name,
    }
    try:
        coll.database.command("ping")
    except PyMongoError as e:
        # Drop pymongo's long timeout/topology dump, keep the cause.
        reason = re.split(r" \(configured timeouts|, Timeout:", str(e))[0]
        return {**info, "connected": False, "error": f"{type(e).__name__}: {reason}"[:300]}
    return {**info, "connected": True}


@app.get("/api/collections")
def get_collections(default: Annotated[Collection, Depends(get_collection)]):
    """The collections of the database that can be explored, with their document counts.

    ``dataverse`` is false for a collection whose first document has no metadata blocks.
    """
    check = [
        {"$limit": 1},
        {"$project": {"_id": 0, "ok": {"$eq": [{"$type": pipelines.BLOCKS_PATH}, "object"]}}},
    ]
    found = []
    for name in collection_names(default.database):
        coll = default.database[name]
        first = next(iter(coll.aggregate(check)), None)
        found.append(
            {
                "name": name,
                "count": coll.estimated_document_count(),
                "dataverse": bool(first and first["ok"]),
            }
        )
    return {"database": default.database.name, "default": default.name, "collections": found}


@app.get("/api/blocks")
def get_blocks(coll: Coll):
    return {
        "total": coll.estimated_document_count(),
        "blocks": _run(coll, pipelines.blocks()),
    }


@app.get("/api/fields")
def get_fields(coll: Coll, block: Name, parent: Name | None = None):
    if pipelines.is_section(block):
        parent_path = pipelines.section_path(parent) if parent else []
        return {
            "fields": [
                {
                    "name": item["name"],
                    "count": item["count"],
                    "typeClass": "compound" if item["type"] == "object" else "primitive",
                    "multiple": item["type"] == "array",
                    "valueType": _value_type(item["type"]),
                }
                for item in _run(coll, pipelines.section_fields(block, parent_path))
            ]
        }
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

    def rows() -> Iterator[list]:
        yield ["value", "count"]
        cursor = coll.aggregate(
            pipeline, allowDiskUse=True, maxTimeMS=settings.max_time_ms
        )
        for doc in cursor:
            yield [doc["_id"], doc["count"]]

    safe = safe_filename("-".join([block, field, *([child] if child else [])]))
    return StreamingResponse(
        stream_csv(rows()),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="facet-{safe}.csv"'},
    )


def _pipeline_response(coll: Source, pipeline: pipelines.Pipeline) -> dict:
    full = coll.pipeline(pipeline)
    return {
        "database": coll.database.name,
        "collection": coll.name,
        "collections": coll.names,
        "pipeline": full,
        "script": render_script(
            full, database=coll.database.name, collection=coll.name
        ),
    }


@app.get("/api/facet/pipeline")
def facet_pipeline(
    coll: Coll,
    block: Name,
    field: Name,
    child: Name | None = None,
    mode: Mode = "datasets",
):
    """The pipeline behind the facet export: every value with its count."""
    _require_leaf(coll, block, field, child)
    pipeline = pipelines.facet_all(block, field, child, by_dataset=mode == "datasets")
    return _pipeline_response(coll, pipeline)


class Column(BaseModel):
    block: str = Field(min_length=1, max_length=200)
    field: str = Field(min_length=1, max_length=200)
    child: str | None = Field(default=None, min_length=1, max_length=200)

    @property
    def key(self) -> tuple[str, str, str | None]:
        return (self.block, self.field, self.child)


class TableFilter(Column):
    """Dataset must have a value for this field; with ``values``, one of those."""

    values: list[Annotated[str, Field(min_length=1, max_length=500)]] = Field(
        default_factory=list, max_length=MAX_FILTER_VALUES
    )

    @property
    def spec(self) -> pipelines.Filter:
        return (self.block, self.field, self.child, tuple(self.values))


class TableRequest(BaseModel):
    columns: list[Column] = Field(min_length=1, max_length=MAX_COLUMNS)
    filters: list[TableFilter] = Field(default_factory=list, max_length=MAX_FILTERS)
    rows: RowMode = "dataset"

    @model_validator(mode="after")
    def _unique_columns_and_filters(self):
        for items, what in ((self.columns, "columns"), (self.filters, "filters")):
            keys = [c.key for c in items]
            if len(set(keys)) != len(keys):
                raise ValueError(f"Duplicate {what}")
        return self

    @property
    def table_columns(self) -> list[Column]:
        """The selected columns; with one row per file ``dataFile.id`` comes first.

        A ``dataFile.id`` column the user selected stays where they put it.
        """
        file_id = Column(block=pipelines.FILES, field=FILE_ID_FIELD)
        if self.rows == "file" and file_id.key not in [c.key for c in self.columns]:
            return [file_id, *self.columns]
        return self.columns


class PreviewRequest(TableRequest):
    limit: int = Field(default=10, ge=1, le=1000)
    offset: int = Field(default=0, ge=0)


def _headers(columns: list[Column]) -> list[str]:
    """``field`` / ``field.child``; block-qualified where that would clash.

    ``id`` is also qualified, because the first CSV column is the dataset id.
    """
    short = [".".join(p for p in (c.field, c.child) if p) for c in columns]
    return [
        f"{c.block.removeprefix('@')}.{s}" if short.count(s) > 1 or s == "id" else s
        for c, s in zip(columns, short)
    ]


def _output_names(headers: list[str]) -> list[str]:
    """Safe, unique MongoDB field names for the columns (``id`` and the file field are taken)."""
    used = {"id", pipelines.FILE_FIELD}
    names = []
    for header in headers:
        base = re.sub(r"\W", "_", header) or "column"
        name, n = base, 2
        while name in used:
            name, n = f"{base}_{n}", n + 1
        used.add(name)
        names.append(name)
    return names


def _table_pipeline(
    req: TableRequest, *, offset: int = 0, limit: int | None = None
) -> tuple[pipelines.Pipeline, list[str]]:
    names = _output_names(_headers(req.table_columns))
    pipeline = pipelines.table(
        [c.key for c in req.table_columns],
        names,
        filters=[f.spec for f in req.filters],
        rows=req.rows,
        offset=offset,
        limit=limit,
    )
    return pipeline, names


def _table_rows(
    coll: Source, req: TableRequest, *, offset: int = 0, limit: int | None = None
) -> Iterator[list[str]]:
    pipeline, names = _table_pipeline(req, offset=offset, limit=limit)
    cursor = coll.aggregate(pipeline, allowDiskUse=True, maxTimeMS=settings.max_time_ms)
    for doc in cursor:
        yield [doc.get("id") or "", *(doc.get(name, "") for name in names)]


def _validate(coll: Source, req: TableRequest) -> None:
    for c in [*req.columns, *req.filters]:
        _require_leaf(coll, c.block, c.field, c.child)


@app.post("/api/table")
def table_preview(coll: Coll, req: PreviewRequest):
    _validate(coll, req)
    rows = list(_table_rows(coll, req, offset=req.offset, limit=req.limit))
    if req.rows == "file":
        counted = _run(coll, pipelines.count_all_rows("file"))
        total_rows = counted[0]["n"] if counted else 0
    else:
        total_rows = coll.estimated_document_count()
    if req.filters:
        counted = _run(coll, pipelines.count_matching([f.spec for f in req.filters], req.rows))
        matching = counted[0]["n"] if counted else 0
    else:
        matching = total_rows
    return {
        "columns": ["id", *_headers(req.table_columns)],
        "rows": rows,
        "offset": req.offset,
        "rowUnit": "files" if req.rows == "file" else "datasets",
        "totalRows": total_rows,
        "matchingRows": matching,
        "totalDatasets": coll.estimated_document_count(),
    }


@app.post("/api/table/pipeline")
def table_pipeline(coll: Coll, req: TableRequest):
    """The pipeline behind the CSV export: all matching datasets, no paging."""
    _validate(coll, req)
    return _pipeline_response(coll, _table_pipeline(req)[0])


@app.post("/api/table/export")
def table_export(coll: Coll, req: TableRequest):
    _validate(coll, req)

    def rows() -> Iterator[list[str]]:
        yield ["id", *_headers(req.table_columns)]
        yield from _table_rows(coll, req)

    return StreamingResponse(
        stream_csv(rows()),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="datasets.csv"'},
    )


class RevalidatingStaticFiles(StaticFiles):
    """Static files that browsers must revalidate (ETag), so UI changes show up at once."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", RevalidatingStaticFiles(directory=STATIC_DIR), name="static")
