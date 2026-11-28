# Architecture Design Document — AirBreda

## System Architecture Diagram (Day 3 deployment)

Compute strategy: [ADR-004](adr/0004-compute-strategy.md). Both ingestion services run as long-running containers on one EC2 VM and write **directly** to RDS and S3. The Day 2 Redis queue is not part of this deployment ([ADR-002](adr/0002-messaging-architecture.md), superseded).

```mermaid
flowchart LR
    DEV["Developer laptop"]
    LM["Luchtmeetnet API"]
    NDW["NDW Open Data"]

    subgraph aws["AWS eu-north-1"]
        subgraph vpc["Default VPC"]
            subgraph vm["EC2 airbreda-vm: t3.micro, Amazon Linux 2023, Docker<br/>VM security group: SSH from own IP only"]
                IA["air-ingest container<br/>ingest_air.py<br/>/health on 8000"]
                IT["traffic-ingest container<br/>ingest_traffic.py<br/>/health on 8001"]
            end
            RDS[("RDS PostgreSQL database-1<br/>db.t4g.micro, table sensor_readings<br/>RDS security group: default")]
        end
        S3[("S3 bucket<br/>airbreda-ndw-data")]
        ROLE["IAM role airbreda-ec2-role<br/>AmazonS3FullAccess"]
    end

    NOQ["No message broker:<br/>Day 2 Redis queue removed"]

    DEV -->|"SSH, port 22, key pair airbreda-key"| vm
    LM -->|"HTTPS GET, hourly"| IA
    NDW -->|"HTTP download, hourly"| IT
    IA -->|"PostgreSQL 5432, private VPC traffic<br/>rule: source = VM security group<br/>DB password from .env"| RDS
    IT -->|"boto3 put_object, HTTPS<br/>via internet gateway"| S3
    ROLE -.->|"attached to the instance<br/>temporary credentials via instance metadata"| vm

    style NOQ stroke-dasharray: 5 5
```

### Network paths and access

| Path | Protocol / port | Network | Allowed by | Authentication |
|------|-----------------|---------|------------|----------------|
| Laptop → VM | SSH, 22 | Internet | VM security group: inbound from my IP (/32) | Key pair `airbreda-key` |
| VM → RDS | PostgreSQL, 5432 | Private, inside the default VPC | RDS security group: inbound with source = VM security group | DB user + password (`.env` on the VM, `chmod 600`) |
| VM → S3 | HTTPS, 443 | Public S3 endpoint via the internet gateway | VM security group: all outbound | IAM role `airbreda-ec2-role` (no access keys on the VM) |
| VM → Luchtmeetnet / NDW | HTTPS / HTTP | Internet | VM security group: all outbound | None (open data) |
| Laptop → RDS | PostgreSQL, 5432 | Internet | RDS security group: inbound from my IP (/32), from Day 1 | DB user + password |

### Scheduling

No cron. Each service runs an hourly loop. `docker run --restart unless-stopped` restarts a container after a crash, and `systemctl enable docker` starts Docker, and with it the containers, after a VM reboot. Rationale: [ADR-004](adr/0004-compute-strategy.md).

### Known gaps

- `AmazonS3FullAccess` is broader than needed; to be narrowed to `airbreda-ndw-data` on Day 4.
- The database password is stored on the VM's disk. Production upgrade: AWS Secrets Manager or RDS IAM authentication.
- One VM in one availability zone is a single point of failure (see [ADR-003](adr/0003-resilience-strategy.md) for the planned standby).
- S3 traffic leaves the VPC through the internet gateway. An S3 gateway VPC endpoint would keep it inside AWS's network.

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
    OUT --> DL[docker logs on airbreda-vm]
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

`/health` returns `last_successful_fetch`, `bad_data_count` and `source` for each service. The ports are mapped on the VM only and are not open in the security group, so they are reachable from the VM itself (`curl localhost:8000/health`), not from the internet.

## Cloud Services Provisioned

| Service | Purpose | Tier |
|---------|---------|------|
| EC2 `t3.micro` (`airbreda-vm`, Amazon Linux 2023, 8 GB gp3) | Runs both ingestion containers 24/7 | ≈ $12/month on-demand, currently paid from Free plan credits |
| RDS PostgreSQL (db.t4g.micro, `database-1`) | Structured storage for air quality readings | Free tier (12 months) |
| S3 bucket (`airbreda-ndw-data`) | Raw file storage for traffic CSVs | Free tier (5 GB) |
| IAM role (`airbreda-ec2-role`) | Gives the VM access to S3 without access keys | Free |
| IAM user | Programmatic access from my laptop only | Free |
| Security groups (VM, RDS) | Network access rules, see table above | Free |

**Removed:** Redis (`redis:7-alpine`), the Day 2 local message broker ([ADR-002](adr/0002-messaging-architecture.md)).

**Planned:** Warm Standby in eu-west-1 ([ADR-003](adr/0003-resilience-strategy.md)).

## Architecture Decision Records

| ADR | Title |
|-----|-------|
| [ADR-001](adr/0001-initial-data-storage.md) | Initial Data Storage Strategy |
| [ADR-002](adr/0002-messaging-architecture.md) | Messaging Architecture (superseded on Day 3) |
| [ADR-003](adr/0003-resilience-strategy.md) | Resilience Strategy |
| [ADR-004](adr/0004-compute-strategy.md) | Compute Strategy |