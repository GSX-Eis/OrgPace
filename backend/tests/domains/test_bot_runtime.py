import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier, Event
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.authz.deps import get_org_principal
from app.core.db import engine
from app.domains.admin_assistant.models import (
    AdminAssistantAttachment,
    AdminAssistantMessage,
    AdminAssistantSession,
    AdminChangeSet,
)
from app.domains.base import utc_now
from app.domains.bot import store
from app.domains.bot.admission import (
    BotBusy,
    BotDraftingPriority,
    BotQuotaPaused,
    BotRateLimited,
    begin_turn,
)
from app.domains.bot.models import BotAttachment, BotMessage, BotSession, BotSetting
from app.domains.bot.settings import BotSettings
from app.domains.chat_runtime import admission
from app.domains.model.client import ModelRateLimited
from app.domains.model.models import ModelSetting
from app.domains.model.pi_client import PiBusy
from app.domains.org.models import OrgMembership, Role, RoleGrant
from app.worker.tasks import cleanup_bot_messages, draft_initial
from tests.api.routes.test_employee_requests import principal_for
from tests.authz.test_tenant_access import headers
from tests.authz.test_tenant_access import tenant_data as tenant_data
from tests.utils.migrations import migrate


def test_storage_ciphertext_scope_and_history(demo: tuple, db: Session) -> None:
    _, people, _ = demo
    p = principal_for(db, people["E02"].org_id)
    session = store.create_session(db, p)
    assert session.id.version == 4
    message = store.append_message(db, session, "user", {"text": "合成私密经历"})
    db.commit()
    assert (
        "合成私密经历"
        not in db.exec(
            select(BotMessage.ciphertext).where(BotMessage.id == message.id)
        ).one()
    )
    assert store.list_messages(db, p, session.id)[0].payload == {"text": "合成私密经历"}
    assert store.load_state(db, session) is None
    for wrong in (
        replace(p, employee_id=people["E01"].id),
        replace(p, org_id=uuid4()),
        replace(p, employee_id=None),
    ):
        for read in (store.get_session, store.list_messages):
            with pytest.raises(store.BotSessionNotFound):
                read(db, wrong, session.id)
    with pytest.raises(store.BotSessionNotFound):
        store.create_session(db, replace(p, employee_id=None))
    for _ in range(25):
        store.append_message(db, session, "assistant", "x" * 2000)
    db.commit()
    assert len(store.list_messages(db, p, session.id)) == 26
    db.delete(session)
    db.commit()
    assert (
        db.exec(select(BotMessage).where(BotMessage.session_id == session.id)).all()
        == []
    )


@pytest.mark.parametrize("days", [0, 7])
def test_retention_and_no_resurrection(demo: tuple, db: Session, days: int) -> None:
    _, people, _ = demo
    p = principal_for(db, people["E02"].org_id)
    now = utc_now()
    db.add(BotSetting(org_id=p.org_id, retention_days=days))
    db.commit()
    session = store.create_session(db, p)
    old = store.append_message(db, session, "user", "过期合成消息")
    old.created_at = now - timedelta(days=8)
    recent = store.append_message(db, session, "assistant", "保留合成消息")
    session.last_activity_at = now - timedelta(hours=3)
    db.add_all([old, session])
    db.commit()
    assert len(store.list_messages(db, p, session.id)) == (1 if days else 0)
    if not days:
        # A new turn must not resurrect idle history before the scheduled sweep.
        store.append_message(db, session, "user", "新会话内容")
        db.commit()
        assert [m.payload for m in store.list_messages(db, p, session.id)] == [
            "新会话内容"
        ]
        session.last_activity_at = now - timedelta(hours=3)
        db.add(session)
        db.commit()
    store.cleanup_messages(db, now)
    remaining = db.exec(
        select(BotMessage).where(BotMessage.session_id == session.id)
    ).all()
    assert [m.id for m in remaining] == ([recent.id] if days else [])
    assert store.get_session(db, p, session.id).id == session.id
    cleanup_bot_messages(0)


