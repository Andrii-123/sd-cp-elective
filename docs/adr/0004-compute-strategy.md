# ADR-004: Compute Strategy

**Date:** 2026-11-28

## Context

Until Day 3, both ingestion containers ran on my laptop with `docker run -d --restart unless-stopped`. That only worked while the laptop stayed on and awake, which is not acceptable for a feed like NDW, where missed data cannot be re-fetched.

Workload: two small containers, one HTTP request per hour each, a few KB of output per hour. Both are long-running services (an hourly loop plus a Flask `/health` endpoint), not run-once scripts. RDS and S3 are already in `eu-north-1`.

## Decision

Run both containers on a single **EC2 `t3.micro` VM** (Amazon Linux 2023, Docker) in `eu-north-1`, in the same default VPC as RDS.

- **Access to S3:** IAM instance role `airbreda-ec2-role` (`AmazonS3FullAccess`, to be narrowed on Day 4). No AWS access keys on the VM.
- **Access to RDS:** the RDS security group allows port 5432 from the VM's security group. The database password is in `.env` on the VM (`chmod 600`), passed with `--env-file`.
- **Scheduling:** the services schedule themselves (hourly loop). `--restart unless-stopped` plus `systemctl enable docker` restarts them after a crash or reboot. No cron.

**Deviations from the lab guide:**
- **No cron.** The images are long-running services, so a cron job would start one more never-ending container every hour. Keeping the services also keeps `/health` and the in-memory bad-data counters for Day 4/5 monitoring.
- **Existing bucket reused.** `airbreda-ndw-data` stays in `eu-north-1` instead of a new bucket in `eu-west-1`. That keeps the VM, RDS and S3 in one region, as ADR-003 assumes, and avoids cross-region transfer.

## Consequences

**Easier:** the same `docker run` commands as on the laptop; nothing new to learn beyond SSH and the VM itself; ingestion runs 24/7 without my laptop.

**Harder:** I own the OS: updates, Docker installation and SSH key management. One VM in one availability zone is a single point of failure. Nothing scales automatically, and the 1 GB of RAM is shared by both containers.

## Checkpoint Questions

### 1. Why a VM over a managed container service?

- **Lowest step from what already worked.** The containers already ran with `docker run` on my laptop. On a VM the commands are identical. A managed service (ECS Fargate, App Runner) would add an image registry (ECR), task definitions, task roles and log configuration on top.
- **Fits long-running services.** A VM runs the services with their `/health` endpoints as they are. Fargate charges for every hour a task runs, so always-on services don't become cheaper there.
- **Learning goal of the lab.** IaaS makes the responsibilities visible that managed services hide: OS, container runtime, network rules, credentials.

### 2. Monthly cost at current size

On-demand prices in `eu-north-1`, 730 hours per month:

| Item | Unit price | Per month |
|------|-----------|-----------|
| EC2 `t3.micro` | $0.0108 / hour | $7.88 |
| EBS gp3, 8 GB | ≈ $0.08 / GB-month | ≈ $0.65 |
| Public IPv4 address | $0.005 / hour | $3.65 |
| **Total** | | **≈ $12.20** |

On my account this is currently paid from the AWS Free plan credits. The ≈ $8/month VM figure in ADR-003 covers compute only; with disk and IPv4 the real figure per VM is ≈ $12.

### 3. What if AirBreda grew to 50 corridors, ingested every 5 minutes?

That is 200 NDW sites (4 per corridor) and 12 runs per hour, about 57,600 site files per day.

**Switch to ECS on Fargate, triggered by EventBridge Scheduler every 5 minutes**, with run-once containers:
- Each run starts a fresh container, downloads the NDW file once, processes all sites and exits. No OS to patch, no VM to keep alive, and a failed run doesn't affect the next one.
- The existing Docker images are reused; only the entry point changes from an hourly loop to a single run.
- `/health` and the in-memory counters don't work for run-once tasks, so they move to CloudWatch metrics and alarms.

**Code changes needed regardless of platform:**
- `extract_measurements` currently re-parses the whole NDW file once per site. With 200 sites, the file must be parsed once per run, collecting all sites in one pass.
- The S3 key `ndw/YYYY-MM-DD/HH-site.csv` is per hour, so 5-minute runs would overwrite each other. The key needs the minute: `HH-MM-site.csv`.
- Luchtmeetnet still publishes hourly, so air ingestion stays hourly.

**Not Kubernetes (EKS):** the control plane alone costs about $73/month before any workload, and the operational overhead is not justified for scheduled batch jobs.

### 4. Operational concern I had not anticipated

The database firewall only allowed my laptop. On Day 1 I opened the RDS security group to my own IP address. The VM has a different IP, so it would have been blocked. I added a rule that allows the VM's security group instead of a specific IP. That way the rule still works if the VM's IP changes. Lesson: when you move a service to another machine, any access rule that names the old machine has to be updated too.

### 5. Why the Redis queue from ADR-002 was dropped, and what brings it back

**Dropped:** each data stream has exactly one destination (air → RDS, traffic → S3) and no other process consumes the readings, so there is nothing to decouple. On the VM, Redis would be one more service to run, monitor and configure for persistence on a 1 GB machine; without persistence it loses unread messages on every restart. The direct writes are already idempotent (`ON CONFLICT DO NOTHING`, one S3 key per site per hour).

**Brings it back:**
- **A second consumer** of the readings, e.g. ML inference or an anomaly detector that must react to each reading independently of the database writer.
- **Ingestion outgrowing one VM**, e.g. the 50-corridor scenario above, where several workers process sites in parallel and need a shared work queue.
- **Buffering during database outages**, if losing delivery while RDS is unavailable becomes unacceptable.

It would come back as **SQS** (managed, durable), not self-hosted Redis.