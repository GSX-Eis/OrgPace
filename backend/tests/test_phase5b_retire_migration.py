from __future__ import annotations

import ast
import os
from collections.abc import Generator, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, event, inspect, text
from sqlmodel import Session, SQLModel, select

import app.domains  # noqa: F401
import app.models  # noqa: F401
from app.core.config import settings
from app.core.db import engine, init_db
from app.domains.capacity.models import (
    CapacityCarryOver,
    CapacityCarryOverItem,
    CapacityForecastEvent,
    CapacityForecastPolicy,
    CapacityInboxLink,
    CapacityRequestStatus,
    CapacitySetting,
    CapacityUnavailability,
    CapacityWeek,
    CapacityWeekForecast,
    CapacityWorkloadRequest,
    ForecastModifierKind,
    ForecastSource,
)
from app.domains.collab.models import (
    ApprovalDecision,
    ApprovalRole,
    CollabCommitment,
    CollabGoal,
    CollabPatch,
    CollabPatchApproval,
    CollabRelation,
    CollabWork,
    CommitmentStatus,
    DependencyKind,
    PatchKind,
    RelationKind,
)
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.org.models import (
    Department,
    Employee,
    Organization,
    OrgMembership,
    Role,
    RoleGrant,
)
from app.domains.work.models import Task
from app.models import User
from app.seed.loader import load_demo
from tests.utils.migrations import (
    insert_historical_rows,
    isolated_database,
    migrate,
    run_scoped_db_name,
)

PREVIOUS = "e61a1b2c3d4f"
REVISION = "e62a1b2c3d4f"
_BACKEND_DIR = Path(__file__).resolve().parents[1]

RETIRED_TABLES: tuple[str, ...] = (
    "planning_option",
    "planning_snapshot",
    "planning_case",
    "capacity_extension_request",
    "capacity_assignment_task",
    "capacity_approval",
    "capacity_assignment",
    "capacity_proposal_line",
    "capacity_proposal",
    "capacity_demand_event",
    "capacity_demand_dependency",
    "capacity_demand",
    "capacity_project",
)
RETAINED_CAPACITY_TABLES: tuple[str, ...] = (
    "capacity_setting",
    "capacity_week",
    "capacity_unavailability",
    "capacity_week_forecast",
    "capacity_forecast_policy",
    "capacity_forecast_event",
    "capacity_carry_over",
    "capacity_carry_over_item",
    "capacity_workload_request",
    "capacity_inbox_link",
)
COLLAB_TABLES: tuple[str, ...] = (
    "collab_goal",
    "collab_work",
    "collab_relation",
    "collab_commitment",
    "collab_patch",
    "collab_patch_approval",
)


