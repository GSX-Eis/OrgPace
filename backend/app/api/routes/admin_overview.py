from fastapi import APIRouter

from app.api.deps import SessionDep
from app.authz.deps import OrgAdminDep
from app.domains.admin.overview import (
    AdminOverviewPublic,
    PolicyImpactPublic,
    build_overview,
    read_policy_impact,
)

router = APIRouter(prefix="/orgs/{org_id}/admin", tags=["admin"])


@router.get("/overview")
def get_overview(session: SessionDep, principal: OrgAdminDep) -> AdminOverviewPublic:
    return build_overview(session, principal)


@router.get("/policy-impact")
def get_policy_impact(
    session: SessionDep, principal: OrgAdminDep
) -> PolicyImpactPublic:
    return read_policy_impact(session, principal)
