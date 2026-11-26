# Using SQL Syntax with MongoDB in Python

Great question! Yes, there are ways to use SQL-like syntax with MongoDB. Here's what exists and whether it would help your project.

## Available Options

### 1. **MongoDB Connector for BI (SQL Interface)**

MongoDB provides an official **BI Connector** that exposes a MongoDB instance as a SQL database. 

**How it works:**
- Run MongoDB Connector as a separate service (similar to running MongoDB itself)
- It exposes MongoDB collections as SQL tables via ODBC/JDBC
- You query it with SQL from Python using standard database libraries

**Installation (not in your project yet):**
```bash
pip install pyodbc  # or mysqlconnector for MySQL protocol
```

**Python usage:**
```python
import pyodbc

# Connect to MongoDB Connector (listening on localhost:3307 by default)
conn = pyodbc.connect(
    'Driver={MongoDB ODBC Driver 1.4};'
    'Server=localhost;'
    'Port=3307;'
    'Database=json_inspect;'
)

cursor = conn.cursor()

# SQL query
cursor.execute("""
    SELECT author_authorName, COUNT(*) as count
    FROM docs
    WHERE publisher = 'Harvard'
    GROUP BY author_authorName
    ORDER BY count DESC
    LIMIT 10
""")

for row in cursor.fetchall():
    print(row)
```

**Pros:**
- ✅ Familiar SQL syntax
- ✅ Reuses existing SQL tools & knowledge
- ✅ Cleaner queries for simple aggregations

**Cons:**
- ❌ Requires additional service (BI Connector daemon)
- ❌ Schema mapping is complex for Dataverse's nested structure
- ❌ Hierarchical fields still become hard to query
- ❌ Performance may be worse than native aggregation pipeline
- ❌ Not ideal for deeply nested JSON data

---

### 2. **MongoDB Atlas SQL (Cloud-Only)**

If you migrate to **MongoDB Atlas** (cloud), you get:
- Native SQL queries via `mongosh` or connectors
- Automatically indexes and optimizes SQL queries

**But:** Requires cloud hosting; your project uses local MongoDB.

---

### 3. **PyMongo + SQL Query Builder (Best for Python)**

Use a Python SQL builder library to generate aggregation pipelines **more readably**:

```python
from pymongo_aggregation import Pipeline

# Instead of raw dicts, use a builder:
pipeline = (
    Pipeline()
    .match({"publisher": "Harvard"})
    .project({
        "id": "$datasetVersion.datasetPersistentId",
        "author_names": "$datasetVersion.metadataBlocks.citation.fields"
    })
    .unwind("$author_names")
    .group({
        "_id": "$author_names.value",
        "count": {"$sum": 1}
    })
    .sort([("count", -1)])
    .build()
)

results = collection.aggregate(pipeline)
```

Popular options:
- **`pymongo-aggregation`** — High-level builder
- **`aggregator`** — Declarative pipeline builder
- **`mongoDB_query_builder`** — Type-safe builder

---

### 4. **SQL-like Abstraction Layer (What You Could Build)**

The **best solution for your project** might be to create a **SQL-to-aggregation-pipeline translator**. For example:

```python
from sql_to_mongo import query

# User writes SQL
sql = """
    SELECT 
        datasetVersion.license.name as license,
        COUNT(DISTINCT _id) as dataset_count
    FROM docs
    WHERE datasetVersion.releaseTime > '2023-01-01'
    GROUP BY datasetVersion.license.name
    ORDER BY dataset_count DESC
    LIMIT 10
"""

# Translates to aggregation pipeline
pipeline = query(sql)
results = collection.aggregate(pipeline)
```

This exists for MongoDB:
- **`sql2mongo`** — SQL to MongoDB query translator
- **`pymongo-sql`** — SQL interface for PyMongo
- **`sqlalchemy-mongodb`** — SQLAlchemy dialect for MongoDB (deprecated/limited)

---

## Would It Help Your Project?

### The Core Issue: Complex Nested Data

Your Dataverse data has this structure:

```json
{
  "datasetVersion": {
    "metadataBlocks": {
      "citation": {
        "fields": [
          {
            "typeName": "author",
            "value": [
              {"authorName": {"value": "Alice"}}
            ]
          }
        ]
      }
    }
  }
}
```

