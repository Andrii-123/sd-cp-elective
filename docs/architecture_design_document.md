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

## Architecture Decision Records

| ADR | Title | Status |
|-----|-------|--------|
| [ADR-001](adr/0001-initial-data-storage.md) | Initial Data Storage Strategy | Accepted |