"""Unit tests for pure department/aggregate authorization policy helpers."""

from uuid import UUID, uuid4

import pytest

from app.authz.policies import (
    can_manage_department,
    can_read_employee,
    can_view_employee,
    can_view_org_aggregates,
    employee_scope_clause,
    manages_department,
    readable_employee_scope_clause,
)
from app.authz.principal import Principal
from app.domains.audit.models import ActorKind
from app.domains.org.models import Employee, EmploymentStatus
from app.models import User as _User  # noqa: F401 — register user table for FK metadata

pytestmark = pytest.mark.unit

ORG_ID = uuid4()
GRANTED_DEPT = uuid4()
SUB_DEPT = uuid4()
UNMANAGED_DEPT = uuid4()


def _user(
    *,
    is_org_admin: bool = False,
    managed: frozenset[UUID] = frozenset(),
) -> Principal:
    return Principal(
        actor_type=ActorKind.USER,
        org_id=ORG_ID,
        user_id=uuid4(),
        employee_id=uuid4(),
        is_org_admin=is_org_admin,
        managed_department_ids=managed,
    )


@pytest.mark.parametrize(
    (
        "role_name",
        "principal",
        "target_dept",
        "expected_can_manage",
        "expected_manages",
    ),
    [
        ("org_admin/granted", _user(is_org_admin=True), GRANTED_DEPT, True, False),
        ("org_admin/sub_dept", _user(is_org_admin=True), SUB_DEPT, True, False),
        ("org_admin/unmanaged", _user(is_org_admin=True), UNMANAGED_DEPT, True, False),
        ("org_admin/none", _user(is_org_admin=True), None, True, False),
        (
            "dept_manager/granted",
            _user(managed=frozenset({GRANTED_DEPT, SUB_DEPT})),
            GRANTED_DEPT,
            True,
            True,
        ),
        (
            "dept_manager/sub_dept",
            _user(managed=frozenset({GRANTED_DEPT, SUB_DEPT})),
            SUB_DEPT,
            True,
            True,
        ),
        (
            "dept_manager/unmanaged",
            _user(managed=frozenset({GRANTED_DEPT, SUB_DEPT})),
            UNMANAGED_DEPT,
            False,
            False,
        ),
        (
            "dept_manager/none",
            _user(managed=frozenset({GRANTED_DEPT, SUB_DEPT})),
            None,
            False,
            False,
        ),
        ("employee/granted", _user(), GRANTED_DEPT, False, False),
        ("employee/none", _user(), None, False, False),
        (
            "system_worker/granted",
            Principal.system_worker(ORG_ID),
            GRANTED_DEPT,
            False,
            False,
        ),
        ("system_worker/none", Principal.system_worker(ORG_ID), None, False, False),
    ],
)
def test_department_management_policy_matrix(
    role_name: str,  # noqa: ARG001
    principal: Principal,
    target_dept: UUID | None,
    expected_can_manage: bool,
    expected_manages: bool,
) -> None:
    assert can_manage_department(principal, target_dept) is expected_can_manage
    assert manages_department(principal, target_dept) is expected_manages


@pytest.mark.parametrize(
    ("role_name", "principal", "expected"),
    [
        ("org_admin", _user(is_org_admin=True), True),
        ("dept_manager", _user(managed=frozenset({GRANTED_DEPT})), True),
        ("employee", _user(), False),
        ("system_worker", Principal.system_worker(ORG_ID), False),
    ],
)
def test_can_view_org_aggregates_matrix(
    role_name: str,  # noqa: ARG001
    principal: Principal,
    expected: bool,
) -> None:
    assert can_view_org_aggregates(principal) is expected


OTHER_ORG_ID = uuid4()


@pytest.mark.parametrize(
    ("role_name", "is_admin", "managed", "actor_type"),
    [
        ("org_admin", True, frozenset(), ActorKind.USER),
        ("dept_manager", False, frozenset({GRANTED_DEPT, SUB_DEPT}), ActorKind.USER),
        ("employee", False, frozenset(), ActorKind.USER),
        ("system_worker", False, frozenset(), ActorKind.SYSTEM_WORKER),
    ],
)
@pytest.mark.parametrize("visibility_open", [False, True])
@pytest.mark.parametrize(
    ("target_case", "org_id", "dept_id", "status", "is_self"),
    [
        ("active_self", ORG_ID, GRANTED_DEPT, EmploymentStatus.ACTIVE, True),
        ("active_own_dept", ORG_ID, GRANTED_DEPT, EmploymentStatus.ACTIVE, False),
        ("active_other_dept", ORG_ID, UNMANAGED_DEPT, EmploymentStatus.ACTIVE, False),
        ("inactive_own_dept", ORG_ID, GRANTED_DEPT, EmploymentStatus.INACTIVE, False),
        (
            "inactive_other_dept",
            ORG_ID,
            UNMANAGED_DEPT,
            EmploymentStatus.INACTIVE,
            False,
        ),
        (
            "cross_tenant_active",
            OTHER_ORG_ID,
            UNMANAGED_DEPT,
            EmploymentStatus.ACTIVE,
            False,
        ),
    ],
)
def test_can_read_employee_open_visibility_matrix_nere4015(
    role_name: str,
    is_admin: bool,
    managed: frozenset[UUID],
    actor_type: ActorKind,
    visibility_open: bool,
    target_case: str,  # noqa: ARG001
    org_id: UUID,
    dept_id: UUID,
    status: EmploymentStatus,
    is_self: bool,
) -> None:
    emp_id = uuid4()
    if actor_type == ActorKind.SYSTEM_WORKER:
        principal = Principal.system_worker(ORG_ID)
    else:
        principal = Principal(
            actor_type=ActorKind.USER,
            org_id=ORG_ID,
            user_id=uuid4(),
            employee_id=emp_id if is_self else uuid4(),
            is_org_admin=is_admin,
            managed_department_ids=managed,
        )
    subject = Employee(
        id=emp_id,
        org_id=org_id,
        department_id=dept_id,
        display_name="Synthetic",
        employment_status=status,
    )
    default_expected = can_view_employee(principal, subject)
    if (
        visibility_open
        and role_name == "dept_manager"
        and org_id == ORG_ID
        and status == EmploymentStatus.ACTIVE
    ):
        expected = True
    else:
        expected = default_expected
    assert can_read_employee(principal, subject, visibility_open=visibility_open) is (
        expected
    )
    # Default can_view_employee and employee_scope_clause must never be relaxed.
    if role_name == "dept_manager" and org_id == ORG_ID and dept_id == UNMANAGED_DEPT:
        assert can_view_employee(principal, subject) is False
    open_sql = str(
        readable_employee_scope_clause(principal, visibility_open=visibility_open)
    )
    base_sql = str(employee_scope_clause(principal))
    if visibility_open and role_name == "dept_manager":
        assert "department_id" not in open_sql
        assert "employment_status" in open_sql
        assert "org_id" in open_sql
    else:
        assert open_sql == base_sql
