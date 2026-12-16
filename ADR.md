# Architecture Decision Record (ADR): SchoolSync

## High-Level Flow

```text
Client (X-Api-Key)
  └─▶ FastAPI API Layer (require_tenant 401/404 · JSON logs · Problem JSON)
        ├─▶ Pure Domain Layer (casting, 8 checks, schema hash & diff — no DB)
        └─▶ PostgreSQL 16 Layer
              ├─ public:     raw_records (read-only), suggestions, schema_versions,
              │              build_jobs, clean_table_builds, dataset_activations
              └─ clean_data: tbl_<hash>_v<n>_<tag> (typed rows),
                             rej_<hash>_v<n>_<tag> (rejected audit),
                             act_<hash> (active view)
```

---

## 1. Clean-Table Layout & SQL-Injection Safety
- **Choice:** Store each built version's physical objects inside the `clean_data` schema with server-generated names, tracked by `clean_table_builds`:
  - `tbl_<hash>_v<n>_<tag>` — Clean typed table (e.g. `clean_data.tbl_a1b2c3d4e5f6_v1_99f182a0`)
  - `rej_<hash>_v<n>_<tag>` — Rejected values & `duplicate_id` audit table for that same build
  - `act_<hash>` — One stable Postgres `VIEW` per `(tenant, dataset)` pointing to the currently active version (Bonus)
  - *Naming parts:* `<hash>` = 12-char SHA-256 of `tenant:dataset` (stays well under Postgres's 63-char limit and prevents SQL injection); `v<n>` = version number so `v1` and `v2` coexist; `<tag>` = random 8-char build ID so rebuilds run off to the side before swapping the pointer.
  - Clean columns use **only** the fixed 19-word `Meaning` enum (`student_id`, `marks`, `date`, …), quoted via `psycopg.sql.Identifier`. Raw spreadsheet headers (`source_name`) never enter SQL DDL.
- **Decided against:** Using raw client names in `CREATE TABLE` (SQL-injection risk and PostgreSQL's 63-char name limit), or storing clean rows in one shared JSONB table (loses native SQL types and slows down joins and numeric sums).
- **At 50 schools / 10× scale:** Isolate each tenant into its own Postgres schema (`tenant_<id>`), drop superseded rebuild tables asynchronously after pointer swap, and partition large tables (`attendance`) by date.

## 2. Fast Bulk Builds (`< 60s` for 250k Rows)
- **Choice:** Stream `raw_records` in 10,000-row batches via a server-side cursor, validate/cast with our pure Python `domain/casting.py` functions, and stream rows into staging tables using PostgreSQL `COPY ... FROM STDIN`. Build indexes on the staging tables first, then swap pointers atomically in `clean_table_builds`.
- **Decided against:** Row-by-row ORM/`INSERT` loops (too slow for 250k rows), or duplicating all strict date/leading-zero rules in PL/pgSQL (risks logic drift between suggestion checks and builds).
- **At 50 schools / 10× scale:** Run chunked parallel build workers and use `UNLOGGED` staging tables or partitioned `ATTACH PARTITION` swaps.

## 3. Background Jobs & Concurrency Control
- **Choice:** Run builds on an in-process `ThreadPoolExecutor` owned by FastAPI's `lifespan`, with durable job state in `build_jobs`. Serialize version numbering and live pointer swaps per `(tenant, dataset)` using PostgreSQL `pg_advisory_xact_lock`.
- **Decided against:** External brokers (Redis/Celery/RabbitMQ), since the service must run with only Python and PostgreSQL (no Docker).
- **At 50 schools / 10× scale:** Replace the in-process thread pool with a durable PostgreSQL `SKIP LOCKED` worker queue (or Temporal) in separate worker processes so API restarts never interrupt builds.

## 4. Zero-Downtime Activation & Rollback (Bonus)
- **Choice:** `POST /activate` builds the target version off to the side, verifies (a) zero rows lost vs. the active version and (b) identical `SUM(col::numeric)` on shared rows for every shared numeric column, then atomically updates `dataset_activations` and refreshes the companion view. `GET /rows` runs inside a single `REPEATABLE READ READ ONLY` transaction so readers never fail or mix versions.
- **Decided against:** Relying only on `CREATE OR REPLACE VIEW`, because PostgreSQL rejects view replacement whenever a column widens type (e.g., Term 2 `marks BIGINT → NUMERIC`) or a column is dropped.
- **At 50 schools / 10× scale:** Keep immutable version tables + atomic pointer swaps, and route dashboard `GET /rows` reads to Postgres read replicas.

## 5. Multi-Tenant Isolation & Errors
- **Choice:** Enforce `X-Api-Key` authentication and tenant path matching in one shared FastAPI dependency (`require_tenant`), returning `401` on bad keys and `404` on cross-tenant access (never `403`). Every DB query filters by `tenant_id`. Global exception handlers return RFC 9457 `application/problem+json` with structured JSON logs (`request_id`, `tenant_id`).
- **Decided against:** Hand-checking tenant ownership inside every individual route (easy to miss one endpoint and leak data).
- **At 50 schools / 10× scale:** Add PostgreSQL Row-Level Security (`SET LOCAL app.tenant_id`) as defense-in-depth alongside `require_tenant`.
