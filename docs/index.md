# Architecture Design Document — AirBreda

AirBreda predicts NO₂ at the A27/Breda interchange from live traffic. It ingests hourly NO₂ readings from Luchtmeetnet station NL10240 (Breda-Tilburgseweg) and traffic flows from four NDW measurement sites at the same interchange, stores them on AWS, and serves the real readings next to a regression model's prediction on a public dashboard.

| ADR | Title |
|-----|-------|
| [ADR-001](adr/0001-initial-data-storage.md) | Initial Data Storage Strategy |
| [ADR-002](adr/0002-messaging-architecture.md) | Messaging Architecture (superseded on Day 3) |
| [ADR-003](adr/0003-resilience-strategy.md) | Resilience Strategy |
| [ADR-004](adr/0004-compute-strategy.md) | Compute Strategy |
| [ADR-005](adr/0005-compute-deployment-strategy.md) | Compute & Deployment Strategy (extends ADR-004) |
| [ADR-006](adr/0006-ml-serving-architecture.md) | ML Serving Architecture |

## 1. System Architecture (as deployed)

Three long-running containers on one EC2 VM, on a shared Docker network. Only the dashboard is reachable from the internet. The ingestion services write directly to RDS and S3; the Day 2 Redis queue is not part of the deployment ([ADR-002](adr/0002-messaging-architecture.md), superseded).
 
```mermaid
flowchart LR
    subgraph ext["Internet"]
        direction TB
        LM["Luchtmeetnet API<br/>station NL10240"]
        NDW["NDW Open Data<br/>4 A27 sites"]
        USER["Public browser<br/>(grader)"]
        DEV["My laptop"]
    end
 
    subgraph aws["AWS eu-north-1"]
        subgraph vm["EC2 airbreda-vm (t3.micro)<br/>security group: 22 my IP, 8000 anyone"]
            subgraph net["Docker network airbreda"]
                direction TB
                IA["air-ingest"]
                IT["traffic-ingest"]
                DASH["dashboard<br/>+ model.pkl"]
            end
        end
        subgraph store["Storage"]
            direction TB
            RDS[("RDS PostgreSQL<br/>sensor_readings")]
            S3[("S3<br/>airbreda-ndw-data")]
        end
        ROLE{{"IAM role airbreda-ec2-role<br/>S3 List, Get, Put<br/>on airbreda-ndw-data only"}}
    end
 
    LM -->|1| IA
    NDW -->|2| IT
    IA -->|3| RDS
    IT -->|4| S3
    USER -->|5| DASH
    DASH -->|6| RDS
    DASH -->|7| S3
    DASH -.->|8| IA
    DASH -.->|8| IT
    ROLE -.->|9| vm
    DEV -.->|10| vm
    DEV -.->|10| RDS
```
 
| # | Flow | How | Allowed by / authentication |
|---|------|-----|-----------------------------|
| 1 | Luchtmeetnet → `air-ingest` | HTTPS GET, hourly | VM outbound; open data, no authentication |
| 2 | NDW → `traffic-ingest` | HTTP download, hourly | VM outbound; open data, no authentication |
| 3 | `air-ingest` → RDS | `INSERT`, PostgreSQL 5432, private inside the VPC | RDS security group (source = VM security group); DB user + password from `.env` (`chmod 600`) |
| 4 | `traffic-ingest` → S3 | `PutObject`, HTTPS via the internet gateway | IAM role (no access keys on the VM) |
| 5 | Browser → `dashboard` | HTTP 8000: `/`, `/site/{site_id}`, `/health` | VM security group: 8000 from `0.0.0.0/0`; public, read-only |
| 6 | `dashboard` → RDS | `SELECT` newest NO₂ | Same as 3 |
| 7 | `dashboard` → S3 | `ListBucket` + `GetObject` | IAM role |
| 8 | `dashboard` → ingestion containers | `GET /health` on 8000 / 8001 | Docker network only; no VM port published |
| 9 | IAM role → VM | Temporary credentials via instance metadata | Role attached to the instance |
| 10 | My laptop → VM / RDS | SSH 22 (key `airbreda-key`); PostgreSQL 5432 for training data | Security groups: my IP (/32) only |

