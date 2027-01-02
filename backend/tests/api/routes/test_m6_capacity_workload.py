from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlmodel import Session, col, select

from app.core.security import create_access_token
from app.domains.audit.models import AuditEvent
from app.domains.base import utc_now
from app.domains.capacity.calendar import loads, week_start
from app.domains.capacity.models import (
    ApprovalMode,
    CapacitySetting,
    CapacityWeek,
    CapacityWeekForecast,
    CapacityWorkloadRequest,
)
from app.domains.capacity.tools import CAPACITY_TOOLS
from app.domains.capacity.workload import WORKLOAD_REVIEW_NOTICE
from app.domains.collab.models import CollabCommitment, CollabGoal, CollabWork
from app.domains.im.models import ImBinding, ImNotification
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.org.models import (
    Employee,
    ExternalIdentity,
    OrgMembership,
    ReportingLine,
    RoleGrant,
)
from app.domains.source.models import SourceConnection
from app.domains.work.models import Task


@pytest.fixture
def capacity(demo: tuple, db: Session) -> Generator[tuple]:
    yield demo
    db.rollback()
    for model in (
        CapacityWorkloadRequest,
        CapacityWeekForecast,
        CapacityWeek,
        CapacitySetting,
    ):
        db.execute(delete(model).where(model.org_id == demo[1]["E01"].org_id))
    db.commit()


def user_id(db: Session, e: Employee) -> UUID:
    return db.exec(
        select(OrgMembership.user_id).where(
            OrgMembership.org_id == e.org_id, OrgMembership.employee_id == e.id
        )
    ).one()


def headers(db: Session, e: Employee) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {create_access_token(user_id(db, e), expires_delta=timedelta(minutes=10))}"
    }


def week_body(employee_id: UUID, percent: object) -> dict:
    start = week_start(
        utc_now().astimezone(ZoneInfo("Asia/Shanghai")).date()
    ).isoformat()
    return {
        "items": [{"employee_id": str(employee_id), "other_percent": percent}],
        "start_week": start,
        "end_week": start,
    }


def enable(client: TestClient, demo: tuple) -> None:
    url, _, auth = demo
    response = client.put(
        f"{url}/capacity-settings",
        headers=auth["admin"],
        json={"enabled": True},
    )
    assert response.status_code == 200, response.text


def test_default_disabled_and_settings_permissions(
    capacity: tuple, client: TestClient
) -> None:
    url, employees, auth = capacity
    for role in ("admin", "manager", "employee"):
        assert client.get(f"{url}/capacity-settings", headers=auth[role]).json() == {
            "enabled": False,
            "default_allocation_cap_percent": 70,
        }
    assert (
        client.put(
            f"{url}/capacity-settings",
            headers=auth["admin"],
            json={"enabled": True, "requester_policy": "everyone"},
        ).status_code
        == 422
    )
    for role in ("manager", "employee"):
        assert (
            client.put(
                f"{url}/capacity-settings", headers=auth[role], json={"enabled": True}
            ).status_code
            == 403
        )
    calls = [
        ("get", "/workloads/me", None),
        ("get", "/workloads", None),
        ("put", "/weeks", week_body(employees["E02"].id, 50)),
        (
            "post",
            "/workloads/me/requests",
            {
                "start_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
                "end_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
                "requested_percent": 50,
                "reason": "合成原因",
            },
        ),
        ("get", "/workload-requests", None),
        ("post", f"/workload-requests/{uuid4()}/decision", {"approve": True}),
        ("get", f"/workload-requests/{uuid4()}/preview", None),
    ]
    for method, path, body in calls:
        response = client.request(
            method,
            f"{url}/capacity{path}",
            headers=auth["manager"],
            **({"json": body} if body else {}),
        )
        assert response.status_code == 404
        assert response.json()["detail"] == "规划与负荷功能未开启"
    assert (
        client.get(f"{url}/capacity-settings", headers=auth["foreign"]).status_code
        == 404
    )


def test_scope_and_direct_adjustment(
    capacity: tuple, client: TestClient, db: Session
) -> None:
    url, employees, auth = capacity
    enable(client, capacity)
    assert (
        client.get(f"{url}/capacity/workloads", headers=auth["employee"]).status_code
        == 403
    )
    rows = client.get(f"{url}/capacity/workloads", headers=auth["manager"]).json()[
        "data"
    ]
    assert {r["employee_id"] for r in rows} == {
        str(e.id)
        for e in employees.values()
        if e.department_id == employees["E01"].department_id
    }
    assert len(
        client.get(f"{url}/capacity/workloads", headers=auth["admin"]).json()["data"]
    ) == len(employees)
    assert (
        client.get(
            f"{url}/capacity/workloads",
            params={"department_id": str(employees["E04"].department_id)},
            headers=auth["manager"],
        ).status_code
        == 404
    )
    for role, code, expected in [
        ("employee", "E03", 404),
        ("manager", "E04", 404),
        ("manager", "E01", 403),
        ("admin", "E02", 403),
        ("foreign", "E02", 404),
    ]:
        response = client.put(
            f"{url}/capacity/weeks",
            headers=auth[role],
            json=week_body(employees[code].id, 50),
        )
        assert response.status_code == expected
    for value, band in [
        (0, "available"),
        (79, "available"),
        (80, "full"),
        (100, "full"),
    ]:
        response = client.put(
            f"{url}/capacity/weeks",
            headers=auth["manager"],
            json=week_body(employees["E02"].id, value),
        )
        assert response.status_code == 200, response.text
        assert response.json()["data"][0]["confirmed_percent"] == value
        assert response.json()["data"][0]["band"] == band
    for value in [101, 200]:
        over_resp = client.put(
            f"{url}/capacity/weeks",
            headers=auth["manager"],
            json=week_body(employees["E02"].id, value),
        )
        assert over_resp.status_code == 422
        assert over_resp.json()["detail"]["code"] == "over_capacity"
    for value in [-1, 201, True, 1.5]:
        assert (
            client.put(
                f"{url}/capacity/weeks",
                headers=auth["manager"],
                json=week_body(employees["E02"].id, value),
            ).status_code
            == 422
        )
    # Admin plus a managed-department grant has the same direct-adjustment permission.
    member = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == employees["E02"].org_id,
            OrgMembership.employee_id == employees["E02"].id,
        )
    ).one()
    db.add(RoleGrant(org_id=member.org_id, membership_id=member.id, role="org_admin"))
    db.commit()
    assert (
        client.put(
            f"{url}/capacity/weeks",
            headers=auth["employee"],
            json=week_body(employees["E03"].id, 20),
        ).status_code
        == 403
    )
    db.add(
        RoleGrant(
            org_id=member.org_id,
            membership_id=member.id,
            role="dept_manager",
            department_id=employees["E03"].department_id,
        )
    )
    db.commit()
    assert (
        client.put(
            f"{url}/capacity/weeks",
            headers=auth["employee"],
            json=week_body(employees["E03"].id, 20),
        ).status_code
        == 200
    )


