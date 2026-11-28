# ADR-005: Compute & Deployment Strategy

**Date:** 2026-11-28
**Status:** Extends [ADR-004](0004-compute-strategy.md)

## Context

Day 4 adds a third component: a dashboard (FastAPI) that serves `/site/{site_id}`, an aggregated `/health` and the human-facing page `/`, and runs the regression model from [ADR-006](0006-ml-serving-architecture.md). Unlike the ingestion services, it must be reachable from the internet, because the grader opens it directly. It needs to read RDS and S3, and to reach the internal `/health` endpoints of both ingestion containers.

The Day 3 setup had two problems for this: `air-ingest` already used the VM's port 8000 for its `/health`, and the containers ran on Docker's default network, where they cannot reach each other by name. The VM's IAM role still had `AmazonS3FullAccess`.

## Decision

Run the dashboard as a **third container on the same EC2 `t3.micro` VM**, next to `air-ingest` and `traffic-ingest`.

- **One Docker network:** all three containers run on a user-defined network `airbreda`. The dashboard reaches `http://air-ingest:8000/health` and `http://traffic-ingest:8001/health` by container name.
- **One public port:** only the dashboard publishes a VM port (`-p 8000:8000`). The ingestion containers were recreated **without** `-p`, so their `/health` endpoints are only reachable inside the Docker network. The VM security group allows port 8000 from anywhere (`0.0.0.0/0`), SSH only from my IP.
- **Running long-term:** `docker run -d --restart unless-stopped`, the same as the ingestion containers. With `systemctl enable docker`, all three start again after a crash or reboot.
- **Swap:** a 2 GB swap file (kept after reboots via `/etc/fstab`). Without it, the 1 GB VM ran out of memory while installing scikit-learn, pandas and numpy during `docker build`, and froze until it was rebooted from the console.
- **IAM narrowed:** `AmazonS3FullAccess` is replaced by an inline policy `airbreda-s3-ndw-access`:
  - `s3:ListBucket` on `arn:aws:s3:::airbreda-ndw-data` (the dashboard lists a day's files to find the newest hour)
  - `s3:GetObject` and `s3:PutObject` on `arn:aws:s3:::airbreda-ndw-data/*` (the dashboard reads CSVs, `traffic-ingest` writes them)

**Deviations from the lab guide:**
- **`ListBucket` added.** The course's policy (Put and Get only) would have broken the dashboard: listing is a separate permission, and it applies to the bucket ARN, while Get and Put apply to the objects (`/*`).
- **`python:3.12-slim` instead of 3.11**, the same base image as both ingestion images.
- **`--no-access-log`** for uvicorn: its default request log is plain text. The dashboard writes its own JSON log line per request (`site_served`, `data_fetch_failed`, `prediction_failed`, `health_check_failed`).
- **`requirements.txt` generated from `uv.lock`** (`uv export`), so the container has exactly the library versions (scikit-learn 1.9.1) that trained `model.pkl`.
- **No local Compose run.** I tested the dashboard locally with `uvicorn` against the real RDS and S3 instead (see Q3).

## Consequences

**Easier:** one machine, the same `docker run` workflow as Day 3; only one port is exposed to the internet, and the ingestion services are less exposed than on Day 3; the VM can now only list, read and write files in one bucket, instead of doing anything in S3.

**Harder:** all three services share 1 GB of RAM, and building the ML image needs swap and pausing the ingestion containers; a deploy means `docker rm` and `docker run`, with a short downtime; recreating the ingestion containers resets their in-memory `bad_data_count` and deletes their log history (I saved the logs to files first).

## Checkpoint Questions

### 1. Why a third container on the same VM, and what would change my mind?

The dashboard is small: a few requests per page view, one model with three coefficients and no state of its own. Putting it on the existing VM costs nothing extra (≈ $12/month stays ≈ $12/month), reuses the same deployment commands, and keeps all three services next to each other on one private network. A managed service (App Runner, ECS Fargate) would add an image registry, task definitions, a task role and load balancer configuration for a single small container.

What would change my mind:
- **Memory.** The build already needed swap. If the running services alone exceed 1 GB, the next step is a bigger VM (`t3.small`, 2 GB), not a managed service.
- **Zero-downtime deploys or HTTPS.** A public, municipal-facing dashboard should not go down during each deploy and should use HTTPS. A managed service with a load balancer handles both.
- **Growth beyond one VM**, e.g. the 50-corridor scenario in [ADR-004](0004-compute-strategy.md), where ingestion moves to Fargate and the dashboard would follow.

### 2. How the dashboard runs long-term

`docker run -d --restart unless-stopped`, with Docker enabled at boot. After a crash, Docker restarts the container; after a VM reboot, Docker starts and brings all three containers back. This was tested by accident: the out-of-memory freeze forced a reboot from the EC2 console, and both ingestion containers came back on their own. The containers only stay down if I stop them myself with `docker stop`.

A systemd unit per container would give the same result with more configuration. Docker's restart policy is enough for three containers on one VM.

### 3. What local testing caught

I ran the dashboard on my laptop with `uvicorn` against the real RDS and S3, instead of the full Compose setup. Running both ingestion containers locally as well would have written to the same database and bucket as the VM at the same time, and the laptop has no instance role, so it would have needed my IAM user keys in its `.env`.

The local run confirmed that `/site/{id}` returns real numbers and that the page renders them. It also showed that all four sites get the same prediction, which is intended (see [ADR-006](0006-ml-serving-architecture.md)).

It did **not** catch the two problems that only exist on the VM: the port 8000 clash with `air-ingest`, and the out-of-memory freeze during `docker build`. Both were VM-specific; a Compose run on the laptop would not have caught them either.

### 4. Does this supersede ADR-004?

**It extends it.** The compute decision is unchanged: one `t3.micro` VM in `eu-north-1`, long-running containers with Docker's restart policy, no cron. What changed:
- a third container (dashboard)
- a shared Docker network; the ingestion `/health` ports are no longer published on the VM
- port 8000 open to the internet for the dashboard
- a 2 GB swap file
- the IAM role narrowed, closing the "to be narrowed on Day 4" gap from ADR-004