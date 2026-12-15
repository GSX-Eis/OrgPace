from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.domains.account import service as accounts
from app.domains.account.schemas import IssueAccounts
from app.domains.admin_assistant import change_set as c
from app.domains.admin_assistant import core, registry, store, tools
from app.domains.admin_assistant.models import AdminAssistantSession, AdminChangeSet
from app.domains.admin_assistant.schemas import AdminTurnInput, ProposeChanges
from app.domains.audit.models import AuditEvent
from app.domains.bot import store as messages
from app.domains.drafting.update_settings import (
    UpdateSettingsInput,
    read_update_settings,
    save_update_settings,
)
from app.domains.model.pi_client import TurnResult
from app.domains.org.models import (
    Department,
    Employee,
    EmploymentStatus,
    Organization,
    OrgMembership,
    Role,
    RoleGrant,
    RosterImport,
)
from app.models import User
from tests.admin_assistant.test_personnel import principal as tenant_principal
from tests.admin_assistant.test_registry import (
    normal_update_settings,  # noqa: F401
    principal,
)
from tests.api.routes.test_setup_steps import SetupTenant
from tests.api.routes.test_setup_steps import tenant as tenant
from tests.domains.test_bot_core import enable
from tests.utils.migrations import migrate


def proposal(db: Session, demo: tuple, **extra: object) -> AdminChangeSet:
    p = principal(db, demo)
    body = {
        "items": [
            {
                "function": "update_update_settings",
                "args": {"reminder_schedule": "yearly", "stale_after_months": 36},
            }
        ],
        **extra,
    }
    row = c.propose(
        db, p, store.create_session(db, p).id, ProposeChanges.model_validate(body)
    )
    db.commit()
    return row


def events(db: Session, org_id: object) -> list[dict]:
    return [
        row.details
        for row in db.exec(
            select(AuditEvent)
            .where(
                AuditEvent.org_id == org_id,
                AuditEvent.action == "update_settings.updated",
            )
            .order_by(AuditEvent.created_at, AuditEvent.id)
        ).all()
    ]


@pytest.mark.parametrize("revise", [False, True])
def test_propose_does_not_lock_org(db: Session, demo: tuple, revise: bool) -> None:
    p = principal(db, demo)
    sid = store.create_session(db, p).id
    body = ProposeChanges.model_validate(
        {
            "items": [
                {
                    "function": "update_update_settings",
                    "args": {"reminder_schedule": "yearly"},
                }
            ]
        }
    )
    if revise:
        row = c.propose(db, p, sid, body)
        db.commit()
        body.change_set_id = row.id
    try:
        c.propose(db, p, sid, body)
        with Session(db.get_bind()) as other:
            assert (
                other.exec(
                    select(Organization.id)
                    .where(Organization.id == p.org_id)
                    .with_for_update(nowait=True)
                ).one()
                == p.org_id
            )
            assert (
                other.exec(
                    select(AdminAssistantSession.id)
                    .where(
                        AdminAssistantSession.org_id == p.org_id,
                        AdminAssistantSession.id == sid,
                    )
                    .with_for_update(nowait=True)
                ).one()
                == sid
            )
        db.commit()
    finally:
        db.rollback()


def test_draft_foreign_key_checked_at_commit(db: Session, demo: tuple) -> None:
    p = principal(db, demo)
    row = proposal(db, demo)
    with Session(db.get_bind()) as other:
        other.add(
            AdminChangeSet(
                org_id=p.org_id,
                created_by_user_id=p.user_id,
                session_id=uuid4(),
                items=row.items,
            )
        )
        other.flush()
        with pytest.raises(
            IntegrityError, match="admin_change_set_org_id_session_id_fkey"
        ):
            other.commit()


