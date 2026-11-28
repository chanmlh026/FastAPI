"""Add roles and approval status while preserving existing accounts.

Revision ID: 0002_user_roles_approval
Revises: 0001_existing_schema
"""

from alembic import op
from alembic.util import CommandError
import sqlalchemy as sa

revision = "0002_user_roles_approval"
down_revision = "0001_existing_schema"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Freeze this revision's policy independently of future application enums.
    employee_role = "employee"
    approved_status = "approved"
    pending_status = "pending"
    roles = (employee_role, "admin")
    approval_statuses = (pending_status, approved_status, "rejected")
    op.add_column(
        "users",
        sa.Column(
            "role",
            sa.String(length=max(map(len, roles))),
            nullable=False,
            server_default=employee_role,
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "approval_status",
            sa.String(length=max(map(len, approval_statuses))),
            nullable=False,
            server_default=approved_status,
        ),
    )
    op.create_check_constraint("ck_users_role", "users", sa.column("role").in_(roles))
    op.create_check_constraint(
        "ck_users_approval_status",
        "users",
        sa.column("approval_status").in_(approval_statuses),
    )
    # PostgreSQL holds the ALTER TABLE lock until the migration transaction commits.
    # Existing rows retain approved; subsequent inserts see only the pending default.
    op.alter_column("users", "approval_status", server_default=pending_status)


def downgrade() -> None:
    raise CommandError(
        "Role/approval downgrade is disabled: account state must be preserved."
    )
