"""24-hour rollback service for low-frequency enterprise policy audit events."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, JsonValue, TypeAdapter, ValidationError
from sqlmodel import Session, col, select

from app.authz.deps import OrgAdminRequired
from app.authz.principal import Principal
from app.domains.audit.models import AuditEvent
from app.domains.audit.schemas import AuditRollbackPublic
from app.domains.audit.service import record_audit
from app.domains.base import utc_now
from app.domains.drafting import update_settings as upd_svc
from app.domains.org.service import lock_org
from app.domains.review import policy as pol_svc

PolicyRestorer = Callable[
    [Session, Principal, dict[str, JsonValue]],
    tuple[dict[str, JsonValue], dict[str, JsonValue]],
]
_RESTORERS: dict[str, PolicyRestorer] = {}


def register_policy_restorer(action: str, restorer: PolicyRestorer) -> None:
    """Register a domain-owned rollback handler without reversing domain import direction."""
    _RESTORERS[action] = restorer


ROLLBACKABLE_ACTIONS: frozenset[str] = frozenset(
    {
        "approval_policy.saved",
        "capacity.settings_updated",
        "collab.settings_updated",
        "update_settings.updated",
    }
)
ROLLBACK_WINDOW = timedelta(hours=24)


def _pick[T: BaseModel](model: type[T], raw: dict[str, JsonValue]) -> T:
    return model.model_validate({k: raw[k] for k in model.model_fields if k in raw})


def _restore(
    s: Session, p: Principal, action: str, before: dict[str, JsonValue]
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    if action in _RESTORERS:
        return _RESTORERS[action](s, p, before)
    if action == "approval_policy.saved":
        prev = pol_svc.read_policy(s, p.org_id).model_dump(
            mode="json", include=set(pol_svc.PolicyInput.model_fields)
        )
        t = _pick(pol_svc.PolicyInput, before)
        pol_svc.save_policy(s, p, t, commit=False, allow_historical_categories=True)
        return prev, t.model_dump(mode="json")
    if action == "collab.settings_updated":
        from app.domains.collab import settings as collab_svc

        cur = collab_svc.read_collab_settings(p, s)
        prev = {
            "visibility_mode": cur.visibility_mode.value,
            "approval_mode": cur.approval_mode.value,
        }
        col_in = _pick(collab_svc.CollabSettingsInput, before)
        collab_svc.save_collab_settings(p, s, col_in)
        return prev, col_in.model_dump(mode="json")
    upd_keys = set(upd_svc.UpdateSettingsInput.model_fields) | {"next_reminder_at"}
    prev = upd_svc.read_update_settings(s, p.org_id).model_dump(
        mode="json", include=upd_keys
    )
    u = _pick(upd_svc.UpdateSettingsInput, before)
    raw_next = before.get("next_reminder_at")
    restored_next = (
        TypeAdapter(datetime | None).validate_python(raw_next)
        if "next_reminder_at" in before
        else upd_svc._UNSET
    )
    saved = upd_svc.save_update_settings(
        s, p, u, commit=False, next_reminder_at=restored_next
    )
    return prev, saved.model_dump(mode="json", include=upd_keys)


def rollback_policy_event(
    session: Session, principal: Principal, event_id: UUID
) -> AuditRollbackPublic:
    """Restore the `before` snapshot of an enterprise policy audit event within 24h."""
    if not principal.is_org_admin or principal.user_id is None:
        raise OrgAdminRequired()
    lock_org(session, principal.org_id)
    ev = session.exec(
        select(AuditEvent).where(
            AuditEvent.org_id == principal.org_id, AuditEvent.id == event_id
        )
    ).one_or_none()
    if ev is None:
        raise HTTPException(status_code=404, detail="audit_event_not_found")
    before = ev.details.get("before")
    if ev.action not in ROLLBACKABLE_ACTIONS or not isinstance(before, dict):
        raise HTTPException(status_code=422, detail="not_rollbackable")
    created = (
        ev.created_at if ev.created_at.tzinfo else ev.created_at.replace(tzinfo=UTC)
    )
    if utc_now() - created > ROLLBACK_WINDOW:
        raise HTTPException(status_code=409, detail="rollback_window_expired")
    if session.exec(
        select(AuditEvent.id).where(
            AuditEvent.org_id == principal.org_id,
            AuditEvent.action == "policy.rolled_back",
            col(AuditEvent.details)["rolled_back_event_id"].astext == str(ev.id),
        )
    ).first():
        raise HTTPException(status_code=409, detail="already_rolled_back")
    try:
        previous, restored = _restore(session, principal, ev.action, before)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="not_rollbackable") from exc
    rb = record_audit(
        session,
        org_id=principal.org_id,
        actor_type=principal.actor_type,
        actor_id=str(principal.user_id),
        action="policy.rolled_back",
        target_type=ev.target_type,
        target_id=ev.target_id,
        details={
            "rolled_back_event_id": str(ev.id),
            "source_action": ev.action,
            "restored": restored,
            "previous": previous,
        },
    )
    session.commit()
    return AuditRollbackPublic(
        rollback_event_id=rb.id,
        rolled_back_event_id=ev.id,
        source_action=ev.action,
        restored=restored,
        previous=previous,
    )
