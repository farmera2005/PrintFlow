"""more than one account, and a second factor on each

PrintFlow was one admin with a password. Three things change.

An account can carry a TOTP secret — encrypted at rest with the same key
integration credentials use, because anybody who can read it can produce that
account's codes forever — and a list of recovery codes, hashed, because they
are passwords.

`totp_last_counter` is the replay defence: a six-digit code stays valid for up
to ninety seconds, so the step it belonged to is remembered and refused.

`session_epoch` rides in the session cookie. Bumping it stops every cookie
minted before the bump being accepted, which is what makes changing a password
— or having somebody else reset it — mean anything while a stolen one is still
in its window.

Revision ID: 0029_accounts_and_two_factor
Revises: 0028_push_subscriptions
Create Date: 2026-12-14
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = '0029_accounts_and_two_factor'
down_revision = '0028_push_subscriptions'
branch_labels = None
depends_on = None

JSON_TYPE = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), 'postgresql')


def upgrade() -> None:
    op.add_column('users', sa.Column('totp_secret', sa.LargeBinary(), nullable=True))
    op.add_column(
        'users', sa.Column('totp_enabled_at', sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column('users', sa.Column('totp_last_counter', sa.BigInteger(), nullable=True))
    op.add_column(
        'users',
        sa.Column('recovery_codes', JSON_TYPE, nullable=False, server_default='[]'),
    )
    # Starts at zero for every account that already exists, so nobody is
    # signed out by the upgrade itself.
    op.add_column(
        'users', sa.Column('session_epoch', sa.Integer(), nullable=False, server_default='0')
    )


def downgrade() -> None:
    op.drop_column('users', 'session_epoch')
    op.drop_column('users', 'recovery_codes')
    op.drop_column('users', 'totp_last_counter')
    op.drop_column('users', 'totp_enabled_at')
    op.drop_column('users', 'totp_secret')
