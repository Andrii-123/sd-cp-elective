# ADR-002: Messaging Architecture

**Date:** 2026-11-27

## Context

On Day 1, each ingestion service wrote straight to storage: `ingest_air.py` inserted into RDS, and `ingest_traffic.py` uploaded CSVs to S3. Every future consumer of a reading — an ML inference service, an anomaly detector — would have to be wired into the ingestion code itself. If the database is unavailable at the moment of ingestion, that reading is only logged as `fetch_failed` and lost.

Volumes are very small: one air reading and four traffic files per hour. Everything runs on a single laptop with Docker. Both services apply data quality rules at ingestion time (see Q4).

## Decision

Place a message broker between the ingestion services and their consumers, following the Producer → Broker → Consumer pattern:

- Run **Redis** (`redis:7-alpine`) as a third container next to `air-ingest` and `traffic-ingest`, all on a shared Docker Compose network (`airbreda`).
- Both ingestion services publish each reading as a JSON message onto a Redis list named `readings` (`RPUSH`):
  - `ingest_air.py`: one message per NO₂ reading, e.g. `{"station_id": "NL10240", "timestamp": "...", "component": "NO2", "value": 18.4}`.
  - `ingest_traffic.py`: one message per NDW site (hrl, hrr, vwd, vwa).
- The existing writes to RDS and S3 stay in place alongside publishing. Raw NDW CSVs always go directly to S3, so raw storage does not depend on the broker.
- Consumers (a database writer, later ML inference) read from the list independently of the producers.

## Consequences

**Easier:** adding a consumer without changing the ingestion code; producers don't need to know who is listening; readings can be inspected in one place (`LRANGE readings 0 -1`).

**Harder:** one more container to run and keep alive; the message format becomes a contract between producers and consumers; consumers must handle duplicates (the database writer already does, via `ON CONFLICT DO NOTHING`).

**Superseded on Day 3:** the deployment moves to a single VM with two scheduled containers and one consumer (the database). At that scale the broker adds operational overhead without a benefit, so the services write directly to RDS and S3 and Redis is removed. A broker is reintroduced once ingestion has more than one consumer — and then as a managed service (SQS), not Redis (see Q2).

## Checkpoint Questions

### 1. Why a queue/topic instead of direct database writes?

With direct writes, the ingestion code has to know every consumer. Adding the ML model would mean changing `ingest_air.py`, and a failure in any consumer would affect ingestion. With a broker in between, the ingestion services only publish readings; each consumer reads them independently. New consumers, like an anomaly detector, can be added without touching the producers.

### 2. Which messaging service and why?

**Redis**, running as a single container in Docker Compose.

- **Zero cloud setup:** one container, no accounts, no IAM, no cost.
- **Fits the stage:** everything runs on one laptop, so a local broker is the fastest way to decouple producers from consumers.
- **Simple queue semantics:** a Redis list behaves like a queue — producers `RPUSH`, consumers read with `LRANGE` or take with `LPOP`.

Rejected for now:
- **SQS (+ SNS for fan-out):** the production choice — managed, durable (messages kept up to 14 days, replicated across availability zones) and ~$0.40 per million requests. It needs cloud setup that adds nothing while everything runs locally.
- **Azure Service Bus:** the rest of the stack runs on AWS.
- **Kinesis:** built for high-volume streaming, far beyond our needs.

### 3. What happens to readings if the message broker goes down?

- **Unread messages in the list are lost** if the Redis container stops, because Redis keeps data in memory and persistence (AOF/RDB) is not enabled in this setup.
- **New readings cannot be published** while Redis is unreachable. The producers should catch the error, log it at ERROR level and continue, instead of crashing.
- **Storage is not affected:** the direct writes to RDS and the raw CSV uploads to S3 still happen, so no data is lost — only delivery to consumers is interrupted.
- Missed air readings can also be re-fetched from Luchtmeetnet, which keeps its history. NDW's live feed cannot be re-fetched, which is another reason raw NDW files go directly to S3.
- In production, SQS removes most of this risk: messages are stored durably until processed.

### 4. Why is Luchtmeetnet bad data flagged and kept, while NDW bad data is dropped?

**Luchtmeetnet:** the data is an hourly time series, and one missing hour breaks rolling averages and model features. A stale or null value is also not necessarily wrong (NO₂ can genuinely stay stable for a few hours), and the stale check is only a heuristic. Flagging keeps the time series complete and lets each consumer decide whether to use, exclude or interpolate the value.

**NDW:** `speed = -1` is a sentinel meaning "no valid measurement", usually because no vehicles passed. It is not a real speed, and storing it would corrupt any average speed calculation. Only the speed row is dropped; the flow row for the same lane is kept.

**If I started over**, I would apply the same rule to both: keep everything at the raw layer and flag bad values, then filter during processing. Dropping `-1` rows contradicts [ADR-001](0001-initial-data-storage.md), which says S3 keeps raw data exactly as it was received. Once dropped, the information is gone, even though a `-1` speed together with a flow of 0 is itself useful: it shows the lane was empty.

**Limitation:** the "more than 10 bad readings within an hour" threshold can never trigger for Luchtmeetnet, because hourly polling produces at most one reading per hour. A meaningful rule for air quality would be, for example, more than 3 bad readings within 24 hours.