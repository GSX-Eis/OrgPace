from __future__ import annotations

import ast
from datetime import date
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, select

from app.domains.capacity.models import ApprovalMode as AM
from app.domains.capacity.models import CapacitySetting
from app.domains.capacity.models import VisibilityMode as VM
from app.domains.collab import models as cm
from app.domains.org.models import Department, Employee, Organization, OrgMembership
from app.domains.work.models import Task
from app.models import User
from tests.utils.migrations import insert_historical_rows, migrate

PREV, D1, D2 = "e59a1b2c3d4f", date(2026, 12, 1), date(2026, 12, 10)
TABLES = tuple(
    (
        "collab_goal collab_work collab_relation "
        "collab_patch collab_commitment collab_patch_approval"
    ).split()
)
_RK = dict(
    p.split(":")
    for p in (
        "sw:source_work_id tw:target_work_id dk:dependency_kind "
        "wk:work_id se:source_employee_id te:target_employee_id ck:collaboration_kind"
    ).split()
)
_SeedT = tuple[UUID, UUID, UUID, UUID, UUID, UUID, UUID, UUID]


def _org_user(db: Session) -> tuple[UUID, UUID]:
    org, user = (
        Organization(name=f"O-{uuid4()}", slug=f"o-{uuid4()}"),
        User(username=f"{uuid4()}@x.com", hashed_password="x"),
    )
    insert_historical_rows(db, org, user)
    db.add(OrgMembership(org_id=org.id, user_id=user.id))
    db.flush()
    return org.id, user.id


def _work(oid: UUID, gid: UUID, t: str = "设", **kw: object) -> cm.CollabWork:
    return cm.CollabWork(
        org_id=oid, goal_id=gid, title=t, window_start=D1, window_end=D2, **kw
    )  # type: ignore[arg-type]


def _seed(db: Session) -> _SeedT:
    oid, uid = _org_user(db)
    e1, e2 = (
        Employee(org_id=oid, display_name="张"),
        Employee(org_id=oid, display_name="李"),
    )
    goal = cm.CollabGoal(
        org_id=oid, title="标", target_start=D1, target_end=D2, owner_user_id=uid
    )
    db.add_all([Department(org_id=oid, name="研"), e1, e2, goal])
    db.flush()
    w1, w2 = _work(oid, goal.id, "设"), _work(oid, goal.id, "联")
    patch = cm.CollabPatch(
        org_id=oid, goal_id=goal.id, kind=cm.PatchKind.PROPOSE, proposed_by_user_id=uid
    )
    db.add_all([w1, w2, patch])
    db.flush()
    return oid, uid, e1.id, e2.id, goal.id, w1.id, w2.id, patch.id


def _rel(s: _SeedT, kind: str | cm.RelationKind, **kw: object) -> cm.CollabRelation:
    mapped = {_RK.get(k, k): v for k, v in kw.items()}
    return cm.CollabRelation(org_id=s[0], goal_id=s[4], relation_kind=kind, **mapped)  # type: ignore[arg-type]


def _cmt(s: _SeedT, **kw: object) -> cm.CollabCommitment:
    return cm.CollabCommitment(
        org_id=s[0],
        goal_id=s[4],
        work_id=s[5],
        employee_id=kw.pop("eid", s[2]),
        allocation_percent=50,
        start_date=D1,
        end_date=D2,
        **kw,
    )  # type: ignore[arg-type]


def _appr(
    s: _SeedT, role: cm.ApprovalRole, subj: UUID | None = None, pid: UUID | None = None
) -> cm.CollabPatchApproval:
    return cm.CollabPatchApproval(
        org_id=s[0],
        patch_id=pid or s[7],
        approver_user_id=s[1],
        subject_employee_id=subj,
        approval_role=role,
        decision=cm.ApprovalDecision.APPROVED,
    )


def _reject(db: Session, *rows: SQLModel) -> None:
    for row in rows:
        with pytest.raises(IntegrityError), db.begin_nested():
            db.add(row)
            db.flush()


def _cols(eng: sa.Engine, tbl: str) -> set[str]:
    return {c["name"] for c in sa.inspect(eng).get_columns(tbl)}


@pytest.mark.parametrize("with_legacy", [False, True])
def test_m1_m2_roundtrip_defaults_and_single_head(
    migration_engine: sa.Engine, with_legacy: bool
) -> None:
    migrate(migration_engine, "downgrade", PREV)
    oid: UUID | None = None
    if with_legacy:
        with Session(migration_engine) as db:
            oid, uid = _org_user(db)
            cs = CapacitySetting(org_id=oid, enabled=True, updated_by_user_id=uid)
            insert_historical_rows(db, cs)
            db.commit()
    mode_cols = {"visibility_mode", "approval_mode"}
    for i in range(2):
        migrate(migration_engine, "upgrade", "head")
        assert set(TABLES) <= set(sa.inspect(migration_engine).get_table_names())
        assert mode_cols <= _cols(migration_engine, "capacity_setting")
        if with_legacy and i == 0:
            with Session(migration_engine) as db:
                r = db.exec(
                    select(CapacitySetting).where(CapacitySetting.org_id == oid)
                ).one()
                assert (r.visibility_mode, r.approval_mode) == (
                    VM.DEPARTMENT_SCOPED,
                    AM.MANAGER_ROUTED,
                )
                for col in mode_cols:
                    q = f"UPDATE capacity_setting SET {col} = 'x' WHERE org_id = :o"
                    with pytest.raises(IntegrityError), db.begin_nested():
                        db.execute(sa.text(q), {"o": oid})
        migrate(migration_engine, "downgrade", PREV)
        assert not (set(TABLES) & set(sa.inspect(migration_engine).get_table_names()))
        assert not (mode_cols & _cols(migration_engine, "capacity_setting"))
    migrate(migration_engine, "upgrade", "head")