### Trust boundaries: who can access what

| Who | Can access | Enforced by |
|-----|------------|-------------|
| Anyone on the internet | The dashboard on port 8000 only: read-only routes `/`, `/site/{site_id}`, `/health` | VM security group |
| My laptop (my IP) | SSH to the VM; PostgreSQL on RDS | VM security group + key pair; RDS security group + DB password |
| The VM (all three containers) | List the `airbreda-ndw-data` bucket; read and write files in it. Nothing else in S3 | IAM role `airbreda-ec2-role`, inline policy |
| The VM → RDS | PostgreSQL on port 5432, inside the VPC | RDS security group (source = VM security group) + DB user and password in `.env` (`chmod 600`) |
| Dashboard → ingestion containers | Their internal `/health` endpoints | Docker network `airbreda`; no VM port is published for them |

### Network paths

| Path | Protocol / port | Network | Allowed by | Authentication |
|------|-----------------|---------|------------|----------------|
| Browser → dashboard | HTTP, 8000 | Internet | VM security group: inbound 8000 from `0.0.0.0/0` | None (public, read-only) |
| Laptop → VM | SSH, 22 | Internet | VM security group: inbound from my IP (/32) | Key pair `airbreda-key` |
| VM → RDS | PostgreSQL, 5432 | Private, inside the default VPC | RDS security group: source = VM security group | DB user + password (`.env` on the VM) |
| VM → S3 | HTTPS, 443 | Public S3 endpoint via the internet gateway | VM security group: all outbound | IAM role (no access keys on the VM) |
| VM → Luchtmeetnet / NDW | HTTPS / HTTP | Internet | VM security group: all outbound | None (open data) |
| Dashboard → ingestion `/health` | HTTP, 8000 / 8001 | Docker network `airbreda` | Container names `air-ingest`, `traffic-ingest` | None (not reachable from outside) |
| Laptop → RDS | PostgreSQL, 5432 | Internet | RDS security group: my IP (/32), from Day 1 | DB user + password |

### Running and restarting

No cron. Each ingestion service runs an hourly loop; the dashboard serves requests continuously. All three containers run with `docker run -d --restart unless-stopped`, and `systemctl enable docker` starts Docker, and with it the containers, after a VM reboot. Rationale: [ADR-004](adr/0004-compute-strategy.md) and [ADR-005](adr/0005-compute-deployment-strategy.md).

### Where the model lives

`train_model.py` trains a linear regression on `training_data.csv` (built by `build_training_data.py` from RDS and S3) and saves `model.pkl`. The file is copied into the dashboard image, and `dashboard.py` calls `predict()` from `predict.py` directly. There is no model server. Rationale: [ADR-006](adr/0006-ml-serving-architecture.md).

### Data quality handler path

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

### Structured logging and health

```mermaid
graph LR
    IA[ingest_air.py] -->|JSON lines| OUT[stdout]
    IT[ingest_traffic.py] -->|JSON lines| OUT
    D[dashboard.py] -->|JSON lines| OUT
    OUT --> DL[docker logs on airbreda-vm]
    IA --> H1["internal /health :8000"]
    IT --> H2["internal /health :8001"]
    H1 --> AGG["dashboard /health<br/>(public, port 8000)"]
    H2 --> AGG
```

| Event | Level | Service | When |
|-------|-------|---------|------|
| `fetch_success` | INFO | both ingestion | Air: after each fetch. Traffic: after each site's CSV is uploaded |
| `DATA_QUALITY_ERROR` | WARNING | both ingestion | Air: null or stale reading (row kept, flagged). Traffic: `speed = -1` (row dropped) |
| `no_readings` / `no_timestamp` | WARNING | traffic | A site is missing from the NDW feed |
| `BAD_DATA_THRESHOLD_EXCEEDED` | ERROR | both ingestion | More than 10 bad readings within 1 hour for that source (logged once per breach) |
| `fetch_failed` | ERROR | both ingestion | Fetch or storage write failed |
| `site_failed` | ERROR | traffic | One site failed; the other sites still run |
| `site_served` | INFO | dashboard | A `/site/{site_id}` response, with the model's inputs |
| `data_fetch_failed` | ERROR | dashboard | RDS or S3 unavailable; the route returns 503 |
| `prediction_failed` | ERROR | dashboard | `predict()` raised; real values are returned with a `null` prediction |
| `health_check_failed` | ERROR | dashboard | An ingestion container's `/health` is unreachable; `/health` reports `degraded` |

