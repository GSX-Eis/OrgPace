from collections.abc import Generator
from dataclasses import replace
from datetime import timedelta
from typing import Literal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import JsonValue
from sqlmodel import Session, delete, select

from app.domains.bot import store, tools
from app.domains.bot.team_workload import DISABLED, NOT_FOUND
from app.domains.capacity.calendar import this_week
from app.domains.capacity.models import CapacitySetting, CapacityWeek
from app.domains.org.models import (
    Department,
    EmploymentStatus,
    OrgMembership,
    RoleGrant,
)
from app.models import User
from tests.domains.test_im_gateway import principal


@pytest.fixture
def m82(demo: tuple, db: Session, client: TestClient) -> Generator[tuple]:
    del client
    _, people, _ = demo
    org_id = people["E02"].org_id
    source = db.get(Department, people["E02"].department_id)
    assert source
    source.name = "合成企划部门"
    db.add(source)
    target = Department(org_id=org_id, name="合成承接部门")
    db.add(target)
    db.flush()
    child = Department(
        org_id=org_id, name="合成承接下级", parent_department_id=target.id
    )
    db.add(child)
    db.flush()
    for code, dept in (("E04", target.id), ("E05", target.id), ("E10", child.id)):
        people[code].department_id = dept
        db.add(people[code])
    for code, dept in (
        ("E02", source.id),
        ("E03", None),
        ("E05", target.id),
        ("E10", child.id),
    ):
        member = db.exec(
            select(OrgMembership).where(
                OrgMembership.org_id == org_id,
                OrgMembership.employee_id == people[code].id,
            )
        ).one_or_none()
        if member is None:
            user = User(
                username=str(uuid4()),
                email=f"{uuid4()}@example.com",
                hashed_password="unused",
            )
            db.add(user)
            db.flush()
            member = OrgMembership(
                org_id=org_id, user_id=user.id, employee_id=people[code].id
            )
            db.add(member)
            db.flush()
        if dept is not None:
            db.add(
                RoleGrant(
                    org_id=org_id,
                    membership_id=member.id,
                    role="dept_manager",
                    department_id=dept,
                )
            )
    a = principal(db, org_id, people["E02"].id)
    setting = CapacitySetting(
        org_id=org_id,
        enabled=True,
        requester_policy="managers",
        updated_by_user_id=a.user_id,
    )
    db.add(setting)
    start = this_week(db, org_id)
    for week in (start, start + timedelta(days=7)):
        db.add(
            CapacityWeek(
                org_id=org_id,
                employee_id=people["E04"].id,
                week_start=week,
                other_percent=0,
                confirmed_by_user_id=a.user_id,
            )
        )
    db.commit()
    args = {
        "requesting_department_id": str(source.id),
        "target_department_id": str(target.id),
    }
    yield people, args, setting
    db.rollback()
    for model in (CapacityWeek, CapacitySetting):
        db.exec(delete(model).where(model.org_id == org_id))
    db.commit()


@pytest.mark.parametrize("channel", ["web", "feishu"])
def test_named_workload_respects_scope_and_module(
    m82: tuple, db: Session, channel: Literal["web", "feishu"]
) -> None:
    people, args, setting = m82
    org = people["E02"].org_id
    for code in ("E02", "E03", "E04", "E05", "E10"):
        people[code].display_name = f"合成员工{code}"
        db.add(people[code])
    db.commit()
    manager = principal(db, org, people["E05"].id)
    employee = principal(db, org, people["E03"].id)
    manager_session = store.create_session(db, manager, channel)
    employee_session = store.create_session(db, employee, channel)
    maximum = replace(manager, is_org_admin=True)
    definitions = tools.definitions(maximum, db=db, channel=channel)
    assert len({tool.name for tool in definitions}) == len(definitions) <= 29
    assert not {"get_named_workload", "prepare_project_draft"} & {
        tool.name for tool in definitions
    }

    scope: set[str] = set()

    def query(name: str, *, own: bool = False, **arguments: JsonValue) -> JsonValue:
        return tools.call(
            db,
            employee if own else manager,
            employee_session if own else manager_session,
            [],
            "coordination",
            {
                "function": "get_named_workload",
                "arguments": {"name": name, "weeks": 1, **arguments},
            },
            on_read=scope.update,
        )

    result = query(
        people["E04"].display_name, department_id=args["target_department_id"]
    )
    assert isinstance(result, dict)
    assert result["employee_name"] == people["E04"].display_name
    assert isinstance(result["weeks"], list) and len(result["weeks"]) == 1
    week = result["weeks"][0]
    assert isinstance(week, dict)
    assert week["other_percent"] == 0 and week["platform_percent"] == 0
    assert week["status"] == "confirmed"
    assert scope == {str(people["E04"].id)}
    assert "employee_id" not in result
    assert query(people["E10"].display_name) != {"error": NOT_FOUND}
    for name in (people["E02"].display_name, "不存在的合成员工"):
        assert query(name) == {"error": NOT_FOUND}
    assert query(
        people["E02"].display_name, department_id=args["requesting_department_id"]
    ) == {"error": NOT_FOUND}

    people["E10"].display_name = people["E04"].display_name
    db.add(people["E10"])
    db.commit()
    assert query(people["E04"].display_name) == {
        "error": "有多位同名员工，请补充部门后再查"
    }
    assert (
        query(people["E04"].display_name, department_id=args["target_department_id"])
        == result
    )

    people["E04"].employment_status = EmploymentStatus.INACTIVE
    db.add(people["E04"])
    db.commit()
    assert query(
        people["E04"].display_name, department_id=args["target_department_id"]
    ) == {"error": NOT_FOUND}
    assert query(people["E05"].display_name, own=True) == {"error": NOT_FOUND}
    own = query(people["E03"].display_name, own=True)
    assert isinstance(own, dict) and own["employee_name"] == people["E03"].display_name

    setting.enabled = False
    db.add(setting)
    db.commit()
    assert query(people["E04"].display_name) == {"error": DISABLED}
    assert all(
        tool.name != "coordination"
        for tool in tools.definitions(manager, db=db, channel=channel)
    )
