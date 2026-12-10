import pytest
from sqlalchemy import Engine
from sqlmodel import Session

from app.domains.change_request.models import ProfileChangeRequest, RequestOrigin
from app.domains.org.models import Employee, Organization
from tests.utils.migrations import migrate


@pytest.mark.slow
def test_feedback_migration(migration_engine: Engine) -> None:
    parent = "c836001bc001"
    migrate(migration_engine, "downgrade", parent)
    with Session(migration_engine) as session:
        org = Organization(name="合成迁移企业", slug="synthetic-feedback")
        session.add(org)
        session.flush()
        employee = Employee(org_id=org.id, display_name="合成员工")
        session.add(employee)
        session.flush()
        legacy = ProfileChangeRequest(
            org_id=org.id,
            subject_employee_id=employee.id,
            origin="import",
            status="draft",
            author={"actor_type": "user"},
        )
        session.add(legacy)
        session.flush()
        legacy_id = legacy.id
        session.commit()
    migrate(migration_engine, "upgrade", "head")
    migrate(migration_engine, "downgrade", parent)
    migrate(migration_engine, "upgrade", "head")
    with Session(migration_engine) as session:
        row = session.get(ProfileChangeRequest, legacy_id)
        assert row and row.origin == RequestOrigin.IMPORT
        row.origin = RequestOrigin.ASSIGNMENT_FEEDBACK
        session.commit()
    with pytest.raises(RuntimeError, match="存在工作反馈请求"):
        migrate(migration_engine, "downgrade", parent)
    with Session(migration_engine) as session:
        row = session.get(ProfileChangeRequest, legacy_id)
        assert row and row.origin == RequestOrigin.ASSIGNMENT_FEEDBACK