The dashboard's `/health` aggregates both ingestion services: `status`, plus `last_successful_fetch` and `bad_data_count` for Luchtmeetnet and NDW.

## 2. Cloud Services Provisioned

| Service | Purpose | Tier |
|---------|---------|------|
| EC2 `t3.micro` (`airbreda-vm`, Amazon Linux 2023, 8 GB gp3, 2 GB swap) | Runs `air-ingest`, `traffic-ingest` and `dashboard` 24/7 | ≈ €10.90/month on-demand, currently paid from Free plan credits |
| RDS PostgreSQL (db.t4g.micro, `database-1`) | Structured storage for air quality readings | Free tier (12 months) |
| S3 bucket (`airbreda-ndw-data`) | Raw traffic CSVs, one file per site per hour | Free tier (5 GB) |
| IAM role (`airbreda-ec2-role`) with inline policy `airbreda-s3-ndw-access` | VM access to one bucket, without access keys | Free |
| IAM user | Programmatic access from my laptop (training data) | Free |
| Security groups (VM, RDS) | Network access rules, see the tables above | Free |

**Removed:** Redis, the Day 2 local message broker ([ADR-002](adr/0002-messaging-architecture.md)).
**Planned, not built:** Warm Standby in `eu-west-1` ([ADR-003](adr/0003-resilience-strategy.md)).

## 3. Trade-Off Justifications

**Storage (RDS + S3).** I considered storing everything in S3, a NoSQL table, and a relational database plus object storage. NO₂ readings have a fixed four-field shape, about 8,760 rows per station per year, and need time-range queries and a join with traffic for training; NDW's live feed rotates, so raw files must be kept at ingestion time (96 small CSVs per day, roughly 200 bytes each). I chose RDS PostgreSQL for the readings, with a primary key that rejects duplicates, and S3 for the raw files. I gave up simplicity and cost: two systems to maintain, and RDS costs about €13/month once the free tier ends, while S3 alone would cost almost nothing at this volume.

**Compute (one VM).** I considered keeping the containers on my laptop, a single EC2 VM, a managed container service (ECS Fargate, App Runner) and Kubernetes (EKS, whose control plane alone costs about €65/month). I chose one `t3.micro` (≈ €10.90/month including disk and public IP), because the containers ran unchanged with the same `docker run` commands. I gave up automatic recovery and headroom: I patch the OS myself, the VM is a single point of failure, deploys cause short downtime, and the 1 GB of RAM ran out while building the ML image. The VM froze and needed a console reboot, and the build only succeeded after adding 2 GB of swap.

**Messaging (direct writes).** I considered Redis (built on Day 2), SQS, and direct writes. With one NO₂ reading and four traffic files per hour, and exactly one destination per stream, a broker decouples nothing. I chose direct, idempotent writes (`ON CONFLICT DO NOTHING`, one S3 key per site per hour). SQS would cost practically nothing (about €0.36 per million requests), but would add a component to run and monitor. I gave up buffering: if RDS is down when a reading arrives, that reading is only logged as `fetch_failed`. For NO₂ that is recoverable, because Luchtmeetnet keeps its history; for NDW it is not.

**Disaster recovery (Warm Standby, designed).** I compared Backup & Restore, Pilot Light, Warm Standby and Active-Active against a 99.5% availability target (216 minutes of downtime per month). Warm Standby in `eu-west-1` meets it (RTO 15 minutes, RPO 1 hour) for about €36/month, against roughly €103/month for Active-Active, which would also need Aurora. I gave up actual protection today: the standby is a design target and not built, so a regional outage would currently take AirBreda down until I rebuild it, and NDW data for that period would be lost.

