from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlmodel import Field, SQLModel

from app.domains.base import tenant_fk, utc_now
from app.domains.chat_runtime.models import (
    ChatAttachment as ChatAttachment,
)
from app.domains.chat_runtime.models import (
    ConversationMessage as ConversationMessage,
)


class BotSetting(SQLModel, table=True):
    __tablename__ = "bot_setting"
    __table_args__ = (
        CheckConstraint("retention_days BETWEEN 0 AND 30"),
        CheckConstraint("length(question_guide) <= 4000"),
    )
    org_id: UUID = Field(primary_key=True, foreign_key="organization.id")
    question_guide: str = ""
    retention_days: int = 0


class BotSession(SQLModel, table=True):
    __tablename__ = "bot_session"
    __table_args__ = (
        UniqueConstraint("org_id", "id"),
        tenant_fk("employee_id", "employee"),
        tenant_fk("pending_question_id", "pending_question"),
        ForeignKeyConstraint(
            ["org_id", "goal_id"],
            ["collab_goal.org_id", "collab_goal.id"],
            name="fk_bot_session_goal",
            ondelete="SET NULL (goal_id)",
        ),
        CheckConstraint(
            "channel IN ('web', 'telegram', 'feishu', 'wecom', 'slack')",
            name="ck_bot_session_channel",
        ),
        CheckConstraint("turn_count >= 0"),
        Index("ix_bot_session_employee", "org_id", "employee_id"),
        Index("ix_bot_session_lease", "org_id", "lease_until"),
        Index("ix_bot_session_org_emp_goal", "org_id", "employee_id", "goal_id"),
    )
    id: UUID = Field(default_factory=uuid4, primary_key=True)
    org_id: UUID = Field(foreign_key="organization.id", index=True)
    employee_id: UUID
    goal_id: UUID | None = None
    channel: Literal["web", "telegram", "feishu", "wecom", "slack"] = Field(
        default="web", sa_type=String
    )
    external_chat_id: str | None = None
    bot_identity: str | None = None
    pending_question_id: UUID | None = None
    started_at: datetime = Field(
        default_factory=utc_now, sa_type=DateTime(timezone=True)
    )
    last_activity_at: datetime = Field(
        default_factory=utc_now, sa_type=DateTime(timezone=True)
    )
    state_ciphertext: str | None = Field(default=None, repr=False)
    turn_count: int = 0
    request_ids: list[UUID] = Field(default_factory=list, sa_type=ARRAY(Uuid))
    lease_until: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))


class BotMessage(ConversationMessage, table=True):
    __tablename__ = "bot_message"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "session_id"],
            ["bot_session.org_id", "bot_session.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("role IN ('user', 'assistant')"),
        Index("ix_bot_message_session_time", "org_id", "session_id", "created_at"),
    )


class BotAttachment(ChatAttachment, table=True):
    __tablename__ = "bot_attachment"
    __table_args__ = (
        ForeignKeyConstraint(
            ["org_id", "session_id"],
            ["bot_session.org_id", "bot_session.id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("kind IN ('image', 'file')"),
        CheckConstraint("size > 0"),
        Index("ix_bot_attachment_session_time", "org_id", "session_id", "created_at"),
    )
