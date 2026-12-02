# dv-mongo-aggregator

A local web UI for exploring the Dataverse dataset metadata stored in MongoDB.

**Status:** both phases are implemented (explore and aggregate).
See [DESIGN.md](DESIGN.md) for the architecture.

## Features

**Theme**

- The header has a **Dark mode / Light mode** button that switches between a light and a dark theme.
- Without a choice the theme follows the system setting (`prefers-color-scheme`), including when the system setting changes. Once you press the button your choice is remembered in the browser (`localStorage`) and used on the next visit. The theme is applied before the page is first painted, so a dark theme does not flash light.
- All colours are CSS variables at the top of [style.css](src/dvagg/static/style.css), one block per theme.

**Connection status**

- The page header shows the MongoDB connection (URI with any credentials masked, plus the database) with a green dot, just before the total number of datasets.
- If MongoDB cannot be reached, the header turns red and shows the error instead. The status is re-checked every 15 seconds, and the tree loads automatically once the connection is back.

**Collections**

- The **collections selector** in the header lists every collection of the database with its number of documents. Tick one or more and press **Apply**; the choice is remembered in the browser (`localStorage`). Without a choice the configured collection (`DVAGG_COLL_NAME`) is used. A collection whose first document has no Dataverse metadata blocks is shown greyed out and cannot be selected.
- Several collections are **combined into one set of datasets** for Explore and Aggregate: the tree, the facet counts, the number of datasets and the table all cover the union. Chosen columns and filters are kept when you switch, so the same table can be compared across collections.
- With more than one collection every dataset has an extra attribute `_collection` (under `dataset`) holding the name of its collection. Use it like any other attribute: facet on it for the number of datasets per collection, filter on it, or add it as a column to see where each row comes from.
- A dataset that occurs in two collections counts as two datasets: the collections are not deduplicated. The collections of the test database are disjoint (no shared persistent IDs). Documents with the same `_id` in different collections are kept apart.
- How the union is made is described under [Several collections](#several-collections).

**Explore**

- **Tree:** the tree has four sections, separated by dividers, each with a collapsible title. Only **metadataBlocks** is open at start; click a title to open the others:
  1. **dataset:** the top-level attributes of each document (`id`, `identifier`, `persistentUrl`, `publisher`, `locks`, …).
  2. **datasetVersion:** the attributes of `datasetVersion` (`versionState`, `releaseTime`, `termsOfUse`, the nested `license` with `name`, `uri`, …).
  3. **metadataBlocks:** the metadata blocks with dataset counts. Fields load on demand when you expand a block, and compound fields such as `author` expand into their children.
  4. **files:** the attributes of the file objects in `datasetVersion.files` (`label`, `restricted`, `categories`, and the nested `dataFile` with `contentType`, `filesize`, `checksum › type`, …).

  In sections 1, 2 and 4, nested objects expand like compound fields and each attribute shows its type (string, number, boolean, array). The count is the number of datasets that have the attribute (for files: with at least one file that has it). Facets, columns, filters and the pipeline view work for these attributes just like for metadata fields (see [Dataset, version and file attributes](#dataset-version-and-file-attributes)).
- **Facets:** selecting a field shows its distinct values and counts, top 10 first, with "Show 10 more" and "Show all". The header shows the number of distinct values and how many datasets have or lack the field.
- **Counting:** a dropdown switches between counting datasets (default, like search facets) and counting every occurrence. Single and array values, and single-object and array compounds, are handled alike.
- **Export CSV:** downloads the full facet for a field (`value,count`), highest count first.
- **Show pipeline:** shows the MongoDB aggregation pipeline behind the full facet (readable mongosh script or JSON), with a **Copy** button (see [Viewing and reusing the pipeline](#viewing-and-reusing-the-pipeline)).

**Aggregate**

- Switch to the **Aggregate** tab and tick fields in the tree (or click their rows) to add columns. Columns can be reordered (◂ ▸) and removed (✕).
- The tab has two parts, separated by a divider: the **configuration** (selected columns and filters) on top and the **results** below it.
- The heading "One row per dataset / file" has a selector for what one row is (see [Rows: per dataset or per file](#rows-per-dataset-or-per-file)). The default is **one row per dataset**: the persistent ID plus one column per selected field. The first 10 rows are shown, with "Show 10 more" for further pages.
- Multi-valued fields (arrays, or a child of a repeated compound such as `author › authorName`) are flattened into a single cell, joined with `; `.
- **Links:** a value that starts with `http://` or `https://` (and has no spaces) is shown as a link that opens in a new tab, in the facet values and in the table cells; in a joined cell each URL is its own link. Other values, including other schemes such as `javascript:` or `ftp:`, stay plain text. The CSV exports are not affected.
- **Filters:** the "filter" button next to a field in the tree restricts the table to datasets that have a value for that field. Leave the values box empty for "has any value", or enter accepted values (one per line) to require at least one of them. Several filters must all match, and a filtered field does not need to be a column. The status line shows how many datasets match.
- **Show pipeline** (above the table) shows the pipeline for the current columns and filters and updates as you change them. Use **Copy** to take it away.
- **Export CSV** (below the table, enabled once a column is selected) downloads all rows. Cells that look like formulas (starting with `=`, `+`, `-` or `@`) are prefixed with `'` so spreadsheets don't evaluate them; plain numbers such as `-5` are left as they are.

Verified against the real database (9,578 datasets): block and `language` counts match the Compass examples below (English 931, Dutch 556, German 14), with responses under 0.2 s.

## Running

```bash
uv sync
uv run uvicorn dvagg.api:app --reload            # http://127.0.0.1:8000
uv run pytest                              # needs MongoDB on localhost:27017
```

### Docker

Build and run the application with Docker Compose:

```bash
docker compose up --build
```

The UI is available at <http://127.0.0.1:8000>. By default, the container joins
the external Docker network `json-metadata_default` and connects to its
`mongodb` service on port `27017`. If MongoDB uses another network or service
name, override the URI and network:

```bash
DVAGG_MONGO_NETWORK=other-compose_default \
DVAGG_MONGO_URI=mongodb://database:27017 \
DVAGG_PORT=18000 \
docker compose up
```

The MongoDB network must already exist. Create both projects on the same
network when MongoDB is managed by another Compose project.

To use YAML configuration in a container, mount the file read-only and point
the application at it:

```bash
docker run --rm -p 8000:8000 \
  -v "$PWD/config.yaml:/app/config.yaml:ro" \
  dv-mongo-aggregator-dvagg
```

The application image runs as an unprivileged user. `DVAGG_*` environment
variables still take precedence over values in the mounted file.

Settings can be provided in a `config.yaml` file in the working directory:

```yaml
mongo_uri: mongodb://localhost:27017
db_name: json_inspect
coll_name: docs
max_time_ms: 60000
```

Set `DVAGG_CONFIG_FILE` to use a different path. Environment variables override
values from the YAML file, which in turn override the defaults:

| YAML key | Environment variable | Default |
|---|---|---|
| `mongo_uri` | `DVAGG_MONGO_URI` | `mongodb://localhost:27017` |
| `db_name` | `DVAGG_DB_NAME` | `json_inspect` |
| `coll_name` | `DVAGG_COLL_NAME` | `docs` |
| `max_time_ms` | `DVAGG_MAX_TIME_MS` | `60000` |

## Behaviour and limitations

- Block and field names from the browser are never used as operators or paths in the MongoDB query, so a name like `$citation` just returns a 404.
- Selecting a compound field or an object attribute itself returns an error asking for one of its children.
- Tests create a temporary `dvagg_test` database on the local MongoDB and drop it afterwards; they skip if MongoDB is not running.
- Flattening is per column, so columns from the same compound (for example `authorName` and `authorAffiliation`) are not row-aligned: an author without an affiliation leaves a gap in the joined list. File columns are aligned in practice only when every file has the attribute (for example `label` and `dataFile.contentType`).
- Attribute names that contain a `.` cannot be addressed in the files section, because the path is dotted.
- Both CSV exports neutralise spreadsheet formulas. Text that merely starts with `-` or `+` but is not a plain number (for example a file name like `-1.git`) also gets the `'` prefix.

## Dataset, version and file attributes

The top-level attributes, the `datasetVersion` attributes and the per-file attributes use the same facet, column, filter and pipeline endpoints as the metadata fields, with these conventions:

- The `block` is a reserved name that cannot clash with a real metadata block: `@dataset` (top-level attributes of the document), `@datasetVersion` (attributes of `datasetVersion`) or `@files` (attributes of every object in `datasetVersion.files`). The `field` is a dotted path of keys, for example `publisher`, `license.name` or `dataFile.checksum.type`. `child` is not used. In the UI these show as `dataset › publisher`, `datasetVersion › license › name` and `files › dataFile › checksum › type`.
- Not listed in the tree: `_id`, and `datasetVersion` itself under `@dataset`; `metadataBlocks` and `files` under `@datasetVersion` (they have their own sections).
- Counting: "count datasets" counts datasets having the value; "count occurrences" counts every value, which for files means per file (and every element of an array such as `categories` or `locks`).
- Columns: values of a dataset are joined into one cell. For files, all files are joined in file order, including duplicates, so `label` and `dataFile.contentType` line up file by file.
- Column headers: `field`, or `section.field` when two columns would otherwise get the same header. `id` is always qualified (for example `dataset.id`), because the first CSV column is the dataset id.
- Filters: a dataset matches when it has a value (or one of the listed values). For files, at least one file must match. Each filter is checked on its own, so different files may satisfy different filters; they do not have to be the same file.

## Rows: per dataset or per file

The aggregate table has one row per dataset by default. With the selector in the heading set to **file**, it has one row per file in `datasetVersion.files`:

| | One row per dataset | One row per file |
|---|---|---|
| Rows | one per dataset | one per file; datasets without files have no rows |
| File attributes (`files › …`) | the values of all files, joined with `; ` | the values of that file (an array such as `categories` is joined with `; `) |
| Other columns (metadata, `dataset`, `datasetVersion`) | the dataset's values, joined with `; ` | the same dataset values, repeated on every file row |
| Filter on a file attribute | the dataset needs at least one file that matches | only the files that match are listed |
| Filter on a dataset-level field | the dataset must match | the dataset must match |
| Status line | "… of N datasets" | "… of N files" |

The first column is always the persistent ID of the dataset, so the rows of one dataset can be grouped again. In file mode the second column is always `dataFile.id`, the id of the file, so every row identifies its file. You do not have to select it; if you select it anyway it stays where you put it and is not repeated. If no other file attribute is selected in file mode, the UI points out that the dataset values just repeat for every file. In file mode two filters on file attributes must hold for the *same* file, unlike in dataset mode where different files may satisfy different filters.

Dataset-level cells are computed once per dataset (before the files are unwound), so a full export of all 277,377 files of the test database takes a few seconds.

## How the aggregate table is built

1. **Select:** every column is a field path `block › field` or `block › field › child` (for example `citation › author › authorName`). The browser sends these as `{block, field, child?}`. Filters use the same path plus a `values` list.
2. **Validate:** each path (column or filter) is looked up in the data first. Unknown fields return 404, compound fields without a child return 400, and duplicates, empty filter values or too many columns (20), filters (10) or filter values (100) return 422. Names and filter values are only ever used as literal strings in the query, never as operators.
3. **Filter:** a dataset has a value for a field when the field's values contain something other than null or an empty string. With listed values, the dataset's values (compared as text, case-sensitive, exact) must contain at least one of them. All filters are combined with AND.
4. **Query:** matching datasets are sorted by `_id` (so paging is stable), the requested page is cut out, and only then are the columns computed. For each dataset a column becomes a list of values: a single value is wrapped in a list, a missing field gives an empty list, and a child of a compound collects that child from every compound object. With one row per file, the datasets are filtered and sorted first, the dataset-level cells are computed, the `files` array is unwound into one document per file, the file filters are applied, and the page is cut out.
5. **Flatten:** inside the same pipeline, the values of each column are joined with `; ` (the `ARRAY_SEPARATOR` constant in [pipelines.py](src/dvagg/pipelines.py)) into one text cell. Null values are skipped, numbers and booleans become text (`true`/`false`), and a missing field gives an empty cell. The output fields are named after the column headers (non-word characters become `_`, so `author.authorName` becomes `author_authorName`).
6. **Identify:** the first column is the dataset's persistent ID (`datasetVersion.datasetPersistentId`, falling back to `persistentUrl`).
7. **Export:** the same query, including the filters, runs without paging and is streamed as CSV. Cells that look like formulas (starting with `=`, `+`, `-` or `@`, but not plain numbers) get a `'` prefix.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/status` | MongoDB connection: `{uri, database, collection, connected, error?}` (`collection` is the configured default) |
| GET | `/api/collections` | the collections of the database: `{database, default, collections: [{name, count, dataverse}]}` |
| GET | `/api/blocks` | blocks with dataset counts |
| GET | `/api/fields?block=…[&parent=…]` | fields of a block, or children of a compound; with `block=@dataset`, `@datasetVersion` or `@files`, the attributes of those objects (`parent` is a dotted path such as `license` or `dataFile.checksum`) |
| GET | `/api/facet?block=…&field=…[&child=…&limit=&offset=&mode=]` | values and counts plus totals |
| GET | `/api/facet/export?block=…&field=…[&child=…&mode=]` | full facet as CSV |
| GET | `/api/facet/pipeline?block=…&field=…[&child=…&mode=]` | the pipeline behind the full facet: `{database, collection, pipeline, script}` (`script` is the readable mongosh version) |
| POST | `/api/table` | preview rows: `{columns, filters, rows, limit, offset}` (`rows` is `dataset` or `file`); returns `rowUnit`, `matchingRows`, `totalRows` and `totalDatasets` |
| POST | `/api/table/export` | all rows as CSV: `{columns, filters, rows}` |
| POST | `/api/table/pipeline` | the pipeline behind the CSV export (no paging): `{columns, filters, rows}`; same response as the facet pipeline |

All endpoints except `/api/status` and `/api/collections` take the collections to work on as a repeated query parameter, for example `/api/blocks?collection=life&collection=ssh` (also for the POST endpoints, next to the JSON body). Without it the configured collection is used; a name that is not a collection of the database (or starts with `system.`) returns 404. The pipeline responses also list the `collections` they cover.

## Several collections

With one collection nothing changes: the pipelines are exactly as described above. With several, the pipeline runs on the first collection and the others are added in front of the usual stages (see `source_stages` in [pipelines.py](src/dvagg/pipelines.py)):

1. `$set` on the first collection and `$unionWith` for every other one, each with the same `$set`, which
   - adds `_collection`, the name of the collection, and
   - turns `_id` into `{c: <collection>, i: <original _id>}`.
2. The normal stages follow unchanged.

Because the `_id` is unique across collections, counting "once per dataset", the stable sort on `_id` for paging, and the per-file rows keep working without any change in the other stages. A union scans every document of every collection, as the single-collection pipelines already do; for the four collections of the test database (19,723 datasets) a facet takes about 0.25 s. The **Show pipeline** views include these stages, so a copied pipeline gives the same result in Compass or `mongosh` (it runs on the first collection).

## Viewing and reusing the pipeline

Both the facet view (Explore) and the Aggregate tab have a **Show pipeline** button. It shows the MongoDB aggregation pipeline in one of two views, chosen with the selector in the header of the box, and **Copy** puts the shown view on the clipboard:

- **Readable (mongosh)**, the default: a commented script with one numbered stage per block, the repeated logic moved into small helper functions and the filters and columns as named constants. It is about a quarter of the size of the JSON. Paste it into `mongosh`. See [PIPELINE.md](PIPELINE.md) for how it is built and why the pipeline is nested.
- **JSON (Compass)**: the plain pipeline. In MongoDB Compass, open the collection shown above the pipeline (by default `json_inspect.docs`; with several collections, the first one), go to the **Aggregations** tab, switch to **Text** mode, and paste it. It also works in `mongosh` with `db.docs.aggregate(<pipeline>)`.

Both views are the same pipeline (the readable script evaluates to exactly the JSON), and it is the one the app runs, not an approximation:

- **Facet:** the full list of values with their counts (`_id` is the value), highest count first. It is what Export CSV uses, so it has no 10-value limit.
- **Aggregate table:** all matching datasets, with the filters, the joined cells and the persistent ID as `id`. It has no paging, so add a `$limit` stage when you only want a few rows. Its output matches the CSV export row by row; the only difference is that the export prefixes formula-like cells with `'`.

## Code layout

Code is in [src/dvagg/](src/dvagg):

- [pipelines.py](src/dvagg/pipelines.py): MongoDB aggregation pipeline builders, including the stages that combine collections
- [db.py](src/dvagg/db.py): the MongoDB connection and `Source`, the one or more collections a request works on
- [script.py](src/dvagg/script.py): renders a pipeline as the readable, commented mongosh script
- [api.py](src/dvagg/api.py): the routes and request validation
- [csvutil.py](src/dvagg/csvutil.py): CSV streaming and formula protection
- [static/](src/dvagg/static): the browser UI (plain HTML, CSS and JavaScript)
- [tests/](tests): API tests against a temporary MongoDB database


---

## Initial AI request information

The goal of this project is to proved an UI that shows the relevant metadata of the Dataverse Dataset doc in a mongodb. 
The should be two sections or phases. 

1. Exploring
First we should be able to explore the attributes and their values.
It should show the number of distinct occurrences of its metadata values, lake facets do in search interfaces. 
Since the metadata is strictured ina hierarchy, we should be able to explore that structure and get details of each attribute on demand. If there are many distinct values for an attribute we should be able to show the top ten, possible allowing to get more on demand. 
 Make it possible to export the facets information of a specific attribute; its frequencies and values ordered with the highest count on top. 

2. Aggregation
We should als be able to select attributes (from phase 1) to be aggregated into a table (exportable als csv). 

Relevant directory with code that is creating the mongodb with the Dataverse JSON metadata export files is in `/home/paulb/git/harvesting-docs/src/exploring/json-metadata`. 

Settings of the mongodb:
 - MONGO_URI = "mongodb://localhost:27017"
 - DB_NAME = "json_inspect"
 - COLL_NAME = "docs"

 
The structure of the Dataverse JSON is flexible, but has some special contstructs:
Metadata is grouped in `metadataBlocks` and `Files`. We have fields arrays that have objects with a `typenName` attribute. Objects can have a `value` attribute which may be single value or an array of values. 

Examples executed in the Compass application : 
 
So we know we will have a `citation`; its is mandatory, but what about those other `metadataBlocks`. 
 
AI Prompt  = the distinct metadataBlocks keys with their count
Aggregation = 
```json
[
  {
    $project: {
      metadataBlocks: {
        $objectToArray: {
          $ifNull: [
            "$datasetVersion.metadataBlocks",
            {}
          ]
        }
      }
    }
  },
  {
    $unwind: "$metadataBlocks"
  },
  {
    $group: {
      _id: "$metadataBlocks.k",
      count: {
        $sum: 1
      }
    }
  },
  {
    $sort: {
      count: -1,
      _id: 1
    }
  },
  {
    $project: {
      _id: 0,
      metadataBlock: "$_id",
      count: 1
    }
  }
]
```
Output = 
```json
[{
  "count": 9578,
  "metadataBlock": "citation"
},
{
  "count": 9571,
  "metadataBlock": "dansDataVaultMetadata"
},
{
  "count": 4249,
  "metadataBlock": "dccd"
},
{
  "count": 421,
  "metadataBlock": "geospatial"
},
{
  "count": 119,
  "metadataBlock": "socialscience"
},
{
  "count": 14,
  "metadataBlock": "biomedical"
},
{
  "count": 9,
  "metadataBlock": "journal"
}]
```

And at DANS we also have `dansDataVaultMetadata` mandataory as we can see. 

AI Prompt = for metadataBlocks.citation show the distinct typeName values with their count

Aggragation = 
```json
[
  {
    $unwind:
      "$datasetVersion.metadataBlocks.citation.fields"
  },
  {
    $group: {
      _id: "$datasetVersion.metadataBlocks.citation.fields.typeName",
      count: { $sum: 1 }
    }
  },
  { $sort: { count: -1, _id: 1 } }
]
```
AI Propmt = for metadataBlocks.citation fields with typeName is language show the distinct values in the array with their count

Aggregation =
```json
[
  {
    $unwind:
      "$datasetVersion.metadataBlocks.citation.fields"
  },
  {
    $match: {
      "datasetVersion.metadataBlocks.citation.fields.typeName":
        "language"
    }
  },
  {
    $project: {
      values: {
        $cond: {
          if: {
            $isArray:
              "$datasetVersion.metadataBlocks.citation.fields.value"
          },
          then: "$datasetVersion.metadataBlocks.citation.fields.value",
          else: [
            "$datasetVersion.metadataBlocks.citation.fields.value"
          ]
        }
      }
    }
  },
  { $unwind: "$values" },
  {
    $group: { _id: "$values", count: { $sum: 1 } }
  },
  { $sort: { count: -1, _id: 1 } }
]
```

Output = 
```json
[{
  "_id": "English",
  "count": 931
},
{
  "_id": "Dutch",
  "count": 556
},
{
  "_id": "German",
  "count": 14
},
{
  "_id": "French",
  "count": 11
},
{
  "_id": "Spanish, Castilian",
  "count": 8
},
{
  "_id": "Latin",
  "count": 6
},
{
  "_id": "Chinese",
  "count": 5
},
{
  "_id": "Italian",
  "count": 5
},
{
  "_id": "Portuguese",
  "count": 5
},
{
  "_id": "Indonesian",
  "count": 4
},
{
  "_id": "Polish",
  "count": 4
},
{
  "_id": "Danish",
  "count": 3
},
{
  "_id": "Greek (modern)",
  "count": 3
},
{
  "_id": "Amharic",
  "count": 2
},
{
  "_id": "Hausa",
  "count": 2
},
{
  "_id": "Hungarian",
  "count": 2
},
{
  "_id": "Not applicable",
  "count": 2
},
{
  "_id": "Somali",
  "count": 2
},
{
  "_id": "Turkish",
  "count": 2
},
{
  "_id": "Algerian Arabic",
  "count": 1
},
{
  "_id": "Arabic",
  "count": 1
},
{
  "_id": "Croatian",
  "count": 1
},
{
  "_id": "Czech",
  "count": 1
},
{
  "_id": "Finnish",
  "count": 1
},
{
  "_id": "Hindi",
  "count": 1
},
{
  "_id": "Japanese",
  "count": 1
},
{
  "_id": "Javanese",
  "count": 1
},
{
  "_id": "Latvian",
  "count": 1
},
{
  "_id": "Lithuanian",
  "count": 1
},
{
  "_id": "Mandarin Chinese",
  "count": 1
},
{
  "_id": "Norwegian",
  "count": 1
},
{
  "_id": "Norwegian Bokmål",
  "count": 1
},
{
  "_id": "Oromo",
  "count": 1
},
{
  "_id": "Slovenian",
  "count": 1
},
{
  "_id": "Standard Arabic",
  "count": 1
},
{
  "_id": "Swedish",
  "count": 1
},
{
  "_id": "Ukrainian",
  "count": 1
},
{
  "_id": "Urdu",
  "count": 1
},
{
  "_id": "Yoruba",
  "count": 1
}]
```



