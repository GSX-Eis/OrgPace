"""Backfill onboarding_completed for existing organizations with model setup state.

Revision ID: e63a1b2c3d4f
Revises: e62a1b2c3d4f
"""

import sqlalchemy as sa
from alembic import op

revision = "e63a1b2c3d4f"
down_revision = "e62a1b2c3d4f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            INSERT INTO setup_step_state (
                org_id,
                step_key,
                status,
                updated_by_user_id,
                updated_at
            )
            SELECT
                org_id,
                'onboarding_completed',
                'completed',
                updated_by_user_id,
                updated_at
            FROM setup_step_state
            WHERE step_key = 'model'
              AND status IN ('completed', 'skipped')
            ON CONFLICT (org_id, step_key) DO NOTHING
            """
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text("DELETE FROM setup_step_state WHERE step_key = 'onboarding_completed'")
    )
