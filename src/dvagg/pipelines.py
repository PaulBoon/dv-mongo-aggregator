"""Aggregation pipeline builders for exploring Dataverse metadata.

Field/block names are user supplied, so they are only ever used as
``$literal`` string constants (via ``$getField``) and never concatenated into
dotted paths or operator names.
"""

from typing import Any

from .script import helper, tag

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


# Attribute added to every document when several collections are combined.
COLLECTION_FIELD = "_collection"


def source_stages(names: list[str]) -> Pipeline:
    """Stages that make the documents of several collections look like one collection.

    The first collection is the one the pipeline runs on; the others are added with
    ``$unionWith``. Every document gets ``_collection`` (an attribute like any other, so it
    can be counted, filtered and shown) and an ``_id`` that is unique across collections,
    so counting "once per dataset" and the stable sort on ``_id`` keep working in every
    later stage. A single collection needs none of this.
    """
    if len(names) < 2:
        return []

    def mark(name: str) -> dict[str, Any]:
        return {
            "$set": {
                COLLECTION_FIELD: {"$literal": name},
                "_id": {"c": {"$literal": name}, "i": "$_id"},
            }
        }

    first, *others = names
    return [
        tag(mark(first), f"Documents of collection {first!r}: note the collection, make _id unique"),
        *(
            tag(
                {"$unionWith": {"coll": name, "pipeline": [mark(name)]}},
                f"Add the documents of collection {name!r}, marked the same way",
            )
            for name in others
        ),
    ]

BLOCKS_PATH = "$datasetVersion.metadataBlocks"


def _as_array(expr: Any) -> dict[str, Any]:
    """Normalise a single value or an array of values to an array."""
    return {"$cond": [{"$isArray": expr}, expr, [expr]]}


@helper("blockFields", "The fields array of a metadata block (null when the dataset has no such block)")
def _block_fields(block: str) -> dict[str, Any]:
    block_obj = {"$getField": {"field": {"$literal": block}, "input": BLOCKS_PATH}}
    return {"$getField": {"field": "fields", "input": block_obj}}


def _field_stages(block: str, field: str) -> Pipeline:
    """One document per dataset holding ``field``, exposing it as ``$fields``."""
    return [
        tag({"$project": {"fields": _block_fields(block)}}, f"Take the fields array of block {block!r}"),
        tag({"$unwind": "$fields"}, "One document per field"),
        tag({"$match": {"fields.typeName": field}}, f"Keep the field {field!r}"),
    ]


def _compound_stages(block: str, field: str) -> Pipeline:
    """One document per compound object of ``field``, exposed as ``$cv``."""
    return [
        *_field_stages(block, field),
        tag({"$project": {"cv": _as_array("$fields.value")}}, "The compound value as an array of objects"),
        tag({"$unwind": "$cv"}, "One document per compound object"),
        tag({"$match": {"cv": {"$type": "object"}}}, "Ignore anything that is not an object"),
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


@helper("step", "Step into the child with that key; null when the parent is not an object")
def _step(parent: Any, key: str) -> dict[str, Any]:
    return {
        "$let": {
            "vars": {"o": parent},
            "in": {
                "$cond": [
                    {"$eq": [{"$type": "$$o"}, "object"]},
                    {"$getField": {"field": {"$literal": key}, "input": "$$o"}},
                    None,
                ]
            },
        }
    }


def _navigate(root: Any, path: list[str]) -> Any:
    """Follow ``path`` through nested objects; anything that is not an object gives null."""
    expr = root
    for key in path:
        expr = _step(expr, key)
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
            tag({"$project": {"f": section.root}}, "The objects (files) of the dataset"),
            tag({"$unwind": "$f"}, "One document per object"),
            tag({"$project": {"v": _file_values("$f", path)}}, "The values at the path, as an array"),
        ]
    return [tag({"$project": {"v": _section_values(section, path)}}, "The values at the path, as an array")]


