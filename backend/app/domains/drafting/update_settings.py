from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains.audit.rollback import register_policy_restorer
from app.domains.audit.service import record_audit
from app.domains.base import months_before as months_before
from app.domains.base import utc_now
from app.domains.drafting.models import UpdateSetting
from app.domains.org.models import Organization
from app.domains.org.service import lock_org
from app.domains.source.schedule import add_period


class UpdateSettingsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reminder_schedule: Literal["quarterly", "yearly", "off"] = "quarterly"
    stale_after_months: int = Field(default=24, ge=6, le=120)


class UpdateSettingsPublic(UpdateSettingsInput):
    next_reminder_at: datetime | None
    updated_at: datetime | None


def read_update_settings(session: Session, org_id: UUID) -> UpdateSettingsPublic:
    org, setting = session.exec(
        select(Organization, UpdateSetting)
        .outerjoin(UpdateSetting, col(UpdateSetting.org_id) == Organization.id)
        .where(Organization.id == org_id)
    ).one()
    if setting:
        return UpdateSettingsPublic.model_validate(setting, from_attributes=True)
    return UpdateSettingsPublic(
        next_reminder_at=add_period(org.created_at, "quarterly"), updated_at=None
    )


_UNSET: object = object()


def save_update_settings(
    session: Session,
    principal: Principal,
    body: UpdateSettingsInput,
    *,
    commit: bool = True,
    next_reminder_at: datetime | None | object = _UNSET,
) -> UpdateSettingsPublic:
    lock_org(session, principal.org_id)
    old = read_update_settings(session, principal.org_id)
    target_next = (
        None
        if body.reminder_schedule == "off"
        else old.next_reminder_at
        if body.reminder_schedule == old.reminder_schedule
        else next_reminder_at
        if isinstance(next_reminder_at, datetime)
        else add_period(utc_now(), body.reminder_schedule)
    )
    if (
        body.model_dump()
        != old.model_dump(include=set(UpdateSettingsInput.model_fields))
        or target_next != old.next_reminder_at
    ):
        setting = session.get(UpdateSetting, principal.org_id) or UpdateSetting(
            org_id=principal.org_id
        )
        setting.stale_after_months = body.stale_after_months
        setting.reminder_schedule = body.reminder_schedule
        setting.next_reminder_at = target_next
        setting.updated_by_user_id = principal.user_id
        setting.updated_at = utc_now()
        session.add(setting)
        record_audit(
            session,
            org_id=principal.org_id,
            actor_type=principal.actor_type,
            actor_id=str(principal.user_id),
            action="update_settings.updated",
            target_type="update_setting",
            target_id=str(principal.org_id),
            details={
                "before": old.model_dump(mode="json"),
                "after": body.model_dump(mode="json"),
            },
        )
    if commit:
        session.commit()
    else:
        session.flush()
    return read_update_settings(session, principal.org_id)


def _restore_update_settings(
    session: Session, principal: Principal, before: dict[str, JsonValue]
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    keys = set(UpdateSettingsInput.model_fields) | {"next_reminder_at"}
    previous = read_update_settings(session, principal.org_id).model_dump(
        mode="json", include=keys
    )
    target = UpdateSettingsInput.model_validate(
        {k: before[k] for k in UpdateSettingsInput.model_fields if k in before}
    )
    restored_next = (
        TypeAdapter(datetime | None).validate_python(before.get("next_reminder_at"))
        if "next_reminder_at" in before
        else _UNSET
    )
    saved = save_update_settings(
        session, principal, target, commit=False, next_reminder_at=restored_next
    )
    return previous, saved.model_dump(mode="json", include=keys)


register_policy_restorer("update_settings.updated", _restore_update_settings)