def _alembic_config() -> Config:
    config = Config(str(_BACKEND_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(_BACKEND_DIR / "app/alembic"))
    config.attributes["configure_logger"] = False
    return config


def _include_app_object(
    obj: object, name: str | None, type_: str, _reflected: bool, _compare_to: object
) -> bool:
    table_name = (
        name if type_ == "table" else getattr(getattr(obj, "table", None), "name", None)
    )
    return not (isinstance(table_name, str) and table_name.startswith("procrastinate_"))


def _capture_pg_schema(
    target_engine: Engine, tables: tuple[str, ...]
) -> dict[str, Any]:
    with target_engine.connect() as conn:
        col_rows = conn.execute(
            text(
                """
                SELECT
                    c.relname AS table_name,
                    a.attname AS column_name,
                    format_type(a.atttypid, a.atttypmod) AS type_sql,
                    a.attnotnull AS not_null,
                    pg_get_expr(d.adbin, d.adrelid) AS default_expr
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                JOIN pg_attribute a ON a.attrelid = c.oid
                LEFT JOIN pg_attrdef d ON d.adrelid = c.oid AND d.adnum = a.attnum
                WHERE n.nspname = 'public'
                  AND c.relname = ANY(:tables)
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                ORDER BY c.relname, a.attname
                """
            ),
            {"tables": list(tables)},
        ).all()
        con_rows = conn.execute(
            text(
                """
                SELECT
                    c.relname AS table_name,
                    con.conname AS constraint_name,
                    con.contype::text AS constraint_type,
                    pg_get_constraintdef(con.oid, true) AS definition
                FROM pg_constraint con
                JOIN pg_class c ON c.oid = con.conrelid
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relname = ANY(:tables)
                ORDER BY c.relname, con.contype::text, con.conname
                """
            ),
            {"tables": list(tables)},
        ).all()
        idx_rows = conn.execute(
            text(
                """
                SELECT
                    tc.relname AS table_name,
                    ic.relname AS index_name,
                    pg_get_indexdef(ix.indexrelid) AS index_def,
                    ix.indnullsnotdistinct AS nulls_not_distinct,
                    ix.indisunique AS is_unique
                FROM pg_index ix
                JOIN pg_class ic ON ic.oid = ix.indexrelid
                JOIN pg_class tc ON tc.oid = ix.indrelid
                JOIN pg_namespace ns ON ns.oid = tc.relnamespace
                WHERE ns.nspname = 'public'
                  AND tc.relname = ANY(:tables)
                ORDER BY tc.relname, ic.relname
                """
            ),
            {"tables": list(tables)},
        ).all()

    columns: dict[str, dict[str, tuple[str, bool, str | None]]] = {
        t: {} for t in tables
    }
    for row in col_rows:
        columns[row.table_name][row.column_name] = (
            row.type_sql,
            bool(row.not_null),
            row.default_expr,
        )

    constraints: dict[str, dict[str, tuple[str, str]]] = {t: {} for t in tables}
    for row in con_rows:
        constraints[row.table_name][row.constraint_name] = (
            row.constraint_type,
            row.definition,
        )

    indexes: dict[str, dict[str, tuple[str, bool, bool]]] = {t: {} for t in tables}
    for row in idx_rows:
        indexes[row.table_name][row.index_name] = (
            row.index_def,
            bool(row.nulls_not_distinct),
            bool(row.is_unique),
        )

    return {"columns": columns, "constraints": constraints, "indexes": indexes}


def _table_rows_snapshot(
    target_engine: Engine, tables: Sequence[str]
) -> dict[str, list[str]]:
    with target_engine.connect() as conn:
        return {
            table: list(
                conn.execute(
                    text(f"SELECT to_jsonb(r)::text FROM {table} r ORDER BY 1")
                )
                .scalars()
                .all()
            )
            for table in tables
        }


@pytest.fixture(scope="module")
def previous_template() -> Generator[str]:
    template = (
        run_scoped_db_name("p5b_prev")
        if os.environ.get("PYTEST_DB_PREFIX", "").strip()
        else f"phase5b_prev_tpl_{uuid4().hex}"
    )
    with isolated_database(engine.url, template) as tpl_engine:
        migrate(tpl_engine, "upgrade", PREVIOUS)
        tpl_engine.dispose()
        yield template


@pytest.fixture
def previous_migration_engine(previous_template: str) -> Generator[Engine]:
    db_name = (
        run_scoped_db_name("p5b")
        if os.environ.get("PYTEST_DB_PREFIX", "").strip()
        else f"phase5b_prev_{uuid4().hex}"
    )
    with isolated_database(engine.url, db_name, template=previous_template) as isolated:
        yield isolated


def _assert_zero_drift(target_engine: Engine) -> None:
    config = _alembic_config()
    with target_engine.connect() as connection:
        config.attributes["connection"] = connection
        command.check(config)
        ctx = MigrationContext.configure(
            connection,
            opts={"include_object": _include_app_object, "compare_type": True},
        )
        assert compare_metadata(ctx, SQLModel.metadata) == []


def _seed_org_and_depts(
    connection: sa.Connection,
) -> tuple[UUID, UUID, UUID, UUID, UUID]:
    session = Session(bind=connection)
    org = Organization(name="Phase5b测试企业", slug=f"p5b-{uuid4().hex[:8]}")
    user = User(username=f"{uuid4().hex}@example.com", hashed_password="unused")
    insert_historical_rows(session, org, user)
    d1 = Department(org_id=org.id, name="需求部")
    d2 = Department(org_id=org.id, name="交付部")
    session.add_all([d1, d2])
    session.flush()
    emp = Employee(org_id=org.id, department_id=d2.id, display_name="测试员工")
    session.add(emp)
    session.flush()
    session.add(OrgMembership(org_id=org.id, user_id=user.id, employee_id=emp.id))
    session.flush()
    return org.id, user.id, d1.id, d2.id, emp.id


def _seed_retired_target(
    connection: sa.Connection, target: str, status_value: str
) -> None:
    now = datetime.now(UTC)
    d0, d1 = date(2026, 12, 7), date(2026, 12, 18)
    org_id, user_id, dept1_id, dept2_id, emp_id = _seed_org_and_depts(connection)
    project_id = uuid4()

    def add_project() -> None:
        connection.execute(
            text(
                "INSERT INTO capacity_project (id, created_at, org_id, requesting_department_id, "
                "requester_user_id, title, description) "
                "VALUES (:id, :now, :org_id, :dept_id, :user_id, '合成项目', '合成描述')"
            ),
            {
                "id": project_id,
                "now": now,
                "org_id": org_id,
                "dept_id": dept1_id,
                "user_id": user_id,
            },
        )

    def add_demand(demand_id: UUID, status: str = "submitted") -> None:
        connection.execute(
            text(
                "INSERT INTO capacity_demand (id, created_at, org_id, requesting_department_id, "
                "requester_user_id, target_department_id, capability_key, capability_name, "
                "headcount, allocation_percent, window_start, window_end, description, "
                "status, revision, extra_capabilities) "
                "VALUES (:id, :now, :org_id, :d1, :user_id, :d2, 'python', 'Python', "
                "1, 50, :w0, :w1, '合成需求', :status, 1, '[]'::jsonb)"
            ),
            {
                "id": demand_id,
                "now": now,
                "org_id": org_id,
                "d1": dept1_id,
                "d2": dept2_id,
                "user_id": user_id,
                "w0": d0,
                "w1": d1,
                "status": status,
            },
        )

    def add_proposal(
        proposal_id: UUID, demand_id: UUID, status: str = "pending"
    ) -> None:
        fail_reason = "rejected" if status == "failed" else None
        connection.execute(
            text(
                "INSERT INTO capacity_proposal (id, created_at, org_id, demand_id, kind, status, "
                "fail_reason, source_option_id, demand_revision, proposed_by_user_id, "
                "hold_expires_at, revision) "
                "VALUES (:id, :now, :org_id, :demand_id, 'initial', :status, :fail_reason, "
                ":opt_id, 1, :user_id, :exp, 1)"
            ),
            {
                "id": proposal_id,
                "now": now,
                "org_id": org_id,
                "demand_id": demand_id,
                "status": status,
                "fail_reason": fail_reason,
                "opt_id": uuid4(),
                "user_id": user_id,
                "exp": now + timedelta(days=3),
            },
        )

    def add_line(line_id: UUID, proposal_id: UUID) -> None:
        connection.execute(
            text(
                "INSERT INTO capacity_proposal_line (id, created_at, org_id, proposal_id, "
                "employee_id, allocation_percent, start_date, end_date, outside_basis) "
                "VALUES (:id, :now, :org_id, :proposal_id, :emp_id, 50, :d0, :d1, false)"
            ),
            {
                "id": line_id,
                "now": now,
                "org_id": org_id,
                "proposal_id": proposal_id,
                "emp_id": emp_id,
                "d0": d0,
                "d1": d1,
            },
        )

    def add_assignment(
        assignment_id: UUID, demand_id: UUID, status: str = "active"
    ) -> None:
        connection.execute(
            text(
                "INSERT INTO capacity_assignment (id, created_at, org_id, demand_id, employee_id, "
                "allocation_percent, due_date, status, assigned_by_user_id) "
                "VALUES (:id, :now, :org_id, :demand_id, :emp_id, 50, :due, :status, :user_id)"
            ),
            {
                "id": assignment_id,
                "now": now,
                "org_id": org_id,
                "demand_id": demand_id,
                "emp_id": emp_id,
                "due": d1,
                "status": status,
                "user_id": user_id,
            },
        )

    def add_extension(
        ext_id: UUID, assignment_id: UUID, status: str = "pending"
    ) -> None:
        connection.execute(
            text(
                "INSERT INTO capacity_extension_request (id, created_at, org_id, status, reason, "
                "assignment_id, requested_due_date) "
                "VALUES (:id, :now, :org_id, :status, '合成延期理由', :assignment_id, :due)"
            ),
            {
                "id": ext_id,
                "now": now,
                "org_id": org_id,
                "status": status,
                "assignment_id": assignment_id,
                "due": d1 + timedelta(days=7),
            },
        )

    if target == "capacity_project":
        add_project()
        return

    demand_id = uuid4()
    add_demand(
        demand_id, status=status_value if target == "capacity_demand" else "submitted"
    )
    if target == "capacity_demand":
        return

    if target == "capacity_demand_dependency":
        add_project()
        demand2_id = uuid4()
        add_demand(demand2_id)
        connection.execute(
            text(
                "INSERT INTO capacity_demand_dependency (org_id, project_id, demand_id, depends_on_demand_id) "
                "VALUES (:org_id, :project_id, :d1, :d2)"
            ),
            {
                "org_id": org_id,
                "project_id": project_id,
                "d1": demand_id,
                "d2": demand2_id,
            },
        )
        return

    if target == "capacity_demand_event":
        connection.execute(
            text(
                "INSERT INTO capacity_demand_event (id, created_at, org_id, demand_id, kind, "
                "actor_user_id, text, basis, via) "
                "VALUES (:id, :now, :org_id, :demand_id, :kind, :user_id, '合成事件', '{}'::jsonb, 'web')"
            ),
            {
                "id": uuid4(),
                "now": now,
                "org_id": org_id,
                "demand_id": demand_id,
                "kind": status_value,
                "user_id": user_id,
            },
        )
        return

    if target in {
        "capacity_proposal",
        "capacity_proposal_line",
        "capacity_approval",
    }:
        proposal_id = uuid4()
        add_proposal(
            proposal_id,
            demand_id,
            status=status_value if target == "capacity_proposal" else "pending",
        )
        if target == "capacity_proposal":
            return
        line_id = uuid4()
        add_line(line_id, proposal_id)
        if target == "capacity_proposal_line":
            return
        connection.execute(
            text(
                "INSERT INTO capacity_approval (id, created_at, org_id, proposal_id, line_id, "
                "party, decision, reason, user_id, via) "
                "VALUES (:id, :now, :org_id, :proposal_id, :line_id, 'resource_manager', "
                ":decision, '合成审批说明', :user_id, 'web')"
            ),
            {
                "id": uuid4(),
                "now": now,
                "org_id": org_id,
                "proposal_id": proposal_id,
                "line_id": line_id,
                "decision": status_value,
                "user_id": user_id,
            },
        )
        return

    if target in {
        "capacity_assignment",
        "capacity_assignment_task",
        "capacity_extension_request",
        "capacity_inbox_link.extension_request_id",
    }:
        assignment_id = uuid4()
        add_assignment(
            assignment_id,
            demand_id,
            status=status_value if target == "capacity_assignment" else "active",
        )
        if target == "capacity_assignment":
            return
        if target == "capacity_assignment_task":
            session = Session(bind=connection)
            task = Task(
                org_id=org_id,
                source="jira",
                external_key=f"P5B-{uuid4().hex[:6]}",
                title="合成任务",
            )
            session.add(task)
            session.flush()
            connection.execute(
                text(
                    "INSERT INTO capacity_assignment_task (id, org_id, created_at, assignment_id, "
                    "task_id, linked_by_user_id) "
                    "VALUES (:id, :org_id, :now, :assignment_id, :task_id, :user_id)"
                ),
                {
                    "id": uuid4(),
                    "org_id": org_id,
                    "now": now,
                    "assignment_id": assignment_id,
                    "task_id": task.id,
                    "user_id": user_id,
                },
            )
            return
        ext_id = uuid4()
        add_extension(
            ext_id,
            assignment_id,
            status=status_value
            if target == "capacity_extension_request"
            else "approved",
        )
        if target == "capacity_extension_request":
            return
        session = Session(bind=connection)
        inbox = InboxItem(
            org_id=org_id,
            recipient_employee_id=emp_id,
            kind=InboxKind.CAPACITY,
            message="合成延期通知",
        )
        session.add(inbox)
        session.flush()
        connection.execute(
            text(
                "INSERT INTO capacity_inbox_link (id, created_at, org_id, inbox_item_id, extension_request_id) "
                "VALUES (:id, :now, :org_id, :inbox_id, :ext_id)"
            ),
            {
                "id": uuid4(),
                "now": now,
                "org_id": org_id,
                "inbox_id": inbox.id,
                "ext_id": ext_id,
            },
        )
        return

    case_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO planning_case (id, created_at, org_id, demand_id, created_by_user_id) "
            "VALUES (:id, :now, :org_id, :demand_id, :user_id)"
        ),
        {
            "id": case_id,
            "now": now,
            "org_id": org_id,
            "demand_id": demand_id,
            "user_id": user_id,
        },
    )
    if target == "planning_case":
        return

    snapshot_id = uuid4()
    connection.execute(
        text(
            "INSERT INTO planning_snapshot (id, created_at, org_id, case_id, data, fingerprint, created_by_user_id) "
            "VALUES (:id, :now, :org_id, :case_id, '{}'::jsonb, 'fp-1', :user_id)"
        ),
        {
            "id": snapshot_id,
            "now": now,
            "org_id": org_id,
            "case_id": case_id,
            "user_id": user_id,
        },
    )
    if target == "planning_snapshot":
        return

    connection.execute(
        text(
            "INSERT INTO planning_option (id, created_at, org_id, snapshot_id, kind, params, verdict, findings, summary) "
            "VALUES (:id, :now, :org_id, :snapshot_id, :kind, '{}'::jsonb, 'feasible', '[]'::jsonb, '{}'::jsonb)"
        ),
        {
            "id": uuid4(),
            "now": now,
            "org_id": org_id,
            "snapshot_id": snapshot_id,
            "kind": status_value,
        },
    )


