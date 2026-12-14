"""camera monitoring upgrade

Revision ID: 002_camera_monitoring_upgrade
Revises: 001_initial_schema
Create Date: 2026-12-11 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "002_camera_monitoring_upgrade"
down_revision: Union[str, None] = "001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "nvrs" in tables:
        nvr_cols = {c["name"] for c in inspector.get_columns("nvrs")}
        if "scheme" not in nvr_cols:
            op.add_column("nvrs", sa.Column("scheme", sa.String(length=10), nullable=False, server_default="http"))
        if "protocol" not in nvr_cols:
            op.add_column("nvrs", sa.Column("protocol", sa.String(length=16), nullable=False, server_default="auto"))
        if "model" not in nvr_cols:
            op.add_column("nvrs", sa.Column("model", sa.String(length=100), nullable=True))
        if "total_channels" not in nvr_cols:
            op.add_column("nvrs", sa.Column("total_channels", sa.Integer(), nullable=False, server_default="32"))
        if "used_protocol" not in nvr_cols:
            op.add_column("nvrs", sa.Column("used_protocol", sa.String(length=16), nullable=True))
        if "last_camera_scan_at" not in nvr_cols:
            op.add_column("nvrs", sa.Column("last_camera_scan_at", sa.DateTime(timezone=True), nullable=True))
        if "last_scan_latency_ms" not in nvr_cols:
            op.add_column("nvrs", sa.Column("last_scan_latency_ms", sa.Integer(), nullable=True))
        if "last_camera_error" not in nvr_cols:
            op.add_column("nvrs", sa.Column("last_camera_error", sa.String(length=500), nullable=True))

    if "cameras" in tables:
        cam_cols = {c["name"] for c in inspector.get_columns("cameras")}
        if "vendor" not in cam_cols:
            op.add_column("cameras", sa.Column("vendor", sa.String(length=100), nullable=True))
        if "raw_state" not in cam_cols:
            op.add_column("cameras", sa.Column("raw_state", sa.String(length=50), nullable=True))

    if "camera_scan_histories" not in tables:
        op.create_table(
            "camera_scan_histories",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("scan_type", sa.String(length=20), nullable=False, server_default="all"),
            sa.Column("nvr_id", sa.Integer(), nullable=True),
            sa.Column("scanned_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            sa.Column("duration_ms", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("has_issues", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("nvr_total", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("nvr_online", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("nvr_offline", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cameras_online", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cameras_offline", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cameras_warning", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cameras_inactive", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("snapshot", sa.JSON(), nullable=False, server_default="[]"),
            sa.ForeignKeyConstraint(["nvr_id"], ["nvrs.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_camera_scan_histories_scan_type", "camera_scan_histories", ["scan_type"])
        op.create_index("ix_camera_scan_histories_nvr_id", "camera_scan_histories", ["nvr_id"])
        op.create_index("ix_camera_scan_histories_scanned_at", "camera_scan_histories", ["scanned_at"])
        op.create_index("ix_camera_scan_histories_has_issues", "camera_scan_histories", ["has_issues"])


def downgrade() -> None:
    op.drop_table("camera_scan_histories")