def test_employee_admin_cannot_adjust_own_capacity_weeks(
    capacity: tuple, client: TestClient, db: Session
) -> None:
    url, employees, auth = capacity
    enable(client, capacity)
    admin, report = employees["E02"], employees["E03"]
    member = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == admin.org_id, OrgMembership.employee_id == admin.id
        )
    ).one()
    db.add(RoleGrant(org_id=member.org_id, membership_id=member.id, role="org_admin"))
    db.commit()
    endpoint = f"{url}/capacity/weeks"
    body = week_body(admin.id, 50)
    report_body = week_body(report.id, 20)
    weeks = select(CapacityWeek).where(
        CapacityWeek.org_id == admin.org_id,
        CapacityWeek.week_start == date.fromisoformat(body["start_week"]),
        col(CapacityWeek.employee_id).in_([admin.id, report.id]),
    )

    assert client.put(endpoint, headers=auth["employee"], json=body).status_code == 403
    assert db.exec(weeks).all() == []

    db.add(
        RoleGrant(
            org_id=member.org_id,
            membership_id=member.id,
            role="dept_manager",
            department_id=admin.department_id,
        )
    )
    db.commit()
    assert client.put(endpoint, headers=auth["employee"], json=body).status_code == 403
    assert db.exec(weeks).all() == []
    mixed = {**body, "items": report_body["items"] + body["items"]}
    assert client.put(endpoint, headers=auth["employee"], json=mixed).status_code == 403
    assert db.exec(weeks).all() == []

    response = client.put(endpoint, headers=auth["employee"], json=report_body)
    assert response.status_code == 200, response.text
    stored = db.exec(weeks).one()
    assert (stored.employee_id, stored.other_percent) == (report.id, 20)


def test_jira_reference_and_platform_percent(
    capacity: tuple, db: Session, client: TestClient
) -> None:
    url, employees, auth = capacity
    enable(client, capacity)
    e = employees["E02"]
    mine = f"{url}/capacity/workloads/me"
    db.execute(delete(ExternalIdentity).where(ExternalIdentity.org_id == e.org_id))
    db.commit()
    assert client.get(mine, headers=auth["employee"]).json()["jira_task_count"] is None
    db.add_all(
        [
            ExternalIdentity(
                org_id=e.org_id, employee_id=e.id, source="jira", external_id=account
            )
            for account in ("account-a", "account-b")
        ]
    )
    for source, resolved, people in [
        ("jira", None, [{"id": "account-a", "role": "assignee"}]),
        (
            "jira",
            None,
            [
                {"id": "account-a", "role": "assignee"},
                {"id": "account-b", "role": "assignee"},
            ],
        ),
        ("jira", None, [{"id": "account-a", "role": "reporter"}]),
        ("jira", "2026-01-01", [{"id": "account-a", "role": "assignee"}]),
        ("jira", None, [{"id": "other", "role": "assignee"}]),
        ("csv:test", None, [{"id": "account-a", "role": "assignee"}]),
    ]:
        db.add(
            Task(
                org_id=e.org_id,
                source=source,
                external_key=str(uuid4()),
                title="合成任务",
                attributes={"resolved": resolved, "people": people},
            )
        )
    db.commit()
    # Historical linked Jira tasks alone do not mean the tenant has connected Jira.
    assert client.get(mine, headers=auth["employee"]).json()["jira_task_count"] is None
    db.add(
        SourceConnection(
            org_id=e.org_id, kind="jira", updated_by_user_id=user_id(db, e)
        )
    )
    db.add(
        ExternalIdentity(
            org_id=e.org_id,
            employee_id=employees["E03"].id,
            source="jira",
            external_id="zero-tasks",
        )
    )
    db.commit()
    row = client.get(mine, headers=auth["employee"]).json()
    assert (
        row["jira_task_count"],
        row["platform_percent"],
        row["confirmed_percent"],
        row["band"],
    ) == (2, 0, None, "unconfirmed")
    assert (
        client.put(
            f"{url}/capacity/weeks",
            headers=auth["manager"],
            json=week_body(e.id, 110),
        ).status_code
        == 422
    )
    assert (
        client.put(
            f"{url}/capacity/weeks",
            headers=auth["manager"],
            json=week_body(e.id, 100),
        ).status_code
        == 200
    )
    row = client.get(mine, headers=auth["employee"]).json()
    assert (row["jira_task_count"], row["confirmed_percent"], row["band"]) == (
        2,
        100,
        "full",
    )
    assert client.get(mine, headers=auth["manager"]).json()["jira_task_count"] is None
    listing = client.get(f"{url}/capacity/workloads", headers=auth["manager"]).json()[
        "data"
    ]
    assert (
        next(r for r in listing if r["employee_id"] == str(employees["E03"].id))[
            "jira_task_count"
        ]
        == 0
    )


