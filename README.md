# dv-mongo-aggregator

A local web UI for exploring the Dataverse dataset metadata stored in MongoDB.

**Status:** the explore phase is implemented; the aggregation phase is not built yet.
See [DESIGN.md](DESIGN.md) for the architecture.

## Features

- **Tree:** metadata blocks are listed with dataset counts. Fields load on demand when you expand a block, and compound fields such as `author` expand into their children.
- **Facets:** selecting a field shows its distinct values and counts, top 10 first, with "Show 10 more" and "Show all". The header shows the number of distinct values and how many datasets have or lack the field.
- **Counting:** a dropdown switches between counting datasets (default, like search facets) and counting every occurrence. Single and array values, and single-object and array compounds, are handled alike.
- **Export CSV:** downloads the full facet for a field (`value,count`), highest count first.

Verified against the real database (9,578 datasets): block and `language` counts match the Compass examples below (English 931, Dutch 556, German 14), with responses under 0.2 s.

## Running

```bash
uv sync
uv run uvicorn dvagg.api:app --reload      # http://127.0.0.1:8000
uv run pytest                              # needs MongoDB on localhost:27017
```

Settings (environment variables; defaults are the values listed below):

| Variable | Default |
|---|---|
| `DVAGG_MONGO_URI` | `mongodb://localhost:27017` |
| `DVAGG_DB_NAME` | `json_inspect` |
| `DVAGG_COLL_NAME` | `docs` |
| `DVAGG_MAX_TIME_MS` | `60000` |

## Behaviour and limitations

- Block and field names from the browser are never used as operators or paths in the MongoDB query, so a name like `$citation` just returns a 404.
- Selecting a compound field itself returns an error asking for one of its children.
- Tests create a temporary `dvagg_test` database on the local MongoDB and drop it afterwards; they skip if MongoDB is not running.
- Only `metadataBlocks` are explored; the `files` section is not covered yet.
- The facet CSV contains raw values, so a value starting with `=` would be treated as a formula when opened in a spreadsheet. Protection is planned for phase 2.

## Code layout

Code is in [src/dvagg/](src/dvagg), with the query builders in [pipelines.py](src/dvagg/pipelines.py) and the routes in [api.py](src/dvagg/api.py).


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



