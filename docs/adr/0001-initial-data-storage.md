# ADR-001: Initial Data Storage Strategy

**Date:** 2026-11-25

## Context

AirBreda ingests two data sources:

- **Air quality (Luchtmeetnet):** hourly readings with a fixed structure — station_id, timestamp, component, value. One station produces ~8,760 rows/year. We need to query by time range, station, or component, and later join this data with traffic data for the ML model.
- **Traffic (NDW):** a live feed that NDW rotates, so data that isn't saved at ingestion time may no longer be available later.

## Decision

Use a relational database (RDS PostgreSQL) for structured air quality data, and object storage (S3) for raw traffic data files. Duplicate readings are rejected by a primary key on (station_id, timestamp, component).

## Consequences

**Easier:** time-range queries and joins with standard SQL, duplicate protection at the database level, and reprocessing raw traffic data from S3 at any time.

**Harder:** two storage systems to maintain, and RDS has a running cost once the 12-month free tier ends.

## Checkpoint Questions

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