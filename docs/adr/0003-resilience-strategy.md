# ADR-003: Resilience Strategy

**Date:** 2026-11-27

## Context

All AirBreda resources run in a single AWS region, `eu-north-1` (Stockholm). The December 2021 `us-east-1` outage showed that a single region is a single point of failure: if it goes down, the whole application goes down.

AirBreda is an air quality dashboard. Data updates hourly, there are no paying customers, and nobody depends on it in an emergency. After an outage, Luchtmeetnet history can be re-fetched, but NDW's live feed cannot, so traffic data missed during an outage is lost permanently.

## Decision

- **SLO (Service Level Objective):** the `/site/{id}` endpoint is available **99.5%** of the time per month.
- **DR tier (Disaster Recovery tier): Warm Standby** in `eu-west-1` (Ireland), with an **RTO of 15 minutes (Recovery Time Objective)** and an **RPO of 1 hour (Recovery Point Objective)**:
  - A cross-region RDS read replica, promoted to primary on failover.
  - S3 Cross-Region Replication for the raw NDW files.
  - A small VM in `eu-west-1` with the ingestion containers already deployed, scaled up on failover.

## Consequences

**Easier:** a regional outage costs about 15 minutes of downtime, well within the error budget, and at most one hour of data (replica lag is normally seconds).

**Harder:** roughly double the infrastructure cost; failover is manual (promote the replica, point `DB_HOST` to it, switch traffic), so it needs a written runbook and a test; ingestion must not run in both regions at the same time.

**Status:** design target. Currently everything runs in `eu-north-1` without a standby.

## Checkpoint Questions

### 1. SLO for `/site/{id}`

**99.5% availability per month.** Error budget: 0.5% of a 30-day month ≈ **216 minutes (3.6 hours)**.

- **99%** (≈ 7.2 hours per month) is too loose: almost a full working day of downtime every month is noticeable for a public dashboard.
- **99.9%** (≈ 43 minutes per month) would require surviving a regional outage with almost no downtime, which means Active-Active. That is not justified for non-critical data that updates hourly.

A 4–5 hour regional outage would exceed one month's budget. For a dashboard like AirBreda that is acceptable as a rare event.

### 2. DR tier and why

| Tier | RTO | RPO | Fit for AirBreda |
|------|-----|-----|------------------|
| Backup & Restore | Hours (manual rebuild) | Up to 24 h (daily snapshot) | One outage burns the whole monthly budget, and up to 24 h of NDW data is lost permanently |
| Pilot Light | ~30–60 min (start VM, deploy containers) | Minutes (replica) | Data is safe, but recovery is slower and the standby stack is untested until it is needed |
| **Warm Standby** | **~15 min** | **≤ 1 h** | **Chosen** |
| Active-Active | Near zero | Near zero | Requires multi-region writes; far more expensive (see Q3) |

**Warm Standby** is the cheapest tier that keeps a regional outage well inside the 99.5% error budget. At our scale, the difference from Pilot Light is only one small always-on VM (~$8/month), and in return the standby is already running and verified, which cuts recovery time roughly in half.

### 3. Cost difference to the next tier up

Approximate on-demand compute prices after the free tier (storage, I/O and data transfer extra; small at our volume):

| Component | Warm Standby (chosen) | Active-Active (next tier up) |
|-----------|----------------------|------------------------------|
| Primary database (`eu-north-1`) | RDS db.t4g.micro ≈ $12/month | Aurora PostgreSQL ≈ $50/month |
| Second-region database (`eu-west-1`) | RDS read replica db.t4g.micro ≈ $12/month | Aurora PostgreSQL ≈ $50/month |
| VMs (one per region) | 2 × t3.micro ≈ $16/month | 2 × t3.micro ≈ $16/month |
| S3 replication | < $1/month | < $1/month |
| **Total** | **≈ $40/month** | **≈ $115+/month** |

Active-Active needs both regions to accept writes. Standard RDS PostgreSQL cannot do that, so the database would have to move to Aurora (Global Database). The smallest Aurora PostgreSQL instance class is db.t4g.medium (≈ $50/month per region, based on the comparable RDS price).

**Difference: ≈ +$75 per month, about 3× the cost of Warm Standby**, to reduce recovery time from ~15 minutes to near zero. For an hourly-updated dashboard without users who depend on it, that is not worth it.