# SchoolSync: Schema Registry & Clean-Table Service

A multi-tenant FastAPI + PostgreSQL 16 service that validates AI-suggested table schemas against raw JSON rows (`raw_records`), manages immutable schema versions, materializes typed clean tables at bulk speed, checks join safety before reporting, and supports zero-downtime version activation and rollback.

## Prerequisites

- Python 3.11+
- PostgreSQL 16 (running locally or accessible via connection URL — **no Docker required**)
- Two empty PostgreSQL databases: one for the service (`DATABASE_URL`) and one for database integration tests (`TEST_DATABASE_URL`)

## Quick Start

1. **Configure environment variables** (copy `.env.example` to `.env`, never commit `.env`):
   ```bash
   cp .env.example .env
   # Edit .env with your DATABASE_URL, TEST_DATABASE_URL, and BASE_URL
   ```

2. **Install dependencies, run migrations, seed Term 1 data, and start the server:**
   ```bash
   make setup
   make migrate
   make seed
   make run
   ```
   The API starts on `http://localhost:8000` (health check at `GET /healthz`).

   > **Windows note (if `make` is not installed):** Run `.venv\Scripts\python.exe -m pip install -e ".[dev]" -r tests/public/requirements.txt`, `.venv\Scripts\alembic.exe upgrade head`, `.venv\Scripts\python.exe seed/load_seed.py`, `.venv\Scripts\uvicorn.exe schoolsync.main:app --port 8000`, and `.venv\Scripts\python.exe scripts/run_tests.py`.

## Running Tests

```bash
make test
```

`make test` runs all three test suites in order via `scripts/run_tests.py`:
1. **Unit tests** (`tests/unit/`, 78 tests) — pure Python casting, all 8 checks, and version diffing with no database.
2. **Integration tests** (`tests/integration/`, 7 tests) — against `TEST_DATABASE_URL`, covering hostile SQL-injection column names, cross-tenant isolation across every endpoint, duplicate-ID build accounting, join validation, and concurrent zero-downtime activation/rollback with row-loss and totals checks.
3. **Public API tests** (`tests/public/`, 22 tests) — against `BASE_URL` (auto-starts a local Uvicorn process if one is not already running).

### Full Term 1 → Term 2 Verification Cycle
```bash
make migrate
make seed
make test                                  # Runs unit + integration + Term 1 public tests
.venv/bin/python seed/load_seed.py --term 2
make test                                  # Runs unit + integration + Term 2 public tests
```

## Architecture & Code Layout

```text
src/schoolsync/
├── config.py                  # Environment settings & tenants.json loader
├── main.py                    # FastAPI app, lifespan (pool + worker), RFC 9457 error handlers
├── domain/                    # Pure Python business rules (no DB / no FastAPI imports)
│   ├── models.py              # Enums, ColumnSpec, CheckResult, SampleRow
│   ├── casting.py             # Trimming, empty_values, strict type/date parsers, leading zeros
│   ├── checks.py              # Single-pass evaluator for all 8 checks + decision logic
│   └── versioning.py          # Canonical schema hashing, ChangeType diffing, approval overrides
├── db/                        # PostgreSQL persistence & bulk execution
│   ├── pool.py                # psycopg_pool.ConnectionPool wrapper
│   ├── identifiers.py         # Closed allowlist validation + psycopg.sql.Identifier quoting
│   ├── repository.py          # Transactional metadata CRUD + advisory-locked versioning
│   ├── builder.py             # Streaming COPY builder, atomic pointer swaps, cursor paging, activate/rollback
│   └── joins.py               # Single set-based SQL join safety analysis
└── api/                       # HTTP boundary
    ├── deps.py                # Single-point X-Api-Key auth & 401/404 tenant isolation
    ├── problems.py            # RFC 9457 application/problem+json responses
    ├── logging_utils.py       # Structured JSON request logging (request_id + tenant_id)
    ├── schemas.py             # Pydantic v2 request validation
    └── routes/                # suggestions.py, versions.py, builds.py, joins.py
migrations/                    # Alembic migrations (works cleanly on an empty database)
```

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | *(required)* | PostgreSQL connection URL for the service and migrations |
| `TEST_DATABASE_URL` | *(required for integration tests)* | Isolated PostgreSQL database for `tests/integration` |
| `BASE_URL` | `http://localhost:8000` | Target URL for `tests/public` |
| `TENANTS_FILE` | `seed/tenants.json` | JSON file mapping `X-Api-Key` values to tenant IDs |
| `BUILD_WORKERS` | `4` | Max concurrent background build threads |
| `LOG_LEVEL` | `INFO` | JSON logging level |

## Design Decisions

See [ADR.md](ADR.md) for the one-page Architecture Decision Record covering clean-table layout, SQL-injection safety, bulk build performance, background workers, zero-downtime version switching, and scaling to 50+ tenants and 10× file sizes.
