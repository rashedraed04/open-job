"""make company_id nullable for session-uploaded companies

Session-uploaded company lists are never persisted to the shared ``companies``
table, so delivery logs and sandbox outbox rows must be able to reference a
custom company with no database id.  This migration enforces that guarantee on
deployments created before (or independently of) the ORM change.

Revision ID: f1a2b3c4d5e6
Revises: c3d4e5f6a7b8
Create Date: 2026-11-30 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, Sequence[str], None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = ("delivery_logs", "sandbox_outbox")


def upgrade() -> None:
    # batch mode keeps SQLite (table rebuild) and PostgreSQL (ALTER COLUMN)
    # both working from the same migration.
    for table in _TABLES:
        with op.batch_alter_table(table) as batch_op:
            batch_op.alter_column(
                "company_id",
                existing_type=sa.Integer(),
                existing_nullable=True,
                nullable=True,
            )


def downgrade() -> None:
    # Downgrading requires every row to reference a real company; rows created
    # from a session upload have no company id and will block this operation.
    for table in _TABLES:
        with op.batch_alter_table(table) as batch_op:
            batch_op.alter_column(
                "company_id",
                existing_type=sa.Integer(),
                existing_nullable=True,
                nullable=False,
            )