@pytest.mark.unit
def test_phase5b_migration_metadata_and_safety() -> None:
    script = ScriptDirectory.from_config(_alembic_config())
    heads = script.get_heads()
    assert len(heads) == 1, f"Expected single Alembic head, got {heads}"
    ancestors = {r.revision for r in script.iterate_revisions(heads[0], "base")}
    assert REVISION in ancestors, (
        f"Expected {REVISION} in single head {heads[0]} ancestry"
    )
    rev = script.get_revision(REVISION)
    assert rev is not None
    assert rev.down_revision == PREVIOUS

    source = Path(rev.path).read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in {"environ", "getenv"}:
            raise AssertionError(
                "Phase 5b migration must not read environment bypasses"
            )

    metadata_tables = set(SQLModel.metadata.tables)
    assert not (set(RETIRED_TABLES) & metadata_tables)
    assert set(RETAINED_CAPACITY_TABLES) <= metadata_tables
    assert set(COLLAB_TABLES) <= metadata_tables
    link_table = SQLModel.metadata.tables["capacity_inbox_link"]
    assert "extension_request_id" not in link_table.c
    assert "fk_capacity_inbox_link_extension_request" not in {
        fk.name for fk in link_table.foreign_keys
    }


def test_ce1_phase5b_roundtrip_and_zero_drift(
    migration_engine: Engine, previous_migration_engine: Engine
) -> None:
    schema_tables = (*RETIRED_TABLES, "capacity_inbox_link")
    expected_e61_schema = _capture_pg_schema(previous_migration_engine, schema_tables)

    # Verify independent historical e61 -> head upgrade also yields zero drift.
    migrate(previous_migration_engine, "upgrade", "head")
    _assert_zero_drift(previous_migration_engine)

    insp_head = inspect(migration_engine)
    head_tables = set(insp_head.get_table_names())
    assert not (set(RETIRED_TABLES) & head_tables)
    assert set(RETAINED_CAPACITY_TABLES) <= head_tables
    assert "extension_request_id" not in {
        c["name"] for c in insp_head.get_columns("capacity_inbox_link")
    }
    assert "fk_capacity_inbox_link_extension_request" not in {
        fk["name"] for fk in insp_head.get_foreign_keys("capacity_inbox_link")
    }
    _assert_zero_drift(migration_engine)

    migrate(migration_engine, "downgrade", PREVIOUS)
    actual_downgraded_schema = _capture_pg_schema(migration_engine, schema_tables)
    assert actual_downgraded_schema == expected_e61_schema

    migrate(migration_engine, "upgrade", "head")
    insp_re = inspect(migration_engine)
    assert not (set(RETIRED_TABLES) & set(insp_re.get_table_names()))
    assert "extension_request_id" not in {
        c["name"] for c in insp_re.get_columns("capacity_inbox_link")
    }
    _assert_zero_drift(migration_engine)


