from fastapi import HTTPException
from sqlmodel import Session, col, select

from app.authz.policies import (
    can_view_org_aggregates,
    readable_employee_scope_clause,
)
from app.authz.principal import Principal
from app.domains.capability.models import CapabilityDefinition
from app.domains.capability.schemas import CapabilityStats, CapabilityStatsPublic
from app.domains.capability.service import get_schema, list_capabilities
from app.domains.org.models import Employee, EmploymentStatus
from app.domains.profile.models import AssessmentStatus, ProfileVersion
from app.domains.profile.schemas import SnapshotClaim


class CapabilityStatsForbidden(HTTPException):
    def __init__(self) -> None:
        super().__init__(403, "需要企业管理员或部门经理权限")


def read_stats(session: Session, principal: Principal) -> CapabilityStatsPublic:
    if not can_view_org_aggregates(principal):
        raise CapabilityStatsForbidden()
    schema = get_schema(session, principal.org_id)
    counts = {
        c.key: CapabilityStats(
            capability_key=c.key,
            employee_count=0,
            levels={},
            statuses=dict.fromkeys(AssessmentStatus, 0),
        )
        for c in list_capabilities(session, principal.org_id, schema.id)
    }
    # Frozen versions can reference definitions from retired dictionaries.
    keys = dict(
        session.exec(
            select(CapabilityDefinition.id, CapabilityDefinition.key).where(
                CapabilityDefinition.org_id == principal.org_id
            )
        ).all()
    )
    snapshots = latest_profiles(session, principal)
    for _, version in snapshots:
        raw = version.snapshot.get("claims", [])
        claims = (
            [SnapshotClaim.model_validate(c) for c in raw]
            if isinstance(raw, list)
            else []
        )
        by_key = {keys.get(c.capability_definition_id): c for c in claims}
        for key, claim in by_key.items():
            if key not in counts:
                continue
            stats = counts[key]
            stats.employee_count += 1
            level = claim.level if claim.level is not None else "_none"
            stats.levels[level] = stats.levels.get(level, 0) + 1
            stats.statuses[claim.assessment_status] += 1
    return CapabilityStatsPublic(data=list(counts.values()))


def latest_profiles(
    session: Session, principal: Principal, *, visibility_open: bool = False
) -> list[tuple[Employee, ProfileVersion]]:
    return list(
        session.exec(
            select(Employee, ProfileVersion)
            .join(
                Employee,
                (col(Employee.id) == ProfileVersion.subject_employee_id)
                & (col(Employee.org_id) == ProfileVersion.org_id),
            )
            .where(
                ProfileVersion.org_id == principal.org_id,
                readable_employee_scope_clause(
                    principal, visibility_open=visibility_open
                ),
                Employee.employment_status == EmploymentStatus.ACTIVE,
            )
            .distinct(col(ProfileVersion.subject_employee_id))
            .order_by(
                col(ProfileVersion.subject_employee_id),
                col(ProfileVersion.revision).desc(),
            )
        ).all()
    )
