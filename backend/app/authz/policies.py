from collections.abc import Callable
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import and_, or_, true
from sqlalchemy.sql.elements import ColumnElement
from sqlmodel import Session, SQLModel, col, select

from app.authz.principal import Principal
from app.domains.audit.models import ActorKind
from app.domains.evidence.models import Visibility
from app.domains.org.models import Employee, EmploymentStatus

type OrgVisibilityOpenChecker = Callable[[Session, UUID], bool]
_org_visibility_open_checker: OrgVisibilityOpenChecker | None = None


def register_org_visibility_open_checker(
    checker: OrgVisibilityOpenChecker,
) -> None:
    global _org_visibility_open_checker
    _org_visibility_open_checker = checker


def is_org_visibility_open(session: Session, org_id: UUID) -> bool:
    if _org_visibility_open_checker is not None:
        return _org_visibility_open_checker(session, org_id)
    table = SQLModel.metadata.tables.get("capacity_setting")
    if table is None:
        return False
    mode = session.execute(
        select(table.c.visibility_mode).where(table.c.org_id == org_id)
    ).scalar_one_or_none()
    return mode == "open"


class OrgAdminRequired(HTTPException):
    def __init__(self) -> None:
        super().__init__(403, "需要企业管理员权限")


def can_view_employee(p: Principal, employee: Employee) -> bool:
    return p.org_id == employee.org_id and (
        p.actor_type == ActorKind.SYSTEM_WORKER
        or p.is_org_admin
        or (
            employee.employment_status == EmploymentStatus.ACTIVE
            and (
                p.employee_id == employee.id
                or employee.department_id in p.managed_department_ids
            )
        )
    )


def employee_scope_clause(p: Principal) -> ColumnElement[bool]:
    scope = (
        true()
        if p.is_org_admin or p.actor_type == ActorKind.SYSTEM_WORKER
        else and_(
            col(Employee.employment_status) == EmploymentStatus.ACTIVE,
            or_(
                col(Employee.id) == p.employee_id if p.employee_id else False,
                col(Employee.department_id).in_(p.managed_department_ids),
            ),
        )
    )
    return and_(col(Employee.org_id) == p.org_id, scope)


def _uses_open_visibility(p: Principal) -> bool:
    return (
        bool(p.managed_department_ids)
        and not p.is_org_admin
        and p.actor_type != ActorKind.SYSTEM_WORKER
    )


def is_visibility_open_for(session: Session, principal: Principal) -> bool:
    return _uses_open_visibility(principal) and is_org_visibility_open(
        session, principal.org_id
    )


def can_read_employee(
    p: Principal, employee: Employee, *, visibility_open: bool = False
) -> bool:
    if visibility_open and _uses_open_visibility(p):
        return (
            p.org_id == employee.org_id
            and employee.employment_status == EmploymentStatus.ACTIVE
        )
    return can_view_employee(p, employee)


def readable_employee_scope_clause(
    p: Principal, *, visibility_open: bool = False
) -> ColumnElement[bool]:
    if visibility_open and _uses_open_visibility(p):
        return and_(
            col(Employee.org_id) == p.org_id,
            col(Employee.employment_status) == EmploymentStatus.ACTIVE,
        )
    return employee_scope_clause(p)


def can_view_evidence_content(
    p: Principal, *, subject_employee: Employee, visibility: Visibility
) -> bool:
    if not can_view_employee(p, subject_employee):
        return False
    if visibility == Visibility.STANDARD:
        return True
    return visibility == Visibility.RESTRICTED and (
        p.actor_type == ActorKind.SYSTEM_WORKER
        or (
            subject_employee.employment_status == EmploymentStatus.ACTIVE
            and (
                p.employee_id == subject_employee.id
                or subject_employee.department_id in p.managed_department_ids
            )
        )
    )


def manages_department(p: Principal, department_id: UUID | None) -> bool:
    """Return whether principal holds a direct/descendant manager grant for department_id."""
    return department_id is not None and department_id in p.managed_department_ids


def can_manage_department(p: Principal, department_id: UUID | None) -> bool:
    """Return whether principal may manage department_id (None represents org-wide scope)."""
    return p.is_org_admin or manages_department(p, department_id)


def can_view_org_aggregates(p: Principal) -> bool:
    """Return whether principal holds org-admin or department-manager scope."""
    return p.is_org_admin or bool(p.managed_department_ids)
