"""Aggregation pipeline builders for exploring Dataverse metadata.

Field/block names are user supplied, so they are only ever used as
``$literal`` string constants (via ``$getField``) and never concatenated into
dotted paths or operator names.
"""

from typing import Any

Pipeline = list[dict[str, Any]]

# Joins the values of a multi-valued field into one cell.
ARRAY_SEPARATOR = "; "

# Pseudo block names for attributes that are not metadata fields. They cannot clash
# with a real metadata block (those are plain identifiers). For these sections the
# "field" is a dotted path of keys, e.g. ``dataFile.checksum.type`` or ``license.name``.
DATASET = "@dataset"  # top-level attributes of the document
VERSION = "@datasetVersion"  # attributes of ``datasetVersion``
FILES = "@files"  # attributes of every object in ``datasetVersion.files``
_DATASET_FILES = {"$ifNull": ["$datasetVersion.files", []]}


class Section:
    """Where the objects live whose attributes a pseudo block exposes."""

    def __init__(self, root: Any, *, many: bool = False, hidden: tuple[str, ...] = ()):
        self.root = root  # expression for the object (or array of objects) per dataset
        self.many = many  # True: root is an array and every element is one object
        self.hidden = hidden  # keys of the root object not listed (shown elsewhere)


SECTIONS = {
    DATASET: Section("$$ROOT", hidden=("_id", "datasetVersion")),
    VERSION: Section("$datasetVersion", hidden=("metadataBlocks", "files")),
    FILES: Section(_DATASET_FILES, many=True),
}


def is_section(block: str) -> bool:
    return block in SECTIONS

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


def _navigate(root: Any, path: list[str]) -> Any:
    """Follow ``path`` through nested objects; anything that is not an object gives null."""
    expr = root
    for key in path:
        expr = {
            "$let": {
                "vars": {"o": expr},
                "in": {
                    "$cond": [
                        {"$eq": [{"$type": "$$o"}, "object"]},
                        {"$getField": {"field": {"$literal": key}, "input": "$$o"}},
                        None,
                    ]
                },
            }
        }
    return expr


def section_path(field: str) -> list[str]:
    return field.split(".")


def _file_values(file: Any, path: list[str]) -> dict[str, Any]:
    """Values (always a list) at ``path`` inside one object."""
    return _array_or_empty(_navigate(file, path))


def _section_values(section: Section, path: list[str]) -> dict[str, Any]:
    """Values at ``path`` of a one-object-per-dataset section (always a list)."""
    return _file_values(section.root, path)


def _section_value_stages(section: Section, path: list[str]) -> Pipeline:
    """One document per dataset with ``v`` = array of the values at ``path``."""
    if section.many:
        return [
            {"$project": {"f": section.root}},
            {"$unwind": "$f"},
            {"$project": {"v": _file_values("$f", path)}},
        ]
    return [{"$project": {"v": _section_values(section, path)}}]


def section_fields(block: str, parent: list[str]) -> Pipeline:
    """Attributes found under ``parent`` in the section's objects, counted once per dataset."""
    section = SECTIONS[block]
    if section.many:
        stages: Pipeline = [
            {"$project": {"f": section.root}},
            {"$unwind": "$f"},
            {"$project": {"o": _navigate("$f", parent)}},
        ]
    else:
        stages = [{"$project": {"o": _navigate(section.root, parent)}}]
    hidden = [] if parent else [{"$match": {"kv.k": {"$nin": list(section.hidden)}}}]
    return [
        *stages,
        {"$match": {"o": {"$type": "object"}}},
        {"$project": {"kv": {"$objectToArray": "$o"}}},
        {"$unwind": "$kv"},
        {"$match": {"kv.v": {"$ne": None}}},
        *hidden,
        {"$group": {"_id": {"d": "$_id", "k": "$kv.k"}, "t": {"$first": {"$type": "$kv.v"}}}},
        {"$group": {"_id": "$_id.k", "count": {"$sum": 1}, "type": {"$first": "$t"}}},
        {"$sort": {"count": -1, "_id": 1}},
        {"$project": {"_id": 0, "name": "$_id", "count": 1, "type": 1}},
    ]