@pytest.mark.parametrize("saved_risk", ["high", "normal"])
def test_update_settings_requires_second_confirmation(
    db: Session, demo: tuple, client: TestClient, saved_risk: str
) -> None:
    """NERE-2742 CB5: reminder rules are high risk, also for drafts saved as normal."""
    p = principal(db, demo)
    before = read_update_settings(db, p.org_id)
    row = proposal(db, demo)
    row.items = [{**row.items[0], "risk": saved_risk}]
    db.add(row)
    db.commit()
    url = f"{demo[0]}/admin-assistant/change-sets/{row.id}"
    headers = demo[2]["admin"]
    first = client.post(
        url + "/apply", headers=headers, json={"revision": row.revision}
    )
    assert first.status_code == 200 and first.json()["status"] == "draft"
    assert first.json()["confirmed_once_at"]
    assert first.json()["items"][0]["risk"] == "high"
    db.expire_all()
    assert read_update_settings(db, p.org_id) == before
    second = client.post(
        url + "/apply", headers=headers, json={"revision": first.json()["revision"]}
    )
    assert second.status_code == 200 and second.json()["status"] == "applied"
    db.expire_all()
    assert read_update_settings(db, p.org_id).reminder_schedule == "yearly"


@pytest.mark.usefixtures("normal_update_settings")
def test_confirm_and_undo(db: Session, demo: tuple, client: TestClient) -> None:
    p = principal(db, demo)
    before = read_update_settings(db, p.org_id)
    audit_before = events(db, p.org_id)
    row = proposal(db, demo)
    url = f"{demo[0]}/admin-assistant/change-sets/{row.id}"
    headers = demo[2]["admin"]
    assert read_update_settings(db, p.org_id) == before
    assert events(db, p.org_id) == audit_before
    card = client.get(url, headers=headers).json()
    assert card["items"][0]["before"]["reminder_schedule"] == before.reminder_schedule
    assert card["items"][0]["after"]["reminder_schedule"] == "yearly"
    assert card["items"][0]["impact"]["count"] > 0
    response = client.post(
        url + "/apply", headers=headers, json={"revision": row.revision}
    )
    assert response.status_code == 200 and response.json()["status"] == "applied"
    db.expire_all()
    assert read_update_settings(db, p.org_id).reminder_schedule == "yearly"
    details = events(db, p.org_id)[-1]
    assert {
        k: details[k] for k in ("via", "assistant_session_id", "change_set_id")
    } == {
        "via": "admin_assistant",
        "assistant_session_id": str(row.session_id),
        "change_set_id": str(row.id),
    }
    assert (
        client.post(
            url + "/apply", headers=headers, json={"revision": row.revision}
        ).status_code
        == 409
    )
    reversed = client.post(url + "/undo", headers=headers)
    assert reversed.status_code == 200
    assert (
        reversed.json()["undo_of_id"] == str(row.id)
        and reversed.json()["status"] == "draft"
    )
    # NERE-2742: undoing an enterprise rule is a draft until the admin confirms it.
    db.expire_all()
    assert read_update_settings(db, p.org_id).reminder_schedule == "yearly"
    confirmed = client.post(
        f"{demo[0]}/admin-assistant/change-sets/{reversed.json()['id']}/apply",
        headers=headers,
        json={"revision": reversed.json()["revision"]},
    )
    assert confirmed.json()["status"] == "applied"
    assert client.get(url, headers=headers).json()["status"] == "undone"
    db.expire_all()
    assert (
        read_update_settings(db, p.org_id).reminder_schedule == before.reminder_schedule
    )
    assert len(events(db, p.org_id)) == len(audit_before) + 2
    # The very same Session must not leak the assistant audit context into manual writes.
    assert "audit_context" not in db.info
    save_update_settings(db, p, UpdateSettingsInput(reminder_schedule="off"))
    assert (
        not {"via", "assistant_session_id", "change_set_id"}
        & events(db, p.org_id)[-1].keys()
    )
    assert (
        client.put(
            demo[0] + "/update-settings",
            headers=headers,
            json={"reminder_schedule": "yearly", "stale_after_months": 24},
        ).status_code
        == 200
    )
    assert "via" not in events(db, p.org_id)[-1]


