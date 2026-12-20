"""Add Module 2 evidence router, inventory, import jobs, normalized records, and rejected rows.

Revision ID: 0002_evidence_router
Revises: 0001_initial_foundation
Create Date: 2026-12-20 00:00:00+00:00

NOTE: Additive migration only. Does NOT alter any Member 1 foundation tables.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0002_evidence_router"
down_revision: Union[str, Sequence[str], None] = "0001_initial_foundation"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "evidence_import_jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("external_ref", sa.String(length=64), nullable=True),
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("confirmed_by_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("confirmed_by_label", sa.String(length=150), nullable=False),
        sa.Column("confirmation_notes", sa.Text(), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("column_mapping", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'queued'"),
            nullable=False,
        ),
        sa.Column(
            "selected_file_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("files_processed", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("files_pending", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("rows_read", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("rows_accepted", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("rows_rejected", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("retry_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "errors",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "warnings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "file_results",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'completed_with_errors', 'failed')",
            name=op.f("ck_evidence_import_jobs_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["cases.id"],
            name=op.f("fk_evidence_import_jobs_case_id_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["confirmed_by_user_id"],
            ["users.id"],
            name=op.f("fk_evidence_import_jobs_confirmed_by_user_id_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evidence_import_jobs")),
        sa.UniqueConstraint("external_ref", name=op.f("uq_evidence_import_jobs_external_ref")),
    )
    op.create_index(
        op.f("ix_evidence_import_jobs_case_id"), "evidence_import_jobs", ["case_id"], unique=False
    )
    op.create_index(
        op.f("ix_evidence_import_jobs_confirmed_by_user_id"),
        "evidence_import_jobs",
        ["confirmed_by_user_id"],
        unique=False,
    )
    op.create_index(
        "uq_evidence_import_jobs_case_idempotency",
        "evidence_import_jobs",
        ["case_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    op.create_table(
        "evidence_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("external_ref", sa.String(length=64), nullable=True),
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("uploaded_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("import_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source_type", sa.String(length=24), nullable=False),
        sa.Column("original_filename", sa.String(length=512), nullable=False),
        sa.Column("source_relative_path", sa.Text(), nullable=True),
        sa.Column("source_path", sa.Text(), nullable=True),
        sa.Column("stored_original_path", sa.Text(), nullable=True),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("file_hash_sha256", sa.String(length=64), nullable=False),
        sa.Column("detected_format", sa.String(length=64), nullable=False),
        sa.Column("evidence_category", sa.String(length=64), nullable=False),
        sa.Column("parser_name", sa.String(length=64), nullable=False),
        sa.Column("parser_version", sa.String(length=32), nullable=False),
        sa.Column("processing_status", sa.String(length=32), nullable=False),
        sa.Column("extracted_record_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("rows_read", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("rows_accepted", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("rows_rejected", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("column_mapping", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "warnings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "errors",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "summary_metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("duplicate_of_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "ingested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "source_type IN ('folder_import', 'direct_upload')",
            name=op.f("ck_evidence_records_source_type_valid"),
        ),
        sa.CheckConstraint(
            "processing_status IN ('success', 'partial', 'failed', 'unsupported')",
            name=op.f("ck_evidence_records_processing_status_valid"),
        ),
        sa.CheckConstraint(
            "file_size_bytes >= 0",
            name=op.f("ck_evidence_records_file_size_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["cases.id"],
            name=op.f("fk_evidence_records_case_id_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["duplicate_of_id"],
            ["evidence_records.id"],
            name=op.f("fk_evidence_records_duplicate_of_id_evidence_records"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["import_job_id"],
            ["evidence_import_jobs.id"],
            name=op.f("fk_evidence_records_import_job_id_evidence_import_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["users.id"],
            name=op.f("fk_evidence_records_uploaded_by_users"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evidence_records")),
        sa.UniqueConstraint("external_ref", name=op.f("uq_evidence_records_external_ref")),
        sa.UniqueConstraint(
            "case_id",
            "file_hash_sha256",
            "parser_version",
            name="uq_evidence_records_case_hash_parser",
        ),
    )
    op.create_index(op.f("ix_evidence_records_case_id"), "evidence_records", ["case_id"], unique=False)
    op.create_index(
        op.f("ix_evidence_records_file_hash_sha256"),
        "evidence_records",
        ["file_hash_sha256"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_records_evidence_category"),
        "evidence_records",
        ["evidence_category"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_records_uploaded_by"), "evidence_records", ["uploaded_by"], unique=False
    )
    op.create_index(
        op.f("ix_evidence_records_import_job_id"),
        "evidence_records",
        ["import_job_id"],
        unique=False,
    )

    op.create_table(
        "evidence_inventory_items",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("external_ref", sa.String(length=64), nullable=True),
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scan_id", sa.String(length=64), nullable=False),
        sa.Column("filename", sa.String(length=512), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("source_path", sa.Text(), nullable=False),
        sa.Column("extension", sa.String(length=32), server_default=sa.text("''"), nullable=False),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("file_hash_sha256", sa.String(length=64), nullable=False),
        sa.Column("detected_format", sa.String(length=64), nullable=False),
        sa.Column("evidence_category", sa.String(length=64), nullable=False),
        sa.Column("scan_status", sa.String(length=32), nullable=False),
        sa.Column("duplicate_status", sa.String(length=32), nullable=False),
        sa.Column("duplicate_of_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "import_status",
            sa.String(length=32),
            server_default=sa.text("'pending_confirmation'"),
            nullable=False,
        ),
        sa.Column("evidence_record_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "scan_notes",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "scanned_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "file_size_bytes >= 0",
            name=op.f("ck_evidence_inventory_items_file_size_non_negative"),
        ),
        sa.CheckConstraint(
            "scan_status IN ('ready', 'unsupported', 'corrupted')",
            name=op.f("ck_evidence_inventory_items_scan_status_valid"),
        ),
        sa.CheckConstraint(
            "duplicate_status IN ('unique', 'duplicate')",
            name=op.f("ck_evidence_inventory_items_duplicate_status_valid"),
        ),
        sa.CheckConstraint(
            "import_status IN ('pending_confirmation', 'queued', 'imported', 'failed', 'rejected', 'unavailable')",
            name=op.f("ck_evidence_inventory_items_import_status_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["cases.id"],
            name=op.f("fk_evidence_inventory_items_case_id_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["duplicate_of_id"],
            ["evidence_inventory_items.id"],
            name=op.f("fk_evidence_inventory_items_duplicate_of_id_evidence_inventory_items"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["evidence_record_id"],
            ["evidence_records.id"],
            name=op.f("fk_evidence_inventory_items_evidence_record_id_evidence_records"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evidence_inventory_items")),
        sa.UniqueConstraint("external_ref", name=op.f("uq_evidence_inventory_items_external_ref")),
        sa.UniqueConstraint(
            "case_id",
            "relative_path",
            "file_hash_sha256",
            name="uq_evidence_inventory_items_case_path_hash",
        ),
    )
    op.create_index(
        op.f("ix_evidence_inventory_items_case_id"),
        "evidence_inventory_items",
        ["case_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_inventory_items_scan_id"),
        "evidence_inventory_items",
        ["scan_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_inventory_items_file_hash_sha256"),
        "evidence_inventory_items",
        ["file_hash_sha256"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_inventory_items_evidence_category"),
        "evidence_inventory_items",
        ["evidence_category"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_inventory_items_evidence_record_id"),
        "evidence_inventory_items",
        ["evidence_record_id"],
        unique=False,
    )
    op.create_index(
        "ix_evidence_inventory_case_filters",
        "evidence_inventory_items",
        ["case_id", "evidence_category", "scan_status", "duplicate_status"],
        unique=False,
    )

    op.create_table(
        "evidence_normalized_records",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evidence_record_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("import_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("record_type", sa.String(length=64), nullable=False),
        sa.Column("source_file", sa.Text(), nullable=False),
        sa.Column("source_sheet", sa.String(length=255), nullable=True),
        sa.Column("source_row", sa.Integer(), nullable=True),
        sa.Column("source_page", sa.Integer(), nullable=True),
        sa.Column("source_sha256", sa.String(length=64), nullable=False),
        sa.Column("record_hash_sha256", sa.String(length=64), nullable=False),
        sa.Column("event_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("is_valid", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "validation_warnings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["cases.id"],
            name=op.f("fk_evidence_normalized_records_case_id_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["evidence_record_id"],
            ["evidence_records.id"],
            name=op.f("fk_evidence_normalized_records_evidence_record_id_evidence_records"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["import_job_id"],
            ["evidence_import_jobs.id"],
            name=op.f("fk_evidence_normalized_records_import_job_id_evidence_import_jobs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evidence_normalized_records")),
        sa.UniqueConstraint(
            "evidence_record_id",
            "record_type",
            "source_sheet",
            "source_page",
            "source_row",
            name="uq_evidence_normalized_records_norm_source_loc",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(
        op.f("ix_evidence_normalized_records_case_id"),
        "evidence_normalized_records",
        ["case_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_normalized_records_evidence_record_id"),
        "evidence_normalized_records",
        ["evidence_record_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_normalized_records_import_job_id"),
        "evidence_normalized_records",
        ["import_job_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_normalized_records_record_type"),
        "evidence_normalized_records",
        ["record_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_normalized_records_record_hash_sha256"),
        "evidence_normalized_records",
        ["record_hash_sha256"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_normalized_records_event_timestamp"),
        "evidence_normalized_records",
        ["event_timestamp"],
        unique=False,
    )
    op.create_index(
        "ix_evidence_norm_case_type_ts",
        "evidence_normalized_records",
        ["case_id", "record_type", "event_timestamp"],
        unique=False,
    )

    op.create_table(
        "evidence_rejected_rows",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evidence_record_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("import_job_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("record_type", sa.String(length=64), nullable=False),
        sa.Column("source_file", sa.Text(), nullable=False),
        sa.Column("source_sheet", sa.String(length=255), nullable=True),
        sa.Column("source_row", sa.Integer(), nullable=True),
        sa.Column("source_page", sa.Integer(), nullable=True),
        sa.Column("source_sha256", sa.String(length=64), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=False),
        sa.Column(
            "raw_payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["case_id"],
            ["cases.id"],
            name=op.f("fk_evidence_rejected_rows_case_id_cases"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["evidence_record_id"],
            ["evidence_records.id"],
            name=op.f("fk_evidence_rejected_rows_evidence_record_id_evidence_records"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["import_job_id"],
            ["evidence_import_jobs.id"],
            name=op.f("fk_evidence_rejected_rows_import_job_id_evidence_import_jobs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evidence_rejected_rows")),
        sa.UniqueConstraint(
            "evidence_record_id",
            "source_sheet",
            "source_page",
            "source_row",
            "error_code",
            name="uq_evidence_rejected_rows_rejected_source_err",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(
        op.f("ix_evidence_rejected_rows_case_id"), "evidence_rejected_rows", ["case_id"], unique=False
    )
    op.create_index(
        op.f("ix_evidence_rejected_rows_evidence_record_id"),
        "evidence_rejected_rows",
        ["evidence_record_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_rejected_rows_import_job_id"),
        "evidence_rejected_rows",
        ["import_job_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_rejected_rows_record_type"),
        "evidence_rejected_rows",
        ["record_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evidence_rejected_rows_error_code"),
        "evidence_rejected_rows",
        ["error_code"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_table("evidence_rejected_rows")
    op.drop_table("evidence_normalized_records")
    op.drop_table("evidence_inventory_items")
    op.drop_table("evidence_records")
    op.drop_table("evidence_import_jobs")
