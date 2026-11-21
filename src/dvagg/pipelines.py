"""Aggregation pipeline builders for exploring Dataverse metadata.

Field/block names are user supplied, so they are only ever used as
``$literal`` string constants (via ``$getField``) and never concatenated into
dotted paths or operator names.
"""

from typing import Any

Pipeline = list[dict[str, Any]]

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


def facet_all(
    block: str, field: str, child: str | None = None, *, by_dataset: bool = True
) -> Pipeline:
    """Every value with its count, highest first (for export)."""
    return [*_value_stages(block, field, child), *_count_stages(by_dataset)]