def section_meta(block: str, path: list[str]) -> Pipeline:
    """BSON type of the first value found at ``path`` in any of the section's objects."""
    section = SECTIONS[block]
    if section.many:
        stages: Pipeline = [
            {"$project": {"f": section.root}},
            {"$unwind": "$f"},
            {"$project": {"v": _navigate("$f", path)}},
        ]
    else:
        stages = [{"$project": {"v": _navigate(section.root, path)}}]
    return [
        *stages,
        {"$match": {"v": {"$ne": None}}},
        {"$limit": 1},
        {"$project": {"_id": 0, "type": {"$type": "$v"}}},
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
    if is_section(block):
        stages = _section_value_stages(SECTIONS[block], section_path(field))
    elif child is None:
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


def _has_value(values: Any, accepted: tuple[str, ...]) -> dict[str, Any]:
    """Boolean expression: ``values`` (an array) holds a value, or one of ``accepted``."""
    present = {
        "$filter": {
            "input": values,
            "as": "x",
            "cond": {"$and": [{"$ne": ["$$x", None]}, {"$ne": ["$$x", ""]}]},
        }
    }
    if not accepted:
        return {"$gt": [{"$size": present}, 0]}
    # Compare as strings so numeric/boolean values match what the UI shows.
    as_text = {"$map": {"input": present, "as": "x", "in": {"$toString": "$$x"}}}
    return {
        "$gt": [{"$size": {"$setIntersection": [as_text, {"$literal": list(accepted)}]}}, 0]
    }


def _filter_condition(f: Filter) -> dict[str, Any]:
    block, field, child, accepted = f
    if is_section(block):
        section, path = SECTIONS[block], section_path(field)
        if not section.many:
            return _has_value(_section_values(section, path), accepted)
        # True when at least one of the objects (files) of the dataset matches.
        per_object = {
            "$map": {
                "input": section.root,
                "as": "file",
                "in": _has_value(_file_values("$$file", path), accepted),
            }
        }
        return {"$anyElementTrue": [per_object]}
    return _has_value(_column_values(block, field, child), accepted)


def _filter_stages(filters: list[Filter]) -> Pipeline:
    if not filters:
        return []
    return [{"$match": {"$expr": {"$and": [_filter_condition(f) for f in filters]}}}]


# Name of the field that holds one file object while there is one row per file.
FILE_FIELD = "_file"


def _file_match_stages(filters: list[Filter]) -> Pipeline:
    """With one row per file: keep the files that themselves match the file filters."""
    conditions = [
        _has_value(_file_values(f"${FILE_FIELD}", section_path(field)), accepted)
        for block, field, _child, accepted in filters
        if block == FILES
    ]
    return [{"$match": {"$expr": {"$and": conditions}}}] if conditions else []


def _one_row_per_file(
    filters: list[Filter], dataset_fields: dict[str, Any] | None = None
) -> Pipeline:
    """Datasets that can match, then one document per file that matches the file filters.

    Datasets are filtered first (a file filter means "has a matching file" there), which
    keeps the unwind small; the file filters are then applied to every single file.
    ``dataset_fields`` are computed once per dataset, before the unwind, and carried along.
    """
    return [
        *_filter_stages(filters),
        {"$sort": {"_id": 1}},
        {"$project": {FILE_FIELD: _DATASET_FILES, **(dataset_fields or {})}},
        {"$unwind": f"${FILE_FIELD}"},
        *_file_match_stages(filters),
    ]


def count_matching(filters: list[Filter], rows: str = "dataset") -> Pipeline:
    if rows == "file":
        return [*_one_row_per_file(filters), {"$count": "n"}]
    return [*_filter_stages(filters), {"$count": "n"}]


def count_all_rows(rows: str = "dataset") -> Pipeline:
    """Number of rows without any filter: datasets, or files over all datasets."""
    if rows == "file":
        return [
            {"$group": {"_id": None, "n": {"$sum": {"$size": _DATASET_FILES}}}},
        ]
    return [{"$count": "n"}]


def _join_values(values: Any, separator: str) -> dict[str, Any]:
    """Join an array of values into one string, skipping nulls; null when nothing is left."""
    present = {"$filter": {"input": values, "as": "x", "cond": {"$ne": ["$$x", None]}}}
    as_text = {"$map": {"input": present, "as": "x", "in": {"$toString": "$$x"}}}
    return {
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


def _cell(block: str, field: str, child: str | None, separator: str) -> dict[str, Any]:
    """One table cell: all values of the column joined into a string."""
    if is_section(block):
        section, path = SECTIONS[block], section_path(field)
        if section.many:
            # Join per object (file) first: joining the already joined parts gives the
            # same text and avoids one huge array for datasets with thousands of files.
            per_object = {
                "$map": {
                    "input": section.root,
                    "as": "file",
                    "in": _join_values(_file_values("$$file", path), separator),
                }
            }
            joined = _join_values(per_object, separator)
        else:
            joined = _join_values(_section_values(section, path), separator)
    else:
        joined = _join_values(_column_values(block, field, child), separator)
    return {"$ifNull": [joined, ""]}


def _file_cell(path: list[str], separator: str) -> dict[str, Any]:
    """With one row per file: the file's own values at ``path``, joined into a string."""
    return {"$ifNull": [_join_values(_file_values(f"${FILE_FIELD}", path), separator), ""]}


def table(
    columns: list[tuple[str, str, str | None]],
    names: list[str],
    *,
    filters: list[Filter] | None = None,
    separator: str = ARRAY_SEPARATOR,
    offset: int = 0,
    limit: int | None = None,
    rows: str = "dataset",
) -> Pipeline:
    """One document per dataset (or per file): ``id`` plus one joined string per column.

    ``names`` are the output field names, one per column. With ``rows="file"`` the file
    attributes hold the file's own values and every other column repeats the value of
    the dataset the file belongs to.
    """
    id_expr = {"$ifNull": ["$datasetVersion.datasetPersistentId", "$persistentUrl"]}
    if rows == "file":
        # Dataset-level cells are computed once per dataset, before the unwind.
        dataset_fields: dict[str, Any] = {"id": id_expr}
        project: dict[str, Any] = {"_id": 0, "id": "$id"}
        for (block, field, child), name in zip(columns, names, strict=True):
            if block == FILES:
                project[name] = _file_cell(section_path(field), separator)
            else:
                dataset_fields[name] = _cell(block, field, child, separator)
                project[name] = f"${name}"
        stages = _one_row_per_file(filters or [], dataset_fields)
    else:
        project = {"_id": 0, "id": id_expr}
        for (block, field, child), name in zip(columns, names, strict=True):
            project[name] = _cell(block, field, child, separator)
        # Filter, sort and page before projecting so only the returned page is computed.
        stages = [*_filter_stages(filters or []), {"$sort": {"_id": 1}}]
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
