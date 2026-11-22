"""Aggregation pipeline builders for exploring Dataverse metadata.

Field/block names are user supplied, so they are only ever used as
``$literal`` string constants (via ``$getField``) and never concatenated into
dotted paths or operator names.
"""

from typing import Any

Pipeline = list[dict[str, Any]]

# Joins the values of a multi-valued field into one cell.
ARRAY_SEPARATOR = "; "

BLOCKS_PATH = "$datasetVersion.metadataBlocks"


def _as_array(expr: Any) -> dict[str, Any]:
    """Normalise a single value or an array of values to an array."""
    return {"$cond": [{"$isArray": expr}, expr, [expr]]}


def _block_fields(block: str) -> dict[str, Any]:
    block_obj = {"$getField": {"field": {"$literal": block}, "input": BLOCKS_PATH}}
    return {"$getField": {"field": "fields", "input": block_obj}}


def _field_stages(block: str, field: str) -> Pipeline:
    """One document per dataset holding ``field``, exposing it as ``$fields``."""
    return [
        {"$project": {"fields": _block_fields(block)}},
        {"$unwind": "$fields"},
        {"$match": {"fields.typeName": field}},
    ]


def _compound_stages(block: str, field: str) -> Pipeline:
    """One document per compound object of ``field``, exposed as ``$cv``."""
    return [
        *_field_stages(block, field),
        {"$project": {"cv": _as_array("$fields.value")}},
        {"$unwind": "$cv"},
        {"$match": {"cv": {"$type": "object"}}},
    ]


def blocks() -> Pipeline:
    return [
        {"$project": {"b": {"$objectToArray": {"$ifNull": [BLOCKS_PATH, {}]}}}},
        {"$unwind": "$b"},
        {"$group": {"_id": "$b.k", "count": {"$sum": 1}}},
        {"$sort": {"count": -1, "_id": 1}},
        {"$project": {"_id": 0, "name": "$_id", "count": 1}},
    ]


def fields(block: str) -> Pipeline:
    return [
        {"$project": {"fields": _block_fields(block)}},
        {"$unwind": "$fields"},
        {
            "$group": {
                "_id": "$fields.typeName",
                "count": {"$sum": 1},
                "typeClass": {"$first": "$fields.typeClass"},
                "multiple": {"$first": "$fields.multiple"},
            }
        },
        {"$sort": {"count": -1, "_id": 1}},
        {
            "$project": {
                "_id": 0,
                "name": "$_id",
                "count": 1,
                "typeClass": 1,
                "multiple": 1,
            }
        },
    ]


def children(block: str, field: str) -> Pipeline:
    """Child fields of a compound field, counted once per dataset."""
    return [
        *_compound_stages(block, field),
        {"$project": {"kv": {"$objectToArray": "$cv"}}},
        {"$unwind": "$kv"},
        {
            "$group": {
                "_id": {"d": "$_id", "k": "$kv.k"},
                "typeClass": {"$first": "$kv.v.typeClass"},
                "multiple": {"$first": "$kv.v.multiple"},
            }
        },
        {
            "$group": {
                "_id": "$_id.k",
                "count": {"$sum": 1},
                "typeClass": {"$first": "$typeClass"},
                "multiple": {"$first": "$multiple"},
            }
        },
        {"$sort": {"count": -1, "_id": 1}},
        {
            "$project": {
                "_id": 0,
                "name": "$_id",
                "count": 1,
                "typeClass": 1,
                "multiple": 1,
            }
        },
    ]


def field_meta(block: str, field: str, child: str | None = None) -> Pipeline:
    """Find typeClass/multiple of a field or compound child (first hit)."""
    if child is None:
        return [
            *_field_stages(block, field),
            {
                "$project": {
                    "_id": 0,
                    "typeClass": "$fields.typeClass",
                    "multiple": "$fields.multiple",
                }
            },
            {"$limit": 1},
        ]
    return [
        *_compound_stages(block, field),
        {"$project": {"c": {"$getField": {"field": {"$literal": child}, "input": "$cv"}}}},
        {"$match": {"c": {"$type": "object"}}},
        {"$project": {"_id": 0, "typeClass": "$c.typeClass", "multiple": "$c.multiple"}},
        {"$limit": 1},
    ]


def _value_stages(block: str, field: str, child: str | None) -> Pipeline:
    """One document per value occurrence: ``{_id: <dataset id>, v: <value>}``."""
    if child is None:
        stages = [
            *_field_stages(block, field),
            {"$project": {"v": _as_array("$fields.value")}},
        ]
    else:
        stages = [
            *_compound_stages(block, field),
            {"$project": {"c": {"$getField": {"field": {"$literal": child}, "input": "$cv"}}}},
            {"$match": {"c": {"$type": "object"}}},
            {"$project": {"v": _as_array("$c.value")}},
        ]
    return [*stages, {"$unwind": "$v"}, {"$match": {"v": {"$ne": None}}}]


def _count_stages(by_dataset: bool) -> Pipeline:
    stages: Pipeline = []
    if by_dataset:
        stages += [{"$group": {"_id": {"d": "$_id", "v": "$v"}}}]
        stages += [{"$group": {"_id": "$_id.v", "count": {"$sum": 1}}}]
    else:
        stages += [{"$group": {"_id": "$v", "count": {"$sum": 1}}}]
    return [*stages, {"$sort": {"count": -1, "_id": 1}}]


