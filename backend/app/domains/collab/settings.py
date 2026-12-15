"""Org-level collaboration visibility and approval policy settings service."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, JsonValue, StrictBool
from sqlmodel import Session, select

from app.authz.deps import OrgAdminRequired
from app.authz.principal import Principal
from app.domains.audit.rollback import register_policy_restorer
from app.domains.audit.service import record_audit
from app.domains.base import utc_now
from app.domains.capacity import models as capm
from app.domains.capacity.settings import require_enabled as require_enabled
from app.domains.collab import policy as cp
from app.domains.org.service import lock_org


class CollabSettingsInput(BaseModel):
    """Payload for updating org collaboration visibility and approval policies."""

    model_config = ConfigDict(extra="forbid")

    visibility_mode: cp.VisibilityMode
    approval_mode: cp.ApprovalMode


class CollabSettingsOut(BaseModel):
    """Serialized org collaboration policy configuration and module enabled flag."""

    model_config = ConfigDict(frozen=True, from_attributes=True)

    enabled: StrictBool = False
    visibility_mode: cp.VisibilityMode = cp.VisibilityMode.DEPARTMENT_SCOPED
    approval_mode: cp.ApprovalMode = cp.ApprovalMode.MANAGER_ROUTED


def read_collab_settings(principal: Principal, session: Session) -> CollabSettingsOut:
    """Read current org collaboration modes and enabled flag (with defaults if unset)."""
    CS = capm.CapacitySetting
    row = session.exec(select(CS).where(CS.org_id == principal.org_id)).one_or_none()
    if row is None:
        return CollabSettingsOut()
    return CollabSettingsOut(
        enabled=row.enabled,
        visibility_mode=cp.VisibilityMode(row.visibility_mode),
        approval_mode=cp.ApprovalMode(row.approval_mode),
    )


def save_collab_settings(
    principal: Principal,
    session: Session,
    body: CollabSettingsInput,
) -> CollabSettingsOut:
    """Persist visibility_mode and approval_mode for org admins without altering legacy fields."""
    if not principal.is_org_admin or principal.user_id is None:
        raise OrgAdminRequired()
    lock_org(session, principal.org_id)
    CS = capm.CapacitySetting
    row = session.exec(
        select(CS).where(CS.org_id == principal.org_id).with_for_update()
    ).one_or_none()
    before: dict[str, JsonValue] = {
        "visibility_mode": cp.VisibilityMode(row.visibility_mode).value
        if row is not None
        else cp.VisibilityMode.DEPARTMENT_SCOPED.value,
        "approval_mode": cp.ApprovalMode(row.approval_mode).value
        if row is not None
        else cp.ApprovalMode.MANAGER_ROUTED.value,
    }
    after: dict[str, JsonValue] = {
        "visibility_mode": body.visibility_mode.value,
        "approval_mode": body.approval_mode.value,
    }
    if row is None:
        row = CS(org_id=principal.org_id, updated_by_user_id=principal.user_id)
    row.visibility_mode = capm.VisibilityMode(body.visibility_mode.value)
    row.approval_mode = capm.ApprovalMode(body.approval_mode.value)
    row.updated_at = utc_now()
    row.updated_by_user_id = principal.user_id
    session.add(row)
    session.flush()
    record_audit(
        session,
        org_id=principal.org_id,
        actor_type=principal.actor_type,
        actor_id=str(principal.user_id),
        action="collab.settings_updated",
        target_type="capacity_setting",
        target_id=str(row.id),
        details={
            **after,
            "before": before,
            "after": after,
            "via": "web",
        },
    )
    return CollabSettingsOut(
        enabled=row.enabled,
        visibility_mode=cp.VisibilityMode(row.visibility_mode),
        approval_mode=cp.ApprovalMode(row.approval_mode),
    )


def _restore_collab_settings(
    session: Session, principal: Principal, before: dict[str, JsonValue]
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    cur = read_collab_settings(principal, session)
    previous: dict[str, JsonValue] = {
        "visibility_mode": cur.visibility_mode.value,
        "approval_mode": cur.approval_mode.value,
    }
    target = CollabSettingsInput.model_validate(
        {k: before[k] for k in CollabSettingsInput.model_fields if k in before}
    )
    save_collab_settings(principal, session, target)
    return previous, target.model_dump(mode="json")


register_policy_restorer("collab.settings_updated", _restore_collab_settings)