@pytest.mark.parametrize("days", [0, 7])
def test_cleanup_failure_isolated_per_org(
    tenant_data: tuple,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    days: int,
) -> None:
    orgs, _, employees, users = tenant_data
    now = utc_now()
    records = {}
    for org, employee, user in zip(
        orgs, [employees[0], employees[-1]], [users[0], users[3]], strict=True
    ):
        db.add(BotSetting(org_id=org.id, retention_days=days))
        sessions = [
            BotSession(org_id=org.id, employee_id=employee.id),
            AdminAssistantSession(org_id=org.id, user_id=user.id),
        ]
        db.add_all(sessions)
        db.flush()
        for session, attachment_type in zip(
            sessions, (BotAttachment, AdminAssistantAttachment), strict=True
        ):
            db.add(
                attachment_type(
                    org_id=org.id,
                    session_id=session.id,
                    kind="file",
                    filename="synthetic.txt",
                    mime_type="text/plain",
                    size=1,
                    ciphertext="synthetic-original",
                    text_ciphertext="synthetic-extracted",
                    created_at=now - timedelta(days=8),
                )
            )
            message = store.append_message(db, session, "user", "合成过期原文")
            message.created_at = now - timedelta(days=8)
            store.save_state(db, session, {"version": 1, "messages": []})
            session.last_activity_at = now - timedelta(days=8)
            db.add_all([message, session])
        draft = AdminChangeSet(
            org_id=org.id,
            session_id=sessions[1].id,
            created_by_user_id=user.id,
            items=[{"function": "issue_accounts", "args": {}}],
            secrets="synthetic-encrypted-upload",
            confirmed_once_at=now,
        )
        db.add(draft)
        records[org.id] = (sessions, draft)
    db.commit()
    visited = []
    read_settings = store.read_settings

    def fail_first(db: Session, org_id: UUID) -> BotSettings:
        if org_id in records:
            visited.append(org_id)
            if len(visited) == 1:
                db.exec(text("SELECT 1 / 0 /* synthetic-private-cleanup */"))
        return read_settings(db, org_id)

    monkeypatch.setattr(store, "read_settings", fail_first)
    store.cleanup_messages(db, now)
    assert len(visited) == 2
    for org_id in visited:
        sessions, draft = records[org_id]
        failed = org_id == visited[0]
        for session, message_type, attachment_type in zip(
            sessions,
            [BotMessage, AdminAssistantMessage],
            [BotAttachment, AdminAssistantAttachment],
            strict=True,
        ):
            assert (
                bool(
                    db.exec(
                        select(attachment_type).where(
                            attachment_type.org_id == org_id,
                            attachment_type.session_id == session.id,
                        )
                    ).all()
                )
                == failed
            )
            db.refresh(session)
            assert bool(session.state_ciphertext) == failed
            assert (
                bool(
                    db.exec(
                        select(message_type).where(
                            message_type.session_id == session.id
                        )
                    ).all()
                )
                == failed
            )
        db.refresh(draft)
        assert draft.status == ("draft" if failed else "stale")
        assert bool(draft.secrets) == failed
        assert bool(draft.confirmed_once_at) == failed
    logs = [r.getMessage() for r in caplog.records if r.name == store.__name__]
    assert logs == [f"org_id={visited[0]} error_type=DataError"]


