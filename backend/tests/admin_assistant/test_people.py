import json
from base64 import b64decode
from io import BytesIO
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlmodel import Session, select

from app.authz.deps import get_org_principal
from app.domains.account import service as accounts
from app.domains.account.schemas import IssueAccounts
from app.domains.admin_assistant import change_set as c
from app.domains.admin_assistant import core, registry, store, tools
from app.domains.admin_assistant.models import AdminChangeSet
from app.domains.admin_assistant.schemas import AdminTurnInput, ProposeChanges
from app.domains.audit.models import AuditEvent
from app.domains.bot import store as messages
from app.domains.change_request.models import ItemDecision
from app.domains.model.pi_client import TurnResult
from app.domains.org.models import (
    Department,
    Employee,
    EmploymentStatus,
    OrgMembership,
    Role,
    RoleGrant,
)
from app.domains.review import service as reviews
from app.domains.review.models import ReviewAppeal
from app.domains.setup.wizard import read_setup
from app.models import User
from tests.admin_assistant.test_personnel import principal as tenant_principal
from tests.admin_assistant.test_registry import principal
from tests.admin_assistant.test_secure_changes import draft
from tests.api.routes.test_reviews import manager, pending, values
from tests.api.routes.test_setup_steps import SetupTenant
from tests.api.routes.test_setup_steps import tenant as tenant
from tests.domains.test_bot_core import enable


def test_issue_conflict_has_employee_and_plain_reason(db: Session, demo: tuple) -> None:
    p = principal(db, demo)
    employee = Employee(
        org_id=p.org_id,
        employee_code="CONFLICT291",
        display_name="合成冲突员工",
        work_email=f"{uuid4()}@example.com",
    )
    db.add(employee)
    db.commit()
    row = draft(db, demo, "issue_accounts", {"employee_ids": [str(employee.id)]})
    db.add(User(username=employee.work_email, hashed_password="synthetic"))
    db.commit()
    with pytest.raises(c.ChangeSetError) as error:
        c.apply(db, p, row.id, row.revision)
    assert error.value.status_code == 409
    assert "合成冲突员工：邮箱已被占用" in error.value.detail
    assert not any(char in error.value.detail for char in "[{")
    assert c.get(db, p, row.id).status == "draft"


def test_issue_all_snapshot_is_compact_and_candidates_stale(
    db: Session, demo: tuple
) -> None:
    p = principal(db, demo)
    employees = [
        Employee(
            org_id=p.org_id,
            employee_code=f"BULK291-{i}",
            display_name=f"合成批量员工{i}",
            work_email=f"{uuid4()}@example.com",
        )
        for i in range(12)
    ]
    db.add_all(employees)
    db.commit()
    cards = []
    result = tools.call(
        db,
        p,
        cards,
        "propose_changes",
        {"items": [{"function": "issue_accounts", "args": {}}]},
        session_id=store.create_session(db, p).id,
    )
    db.commit()
    row = c.get(db, p, cards[0].change_set.id)
    before = row.items[0]["before"]
    assert set(before) == {"employee_ids", "count"}
    assert {str(e.id) for e in employees} <= set(before["employee_ids"])
    assert before["employee_ids"] == sorted(before["employee_ids"])
    assert before["count"] == len(before["employee_ids"])
    assert f"共 {before['count']} 人" in row.items[0]["impact"]["text"]
    assert row.items[0]["impact"]["text"].count("、") == 9
    for e in employees:
        assert e.display_name not in json.dumps(result, ensure_ascii=False)
        assert e.work_email not in json.dumps(result, ensure_ascii=False)
    accounts.issue_accounts(db, p, IssueAccounts(employee_ids=[employees[0].id]))
    db.commit()
    with pytest.raises(c.ChangeSetError, match="内容已更新"):
        c.apply(db, p, row.id, row.revision)
    assert c.get(db, p, row.id).status == "stale"


