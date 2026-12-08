import uuid
from calendar import monthrange
from collections.abc import Callable
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import DateTime, Enum, ForeignKeyConstraint
from sqlmodel import Field, Session, SQLModel


def utc_now() -> datetime:
    return datetime.now(UTC)


type SetupSyncHook = Callable[[Session, uuid.UUID, uuid.UUID | None], None]
_setup_sync_hook: SetupSyncHook | None = None


def register_setup_sync_hook(hook: SetupSyncHook) -> None:
    global _setup_sync_hook
    _setup_sync_hook = hook


def sync_setup_completion(
    session: Session, org_id: uuid.UUID, actor_user_id: uuid.UUID | None
) -> None:
    if _setup_sync_hook is not None:
        _setup_sync_hook(session, org_id, actor_user_id)


def months_before(now: datetime, months: int) -> datetime:
    year, month = divmod(now.year * 12 + now.month - 1 - months, 12)
    month += 1
    return now.replace(
        year=year, month=month, day=min(now.day, monthrange(year, month)[1])
    )


def enum_type(enum: type[StrEnum]) -> Enum:
    return Enum(
        enum,
        native_enum=False,
        create_constraint=True,
        values_callable=lambda members: [member.value for member in members],
    )


def tenant_fk(column: str, table: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(["org_id", column], [f"{table}.org_id", f"{table}.id"])


class Record(SQLModel):
    id: uuid.UUID = Field(default_factory=uuid.uuid7, primary_key=True)
    created_at: datetime = Field(
        default_factory=utc_now, sa_type=DateTime(timezone=True)
    )


class TenantRecord(Record):
    org_id: uuid.UUID = Field(foreign_key="organization.id", index=True)