def test_settings_validation_and_auth(
    demo: tuple, client: TestClient, db: Session
) -> None:
    url, people, auth = demo
    endpoint = url + "/bot-settings"
    assert client.get(endpoint, headers=auth["admin"]).json() == {
        "question_guide": "",
        "retention_days": 0,
    }
    for role in ("employee", "manager", "foreign"):
        assert client.get(endpoint, headers=auth[role]).status_code in (403, 404)
        assert client.put(endpoint, headers=auth[role], json={}).status_code in (
            403,
            404,
        )
    for invalid in (
        {"retention_days": -1},
        {"retention_days": 31},
        {"question_guide": "问" * 4001},
    ):
        assert (
            client.put(endpoint, headers=auth["admin"], json=invalid).status_code == 422
        )
    body = {"retention_days": 7, "question_guide": "请询问已经确认的经历"}
    assert client.put(endpoint, headers=auth["admin"], json=body).json() == body
    assert client.get(endpoint, headers=auth["admin"]).json() == body
    foreign_url = url.rsplit("/", 1)[0] + "/" + str(uuid4()) + "/bot-settings"
    assert client.put(foreign_url, headers=auth["admin"], json=body).status_code == 404
    assert (
        db.exec(
            select(BotSetting).where(BotSetting.org_id != people["E02"].org_id)
        ).all()
        == []
    )


def test_two_tenants_remain_isolated(
    tenant_data: tuple, client: TestClient, db: Session
) -> None:
    orgs, _, _, users = tenant_data
    p = get_org_principal(orgs[0].id, users[2], db)
    foreign = get_org_principal(orgs[1].id, users[3], db)
    a, b = store.create_session(db, p), store.create_session(db, foreign)
    store.append_message(db, a, "user", "企业甲的合成消息")
    store.append_message(db, b, "user", "企业乙的合成消息")
    db.commit()
    for principal, own, other in ((p, a, b), (foreign, b, a)):
        assert len(store.list_messages(db, principal, own.id)) == 1
        with pytest.raises(store.BotSessionNotFound):
            store.list_messages(db, principal, other.id)
        with pytest.raises(store.BotSessionNotFound):
            with begin_turn(db, principal, other, "禁止跨企业"):
                pytest.fail("cross-tenant turn")
    db.add(
        BotMessage(
            org_id=foreign.org_id, session_id=a.id, role="user", ciphertext="synthetic"
        )
    )
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    membership = db.exec(
        select(OrgMembership).where(
            OrgMembership.org_id == foreign.org_id, OrgMembership.user_id == users[3].id
        )
    ).one()
    db.add(
        RoleGrant(
            org_id=foreign.org_id, membership_id=membership.id, role=Role.ORG_ADMIN
        )
    )
    db.commit()
    left, right = [f"/api/v1/orgs/{o.id}/bot-settings" for o in orgs]
    assert (
        client.put(
            left, headers=headers(users[0]), json={"retention_days": 7}
        ).status_code
        == 200
    )
    assert (
        client.put(
            right, headers=headers(users[3]), json={"retention_days": 30}
        ).status_code
        == 200
    )
    assert client.get(left, headers=headers(users[0])).json()["retention_days"] == 7
    assert client.get(right, headers=headers(users[3])).json()["retention_days"] == 30
    assert client.get(left, headers=headers(users[3])).status_code == 404


def test_concurrent_leases_and_org_capacity(demo: tuple, db: Session) -> None:
    _, people, _ = demo
    p = principal_for(db, people["E02"].org_id)
    a = store.create_session(db, p)
    other = replace(p, employee_id=people["E01"].id)
    b = store.create_session(db, other)
    c = store.create_session(db, p)
    db.commit()
    ready, release = Barrier(3), Event()

    def hold(principal: admission.Principal, row: BotSession) -> None:
        with (
            Session(engine) as connection,
            begin_turn(connection, principal, row, "合成并发输入"),
        ):
            ready.wait(timeout=10)
            assert release.wait(10)

    started = time.monotonic()
    with ThreadPoolExecutor(2) as pool:
        for _ in range(8):
            release.clear()
            futures = [pool.submit(hold, p, a), pool.submit(hold, other, b)]
            try:
                ready.wait(timeout=10)
                with Session(engine) as connection:
                    for row in (a, c):
                        with pytest.raises(BotBusy):
                            with begin_turn(connection, p, row, "不得写入"):
                                pytest.fail("overlapping turn admitted")
                time.sleep(0.03)
            finally:
                release.set()
            for future in futures:
                future.result(timeout=10)
    logging.getLogger(__name__).warning(
        "Synthetic database load: batches=8 delay_ms=30 accepted=16 rejected=16 elapsed_ms=%d org_limit=2",
        round((time.monotonic() - started) * 1000),
    )
    db.expire_all()
    assert all(db.get(BotSession, r.id).lease_until is None for r in (a, b, c))
    assert len(store.list_messages(db, p, a.id)) == 8
    assert len(store.list_messages(db, other, b.id)) == 8
    assert not store.list_messages(db, p, c.id)


