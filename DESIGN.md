# Design: dv-mongo-aggregator

## 1. Goal

A web UI over the MongoDB collection of Dataverse dataset JSON exports (`json_inspect.docs`, ~9.5k docs) with two phases:

1. **Explore** – browse the metadata hierarchy (blocks → fields → compound children → values), see facet-style distinct-value counts (top 10, "show more"), and export a field's facet (value, count; descending).
2. **Aggregate** – pick fields found in phase 1 and build a table (one row per dataset) exportable as CSV.

Environment (from the existing loader `harvesting-docs/src/exploring/json-metadata/json-to-mongo.py`): `mongodb://localhost:27017`, DB `json_inspect`, collection `docs`, MongoDB 8 via docker-compose. Loader is Python/pymongo; each doc also has `_source_file`.

## 2. Recommendation: Python

**Go with Python (FastAPI + pymongo, thin frontend).**

| Criterion | Python | JavaScript/Node |
|---|---|---|
| Mongo driver | pymongo – mature, same as the loader (shared config/constants) | `mongodb` driver – equally good |
| Aggregation pipelines | Plain dicts, near-identical to Compass JSON in the README | Same, and even closer to Compass syntax |
| Team/repo fit | Existing repo, notebooks and tooling are Python (`uv`) | New toolchain |
| CSV export / streaming | stdlib `csv`, `StreamingResponse`; pandas optional | Fine, needs a library |
| Frontend | Needs a small JS layer anyway | Single language end to end |
| Deployment | `uv run uvicorn …` | `npm start` |

The work is 95% *building MongoDB pipelines* and *streaming results*; neither language has an edge there. Python wins on consistency with the existing loader, the likely maintainer skill set and no Node build chain. The UI is small enough that a lightweight frontend (see below) avoids a SPA toolchain. JavaScript end-to-end would only be preferable if you want a rich SPA with shared types and don't mind a build step; the trade-off is not large.

## 3. Architecture

```
Browser (htmx + Alpine.js or small Vue/Svelte SPA)
   │  JSON / CSV over HTTP
FastAPI  ── services: schema discovery, facets, aggregation, export
   │  pymongo
MongoDB  json_inspect.docs
```

Suggested layout:

```
dv-mongo-aggregator/
  pyproject.toml            # uv; fastapi, uvicorn, pymongo, pydantic-settings
  src/dvagg/
    config.py               # MONGO_URI, DB_NAME, COLL_NAME (env overridable)
    db.py                   # client singleton
    paths.py                # field-path model + validation
    pipelines.py            # pipeline builders (pure functions, unit-testable)
    api.py                  # routes
    static/ or templates/   # UI
  tests/
```

UI choice: **htmx + Jinja2 (or Alpine.js)** keeps it a single Python project with lazy-loaded tree nodes (`hx-get` on expand). If richer interaction (multi-select, drag-and-drop column ordering) is wanted, use a small Vue/Svelte app talking to the same JSON API – the API design below supports both.

## 4. Data model insights

Dataverse JSON (`datasetVersion`):

- `metadataBlocks.<blockName>.fields[]` – each field: `{typeName, typeClass, multiple, value}`.
  - `typeClass: "primitive"` → `value` is a string or array of strings.
  - `typeClass: "controlledVocabulary"` → same shape (string/array).
  - `typeClass: "compound"` → `value` is an object (or array of objects) whose keys are child `typeName`s, each again `{typeName, typeClass, multiple, value}`.
- `files[]` – separate section (`dataFile.*`, `label`, `categories`, `description`, …).
- Block keys vary per dataset (`citation` and `dansDataVaultMetadata` nearly always; others optional) – so schema must be **discovered**, not hard-coded.

Normalised **field path** used throughout the app:

```
<section>/<block>/<typeName>[/<childTypeName>]     e.g.  metadataBlocks/citation/author/authorName
files/dataFile/contentType                          (files handled as a separate section)
```

Because `typeName` is data (not a key), a path cannot be expressed as a plain dotted Mongo path; it must be translated to a pipeline (`$filter` on `fields` by `typeName`, then `$unwind`/`$map` into children). All path-to-pipeline translation goes through `pipelines.py`.

## 5. Phase 1 – Exploring

### 5.1 Schema tree (hierarchy)

- **Blocks:** the `$objectToArray` pipeline from the README (count of datasets per block).
- **Fields in a block:** unwind `fields`, group by `typeName`, plus `$first` of `typeClass`/`multiple` → count of datasets having the field. Use `$addToSet`/`$size` or a first `$group` per `_id` to count *datasets* rather than occurrences.
- **Children of a compound field:** unwind `fields`, filter on parent `typeName`, normalise `value` to an array (`$cond $isArray`), unwind, `$objectToArray` on each object, group by child key.
- Load lazily: one request per expanded node ("details on demand").

### 5.2 Facet values