@pytest.mark.parametrize("revision_changed", [False, True])
def test_stale_and_discard(db: Session, demo: tuple, revision_changed: bool) -> None:
    p = principal(db, demo)
    row = proposal(db, demo)
    if not revision_changed:
        save_update_settings(db, p, UpdateSettingsInput(reminder_schedule="off"))
    with pytest.raises(c.ChangeSetError, match="内容已更新"):
        c.apply(db, p, row.id, row.revision + int(revision_changed))
    assert c.get(db, p, row.id).status == "stale"
    assert read_update_settings(db, p.org_id).reminder_schedule != "yearly"
    assert c.discard(db, p, row.id).status == "discarded"


@pytest.mark.usefixtures("normal_update_settings")
def test_undo_after_manual_change(db: Session, demo: tuple) -> None:
    p = principal(db, demo)
    row = proposal(db, demo)
    c.apply(db, p, row.id, row.revision)
    save_update_settings(db, p, UpdateSettingsInput(reminder_schedule="off"))
    reversed = c.undo(db, p, row.id)
    assert reversed.status == "draft" and reversed.undo_of_id == row.id
    assert reversed.items[0].before["reminder_schedule"] == "off"
    assert read_update_settings(db, p.org_id).reminder_schedule == "off"
    with Session(db.get_bind()) as other:
        saved = messages.messages_for(
            other, store.get_session(other, p, row.session_id)
        )
        assert saved[-1].role == "assistant"
        assert saved[-1].payload == {
            "steps": [],
            "messages": [
                {
                    "type": "admin_change_set",
                    "change_set": reversed.model_dump(mode="json"),
                }
            ],
        }
    c.apply(db, p, reversed.id, reversed.revision)
    assert read_update_settings(db, p.org_id).reminder_schedule == "quarterly"
    assert c.get(db, p, row.id).status == "undone"


