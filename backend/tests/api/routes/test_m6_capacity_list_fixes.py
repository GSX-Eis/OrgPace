from collections.abc import Generator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, event
from sqlmodel import Session

from app.authz.deps import get_org_principal
from app.authz.principal import Principal
from app.core.security import create_access_token
from app.domains.base import utc_now
from app.domains.capacity import workload, workload_requests
from app.domains.capacity.models import (
    CapacitySetting,
    CapacityWeek,
    CapacityWorkloadRequest,
)
from app.domains.org.models import (
    Department,
    Employee,
    EmploymentStatus,
    Organization,
    OrgMembership,
    RoleGrant,
)
from app.models import User
from tests.utils.org import delete_test_organization


@pytest.fixture
def list_case(db: Session, client: TestClient) -> Generator[tuple]:
    org, foreign = [Organization(slug=str(uuid4()), name="合成企业") for _ in range(2)]
    db.add_all([org, foreign])
    db.flush()
    a, b = [Department(org_id=org.id, name=n) for n in ("需求部门", "承接部门")]
    db.add_all([a, b])
    db.flush()
    child = Department(org_id=org.id, name="合成下级", parent_department_id=b.id)
    db.add(child)
    db.flush()
    people, users, auth = {}, {}, {}
    for role, dept in {
        "a": a,
        "am": a,
        "bm": b,
        "cm": child,
        "w": child,
        "w2": b,
        "admin": None,
        "foreign": None,
    }.items():
        user = User(
            username=f"{uuid4()}@example.com",
            email=f"{uuid4()}@example.com",
            hashed_password="unused",
        )
        db.add(user)
        person = (
            Employee(
                org_id=org.id,
                department_id=dept.id,
                display_name=f"合成员工{role}",
                employee_code=f"PRIVATE_{role}",
            )
            if dept
            else None
        )
        if person:
            db.add(person)
            people[role] = person
        db.flush()
        member = OrgMembership(
            org_id=foreign.id if role == "foreign" else org.id,
            user_id=user.id,
            employee_id=person.id if person else None,
        )
        db.add(member)
        db.flush()
        if role in ("am", "bm", "cm", "admin"):
            db.add(
                RoleGrant(
                    org_id=org.id,
                    membership_id=member.id,
                    role="org_admin" if role == "admin" else "dept_manager",
                    department_id=dept.id if dept else None,
                )
            )
        users[role] = user
        auth[role] = {
            "Authorization": f"Bearer {create_access_token(user.id, expires_delta=timedelta(minutes=30))}"
        }
    for tenant, role in ((org, "admin"), (foreign, "foreign")):
        db.add(
            CapacitySetting(
                org_id=tenant.id, enabled=True, updated_by_user_id=users[role].id
            )
        )
    db.commit()

    def api(
        path: str, role: str, *, method: str = "GET", other_org: bool = False
    ) -> dict[str, Any]:
        tenant_id = foreign.id if other_org else org.id
        res = client.request(
            method, f"/api/v1/orgs/{tenant_id}/capacity{path}", headers=auth[role]
        )
        return res.json()

    try:
        yield api, people, users, org
    finally:
        db.rollback()
        for model in (CapacityWorkloadRequest, CapacityWeek, CapacitySetting):
            db.execute(delete(model).where(model.org_id.in_([org.id, foreign.id])))
        db.commit()
        delete_test_organization(db, org.id)
        delete_test_organization(db, foreign.id)
        for user in users.values():
            db.delete(user)
        db.commit()