For a path: normalise `value` to an array (as in the README `language` example), unwind, group by value, sort `{count:-1, _id:1}`.

- API takes `limit` (default 10) and `skip`/`offset`; "show more" fetches the next page. Return `distinctValues` (total) via `$facet` or a second `$group → $count` so the UI can show "10 of 1,234".
- Count semantics to decide and document: *occurrences* vs *datasets containing the value*. Recommended: **datasets** (group by `{_id, value}` first, or `$addToSet` per doc) – this matches facet behaviour in search UIs; offer occurrences as an option.
- Also report `datasetsWithField` / `datasetsWithoutField` (missing counts are valuable for metadata quality).
- Compound-child values: same pipeline after descending into the compound.

### 5.3 Export of a facet

`GET /api/facets/export?path=…&format=csv` – full list (no limit), sorted by count desc then value, columns `value,count`. Stream the cursor; set `Content-Disposition`.

### 5.4 Performance

- 9.5k docs: full scans are fast (sub-second to seconds); no indexing needed initially. Use `allowDiskUse=True` and `maxTimeMS`.
- Cache schema-tree results in memory (invalidate by TTL or `estimatedDocumentCount` change); they only change when the collection is reloaded.
- If the data grows, pre-compute a flattened side collection (`fieldpath, value, docId`) via `$merge` – a good optimisation, not needed up front.

## 6. Phase 2 – Aggregation

User selects N field paths (from the tree) → result table.

Decisions:

1. **Row grain:** one row per dataset (identified by `datasetVersion.datasetPersistentId` / `persistentUrl` / `_id`). Always include an identifier column.
2. **Multi-valued fields:** cell contains values joined with a configurable separator (default `; `). Alternative "exploded" mode (one row per value, cross-product) is optional – warn about row explosion with several multi-valued fields.
3. **Compound fields:** selecting `author/authorName` produces a joined list of that child across the compound array; selecting two children of the same compound should be kept row-aligned (one row per author) – offer "explode on compound" as the option for that case.
4. **Pipeline:** `$project` per selected path using `$filter`/`$map`/`$reduce` (`$ifNull` → empty cell), optionally with a `$match` filter (e.g. only datasets with block X, or facet value = Y – natural follow-up reusing phase 1).
5. **Preview + export:** paginated preview (e.g. 50 rows via `$limit`/`$skip`) and `GET /api/table.csv` streaming all rows with Python's `csv` module (UTF-8 with BOM optional for Excel; quote properly; neutralise leading `= + - @` to avoid CSV injection if the file is opened in spreadsheets).
6. Column header = path or the field's `typeName` (ensure uniqueness).

## 7. API sketch

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/blocks` | blocks + dataset counts |
| GET | `/api/fields?block=citation` | fields of a block (typeName, typeClass, multiple, count) |
| GET | `/api/fields?block=citation&parent=author` | children of a compound |
| GET | `/api/facet?path=…&limit=10&offset=0` | values + counts + totals |
| GET | `/api/facet/export?path=…` | CSV of full facet |
| POST | `/api/table/preview` | body: `{paths[], filters[], separator}` → first rows |
| POST | `/api/table/export` | same body → CSV stream |

## 8. Security and robustness

- **Never** accept raw field names or pipelines from the client into `$`-expressions unvalidated: validate paths against the discovered schema (allow-list) before building pipelines. Prevents operator injection.
- Read-only MongoDB user/connection for this app; bind to localhost by default.
- Config via env vars with the README values as defaults.
- Timeouts (`maxTimeMS`) and a max-rows cap on preview.

## 9. Testing

- Unit-test `pipelines.py` builders against a small fixture set of Dataverse JSON docs using `mongomock` (limited aggregation support) or, preferably, a throw-away Mongo from the existing docker-compose / testcontainers.
- Golden tests: the README examples (block counts, `language` facet) must reproduce.
- Edge cases: missing block, field is single value vs array, compound single object vs array, empty `value`, files section, special characters in values (CSV quoting), very long values.

## 10. Milestones

1. Project skeleton (`uv`, FastAPI, config, Mongo connection, health endpoint).
2. `/api/blocks`, `/api/fields` + minimal tree UI.
3. `/api/facet` with top-10 / show more / totals; facet CSV export.
4. Compound-field descent and `files` section.
5. Field selection basket → table preview → CSV export.
6. Filters (facet value → dataset subset), polishing, tests, README usage docs.

## 11. Open questions

- Count semantics: datasets (recommended) or occurrences? Expose both?
- Should aggregation also support multiple row modes (joined vs exploded)? Recommended: joined by default, exploded as opt-in.
- Are `files` fields in scope for phase 1/2 or citation-type metadata only initially?
- Single user on localhost, or shared deployment (affects auth and read-only DB user)?
- Do documents contain multiple dataset versions, or only the latest (`datasetVersion` is assumed to be a single object)?
