# Architecture Design Document — AirBreda

## System Architecture Diagram

Messaging architecture: [ADR-002](adr/0002-messaging-architecture.md). Dashed lines are future consumers of the queue.

```mermaid
graph LR
    LM[Luchtmeetnet API] -->|hourly HTTP GET| IA[air-ingest<br/>ingest_air.py]
    NDW[NDW Open Data] -->|hourly download + gzip| IT[traffic-ingest<br/>ingest_traffic.py]

    IA -->|RPUSH JSON reading| R[(Redis list<br/>readings)]
    IT -->|RPUSH JSON reading per site| R

    IA -->|psycopg2 INSERT| RDS[(RDS PostgreSQL<br/>sensor_readings)]
    IT -->|boto3 put_object, raw CSV| S3[(S3 Bucket<br/>airbreda-ndw-data)]

    R -.-> DBW[DB writer] -.-> RDS
    R -.-> ML[ML inference]

    subgraph compose[Docker Compose network: airbreda]
        IA
        IT
        R
    end

    subgraph aws[AWS Cloud - eu-north-1]
        RDS
        S3
    end
```

### Data Quality Handler Path

```mermaid
graph TD
    A[Luchtmeetnet: 3 most recent readings] --> AC{Latest value null, or<br/>3 identical values?}
    AC -->|no| AOK[INSERT with is_flagged = FALSE]
    AC -->|yes| AW[WARNING DATA_QUALITY_ERROR<br/>luchtmeetnet_bad_data_count + 1]
    AW --> AF[INSERT with is_flagged = TRUE]

    N[NDW: readings per site] --> NC{TrafficSpeed = -1?}
    NC -->|no| NK[Keep row]
    NC -->|yes| NW[WARNING DATA_QUALITY_ERROR<br/>ndw_bad_data_count + 1]
    NW --> ND[Drop row]
    NK --> NU[Upload CSV to S3]

    AW --> TH{More than 10 bad readings<br/>within 1 hour, per source?}
    NW --> TH
    TH -->|yes, logged once| ERR[ERROR BAD_DATA_THRESHOLD_EXCEEDED]
```

### Structured Logging Path

```mermaid
graph LR
    IA[ingest_air.py] -->|JSON lines| OUT[stdout]
    IT[ingest_traffic.py] -->|JSON lines| OUT
    OUT --> DL[docker logs]
    OUT -.->|Day 4/5| CW[Monitoring dashboard<br/>and alerts]
    IA --> H1["GET /health (port 8000)"]
    IT --> H2["GET /health (port 8001)"]
```

| Event | Level | Script | When |
|-------|-------|--------|------|
| `fetch_success` | INFO | both | Air: after each fetch. Traffic: after each site's CSV is uploaded |
| `DATA_QUALITY_ERROR` | WARNING | both | Air: null or stale reading (row kept, flagged). Traffic: `speed = -1` (row dropped) |
| `no_readings` / `no_timestamp` | WARNING | traffic | A site is missing from the NDW feed |
| `BAD_DATA_THRESHOLD_EXCEEDED` | ERROR | both | More than 10 bad readings within 1 hour for that source (logged once per breach) |
| `fetch_failed` | ERROR | both | Fetch or storage write failed |
| `site_failed` | ERROR | traffic | One site failed; the other sites still run |

`/health` returns `last_successful_fetch`, `bad_data_count` and `source` for each service.

## Cloud Services Provisioned

| Service | Purpose | Tier |
|---------|---------|------|
| RDS PostgreSQL (db.t4g.micro) | Structured storage for air quality readings | Free tier (12 months) |
| S3 Bucket | Raw file storage for traffic CSVs | Free tier (5 GB) |
| IAM User | Programmatic access to AWS services | Free |
| Redis (`redis:7-alpine`, Docker Compose) | Local message broker for readings | Free (local container) |

**Planned:** Warm Standby in eu-west-1 ([ADR-003](adr/0003-resilience-strategy.md)).

## Architecture Decision Records

| ADR | Title |
|-----|-------|
| [ADR-001](adr/0001-initial-data-storage.md) | Initial Data Storage Strategy |
| [ADR-002](adr/0002-messaging-architecture.md) | Messaging Architecture |
| [ADR-003](adr/0003-resilience-strategy.md) | Resilience Strategy |