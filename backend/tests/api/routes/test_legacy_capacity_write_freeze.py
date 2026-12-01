"""Regression tests for Phase 4 Track D2 legacy capacity/planning write freeze (D2-1..D2-4)."""

from collections.abc import Generator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, func, select

from app.api.legacy_freeze import require_legacy_capacity_writes_unfrozen
from app.core.db import engine
from app.core.security import create_access_token, get_password_hash
from app.domains.audit.models import AuditEvent
from app.domains.capacity.calendar import this_week
from app.domains.capacity.models import (
    CapacityAssignment,
    CapacityDemand,
    CapacityExtensionRequest,
    CapacityProject,
    CapacitySetting,
)
from app.domains.org.models import (
    Department,
    Employee,
    Organization,
    OrgMembership,
    Role,
)
from app.domains.planning.models import PlanningCase, PlanningOption
from app.main import app
from app.models import User
from tests.utils.org import delete_test_organization

ZH_FROZEN_MESSAGE = (
    "旧版部门需求协同写入已归档冻结，请前往「协作工作台」发起和确认协作安排。"
)
EN_FROZEN_MESSAGE = (
    "Legacy department demand collaboration writes are archived and frozen. "
    "Please go to the Collaboration Workbench to initiate and confirm collaboration arrangements."
)

FROZEN_ENDPOINTS: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
    ("POST", "/capacity/projects", {}),
    ("POST", "/capacity/demands", {}),
    ("POST", "/capacity/demands/{demand_id}/reply", {}),
    ("POST", "/capacity/demands/{demand_id}/change", {}),
    ("POST", "/capacity/demands/{demand_id}/respond", {}),
    ("POST", "/capacity/borrow-requests/{line_id}/decision", {}),
    ("POST", "/capacity/proposals/{proposal_id}/withdraw", {}),
    ("POST", "/capacity/demands/{demand_id}/assignments", {}),
    ("PATCH", "/capacity/assignments/{assignment_id}", {}),
    ("POST", "/capacity/assignments/{assignment_id}/extension-requests", {}),
    ("POST", "/capacity/extension-requests/{request_id}/decision", {}),
    ("POST", "/capacity/assignments/{assignment_id}/feedback", {}),
    ("POST", "/capacity/assignments/{assignment_id}/tasks", {}),
    ("DELETE", "/capacity/assignments/{assignment_id}/tasks/{task_id}", None),
    ("POST", "/planning/demands/{demand_id}/cases", None),
    ("POST", "/planning/cases/{case_id}/options", {}),
    ("POST", "/planning/cases/{case_id}/options/{option_id}/revise", {}),
)