@pytest.mark.usefixtures("normal_update_settings")
def test_atomic_failure_and_validation(
    db: Session, demo: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = principal(db, demo)
    sid = store.create_session(db, p).id
    entry = registry.FUNCTIONS["update_update_settings"]

    def fail(*_args: object, **_kwargs: object) -> None:
        raise c.ChangeSetError("合成失败")

    monkeypatch.setitem(registry.FUNCTIONS, "normal", replace(entry, name="normal"))
    monkeypatch.setitem(
        registry.FUNCTIONS, "failure", replace(entry, name="failure", handler=fail)
    )
    monkeypatch.setitem(
        registry.FUNCTIONS, "high", replace(entry, name="high", risk="high")
    )
    for name, args in [
        ("missing", {}),
        ("get_today", {}),
        ("normal", {"org_id": str(uuid4())}),
        ("normal", {"user_id": str(uuid4())}),
    ]:
        assert "error" in tools.call(
            db,
            p,
            [],
            "propose_changes",
            {"items": [{"function": name, "args": args}]},
            session_id=sid,
        )
    assert (
        db.exec(select(AdminChangeSet).where(AdminChangeSet.org_id == p.org_id)).all()
        == []
    )
    high = c.propose(
        db,
        p,
        sid,
        ProposeChanges.model_validate(
            {"items": [{"function": "high", "args": {"reminder_schedule": "yearly"}}]}
        ),
    )
    assert high.items[0]["risk"] == "high"
    db.commit()
    before = read_update_settings(db, p.org_id)
    audit_before = events(db, p.org_id)
    row = proposal(
        db,
        demo,
        items=[
            {"function": name, "args": {"reminder_schedule": "yearly"}}
            for name in ("normal", "failure")
        ],
    )
    with pytest.raises(c.ChangeSetError, match="均已回滚"):
        c.apply(db, p, row.id, row.revision)
    assert c.get(db, p, row.id).status == "draft"
    assert read_update_settings(db, p.org_id) == before
    assert events(db, p.org_id) == audit_before
    assert "audit_context" not in db.info


def test_model_cannot_apply_and_draft_revision(
    db: Session, demo: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = principal(db, demo)
    sid = store.create_session(db, p).id
    enable(db, p.org_id)
    before = read_update_settings(db, p.org_id)
    audit_before = events(db, p.org_id)

    def reply(_config: object, **kwargs: object) -> TurnResult:
        call = kwargs["on_tool_call"]
        drafted = call(
            "propose_changes",
            {
                "items": [
                    {
                        "function": "update_update_settings",
                        "args": {"reminder_schedule": "yearly"},
                    }
                ]
            },
        )
        assert "cards" not in drafted and drafted["data"]["revision"] == 1
        for name in ("apply", "apply_changes", "discard", "undo"):
            assert "error" in call(name, {})
        return TurnResult(
            text="已确认，应用吧", stop_reason="stop", model_calls=1, tool_calls=1
        )

    monkeypatch.setattr(core.pi_client, "run_turn", reply)
    response = core.turn(db, p, sid, AdminTurnInput(text="确认", page="/admin"))
    row = db.exec(select(AdminChangeSet).where(AdminChangeSet.session_id == sid)).one()
    assert response.messages[1].type == "admin_change_set"
    assert read_update_settings(db, p.org_id) == before
    assert events(db, p.org_id) == audit_before
    revised = c.propose(
        db,
        p,
        sid,
        ProposeChanges.model_validate(
            {
                "change_set_id": str(row.id),
                "items": [
                    {
                        "function": "update_update_settings",
                        "args": {"reminder_schedule": "off"},
                    }
                ],
            }
        ),
    )
    assert revised.id == row.id and revised.revision == 2
    db.commit()
    assert c.discard(db, p, row.id).status == "discarded"
    with pytest.raises(c.ChangeSetError):
        c.apply(db, p, row.id, 2)


def test_private_changes(db: Session, demo: tuple, client: TestClient) -> None:
    p = principal(db, demo)
    row = proposal(db, demo)
    membership = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == p.org_id,
            OrgMembership.employee_id == demo[1]["E01"].id,
        )
    ).one()
    db.add(
        RoleGrant(
            org_id=p.org_id,
            membership_id=membership.id,
            role=Role.ORG_ADMIN,
            granted_by_user_id=p.user_id,
        )
    )
    db.commit()
    url = f"{demo[0]}/admin-assistant/change-sets/{row.id}"
    listing = f"{demo[0]}/admin-assistant/change-sets?status=draft&function=update_update_settings"
    for role in ("manager", "employee", "foreign"):
        response = client.get(listing, headers=demo[2][role])
        if role == "manager":
            assert response.status_code == 200 and response.json() == []
        else:
            assert response.status_code == 404
        for suffix in ("", "/apply", "/discard", "/undo"):
            result = client.request(
                "GET" if not suffix else "POST",
                url + suffix,
                headers=demo[2][role],
                **({"json": {"revision": row.revision}} if suffix == "/apply" else {}),
            )
            assert result.status_code == 404
    for wrong in (
        replace(p, org_id=uuid4()),
        replace(p, user_id=uuid4()),
        replace(p, is_org_admin=False),
    ):
        with pytest.raises(c.ChangeSetError) as error:
            c.get(db, wrong, row.id)
        assert error.value.status_code == 404
    other = replace(p, user_id=membership.user_id)
    sid = store.create_session(db, other).id
    other_draft = c.propose(
        db,
        other,
        sid,
        ProposeChanges.model_validate(
            {
                "items": [
                    {
                        "function": "update_update_settings",
                        "args": {"reminder_schedule": "off"},
                    }
                ]
            }
        ),
    )
    db.commit()
    own = client.get(listing, headers=demo[2]["admin"])
    theirs = client.get(listing, headers=demo[2]["manager"])
    assert [item["id"] for item in own.json()] == [str(row.id)]
    assert [item["id"] for item in theirs.json()] == [str(other_draft.id)]


