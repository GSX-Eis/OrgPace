"""24-hour rollback service for low-frequency enterprise policy audit events."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, timedelta
from uuid import UUID

from fastapi import HTTPException
from pydantic import JsonValue, ValidationError
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains.audit.models import AuditEvent
from app.domains.audit.schemas import AuditRollbackPublic
from app.domains.audit.service import ROLLBACKABLE_ACTIONS, record_audit
from app.domains.base import utc_now
from app.domains.org.service import lock_admin_org

PolicyRestorer = Callable[
    [Session, Principal, dict[str, JsonValue]],
    tuple[dict[str, JsonValue], dict[str, JsonValue]],
]
_RESTORERS: dict[str, PolicyRestorer] = {}

_DETAIL_RESTORERS: set[str] = set()
ROLLBACK_WINDOW = timedelta(hours=24)


def register_policy_restorer(
    action: str, restorer: PolicyRestorer, *, uses_details: bool = False
) -> None:
    """Register a domain-owned rollback handler without reversing L0 import direction.

    Policy restorers receive the event's `before` snapshot; `uses_details` handlers
    receive the whole `details` payload instead.
    """
    _RESTORERS[action] = restorer
    if uses_details:
        _DETAIL_RESTORERS.add(action)


def rollback_policy_event(
    session: Session, principal: Principal, event_id: UUID
) -> AuditRollbackPublic:
    """Restore the `before` snapshot of an enterprise policy audit event within 24h."""
    lock_admin_org(session, principal)
    ev = session.exec(
        select(AuditEvent).where(
            AuditEvent.org_id == principal.org_id, AuditEvent.id == event_id
        )
    ).one_or_none()
    if ev is None:
        raise HTTPException(status_code=404, detail="审计事件不存在")
    before = ev.details if ev.action in _DETAIL_RESTORERS else ev.details.get("before")
    restorer = _RESTORERS.get(ev.action)
    if (
        ev.action not in ROLLBACKABLE_ACTIONS
        or restorer is None
        or not isinstance(before, dict)
    ):
        raise HTTPException(status_code=422, detail="该事件不支持撤回")
    created = (
        ev.created_at if ev.created_at.tzinfo else ev.created_at.replace(tzinfo=UTC)
    )
    if utc_now() - created > ROLLBACK_WINDOW:
        raise HTTPException(status_code=409, detail="已超过 24 小时撤回窗口，无法撤回")
    if session.exec(
        select(AuditEvent.id).where(
            AuditEvent.org_id == principal.org_id,
            AuditEvent.action == "policy.rolled_back",
            col(AuditEvent.details)["rolled_back_event_id"].astext == str(ev.id),
        )
    ).first():
        raise HTTPException(status_code=409, detail="该配置变更已撤回，不可重复撤回")
    try:
        previous, restored = restorer(session, principal, before)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="该事件不支持撤回") from exc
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
