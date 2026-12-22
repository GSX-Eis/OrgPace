from uuid import UUID

from fastapi import APIRouter, Query

from app.api.deps import SessionDep
from app.authz.deps import OrgPrincipalDep
from app.domains.org.models import EmploymentStatus
from app.domains.org.schemas import EmployeesPublic, EmployeeSummary
from app.domains.org.service import (
    employee_summary,
    list_employees,
    visible_employee_or_scoped,
)
from app.domains.profile.models import ProgressReviewStatus

router = APIRouter(prefix="/orgs/{org_id}/employees", tags=["employees"])


@router.get("", response_model=EmployeesPublic)
def read_employees(
    session: SessionDep,
    principal: OrgPrincipalDep,
    department_id: UUID | None = None,
    employment_status: EmploymentStatus | None = None,
    review_status: ProgressReviewStatus | None = None,
    q: str | None = None,
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=100),
) -> EmployeesPublic:
    return list_employees(
        session,
        principal,
        department_id=department_id,
        employment_status=employment_status,
        q=q,
        skip=skip,
        limit=limit,
        review_status=review_status,
    )


@router.get("/{employee_id}", response_model=EmployeeSummary)
def read_employee(
    employee_id: UUID, session: SessionDep, principal: OrgPrincipalDep
) -> EmployeeSummary:
    employee = visible_employee_or_scoped(session, principal, employee_id)
    return employee_summary(session, employee, principal)