@pytest.mark.migration
def test_ce2_preserves_retained_capacity_and_collab_tables_across_roundtrip(
    previous_migration_engine: Engine,
) -> None:
    monday = date(2026, 12, 7)
    next_monday = monday + timedelta(days=7)
    now = datetime.now(UTC)

    with Session(previous_migration_engine) as db:
        org = Organization(name="保底测试企业", slug=f"keep-{uuid4().hex[:8]}")
        user = User(username=f"{uuid4().hex}@example.com", hashed_password="unused")
        insert_historical_rows(db, org, user)
        dept = Department(org_id=org.id, name="平台部")
        db.add(dept)
        db.flush()
        emp = Employee(org_id=org.id, department_id=dept.id, display_name="张伟")
        db.add(emp)
        db.flush()
        membership = OrgMembership(org_id=org.id, user_id=user.id, employee_id=emp.id)
        db.add(membership)
        db.flush()
        db.add(
            RoleGrant(org_id=org.id, membership_id=membership.id, role=Role.ORG_ADMIN)
        )

        setting = CapacitySetting(
            org_id=org.id, enabled=True, updated_by_user_id=user.id
        )
        week = CapacityWeek(
            org_id=org.id,
            employee_id=emp.id,
            week_start=monday,
            other_percent=30,
            confirmed_by_user_id=user.id,
        )
        unavail = CapacityUnavailability(
            org_id=org.id,
            employee_id=emp.id,
            start_date=monday,
            end_date=monday + timedelta(days=1),
            created_by_user_id=user.id,
        )
        wl_req = CapacityWorkloadRequest(
            org_id=org.id,
            employee_id=emp.id,
            requested_percent=40,
            reason="专项支持",
            status=CapacityRequestStatus.APPROVED,
            start_week=monday,
            end_week=monday,
        )
        carry_over = CapacityCarryOver(org_id=org.id, created_by_user_id=user.id)
        forecast = CapacityWeekForecast(
            org_id=org.id,
            employee_id=emp.id,
            week_start=next_monday,
            forecast_other_percent=20,
            source=ForecastSource.AGENT_AUTO,
            basis_summary="自动预测",
            signals={},
        )
        policy = CapacityForecastPolicy(
            org_id=org.id,
            department_id=dept.id,
            baseline_percent=50,
            updated_by_user_id=user.id,
        )
        event_row = CapacityForecastEvent(
            org_id=org.id,
            department_id=dept.id,
            title="大促演练",
            start_week=monday,
            end_week=next_monday,
            modifier_kind=ForecastModifierKind.DELTA,
            modifier_value=10.0,
            reason="季节性波动",
            created_by_user_id=user.id,
            updated_by_user_id=user.id,
        )
        inbox = InboxItem(
            org_id=org.id,
            recipient_employee_id=emp.id,
            kind=InboxKind.CAPACITY,
            message="负荷调整申请已同意",
        )
        goal = CollabGoal(
            org_id=org.id,
            title="微内核目标",
            target_start=monday,
            target_end=next_monday,
            owner_user_id=user.id,
            context_department_id=dept.id,
        )
        db.add_all(
            [
                setting,
                week,
                unavail,
                wl_req,
                carry_over,
                forecast,
                policy,
                event_row,
                inbox,
            ]
        )
        db.flush()
        insert_historical_rows(db, goal)

        carry_item = CapacityCarryOverItem(
            org_id=org.id,
            batch_id=carry_over.id,
            employee_id=emp.id,
            week_start=next_monday,
            baseline_week_start=monday,
            after_percent=30,
            after_confirmed_at=now,
        )
        link = CapacityInboxLink(
            org_id=org.id,
            inbox_item_id=inbox.id,
            workload_request_id=wl_req.id,
        )
        work1 = CollabWork(
            org_id=org.id,
            goal_id=goal.id,
            title="设计",
            window_start=monday,
            window_end=next_monday,
        )
        work2 = CollabWork(
            org_id=org.id,
            goal_id=goal.id,
            title="联调",
            window_start=monday,
            window_end=next_monday,
        )
        patch = CollabPatch(
            org_id=org.id,
            goal_id=goal.id,
            kind=PatchKind.PROPOSE,
            proposed_by_user_id=user.id,
        )
        db.add_all([carry_item, link, patch])
        db.flush()
        insert_historical_rows(db, work1, work2)

        relation = CollabRelation(
            org_id=org.id,
            goal_id=goal.id,
            relation_kind=RelationKind.WORK_DEPENDENCY,
            source_work_id=work1.id,
            target_work_id=work2.id,
            dependency_kind=DependencyKind.FINISH_TO_START,
        )
        commitment = CollabCommitment(
            org_id=org.id,
            goal_id=goal.id,
            work_id=work1.id,
            employee_id=emp.id,
            allocation_percent=50,
            start_date=monday,
            end_date=next_monday,
            status=CommitmentStatus.ACTIVE,
            source_patch_id=patch.id,
        )
        approval = CollabPatchApproval(
            org_id=org.id,
            patch_id=patch.id,
            approver_user_id=user.id,
            approval_role=ApprovalRole.GOAL_OWNER,
            decision=ApprovalDecision.APPROVED,
        )
        db.add_all([relation, commitment, approval])
        db.commit()
        inbox_id, wl_id, link_id = inbox.id, wl_req.id, link.id

    non_link_tables = tuple(
        t for t in RETAINED_CAPACITY_TABLES if t != "capacity_inbox_link"
    )
    tracked_tables = (*non_link_tables, *COLLAB_TABLES, "inbox_item")
    before_rows = _table_rows_snapshot(previous_migration_engine, tracked_tables)
    assert len(before_rows["collab_work"]) == 2
    assert all(before_rows.values())
    with Session(previous_migration_engine) as db:
        pre_link = db.get_one(CapacityInboxLink, link_id)
        assert pre_link.inbox_item_id == inbox_id
        assert pre_link.workload_request_id == wl_id

    def assert_all_preserved(*, expect_revision: str) -> None:
        assert (
            _table_rows_snapshot(previous_migration_engine, tracked_tables)
            == before_rows
        )
        assert _table_rows_snapshot(
            previous_migration_engine, ("alembic_version",)
        ) == {"alembic_version": [f'{{"version_num": "{expect_revision}"}}']}
        with Session(previous_migration_engine) as db:
            kept_link = db.get_one(CapacityInboxLink, link_id)
            assert kept_link.inbox_item_id == inbox_id
            assert kept_link.workload_request_id == wl_id
        assert "fk_capacity_inbox_link_workload_request" in {
            fk["name"]
            for fk in inspect(previous_migration_engine).get_foreign_keys(
                "capacity_inbox_link"
            )
        }

    migrate(previous_migration_engine, "upgrade", REVISION)
    assert_all_preserved(expect_revision=REVISION)
    migrate(previous_migration_engine, "downgrade", PREVIOUS)
    assert_all_preserved(expect_revision=PREVIOUS)
    migrate(previous_migration_engine, "upgrade", REVISION)
    assert_all_preserved(expect_revision=REVISION)


