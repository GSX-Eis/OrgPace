from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import Engine, inspect
from sqlmodel import Session, select

from app.domains.org.models import Organization
from app.domains.setup.models import SetupStatus, SetupStepState
from app.models import User
from tests.utils.migrations import migrate


def test_setup_migration_roundtrip(migration_engine: Engine) -> None:
    with Session(migration_engine) as session:
        org = Organization(slug=str(uuid4()), name="合成迁移测试")
        user = User(username=str(uuid4()), hashed_password="unused")
        session.add_all([org, user])
        session.flush()
        session.add(
            SetupStepState(
                org_id=org.id,
                step_key="roster",
                status=SetupStatus.COMPLETED,
                updated_by_user_id=user.id,
            )
        )
        session.commit()
        org_id = org.id
    for action, revision in (("downgrade", "b62c194f83d5"), ("upgrade", "head")):
        migrate(migration_engine, action, revision)
        assert ("setup_step_state" in inspect(migration_engine).get_table_names()) == (
            action == "upgrade"
        )
        assert inspect(migration_engine).has_table("login_attempt")
    with Session(migration_engine) as session:
        assert session.get(Organization, org_id).name == "合成迁移测试"
        assert session.exec(select(SetupStepState)).all() == []


def test_backfill_onboarding_completed_migration_roundtrip(
    migration_engine: Engine,
) -> None:
    migrate(migration_engine, "downgrade", "e62a1b2c3d4f")
    ts = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    with Session(migration_engine) as session:
        org_completed = Organization(slug=str(uuid4()), name="老企业已配模型")
        org_skipped = Organization(slug=str(uuid4()), name="老企业跳过模型")
        org_pending = Organization(slug=str(uuid4()), name="未配模型企业")
        user = User(username=str(uuid4()), hashed_password="unused")
        session.add_all([org_completed, org_skipped, org_pending, user])
        session.flush()
        session.add_all(
            [
                SetupStepState(
                    org_id=org_completed.id,
                    step_key="model",
                    status=SetupStatus.COMPLETED,
                    updated_by_user_id=user.id,
                    updated_at=ts,
                ),
                SetupStepState(
                    org_id=org_skipped.id,
                    step_key="model",
                    status=SetupStatus.SKIPPED,
                    updated_by_user_id=user.id,
                    updated_at=ts,
                ),
                SetupStepState(
                    org_id=org_pending.id,
                    step_key="roster",
                    status=SetupStatus.COMPLETED,
                    updated_by_user_id=user.id,
                    updated_at=ts,
                ),
            ]
        )
        session.commit()
        ids = (org_completed.id, org_skipped.id, org_pending.id, user.id)

    org_completed_id, org_skipped_id, org_pending_id, user_id = ids
    migrate(migration_engine, "upgrade", "head")
    with Session(migration_engine) as session:
        for oid in (org_completed_id, org_skipped_id):
            marker = session.get(SetupStepState, (oid, "onboarding_completed"))
            assert marker is not None
            assert marker.status == SetupStatus.COMPLETED
            assert marker.updated_by_user_id == user_id
            assert marker.updated_at == ts
            assert session.get(SetupStepState, (oid, "model")) is not None
        assert (
            session.get(SetupStepState, (org_pending_id, "onboarding_completed"))
            is None
        )
        assert session.get(SetupStepState, (org_pending_id, "roster")) is not None

    migrate(migration_engine, "downgrade", "e62a1b2c3d4f")
    with Session(migration_engine) as session:
        assert (
            session.exec(
                select(SetupStepState).where(
                    SetupStepState.step_key == "onboarding_completed"
                )
            ).all()
            == []
        )
        assert (
            session.get(SetupStepState, (org_completed_id, "model")).status
            == SetupStatus.COMPLETED
        )
        assert (
            session.get(SetupStepState, (org_skipped_id, "model")).status
            == SetupStatus.SKIPPED
        )
        assert (
            session.get(SetupStepState, (org_pending_id, "roster")).status
            == SetupStatus.COMPLETED
        )

    migrate(migration_engine, "upgrade", "head")
    with Session(migration_engine) as session:
        assert (
            session.get(SetupStepState, (org_completed_id, "onboarding_completed"))
            is not None
        )
        assert (
            session.get(SetupStepState, (org_skipped_id, "onboarding_completed"))
            is not None
        )
        assert (
            session.get(SetupStepState, (org_pending_id, "onboarding_completed"))
            is None
        )
