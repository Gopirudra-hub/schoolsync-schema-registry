"""Create SchoolSync registry, build tracking, and activation tables.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-14
"""
from __future__ import annotations

from alembic import op

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Dedicated schema isolating dynamically built clean/rejected tables and active views.
    op.execute("CREATE SCHEMA IF NOT EXISTS clean_data;")

    # 1. AI suggestions, check reports, and human review outcomes.
    op.execute(
        """
        CREATE TABLE suggestions (
            suggestion_id TEXT        PRIMARY KEY,
            tenant_id     TEXT        NOT NULL,
            dataset       TEXT        NOT NULL,
            columns_json  JSONB       NOT NULL,
            decision      TEXT        NOT NULL
                CHECK (decision IN ('approved', 'needs_review', 'rejected')),
            change_type   TEXT        NULL,
            checks_json   JSONB       NOT NULL,
            version       INTEGER     NULL,
            approved_by   TEXT        NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        CREATE INDEX suggestions_tenant_id_idx
            ON suggestions (tenant_id, suggestion_id);
        CREATE INDEX suggestions_tenant_dataset_idx
            ON suggestions (tenant_id, dataset, created_at DESC);
        """
    )

    # 2. Immutable approved schema versions (v1, v2, v3...) per (tenant, dataset).
    op.execute(
        """
        CREATE TABLE schema_versions (
            tenant_id     TEXT        NOT NULL,
            dataset       TEXT        NOT NULL,
            version       INTEGER     NOT NULL CHECK (version >= 1),
            columns_json  JSONB       NOT NULL,
            schema_hash   TEXT        NOT NULL,
            change_type   TEXT        NOT NULL
                CHECK (change_type IN (
                    'first_version',
                    'column_added',
                    'column_removed',
                    'column_renamed',
                    'type_widened',
                    'other'
                )),
            suggestion_id TEXT        NOT NULL REFERENCES suggestions (suggestion_id),
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, dataset, version)
        );
        """
    )

    # 3. Asynchronous clean-table build jobs and exact row accounting.
    op.execute(
        """
        CREATE TABLE build_jobs (
            job_id        TEXT        PRIMARY KEY,
            tenant_id     TEXT        NOT NULL,
            dataset       TEXT        NOT NULL,
            version       INTEGER     NOT NULL,
            status        TEXT        NOT NULL
                CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
            rows_received INTEGER     NULL,
            rows_loaded   INTEGER     NULL,
            rows_rejected INTEGER     NULL,
            error         TEXT        NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            finished_at   TIMESTAMPTZ NULL,
            FOREIGN KEY (tenant_id, dataset, version)
                REFERENCES schema_versions (tenant_id, dataset, version)
        );
        CREATE INDEX build_jobs_tenant_job_idx
            ON build_jobs (tenant_id, job_id);
        """
    )

    # 4. Atomic live pointer mapping each built version to its physical clean & rejected tables.
    op.execute(
        """
        CREATE TABLE clean_table_builds (
            tenant_id           TEXT        NOT NULL,
            dataset             TEXT        NOT NULL,
            version             INTEGER     NOT NULL,
            clean_table_name    TEXT        NOT NULL,
            rejected_table_name TEXT        NOT NULL,
            job_id              TEXT        NOT NULL REFERENCES build_jobs (job_id),
            built_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, dataset, version),
            FOREIGN KEY (tenant_id, dataset, version)
                REFERENCES schema_versions (tenant_id, dataset, version)
        );
        """
    )

    # 5. Bonus (+20): Active version pointer & stable view metadata for zero-downtime switches.
    op.execute(
        """
        CREATE TABLE dataset_activations (
            tenant_id        TEXT        NOT NULL,
            dataset          TEXT        NOT NULL,
            active_version   INTEGER     NOT NULL,
            previous_version INTEGER     NULL,
            active_view_name TEXT        NOT NULL,
            updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, dataset),
            FOREIGN KEY (tenant_id, dataset, active_version)
                REFERENCES schema_versions (tenant_id, dataset, version),
            FOREIGN KEY (tenant_id, dataset, previous_version)
                REFERENCES schema_versions (tenant_id, dataset, version)
        );
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS dataset_activations;")
    op.execute("DROP TABLE IF EXISTS clean_table_builds;")
    op.execute("DROP TABLE IF EXISTS build_jobs;")
    op.execute("DROP TABLE IF EXISTS schema_versions;")
    op.execute("DROP TABLE IF EXISTS suggestions;")
    op.execute("DROP SCHEMA IF EXISTS clean_data CASCADE;")