def user_ids(db: Session, demo: tuple) -> list[UUID]:
    p = principal(db, demo)
    employees = [
        Employee(
            org_id=p.org_id,
            employee_code=str(uuid4()),
            display_name="合成员工",
            work_email=f"{uuid4()}@example.com",
        )
        for _ in range(2)
    ]
    db.add_all(employees)
    db.commit()
    accounts.issue_accounts(
        db, p, IssueAccounts(employee_ids=[e.id for e in employees])
    )
    db.commit()
    return list(
        db.exec(
            select(OrgMembership.user_id).where(
                OrgMembership.org_id == p.org_id,
                OrgMembership.employee_id.in_([e.id for e in employees]),
            )
        ).all()
    )


def test_issue_all_tool_result_omits_snapshots(db: Session, demo: tuple) -> None:
    p = principal(db, demo)
    cards = []
    result = tools.call(
        db,
        p,
        cards,
        "propose_changes",
        {"items": [{"function": "issue_accounts", "args": {}}]},
        session_id=store.create_session(db, p).id,
    )
    assert isinstance(result, dict)
    change = result["data"]["changes"][0]
    assert "before" not in change and "after" not in change
    assert "employee_ids" not in json.dumps(result)
    assert "employee_ids" in cards[0].change_set.items[0].before
    db.commit()


def test_propose_disable_does_not_lock_account(db: Session, demo: tuple) -> None:
    p = principal(db, demo)
    uid = user_ids(db, demo)[0]
    sid = store.create_session(db, p).id
    try:
        c.propose(
            db,
            p,
            sid,
            ProposeChanges.model_validate(
                {
                    "items": [
                        {
                            "function": "disable_accounts",
                            "args": {"user_ids": [str(uid)]},
                        }
                    ]
                }
            ),
        )
        with Session(db.get_bind()) as other:
            assert (
                other.exec(
                    select(User.id).where(User.id == uid).with_for_update(nowait=True)
                ).one()
                == uid
            )
    finally:
        db.rollback()


def test_bulk_disable_impact_lists_only_ten_names(db: Session, demo: tuple) -> None:
    p = principal(db, demo)
    users = [
        User(
            username=f"{uuid4()}@example.com",
            full_name=f"合成账号{i:02d}",
            hashed_password="unused",
        )
        for i in range(12)
    ]
    db.add_all(users)
    db.flush()
    db.add_all([OrgMembership(org_id=p.org_id, user_id=u.id) for u in users])
    db.commit()
    row = draft(db, demo, "disable_accounts", {"user_ids": [str(u.id) for u in users]})
    impact = row.items[0]["impact"]
    ordered = sorted(users, key=lambda u: u.id)
    assert impact["count"] == 12 and "共 12 人" in impact["text"]
    assert all(u.full_name in impact["text"] for u in ordered[:10])
    assert all(u.full_name not in impact["text"] for u in ordered[10:])