def test_list_current_drafts(db: Session, demo: tuple, client: TestClient) -> None:
    p = principal(db, demo)
    old = proposal(db, demo)
    current = proposal(db, demo)
    for status in ("applied", "discarded", "stale", "undone"):
        db.add(
            AdminChangeSet(
                org_id=p.org_id,
                created_by_user_id=p.user_id,
                session_id=current.session_id,
                status=status,
                items=current.items,
            )
        )
    db.commit()
    url = f"{demo[0]}/admin-assistant/change-sets"
    params = {"status": "draft", "function": "update_update_settings"}
    response = client.get(url, params=params, headers=demo[2]["admin"])
    assert response.status_code == 200
    assert response.json() == [c.public(current).model_dump(mode="json")]
    assert c.get(db, p, old.id).status == "draft"
    assert (
        client.get(
            url, params={**params, "function": "unknown"}, headers=demo[2]["admin"]
        ).json()
        == []
    )
    assert (
        client.get(
            url, params={**params, "status": "applied"}, headers=demo[2]["admin"]
        ).status_code
        == 422
    )
    assert c.list_drafts(db, replace(p, org_id=uuid4()), params["function"]) == []
    store.create_session(db, p)
    assert client.get(url, params=params, headers=demo[2]["admin"]).json() == []


def test_migration(migration_engine: Engine) -> None:
    migrate(migration_engine, "downgrade", "b261001bc001")
    assert "admin_change_set" not in inspect(migration_engine).get_table_names()
    migrate(migration_engine, "upgrade", "head")
    assert len(inspect(migration_engine).get_foreign_keys("admin_change_set")) == 4


def test_deferred_foreign_key_migration(migration_engine: Engine) -> None:
    original_oids = None
    for action, revision, deferred in (
        ("upgrade", "head", True),
        ("downgrade", "b263001bc001", False),
        ("upgrade", "head", True),
    ):
        migrate(migration_engine, action, revision)
        with migration_engine.connect() as connection:
            constraints = connection.execute(
                text(
                    "SELECT oid, condeferrable, condeferred FROM pg_constraint "
                    "WHERE conrelid = 'admin_change_set'::regclass AND contype = 'f'"
                )
            ).all()
        assert len(constraints) == 4
        assert all(
            row.condeferrable == row.condeferred == deferred for row in constraints
        )
        oids = {row.oid for row in constraints}
        if original_oids is None:
            original_oids = oids
        assert oids == original_oids