def section_fields(block: str, parent: list[str]) -> Pipeline:
    """Attributes found under ``parent`` in the section's objects, counted once per dataset."""
    section = SECTIONS[block]
    if section.many:
        object_at_parent = {
            "$let": {
                "vars": {"o": _navigate("$$this", parent)},
                "in": {
                    "$cond": [
                        {"$eq": [{"$type": "$$o"}, "object"]},
                        "$$o",
                        {},
                    ]
                },
            }
        }
        stages: Pipeline = [
            {
                "$project": {
                    "o": {
                        "$reduce": {
                            "input": section.root,
                            "initialValue": {},
                            "in": {"$mergeObjects": ["$$value", object_at_parent]},
                        }
                    }
                }
            },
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
        {
            "$group": {
                "_id": {"d": "$_id", "k": "$kv.k"},
                "t": {"$first": {"$type": "$kv.v"}},
            }
        },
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
            tag({"$project": {"v": _as_array("$fields.value")}}, "The value(s) of the field as an array"),
        ]
    else:
        stages = [
            *_compound_stages(block, field),
            tag(
                {"$project": {"c": {"$getField": {"field": {"$literal": child}, "input": "$cv"}}}},
                f"Take the child {child!r} of every compound object",
            ),
            tag({"$match": {"c": {"$type": "object"}}}, "Skip objects without that child"),
            tag({"$project": {"v": _as_array("$c.value")}}, "The value(s) of the child as an array"),
        ]
    return [
        *stages,
        tag({"$unwind": "$v"}, "One document per value"),
        tag({"$match": {"v": {"$ne": None}}}, "Ignore empty values"),
    ]


def _count_stages(by_dataset: bool) -> Pipeline:
    stages: Pipeline = []
    if by_dataset:
        stages += [tag({"$group": {"_id": {"d": "$_id", "v": "$v"}}}, "Count a value once per dataset")]
        stages += [tag({"$group": {"_id": "$_id.v", "count": {"$sum": 1}}}, "Number of datasets per value")]
    else:
        stages += [tag({"$group": {"_id": "$v", "count": {"$sum": 1}}}, "Number of occurrences per value")]
    return [*stages, tag({"$sort": {"count": -1, "_id": 1}}, "Highest count first, then by value")]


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


@helper("asArray", "Single value -> [value]; array -> itself; missing or null -> []")
def _array_or_empty(expr: Any) -> dict[str, Any]:
    return {
        "$let": {
            "vars": {"v": {"$ifNull": [expr, []]}},
            "in": {"$cond": [{"$isArray": "$$v"}, "$$v", ["$$v"]]},
        }
    }


def _value_of(obj: Any) -> dict[str, Any]:
    return {"$getField": {"field": "value", "input": obj}}


def _label(block: str, field: str, child: str | None = None) -> str:
    return " › ".join(part for part in (block, field, child) if part)


@helper("fieldValues", "All values of a metadata field of one dataset, as an array")
def _field_values(block: str, field: str) -> dict[str, Any]:
    match = tag(
        {
            "$first": {
                "$filter": {
                    "input": {"$ifNull": [_block_fields(block), []]},
                    "as": "f",
                    "cond": {"$eq": ["$$f.typeName", {"$literal": field}]},
                }
            }
        },
        "The first field of the block with that typeName",
    )
    return _array_or_empty(_value_of(match))


@helper("childValues", "All values of one child of a compound field, over all its objects, as an array")
def _child_values(block: str, field: str, child: str) -> dict[str, Any]:
    objects = tag(
        {
            "$filter": {
                "input": _field_values(block, field),
                "as": "o",
                "cond": {"$eq": [{"$type": "$$o"}, "object"]},
            }
        },
        "The compound objects of the field",
    )
    per_object = tag(
        {
            "$map": {
                "input": objects,
                "as": "o",
                "in": _array_or_empty(
                    _value_of({"$getField": {"field": {"$literal": child}, "input": "$$o"}})
                ),
            }
        },
        "The child's value(s) of every object, one array per object",
    )
    return {
        "$reduce": {
            "input": per_object,
            "initialValue": [],
            "in": {"$concatArrays": ["$$value", "$$this"]},
        }
    }