def test_password_once_and_no_disclosure(
    db: Session, demo: tuple, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = principal(db, demo)
    uid = user_ids(db, demo)[0]
    canary = "Synthetic-password-canary-281!"
    generated = []

    def generate() -> tuple[str, str]:
        generated.append(canary)
        return canary, "synthetic-hash"

    monkeypatch.setattr(accounts, "generate_initial_password", generate)
    row = draft(db, demo, "reset_password", {"user_id": str(uid)})
    sid, rid, rev = row.session_id, row.id, row.revision
    url = f"{demo[0]}/admin-assistant/change-sets/{rid}"
    headers = demo[2]["admin"]
    first = client.post(url + "/apply", headers=headers, json={"revision": rev})
    assert first.json()["status"] == "draft" and first.json()["one_time"] == []
    assert generated == []
    second = client.post(url + "/apply", headers=headers, json={"revision": rev})
    assert second.status_code == 200, second.text
    assert second.headers["cache-control"] == "no-store"
    assert second.json()["one_time"][0]["initial_password"] == canary
    assert generated == [canary]
    assert (
        client.post(url + "/apply", headers=headers, json={"revision": rev}).status_code
        == 409
    )
    assert client.post(url + "/undo", headers=headers).status_code == 409
    enable(db, p.org_id)

    def reply(_config: object, **kwargs: object) -> TurnResult:
        assert canary not in str(kwargs)
        return TurnResult(
            text="已处理", stop_reason="stop", model_calls=1, tool_calls=0
        )

    monkeypatch.setattr(core.pi_client, "run_turn", reply)
    core.turn(db, p, sid, AdminTurnInput(text="查看处理结果", page="/admin"))
    for endpoint in (
        url,
        f"/api/v1/admin-assistant/sessions/{sid}/messages?org_id={p.org_id}",
        f"{demo[0]}/audit-events",
        f"{demo[0]}/admin-assistant/change-sets?function=reset_password&status=draft",
    ):
        response = client.get(endpoint, headers=headers)
        assert response.status_code == 200 and canary not in response.text
        assert '"one_time"' not in response.text
    db.expire_all()
    assert canary not in json.dumps(db.get(AdminChangeSet, rid).model_dump(mode="json"))
    assert canary not in str(messages.messages_for(db, store.get_session(db, p, sid)))
    assert canary not in str(
        [
            e.details
            for e in db.exec(
                select(AuditEvent).where(AuditEvent.org_id == p.org_id)
            ).all()
        ]
    )


def test_account_file_and_remaining_actions(db: Session, demo: tuple) -> None:
    p = principal(db, demo)
    employee = Employee(
        org_id=p.org_id,
        employee_code="NEW281",
        display_name="合成员工",
        work_email="new281@example.com",
    )
    db.add(employee)
    db.commit()
    row = draft(db, demo, "issue_accounts", {"employee_ids": [str(employee.id)]})
    result = c.apply(db, p, row.id, row.revision)
    output = result.one_time[0]
    assert output.type == "accounts_file" and output.count == 1
    sheet = load_workbook(BytesIO(b64decode(output.content_base64))).active
    assert list(sheet.values)[1][0:2] == (employee.work_email, employee.display_name)
    assert "one_time" not in c.public(c.get(db, p, row.id)).model_dump()
    with pytest.raises(c.ChangeSetError, match="不能撤销"):
        c.undo(db, p, row.id)
    uid = db.exec(
        select(OrgMembership.user_id).where(
            OrgMembership.org_id == p.org_id, OrgMembership.employee_id == employee.id
        )
    ).one()
    for function, args in [
        ("disable_accounts", {"user_ids": [str(uid)]}),
        ("enable_account", {"user_id": str(uid)}),
        (
            "grant_role",
            {
                "user_id": str(uid),
                "role": "dept_manager",
                "department_id": str(demo[1]["E02"].department_id),
            },
        ),
        ("grant_role", {"user_id": str(uid), "role": "org_admin"}),
    ]:
        row = draft(db, demo, function, args)
        first = c.apply(db, p, row.id, row.revision)
        if args.get("role") == "org_admin":
            assert first.status == "draft"
            first = c.apply(db, p, row.id, row.revision)
        assert first.status == "applied" and not first.items[0].undoable
        assert str(uid) not in first.items[0].impact.text
        with pytest.raises(c.ChangeSetError, match="不能撤销"):
            c.undo(db, p, row.id)
    grant = next(
        r
        for r in accounts.list_roles(db, p)
        if r.user_id == uid and r.role == Role.DEPT_MANAGER
    )
    row = draft(db, demo, "revoke_role", {"grant_id": str(grant.id)})
    assert "部门经理" in c.public(row).items[0].impact.text
    assert c.apply(db, p, row.id, row.revision).status == "applied"
    with pytest.raises(c.ChangeSetError, match="不能撤销"):
        c.undo(db, p, row.id)


@pytest.mark.parametrize("split", [False, True])
def test_bulk_disable_requires_two_clicks(
    db: Session, demo: tuple, split: bool
) -> None:
    p = principal(db, demo)
    ids = [str(uid) for uid in user_ids(db, demo)]
    body = {
        "items": [
            {"function": "disable_accounts", "args": {"user_ids": group}}
            for group in ([ids] if not split else [[uid] for uid in ids])
        ]
    }
    row = c.propose(
        db, p, store.create_session(db, p).id, ProposeChanges.model_validate(body)
    )
    db.commit()
    assert c.apply(db, p, row.id, row.revision).status == "draft"
    assert all(accounts.member(db, p.org_id, UUID(uid))[1].is_active for uid in ids)
    assert c.apply(db, p, row.id, row.revision).status == "applied"
    assert all(not accounts.member(db, p.org_id, UUID(uid))[1].is_active for uid in ids)


@pytest.mark.parametrize("last_admin", [False, True])
def test_protections_roll_back_whole_set(
    db: Session, demo: tuple, last_admin: bool
) -> None:
    p = principal(db, demo)
    uid = user_ids(db, demo)[0]
    grant = next(g for g in accounts.list_roles(db, p) if g.user_id == p.user_id)
    user = User(username=str(uuid4()), hashed_password="synthetic")
    db.add(user)
    db.flush()
    membership = OrgMembership(org_id=p.org_id, user_id=user.id)
    db.add(membership)
    db.flush()
    for existing in db.exec(
        select(RoleGrant).where(
            RoleGrant.org_id == p.org_id, RoleGrant.role == Role.ORG_ADMIN
        )
    ).all():
        db.delete(existing)
    grant = RoleGrant(org_id=p.org_id, membership_id=membership.id, role=Role.ORG_ADMIN)
    db.add(grant)
    db.commit()
    p = get_org_principal(p.org_id, user, db)
    specs = [
        {"function": "disable_accounts", "args": {"user_ids": [str(uid)]}},
        {"function": "revoke_role", "args": {"grant_id": str(grant.id)}}
        if last_admin
        else {"function": "disable_accounts", "args": {"user_ids": [str(p.user_id)]}},
    ]
    row = c.propose(
        db,
        p,
        store.create_session(db, p).id,
        ProposeChanges.model_validate({"items": specs}),
    )
    db.commit()
    if not last_admin:
        assert c.apply(db, p, row.id, row.revision).status == "draft"
    with pytest.raises(
        c.ChangeSetError,
        match="最后一名" if last_admin else "不能重置自己的密码或停用自己",
    ):
        c.apply(db, p, row.id, row.revision)
    assert accounts.member(db, p.org_id, uid)[1].is_active
    assert c.get(db, p, row.id).status == "draft"


@pytest.mark.parametrize(
    "function,key",
    [
        ("issue_accounts", "employee_ids"),
        ("reset_password", "user_id"),
        ("disable_accounts", "user_ids"),
        ("enable_account", "user_id"),
        ("grant_role", "user_id"),
        ("revoke_role", "grant_id"),
        ("resolve_appeal", "appeal_id"),
    ],
)
def test_foreign_targets_hidden(
    db: Session, demo: tuple, function: str, key: str
) -> None:
    import jwt

    target = jwt.decode(
        demo[2]["foreign"]["Authorization"].split()[1],
        options={"verify_signature": False},
    )["sub"]
    foreign = db.exec(
        select(OrgMembership).where(OrgMembership.user_id == UUID(target))
    ).one()
    if key == "employee_ids":
        employee = Employee(org_id=foreign.org_id, display_name="合成外部员工")
        db.add(employee)
        db.commit()
        target = str(employee.id)
    elif key == "grant_id":
        grant = RoleGrant(
            org_id=foreign.org_id, membership_id=foreign.id, role=Role.ORG_ADMIN
        )
        db.add(grant)
        db.commit()
        target = str(grant.id)
    args = {key: [str(target)] if key.endswith("ids") else str(target)}
    if function == "grant_role":
        args["role"] = "org_admin"
    if function == "resolve_appeal":
        args.update(status="upheld", reason="合成说明")
    with pytest.raises(HTTPException) as error:
        draft(db, demo, function, args)
    assert error.value.status_code == 404


@pytest.mark.parametrize("kind", ["account", "role", "appeal"])
def test_state_changes_stale(db: Session, demo: tuple, kind: str) -> None:
    p = principal(db, demo)
    uid = user_ids(db, demo)[0]
    if kind == "appeal":
        owner, request = pending(db, demo)
        reviews.decide(
            manager(db, demo),
            db,
            request.id,
            request.revision,
            values(request, ItemDecision.REJECTED),
        )
        row = ReviewAppeal(
            org_id=owner.org_id,
            request_id=request.id,
            item_id=request.items[0].id,
            employee_id=owner.employee_id,
            reason="合成申诉",
        )
        db.add(row)
        db.commit()
        from dataclasses import replace
        from uuid import uuid4

        with pytest.raises(HTTPException) as hidden:
            registry.FUNCTIONS["resolve_appeal"].snapshot(
                db,
                replace(p, org_id=uuid4()),
                registry.FUNCTIONS["resolve_appeal"].input_model.model_validate(
                    {"appeal_id": str(row.id), "status": "upheld", "reason": "合成处理"}
                ),
            )
        assert hidden.value.status_code == 404
        change = draft(
            db,
            demo,
            "resolve_appeal",
            {"appeal_id": str(row.id), "status": "upheld", "reason": "合成处理"},
        )
        other = draft(
            db,
            demo,
            "resolve_appeal",
            {"appeal_id": str(row.id), "status": "reopened", "reason": "合成处理"},
        )
        assert c.apply(db, p, change.id, change.revision).status == "applied"
        with pytest.raises(c.ChangeSetError, match="内容已更新"):
            c.apply(db, p, other.id, other.revision)
        with pytest.raises(c.ChangeSetError, match="不能撤销"):
            c.undo(db, p, change.id)
        return
    change = draft(db, demo, "reset_password", {"user_id": str(uid)})
    if kind == "account":
        accounts.change_account(db, p, uid, "disabled")
    else:
        membership, _ = accounts.member(db, p.org_id, uid)
        db.add(
            RoleGrant(org_id=p.org_id, membership_id=membership.id, role=Role.ORG_ADMIN)
        )
        db.commit()
    with pytest.raises(c.ChangeSetError, match="内容已更新"):
        c.apply(db, p, change.id, change.revision)
    assert c.get(db, p, change.id).status == "stale"


@pytest.mark.parametrize(
    "scenario", ["empty_pilot", "mixed_enterprise", "explicit_ids"]
)
def test_roster_and_issue_accounts_atomic_scenarios(
    db: Session, tenant: SetupTenant, scenario: str
) -> None:
    p = tenant_principal(db, tenant)
    sid = store.create_session(db, p).id
    if scenario == "empty_pilot":
        rows = [
            {
                "action": "onboard",
                "employee_code": f"P0{i}",
                "display_name": f"试点成员{i}",
                "department": "研发部" if i <= 2 else "产品交付部",
                "email": f"pilot-{i}-{uuid4()}@example.com",
            }
            for i in range(1, 5)
        ]
        issue_args: dict[str, object] = {}
        expected_names = {f"试点成员{i}" for i in range(1, 5)}
        excluded_names: set[str] = set()
    elif scenario == "mixed_enterprise":
        dept = Department(org_id=p.org_id, name="混合部门")
        db.add(dept)
        db.flush()
        emp_a = Employee(
            org_id=p.org_id,
            department_id=dept.id,
            employee_code="MIX-A",
            display_name="在职无号A",
            work_email=f"mix-a-{uuid4()}@example.com",
            employment_status=EmploymentStatus.ACTIVE,
        )
        emp_b = Employee(
            org_id=p.org_id,
            department_id=dept.id,
            employee_code="MIX-B",
            display_name="在职有号B",
            work_email=f"mix-b-{uuid4()}@example.com",
            employment_status=EmploymentStatus.ACTIVE,
        )
        emp_c = Employee(
            org_id=p.org_id,
            department_id=dept.id,
            employee_code="MIX-C",
            display_name="离职无号C",
            work_email=f"mix-c-{uuid4()}@example.com",
            employment_status=EmploymentStatus.INACTIVE,
        )
        emp_e = Employee(
            org_id=p.org_id,
            department_id=dept.id,
            employee_code="MIX-E",
            display_name="在职离职E",
            work_email=f"mix-e-{uuid4()}@example.com",
            employment_status=EmploymentStatus.ACTIVE,
        )
        user_b = User(
            username=emp_b.work_email,
            email=emp_b.work_email,
            full_name=emp_b.display_name,
            hashed_password="unused",
        )
        db.add_all([emp_a, emp_b, emp_c, emp_e, user_b])
        db.flush()
        db.add(OrgMembership(org_id=p.org_id, user_id=user_b.id, employee_id=emp_b.id))
        db.commit()
        rows = [
            {
                "action": "onboard",
                "employee_code": "MIX-D",
                "display_name": "新增D",
                "department": "混合部门",
                "email": f"mix-d-{uuid4()}@example.com",
            },
            {
                "action": "onboard",
                "employee_code": "MIX-C",
                "display_name": "离职无号C",
                "department": "混合部门",
                "email": emp_c.work_email,
            },
            {"action": "offboard", "employee_code": "MIX-E"},
        ]
        issue_args = {}
        expected_names = {"在职无号A", "离职无号C", "新增D"}
        excluded_names = {"在职有号B", "在职离职E"}
    else:
        dept = Department(org_id=p.org_id, name="研发部")
        db.add(dept)
        db.flush()
        emp_a = Employee(
            org_id=p.org_id,
            department_id=dept.id,
            employee_code="EXP-A",
            display_name="指定A",
            work_email=f"exp-a-{uuid4()}@example.com",
            employment_status=EmploymentStatus.ACTIVE,
        )
        emp_b = Employee(
            org_id=p.org_id,
            department_id=dept.id,
            employee_code="EXP-B",
            display_name="未选B",
            work_email=f"exp-b-{uuid4()}@example.com",
            employment_status=EmploymentStatus.ACTIVE,
        )
        db.add_all([emp_a, emp_b])
        db.commit()
        with pytest.raises(HTTPException) as missing_err:
            c.propose(
                db,
                p,
                sid,
                ProposeChanges.model_validate(
                    {
                        "items": [
                            {
                                "function": "draft_roster_from_material",
                                "args": {
                                    "materials": [
                                        {"label": "名单", "attachment_id": None}
                                    ],
                                    "rows": [
                                        {
                                            "action": "onboard",
                                            "employee_code": "EXP-D",
                                            "display_name": "新增D",
                                            "department": "研发部",
                                            "email": f"exp-d-{uuid4()}@example.com",
                                        }
                                    ],
                                },
                            },
                            {
                                "function": "issue_accounts",
                                "args": {"employee_ids": [str(uuid4())]},
                            },
                        ]
                    }
                ),
            )
        assert missing_err.value.status_code == 404
        rows = [
            {
                "action": "onboard",
                "employee_code": "EXP-D",
                "display_name": "新增D",
                "department": "研发部",
                "email": f"exp-d-{uuid4()}@example.com",
            }
        ]
        issue_args = {"employee_ids": [str(emp_a.id)]}
        expected_names = {"指定A"}
        excluded_names = {"未选B", "新增D"}

    row = c.propose(
        db,
        p,
        sid,
        ProposeChanges.model_validate(
            {
                "items": [
                    {
                        "function": "draft_roster_from_material",
                        "args": {
                            "materials": [{"label": "名单", "attachment_id": None}],
                            "rows": rows,
                        },
                    },
                    {"function": "issue_accounts", "args": issue_args},
                ]
            }
        ),
    )
    db.commit()
    issue_impact = row.items[1]["impact"]
    assert issue_impact["count"] == len(expected_names)
    for name in expected_names:
        assert name in issue_impact["text"]
    for name in excluded_names:
        assert name not in issue_impact["text"]

    result = c.apply(db, p, row.id, row.revision)
    if row.items[0]["risk"] == "high":
        assert result.status == "draft" and result.one_time == []
        result = c.apply(db, p, row.id, row.revision)
    assert result.status == "applied" and len(result.one_time) == 1
    output = result.one_time[0]
    assert output.type == "accounts_file" and output.count == len(expected_names)
    sheet = load_workbook(BytesIO(b64decode(output.content_base64))).active
    issued_names = {r[1] for r in list(sheet.values)[1:]}
    assert issued_names == expected_names

    if scenario == "empty_pilot":
        employees = db.exec(select(Employee).where(Employee.org_id == p.org_id)).all()
        assert len(employees) == 4
        dept_by_id = {
            d.id: d.name
            for d in db.exec(
                select(Department).where(Department.org_id == p.org_id)
            ).all()
        }
        assert {e.display_name: dept_by_id[e.department_id] for e in employees} == {
            f"试点成员{i}": "研发部" if i <= 2 else "产品交付部" for i in range(1, 5)
        }
        linked = set(
            db.exec(
                select(OrgMembership.employee_id).where(
                    OrgMembership.org_id == p.org_id
                )
            ).all()
        )
        assert {e.id for e in employees} <= linked
        setup = read_setup(db, tenant.org_id)
        org_m = next(m for m in setup.milestones if m.key == "organization")
        assert org_m.status == "completed" and org_m.blockers == []


@pytest.mark.parametrize("prelinked", [False, True])
def test_pilot_issue_counts_new_accounts(
    db: Session, tenant: SetupTenant, prelinked: bool
) -> None:
    p = tenant_principal(db, tenant)
    owner = db.get_one(User, tenant.admin_id)
    owner.username = owner.email = f"owner-{uuid4()}@example.com"
    db.add(owner)
    db.commit()
    sid = store.create_session(db, p).id
    a = {
        "action": "onboard",
        "employee_code": "A",
        "display_name": "既有账号A",
        "department": "研发",
        "email": owner.email,
    }
    b = {
        "action": "onboard",
        "employee_code": "B",
        "display_name": "新员工B",
        "department": "研发",
        "email": f"new-{uuid4()}@example.com",
    }

    def propose_card(rows: list[dict[str, object]], issue: bool) -> AdminChangeSet:
        items: list[dict[str, object]] = [
            {
                "function": "draft_roster_from_material",
                "args": {"materials": [{"label": "名单"}], "rows": rows},
            }
        ]
        if issue:
            items.append({"function": "issue_accounts", "args": {}})
        return c.propose(db, p, sid, ProposeChanges.model_validate({"items": items}))

    if prelinked:
        pre_draft = propose_card([a], False)
        assert c.apply(db, p, pre_draft.id, pre_draft.revision).status == "applied"
    draft_row = propose_card([b] if prelinked else [a, b], True)
    impact = draft_row.items[-1]["impact"]
    assert impact["count"] == 1
    assert "新员工B" in impact["text"]
    if not prelinked:
        assert "复用已有账号（既有账号A）" in impact["text"]
    res = c.apply(db, p, draft_row.id, draft_row.revision)
    if res.status == "draft":
        res = c.apply(db, p, draft_row.id, draft_row.revision)
    assert res.status == "applied" and res.one_time[0].count == 1
    sheet_rows = list(
        load_workbook(BytesIO(b64decode(res.one_time[0].content_base64))).active.values
    )[1:]
    assert {r[1] for r in sheet_rows if r[4]} == {"新员工B"}
    preserved = next(r for r in sheet_rows if r[1] == "既有账号A")
    assert preserved[4] is None and preserved[5] == "已有账号"
    assert not db.exec(
        select(AuditEvent).where(
            AuditEvent.org_id == p.org_id,
            AuditEvent.action == "account.issued",
            AuditEvent.target_id == str(owner.id),
        )
    ).all()