@pytest.mark.parametrize(
    "scenario",
    ["rollback_occupied_email", "stale_roster", "stale_accounts", "authz_tenant"],
)
def test_roster_and_issue_accounts_rollback_stale_and_authz(
    db: Session,
    tenant: SetupTenant,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> None:
    p = tenant_principal(db, tenant)
    sid = store.create_session(db, p).id
    occupied_email = f"taken-{uuid4()}@example.com"
    if scenario == "stale_accounts":
        emp_a = Employee(
            org_id=p.org_id,
            employee_code="STALE-A",
            display_name="待发号A",
            work_email=f"stale-a-{uuid4()}@example.com",
            employment_status=EmploymentStatus.ACTIVE,
        )
        db.add(emp_a)
        db.commit()

    rows = [
        {
            "action": "onboard",
            "employee_code": "R01",
            "display_name": "研发一",
            "department": "研发部",
            "email": occupied_email
            if scenario == "rollback_occupied_email"
            else f"r01-{uuid4()}@example.com",
        },
        {
            "action": "onboard",
            "employee_code": "R02",
            "display_name": "交付二",
            "department": "产品交付部",
            "email": f"r02-{uuid4()}@example.com",
        },
    ]
    change = c.propose(
        db,
        p,
        sid,
        ProposeChanges.model_validate(
            {
                "items": [
                    {
                        "function": "draft_roster_from_material",
                        "args": {
                            "materials": [{"label": "试点", "attachment_id": None}],
                            "rows": rows,
                        },
                    },
                    {"function": "issue_accounts", "args": {}},
                ]
            }
        ),
    )
    db.commit()
    emp_before = len(db.exec(select(Employee).where(Employee.org_id == p.org_id)).all())
    dept_before = len(
        db.exec(select(Department).where(Department.org_id == p.org_id)).all()
    )
    import_before = len(
        db.exec(select(RosterImport).where(RosterImport.org_id == p.org_id)).all()
    )
    member_before = len(
        db.exec(select(OrgMembership).where(OrgMembership.org_id == p.org_id)).all()
    )
    rev_before = db.get_one(Organization, p.org_id).roster_revision

    if scenario == "rollback_occupied_email":
        assert c.apply(db, p, change.id, change.revision).status == "draft"
        orig_issue = accounts.issue_accounts

        def collide_then_issue(
            session: Session, principal_arg: object, body_arg: IssueAccounts
        ) -> tuple[Organization, list[list[str]]]:
            with Session(session.get_bind()) as other:
                foreign_user = User(
                    username=occupied_email,
                    email=occupied_email,
                    hashed_password="synthetic",
                )
                other.add(foreign_user)
                other.flush()
                other.add(
                    OrgMembership(org_id=tenant.foreign_org_id, user_id=foreign_user.id)
                )
                other.commit()
            return orig_issue(session, principal_arg, body_arg)  # type: ignore[arg-type]

        monkeypatch.setattr(accounts, "issue_accounts", collide_then_issue)
        with pytest.raises(c.ChangeSetError, match="所有改动均已回滚") as err:
            c.apply(db, p, change.id, change.revision)
        assert err.value.status_code == 409
        assert "邮箱已被占用" in err.value.detail
        db.expire_all()
        assert c.get(db, p, change.id).status == "draft"
        assert (
            len(db.exec(select(Employee).where(Employee.org_id == p.org_id)).all())
            == emp_before
        )
        assert (
            len(db.exec(select(Department).where(Department.org_id == p.org_id)).all())
            == dept_before
        )
        assert (
            len(
                db.exec(
                    select(RosterImport).where(RosterImport.org_id == p.org_id)
                ).all()
            )
            == import_before
        )
        assert (
            len(
                db.exec(
                    select(OrgMembership).where(OrgMembership.org_id == p.org_id)
                ).all()
            )
            == member_before
        )
        assert db.get_one(Organization, p.org_id).roster_revision == rev_before
    elif scenario in ("stale_roster", "stale_accounts"):
        if scenario == "stale_roster":
            db.get_one(Organization, p.org_id).roster_revision += 1
            db.commit()
        else:
            existing = db.exec(
                select(Employee).where(
                    Employee.org_id == p.org_id, Employee.employee_code == "STALE-A"
                )
            ).one()
            accounts.issue_accounts(db, p, IssueAccounts(employee_ids=[existing.id]))
            db.commit()
        with pytest.raises(c.ChangeSetError, match="内容已更新") as err:
            c.apply(db, p, change.id, change.revision)
        assert err.value.status_code == 409
        assert c.get(db, p, change.id).status == "stale"
    else:
        for role in ("manager", "employee", "foreign"):
            res = client.post(
                f"{tenant.url}/admin-assistant/change-sets/{change.id}/apply",
                headers=tenant.auth[role],
                json={"revision": change.revision},
            )
            assert res.status_code in (403, 404)
            bad_p = (
                replace(p, org_id=tenant.foreign_org_id)
                if role == "foreign"
                else replace(p, is_org_admin=False)
            )
            with pytest.raises(Exception) as exc:
                c.propose(
                    db,
                    bad_p,
                    sid,
                    ProposeChanges.model_validate(
                        {
                            "items": [
                                {
                                    "function": "draft_roster_from_material",
                                    "args": {
                                        "materials": [
                                            {"label": "试点", "attachment_id": None}
                                        ],
                                        "rows": rows,
                                    },
                                },
                                {"function": "issue_accounts", "args": {}},
                            ]
                        }
                    ),
                )
            assert getattr(exc.value, "status_code", None) in (403, 404)
        db.expire_all()
        assert (
            len(db.exec(select(Employee).where(Employee.org_id == p.org_id)).all())
            == emp_before
        )