@pytest.fixture(scope="module")
def freeze_env() -> Generator[dict[str, Any]]:
    with Session(engine) as db:
        org = Organization(
            slug=f"freeze-{uuid4().hex[:8]}", name="Legacy Freeze Test Org"
        )
        foreign_org = Organization(
            slug=f"freeze-foreign-{uuid4().hex[:8]}", name="Foreign Org"
        )
        db.add_all([org, foreign_org])
        db.flush()

        dept_a = Department(org_id=org.id, name="Dept A")
        dept_b = Department(org_id=org.id, name="Dept B")
        foreign_dept = Department(org_id=foreign_org.id, name="Foreign Dept")
        db.add_all([dept_a, dept_b, foreign_dept])
        db.flush()

        admin_user = User(
            username=f"freeze-admin-{uuid4().hex[:8]}",
            email=f"freeze-admin-{uuid4().hex[:8]}@example.com",
            hashed_password=get_password_hash("Unused123!"),
            is_active=True,
        )
        pwd_change_user = User(
            username=f"freeze-pwd-{uuid4().hex[:8]}",
            email=f"freeze-pwd-{uuid4().hex[:8]}@example.com",
            hashed_password=get_password_hash("Unused123!"),
            is_active=True,
            must_change_password=True,
        )
        foreign_user = User(
            username=f"freeze-foreign-{uuid4().hex[:8]}",
            email=f"freeze-foreign-{uuid4().hex[:8]}@example.com",
            hashed_password=get_password_hash("Unused123!"),
            is_active=True,
        )
        db.add_all([admin_user, pwd_change_user, foreign_user])
        db.flush()

        emp_a = Employee(org_id=org.id, department_id=dept_a.id, display_name="User A")
        emp_b = Employee(org_id=org.id, department_id=dept_b.id, display_name="User B")
        foreign_emp = Employee(
            org_id=foreign_org.id,
            department_id=foreign_dept.id,
            display_name="Foreign User",
        )
        db.add_all([emp_a, emp_b, foreign_emp])
        db.flush()

        mem_a = OrgMembership(
            org_id=org.id, user_id=admin_user.id, employee_id=emp_a.id
        )
        mem_pwd = OrgMembership(
            org_id=org.id, user_id=pwd_change_user.id, employee_id=emp_b.id
        )
        mem_foreign = OrgMembership(
            org_id=foreign_org.id,
            user_id=foreign_user.id,
            employee_id=foreign_emp.id,
        )
        db.add_all([mem_a, mem_pwd, mem_foreign])
        db.flush()

        from app.domains.org.models import RoleGrant

        db.add(RoleGrant(org_id=org.id, membership_id=mem_a.id, role=Role.ORG_ADMIN))
        db.add(
            CapacitySetting(
                org_id=org.id,
                enabled=True,
                updated_by_user_id=admin_user.id,
            )
        )
        week = this_week(db, org.id)
        project = CapacityProject(
            org_id=org.id,
            title="Archived Legacy Project",
            description="Read-only historical project",
            requesting_department_id=dept_a.id,
            created_by_user_id=admin_user.id,
        )
        db.add(project)
        db.flush()

        demand = CapacityDemand(
            org_id=org.id,
            project_id=project.id,
            requesting_department_id=dept_a.id,
            target_department_id=dept_b.id,
            capability_key="backend",
            window_start=week,
            window_end=week + timedelta(days=4),
            description="Archived historical demand",
            created_by_user_id=admin_user.id,
        )
        db.add(demand)
        db.flush()

        assignment = CapacityAssignment(
            org_id=org.id,
            demand_id=demand.id,
            employee_id=emp_b.id,
            start_date=week,
            due_date=week + timedelta(days=4),
            allocation_percent=40,
            assigned_by_user_id=admin_user.id,
        )
        db.add(assignment)
        db.flush()

        planning_case = PlanningCase(
            org_id=org.id,
            demand_id=demand.id,
            created_by_user_id=admin_user.id,
            snapshot_payload={"demand": {}, "candidates": []},
        )
        db.add(planning_case)
        db.commit()

        user_ids = [admin_user.id, pwd_change_user.id, foreign_user.id]
        env: dict[str, Any] = {
            "org_id": org.id,
            "base_url": f"/api/v1/orgs/{org.id}",
            "dept_a_id": dept_a.id,
            "emp_a_id": emp_a.id,
            "week": week,
            "project_id": project.id,
            "demand_id": demand.id,
            "assignment_id": assignment.id,
            "case_id": planning_case.id,
            "admin_headers": {
                "Authorization": f"Bearer {create_access_token(admin_user.id, expires_delta=timedelta(minutes=15))}"
            },
            "pwd_change_headers": {
                "Authorization": f"Bearer {create_access_token(pwd_change_user.id, expires_delta=timedelta(minutes=15))}"
            },
            "foreign_headers": {
                "Authorization": f"Bearer {create_access_token(foreign_user.id, expires_delta=timedelta(minutes=15))}"
            },
        }
    try:
        yield env
    finally:
        with Session(engine) as cleanup:
            delete_test_organization(cleanup, org.id, foreign_org.id)
            for uid in user_ids:
                user = cleanup.get(User, uid)
                if user is not None:
                    cleanup.delete(user)
            cleanup.commit()


def _format_path(
    base_url: str,
    template: str,
    env: dict[str, Any],
) -> str:
    return base_url + template.format(
        demand_id=env["demand_id"],
        line_id=uuid4(),
        proposal_id=uuid4(),
        assignment_id=env["assignment_id"],
        request_id=uuid4(),
        task_id=uuid4(),
        case_id=env["case_id"],
        option_id=uuid4(),
    )


def _snapshot_counts(db: Session, org_id: UUID) -> dict[str, int]:
    models: tuple[tuple[str, Any], ...] = (
        ("project", CapacityProject),
        ("demand", CapacityDemand),
        ("assignment", CapacityAssignment),
        ("extension", CapacityExtensionRequest),
        ("planning_case", PlanningCase),
        ("planning_option", PlanningOption),
        ("audit", AuditEvent),
    )
    return {
        name: int(
            db.exec(
                select(func.count()).select_from(model).where(model.org_id == org_id)
            ).one()
        )
        for name, model in models
    }


@pytest.mark.parametrize(
    ("locale", "expected_message"),
    [
        ("zh-CN", ZH_FROZEN_MESSAGE),
        ("en", EN_FROZEN_MESSAGE),
    ],
)
@pytest.mark.parametrize(("method", "template", "payload"), FROZEN_ENDPOINTS)
def test_all_17_legacy_write_endpoints_return_410_without_override(
    client: TestClient,
    db: Session,
    freeze_env: dict[str, Any],
    method: str,
    template: str,
    payload: dict[str, Any] | None,
    locale: str,
    expected_message: str,
) -> None:
    """D2-1: All 17 legacy write endpoints must return 410 in zh-CN and en with zero DB writes."""
    assert require_legacy_capacity_writes_unfrozen not in app.dependency_overrides
    before = _snapshot_counts(db, freeze_env["org_id"])
    path = _format_path(freeze_env["base_url"], template, freeze_env)
    headers = {**freeze_env["admin_headers"], "Accept-Language": locale}
    response = client.request(method, path, headers=headers, json=payload)
    assert response.status_code == 410, f"{method} {path}: {response.text}"
    assert response.json()["detail"] == {
        "code": "legacy_capacity_write_frozen",
        "message": expected_message,
        "migrate_to": "/collab",
    }
    db.expire_all()
    assert _snapshot_counts(db, freeze_env["org_id"]) == before