@pytest.mark.parametrize(
    "blocker", [*TABLES, "visibility_open", "approval_direct_consent"]
)
def test_m3_downgrade_protects_collab_data_and_non_default_settings(
    migration_engine: sa.Engine, blocker: str
) -> None:
    is_set = blocker in {"visibility_open", "approval_direct_consent"}
    vis = VM.OPEN if "open" in blocker else VM.DEPARTMENT_SCOPED
    app = AM.DIRECT_CONSENT if "direct" in blocker else AM.MANAGER_ROUTED
    with Session(migration_engine) as db:
        if is_set:
            oid, uid = _org_user(db)
            db.add(
                CapacitySetting(
                    org_id=oid,
                    enabled=True,
                    updated_by_user_id=uid,
                    visibility_mode=vis,
                    approval_mode=app,
                )
            )
        else:
            s = _seed(db)
            wd, fts = cm.RelationKind.WORK_DEPENDENCY, cm.DependencyKind.FINISH_TO_START
            if blocker == "collab_relation":
                db.add(_rel(s, wd, sw=s[5], tw=s[6], dk=fts))
            elif blocker == "collab_commitment":
                db.add(_cmt(s, status=cm.CommitmentStatus.ACTIVE, source_patch_id=s[7]))
            elif blocker == "collab_patch_approval":
                db.add(_appr(s, cm.ApprovalRole.SELF_CONSENT, s[3]))
        db.commit()
    with pytest.raises(RuntimeError, match="无法降级"):
        migrate(migration_engine, "downgrade", PREV)
    with Session(migration_engine) as db:
        if is_set:
            sv = db.exec(
                select(CapacitySetting).where(CapacitySetting.org_id == oid)
            ).one()
            assert (sv.visibility_mode, sv.approval_mode) == (vis, app)
        else:
            cls = getattr(cm, "".join(w.title() for w in blocker.split("_")))
            assert db.exec(select(cls)).first() is not None


def test_m4_m5_m6_fk_checks_uniqueness_and_de_dept(migration_engine: sa.Engine) -> None:
    with Session(migration_engine) as db:
        a, b = _seed(db), _seed(db)
        task_a = Task(org_id=a[0], source="jira", external_key="KEY-1", title="T")
        db.add(task_a)
        db.commit()
        assert db.get_one(cm.CollabGoal, a[4]).context_department_id is None
        wd, pc = cm.RelationKind.WORK_DEPENDENCY, cm.RelationKind.PERSON_COLLABORATION
        fts, cc = cm.DependencyKind.FINISH_TO_START, cm.CollaborationKind.CO_CREATE
        go, sc = cm.ApprovalRole.GOAL_OWNER, cm.ApprovalRole.SELF_CONSENT
        e1, e2, w1, w2, sid = a[2], a[3], a[5], a[6], UUID(str(uuid4()))
        _reject(
            db,
            _work(b[0], a[4], "跨"),
            _cmt(b, eid=e1),
            _cmt(b, linked_task_id=task_a.id),
            _appr(b, go, pid=a[7]),
            _rel(b, wd, sw=w1, tw=b[5], dk=fts),
            _rel(a, "resource_conflict", sw=w1, tw=w2, dk=fts),
            _rel(a, wd, sw=w1, tw=w1, dk=fts),
            _rel(a, wd, sw=w1, tw=w2, dk=fts, se=e1),
            _rel(a, pc, wk=w1, se=e1, te=e1, ck=cc),
            _rel(a, pc, wk=w1, se=e1, te=e2, ck=cc, sw=w1),
            _work(a[0], a[4], "自", id=sid, parent_work_id=sid),
        )
        db.add_all(
            [
                _rel(a, wd, sw=w1, tw=w2, dk=fts),
                _rel(a, pc, wk=w1, se=e1, te=e2, ck=cc),
                _appr(a, go),
                _appr(a, sc, e1),
            ]
        )
        db.commit()
        _reject(db, _appr(a, go), _appr(a, sc, e1))
        for t in TABLES:
            tm = SQLModel.metadata.tables[t]
            assert "target_department_id" not in (
                _cols(migration_engine, t) | set(tm.c.keys())
            )
            assert all(
                fk.parent.nullable
                for fk in tm.foreign_keys
                if fk.column.table.name == "department" and fk.column.name == "id"
            )


def _fk_violations(md: sa.MetaData) -> list[str]:
    return [
        t.name
        for t in md.tables.values()
        if not t.name.startswith("collab_")
        for fk in t.foreign_keys
        if fk.column.table.name.startswith("collab_")
    ]


@pytest.mark.unit
def test_m7_collab_architecture_single_head_and_l0_isolation() -> None:
    bdir = Path(__file__).resolve().parents[3]
    cfg = Config(str(bdir / "alembic.ini"))
    cfg.set_main_option("script_location", str(bdir / "app/alembic"))
    assert ScriptDirectory.from_config(cfg).get_heads() == ["e60a1b2c3d4f"]
    tree = ast.parse((bdir / "app/domains/collab/models.py").read_text())
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            assert not any(a.name.startswith("app.domains.capacity") for a in n.names)
        elif isinstance(n, ast.ImportFrom) and n.module:
            assert not n.module.startswith("app.domains.capacity")
    assert _fk_violations(SQLModel.metadata) == []
    probe = sa.MetaData()
    sa.Table("collab_goal", probe, sa.Column("id", sa.Integer, primary_key=True))
    sa.Table(
        "profile_probe",
        probe,
        sa.Column("goal_id", sa.Integer, sa.ForeignKey("collab_goal.id")),
    )
    assert _fk_violations(probe) == ["profile_probe"]
