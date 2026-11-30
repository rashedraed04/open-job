"""initial_schema

Revision ID: a77a0055302f
Revises: 
Create Date: 2026-11-19 22:40:58.433158

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a77a0055302f'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # companies
    op.create_table(
        'companies',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('name', sa.String(length=255), nullable=False),
        sa.Column('email', sa.String(length=255), nullable=False),
        sa.Column('tech_stack', sa.JSON(), nullable=True),
        sa.Column('city', sa.String(length=100), nullable=True),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_companies_email'), 'companies', ['email'], unique=True)

    # suppressed_emails
    op.create_table(
        'suppressed_emails',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('email', sa.String(length=255), nullable=False),
        sa.Column('reason', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_suppressed_emails_email'), 'suppressed_emails', ['email'], unique=True)

    # campaigns
    op.create_table(
        'campaigns',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('client_ip', sa.String(length=45), nullable=False),
        sa.Column('mode', sa.String(length=10), nullable=False, server_default='sandbox'),
        sa.Column('status', sa.Enum('pending', 'running', 'completed', 'cancelled', 'failed', name='campaignstatus'), nullable=False),
        sa.Column('total', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('sent', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('failed', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )

    # delivery_logs
    op.create_table(
        'delivery_logs',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('campaign_id', sa.Integer(), sa.ForeignKey('campaigns.id'), nullable=True),
        sa.Column('company_id', sa.Integer(), sa.ForeignKey('companies.id'), nullable=True),
        sa.Column('sender_email', sa.String(length=255), nullable=False),
        sa.Column('recipient_email', sa.String(length=255), nullable=False),
        sa.Column('status', sa.Enum('sent', 'failed', 'skipped', 'suppressed', name='deliverystatus'), nullable=False),
        sa.Column('subject', sa.Text(), nullable=True),
        sa.Column('body_preview', sa.Text(), nullable=True),
        sa.Column('error_message', sa.Text(), nullable=True),
        sa.Column('idempotency_key', sa.String(length=255), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('idempotency_key')
    )
    op.create_index(op.f('ix_delivery_logs_recipient_email'), 'delivery_logs', ['recipient_email'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_delivery_logs_recipient_email'), table_name='delivery_logs')
    op.drop_table('delivery_logs')
    op.drop_table('campaigns')
    op.drop_index(op.f('ix_suppressed_emails_email'), table_name='suppressed_emails')
    op.drop_table('suppressed_emails')
    op.drop_index(op.f('ix_companies_email'), table_name='companies')
    op.drop_table('companies')
