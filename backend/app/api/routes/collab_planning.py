"""Dispatch audit routes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Query

from app.api.deps import SessionDep
from app.authz.deps import OrgPrincipalDep
from app.domains.collab import planning

router = APIRouter(prefix="/orgs/{org_id}/collab", tags=["collab"])


@router.get("/dispatch-audits")
def list_dispatch_audits(
    principal: OrgPrincipalDep,
    session: SessionDep,
    project_id: UUID | None = None,
    audit_id: UUID | None = None,
    limit: int = Query(default=50, ge=1, le=200),
) -> planning.DispatchAuditListOut:
    return planning.list_dispatch_audits(
        principal, session, project_id=project_id, audit_id=audit_id, limit=limit
    )
