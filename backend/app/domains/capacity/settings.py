from uuid import UUID

from pydantic import JsonValue
from sqlmodel import Session, select

from app.authz.deps import OrgAdminRequired
from app.authz.policies import register_org_visibility_open_checker
from app.authz.principal import Principal
from app.domains.audit.rollback import register_policy_restorer
from app.domains.base import utc_now
from app.domains.capacity.common import (
    CapacityConflict as CapacityConflict,
)
from app.domains.capacity.common import (
    CapacityForbidden as CapacityForbidden,
)
from app.domains.capacity.common import (
    CapacityNotFound as CapacityNotFound,
)
from app.domains.capacity.common import (
    audit as audit,
)
from app.domains.capacity.common import (
    require_enabled as require_enabled,
)
from app.domains.capacity.forecast import refresh_org_forecasts
from app.domains.capacity.models import CapacitySetting, VisibilityMode
from app.domains.capacity.schemas import CapacitySettingsInput, Via
from app.domains.org.service import lock_org


def is_org_visibility_open(session: Session, org_id: UUID) -> bool:
    mode = session.exec(
        select(CapacitySetting.visibility_mode).where(CapacitySetting.org_id == org_id)
    ).one_or_none()
    return mode == VisibilityMode.OPEN


register_org_visibility_open_checker(is_org_visibility_open)


def read_settings(principal: Principal, session: Session) -> CapacitySettingsInput:
    row = session.exec(
        select(CapacitySetting).where(CapacitySetting.org_id == principal.org_id)
    ).one_or_none()
    return CapacitySettingsInput.model_validate(row) if row else CapacitySettingsInput()


def save_settings(
    principal: Principal,
    session: Session,
    body: CapacitySettingsInput,
    *,
    via: Via = "web",
    client_name: str | None = None,
) -> CapacitySettingsInput:
    if not principal.is_org_admin or principal.user_id is None:
        raise OrgAdminRequired()
    lock_org(session, principal.org_id)
    row = session.exec(
        select(CapacitySetting)
        .where(CapacitySetting.org_id == principal.org_id)
        .with_for_update()
    ).one_or_none()
    was_enabled = row.enabled if row is not None else False
    before = (
        CapacitySettingsInput.model_validate(row)
        if row is not None
        else CapacitySettingsInput()
    ).model_dump(mode="json")
    after = body.model_dump(mode="json")
    if row is None:
        row = CapacitySetting(
            org_id=principal.org_id, updated_by_user_id=principal.user_id
        )
    row.enabled = body.enabled
    row.default_allocation_cap_percent = body.default_allocation_cap_percent
    row.updated_at, row.updated_by_user_id = utc_now(), principal.user_id
    session.add(row)
    session.flush()
    audit(
        principal,
        session,
        "capacity.settings_updated",
        "capacity_setting",
        row.id,
        via,
        client_name,
        {**after, "before": before, "after": after},
    )
    if row.enabled and not was_enabled:
        refresh_org_forecasts(session, principal.org_id)
    return body


def _restore_capacity_settings(
    session: Session, principal: Principal, before: dict[str, JsonValue]
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    previous = read_settings(principal, session).model_dump(mode="json")
    target = CapacitySettingsInput.model_validate(
        {k: before[k] for k in CapacitySettingsInput.model_fields if k in before}
    )
    save_settings(principal, session, target)
    return previous, target.model_dump(mode="json")


register_policy_restorer("capacity.settings_updated", _restore_capacity_settings)
