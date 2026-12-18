"""initial zashd schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-19
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def _is_postgres() -> bool:
    bind = op.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


def upgrade() -> None:
    is_pg = _is_postgres()
    json_type = postgresql.JSONB() if is_pg else sa.JSON()
    config_constraints = [sa.CheckConstraint("id = 1", name="zashd_config_singleton")]
    if is_pg:
        config_constraints.extend(
            [
                sa.CheckConstraint("jsonb_typeof(settings) = 'object'", name="zashd_config_settings_object"),
                sa.CheckConstraint("jsonb_typeof(backends) = 'array'", name="zashd_config_backends_array"),
            ]
        )

    op.create_table(
        "zashd_config",
        sa.Column("id", sa.SmallInteger(), primary_key=True, server_default="1", nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("revision", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("settings", json_type, nullable=False, server_default=sa.text("'{}'")),
        sa.Column("backends", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("active_uuid", sa.Text(), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_by_sub", sa.Text(), nullable=True),
        sa.Column("updated_by_name", sa.Text(), nullable=True),
        *config_constraints,
    )

    session_constraints = []
    if is_pg:
        session_constraints.append(
            sa.CheckConstraint("jsonb_typeof(groups) = 'array'", name="zashd_sessions_groups_array")
        )
    op.create_table(
        "zashd_sessions",
        sa.Column("token_hash", sa.LargeBinary(), primary_key=True, nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("username", sa.Text(), nullable=True),
        sa.Column("display_name", sa.Text(), nullable=True),
        sa.Column("email", sa.Text(), nullable=True),
        sa.Column("groups", json_type, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("csrf_hash", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("absolute_expires", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        *session_constraints,
    )
    op.create_index(
        "zashd_sessions_expiry_idx",
        "zashd_sessions",
        ["expires_at"],
        postgresql_where=sa.text("revoked_at IS NULL"),
        sqlite_where=sa.text("revoked_at IS NULL"),
    )
    op.execute("INSERT INTO zashd_config (id) VALUES (1) ON CONFLICT DO NOTHING")


def downgrade() -> None:
    op.drop_index("zashd_sessions_expiry_idx", table_name="zashd_sessions")
    op.drop_table("zashd_sessions")
    op.drop_table("zashd_config")
