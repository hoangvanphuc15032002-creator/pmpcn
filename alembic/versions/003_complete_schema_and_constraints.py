"""complete schema tables, check_storage column, and unique constraints

Revision ID: 003_complete_schema_and_constraints
Revises: 002_camera_monitoring_upgrade
Create Date: 2026-12-17 11:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "003_complete_schema_and_constraints"
down_revision: Union[str, None] = "002_camera_monitoring_upgrade"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_index(inspector: sa.Inspector, table_name: str, index_name: str) -> bool:
    return any(idx.get("name") == index_name for idx in inspector.get_indexes(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    # 1. Ensure nvrs.check_storage column exists (PostgreSQL & SQLite compatible BOOLEAN default)
    if "nvrs" in tables:
        nvr_cols = {c["name"] for c in inspector.get_columns("nvrs")}
        if "check_storage" not in nvr_cols:
            op.add_column(
                "nvrs",
                sa.Column(
                    "check_storage",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.text("true"),
                ),
            )

    # 2. Ensure cameras table exists on fresh Alembic-managed PostgreSQL deployments
    if "cameras" not in tables:
        op.create_table(
            "cameras",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("nvr_id", sa.Integer(), nullable=False),
            sa.Column("channel_no", sa.Integer(), nullable=False),
            sa.Column("slot_idx", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("name", sa.String(length=100), nullable=False, server_default=""),
            sa.Column("ip", sa.String(length=45), nullable=False, server_default=""),
            sa.Column("device_type", sa.String(length=100), nullable=True),
            sa.Column("vendor", sa.String(length=100), nullable=True),
            sa.Column("serial_no", sa.String(length=100), nullable=True),
            sa.Column("mac", sa.String(length=30), nullable=True),
            sa.Column("http_port", sa.Integer(), nullable=False, server_default="80"),
            sa.Column("rtsp_port", sa.Integer(), nullable=False, server_default="554"),
            sa.Column("status", sa.String(length=20), nullable=False, server_default="UNASSIGNED"),
            sa.Column("raw_state", sa.String(length=50), nullable=True),
            sa.Column("is_online", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.ForeignKeyConstraint(["nvr_id"], ["nvrs.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_cameras_nvr_id", "cameras", ["nvr_id"])
        op.create_index("ix_cameras_channel_no", "cameras", ["channel_no"])
        op.create_index("ix_cameras_ip", "cameras", ["ip"])
        op.create_index("ix_cameras_status", "cameras", ["status"])
        tables.add("cameras")

    # 3. Ensure shift_inspections table exists
    if "shift_inspections" not in tables:
        op.create_table(
            "shift_inspections",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("inspection_date", sa.Date(), nullable=False),
            sa.Column("shift_type", sa.String(length=20), nullable=False),
            sa.Column("shift_label", sa.String(length=50), nullable=False),
            sa.Column("shift_duration_hours", sa.Float(), nullable=False),
            sa.Column("nvr_id", sa.Integer(), nullable=False),
            sa.Column("nvr_name", sa.String(length=100), nullable=False),
            sa.Column("nvr_ip", sa.String(length=45), nullable=False),
            sa.Column("inspector_name", sa.String(length=100), nullable=True),
            sa.Column("total_bytes", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("used_bytes", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("free_bytes", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("burn_rate_gb_per_hour", sa.Float(), nullable=False, server_default="0"),
            sa.Column("required_gb_for_shift", sa.Float(), nullable=False, server_default="0"),
            sa.Column("is_sufficient", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("shortfall_gb", sa.Float(), nullable=False, server_default="0"),
            sa.Column("estimated_hours_remaining", sa.Float(), nullable=False, server_default="0"),
            sa.Column("status", sa.String(length=30), nullable=False, server_default="SAFE"),
            sa.Column("telegram_sent", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("telegram_sent_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("notes", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.ForeignKeyConstraint(["nvr_id"], ["nvrs.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_shift_inspections_inspection_date", "shift_inspections", ["inspection_date"])
        op.create_index("ix_shift_inspections_shift_type", "shift_inspections", ["shift_type"])
        op.create_index("ix_shift_inspections_nvr_id", "shift_inspections", ["nvr_id"])
        op.create_index("ix_shift_inspections_is_sufficient", "shift_inspections", ["is_sufficient"])
        op.create_index("ix_shift_inspections_status", "shift_inspections", ["status"])
        tables.add("shift_inspections")

    # 4. Ensure system_settings table exists
    if "system_settings" not in tables:
        op.create_table(
            "system_settings",
            sa.Column("key", sa.String(length=100), nullable=False),
            sa.Column("value", sa.Text(), nullable=False),
            sa.Column("description", sa.String(length=255), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.PrimaryKeyConstraint("key"),
        )
        op.create_index("ix_system_settings_key", "system_settings", ["key"])
        tables.add("system_settings")

    # Refresh inspector after creating tables
    inspector = sa.inspect(bind)

    # 5. Unique integrity indexes to prevent race-condition duplicates
    if "nvrs" in tables and not _has_index(inspector, "nvrs", "uq_nvrs_ip_port"):
        op.create_index("uq_nvrs_ip_port", "nvrs", ["ip", "port"], unique=True)
    if "cameras" in tables and not _has_index(inspector, "cameras", "uq_cameras_nvr_channel"):
        op.create_index("uq_cameras_nvr_channel", "cameras", ["nvr_id", "channel_no"], unique=True)
    if "shift_inspections" in tables and not _has_index(inspector, "shift_inspections", "uq_shift_date_type_nvr"):
        op.create_index(
            "uq_shift_date_type_nvr",
            "shift_inspections",
            ["inspection_date", "shift_type", "nvr_id"],
            unique=True,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "shift_inspections" in tables and _has_index(inspector, "shift_inspections", "uq_shift_date_type_nvr"):
        op.drop_index("uq_shift_date_type_nvr", table_name="shift_inspections")
    if "cameras" in tables and _has_index(inspector, "cameras", "uq_cameras_nvr_channel"):
        op.drop_index("uq_cameras_nvr_channel", table_name="cameras")
    if "nvrs" in tables and _has_index(inspector, "nvrs", "uq_nvrs_ip_port"):
        op.drop_index("uq_nvrs_ip_port", table_name="nvrs")