def test_requests_decisions_notifications_and_no_profile_change(
    capacity: tuple, db: Session, client: TestClient
) -> None:
    url, employees, auth = capacity
    enable(client, capacity)
    org_id = employees["E02"].org_id
    for code in ("E01", "E02"):
        db.add(
            ImBinding(
                org_id=org_id,
                employee_id=employees[code].id,
                platform="feishu",
                external_user_id=code,
                external_chat_id=code,
                bot_identity="synthetic-app",
            )
        )
    db.commit()
    dictionary = client.get(f"{url}/capabilities", headers=auth["admin"]).json()
    params = {"capability_key": dictionary["data"][0]["key"]}

    def snapshot() -> list[dict]:
        results = [
            client.get(
                f"{url}/employees/{employees['E02'].id}/profile",
                headers=auth["manager"],
            ),
            client.get(f"{url}/people-search", params=params, headers=auth["manager"]),
            client.get(
                f"{url}/profile-export",
                params={**params, "format": "json"},
                headers=auth["manager"],
            ),
        ]
        assert all(r.status_code == 200 for r in results)
        return [r.json() for r in results]

    before = snapshot()
    pending_url = f"{url}/capacity/workloads/me/requests"
    assert (
        client.post(
            pending_url,
            headers=auth["employee"],
            json={
                "start_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
                "end_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
                "requested_percent": 50,
                "reason": "PRIVATE_REASON",
                "employee_id": str(employees["E03"].id),
            },
        ).status_code
        == 422
    )
    for approve in (True, False):
        response = client.post(
            pending_url,
            headers=auth["employee"],
            json={
                "start_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
                "end_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
                "requested_percent": 80 if approve else 20,
                "reason": "PRIVATE_REASON",
            },
        )
        assert response.status_code == 200, response.text
        row = response.json()
        assert (
            client.post(
                pending_url,
                headers=auth["employee"],
                json={
                    "start_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
                    "end_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
                    "requested_percent": 50,
                    "reason": "合成原因",
                },
            ).status_code
            == 409
        )
        decision_url = f"{url}/capacity/workload-requests/{row['id']}/decision"
        for role in ("employee", "admin", "foreign"):
            assert (
                client.post(
                    decision_url, headers=auth[role], json={"approve": True}
                ).status_code
                == 404
            )
        assert (
            client.get(
                f"{url}/capacity/workload-requests", headers=auth["admin"]
            ).json()["data"]
            == []
        )
        assert client.get(
            f"{url}/capacity/workload-requests", headers=auth["manager"]
        ).json()["data"]
        if not approve:
            assert (
                client.post(
                    decision_url, headers=auth["manager"], json={"approve": False}
                ).status_code
                == 422
            )
        response = client.post(
            decision_url,
            headers=auth["manager"],
            json={"approve": approve, "note": "PRIVATE_NOTE"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == ("approved" if approve else "returned")
        assert (
            client.post(
                decision_url, headers=auth["manager"], json={"approve": True}
            ).status_code
            == 409
        )
        assert (
            client.get(f"{url}/capacity/workloads/me", headers=auth["employee"]).json()[
                "base_percent"
            ]
            == 80
        )
    assert before == snapshot()
    events = db.exec(
        select(AuditEvent).where(
            AuditEvent.org_id == org_id, AuditEvent.action.startswith("capacity.")
        )
    ).all()
    assert {e.action for e in events} >= {
        "capacity.workload_requested",
        "capacity.workload_request_approved",
        "capacity.workload_request_returned",
    }
    assert all(
        "PRIVATE_" not in str(e.details)
        and e.details["via"] == "web"
        and "client_name" in e.details
        for e in events
    )
    items = db.exec(
        select(InboxItem).where(
            InboxItem.org_id == org_id, InboxItem.kind == InboxKind.CAPACITY
        )
    ).all()
    assert len(items) == 4
    reviewer_id = user_id(db, employees["E01"])
    reviewer_items = [i for i in items if i.recipient_user_id == reviewer_id]
    employee_items = [
        i for i in items if i.recipient_employee_id == employees["E02"].id
    ]
    week = week_body(employees["E02"].id, 0)["start_week"]
    assert [i.message for i in reviewer_items] == [
        f"{WORKLOAD_REVIEW_NOTICE}（周次 {week} 至 {week}）。"
        "请前往「待审批 → 负荷调整」处理。"
    ] * 2
    assert {i.message for i in employee_items} == {
        f"负荷调整申请{result}（周次 {week} 至 {week}）。"
        "请前往「我的负荷」查看处理结果。"
        for result in ("已同意", "已退回")
    }
    assert len(employee_items) == 2
    assert (
        len(
            db.exec(select(ImNotification).where(ImNotification.org_id == org_id)).all()
        )
        == 4
    )
    client.put(
        f"{url}/capacity-settings", headers=auth["admin"], json={"enabled": False}
    )
    assert (
        client.get(f"{url}/capacity/workloads/me", headers=auth["employee"]).status_code
        == 404
    )
    enable(client, capacity)
    assert (
        client.get(f"{url}/capacity/workloads/me", headers=auth["employee"]).json()[
            "base_percent"
        ]
        == 80
    )


@pytest.mark.parametrize(("prior", "later"), [(40, False), (None, False), (40, True)])
def test_workload_approval_rollback_restores_weeks_nere2779(
    capacity: tuple, db: Session, client: TestClient, prior: int | None, later: bool
) -> None:
    url, employees, auth = capacity
    enable(client, capacity)
    org_id, subject = employees["E02"].org_id, employees["E02"]
    start = week_body(subject.id, 0)["start_week"]
    if prior is not None:
        db.add(
            CapacityWeek(
                org_id=org_id,
                employee_id=subject.id,
                week_start=date.fromisoformat(start),
                other_percent=prior,
                confirmed_by_user_id=user_id(db, employees["E01"]),
            )
        )
        db.commit()

    def approve(percent: int) -> str:
        row = client.post(
            f"{url}/capacity/workloads/me/requests",
            headers=auth["employee"],
            json={
                "start_week": start,
                "end_week": start,
                "requested_percent": percent,
                "reason": "合成原因",
            },
        ).json()
        decision = f"{url}/capacity/workload-requests/{row['id']}/decision"
        assert (
            client.post(
                decision, headers=auth["manager"], json={"approve": True}
            ).status_code
            == 200
        )
        return row["id"]

    def week() -> int | None:
        db.expire_all()
        return db.exec(
            select(CapacityWeek.other_percent).where(
                CapacityWeek.org_id == org_id,
                CapacityWeek.employee_id == subject.id,
                CapacityWeek.week_start == date.fromisoformat(start),
            )
        ).one_or_none()

    event = db.exec(
        select(AuditEvent).where(
            AuditEvent.action == "capacity.workload_request_approved",
            AuditEvent.target_id == approve(80),
        )
    ).one()
    assert event.details["employee_id"] == str(subject.id)
    if later:  # a newer confirmation of the same week must survive the rollback
        approve(60)
    path = f"{url}/audit-events/{event.id}/rollback"
    assert client.post(path, headers=auth["admin"]).status_code == (
        409 if later else 200
    )
    assert week() == (60 if later else prior)
    if not later:
        listed = client.get(
            f"{url}/audit-events",
            headers=auth["admin"],
            params={"action": event.action},
        ).json()["data"]
        assert next(e for e in listed if e["id"] == str(event.id))["rolled_back"]
    assert client.post(path, headers=auth["admin"]).status_code == 409


def _request_workload(
    client: TestClient, url: str, headers: dict, week: str, pct: int
) -> str:
    response = client.post(
        f"{url}/capacity/workloads/me/requests",
        headers=headers,
        json={
            "start_week": week,
            "end_week": week,
            "requested_percent": pct,
            "reason": "合成原因",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


@pytest.mark.parametrize("own", [False, True])
def test_workload_rollback_restores_confirmation_and_blocks_self_nere2819(
    capacity: tuple, db: Session, client: TestClient, own: bool
) -> None:
    url, employees, auth = capacity
    enable(client, capacity)
    org_id, subject = employees["E02"].org_id, employees["E02"]
    start = week_body(subject.id, 0)["start_week"]
    stamp, original_by = utc_now() - timedelta(days=29), user_id(db, employees["E01"])
    db.add(
        CapacityWeek(
            org_id=org_id,
            employee_id=subject.id,
            week_start=date.fromisoformat(start),
            other_percent=40,
            confirmed_by_user_id=original_by,
            confirmed_at=stamp,
        )
    )
    db.commit()
    request_id = _request_workload(client, url, auth["employee"], start, 65)
    decision = f"{url}/capacity/workload-requests/{request_id}/decision"
    assert (
        client.post(
            decision, headers=auth["manager"], json={"approve": True}
        ).status_code
        == 200
    )
    event = db.exec(
        select(AuditEvent).where(
            AuditEvent.action == "capacity.workload_request_approved",
            AuditEvent.target_id == request_id,
        )
    ).one()
    snap = event.details["before_weeks"][start]
    assert (snap["confirmed_at"], snap["confirmed_by_user_id"]) == (
        stamp.isoformat(),
        str(original_by),
    )
    path = f"{url}/audit-events/{event.id}/rollback"
    if own:  # an org admin who is also the requester may not undo their own approval
        member = db.exec(
            select(OrgMembership).where(
                OrgMembership.org_id == org_id, OrgMembership.employee_id == subject.id
            )
        ).one()
        db.add(RoleGrant(org_id=org_id, membership_id=member.id, role="org_admin"))
        db.commit()
        assert client.post(path, headers=auth["employee"]).status_code == 403
    else:
        assert client.post(path, headers=auth["admin"]).status_code == 200
    db.expire_all()
    row = db.exec(
        select(CapacityWeek).where(
            CapacityWeek.org_id == org_id,
            CapacityWeek.employee_id == subject.id,
            CapacityWeek.week_start == date.fromisoformat(start),
        )
    ).one()
    if own:
        assert row.other_percent == 65
        return
    # The original (expired) confirmation comes back, so the week is still "stale".
    assert (row.other_percent, row.confirmed_at, row.confirmed_by_user_id) == (
        40,
        stamp,
        original_by,
    )
    load = loads(db, org_id, [subject.id], date.fromisoformat(start), 1)[subject.id][0]
    assert load.status == "stale"


def test_workload_projection_blocks_total_over_100_nere2819(
    capacity: tuple, db: Session, client: TestClient
) -> None:
    url, employees, auth = capacity
    enable(client, capacity)
    subject, oid = employees["E02"], employees["E02"].org_id
    start = week_body(subject.id, 0)["start_week"]
    booked = date.fromisoformat(start)
    goal = CollabGoal(
        org_id=oid,
        title="Synthetic",
        target_start=booked,
        target_end=booked,
        owner_user_id=user_id(db, employees["E01"]),
    )
    db.add(goal)
    db.flush()
    work = CollabWork(
        org_id=oid,
        goal_id=goal.id,
        title="Synthetic",
        window_start=booked,
        window_end=booked,
    )
    db.add(work)
    db.flush()
    db.add(
        CollabCommitment(
            org_id=oid,
            goal_id=goal.id,
            work_id=work.id,
            employee_id=subject.id,
            start_date=booked,
            end_date=booked,
            allocation_percent=30,
        )
    )
    db.commit()
    for percent, total, status in [(85, 115, 422), (70, 100, 200)]:
        request_id = _request_workload(client, url, auth["employee"], start, percent)
        listed = next(
            r
            for r in client.get(
                f"{url}/capacity/workload-requests", headers=auth["manager"]
            ).json()["data"]
            if r["id"] == request_id
        )
        assert (
            listed["projected_max_total_percent"],
            listed["has_platform_baseline"],
        ) == (total, True)
        decision = f"{url}/capacity/workload-requests/{request_id}/decision"
        answer = client.post(decision, headers=auth["manager"], json={"approve": True})
        assert answer.status_code == status, answer.text
        if (
            status == 422
        ):  # nothing written, still pending, and it can still be returned
            assert db.get(CapacityWorkloadRequest, UUID(request_id)).status == "pending"
            assert not db.exec(
                select(CapacityWeek).where(CapacityWeek.employee_id == subject.id)
            ).all()
            returned = client.post(
                decision,
                headers=auth["manager"],
                json={"approve": False, "note": "超限"},
            )
            assert returned.status_code == 200, returned.text


def test_projection_only_loads_requested_employee_weeks_nere2819(
    capacity: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.domains.capacity import workload_requests as wr

    _, employees, _ = capacity
    a, b = employees["E02"], employees["E03"]
    first, last = date(2027, 1, 4), date(2027, 7, 5)
    rows = [
        CapacityWorkloadRequest(
            org_id=a.org_id,
            employee_id=a.id,
            requested_percent=85,
            reason="合成",
            start_week=first,
            end_week=first + timedelta(weeks=1),
        ),
        CapacityWorkloadRequest(
            org_id=b.org_id,
            employee_id=b.id,
            requested_percent=20,
            reason="合成",
            start_week=last,
            end_week=last,
        ),
    ]
    real, calls = wr.calendar.loads, []

    def spy(*args: object, **kwargs: object) -> dict:
        out = real(*args, **kwargs)
        calls.append(sum(len(weeks) for weeks in out.values()))
        return out

    monkeypatch.setattr(wr.calendar, "loads", spy)
    result = wr._projections(db, a.org_id, rows)
    assert result == {rows[0].id: (85, True), rows[1].id: (20, True)}
    # One batched call, and only the 3 requested person-weeks (not 2 x 27 weeks).
    assert calls == [3]


def test_delegation_expiry_and_inactive_employee(
    capacity: tuple, db: Session, client: TestClient
) -> None:
    url, employees, auth = capacity
    enable(client, capacity)
    manager, delegate = user_id(db, employees["E01"]), user_id(db, employees["E05"])
    line = ReportingLine(
        org_id=employees["E01"].org_id,
        employee_id=employees["E01"].id,
        manager_employee_id=employees["E05"].id,
    )
    db.add(line)
    db.commit()
    pending = client.post(
        f"{url}/capacity/workloads/me/requests",
        headers=auth["employee"],
        json={
            "start_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
            "end_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
            "requested_percent": 70,
            "reason": "合成原因",
        },
    ).json()
    delegate_headers = headers(db, employees["E05"])
    decision = f"{url}/capacity/workload-requests/{pending['id']}/decision"
    assert client.get(
        f"{url}/capacity/workload-requests", headers=delegate_headers
    ).json()["data"]
    line.valid_to = utc_now()
    db.add(line)
    db.commit()
    assert (
        client.post(
            decision, headers=delegate_headers, json={"approve": True}
        ).status_code
        == 404
    )
    line.valid_to = None
    db.add(line)
    db.commit()
    row = client.post(decision, headers=delegate_headers, json={"approve": True}).json()
    assert row["decided_for_user_id"] == str(manager)
    assert row["decided_by_user_id"] == str(delegate)
    audit = db.exec(
        select(AuditEvent).where(
            AuditEvent.org_id == employees["E01"].org_id,
            AuditEvent.action == "capacity.workload_request_approved",
        )
    ).one()
    assert audit.details["acting_for_user_id"] == str(manager)
    assert audit.details["delegation_mode"] == "org_hierarchy"
    callback = db.exec(
        select(InboxItem).where(
            InboxItem.org_id == employees["E01"].org_id,
            InboxItem.recipient_user_id == manager,
            InboxItem.message.contains("代为审批"),
        )
    ).one()
    assert employees["E02"].display_name in callback.message
    assert client.get(
        f"{url}/capacity/workload-requests", headers=delegate_headers
    ).json()["data"]
    employees["E02"].employment_status = "inactive"
    db.add(employees["E02"])
    db.commit()
    assert (
        client.put(
            f"{url}/capacity/weeks",
            headers=auth["manager"],
            json=week_body(employees["E02"].id, 10),
        ).status_code
        == 404
    )


@pytest.mark.parametrize("span", [1, 10, None])  # None: legacy request without weeks
def test_workload_request_preview_follows_decision_authority_nere2792(
    capacity: tuple, db: Session, client: TestClient, span: int | None
) -> None:
    url, employees, auth = capacity
    enable(client, capacity)
    subject, delegate_employee = employees["E02"], employees["E05"]
    first = date.fromisoformat(week_body(subject.id, 0)["start_week"])
    count = span or 1
    last = first + timedelta(weeks=count - 1)
    created = client.post(
        f"{url}/capacity/workloads/me/requests",
        headers=auth["employee"],
        json={
            "start_week": first.isoformat(),
            "end_week": last.isoformat(),
            "requested_percent": 70,
            "reason": "合成原因",
        },
    )
    assert created.status_code == 200, created.text
    request_id = created.json()["id"]
    if span is None:
        row = db.get(CapacityWorkloadRequest, UUID(request_id))
        assert row is not None
        row.start_week = row.end_week = None
        db.add(row)
        db.commit()
    assert (
        client.put(
            f"{url}/capacity/weeks",
            headers=auth["manager"],
            json=week_body(subject.id, 30),
        ).status_code
        == 200
    )
    preview = f"{url}/capacity/workload-requests/{request_id}/preview"
    delegate = headers(db, delegate_employee)
    assert client.get(preview, headers=delegate).status_code == 404  # no authority yet
    line = ReportingLine(
        org_id=employees["E01"].org_id,
        employee_id=employees["E01"].id,
        manager_employee_id=delegate_employee.id,
    )
    db.add(line)
    # A real platform commitment: 10% on the single week, 30% on week 9 of the 10-week request.
    offset, percent = (8, 30) if count == 10 else (0, 10)
    booked = first + timedelta(weeks=offset)
    oid = subject.org_id
    goal = CollabGoal(
        org_id=oid,
        title="Synthetic",
        target_start=booked,
        target_end=booked,
        owner_user_id=user_id(db, employees["E01"]),
    )
    db.add(goal)
    db.flush()
    work = CollabWork(
        org_id=oid,
        goal_id=goal.id,
        title="Synthetic",
        window_start=booked,
        window_end=booked,
    )
    db.add(work)
    db.flush()
    db.add(
        CollabCommitment(
            org_id=oid,
            goal_id=goal.id,
            work_id=work.id,
            employee_id=subject.id,
            start_date=booked,
            end_date=booked,
            allocation_percent=percent,
        )
    )
    db.commit()
    response = client.get(preview, headers=delegate)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body == {
        "request_id": request_id,
        "employee_id": str(subject.id),
        "start_week": first.isoformat(),
        "end_week": last.isoformat(),
        "weeks": [
            {
                "week_start": (first + timedelta(weeks=i)).isoformat(),
                "other_percent": 30 if i == 0 else None,
                "platform_percent": percent if i == offset else 0,
            }
            for i in range(count)
        ],
    }
    # The delegate may review this request but never opens the team matrix.
    assert client.get(f"{url}/capacity/workloads", headers=delegate).status_code == 403
    for actor, target in [
        (auth["employee"], preview),  # the requester is never their own reviewer
        (auth["foreign"], preview),
        (delegate, f"{url}/capacity/workload-requests/{uuid4()}/preview"),
    ]:
        assert client.get(target, headers=actor).status_code == 404
    line.valid_to = utc_now()
    db.add(line)
    db.commit()
    assert (
        client.get(preview, headers=delegate).status_code == 404
    )  # delegation expired


def test_tools_use_shared_services() -> None:
    assert [(t.name, t.writes) for t in CAPACITY_TOOLS] == [
        ("list_capacity_departments", False),
        ("get_my_workload", False),
        ("request_workload_change", True),
    ]


def test_concurrent_requests_and_decisions(capacity: tuple, client: TestClient) -> None:
    url, _, auth = capacity
    enable(client, capacity)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(
                lambda _: client.post(
                    f"{url}/capacity/workloads/me/requests",
                    headers=auth["employee"],
                    json={
                        "start_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
                        "end_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
                        "requested_percent": 30,
                        "reason": "合成并发申请",
                    },
                ),
                range(2),
            )
        )
    assert sorted(r.status_code for r in responses) == [200, 409]
    request_id = next(r.json()["id"] for r in responses if r.status_code == 200)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(
                lambda _: client.post(
                    f"{url}/capacity/workload-requests/{request_id}/decision",
                    headers=auth["manager"],
                    json={"approve": True},
                ),
                range(2),
            )
        )
    assert sorted(r.status_code for r in responses) == [200, 409]


def test_direct_adjustment_notifies_employee(
    capacity: tuple, db: Session, client: TestClient
) -> None:
    url, employees, auth = capacity
    enable(client, capacity)
    subject = employees["E02"]
    db.add(
        ImBinding(
            org_id=subject.org_id,
            employee_id=subject.id,
            platform="feishu",
            external_user_id="synthetic",
            external_chat_id="synthetic",
            bot_identity="synthetic",
        )
    )
    db.commit()
    result = client.put(
        f"{url}/capacity/weeks",
        headers=auth["manager"],
        json=week_body(subject.id, 20),
    )
    assert result.status_code == 200
    item = db.exec(
        select(InboxItem).where(
            InboxItem.org_id == subject.org_id, InboxItem.kind == InboxKind.CAPACITY
        )
    ).one()
    week = week_body(subject.id, 20)["start_week"]
    assert item.recipient_employee_id == subject.id
    assert item.message == (
        f"团队负荷已更新（周次 {week} 至 {week}）。请前往「我的负荷」核对。"
    )
    assert db.exec(
        select(ImNotification).where(
            ImNotification.org_id == subject.org_id,
            ImNotification.inbox_item_id == item.id,
        )
    ).one()
    audit = db.exec(
        select(AuditEvent).where(
            AuditEvent.org_id == subject.org_id,
            AuditEvent.action == "capacity.workload_adjusted",
        )
    ).one()
    assert audit.details == {
        "before_percent": None,
        "after_percent": 20,
        "week_start": week_body(subject.id, 20)["start_week"],
        "via": "web",
        "client_name": None,
    }


@pytest.mark.parametrize("loss", ["grant", "delegation", "department"])
def test_processed_requests_require_current_authority(
    capacity: tuple, db: Session, client: TestClient, loss: str
) -> None:
    url, employees, auth = capacity
    enable(client, capacity)
    manager = user_id(db, employees["E01"])
    actor = auth["manager"]
    line = ReportingLine(
        org_id=employees["E01"].org_id,
        employee_id=employees["E01"].id,
        manager_employee_id=employees["E05"].id,
    )
    if loss == "delegation":
        db.add(line)
        db.commit()
        actor = headers(db, employees["E05"])
    response = client.post(
        f"{url}/capacity/workloads/me/requests",
        headers=auth["employee"],
        json={
            "start_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
            "end_week": week_body(capacity[1]["E02"].id, 0)["start_week"],
            "requested_percent": 40,
            "reason": "PRIVATE_HISTORY_REASON",
        },
    )
    assert response.status_code == 200
    request_id = response.json()["id"]
    decision = f"{url}/capacity/workload-requests/{request_id}/decision"
    assert (
        client.post(decision, headers=actor, json={"approve": True}).status_code == 200
    )
    listing = f"{url}/capacity/workload-requests"
    assert [r["id"] for r in client.get(listing, headers=actor).json()["data"]] == [
        request_id
    ]
    if loss == "grant":
        member = db.exec(
            select(OrgMembership).where(
                OrgMembership.org_id == employees["E01"].org_id,
                OrgMembership.user_id == manager,
            )
        ).one()
        db.execute(
            delete(RoleGrant).where(
                RoleGrant.org_id == member.org_id,
                RoleGrant.membership_id == member.id,
                RoleGrant.role == "dept_manager",
            )
        )
    elif loss == "delegation":
        line.valid_to = utc_now()
        db.add(line)
    else:
        employees["E02"].department_id = employees["E04"].department_id
        db.add(employees["E02"])
    db.commit()
    result = client.get(listing, headers=actor)
    assert result.json() == {"data": [], "count": 0}
    assert "PRIVATE_HISTORY_REASON" not in result.text
    assert (
        client.post(decision, headers=actor, json={"approve": True}).status_code == 404
    )
    # The requester retains access to their own history through the self endpoint.
    own = client.get(f"{url}/capacity/workloads/me", headers=auth["employee"])
    assert own.json()["requests"][0]["id"] == request_id
    if loss == "delegation":
        # The original reviewer may see decisions made on their behalf while authorized.
        assert [
            r["id"] for r in client.get(listing, headers=auth["manager"]).json()["data"]
        ] == [request_id]


# Merged from test_m6_capacity_request_names.py.
@pytest.mark.parametrize("reviewer", ["manager", "delegate", "fallback"])
def test_workload_request_names(
    capacity: tuple, db: Session, client: TestClient, reviewer: str
) -> None:
    url, employees, auth = capacity
    enable(client, capacity)
    org_id = employees["E02"].org_id
    actor = auth["manager"]
    if reviewer == "delegate":
        db.add(
            ReportingLine(
                org_id=org_id,
                employee_id=employees["E01"].id,
                manager_employee_id=employees["E05"].id,
            )
        )
        actor = headers(db, employees["E05"])
    elif reviewer == "fallback":
        db.execute(
            delete(RoleGrant).where(
                RoleGrant.org_id == org_id, RoleGrant.role == "dept_manager"
            )
        )
        actor = auth["admin"]
    expected = {}
    for code in ("E02", "E03"):
        row = CapacityWorkloadRequest(
            org_id=org_id,
            employee_id=employees[code].id,
            requested_percent=60,
            reason="合成调整原因",
        )
        db.add(row)
        expected[str(row.id)] = employees[code].display_name
    db.commit()
    listing = f"{url}/capacity/workload-requests"
    response = client.get(listing, headers=actor)
    assert response.status_code == 200, response.text
    rows = response.json()["data"]
    assert {row["id"]: row.get("employee_name") for row in rows} == expected
    for outsider in (
        auth["manager" if reviewer == "fallback" else "admin"],
        auth["employee"],
    ):
        result = client.get(listing, headers=outsider)
        assert result.status_code == 200
        assert result.json() == {"data": [], "count": 0}
    assert client.get(listing, headers=auth["foreign"]).status_code == 404


@pytest.mark.parametrize(
    "mode,needs_manager",
    [(ApprovalMode.MANAGER_ROUTED, True), (ApprovalMode.DIRECT_CONSENT, False)],
)
def test_department_scoped_redacted_summaries_zero_leak_nere2693(
    capacity: tuple,
    client: TestClient,
    db: Session,
    mode: ApprovalMode,
    needs_manager: bool,
) -> None:
    import json

    url, employees, auth = capacity
    enable(client, capacity)
    setting = db.exec(
        select(CapacitySetting).where(CapacitySetting.org_id == employees["E01"].org_id)
    ).one()
    setting.approval_mode = mode  # NERE-2750: follows the enterprise approval mode
    db.add(setting)
    db.commit()
    res = client.get(f"{url}/capacity/workloads", headers=auth["manager"])
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload["data"] and all(
        isinstance(row["department_path"], list) for row in payload["data"]
    )
    summaries = payload["redacted_department_summaries"]
    assert summaries
    assert all(s["manager_approval_required"] is needs_manager for s in summaries)
    raw = json.dumps(payload, ensure_ascii=False)
    redacted_raw = json.dumps(summaries, ensure_ascii=False)
    vis_ids = {row["employee_id"] for row in payload["data"]}
    vis_names = {row["employee_name"] for row in payload["data"]}
    foreign_emps = [e for e in employees.values() if str(e.id) not in vis_ids]
    assert foreign_emps
    for emp in foreign_emps:
        assert str(emp.id) not in raw
        assert emp.display_name not in redacted_raw
        if emp.display_name not in vis_names:
            assert emp.display_name not in raw


def test_open_visibility_workloads_unavailability_write_guards_and_query_count_nere4015(
    capacity: tuple,
    client: TestClient,
    db: Session,
) -> None:
    """NERE-4015 C1/C2/C5/C8/C10/C12: open-mode cross-dept read, strict write blocks, and O(1) SQL."""
    from sqlalchemy import event

    from app.authz.deps import get_org_principal
    from app.core.db import engine
    from app.domains import scheduling_core as sc
    from app.domains.admin.coverage import read_coverage
    from app.domains.capacity.models import CapacityUnavailability, VisibilityMode
    from app.domains.capacity.workload_views import list_workloads
    from app.domains.collab.policy import ApprovalPolicy, ApprovalRole
    from app.domains.org.models import Department, EmploymentStatus
    from app.domains.org.service import list_employees
    from app.models import User

    url, employees, auth = capacity
    enable(client, capacity)
    org_id = employees["E01"].org_id
    other_emp = employees["E05"]
    assert other_emp.department_id != employees["E01"].department_id

    # Switch to visibility_mode=open
    res = client.put(
        f"{url}/collab/settings",
        headers=auth["admin"],
        json={"visibility_mode": "open", "approval_mode": "manager_routed"},
    )
    assert res.status_code == 200, res.text

    # C1: GET /capacity/workloads (all + cross-dept filter) returns 200 with empty redacted summaries
    all_res = client.get(f"{url}/capacity/workloads", headers=auth["manager"])
    assert all_res.status_code == 200, all_res.text
    all_body = all_res.json()
    assert all_body["redacted_department_summaries"] == []
    all_ids = {r["employee_id"] for r in all_body["data"]}
    assert str(employees["E02"].id) in all_ids
    assert str(other_emp.id) in all_ids

    dept_res = client.get(
        f"{url}/capacity/workloads",
        params={"department_id": str(other_emp.department_id)},
        headers=auth["manager"],
    )
    assert dept_res.status_code == 200, dept_res.text
    dept_ids = {r["employee_id"] for r in dept_res.json()["data"]}
    assert str(other_emp.id) in dept_ids
    assert str(employees["E02"].id) not in dept_ids

    # C2: Cross-dept unavailability read returns 200 with can_delete=False
    week = week_start(utc_now().astimezone(ZoneInfo("Asia/Shanghai")).date())
    other_headers = headers(db, other_emp)
    created_unavail = client.post(
        f"{url}/capacity/unavailability",
        headers=other_headers,
        json={
            "employee_id": str(other_emp.id),
            "start_date": week.isoformat(),
            "end_date": (week + timedelta(days=1)).isoformat(),
        },
    )
    assert created_unavail.status_code == 200, created_unavail.text
    unavail_id = created_unavail.json()["id"]

    unavail_res = client.get(
        f"{url}/capacity/unavailability",
        params={
            "employee_id": str(other_emp.id),
            "from": week.isoformat(),
            "to": (week + timedelta(days=6)).isoformat(),
        },
        headers=auth["manager"],
    )
    assert unavail_res.status_code == 200, unavail_res.text
    items = unavail_res.json()["data"]
    assert len(items) == 1 and items[0]["id"] == unavail_id
    assert all(item["can_delete"] is False for item in items)

    # C5: All cross-dept write paths remain strictly blocked (403/404) with zero DB mutation
    before_weeks = db.exec(
        select(CapacityWeek).where(
            CapacityWeek.org_id == org_id, CapacityWeek.employee_id == other_emp.id
        )
    ).all()
    before_forecasts = db.exec(
        select(CapacityWeekForecast).where(
            CapacityWeekForecast.org_id == org_id,
            CapacityWeekForecast.employee_id == other_emp.id,
        )
    ).all()
    before_unavails = db.exec(
        select(CapacityUnavailability).where(
            CapacityUnavailability.org_id == org_id,
            CapacityUnavailability.employee_id == other_emp.id,
        )
    ).all()

    write_probes = [
        ("put", f"{url}/capacity/weeks", week_body(other_emp.id, 60), None),
        (
            "get",
            f"{url}/capacity/weeks/carry-over/preview",
            None,
            {"department_id": str(other_emp.department_id)},
        ),
        (
            "post",
            f"{url}/capacity/weeks/carry-over",
            {
                "items": [
                    {
                        "employee_id": str(other_emp.id),
                        "baseline_week_start": week.isoformat(),
                        "week_start": (week + timedelta(weeks=1)).isoformat(),
                        "other_percent": 50,
                    }
                ]
            },
            None,
        ),
        (
            "post",
            f"{url}/capacity/unavailability",
            {
                "employee_id": str(other_emp.id),
                "start_date": (week + timedelta(days=2)).isoformat(),
                "end_date": (week + timedelta(days=2)).isoformat(),
            },
            None,
        ),
        ("delete", f"{url}/capacity/unavailability/{unavail_id}", None, None),
        (
            "put",
            f"{url}/capacity/forecasts",
            {
                "employee_id": str(other_emp.id),
                "start_week": week.isoformat(),
                "end_week": week.isoformat(),
                "forecast_other_percent": 50,
            },
            None,
        ),
        (
            "delete",
            f"{url}/capacity/forecasts",
            None,
            {
                "employee_id": str(other_emp.id),
                "start_week": week.isoformat(),
                "end_week": week.isoformat(),
            },
        ),
        (
            "post",
            f"{url}/capacity/forecasts/refresh",
            None,
            {"department_id": str(other_emp.department_id)},
        ),
        (
            "post",
            f"{url}/employees/{other_emp.id}/profile/direct-edits",
            {
                "base_revision": None,
                "items": [
                    {
                        "op": "add",
                        "capability_key": "backend_api",
                        "statement": "越权写入",
                    }
                ],
            },
            None,
        ),
    ]
    for method, path, body, params in write_probes:
        resp = client.request(
            method, path, headers=auth["manager"], json=body, params=params
        )
        assert resp.status_code in (403, 404), (
            f"{method} {path} unexpectedly returned {resp.status_code}: {resp.text}"
        )

    db.expire_all()
    assert len(
        db.exec(
            select(CapacityWeek).where(
                CapacityWeek.org_id == org_id,
                CapacityWeek.employee_id == other_emp.id,
            )
        ).all()
    ) == len(before_weeks)
    assert len(
        db.exec(
            select(CapacityWeekForecast).where(
                CapacityWeekForecast.org_id == org_id,
                CapacityWeekForecast.employee_id == other_emp.id,
            )
        ).all()
    ) == len(before_forecasts)
    assert len(
        db.exec(
            select(CapacityUnavailability).where(
                CapacityUnavailability.org_id == org_id,
                CapacityUnavailability.employee_id == other_emp.id,
            )
        ).all()
    ) == len(before_unavails)

    # Cross-dept collab approval plan still requires manager_of_person + self_consent dual-sign
    mgr_user = db.exec(
        select(User).where(User.email == "manager.platform@demo.example.com")
    ).one()
    mgr_principal = get_org_principal(org_id, mgr_user, db)
    work_end = week + timedelta(days=4)
    patch = sc.GraphPatch(
        ops=(
            sc.UpsertCommitment(
                commitment=sc.CommitmentEdge(
                    commitment_id="c-cross",
                    work_id="w-cross",
                    person_id=str(other_emp.id),
                    allocation_percent=20,
                    start_date=week,
                    end_date=work_end,
                )
            ),
        )
    )
    plan = ApprovalPolicy.resolve_required_approvals(
        db,
        org_id=org_id,
        mode=ApprovalMode.MANAGER_ROUTED,
        proposer=mgr_principal,
        goal_owner_user_id=mgr_user.id,
        goal_window=(week, work_end),
        graph=sc.WorldGraph(),
        patch=patch,
    )
    assert plan.can_direct_commit is False
    roles_required = {req.approval_role for req in plan.required_approvals}
    assert {ApprovalRole.MANAGER_OF_PERSON, ApprovalRole.SELF_CONSENT} <= roles_required

    # C10: Cross-tenant queries remain 404 with 0 PII
    for path, params in (
        (f"{url}/capacity/workloads", None),
        (
            f"{url}/capacity/unavailability",
            {
                "employee_id": str(other_emp.id),
                "from": week.isoformat(),
                "to": (week + timedelta(days=6)).isoformat(),
            },
        ),
    ):
        foreign_resp = client.get(path, params=params, headers=auth["foreign"])
        assert foreign_resp.status_code == 404
        assert other_emp.display_name not in foreign_resp.text

    # C12: O(1) SQL query count invariance for list_workloads / list_employees / read_coverage
    def count_sql(fn: object) -> int:
        queries: list[str] = []

        def listener(*args: object) -> None:
            queries.append(str(args[2]))

        with Session(engine) as fresh:
            event.listen(engine, "before_cursor_execute", listener)
            try:
                fn(fresh)  # type: ignore[operator]
            finally:
                event.remove(engine, "before_cursor_execute", listener)
        return len(queries)

    before_counts = {
        "workloads": count_sql(lambda s: list_workloads(mgr_principal, s)),
        "employees": count_sql(
            lambda s: list_employees(
                s, mgr_principal, department_id=None, q=None, skip=0, limit=100
            )
        ),
        "coverage": count_sql(lambda s: read_coverage(s, mgr_principal)),
    }
    extra_dept = Department(org_id=org_id, name="合成压测跨部门")
    db.add(extra_dept)
    db.flush()
    db.add_all(
        [
            Employee(
                org_id=org_id,
                department_id=extra_dept.id,
                display_name=f"合成压测员工 {idx}",
                employment_status=EmploymentStatus.ACTIVE,
            )
            for idx in range(25)
        ]
    )
    db.commit()
    after_counts = {
        "workloads": count_sql(lambda s: list_workloads(mgr_principal, s)),
        "employees": count_sql(
            lambda s: list_employees(
                s, mgr_principal, department_id=None, q=None, skip=0, limit=100
            )
        ),
        "coverage": count_sql(lambda s: read_coverage(s, mgr_principal)),
    }
    assert after_counts == before_counts

    # C8: Switch back to department_scoped restores full privacy isolation
    res = client.put(
        f"{url}/collab/settings",
        headers=auth["admin"],
        json={
            "visibility_mode": VisibilityMode.DEPARTMENT_SCOPED.value,
            "approval_mode": "manager_routed",
        },
    )
    assert res.status_code == 200, res.text
    scoped_res = client.get(f"{url}/capacity/workloads", headers=auth["manager"])
    assert scoped_res.status_code == 200
    scoped_body = scoped_res.json()
    assert str(other_emp.id) not in {r["employee_id"] for r in scoped_body["data"]}
    assert scoped_body["redacted_department_summaries"]
    assert str(other_emp.id) not in scoped_res.text
    assert "合成压测员工" not in scoped_res.text
    assert other_emp.display_name not in str(
        scoped_body["redacted_department_summaries"]
    )
    assert (
        client.get(
            f"{url}/capacity/workloads",
            params={"department_id": str(other_emp.department_id)},
            headers=auth["manager"],
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"{url}/capacity/unavailability",
            params={
                "employee_id": str(other_emp.id),
                "from": week.isoformat(),
                "to": (week + timedelta(days=6)).isoformat(),
            },
            headers=auth["manager"],
        ).status_code
        == 404
    )