**Converting to SQL requires:**

1. **Schema definition** (how is this nested data represented as tables?)
   
   Option A — Normalize:
   ```sql
   CREATE TABLE metadata_blocks (
     dataset_id, block_name, field_name, value
   );
   ```
   Then SQL needs **JOINs** and **sub-queries**.

   Option B — Use JSONB (PostgreSQL):
   ```sql
   SELECT 
     data -> 'datasetVersion' -> 'metadataBlocks' -> 'citation' ->> 'typeName' as field_name
   ```
   This is now SQL, but it's as verbose as the aggregation pipeline!

2. **Loss of composability**
   
   Your `_navigate()`, `_column_values()`, and `_has_value()` functions are reusable. SQL queries would need to be rebuilt for each path.

3. **Performance trade-offs**
   
   MongoDB aggregation pipeline is optimized at execution time. SQL-to-MongoDB translators add overhead.

---

## Recommendation for Your Project

### ❌ Don't switch to full SQL

Switching to MongoDB Connector for BI or SQL translators would:
- Add complexity (another service to run)
- Not solve the readability problem (nested JSON is still nested)
- Potentially slow down queries (extra translation layer)

### ✅ Improve readability instead

Since the aggregation pipeline is *correct but hard to read when exported*, focus on **presentation**:

#### Option 1: Pipeline Builder with Better Output

Use a Python builder to make the code more readable:

```python
# Instead of this in pipelines.py:
def table(...) -> Pipeline:
    return [*_filter_stages(filters or []), {"$sort": {"_id": 1}}, ...]

# Do this:
class TablePipeline:
    def __init__(self, ...):
        self.filters = filters
        self.columns = columns
        self.rows_mode = rows
    
    def to_pipeline(self) -> Pipeline:
        """Generate the MongoDB pipeline"""
        return [*_filter_stages(self.filters), {"$sort": {"_id": 1}}, ...]
    
    def to_readable_summary(self) -> str:
        """Return human-readable explanation"""
        return f"""
        Table Pipeline:
        - Filters: {len(self.filters)} applied
        - Columns: {', '.join(c[1] for c in self.columns)}
        - Row mode: {self.rows_mode}
        """
```

Then in the UI, show the summary first, with an "expand to full pipeline" button.

#### Option 2: Interactive Pipeline Debugger

Create a UI tool that:
- Shows each stage and its input/output
- Lets users step through the pipeline
- Shows sample documents after each stage

#### Option 3: Document and Annotate

What you already did! [PIPELINE.md](/PIPELINE.md) explains why the nesting exists. Future maintainers will understand it better.

---

## Summary Table

| Approach | Readability | Performance | Complexity | Fits Your Data |
|----------|-------------|-------------|-----------|----------------|
| **Current aggregation pipeline** | ❌ Hard (deep nesting) | ✅ Excellent | ✅ Already working | ✅ Perfect fit |
| **MongoDB BI Connector** | ✅ SQL familiar | ⚠️ Extra service overhead | ⚠️ Schema mapping needed | ❌ Schema too dynamic |
| **SQL translator (sql2mongo)** | ✅ SQL syntax | ⚠️ Translation overhead | ⚠️ Limited support for nested |❌ Still can't express your data cleanly |
| **Pipeline builder class** | ✅ Code is cleaner | ✅ Excellent | ✅ Minimal change | ✅ Works great |
| **Better UI presentation** | ✅ Export is cleaner | ✅ Excellent | ✅ UI only change | ✅ Perfect |

---

## Conclusion

**You can use SQL-like syntax in MongoDB** (via BI Connector or translators), **but it won't solve your readability problem**. The fundamental issue is that:

1. Dataverse data is hierarchical and sparse
2. This maps poorly to SQL relational schema
3. Even with SQL, you'd have deeply nested queries

**The aggregation pipeline is actually the best tool** for this data structure. What needs improvement is **how you present it to users**, not the pipeline itself.

Recommended next step: **Improve UI/documentation** (you're already doing this with PIPELINE.md) rather than adding a SQL layer.
