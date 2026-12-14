"""the browsers that have agreed to be told

A device, not a person. A browser makes a key pair when somebody allows
notifications and hands over the public half with an endpoint at its own push
service; these three columns together are the device, and everything sent to
it is encrypted to that key.

The endpoint is unique because a push service already mints one per
subscription — so a browser signing up twice updates its row rather than
earning two copies of every notification.

Revision ID: 0028_push_subscriptions
Revises: 0027_order_notes_and_flags
Create Date: 2026-12-14
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = '0028_push_subscriptions'
down_revision = '0027_order_notes_and_flags'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'push_subscriptions',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column('endpoint', sa.Text(), nullable=False),
        sa.Column('p256dh', sa.Text(), nullable=False),
        sa.Column('auth', sa.Text(), nullable=False),
        sa.Column('label', sa.Text(), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column('last_sent_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error', sa.Text(), nullable=True),
        sa.Column('failures', sa.Integer(), nullable=False, server_default='0'),
    )
    # Unique rather than merely indexed: re-subscribing must update the device
    # that is already here, not add a second one that gets notified in step
    # with the first.
    #
    # Named explicitly rather than left to `unique=True` on the column, because
    # the name is what a later migration would have to drop it by, and an
    # auto-generated one differs between backends.
    op.create_index(
        'uq_push_subscriptions_endpoint', 'push_subscriptions', ['endpoint'], unique=True
    )


def downgrade() -> None:
    op.drop_index('uq_push_subscriptions_endpoint', table_name='push_subscriptions')
    op.drop_table('push_subscriptions')