def test_hourly_limit_across_sessions_and_expiry(
    demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, people, _ = demo
    p = principal_for(db, people["E02"].org_id)
    a, b = store.create_session(db, p), store.create_session(db, p)
    now = utc_now()
    monkeypatch.setattr(admission, "utc_now", lambda: now)
    for index in range(30):
        with begin_turn(db, p, a if index % 2 else b, "合成输入"):
            pass
    with pytest.raises(BotRateLimited) as error:
        with begin_turn(db, p, a, "第31轮"):
            pytest.fail("rate limit bypassed")
    assert (
        now + timedelta(minutes=59) < error.value.retry_at < now + timedelta(minutes=61)
    )
    assert db.get(BotSession, a.id).turn_count == 15
    monkeypatch.setattr(
        admission, "utc_now", lambda: now + timedelta(hours=1, minutes=1)
    )
    with begin_turn(db, p, a, "限频已恢复"):
        pass
    assert db.get(BotSession, a.id).turn_count == 16


def test_hourly_limit_race_uses_database(demo: tuple, db: Session) -> None:
    _, people, _ = demo
    p = principal_for(db, people["E02"].org_id)
    a, b = store.create_session(db, p), store.create_session(db, p)
    for _ in range(29):
        store.append_message(db, a, "user", "合成历史")
    db.commit()
    ready = Barrier(2)

    def attempt(row: BotSession) -> str:
        with Session(engine) as connection:
            ready.wait(timeout=10)
            try:
                with begin_turn(connection, p, row, "争抢第30轮"):
                    return "accepted"
            except BotRateLimited:
                return "limited"

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(attempt, row) for row in (a, b)]
        assert sorted(f.result(timeout=10) for f in futures) == ["accepted", "limited"]
    assert (
        len(store.list_messages(db, p, a.id)) + len(store.list_messages(db, p, b.id))
        == 30
    )