def _column_values(block: str, field: str, child: str | None) -> dict[str, Any]:
    """Expression yielding all values of a column of one dataset as an array."""
    if child is None:
        return _field_values(block, field)
    return _child_values(block, field, child)


Filter = tuple[str, str, str | None, tuple[str, ...]]  # block, field, child, values


@helper("hasAny", "True when the array holds a value that is not null or empty")
def _has_any(values: Any) -> dict[str, Any]:
    present = tag(
        {
            "$filter": {
                "input": values,
                "as": "x",
                "cond": {"$and": [{"$ne": ["$$x", None]}, {"$ne": ["$$x", ""]}]},
            }
        },
        "The values that are not null or empty",
    )
    return {"$gt": [{"$size": present}, 0]}


@helper("hasOneOf", "True when the array holds at least one of the accepted values, compared as text")
def _has_one_of(values: Any, accepted: Any) -> dict[str, Any]:
    present = tag(
        {
            "$filter": {
                "input": values,
                "as": "x",
                "cond": {"$and": [{"$ne": ["$$x", None]}, {"$ne": ["$$x", ""]}]},
            }
        },
        "The values that are not null or empty",
    )
    # Compare as strings so numeric/boolean values match what the UI shows.
    as_text = tag(
        {"$map": {"input": present, "as": "x", "in": {"$toString": "$$x"}}},
        "As text, so numbers and booleans match what the UI shows",
    )
    return {"$gt": [{"$size": {"$setIntersection": [as_text, {"$literal": accepted}]}}, 0]}


def _has_value(values: Any, accepted: tuple[str, ...]) -> dict[str, Any]:
    """Boolean expression: ``values`` (an array) holds a value, or one of ``accepted``."""
    return _has_one_of(values, list(accepted)) if accepted else _has_any(values)


def _filter_condition(f: Filter, name: str | None = None) -> dict[str, Any]:
    block, field, child, accepted = f
    wanted = f"has one of {len(accepted)} listed value(s)" if accepted else "has a value"
    note = f"Filter: {_label(block, field, child)} {wanted}"
    if is_section(block):
        section, path = SECTIONS[block], section_path(field)
        if not section.many:
            return tag(_has_value(_section_values(section, path), accepted), note, name)
        # True when at least one of the objects (files) of the dataset matches.
        per_object = tag(
            {
                "$map": {
                    "input": section.root,
                    "as": "file",
                    "in": _has_value(_file_values("$$file", path), accepted),
                }
            },
            "For every file: does it match?",
        )
        return tag({"$anyElementTrue": [per_object]}, f"{note} (in at least one file)", name)
    return tag(_has_value(_column_values(block, field, child), accepted), note, name)


def _filter_stages(filters: list[Filter]) -> Pipeline:
    if not filters:
        return []
    conditions = [_filter_condition(f, f"filter_{i}") for i, f in enumerate(filters, 1)]
    return [tag({"$match": {"$expr": {"$and": conditions}}}, "Keep the datasets that match every filter")]


# Name of the field that holds one file object while there is one row per file.
FILE_FIELD = "_file"


def _file_match_stages(filters: list[Filter]) -> Pipeline:
    """With one row per file: keep the files that themselves match the file filters."""
    conditions = [
        tag(
            _has_value(_file_values(f"${FILE_FIELD}", section_path(field)), accepted),
            f"Filter: {_label(block, field)} {'has one of the listed values' if accepted else 'has a value'}",
            f"filter_{i}_file",
        )
        for i, (block, field, _child, accepted) in enumerate(filters, 1)
        if block == FILES
    ]
    if not conditions:
        return []
    return [tag({"$match": {"$expr": {"$and": conditions}}}, "Keep the files that match the file filters")]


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
        tag({"$sort": {"_id": 1}}, "Sort by _id so the order is stable"),
        tag(
            {"$project": {FILE_FIELD: _DATASET_FILES, **(dataset_fields or {})}},
            "Per dataset: its files, plus the dataset's own columns (computed once, not per file)",
        ),
        tag({"$unwind": f"${FILE_FIELD}"}, "One document per file"),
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


