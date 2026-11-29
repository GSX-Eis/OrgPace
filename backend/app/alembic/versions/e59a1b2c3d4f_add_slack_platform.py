"""Add slack platform to IM tables and bot_session.

Revision ID: e59a1b2c3d4f
Revises: e58a1b2c3d4f
Create Date: 2026-11-29 12:15:00.000000
"""

from alembic import op

revision = "e59a1b2c3d4f"
down_revision = "e58a1b2c3d4f"
branch_labels = None
depends_on = None

OLD = "'telegram', 'feishu', 'wecom'"
IM_TABLES = (
    ("im_setting", "im_setting_platform_check", "'feishu', 'wecom', 'telegram'"),
    ("im_binding", "im_binding_platform_check", OLD),
    ("im_notification", "im_notification_platform_check", OLD),
    ("im_action", "im_action_platform_check", OLD),
)
BOT_OLD = f"'web', {OLD}"


def upgrade() -> None:
    for table, cname, old in IM_TABLES:
        op.drop_constraint(cname, table, type_="check")
        op.create_check_constraint(cname, table, f"platform IN ({old}, 'slack')")
    op.drop_constraint("ck_bot_session_channel", "bot_session", type_="check")
    op.create_check_constraint(
        "ck_bot_session_channel", "bot_session", f"channel IN ({BOT_OLD}, 'slack')"
    )


def downgrade() -> None:
    # Downgrade removes Slack rows and sessions before restoring narrower checks.
    for t in ("im_action", "im_notification", "im_binding", "im_event", "im_setting"):
        op.execute(f"DELETE FROM {t} WHERE platform = 'slack'")
    op.execute("DELETE FROM bot_session WHERE channel = 'slack'")
    op.drop_constraint("ck_bot_session_channel", "bot_session", type_="check")
    op.create_check_constraint(
        "ck_bot_session_channel", "bot_session", f"channel IN ({BOT_OLD})"
    )
    for table, cname, old in IM_TABLES:
        op.drop_constraint(cname, table, type_="check")
        op.create_check_constraint(cname, table, f"platform IN ({old})")