def test_expired_lease_successor_and_failure_release(
    demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, people, _ = demo
    p = principal_for(db, people["E02"].org_id)
    row = store.create_session(db, p)
    row.lease_until = utc_now() - timedelta(seconds=1)
    db.add(row)
    db.commit()
    now = utc_now()
    with Session(engine) as first, Session(engine) as second:
        old = begin_turn(first, p, row, "前一轮")
        old.__enter__()
        monkeypatch.setattr(admission, "utc_now", lambda: now + timedelta(seconds=80))
        with pytest.raises(BotBusy):
            with begin_turn(second, p, row, "原期限后仍在处理"):
                pytest.fail("the three-minute turn lost its lease")
        monkeypatch.setattr(
            admission,
            "utc_now",
            lambda: now + timedelta(seconds=admission.LEASE_SECONDS + 5),
        )
        with begin_turn(second, p, row, "接管"):
            old.__exit__(None, None, None)
            second.expire_all()
            assert store.get_session(second, p, row.id).lease_until is not None
    for error in (RuntimeError("synthetic"), PiBusy("busy")):
        with pytest.raises(BotBusy if isinstance(error, PiBusy) else RuntimeError):
            with begin_turn(db, p, row, "异常轮"):
                store.append_message(db, row, "assistant", "未完成，不应保存")
                raise error
        db.expire_all()
        assert db.get(BotSession, row.id).lease_until is None
    assert all(
        m.payload != "未完成，不应保存" for m in store.list_messages(db, p, row.id)
    )


def test_takeover_immediately_after_admission_commit(
    demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, people, _ = demo
    p = principal_for(db, people["E02"].org_id)
    row = store.create_session(db, p)
    now = utc_now()
    with Session(engine) as first, Session(engine) as second:
        successor = begin_turn(second, p, row, "接管轮次")

        def pause_after_commit(_db: Session) -> None:
            monkeypatch.setattr(
                admission,
                "utc_now",
                lambda: now + timedelta(seconds=admission.LEASE_SECONDS + 5),
            )
            successor.__enter__()

        event.listen(first, "after_commit", pause_after_commit, once=True)
        try:
            with begin_turn(first, p, row, "进程在提交后暂停"):
                pass
            second.expire_all()
            assert store.get_session(second, p, row.id).lease_until is not None
        finally:
            successor.__exit__(None, None, None)


def test_quota_pause_and_drafting_priority(demo: tuple, db: Session) -> None:
    _, people, _ = demo
    p = principal_for(db, people["E02"].org_id)
    row = store.create_session(db, p)
    setting = ModelSetting(
        org_id=p.org_id, kind="cloud_api", updated_by_user_id=p.user_id
    )
    db.add(setting)
    db.commit()
    for retry in (None, utc_now() + timedelta(minutes=10)):
        setting.paused_until = None
        db.add(setting)
        db.commit()
        with pytest.raises(BotQuotaPaused) as error:
            with begin_turn(db, p, row, "额度不足"):
                raise ModelRateLimited(retry)
        assert error.value.estimated is (retry is None)
        with pytest.raises(BotQuotaPaused):
            with begin_turn(db, p, row, "共享暂停"):
                pytest.fail("quota pause ignored")
        db.refresh(row)
        assert row.lease_until is None
    setting.paused_until = utc_now() - timedelta(seconds=1)
    db.add(setting)
    job_id = draft_initial.configure(
        connection=db.connection().connection.driver_connection
    ).defer(org_id=str(p.org_id))
    db.execute(
        text("UPDATE procrastinate_jobs SET status='doing' WHERE id=:id"),
        {"id": job_id},
    )
    db.commit()
    try:
        with begin_turn(db, p, row, "API key 不受运行中的起草影响"):
            pass
        setting.kind = "chatgpt_subscription"
        db.add(setting)
        db.commit()
        with pytest.raises(BotDraftingPriority):
            with begin_turn(db, p, row, "订阅让位"):
                pytest.fail("drafting priority ignored")
        setting.kind = "cloud_api"
        db.add(setting)
        db.execute(
            text("UPDATE procrastinate_jobs SET status='todo' WHERE id=:id"),
            {"id": job_id},
        )
        db.commit()
        with pytest.raises(BotBusy):
            with begin_turn(db, p, row, "部署起草队列优先"):
                pytest.fail("draft queue ignored")
    finally:
        db.rollback()
        db.execute(text("DELETE FROM procrastinate_jobs WHERE id=:id"), {"id": job_id})
        db.commit()


def test_migration_roundtrip(migration_engine: Engine) -> None:
    migrate(migration_engine, "downgrade", "b102001bc001")
    assert "bot_session" not in inspect(migration_engine).get_table_names()
    migrate(migration_engine, "upgrade", "head")
    assert {"bot_session", "bot_message", "bot_setting"} <= set(
        inspect(migration_engine).get_table_names()
    )
    assert len(inspect(migration_engine).get_foreign_keys("bot_message")) == 2
    migrate(migration_engine, "downgrade", "b102001bc001")
    migrate(migration_engine, "upgrade", "head")


def test_streaming_turn_releases_org_locks_and_preserves_counts(
    isolated_demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlmodel import col

    from app.domains.bot import core
    from app.domains.model.client import ModelUnavailable
    from app.domains.model.pi_client import TurnResult, TurnStream
    from app.domains.org.departments import DepartmentUpdate, update_department
    from app.domains.org.models import Department
    from app.models import User

    _, people, _ = isolated_demo
    org_id = people["E02"].org_id
    admin_u = db.exec(
        select(User)
        .join(OrgMembership, col(OrgMembership.user_id) == col(User.id))
        .join(RoleGrant, col(RoleGrant.membership_id) == col(OrgMembership.id))
        .where(
            OrgMembership.org_id == org_id,
            RoleGrant.role == Role.ORG_ADMIN,
            col(User.is_superuser).is_(False),
        )
    ).one()
    emp_u = db.exec(
        select(User)
        .join(OrgMembership, col(OrgMembership.user_id) == col(User.id))
        .where(
            OrgMembership.org_id == org_id,
            OrgMembership.employee_id == people["E02"].id,
        )
    ).one()
    db.add(
        ModelSetting(
            org_id=org_id,
            updated_by_user_id=admin_u.id,
            enabled=True,
            kind="cloud_api",
            provider="openai-compatible",
            model="synthetic",
            base_url="http://127.0.0.1/v1",
        )
    )
    db.commit()
    p, admin_p = (
        get_org_principal(org_id, emp_u, db),
        get_org_principal(org_id, admin_u, db),
    )
    dept = db.exec(select(Department).where(Department.org_id == org_id)).first()
    assert dept is not None
    sess = store.create_session(db, p)

    def mk_s(tag: str) -> TurnStream:
        return TurnStream(tag, lambda _t: None, lambda *_a: None, Event())

    # 1. Streaming run_turn must NOT hold RowShareLock on organization or block update_department.
    entered, release = Event(), Event()

    def blocked_run(*_a: object, **_k: object) -> TurnResult:
        entered.set()
        assert release.wait(timeout=5)
        return TurnResult(
            text="规划完成", stop_reason="stop", model_calls=1, tool_calls=0
        )

    monkeypatch.setattr(core.pi_client, "run_turn", blocked_run)
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as turn_db:
        fut = pool.submit(core.turn, turn_db, p, sess.id, "规划一", stream=mk_s("lock"))
        assert entered.wait(timeout=5)
        with Session(engine) as admin_db:
            admin_db.execute(text("SET LOCAL lock_timeout = '500ms'"))
            locks = admin_db.execute(
                text(
                    "SELECT count(*) FROM pg_locks l "
                    "JOIN pg_database d ON l.database = d.oid "
                    "JOIN pg_class c ON l.relation = c.oid "
                    "WHERE d.datname = current_database() "
                    "AND c.relname = 'organization' AND l.mode = 'RowShareLock' "
                    "AND l.pid <> pg_backend_pid()"
                )
            ).scalar_one()
            assert locks == 0
            upd = DepartmentUpdate(name="并发改名")
            assert update_department(admin_db, admin_p, dept.id, upd).name == "并发改名"
        release.set()
        assert fut.result(timeout=10).messages[0].text == "规划完成"

    # 2. Cancelled streaming turn writes zero messages and leaves turn_count=1.
    cs = mk_s("cancel")
    monkeypatch.setattr(
        core.pi_client,
        "run_turn",
        lambda *_a, **_k: (
            cs.cancelled.set(),
            TurnResult(text="x", stop_reason="stop", model_calls=1, tool_calls=0),
        )[1],
    )
    assert core.turn(db, p, sess.id, "已取消输入", stream=cs).messages == []

    # 3. Streaming fallback writes user + assistant once (turn_count=2).
    monkeypatch.setattr(
        core.pi_client,
        "run_turn",
        lambda *_a, **_k: (_ for _ in ()).throw(ModelUnavailable("unavailable")),
    )
    core.turn(db, p, sess.id, "异常降级输入", stream=mk_s("fallback"))

    # 4. Model-disabled early return in streaming mode writes user before assistant (turn_count=3).
    setting = db.get(ModelSetting, org_id)
    assert setting is not None
    setting.enabled = False
    db.add(setting)
    db.commit()
    core.turn(db, p, sess.id, "未启用模型输入", stream=mk_s("early"))

    db.expire_all()
    row = db.get(BotSession, sess.id)
    assert row is not None and row.turn_count == 3 and row.lease_until is None
    msgs = store.messages_for(db, row)
    assert [m.role for m in msgs] == ["user", "assistant"] * 3
    assert [msgs[i].payload["text"] for i in (0, 2, 4)] == [
        "规划一",
        "异常降级输入",
        "未启用模型输入",
    ]


def test_streaming_multistep_read_tools_release_locks_and_defer_request_ids(
    isolated_demo: tuple, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlmodel import col

    from app.domains.bot import core
    from app.domains.capability.models import (
        CapabilityDefinition,
        CapabilitySchemaVersion,
        SchemaStatus,
    )
    from app.domains.capacity.models import CapacitySetting
    from app.domains.change_request import employee as cr_employee
    from app.domains.change_request.models import ChangeOp
    from app.domains.change_request.schemas import ItemInput
    from app.domains.model.client import ModelUnavailable
    from app.domains.model.pi_client import TurnResult, TurnStream
    from app.domains.org.departments import DepartmentUpdate, update_department
    from app.domains.org.models import Department
    from app.models import User

    _, people, _ = isolated_demo
    org_id = people["E02"].org_id
    admin_u = db.exec(
        select(User)
        .join(OrgMembership, col(OrgMembership.user_id) == col(User.id))
        .join(RoleGrant, col(RoleGrant.membership_id) == col(OrgMembership.id))
        .where(
            OrgMembership.org_id == org_id,
            RoleGrant.role == Role.ORG_ADMIN,
            col(User.is_superuser).is_(False),
        )
    ).one()
    emp_u = db.exec(
        select(User)
        .join(OrgMembership, col(OrgMembership.user_id) == col(User.id))
        .where(
            OrgMembership.org_id == org_id,
            OrgMembership.employee_id == people["E02"].id,
        )
    ).one()
    db.add(
        ModelSetting(
            org_id=org_id,
            updated_by_user_id=admin_u.id,
            enabled=True,
            kind="cloud_api",
            provider="openai-compatible",
            model="synthetic",
            base_url="http://127.0.0.1/v1",
        )
    )
    cap_setting = db.exec(
        select(CapacitySetting).where(CapacitySetting.org_id == org_id)
    ).first()
    if cap_setting is None:
        db.add(
            CapacitySetting(org_id=org_id, enabled=True, updated_by_user_id=admin_u.id)
        )
    else:
        cap_setting.enabled = True
        db.add(cap_setting)
    p, admin_p = (
        get_org_principal(org_id, emp_u, db),
        get_org_principal(org_id, admin_u, db),
    )
    claimed = {i.capability.key for i in cr_employee.my_profile(p, db).items if i.claim}
    unused_key = next(
        k
        for k in db.exec(
            select(CapabilityDefinition.key)
            .join(
                CapabilitySchemaVersion,
                (
                    col(CapabilitySchemaVersion.org_id)
                    == col(CapabilityDefinition.org_id)
                )
                & (
                    col(CapabilitySchemaVersion.id)
                    == col(CapabilityDefinition.schema_version_id)
                ),
            )
            .where(
                CapabilityDefinition.org_id == org_id,
                CapabilitySchemaVersion.status == SchemaStatus.ACTIVE,
            )
        ).all()
        if k not in claimed
    )
    draft_req = cr_employee.save_draft(
        p,
        db,
        None,
        [
            ItemInput(
                op=ChangeOp.ADD,
                capability_key=unused_key,
                statement="多步测试草稿",
            )
        ],
        "web",
    )
    db.commit()
    dept = db.exec(select(Department).where(Department.org_id == org_id)).first()
    assert dept is not None
    sess_ok = store.create_session(db, p)
    sess_fail = store.create_session(db, p)

    def mk_s(tag: str) -> TurnStream:
        return TurnStream(tag, lambda _t: None, lambda *_a: None, Event())

    # 1. Multi-step read & coordination callbacks release tx between waits and persist request_ids on success.
    entered, release = Event(), Event()

    def multistep_run(*_a: object, **kwargs: object) -> TurnResult:
        on_tool = kwargs["on_tool_call"]
        req_out = on_tool("get_my_requests", {})
        assert "error" not in req_out and not turn_db.in_transaction()
        coord_out = on_tool(
            "coordination",
            {
                "function": "inspect_people",
                "arguments": {"window_start": "2026-12-07", "window_end": "2026-12-20"},
            },
        )
        assert "error" not in coord_out and not turn_db.in_transaction()
        entered.set()
        assert release.wait(timeout=5)
        return TurnResult(
            text="多步完成", stop_reason="stop", model_calls=3, tool_calls=2
        )

    monkeypatch.setattr(core.pi_client, "run_turn", multistep_run)
    with ThreadPoolExecutor(max_workers=1) as pool, Session(engine) as turn_db:
        fut = pool.submit(
            core.turn, turn_db, p, sess_ok.id, "多步读取", stream=mk_s("ok")
        )
        if not entered.wait(timeout=5):
            release.set()
            fut.result(timeout=2)
            pytest.fail("multistep_run did not signal entered")
        with Session(engine) as admin_db:
            admin_db.execute(text("SET LOCAL lock_timeout = '500ms'"))
            locks = admin_db.execute(
                text(
                    "SELECT count(*) FROM pg_locks l "
                    "JOIN pg_database d ON l.database = d.oid "
                    "JOIN pg_class c ON l.relation = c.oid "
                    "WHERE d.datname = current_database() "
                    "AND c.relname = 'organization' AND l.mode = 'RowShareLock' "
                    "AND l.pid <> pg_backend_pid()"
                )
            ).scalar_one()
            assert locks == 0
            upd = DepartmentUpdate(name="多步并发改名")
            assert (
                update_department(admin_db, admin_p, dept.id, upd).name
                == "多步并发改名"
            )
        release.set()
        assert fut.result(timeout=10).messages[0].text == "多步完成"

    # 2. Cancelled turn after multi-step read tools writes nothing and leaves request_ids empty.
    cs = mk_s("cancel-multi")

    def cancel_run(*_a: object, **kwargs: object) -> TurnResult:
        on_tool = kwargs["on_tool_call"]
        assert "error" not in on_tool("get_my_requests", {})
        assert not db.in_transaction()
        assert "error" not in on_tool(
            "coordination",
            {
                "function": "inspect_people",
                "arguments": {"window_start": "2026-12-07", "window_end": "2026-12-20"},
            },
        )
        assert not db.in_transaction()
        cs.cancelled.set()
        return TurnResult(text="x", stop_reason="stop", model_calls=2, tool_calls=2)

    monkeypatch.setattr(core.pi_client, "run_turn", cancel_run)
    assert core.turn(db, p, sess_fail.id, "多步取消", stream=cs).messages == []

    # 3. Fallback after multi-step read tools keeps user -> assistant order and leaves request_ids empty.
    def fallback_run(*_a: object, **kwargs: object) -> TurnResult:
        on_tool = kwargs["on_tool_call"]
        assert "error" not in on_tool("get_my_requests", {})
        assert not db.in_transaction()
        raise ModelUnavailable("unavailable")

    monkeypatch.setattr(core.pi_client, "run_turn", fallback_run)
    core.turn(db, p, sess_fail.id, "多步降级", stream=mk_s("fallback-multi"))

    db.expire_all()
    row_ok = db.get(BotSession, sess_ok.id)
    row_fail = db.get(BotSession, sess_fail.id)
    assert (
        row_ok is not None
        and row_ok.turn_count == 1
        and draft_req.id in row_ok.request_ids
    )
    assert [m.role for m in store.messages_for(db, row_ok)] == ["user", "assistant"]
    assert (
        row_fail is not None and row_fail.turn_count == 1 and row_fail.request_ids == []
    )
    fail_msgs = store.messages_for(db, row_fail)
    assert [m.role for m in fail_msgs] == ["user", "assistant"]
    assert fail_msgs[0].payload["text"] == "多步降级"