@pytest.mark.migration
@pytest.mark.parametrize(
    ("target", "status_value"),
    [
        ("capacity_project", "project"),
        ("capacity_demand", "submitted"),
        ("capacity_demand", "withdrawn"),
        ("capacity_demand_dependency", "dep"),
        ("capacity_demand_event", "withdrawn"),
        ("capacity_demand_event", "committed"),
        ("capacity_demand_event", "proposal_failed"),
        ("capacity_proposal", "pending"),
        ("capacity_proposal", "committed"),
        ("capacity_proposal", "failed"),
        ("capacity_proposal", "withdrawn"),
        ("capacity_proposal_line", "line"),
        ("capacity_approval", "rejected"),
        ("capacity_assignment", "done"),
        ("capacity_assignment", "cancelled"),
        ("capacity_assignment_task", "task"),
        ("capacity_extension_request", "pending"),
        ("capacity_extension_request", "approved"),
        ("capacity_extension_request", "returned"),
        ("planning_case", "case"),
        ("planning_snapshot", "snapshot"),
        ("planning_option", "optimized"),
        ("capacity_inbox_link.extension_request_id", "linked"),
    ],
)
def test_ce3_upgrade_blocks_any_non_empty_retired_table_or_extension_link(
    previous_migration_engine: Engine, target: str, status_value: str
) -> None:
    with previous_migration_engine.begin() as conn:
        _seed_retired_target(conn, target, status_value)

    snapshot_tables = (*RETIRED_TABLES, "capacity_inbox_link", "alembic_version")
    schema_tables = (*RETIRED_TABLES, "capacity_inbox_link")
    before_rows = _table_rows_snapshot(previous_migration_engine, snapshot_tables)
    before_schema = _capture_pg_schema(previous_migration_engine, schema_tables)
    assert before_rows["alembic_version"] == [f'{{"version_num": "{PREVIOUS}"}}']

    with pytest.raises(RuntimeError) as exc_info:
        migrate(previous_migration_engine, "upgrade", "head")
    assert f"{target}=1" in str(exc_info.value)

    assert (
        _table_rows_snapshot(previous_migration_engine, snapshot_tables) == before_rows
    )
    assert _capture_pg_schema(previous_migration_engine, schema_tables) == before_schema