@pytest.mark.parametrize(
    ("method", "template", "payload"),
    [
        ("POST", "/capacity/demands", {}),
        ("POST", "/capacity/demands/{demand_id}/assignments", {}),
        ("POST", "/capacity/assignments/{assignment_id}/feedback", {}),
        ("POST", "/planning/demands/{demand_id}/cases", None),
    ],
)
def test_frozen_endpoints_still_enforce_auth_and_tenant_before_410(
    client: TestClient,
    freeze_env: dict[str, Any],
    method: str,
    template: str,
    payload: dict[str, Any] | None,
) -> None:
    """D2-4: Unauthenticated, password-change-required, and cross-tenant calls fail authz before 410."""
    assert require_legacy_capacity_writes_unfrozen not in app.dependency_overrides
    path = _format_path(freeze_env["base_url"], template, freeze_env)

    unauth = client.request(method, path, json=payload)
    assert unauth.status_code == 401

    pwd_change = client.request(
        method, path, headers=freeze_env["pwd_change_headers"], json=payload
    )
    assert pwd_change.status_code == 403

    foreign = client.request(
        method, path, headers=freeze_env["foreign_headers"], json=payload
    )
    assert foreign.status_code == 404


def test_legacy_readonly_gets_and_feasibility_remain_available(
    client: TestClient,
    freeze_env: dict[str, Any],
) -> None:
    """D2-2: Historical GET endpoints and read-only POST /planning/feasibility stay 200 OK."""
    assert require_legacy_capacity_writes_unfrozen not in app.dependency_overrides
    base = freeze_env["base_url"]
    headers = freeze_env["admin_headers"]
    project_id = freeze_env["project_id"]
    demand_id = freeze_env["demand_id"]
    assignment_id = freeze_env["assignment_id"]
    case_id = freeze_env["case_id"]
    week = freeze_env["week"]

    get_paths = (
        "/capacity/departments",
        "/capacity/reference",
        "/capacity/projects",
        f"/capacity/projects/{project_id}",
        "/capacity/demands",
        f"/capacity/demands/{demand_id}",
        f"/capacity/demands/{demand_id}/history",
        f"/capacity/demands/{demand_id}/basis",
        "/capacity/borrow-requests",
        f"/capacity/demands/{demand_id}/assignments",
        "/capacity/assignments/me",
        "/capacity/extension-requests",
        "/capacity/assignments/active-borrows",
        "/capacity/assignments/feedback",
        f"/capacity/assignments/{assignment_id}/tracking",
        f"/capacity/assignments/{assignment_id}/tasks/search?q=task",
        f"/capacity/demands/{demand_id}/tracking",
        f"/planning/cases/{case_id}",
    )
    for suffix in get_paths:
        res = client.get(f"{base}{suffix}", headers=headers)
        assert res.status_code == 200, f"GET {suffix} failed: {res.text}"

    feasibility = client.post(
        f"{base}/planning/feasibility",
        headers=headers,
        json={
            "capability_key": "backend",
            "window_start": week.isoformat(),
            "window_end": (week + timedelta(days=4)).isoformat(),
        },
    )
    assert feasibility.status_code == 200, feasibility.text


def test_preserved_workload_forecast_and_collab_writes_unfrozen(
    client: TestClient,
    freeze_env: dict[str, Any],
) -> None:
    """D2-3: Preserved 8+2 personal capacity/forecast writes and /collab/* writes stay functional."""
    assert require_legacy_capacity_writes_unfrozen not in app.dependency_overrides
    base = freeze_env["base_url"]
    headers = freeze_env["admin_headers"]
    week = freeze_env["week"]

    settings_res = client.put(
        f"{base}/capacity-settings",
        headers=headers,
        json={"enabled": True},
    )
    assert settings_res.status_code == 200, settings_res.text

    unavail_res = client.post(
        f"{base}/capacity/unavailability",
        headers=headers,
        json={
            "employee_id": str(freeze_env["emp_a_id"]),
            "start_date": week.isoformat(),
            "end_date": (week + timedelta(days=1)).isoformat(),
        },
    )
    assert unavail_res.status_code == 200, unavail_res.text

    policy_res = client.put(
        f"{base}/capacity/forecast-policies",
        headers=headers,
        json={"retention_rate": 0.5},
    )
    assert policy_res.status_code == 200, policy_res.text

    goal_res = client.post(
        f"{base}/collab/goals",
        headers=headers,
        json={
            "title": "New Microkernel Goal",
            "target_start": week.isoformat(),
            "target_end": (week + timedelta(days=4)).isoformat(),
            "context_department_id": str(freeze_env["dept_a_id"]),
        },
    )
    assert goal_res.status_code == 201, goal_res.text