**ML serving (linear regression in the dashboard image).** I considered a more complex model and a separate model server. With 28 training rows, a linear regression is the most model the data supports, and with three coefficients every prediction can be checked by hand. Baking `model.pkl` into the dashboard image means the served model is exactly the evaluated one. I gave up accuracy and flexibility: the model barely uses traffic (test MAE 4.85 µg/m³ vs 6.94 for always predicting the average), and every retrain means rebuilding and redeploying the image.

## 4. Cloud Provider Rationale for the Municipality of Breda

AirBreda runs on Amazon Web Services (AWS). Instead of buying and maintaining our own computers, we rent computing power and storage in AWS's data centres and pay only for what we use. For AirBreda that is currently about €24 per month: one rented computer that collects the measurements every hour and shows them on a web page, one database for the air quality readings and storage space for the traffic files. AWS takes care of the hardware, electricity, cooling and physical security of the buildings.

Our data is stored in AWS's data centres in Stockholm, so it stays inside the European Union and falls under European privacy law (GDPR). AirBreda only stores public measurements from Luchtmeetnet and NDW, two national open-data sources, and no personal data about residents. AWS is widely used by public organisations across Europe and is checked regularly against international security standards, so the municipality does not have to build that level of security itself.

There are two honest limitations. First, AWS has no data centre in the Netherlands itself; the nearest options are in Ireland, Germany and Sweden. Microsoft, for example, does have one near Amsterdam. Second, AWS is an American company, and American law can in some cases require such companies to hand over data, even when it is stored in Europe. For AirBreda this risk is small, because all of its data is already public. If the system ever stored information about residents, the municipality should reconsider this choice or use a European provider.

What would we lose by switching? The software itself would move without much trouble: it consists of standard building blocks that every major provider supports, and the data is kept in common formats. What we would lose is the setup work: the security rules, the access permissions and the step-by-step deployment process would have to be rebuilt and tested on the new provider. For a system of this size that is a few days of work, not a reason to stay with AWS forever, but also no reason to switch without a clear benefit.

## 5. Cost Estimate

On-demand prices in `eu-north-1`, 730 hours per month, converted at €1 = $1.118 (28 November 2026). Ingestion stays hourly; each corridor has 4 NDW sites and 1 Luchtmeetnet station.

| Component | Current (1 corridor) | At 10 corridors | At 50 corridors |
|-----------|---------------------|-----------------|-----------------|
| Compute (VM) | **≈ €10.90**<br/>1 × t3.micro ($0.0108/h), 8 GB disk, public IPv4 | **≈ €18.00**<br/>1 × t3.small ($0.0216/h), 2 GB RAM, same disk and IPv4 | **≈ €52**<br/>Ingestion as scheduled Fargate tasks (≈ €2), 2 always-on dashboard tasks (≈ €32), load balancer (≈ €18) |
| Database | **≈ €13.00**<br/>db.t4g.micro (≈ $12) + 20 GB storage | **≈ €13.00**<br/>same; 10 stations ≈ 87,600 rows/year | **≈ €24**<br/>db.t4g.small for more dashboard queries; 50 stations ≈ 438,000 rows/year |
| Object storage | **< €0.10**<br/>≈ 2,900 uploads/month, a few MB | **≈ €0.20**<br/>≈ 29,200 uploads/month | **≈ €0.90**<br/>≈ 146,000 uploads/month |
| **Total** | **≈ €24** | **≈ €31** | **≈ €77** |

- **At 10 corridors, a single VM is still the right choice**, one size up (`t3.small`, 2 GB, so the ML image builds without swap). It needs one code change: `traffic-ingest` currently parses the whole NDW feed once per site, which would be 40 full parses per hour; it should parse once per run.
- **At 50 corridors, a single VM is no longer the right choice.** A freeze like today's (about 20 minutes to recover, including a console reboot) would take down monitoring for 50 corridors at once, and two of those per month already exceed the 99.5% target from [ADR-003](adr/0003-resilience-strategy.md). Ingestion moves to run-once Fargate tasks (as in [ADR-004](adr/0004-compute-strategy.md)) and the dashboard to two tasks behind a load balancer, so a deploy or a crash no longer means downtime.
- **Object storage stays cheap only with hourly files per site.** In ADR-004's 5-minute scenario, 200 sites would mean about 1.75 million uploads per month (≈ €7.80). Writing one file per run instead of one per site would bring that back under €0.10.

