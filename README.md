# AirBreda

AirBreda predicts NO₂ at the A27/Breda interchange from live traffic. It collects hourly NO₂ readings from Luchtmeetnet station **NL10240** (Breda-Tilburgseweg) and traffic flows from four **NDW** measurement sites at the same interchange, stores them on AWS, and serves the real readings next to a regression model's prediction on a dashboard.

Built for the System Design & Cloud Platforms elective at Breda University of Applied Sciences.

- **Architecture Design Document (ADRs, diagrams, costs):** <https://andrii-123.github.io/sd-cp-elective/>
- **Live dashboard:** <http://13.60.181.137:8000>

## How it works

```
Luchtmeetnet API ──hourly──▶ air-ingest ──INSERT──▶ RDS PostgreSQL (sensor_readings)
                                                          │
NDW Open Data ───hourly──▶ traffic-ingest ──CSV──▶ S3 (ndw/YYYY-MM-DD/HH-site.csv)
                                                          │
                       dashboard (FastAPI + model.pkl) ◀──┘──▶ /  /site/{id}  /health
```

Three Docker containers run on one EC2 VM (`eu-north-1`), on a shared Docker network. Only the dashboard is exposed (port 8000).

| Container | Code | Does |
|-----------|------|------|
| `air-ingest` | `ingest_air.py` | Fetches NO₂ hourly; stale or null readings are **flagged and kept** (`is_flagged = TRUE`) |
| `traffic-ingest` | `ingest_traffic.py`, `getTrafficReadings.py` | Downloads the NDW feed hourly; `speed = -1` rows are **logged and dropped**; uploads one CSV per site to S3 |
| `dashboard` | `dashboard.py`, `predict.py`, `model.pkl` | Serves the API and the dashboard page; predicts NO₂ with the trained model |

All three log structured JSON to stdout (`docker logs <container>`).

## NDW sites

All four are at the same A27/Breda interchange, next to NL10240.

| Site ID | NDW measurement site | Location |
|---------|----------------------|----------|
| `hrl` | `RWS01_MONIBAS_0271hrl0063ra` | A27 mainline, direction 1 |
| `hrr` | `RWS01_MONIBAS_0271hrr0063ra` | A27 mainline, direction 2 |
| `vwd` | `RWS01_MONIBAS_0270vwd0063ra` | Entry slip road (leaving Breda) |
| `vwa` | `RWS01_MONIBAS_0270vwa0063ra` | Exit slip road (entering Breda) |

## API

| Endpoint | Returns |
|----------|---------|
| `GET /site/{site_id}` | Real NO₂, the site's traffic intensity, predicted NO₂ and exceedance risk (0–1), and the NDW measurement time |
| `GET /health` | Last successful fetch and bad-data count for Luchtmeetnet and NDW |
| `GET /` | Dashboard page: actual NO₂, predicted NO₂, total traffic, per-site table |

Example `/site/hrl` response:

```json
{"site_id": "hrl", "no2_ug_m3": 21.13, "intensity_veh_per_hr": 2400,
 "no2_exceedance_risk": 0.759, "no2_ug_m3_predicted": 30.72, "timestamp": "2026-11-28T09:23:00Z"}
```

## The model

A linear regression: `NO₂ ~ total traffic of all four sites + hour of day (UTC)`, trained on 28 hourly rows collected by the pipeline itself. The exceedance risk is a sigmoid on the predicted NO₂, centred on 25 µg/m³ (WHO 24-hour guideline). Details and limitations: [ADR-006](docs/adr/0006-ml-serving-architecture.md).

## Repository layout

```
├── ingest_air.py              # NO₂ ingestion service (+ /health)
├── ingest_traffic.py          # NDW ingestion service (+ /health)
├── getTrafficReadings.py      # NDW download and XML parsing
├── getNO2Readings.py          # standalone check: latest NO₂ for NL10240
├── dashboard.py               # FastAPI app: /, /site/{id}, /health
├── predict.py                 # loads model.pkl, returns prediction + risk
├── build_training_data.py     # joins RDS NO₂ with S3 traffic -> training_data.csv
├── train_model.py             # trains model.pkl, prints metrics, saves the plot
├── training_data.csv          # the data the current model was trained on
├── model.pkl                  # the trained model (baked into the dashboard image)
├── Dockerfile                 # air-ingest image
├── Dockerfile.traffic         # traffic-ingest image
├── Dockerfile.dashboard       # dashboard image
├── requirements.txt           # dashboard dependencies, exported from uv.lock
├── pyproject.toml / uv.lock   # local development environment (uv)
├── tests/                     # data quality and model tests
└── docs/                      # Architecture Design Document (GitHub Pages)
```

## Running it

### Configuration

Copy `.env.example` to `.env` and fill in the database connection (`DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`) and `AWS_DEFAULT_REGION=eu-north-1`. On a laptop, also add AWS access keys for S3. On the VM, S3 access comes from the instance's IAM role, so no keys go in `.env` there. `.env` is git-ignored and must never be committed.

### Local development

```bash
uv sync
uv run pytest tests/
```

Rebuild the training data and retrain the model:

```bash
uv run python build_training_data.py
uv run python train_model.py
```

Run the dashboard locally against the real RDS and S3:

```bash
uv run uvicorn dashboard:app --port 8080
```

Open <http://localhost:8080>. `/health` reports `degraded` locally, because the ingestion containers only run on the VM.

After adding a package, regenerate the dashboard's requirements:

```bash
uv export --format requirements-txt --no-dev --no-hashes --no-emit-project -o requirements.txt
```

### Deploying to the VM

Copy the files (from the repo folder on your laptop):

```bash
scp -i ~/.ssh/airbreda-key.pem ingest_air.py ingest_traffic.py getTrafficReadings.py dashboard.py predict.py model.pkl requirements.txt Dockerfile Dockerfile.traffic Dockerfile.dashboard ec2-user@<vm-ip>:~/airbreda/
```

Build and run on the VM (`~/airbreda`, with its own `.env`):

```bash
docker network create airbreda
docker build -t airbreda-air .
docker build -t airbreda-traffic -f Dockerfile.traffic .
docker build -t airbreda-dashboard -f Dockerfile.dashboard .
docker run -d --name air-ingest --restart unless-stopped --network airbreda --env-file .env airbreda-air
docker run -d --name traffic-ingest --restart unless-stopped --network airbreda --env-file .env airbreda-traffic
docker run -d --name dashboard --restart unless-stopped --network airbreda --env-file .env -p 8000:8000 airbreda-dashboard
```

The VM (`t3.micro`, 1 GB RAM) needs swap to build the dashboard image; see [ADR-005](docs/adr/0005-compute-deployment-strategy.md).

Check:

```bash
docker ps
curl localhost:8000/health
curl localhost:8000/site/hrl
```