@helper("joinValues", "Join the values into one text, skipping nulls; null when nothing is left")
def _join_values(values: Any, separator: str) -> dict[str, Any]:
    present = tag(
        {"$filter": {"input": values, "as": "x", "cond": {"$ne": ["$$x", None]}}},
        "Skip null values",
    )
    as_text = tag(
        {"$map": {"input": present, "as": "x", "in": {"$toString": "$$x"}}},
        "Numbers and booleans as text",
    )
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


def _cell(
    block: str, field: str, child: str | None, separator: str, name: str | None = None
) -> dict[str, Any]:
    """One table cell: all values of the column joined into a string."""
    if is_section(block):
        section, path = SECTIONS[block], section_path(field)
        if section.many:
            # Join per object (file) first: joining the already joined parts gives the
            # same text and avoids one huge array for datasets with thousands of files.
            per_object = tag(
                {
                    "$map": {
                        "input": section.root,
                        "as": "file",
                        "in": _join_values(_file_values("$$file", path), separator),
                    }
                },
                "The values of each file, joined into one text per file",
            )
            joined = _join_values(per_object, separator)
        else:
            joined = _join_values(_section_values(section, path), separator)
    else:
        joined = _join_values(_column_values(block, field, child), separator)
    note = f"Column {_label(block, field, child)}: the values joined with {separator!r}, empty when there are none"
    return tag({"$ifNull": [joined, ""]}, note, name)


def _file_cell(path: list[str], separator: str, note: str | None = None) -> dict[str, Any]:
    """With one row per file: the file's own values at ``path``, joined into a string."""
    values = _file_values(f"${FILE_FIELD}", path)
    return tag({"$ifNull": [_join_values(values, separator), ""]}, note)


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
    id_expr = tag(
        {"$ifNull": ["$datasetVersion.datasetPersistentId", "$persistentUrl"]},
        "The dataset's persistent id",
    )
    if rows == "file":
        # Dataset-level cells are computed once per dataset, before the unwind.
        dataset_fields: dict[str, Any] = {"id": id_expr}
        project: dict[str, Any] = {"_id": 0, "id": "$id"}
        for (block, field, child), name in zip(columns, names, strict=True):
            if block == FILES:
                note = f"Column {_label(block, field)}: this file's values joined with {separator!r}"
                project[name] = _file_cell(section_path(field), separator, note)
            else:
                dataset_fields[name] = _cell(block, field, child, separator, f"col_{name}")
                project[name] = f"${name}"
        stages = _one_row_per_file(filters or [], dataset_fields)
        shape = "One row per file: the dataset id and one text cell per column"
    else:
        project = {"_id": 0, "id": id_expr}
        for (block, field, child), name in zip(columns, names, strict=True):
            project[name] = _cell(block, field, child, separator, f"col_{name}")
        # Filter, sort and page before projecting so only the returned page is computed.
        stages = [
            *_filter_stages(filters or []),
            tag({"$sort": {"_id": 1}}, "Sort by _id so paging is stable"),
        ]
        shape = "One row per dataset: the dataset id and one text cell per column"
    if offset:
        stages.append(tag({"$skip": offset}, "Skip the rows of the earlier pages"))
    if limit is not None:
        stages.append(tag({"$limit": limit}, "Only the rows of this page"))
    return [*stages, tag({"$project": project}, shape)]


def facet_all(
    block: str, field: str, child: str | None = None, *, by_dataset: bool = True
) -> Pipeline:
    """Every value with its count, highest first (for export)."""
    return [*_value_stages(block, field, child), *_count_stages(by_dataset)]
