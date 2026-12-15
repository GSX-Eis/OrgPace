from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import event
from sqlmodel import Session, select

from app.authz.deps import get_org_principal
from app.authz.policies import OrgAdminRequired
from app.core.db import engine
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.audit.rollback import rollback_policy_event
from app.domains.audit.service import list_events
from app.domains.base import utc_now
from app.domains.capability.models import CapabilitySchemaVersion
from app.domains.capability.templates import get_template
from app.domains.collab.models import CollabGoal, GoalStatus
from app.domains.collab.settings import read_collab_settings
from app.domains.drafting.models import UpdateSetting
from app.domains.drafting.reminders import dispatch_due_reminders
from app.domains.org.models import (
    Department,
    Employee,
    EmploymentStatus,
    ExternalIdentity,
    OrgMembership,
    Role,
    RoleGrant,
    RosterImport,
)
from tests.authz.test_tenant_access import headers, tenant_data  # noqa: F401


@pytest.fixture
def audit_data(
    request: pytest.FixtureRequest, db: Session, client: TestClient
) -> tuple:
    orgs, depts, _, users = request.getfixturevalue("tenant_data")
    url = f"/api/v1/orgs/{orgs[0].id}"

    def add(
        action: str = "test",
        kind: str = "user",
        target: object = None,
        details: dict | None = None,
        actor: str | None = None,
        actor_type: ActorKind = ActorKind.USER,
        org_id: UUID | None = orgs[0].id,
    ) -> AuditEvent:
        e = AuditEvent(
            org_id=org_id,
            actor_type=actor_type,
            actor_id=actor or str(users[0].id),
            action=action,
            target_type=kind,
            target_id=str(target),
            details=details or {},
        )
        db.add(e)
        db.flush()
        return e

    def get(**params: str | int) -> Response:
        db.commit()
        return client.get(
            f"{url}/audit-events", headers=headers(users[0]), params=params
        )

    return orgs, depts, users, url, add, get