@pytest.mark.parametrize("own_history", [False, True])
def test_request_candidates_and_review_cache(
    list_case: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    own_history: bool,
) -> None:
    api, people, users, org = list_case
    db.execute(
        delete(RoleGrant).where(
            RoleGrant.org_id == org.id,
            RoleGrant.department_id == people["cm"].department_id,
        )
    )
    targets = ("w", "w2", "cm")

    def add(code: str, index: int, pending: bool) -> UUID:
        row = CapacityWorkloadRequest(
            org_id=org.id,
            employee_id=people[code].id,
            requested_percent=50,
            reason="合成原因",
            status="pending" if pending else "returned",
            decided_by_user_id=None
            if pending
            else users["bm" if own_history and index % 2 else "a"].id,
            decided_for_user_id=(
                users["bm"].id
                if own_history and not pending and index % 2 == 0
                else None
            ),
            created_at=utc_now() + timedelta(seconds=index),
        )
        db.add(row)
        return row.id

    pending = {add("w", -10, True)}
    history = [add("w", i, False) for i in range(105 if own_history else 60)]
    db.commit()
    principal = get_org_principal(org.id, users["bm"], db)
    loaded = []

    def record_load(_session: Session, instance: object) -> None:
        if isinstance(instance, CapacityWorkloadRequest):
            loaded.append(instance.id)

    calls: list[set[UUID]] = []
    original = workload_requests.reviewable_employees

    def counted(
        session: Session, actor: Principal, employee_ids: set[UUID]
    ) -> dict[UUID, UUID | None]:
        calls.append(employee_ids)
        return original(session, actor, employee_ids)

    statements: list[str] = []

    def record_query(*args: Any) -> None:
        statements.append(args[2])

    def measured_query_count() -> int:
        statements.clear()
        event.listen(db.get_bind(), "before_cursor_execute", record_query)
        try:
            assert workload.list_workload_requests(principal, db).count > 0
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", record_query)
        return len(statements)

    monkeypatch.setattr(workload_requests, "reviewable_employees", counted)
    baseline = measured_query_count()
    assert calls == [{people["w"].id}]

    pending.update(add(code, -10, True) for code in ("w2", "cm"))
    db.commit()
    calls.clear()
    assert measured_query_count() == baseline
    assert calls == [{people[code].id for code in targets}]

    event.listen(db, "loaded_as_persistent", record_load)
    try:
        result = workload.list_workload_requests(principal, db)
    finally:
        event.remove(db, "loaded_as_persistent", record_load)
    assert {r.id for r in result.data if r.status == "pending"} == pending
    assert [r.id for r in result.data if r.status != "pending"] == (
        list(reversed(history[-100:])) if own_history else []
    )
    assert result.count == (103 if own_history else 3)
    assert len(loaded) <= (103 if own_history else 3)
    assert api("/workload-requests", "am")["data"] == []


def test_team_workloads_exclude_inactive_employees(
    list_case: tuple, db: Session
) -> None:
    api, people, _, _ = list_case
    people["w"].employment_status = EmploymentStatus.INACTIVE
    db.add(people["w"])
    db.commit()
    for role in ("admin", "bm"):
        body = api("/workloads", role)
        assert str(people["w"].id) not in {r["employee_id"] for r in body["data"]}
        assert str(people["w2"].id) in {r["employee_id"] for r in body["data"]}


def test_workload_list_batches_distinct_spans_nere2819(list_case, db):  # noqa: ANN001, ANN201
    _, people, users, org = list_case
    first = workload_requests.calendar.this_week(db, org.id)
    principal = get_org_principal(org.id, users["bm"], db)
    db.execute(
        delete(RoleGrant).where(
            RoleGrant.org_id == org.id,
            RoleGrant.department_id == people["cm"].department_id,
        )
    )

    def measure(codes):  # noqa: ANN001, ANN202
        db.add_all(
            [
                CapacityWorkloadRequest(
                    org_id=org.id,
                    employee_id=people[code].id,
                    requested_percent=50,
                    reason="合成",
                    start_week=first,
                    end_week=first + timedelta(weeks=i),
                )
                for i, code in codes
            ]
        )
        db.commit()
        statements = []

        def record(*args):  # noqa: ANN002, ANN202
            statements.append(args[2])

        event.listen(db.get_bind(), "before_cursor_execute", record)
        try:
            count = workload.list_workload_requests(principal, db).count
        finally:
            event.remove(db.get_bind(), "before_cursor_execute", record)
        return count, len(statements)

    one, query_count = measure([(0, "w")])
    # 1, 2 and 3 week spans cost the same number of statements as a single request.
    assert one == 1 and measure([(1, "w2"), (2, "cm")]) == (3, query_count)
