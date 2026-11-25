# Architecture Design Document — AirBreda

## System Architecture Diagram

```mermaid
graph TD
    LM[Luchtmeetnet API] -->|HTTP GET| IA[ingest_air.py]
    NDW[NDW Open Data] -->|HTTP download + gzip| IT[ingest_traffic.py]

    IA -->|psycopg2 INSERT| RDS[(RDS PostgreSQL\nsensor_readings)]
    IT -->|boto3 put_object| S3[(S3 Bucket)]

    subgraph AWS Cloud - eu-north-1
        RDS
        S3
    end
```

## Cloud Services Provisioned

| Service | Purpose | Tier |
|---------|---------|------|
| RDS PostgreSQL (db.t4g.micro) | Structured storage for air quality readings | Free tier (12 months) |
| S3 Bucket | Raw file storage for traffic CSVs | Free tier (5 GB) |
| IAM User | Programmatic access to AWS services | Free |

---

## ADR-001: Initial Data Storage Strategy

### Decision

Use a relational database (RDS PostgreSQL) for structured air quality data, and object storage (S3) for raw traffic data files.

### 1. Why relational database instead of NoSQL?

The air quality data has a fixed, predictable structure — every reading has the same four fields (station_id, timestamp, component, value). A relational database enforces this with a schema and lets us query by time range, station, or component with standard SQL. The primary key constraint (station_id + timestamp + component) prevents duplicates at the database level. NoSQL offers schema flexibility we don't need — our data shape doesn't change.

### 2. Why raw files in object storage?

S3 preserves the original data exactly as it was at ingestion time. The database only stores the fields we chose to extract. If we later discover a parsing bug, need a new field, or want to change how we aggregate the data, we can reprocess the raw files without re-downloading from NDW — which may have already rotated its live feed by then.

### 3. How duplicate readings are handled

`INSERT ... ON CONFLICT DO NOTHING` — the primary key catches rows with the same station + timestamp + component, and the insert is silently skipped. This makes the ingestion script idempotent: running it multiple times produces the same result as running it once.

### 4. Alternative considered and rejected

**Store everything in S3 only (no database).** Querying CSV files in S3 requires downloading and parsing them every time — slow and impractical for time-range queries or joining with other data. A database provides indexed, instant lookups. The trade-off is that the database only holds processed data, which is why we keep both.

### 5. Reflection

The decision I would be least confident defending is the overall AWS setup. There were no clear instructions on configuring security groups, public access, IAM users, or access keys — I had to figure each one out through trial and error. The database was inaccessible until I manually opened the security group to my IP, and I initially provisioned Aurora instead of RDS because "Express configuration" defaulted to it. In a design review, I'd struggle to justify these configuration choices as deliberate rather than discovered by accident. This highlights the gap between understanding the architecture conceptually and being able to provision it reliably.