@pytest.mark.migration
def test_ce4_upgrade_acquires_access_exclusive_lock_before_checks_and_drops(
    previous_migration_engine: Engine,
) -> None:
    statements: list[str] = []

    def record_sql(*args: object) -> None:
        statements.append(str(args[2]))

    event.listen(previous_migration_engine, "before_cursor_execute", record_sql)
    try:
        migrate(previous_migration_engine, "upgrade", "head")
    finally:
        event.remove(previous_migration_engine, "before_cursor_execute", record_sql)

    lock_idx = next(
        idx
        for idx, sql in enumerate(statements)
        if "LOCK TABLE" in sql and "IN ACCESS EXCLUSIVE MODE" in sql
    )
    lock_sql = statements[lock_idx]
    for table in (*RETIRED_TABLES, "capacity_inbox_link"):
        assert table in lock_sql

    for idx, sql in enumerate(statements):
        if any(
            token in sql
            for token in (
                "SELECT count(*) FROM",
                "DROP TABLE",
                "ALTER TABLE capacity_inbox_link",
            )
        ):
            assert lock_idx < idx, f"Statement executed before LOCK TABLE: {sql}"


def test_ce6_init_db_and_load_demo_succeed_at_head(
    migration_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "FASTAPI_ENV", "development")
    monkeypatch.setattr(settings, "DEMO_USER_PASSWORD", "demo-password-2026")
    monkeypatch.setattr(settings, "FIRST_SUPERUSER", "admin@example.com")
    monkeypatch.setattr(settings, "FIRST_SUPERUSER_PASSWORD", "changethis")

    with Session(migration_engine) as session:
        init_db(session)
        session.commit()
    with Session(migration_engine) as session:
        result = load_demo(session, Path(settings.DEMO_DATA_DIR))
        assert result["counts"]["organization"]["added"] == 1
        assert db_employees(session) >= 1


def db_employees(session: Session) -> int:
    return len(session.exec(select(Employee)).all())