## 6. Known Gaps

- **One IAM role for all three containers.** `air-ingest` doesn't need S3 at all and the dashboard doesn't need `PutObject`, but a VM role applies to everything on the VM. Per-container permissions need ECS task roles.
- **One database user for all containers.** The dashboard only reads, so it should have its own read-only DB user. The password is stored on the VM's disk; the production upgrade is AWS Secrets Manager or RDS IAM authentication.
- **In-memory health counters.** `bad_data_count` and `last_successful_fetch` reset on every container restart. In production they belong in a persistent store or in CloudWatch metrics.
- **`ingest_air.py` sets `last_successful_fetch` before the database insert**, so `/health` can report success for a fetch whose write failed.
- **The dashboard is served over HTTP, not HTTPS.**
- **Feature logic is written twice**, in `build_training_data.py` and `dashboard.py`. A shared function would remove that source of training-serving skew ([ADR-006](adr/0006-ml-serving-architecture.md)).
- **Single VM, single availability zone, no standby** ([ADR-003](adr/0003-resilience-strategy.md)).
- **The Day 1 rule for my laptop's IP is still in the RDS security group.** In production only the VM should reach the database.
- **S3 traffic leaves the VPC through the internet gateway.** An S3 gateway VPC endpoint would keep it inside AWS's network.

## 7. Reflection

The decision I am least confident in is running everything on a single `t3.micro`. On paper it was the obvious choice: three small containers, a few requests per hour, and the same `docker run` commands I already used on my laptop. In practice the VM froze while building the dashboard image, because installing scikit-learn, pandas and numpy needed more than the 1 GB of RAM the ingestion containers left over. I could not even connect over SSH and had to reboot it from the console. Adding swap fixed the build, but it showed that I chose the VM size from the workload's request rate, not from its memory use. To become confident, I would need to measure memory per container over a full day (`docker stats`), test how the dashboard behaves with several viewers at once, and decide in advance at which point the VM moves one size up or the services move to a managed platform.

The model is the part of the system that would change most with a full year of data. With 28 rows, it effectively learned "NO₂ rises through the day": the traffic coefficient is positive but close to zero. With a year of readings, I would change three things:

- **Features.** Wind speed and direction and temperature, because NO₂ near a motorway depends heavily on whether the wind blows from the road towards the station. Day of the week and holidays. The hour of the day as a cyclic value, so that 23:00 and 00:00 count as close together.
- **Algorithm.** Only if a model like gradient boosting clearly beats the linear regression on held-out months. Otherwise the simpler model stays, for the same reasons as today.
- **Evaluation.** Split by time instead of randomly, for example train on ten months and test on the next two, so the model is never tested on hours it has effectively already seen. Check errors per season and per hour of the day, and always compare against the "predict the average" baseline. I would also replace the sigmoid score with a classifier trained on real exceedances, so that the exceedance risk becomes an actual probability rather than a rescaled prediction.

If AirBreda served the municipality in production, the first thing I would add is monitoring with alerts. Today, nobody would notice if an ingestion container stopped or the VM froze: the only way to find out is to open `/health` or read `docker logs`. A health check that alerts someone when `last_successful_fetch` is more than two hours old, with logs and counters stored outside the VM, would have caught today's freeze within minutes. That matters most for NDW, whose live feed cannot be re-fetched later. After that I would add Infrastructure as Code and a CI/CD pipeline. Recreating the containers today meant typing a dozen commands by hand, in the right order, on a live machine, and one wrong `docker system prune` would have deleted the stopped ingestion containers. A pipeline that builds and tests the images, and a description of the whole setup in code, would make deployments repeatable and reviewable, and make the rebuild after an outage a routine step rather than an improvised one.