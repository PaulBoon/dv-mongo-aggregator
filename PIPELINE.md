# Understanding the MongoDB Aggregation Pipeline

This document explains why the aggregation pipeline in this project is deeply nested, why that's unavoidable, and how to understand and maintain it.

## Table of Contents

1. [Quick Summary](#quick-summary)
2. [Why the Pipeline Gets So Complex](#why-the-pipeline-gets-so-complex)
3. [How the Nesting Happens](#how-the-nesting-happens)
4. [Navigating the Code](#navigating-the-code)
5. [Readable view of the pipeline](#readable-view-of-the-pipeline)

---

## Quick Summary

The exported aggregation pipeline JSON is deeply nested and hard to read because:

- **The data structure is hierarchical**: Dataverse datasets have optional metadata blocks, nested objects, and multi-valued arrays.
- **Safety is expensive**: Each level of path traversal requires a type check (`$cond` to verify it's an object).
- **Array operations compose**: Filtering, mapping, and flattening arrays add layers of `$filter`, `$map`, and `$reduce`.
- **This complexity is unavoidable**, not a design flaw—it's the cost of correctness.

**MongoDB aggregation is the right choice** because it natively expresses this complexity. Converting to SQL would actually make it harder to read and maintain.

---

## Why the Pipeline Gets So Complex

### The Data Structure

Your data lives in [Dataverse JSON](https://guides.dataverse.org/en/latest/api/native-api.html#dataverse-json-schema) format:

```json
{
  "_id": "...",
  "persistentUrl": "...",
  "datasetVersion": {
    "releaseTime": "2024-01-01",
    "license": {
      "name": "CC0 1.0",
      "uri": "..."
    },
    "metadataBlocks": {
      "citation": {
        "fields": [
          {
            "typeName": "author",
            "typeClass": "compound",
            "multiple": true,
            "value": [
              {
                "authorName": {"value": "Alice"},
                "authorAffiliation": {"value": "DANS"}
              }
            ]
          }
        ]
      },
      "geospatial": {
        "fields": [ ... ]
      }
    },
    "files": [
      {
        "label": "data.csv",
        "dataFile": {
          "contentType": "text/csv",
          "checksum": {
            "type": "MD5",
            "value": "..."
          }
        }
      }
    ]
  }
}
```

This structure has:
- **Multiple levels of nesting**: up to 5–6 levels deep (e.g., `dataFile.checksum.type`)
- **Optional blocks**: not every dataset has `geospatial` or `journal` metadata
- **Variable structure**: `metadataBlocks` keys change per dataset
- **Mixed single/array values**: `license` is one object, `author` is an array of objects
- **Dynamically named fields**: block names and field names come from user input

### The Three Sources of Nesting

#### 1. Dynamic Path Navigation (`_navigate`)

Located in [pipelines.py](src/dvagg/pipelines.py) lines ~180:

```python
def _navigate(root: Any, path: list[str]) -> Any:
    """Follow `path` through nested objects; anything that is not an object gives null."""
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
```

**For each key in the path**, you add:
- A `$let` binding (introduce variable `o`)
- A `$cond` check (is `o` an object type? If not, return null)
- A `$getField` lookup (get the key from `o`)

**Example: Path `dataFile.checksum.type`**

```
                    ┌─ Level 1: Navigate to dataFile
                    │
                    ├─ Check: is it an object?
                    │   └─ Yes: get "dataFile"
                    │   └─ No: return null
                    │
                    ├─ Level 2: Navigate to checksum
                    │
                    ├─ Check: is it an object?
                    │   └─ Yes: get "checksum"
                    │   └─ No: return null
                    │
                    └─ Level 3: Navigate to type
                       
                       Check: is it an object?
                           └─ Yes: get "type"
                           └─ No: return null
```

The resulting JSON for `_navigate("$f", ["dataFile", "checksum", "type"])` looks like:

```json
{
  "$let": {
    "vars": {"o": "$f"},
    "in": {
      "$cond": [
        {"$eq": [{"$type": "$$o"}, "object"]},
        {"$getField": {"field": {"$literal": "dataFile"}, "input": "$$o"}},
        null
      ]
    },
    "in": {
      "$let": {
        "vars": {"o": {"$cond": [...]}},
        "in": {
          "$cond": [
            {"$eq": [{"$type": "$$o"}, "object"]},
            {"$getField": {"field": {"$literal": "checksum"}, "input": "$$o"}},
            null
          ]
        }
      }
    }
  }
}
```

**Why these checks?** Because Dataverse data is sparse:
- Not all files have a `checksum`
- Not all checksums have a `type`
- If the intermediate step returns null, the whole expression should return null, not error

#### 2. Array Filtering and Multi-Value Handling (`_column_values`)

Located in [pipelines.py](src/dvagg/pipelines.py) lines ~283:

For a simple field like `citation › language`, the pipeline must:

1. **Find the field** in the metadata block:
   ```python
   match = {
       "$first": {
           "$filter": {
               "input": {"$ifNull": [_block_fields(block), []]},
               "as": "f",
               "cond": {"$eq": ["$$f.typeName", {"$literal": field}]},
           }
       }
   }
   ```
   - Wraps the block fields array (or empty list if missing)
   - Filters to find the one field with `typeName === "language"`
   - Takes the first hit

2. **Normalize the value** to an array:
   ```python
   values = _array_or_empty(_value_of(match))
   ```
   - If `match.value` is already an array → use it
   - If `match.value` is a single value → wrap in array `[value]`
   - If `match` is missing/null → empty array `[]`

3. **If this is a compound field** with a child (e.g., `author › authorName`):
   ```python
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
   ```
   - Filter to objects only (skip string values)
   - Map: extract the child from each object (e.g., `authorName`)
   - Reduce: flatten all results into a single array

**Why all these steps?**

```
Citation block (simplified):
{
  "fields": [
    {
      "typeName": "language",
      "value": "English"              ← Single value → wrap in array
    },
    {
      "typeName": "author",
      "value": [                      ← Array of objects
        {
          "authorName": {
            "value": "Alice"          ← Nested value
          }
        },
        {
          "authorName": {
            "value": "Bob"
          }
        }
      ]
    }
  ]
}
```

The pipeline handles all these cases automatically:
- Single values → array wrapper
- Arrays → pass through
- Objects → extract child from each
- Nested values → recurse with `_navigate`

#### 3. Filtering on User-Supplied Values (`_has_value`)

Located in [pipelines.py](src/dvagg/pipelines.py) lines ~315:

```python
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
```

Each filter value adds:
- `$filter`: skip nulls and empty strings
- `$map`: convert all values to strings (so `true` matches `"true"`)
- `$setIntersection`: check if any value is in the accepted list
- `$gt`: return boolean (true if intersection is non-empty)

For 3 filters with 5 values each, you nest these 15 times in a single `$match` expression.

---

## How the Nesting Happens

### A Concrete Example: One Column + One Filter

User selects:
- **Column**: `citation › author › authorName`
- **Filter**: `@dataset › publisher` = `"Harvard"` (or any value)

The `table()` function (lines ~325) generates stages:

```python
stages = [*_filter_stages(filters or []), {"$sort": {"_id": 1}}]
# ... add $skip/$limit
return [*stages, {"$project": project}]
```

#### Stage 1: Filter datasets

```python
_filter_stages(filters)
# Returns:
[{"$match": {"$expr": {"$and": [
    _filter_condition(("@dataset", "publisher", None, ("Harvard",)))
]}}}]
```

Expands to:

```json
{
  "$match": {
    "$expr": {
      "$and": [
        {
          "$gt": [
            {
              "$size": {
                "$setIntersection": [
                  {
                    "$map": {
                      "input": {
                        "$filter": {
                          "input": ["$publisher"],  // from _section_values
                          "as": "x",
                          "cond": {
                            "$and": [
                              {"$ne": ["$$x", null]},
                              {"$ne": ["$$x", ""]}
                            ]
                          }
                        }
                      },
                      "as": "x",
                      "in": {"$toString": "$$x"}
                    }
                  },
                  {"$literal": ["Harvard"]}
                ]
              }
            },
            0
          ]
        }
      ]
    }
  }
}
```

#### Stage 2: Sort and skip/limit

```json
{"$sort": {"_id": 1}},
{"$skip": 0},
{"$limit": 10}
```

#### Stage 3: Project the column

```python
project = {
    "_id": 0,
    "id": {"$ifNull": ["$datasetVersion.datasetPersistentId", "$persistentUrl"]}
}
# For each column:
project["author_authorName"] = _cell("citation", "author", "authorName", "; ")
```

Expands to:

```json
{
  "$project": {
    "_id": 0,
    "id": {"$ifNull": ["$datasetVersion.datasetPersistentId", "$persistentUrl"]},
    "author_authorName": {
      "$ifNull": [
        {
          "$reduce": {
            "input": {
              "$map": {
                "input": {
                  "$filter": {
                    "input": [
                      {
                        "$first": {
                          "$filter": {
                            "input": {
                              "$ifNull": [
                                {
                                  "$getField": {
                                    "field": {"$literal": "citation"},
                                    "input": "$datasetVersion.metadataBlocks"
                                  }
                                },
                                {}
                              ]
                            },
                            "as": "f",
                            "cond": {"$eq": ["$$f.typeName", {"$literal": "author"}]}
                          }
                        }
                      }
                    ],
                    "as": "o",
                    "cond": {"$eq": [{"$type": "$$o"}, "object"]}
                  }
                },
                "as": "o",
                "in": {
                  "$let": {
                    "vars": {
                      "v": {
                        "$ifNull": [
                          {
                            "$getField": {
                              "field": {"$literal": "authorName"},
                              "input": "$$o"
                            }
                          },
                          []
                        ]
                      }
                    },
                    "in": {
                      "$cond": [
                        {"$isArray": "$$v"},
                        "$$v",
                        ["$$v"]
                      ]
                    }
                  }
                }
              }
            },
            "initialValue": [],
            "in": {"$concatArrays": ["$$value", "$$this"]}
          }
        },
        ""
      ]
    }
  }
}
```

**That's just ONE column.** For 5 columns with filters and file unwinding, it's 10–20x deeper.

---


## Navigating the Code

### Key Functions in [pipelines.py](src/dvagg/pipelines.py)

| Function | Lines | Purpose | Nesting Depth |
|----------|-------|---------|--------------|
| `_navigate` | ~180 | Follow dotted path through objects with safety checks | Per path level (3–6) |
| `_block_fields` | ~44 | Get the fields array from a named metadata block | 2–3 |
| `_field_stages` | ~54 | Unwind and filter to one field | 3 |
| `_compound_stages` | ~63 | Extract compound field objects, one per document | 4 |
| `blocks` | ~74 | List all metadata blocks with counts | 5 |
| `fields` | ~89 | List fields in a block with metadata | 6 |
| `children` | ~108 | List child fields of a compound, counted per dataset | 7 |
| `section_meta` | ~207 | Get BSON type of an attribute in a section | 5–7 |
| `field_meta` | ~224 | Get typeClass/multiple of a field or compound child | 6–7 |
| `_column_values` | ~283 | Expression for all values of a column as array | 5–8 |
| `_has_value` | ~315 | Boolean: array holds a value or one of accepted values | 4–6 |
| `facet` | ~345 | Top values page plus totals (distinct, datasets, by_dataset) | 7–10 |
| `table` | ~360 | Rows with columns (dataset or file mode) | 10–15 |

### Reading a Pipeline

When you export a pipeline from the UI, it shows the full JSON. To understand it:

1. **Find the top-level `$match` stage** (filters)
   - Each `_filter_condition` appears as a nested `$expr` with `$and`
   
2. **Find the `$project` stage** (columns)
   - Each column is a key; look at its value
   - If it starts with `$reduce`, it's a flattened compound field
   - If it starts with `$ifNull`, it's handling missing values
   
3. **Look for `$unwind` stages** (after `$project`)
   - If you see `$unwind: "$_file"`, it's switching to per-file mode
   
4. **Look for `$group` stages** (counts, aggregation)
   - Used in facet queries; last `$group` performs the actual counting

### Example: Facet Pipeline Walkthrough

```python
def facet(block: str, field: str, child: str | None = None, *, offset: int = 0, limit: int = 10, by_dataset: bool = True) -> Pipeline:
    counted = _count_stages(by_dataset)
    return [
        *_value_stages(block, field, child),    # Stage 1–N: unwind values
        {
            "$facet": {
                "values": [*counted, {"$skip": offset}, {"$limit": limit}],
                "datasets": [{"$group": {"_id": "$_id"}}, {"$count": "n"}],
                "distinct": [*counted, {"$count": "n"}],
            }
        },
    ]
```

**What it does:**

1. `_value_stages()`: Creates one document per value occurrence
   - Finds the field or compound child
   - Unwraps arrays
   - Filters out nulls
   
2. `$facet`: Splits into three parallel pipelines:
   - **values**: Count occurrences, top 10
   - **datasets**: Count distinct datasets having a value
   - **distinct**: Count distinct values

3. Result structure:
   ```json
   {
     "values": [
       {"_id": "English", "count": 931},
       {"_id": "Dutch", "count": 556},
       ...
     ],
     "datasets": [{"n": 8542}],
     "distinct": [{"n": 42}]
   }
   ```

---

## Readable view of the pipeline

The JSON pipeline is correct and efficient, but hard to read. **Show pipeline** therefore has two views (the selector in the header of the pipeline box):

| View | For | What it is |
|---|---|---|
| **Readable (mongosh)**, the default | reading, mongosh | A commented script: one stage per block, numbered, with a comment per stage; repeated logic moved into small helper functions; filters and columns as named constants |
| **JSON (Compass)** | the Aggregations tab in Compass (Text mode) | The plain pipeline, exactly what the app runs |

Both views describe the same pipeline: the readable script evaluates to exactly the same stages as the JSON (a test checks this by running the script in Node). Its size is about a quarter of the pretty-printed JSON. The API returns both: `pipeline` (JSON) and `script` (text) in the response of `/api/facet/pipeline` and `/api/table/pipeline`.

### What the script looks like

```js
// Join the values into one text, skipping nulls; null when nothing is left
const joinValues = (values, separator) => ({ $reduce: { ... } });
...
// ----- Filters and columns -----

// Filter: citation › language has one of 2 listed value(s)
const filter_1 = hasOneOf(fieldValues("citation", "language"), ["English", "Dutch"]);

// Column citation › author › authorName: the values joined with '; ', empty when there are none
const col_author_authorName = {
  $ifNull: [joinValues(childValues("citation", "author", "authorName"), "; "), ""],
};

// ----- The pipeline -----

db.getSiblingDB("json_inspect").getCollection("docs").aggregate([
  // 1. Keep the datasets that match every filter
  { $match: { $expr: { $and: [filter_1] } } },
  // 2. Sort by _id so paging is stable
  { $sort: { _id: 1 } },
  // 3. One row per dataset: the dataset id and one text cell per column
  {
    $project: {
      _id: 0,
      // The dataset's persistent id
      id: { $ifNull: ["$datasetVersion.datasetPersistentId", "$persistentUrl"] },
      author_authorName: col_author_authorName,
    },
  },
]);
```

It is built in three layers:

1. **Stages with comments.** Every stage is a block of its own with a numbered comment, so the pipeline reads as a list of steps (filter, sort, page, project) instead of one big expression.
2. **Named parts.** Every filter (`filter_1`, …) and every column (`col_<name>`) is a `const` with a comment, so the stages stay short and refer to them by name.
3. **Helper functions.** The nesting described above comes from a few building blocks that are repeated for every column and filter. They are written as JavaScript functions, defined once with a comment, and used as calls:

   | Helper | Does |
   |---|---|
   | `step(parent, key)` | one level of path navigation, `null` when the parent is not an object (the `$let`/`$cond`/`$getField` block) |
   | `asArray(expr)` | single value → `[value]`, array → itself, missing → `[]` |
   | `blockFields(block)` | the fields array of a metadata block |
   | `fieldValues(block, field)` | all values of a metadata field, as an array |
   | `childValues(block, field, child)` | the values of a child of a compound field, over all its objects |
   | `hasAny(values)` / `hasOneOf(values, accepted)` | the filter conditions |
   | `joinValues(values, separator)` | the values joined into one text, skipping nulls |

   A path such as `dataFile.checksum.type` becomes `step(step(step(file, "dataFile"), "checksum"), "type")` instead of three nested `$let` blocks.

### How it is generated

The helpers are not written a second time in JavaScript. The Python builders in [pipelines.py](src/dvagg/pipelines.py) that produce the repeated parts are marked with the `@helper(...)` decorator from [script.py](src/dvagg/script.py). The decorator makes no difference to the pipeline that is executed (the result is a normal `dict`); the renderer uses it to write a call, and generates the body of the helper function by running the same builder once with parameter placeholders. Stages, filters and columns are marked with `tag(expr, note, name)`: the note becomes a comment and the name a `const`. So the script cannot drift away from the pipeline that is actually run.

Names and values that come from the user only appear in comments after being flattened to one line, and in string literals; a field name cannot end a comment or add code.

To run a script, paste it into `mongosh`, or save it and run `mongosh --file script.js <connection>`. It does not work in Compass, which does not accept the helper functions: use the JSON view for that.

### Ideas that are not implemented

- Show a short summary (filters, columns, number of rows) above the script.
- Show the intermediate result (the first documents) after each stage.

---

## Summary

The MongoDB aggregation pipeline is deeply nested because:

1. **Safety**: Each path level requires a type check
2. **Flexibility**: Dataverse data is hierarchical and sparse
3. **Composability**: Array operations (`$filter`, `$map`, `$reduce`) nest naturally
4. **Correctness**: Handling nulls, missing fields, and type mismatches costs nesting depth

**This is not a problem to fix**, but a characteristic to understand. The nesting is:
- ✅ Correct
- ✅ Efficient (MongoDB optimizes it)
- ✅ Reusable (functions compose well)
- ❌ Not easy to read as exported JSON, which is why the readable view exists
