"""Baseline: existing customers and users, without seed data.

Revision ID: 0001_existing_schema
Revises: none
"""

from alembic import op
from alembic.util import CommandError
import sqlalchemy as sa

revision = "0001_existing_schema"
down_revision = None
branch_labels = None
depends_on = None


def baseline_metadata() -> sa.MetaData:
    metadata = sa.MetaData()
    # Historical schema values are frozen here, independent of future model changes.
    sa.Table(
        "customers",
        metadata,
        sa.Column("customer_id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.PrimaryKeyConstraint("customer_id"),
    )
    users = sa.Table(
        "users",
        metadata,
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    sa.Index("uq_users_email_lower", sa.func.lower(users.c.email), unique=True)
    return metadata


def upgrade() -> None:
    if set(sa.inspect(op.get_bind()).get_table_names()) - {"alembic_version"}:
        raise CommandError(
            "Baseline upgrade requires an empty public schema. "
            "Verify existing schemas and use baseline stamp for onboarding."
        )
    baseline_metadata().create_all(bind=op.get_bind(), checkfirst=False)


def downgrade() -> None:
    raise CommandError(
        "Baseline downgrade is disabled: existing data must be preserved."
    )