def facet(
    block: str,
    field: str,
    child: str | None = None,
    *,
    offset: int = 0,
    limit: int = 10,
    by_dataset: bool = True,
) -> Pipeline:
    """Top values page plus totals (distinct values, datasets having a value)."""
    counted = _count_stages(by_dataset)
    return [
        *_value_stages(block, field, child),
        {
            "$facet": {
                "values": [*counted, {"$skip": offset}, {"$limit": limit}],
                "distinct": [*counted, {"$count": "n"}],
                "datasets": [{"$group": {"_id": "$_id"}}, {"$count": "n"}],
            }
        },
    ]


def _array_or_empty(expr: Any) -> dict[str, Any]:
    """Single value -> [value]; array -> itself; missing/null -> []."""
    return {
        "$let": {
            "vars": {"v": {"$ifNull": [expr, []]}},
            "in": {"$cond": [{"$isArray": "$$v"}, "$$v", ["$$v"]]},
        }
    }


def _value_of(obj: Any) -> dict[str, Any]:
    return {"$getField": {"field": "value", "input": obj}}


def _column_values(block: str, field: str, child: str | None) -> dict[str, Any]:
    """Expression yielding all values of a column of one dataset as an array."""
    match = {
        "$first": {
            "$filter": {
                "input": {"$ifNull": [_block_fields(block), []]},
                "as": "f",
                "cond": {"$eq": ["$$f.typeName", {"$literal": field}]},
            }
        }
    }
    values = _array_or_empty(_value_of(match))
    if child is None:
        return values
    objects = {
        "$filter": {
            "input": values,
            "as": "o",
            "cond": {"$eq": [{"$type": "$$o"}, "object"]},
        }
    }
    per_object = {
        "$map": {
            "input": objects,
            "as": "o",
            "in": _array_or_empty(
                _value_of({"$getField": {"field": {"$literal": child}, "input": "$$o"}})
            ),
        }
    }
    return {
        "$reduce": {
            "input": per_object,
            "initialValue": [],
            "in": {"$concatArrays": ["$$value", "$$this"]},
        }
    }


Filter = tuple[str, str, str | None, tuple[str, ...]]  # block, field, child, values


def _filter_condition(f: Filter) -> dict[str, Any]:
    block, field, child, values = f
    present = {
        "$filter": {
            "input": _column_values(block, field, child),
            "as": "x",
            "cond": {"$and": [{"$ne": ["$$x", None]}, {"$ne": ["$$x", ""]}]},
        }
    }
    if not values:
        return {"$gt": [{"$size": present}, 0]}
    # Compare as strings so numeric/boolean values match what the UI shows.
    as_text = {"$map": {"input": present, "as": "x", "in": {"$toString": "$$x"}}}
    return {
        "$gt": [{"$size": {"$setIntersection": [as_text, {"$literal": list(values)}]}}, 0]
    }


def _filter_stages(filters: list[Filter]) -> Pipeline:
    if not filters:
        return []
    return [{"$match": {"$expr": {"$and": [_filter_condition(f) for f in filters]}}}]


def count_matching(filters: list[Filter]) -> Pipeline:
    return [*_filter_stages(filters), {"$count": "n"}]


def _joined(values: dict[str, Any], separator: str) -> dict[str, Any]:
    """Flatten an array of values into one string, skipping nulls."""
    present = {"$filter": {"input": values, "as": "x", "cond": {"$ne": ["$$x", None]}}}
    as_text = {"$map": {"input": present, "as": "x", "in": {"$toString": "$$x"}}}
    joined = {
        "$reduce": {
            "input": as_text,
            "initialValue": None,
            "in": {
                "$cond": [
                    {"$eq": ["$$value", None]},
                    "$$this",
                    {"$concat": ["$$value", {"$literal": separator}, "$$this"]},
                ]
            },
        }
    }
    return {"$ifNull": [joined, ""]}


def table(
    columns: list[tuple[str, str, str | None]],
    names: list[str],
    *,
    filters: list[Filter] | None = None,
    separator: str = ARRAY_SEPARATOR,
    offset: int = 0,
    limit: int | None = None,
) -> Pipeline:
    """One document per dataset: ``id`` plus one joined string per column.

    ``names`` are the output field names, one per column.
    """
    project: dict[str, Any] = {
        "_id": 0,
        "id": {"$ifNull": ["$datasetVersion.datasetPersistentId", "$persistentUrl"]},
    }
    for (block, field, child), name in zip(columns, names, strict=True):
        project[name] = _joined(_column_values(block, field, child), separator)
    # Filter, sort and page before projecting so only the returned page is computed.
    stages: Pipeline = [*_filter_stages(filters or []), {"$sort": {"_id": 1}}]
    if offset:
        stages.append({"$skip": offset})
    if limit is not None:
        stages.append({"$limit": limit})
    return [*stages, {"$project": project}]


def facet_all(
    block: str, field: str, child: str | None = None, *, by_dataset: bool = True
) -> Pipeline:
    """Every value with its count, highest first (for export)."""
    return [*_value_stages(block, field, child), *_count_stages(by_dataset)]