def test_filters_and_permissions(
    audit_data: tuple, db: Session, client: TestClient
) -> None:
    orgs, _, users, url, add, get = audit_data
    now = utc_now()
    events = []
    for i, action in enumerate(
        [
            "account.issued",
            "account.enabled",
            "role.granted",
            "a%.test",
            "ax.test",
            "a_.test",
            "ab.test",
        ]
    ):
        e = add(action)
        e.created_at = now + timedelta(seconds=i // 2)
        events.append(e)
    add("account.issued", org_id=orgs[1].id)
    platform = add("account.issued", org_id=None)
    events.append(add("cli", actor_type=ActorKind.CLI))
    membership = db.exec(
        select(OrgMembership).where(OrgMembership.user_id == users[3].id)
    ).one()
    db.add(
        RoleGrant(org_id=orgs[1].id, membership_id=membership.id, role=Role.ORG_ADMIN)
    )
    result = get().json()
    assert result["count"] == 8
    assert [e["id"] for e in result["data"]] == [
        str(e.id)
        for e in sorted(events, key=lambda e: (e.created_at, e.id), reverse=True)
    ]
    assert get(skip=2, limit=2).json() == {"data": result["data"][2:4], "count": 8}
    for action, count in (
        ("account.issued", 1),
        ("account.", 2),
        ("a%.", 1),
        ("a_.", 1),
    ):
        assert get(action=action).json()["count"] == count
    assert get(actor_user_id=str(users[0].id)).json()["count"] == 7
    assert get(actor_user_id=str(users[2].id)).json()["count"] == 0
    assert (
        get(
            action="account.",
            since=now.isoformat(),
            until=(now + timedelta(seconds=1)).isoformat(),
        ).json()["count"]
        == 2
    )
    for params in (
        {"since": "2026-01-01T00:00:00"},
        {"until": "2026-01-01T00:00:00"},
        {"skip": -1},
        {"limit": 0},
        {"limit": 101},
    ):
        assert get(**params).status_code == 422
    for index, status in ((1, 403), (2, 403), (3, 404)):
        assert (
            client.get(f"{url}/audit-events", headers=headers(users[index])).status_code
            == status
        )
    assert client.get(f"{url}/audit-events").status_code == 401
    db.delete(platform)
    db.commit()


def test_labels_and_role_details(
    audit_data: tuple, db: Session, client: TestClient
) -> None:
    orgs, depts, users, url, add, get = audit_data
    users[2].full_name = "合成员工"
    depts[1].parent_department_id = depts[0].id
    db.add_all([users[2], depts[1]])
    db.commit()
    auth = headers(users[0])
    granted = client.post(
        f"{url}/role-grants",
        headers=auth,
        json={
            "user_id": str(users[2].id),
            "role": "dept_manager",
            "department_id": str(depts[1].id),
        },
    )
    assert granted.status_code == 200
    grant_id = granted.json()["id"]
    old_id = add(kind="role_grant", target=grant_id, details={"id": grant_id}).id
    expected = f"合成员工（{users[2].username}） · 部门经理 · {depts[0].name} / {depts[1].name}"
    assert (
        next(e for e in get().json()["data"] if e["id"] == str(old_id))["target_label"]
        == expected
    )
    assert (
        client.delete(f"{url}/role-grants/{grant_id}", headers=auth).status_code == 200
    )
    result = {e["id"]: e for e in get().json()["data"]}
    assert result[str(old_id)]["target_label"] is None
    for e in result.values():
        if e["action"] in ("role.granted", "role.revoked"):
            assert e["target_label"] == expected
            assert e["details"] == {
                "id": grant_id,
                "user_id": str(users[2].id),
                "role": "dept_manager",
                "department_id": str(depts[1].id),
            }
    schema = db.exec(
        select(CapabilitySchemaVersion).where(
            CapabilitySchemaVersion.org_id == orgs[0].id
        )
    ).one()
    imported = RosterImport(
        org_id=orgs[0].id,
        filename="合成名单.csv",
        file_sha256="test",
        rows=[],
        column_mapping={},
        issues=[],
        summary={},
        base_revision=0,
        uploaded_by_user_id=users[0].id,
    )
    db.add(imported)
    db.flush()
    targets = [
        ("user", users[2].id, {}, f"合成员工（{users[2].username}）"),
        ("user", users[3].id, {}, None),
        ("user", uuid4(), {}, None),
        ("organization", orgs[0].id, {}, orgs[0].name),
        ("organization", orgs[1].id, {}, None),
        (
            "capability_schema_version",
            schema.id,
            {"template_id": "tech-rnd"},
            f"{get_template('tech-rnd').entry.name} · 第 1 版",
        ),
        ("capability_schema_version", schema.id, {}, "第 1 版"),
        ("roster_import", imported.id, {}, "合成名单.csv"),
        ("other", "invalid-id", {}, None),
        (
            "role_grant",
            uuid4(),
            {"user_id": str(users[2].id), "role": "org_admin"},
            f"合成员工（{users[2].username}） · 企业管理员",
        ),
    ]
    labels = {
        add(kind=kind, target=target, details=details).id: label
        for kind, target, details, label in targets
    }
    missing = add(actor=str(uuid4())).id
    no_name = add(target=users[0].id).id
    result = {e["id"]: e for e in get().json()["data"]}
    assert result[str(no_name)]["target_label"] == users[0].username
    assert result[str(missing)]["actor"] is None
    for id_, label in labels.items():
        assert result[str(id_)]["target_label"] == label
    schema_event = next(
        e
        for e in result.values()
        if e["target_type"] == "capability_schema_version"
        and e["details"].get("template_id") == "tech-rnd"
    )
    without_names = {
        str(e.id): e.target_label for e in list_events(db, orgs[0].id, limit=50).data
    }
    assert without_names[schema_event["id"]] == "第 1 版"
    with_names = {
        str(e.id): e.target_label
        for e in list_events(
            db,
            orgs[0].id,
            limit=50,
            template_names={"tech-rnd": get_template("tech-rnd").entry.name},
        ).data
    }
    assert (
        with_names[schema_event["id"]]
        == f"{get_template('tech-rnd').entry.name} · 第 1 版"
    )
    assert result[str(no_name)]["actor"] == {
        "user_id": str(users[0].id),
        "username": users[0].username,
        "full_name": users[0].full_name,
    }


def test_query_count(audit_data: tuple, db: Session) -> None:
    orgs, _, users, _, add, _ = audit_data
    org_id = orgs[0].id
    for _ in range(50):
        add("account.issued", target=users[2].id)
    db.commit()
    counts = []
    statements: list[object] = []

    def count_query(*args: object) -> None:
        statements.append(args[2])

    for limit in (5, 50):
        statements.clear()
        with Session(engine) as session:
            event.listen(engine, "before_cursor_execute", count_query)
            try:
                page = list_events(session, org_id, limit=limit)
            finally:
                event.remove(engine, "before_cursor_execute", count_query)
        assert len(page.data) == limit and page.count == 50
        counts.append(len(statements))
    assert counts == [8, 8]


def test_object_filters(audit_data: tuple, client: TestClient, db: Session) -> None:
    orgs, _, users, url, add, get = audit_data
    first, second = str(uuid4()), str(uuid4())
    expected = add(kind="model_setting", target=first)
    add(kind="model_setting", target=second)
    add(kind="employee", target=first)
    add(kind="model_setting", target=first, org_id=orgs[1].id)
    assert get(target_type="model_setting", target_id=first).json()["data"][0][
        "id"
    ] == str(expected.id)
    assert get(target_type="model_setting", target_id=first).json()["count"] == 1
    db.commit()
    response = client.get(
        f"{url}/audit-events",
        headers=headers(users[0]),
        params=[
            ("target_type", "model_setting"),
            ("target_id", first),
            ("target_id", second),
        ],
    )
    assert response.json()["count"] == 2
    assert get(target_id=str(uuid4())).json()["count"] == 0
    assert (
        client.get(
            f"{url}/audit-events",
            headers=headers(users[0]),
            params=[("target_id", first)] * 21,
        ).status_code
        == 422
    )


def test_employee_history(
    audit_data: tuple, request: pytest.FixtureRequest, db: Session, client: TestClient
) -> None:
    orgs, depts, users, url, add, get = audit_data
    _, _, employees, _ = request.getfixturevalue("tenant_data")
    employee_id = str(employees[2].id)
    user_id = str(users[2].id)
    auth = headers(users[0])
    account_event = add(kind="user", target=user_id)
    employee_event = add(kind="employee", target=employee_id)
    add(kind="user", target=users[1].id)
    add(kind="employee", target=employee_id, org_id=orgs[1].id)
    add(kind="review_appeal", target=employee_id)
    identity = ExternalIdentity(
        org_id=orgs[0].id, source="jira", external_id="synthetic"
    )
    db.add(identity)
    db.commit()
    granted = client.post(
        f"{url}/role-grants",
        headers=auth,
        json={
            "user_id": user_id,
            "role": "dept_manager",
            "department_id": str(depts[0].id),
        },
    )
    assert granted.status_code == 200
    grant_id = granted.json()["id"]
    legacy = add(kind="role_grant", target=grant_id)
    db.commit()
    assert str(legacy.id) in {
        e["id"] for e in get(employee_id=employee_id).json()["data"]
    }
    assert (
        client.delete(f"{url}/role-grants/{grant_id}", headers=auth).status_code == 200
    )
    assert db.get(RoleGrant, UUID(grant_id)) is None
    assert (
        client.post(
            f"{url}/external-identities/link",
            headers=auth,
            json={
                "links": [
                    {"identity_id": str(identity.id), "employee_id": employee_id}
                ],
            },
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"{url}/external-identities/{identity.id}/unlink", headers=auth
        ).status_code
        == 200
    )
    add(kind="role_grant", details={"user_id": user_id}, org_id=orgs[1].id)
    add(
        kind="external_identity",
        details={"employee_id": employee_id},
        org_id=orgs[1].id,
    )
    result = get(employee_id=employee_id).json()
    assert result["count"] == 6
    assert {e["action"] for e in result["data"]} == {
        "test",
        "role.granted",
        "role.revoked",
        "external_identity.linked",
        "external_identity.unlinked",
    }
    assert {str(account_event.id), str(employee_event.id)} <= {
        e["id"] for e in result["data"]
    }
    assert str(legacy.id) not in {e["id"] for e in result["data"]}
    assert get(employee_id=employee_id, action="role.").json()["count"] == 2
    assert (
        get(employee_id=employee_id, target_type="user", target_id=user_id).json()[
            "count"
        ]
        == 1
    )
    assert get(employee_id=str(employees[0].id)).json()["count"] == 0
    for foreign_id in (str(employees[5].id), str(uuid4())):
        assert get(employee_id=foreign_id).status_code == 404
    for user in (users[1], users[2], users[3]):
        assert client.get(
            f"{url}/audit-events",
            headers=headers(user),
            params={
                "employee_id": employee_id,
            },
        ).status_code in (403, 404)
    filtered = client.get(
        f"{url}/accounts", headers=auth, params={"employee_id": employee_id}
    )
    assert [row["id"] for row in filtered.json()["data"]] == [employee_id]
    assert {"work_email", "title"} <= filtered.json()["data"][0].keys()
    assert (
        client.get(
            f"{url}/accounts",
            headers=auth,
            params={
                "employee_id": str(employees[5].id),
            },
        ).json()["count"]
        == 0
    )
    assert (
        client.get(
            f"{url}/external-identities",
            headers=auth,
            params={
                "employee_id": employee_id,
                "status": "all",
            },
        ).json()["count"]
        == 0
    )


def test_policy_impact_real_counts_and_authz(
    audit_data: tuple, db: Session, client: TestClient
) -> None:
    orgs, depts, users, url, _, _ = audit_data
    for idx, expected in ((1, 403), (2, 403), (3, 404)):
        assert (
            client.get(
                f"{url}/admin/policy-impact", headers=headers(users[idx])
            ).status_code
            == expected
        )
    d1, d2 = date(2026, 1, 1), date(2026, 6, 30)
    db.add_all(
        [
            Department(
                org_id=orgs[0].id, name="子研发组", parent_department_id=depts[1].id
            ),
            Employee(
                org_id=orgs[0].id,
                display_name="离职员工",
                employment_status=EmploymentStatus.INACTIVE,
            ),
            CollabGoal(
                org_id=orgs[0].id,
                title="活跃协作项目",
                owner_user_id=users[0].id,
                target_start=d1,
                target_end=d2,
                status=GoalStatus.ACTIVE,
            ),
            CollabGoal(
                org_id=orgs[0].id,
                title="草稿协作项目",
                owner_user_id=users[0].id,
                target_start=d1,
                target_end=d2,
                status=GoalStatus.DRAFT,
            ),
        ]
    )
    db.commit()
    resp = client.get(f"{url}/admin/policy-impact", headers=headers(users[0]))
    assert resp.status_code == 200 and resp.json() == {
        "active_employees_count": 5,
        "department_count": 4,
        "department_depth": 2,
        "active_projects_count": 1,
    }


@pytest.mark.parametrize(
    ("action", "path", "payload", "expected_before"),
    [
        (
            "approval_policy.saved",
            "/approval-policy",
            {"require_manager": False, "owner_review_days": 7},
            {"require_manager": True, "owner_review_days": 14},
        ),
        (
            "capacity.settings_updated",
            "/capacity-settings",
            {"enabled": True, "default_allocation_cap_percent": 80},
            {"enabled": False, "default_allocation_cap_percent": 70},
        ),
        (
            "collab.settings_updated",
            "/collab/settings",
            {"visibility_mode": "open", "approval_mode": "direct_consent"},
            {"visibility_mode": "department_scoped", "approval_mode": "manager_routed"},
        ),
        (
            "update_settings.updated",
            "/update-settings",
            {"reminder_schedule": "yearly", "stale_after_months": 12},
            {"reminder_schedule": "quarterly", "stale_after_months": 24},
        ),
    ],
)
def test_policy_rollback_24h_lifecycle(
    audit_data: tuple,
    client: TestClient,
    action: str,
    path: str,
    payload: dict[str, object],
    expected_before: dict[str, object],
) -> None:
    _, _, users, url, _, get = audit_data
    auth = headers(users[0])
    assert client.put(f"{url}{path}", headers=auth, json=payload).status_code == 200
    events = get(action=action).json()["data"]
    assert events and {"before", "after"} <= events[0]["details"].keys()
    event_id = events[0]["id"]
    rb = client.post(f"{url}/audit-events/{event_id}/rollback", headers=auth)
    assert (
        rb.status_code == 200
        and rb.json()["rolled_back_event_id"] == event_id
        and rb.json()["source_action"] == action
    )
    cur = client.get(f"{url}{path}", headers=auth).json()
    state = cur["current"] if "current" in cur else cur
    for k, v in expected_before.items():
        assert state[k] == v and rb.json()["restored"][k] == v
    assert (
        next(e for e in get(action=action).json()["data"] if e["id"] == event_id)[
            "rolled_back"
        ]
        is True
    )
    dup = client.post(f"{url}/audit-events/{event_id}/rollback", headers=auth)
    assert dup.status_code == 409
    assert dup.json()["detail"] == "该配置变更已撤回，不可重复撤回"


def test_policy_rollback_guards(
    audit_data: tuple, db: Session, client: TestClient
) -> None:
    orgs, _, users, url, add, get = audit_data
    auth = headers(users[0])
    assert (
        client.put(
            f"{url}/collab/settings",
            headers=auth,
            json={"visibility_mode": "open", "approval_mode": "manager_routed"},
        ).status_code
        == 200
    )
    event_id = get(action="collab.settings_updated").json()["data"][0]["id"]
    for idx in (1, 2):
        assert (
            client.post(
                f"{url}/audit-events/{event_id}/rollback", headers=headers(users[idx])
            ).status_code
            == 403
        )
    other = add("collab.settings_updated", org_id=orgs[1].id, details={"before": {}})
    non_policy = add("account.issued", details={"before": {}})
    db.commit()
    assert (
        client.post(f"{url}/audit-events/{other.id}/rollback", headers=auth).status_code
        == 404
    )
    non_rb = client.post(f"{url}/audit-events/{non_policy.id}/rollback", headers=auth)
    assert non_rb.status_code == 422
    assert non_rb.json()["detail"] == "该事件不支持撤回"
    row = db.get(AuditEvent, UUID(event_id))
    assert row is not None
    row.created_at = utc_now() - timedelta(hours=25)
    db.add(row)
    db.commit()
    expired = client.post(f"{url}/audit-events/{event_id}/rollback", headers=auth)
    assert (
        expired.status_code == 409
        and expired.json()["detail"] == "已超过 24 小时撤回窗口，无法撤回"
    )
    english = client.post(
        f"{url}/audit-events/{event_id}/rollback",
        headers={**auth, "Accept-Language": "en"},
    )
    assert english.json()["detail"] == "The 24-hour rollback window has expired"
    assert (
        client.get(f"{url}/collab/settings", headers=auth).json()["visibility_mode"]
        == "open"
    )


def test_policy_rollback_rechecks_live_admin_grant(
    audit_data: tuple, db: Session, client: TestClient
) -> None:
    """NERE-2742 CB6: a stale admin snapshot cannot roll back after revocation."""
    orgs, _, users, url, _, get = audit_data
    auth = headers(users[0])
    body = {"visibility_mode": "open", "approval_mode": "manager_routed"}
    assert (
        client.put(f"{url}/collab/settings", headers=auth, json=body).status_code == 200
    )
    event_id = UUID(get(action="collab.settings_updated").json()["data"][0]["id"])
    stale = get_org_principal(orgs[0].id, users[0], db)
    assert stale.is_org_admin
    before = len(db.exec(select(AuditEvent)).all())
    for grant in db.exec(
        select(RoleGrant).where(
            RoleGrant.org_id == orgs[0].id, RoleGrant.role == Role.ORG_ADMIN
        )
    ).all():
        membership = db.get(OrgMembership, grant.membership_id)
        if membership and membership.user_id == users[0].id:
            db.delete(grant)
    db.commit()
    with pytest.raises(OrgAdminRequired):
        rollback_policy_event(db, stale, event_id)
    db.rollback()
    assert len(db.exec(select(AuditEvent)).all()) == before
    assert not db.exec(
        select(AuditEvent).where(AuditEvent.action == "policy.rolled_back")
    ).all()
    assert read_collab_settings(stale, db).visibility_mode == "open"


def test_rollback_preserves_next_reminder(
    audit_data: tuple, db: Session, client: TestClient
) -> None:
    orgs, _, users, url, _, get = audit_data
    org_id, auth = orgs[0].id, headers(users[0])
    row = db.get(UpdateSetting, org_id) or UpdateSetting(org_id=org_id)
    row.reminder_schedule, row.next_reminder_at = (
        "quarterly",
        utc_now() + timedelta(days=1),
    )
    db.add(row)
    db.commit()
    path = f"{url}/update-settings"
    before = client.get(path, headers=auth).json()["next_reminder_at"]
    assert (
        client.put(path, headers=auth, json={"reminder_schedule": "off"}).status_code
        == 200
    )
    event_id = get(action="update_settings.updated").json()["data"][0]["id"]
    resp = client.post(f"{url}/audit-events/{event_id}/rollback", headers=auth)
    assert (
        resp.status_code == 200
        and resp.json()["restored"]["next_reminder_at"] == before
    )
    assert client.get(path, headers=auth).json()["next_reminder_at"] == before


def test_rollback_threshold_keeps_dispatched_period(
    audit_data: tuple, db: Session, client: TestClient
) -> None:
    orgs, _, users, url, _, get = audit_data
    org_id, auth = orgs[0].id, headers(users[0])
    due = utc_now().replace(microsecond=0) + timedelta(minutes=1)
    row = db.get(UpdateSetting, org_id) or UpdateSetting(org_id=org_id)
    row.reminder_schedule, row.stale_after_months, row.next_reminder_at = (
        "quarterly",
        24,
        due,
    )
    db.add(row)
    db.commit()
    path = f"{url}/update-settings"
    assert (
        client.put(path, headers=auth, json={"stale_after_months": 36}).status_code
        == 200
    )
    event_id = get(action="update_settings.updated").json()["data"][0]["id"]
    dispatch_due_reminders(db, due)
    advanced = client.get(path, headers=auth).json()["next_reminder_at"]
    updated_row = db.get(UpdateSetting, org_id)
    assert (
        updated_row is not None
        and updated_row.next_reminder_at is not None
        and updated_row.next_reminder_at > due
    )
    rb = client.post(f"{url}/audit-events/{event_id}/rollback", headers=auth)
    assert rb.status_code == 200, rb.text
    restored = client.get(path, headers=auth).json()
    assert restored["stale_after_months"] == 24
    assert (
        restored["next_reminder_at"]
        == rb.json()["restored"]["next_reminder_at"]
        == advanced
    )
