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

from app.authz.principal import Principal
from app.domains.audit.models import ActorKind
from app.domains.capacity import models as cap
from app.domains.collab import models as cm
from app.domains.org import models as om
from app.domains.org.departments import delete_department
from app.domains.org.schemas import DepartmentArgs
from app.domains.work.models import Task
from app.models import User
from tests.utils.migrations import insert_historical_rows, migrate

PREV, CURR = "e59a1b2c3d4f", "e60a1b2c3d4f"
D1, D2 = date(2026, 12, 1), date(2026, 12, 10)
TABLES = tuple(
    (
        "collab_goal collab_work collab_relation "
        "collab_patch collab_commitment collab_patch_approval"
    ).split()
)
_RK = dict(
    p.split(":")
    for p in (
        "sw:source_work_id tw:target_work_id dk:dependency_kind wk:work_id "
        "se:source_employee_id te:target_employee_id ck:collaboration_kind"
    ).split()
)
_SeedT = tuple[UUID, UUID, UUID, UUID, UUID, UUID, UUID, UUID, UUID | None]


def _org_user(db: Session) -> tuple[UUID, UUID]:
    o = om.Organization(name=f"O-{uuid4()}", slug=f"o-{uuid4()}")
    u = User(username=f"{uuid4()}@x.com", hashed_password="x")
    insert_historical_rows(db, o, u)
    m = om.OrgMembership(org_id=o.id, user_id=u.id)
    db.add(m)
    db.flush()
    db.add(om.RoleGrant(org_id=o.id, membership_id=m.id, role=om.Role.ORG_ADMIN))
    db.flush()
    return o.id, u.id


def _work(oid: UUID, gid: UUID, t: str = "设", **kw: object) -> cm.CollabWork:
    return cm.CollabWork(
        org_id=oid, goal_id=gid, title=t, window_start=D1, window_end=D2, **kw
    )  # type: ignore[arg-type]


def _seed(db: Session, *, with_dept: bool = False) -> _SeedT:
    oid, uid = _org_user(db)
    d = om.Department(org_id=oid, name="临") if with_dept else None
    if d:
        db.add(d)
        db.flush()
    e1, e2 = (
        om.Employee(org_id=oid, display_name="张"),
        om.Employee(org_id=oid, display_name="李"),
    )
    g = cm.CollabGoal(
        org_id=oid,
        title="标",
        target_start=D1,
        target_end=D2,
        owner_user_id=uid,
        context_department_id=d.id if d else None,
    )
    db.add_all([e1, e2, g])
    db.flush()
    w1, w2 = _work(oid, g.id, "设"), _work(oid, g.id, "联")
    p = cm.CollabPatch(
        org_id=oid, goal_id=g.id, kind=cm.PatchKind.PROPOSE, proposed_by_user_id=uid
    )
    db.add_all([w1, w2, p])
    db.flush()
    return oid, uid, e1.id, e2.id, g.id, w1.id, w2.id, p.id, (d.id if d else None)


def _rel(s: _SeedT, k: str | cm.RelationKind, **kw: object) -> cm.CollabRelation:
    m = {_RK.get(x, x): v for x, v in kw.items()}
    return cm.CollabRelation(org_id=s[0], goal_id=s[4], relation_kind=k, **m)  # type: ignore[arg-type]


def _cmt(s: _SeedT, **kw: object) -> cm.CollabCommitment:
    eid = kw.pop("eid", s[2])
    return cm.CollabCommitment(
        org_id=s[0],
        goal_id=s[4],
        work_id=s[5],
        employee_id=eid,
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


@pytest.mark.parametrize("with_legacy", [False, True])
def test_m1_m2_roundtrip_defaults_and_single_head(
    migration_engine: sa.Engine, with_legacy: bool
) -> None:
    migrate(migration_engine, "downgrade", PREV)
    cs_id: UUID | None = None
    if with_legacy:
        with Session(migration_engine) as db:
            oid, uid = _org_user(db)
            r = cap.CapacitySetting(org_id=oid, enabled=True, updated_by_user_id=uid)
            insert_historical_rows(db, r)
            db.commit()
            cs_id = r.id
    mc = {"visibility_mode", "approval_mode"}
    for i in range(2):
        migrate(migration_engine, "upgrade", "head")
        insp = sa.inspect(migration_engine)
        assert set(TABLES) <= set(insp.get_table_names())
        assert mc <= {c["name"] for c in insp.get_columns("capacity_setting")}
        if cs_id and i == 0:
            with Session(migration_engine) as db:
                r = db.get_one(cap.CapacitySetting, cs_id)
                assert r.visibility_mode == cap.VisibilityMode.DEPARTMENT_SCOPED
                assert r.approval_mode == cap.ApprovalMode.MANAGER_ROUTED
                for c in mc:
                    q = sa.text(f"UPDATE capacity_setting SET {c} = 'x' WHERE id = :id")
                    with pytest.raises(IntegrityError), db.begin_nested():
                        db.execute(q, {"id": cs_id})
        migrate(migration_engine, "downgrade", PREV)
        insp = sa.inspect(migration_engine)
        assert not (set(TABLES) & set(insp.get_table_names()))
        assert not (mc & {c["name"] for c in insp.get_columns("capacity_setting")})
    migrate(migration_engine, "upgrade", "head")


@pytest.mark.parametrize(
    "blocker", [*TABLES, "visibility_open", "approval_direct_consent"]
)
def test_m3_downgrade_protects_collab_data_and_non_default_settings(
    migration_engine: sa.Engine, blocker: str
) -> None:
    vis = (
        cap.VisibilityMode.OPEN
        if "open" in blocker
        else cap.VisibilityMode.DEPARTMENT_SCOPED
    )
    app = (
        cap.ApprovalMode.DIRECT_CONSENT
        if "direct" in blocker
        else cap.ApprovalMode.MANAGER_ROUTED
    )
    cs_id: UUID | None = None
    with Session(migration_engine) as db:
        if blocker in {"visibility_open", "approval_direct_consent"}:
            oid, uid = _org_user(db)
            db.add(
                cs := cap.CapacitySetting(
                    org_id=oid,
                    enabled=True,
                    updated_by_user_id=uid,
                    visibility_mode=vis,
                    approval_mode=app,
                )
            )
            db.flush()
            cs_id = cs.id
        else:
            s = _seed(db)
            if blocker == "collab_relation":
                db.add(
                    _rel(s, "work_dependency", sw=s[5], tw=s[6], dk="finish_to_start")
                )
            elif blocker == "collab_commitment":
                db.add(_cmt(s, status=cm.CommitmentStatus.ACTIVE, source_patch_id=s[7]))
            elif blocker == "collab_patch_approval":
                db.add(_appr(s, cm.ApprovalRole.SELF_CONSENT, s[3]))
        db.commit()
    with pytest.raises(RuntimeError, match="无法降级"):
        migrate(migration_engine, "downgrade", PREV)
    with Session(migration_engine) as db:
        if cs_id:
            sv = db.get_one(cap.CapacitySetting, cs_id)
            assert (sv.visibility_mode, sv.approval_mode) == (vis, app)
        else:
            cls = getattr(cm, "".join(w.title() for w in blocker.split("_")))
            assert db.exec(select(cls)).first() is not None


def test_m4_m5_m6_fk_checks_uniqueness_and_de_dept(migration_engine: sa.Engine) -> None:
    with Session(migration_engine) as db:
        a, b = _seed(db), _seed(db, with_dept=True)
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
            _rel(a, wd, sw=w1, tw=w2),
            _rel(a, pc, wk=w1, se=e1, te=e2),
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
        assert b[8] is not None
        p = Principal(ActorKind.USER, b[0], b[1], None, True, frozenset())
        delete_department(db, p, DepartmentArgs(department_id=b[8]))
        db.expire_all()
        kept = db.get_one(cm.CollabGoal, b[4])
        assert (kept.org_id, kept.context_department_id) == (b[0], None)
        assert db.get(om.Department, b[8]) is None
        insp = sa.inspect(migration_engine)
        for t in TABLES:
            tm = SQLModel.metadata.tables[t]
            assert _no_target_dept(tm, {c["name"] for c in insp.get_columns(t)})
            assert all(
                fk.parent.nullable
                for fk in tm.foreign_keys
                if fk.column.table.name == "department" and fk.column.name == "id"
            )


def _no_target_dept(tm: sa.FromClause, db_cols: set[str]) -> bool:
    return "target_department_id" not in (db_cols | set(tm.c.keys()))


@pytest.mark.unit
def test_m7_collab_architecture_single_head_and_l0_isolation() -> None:
    def fk_v(md: sa.MetaData) -> list[str]:
        return [
            t.name
            for t in md.tables.values()
            if not t.name.startswith("collab_")
            for fk in t.foreign_keys
            if fk.column.table.name.startswith("collab_")
            and (t.name, fk.column.table.name) != ("bot_session", "collab_goal")
        ]

    bdir = Path(__file__).resolve().parents[3]
    cfg = Config(str(bdir / "alembic.ini"))
    cfg.set_main_option("script_location", str(bdir / "app/alembic"))
    sd = ScriptDirectory.from_config(cfg)
    heads = sd.get_heads()
    revs = {r.revision for r in sd.walk_revisions("base", heads[0])}
    rev = sd.get_revision(CURR)
    rev_b1 = sd.get_revision("e61a1b2c3d4f")
    assert len(heads) == 1 and {"e61a1b2c3d4f", CURR, PREV} <= revs
    assert rev is not None and rev.down_revision == PREV
    assert rev_b1 is not None and rev_b1.down_revision == CURR
    for n in ast.walk(ast.parse((bdir / "app/domains/collab/models.py").read_text())):
        if isinstance(n, ast.Import):
            assert not any(a.name.startswith("app.domains.capacity") for a in n.names)
        elif isinstance(n, ast.ImportFrom) and n.module:
            assert not n.module.startswith("app.domains.capacity")
    assert fk_v(SQLModel.metadata) == []
    p, tbl, col = sa.MetaData(), sa.Table, sa.Column
    tbl("collab_goal", p, col("id", sa.Integer, primary_key=True))
    bad = tbl("bad", p, col("target_department_id", sa.Integer))
    assert not _no_target_dept(bad, {"id"})
    tbl("profile_probe", p, col("goal_id", sa.Integer, sa.ForeignKey("collab_goal.id")))
    assert fk_v(p) == ["profile_probe"]


def _b1_cp(s: _SeedT, g: UUID | None, ng: object, **kw: object) -> cm.CollabPatch:
    PK = cm.PatchKind.PROPOSE
    return cm.CollabPatch(  # type: ignore[arg-type]
        org_id=s[0],
        goal_id=g,
        new_goal_payload=ng,
        kind=PK,
        proposed_by_user_id=s[1],
        **kw,
    )


def test_b1_1_new_goal_and_group_migration_roundtrip_and_constraints(
    migration_engine: sa.Engine,
) -> None:
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    def _inc(o: object, n: str | None, t: str, _r: bool, _c: object) -> bool:
        tn = n if t == "table" else getattr(getattr(o, "table", None), "name", None)
        return not (isinstance(tn, str) and tn.startswith("procrastinate_"))

    with Session(migration_engine) as db:
        s = _seed(db)
        db.commit()
    migrate(migration_engine, "downgrade", CURR)
    new_c = {"new_goal_payload", "patch_group_id"}
    assert not (
        new_c
        & {c["name"] for c in sa.inspect(migration_engine).get_columns("collab_patch")}
    )
    migrate(migration_engine, "upgrade", "head")
    insp = sa.inspect(migration_engine)
    cols = {c["name"]: c for c in insp.get_columns("collab_patch")}
    assert cols["goal_id"]["nullable"]
    assert new_c <= set(cols)
    ixs = [(ix["name"], ix["column_names"]) for ix in insp.get_indexes("collab_patch")]
    assert ("ix_collab_patch_org_group", ["org_id", "patch_group_id"]) in ixs
    with migration_engine.connect() as conn:
        op_d = {"include_object": _inc, "compare_type": True}
        assert (
            compare_metadata(
                MigrationContext.configure(conn, opts=op_d), SQLModel.metadata
            )
            == []
        )
    with Session(migration_engine) as db:
        other, st = _seed(db), cm.PatchStatus.COMMITTED
        _reject(
            db,
            _b1_cp(s, None, None),
            _b1_cp(s, None, {"title": "X"}, status=st),
            _b1_cp(s, other[4], None),
        )
        ng_p = _b1_cp(s, None, {"title": "Draft"})
        db.add(ng_p)
        db.commit()
        assert ng_p.goal_id is None


@pytest.mark.parametrize("kind", ["patch_group_id", "new_goal_payload", "goal_id_null"])
def test_b1_1_downgrade_e60_protects_new_fields(
    migration_engine: sa.Engine, kind: str
) -> None:
    with Session(migration_engine) as db:
        s = _seed(db)
        ng_v = {"title": "D"} if kind != "patch_group_id" else None
        pg_v = uuid4() if kind == "patch_group_id" else None
        gv = None if kind == "goal_id_null" else s[4]
        row = _b1_cp(s, gv, ng_v, patch_group_id=pg_v)
        db.add(row)
        db.commit()
        pid = row.id
    with pytest.raises(RuntimeError, match="无法降级"):
        migrate(migration_engine, "downgrade", CURR)
    with Session(migration_engine) as db:
        assert db.get(cm.CollabPatch, pid) is not None


def test_e64_planning_and_dispatch_migration_roundtrip_and_fks(
    migration_engine: sa.Engine,
) -> None:
    """C1/C2: single head e64a1b2c3d4f roundtrip, zero drift, defaults, and org FKs."""

    def _inc(o: object, n: str | None, t: str, _r: bool, _c: object) -> bool:
        tn = n if t == "table" else getattr(getattr(o, "table", None), "name", None)
        return not (isinstance(tn, str) and tn.startswith("procrastinate_"))

    bdir = Path(__file__).resolve().parents[3]
    cfg = Config(str(bdir / "alembic.ini"))
    cfg.set_main_option("script_location", str(bdir / "app/alembic"))
    sd = ScriptDirectory.from_config(cfg)
    assert len(sd.get_heads()) == 1
    assert "e64a1b2c3d4f" in {
        r.revision for r in sd.walk_revisions("base", sd.get_heads()[0])
    }
    rev = sd.get_revision("e64a1b2c3d4f")
    assert rev is not None and rev.down_revision == "e63a1b2c3d4f"

    migrate(migration_engine, "downgrade", "e63a1b2c3d4f")
    with Session(migration_engine) as db:
        oid, uid = _org_user(db)
        lgid = uuid4()
        sql = (
            "INSERT INTO collab_goal (id, created_at, org_id, title, description, "
            "target_start, target_end, priority, status, owner_user_id, origin, revision) "
            "VALUES (:id, now(), :oid, 'Legacy', '', :d1, :d2, 0, 'draft', :uid, 'web', 1)"
        )
        db.execute(
            sa.text(sql), {"id": lgid, "oid": oid, "d1": D1, "d2": D2, "uid": uid}
        )
        db.commit()

    ntbls = {"collab_plan_goal", "collab_plan_doc", "collab_dispatch_suggestion"}
    ncols = {"plan_goal_id", "auto_execute_enabled"}
    for _ in range(2):
        migrate(migration_engine, "upgrade", "e64a1b2c3d4f")
        insp = sa.inspect(migration_engine)
        assert ntbls <= set(insp.get_table_names())
        assert ncols <= {c["name"] for c in insp.get_columns("collab_goal")}
        migrate(migration_engine, "downgrade", "e63a1b2c3d4f")
        idn = sa.inspect(migration_engine)
        assert not (ntbls & set(idn.get_table_names()))
        assert not (ncols & {c["name"] for c in idn.get_columns("collab_goal")})
        with Session(migration_engine) as db:
            q = sa.text("SELECT id FROM collab_goal WHERE id = :id")
            assert db.execute(q, {"id": lgid}).one_or_none() is not None

    migrate(migration_engine, "upgrade", "head")
    with Session(migration_engine) as db:
        a, b = _seed(db), _seed(db)
        PG, PD, DS = cm.CollabPlanGoal, cm.CollabPlanDoc, cm.CollabDispatchSuggestion
        OK, KR = cm.PlanGoalKind.OBJECTIVE, cm.PlanGoalKind.KEY_RESULT
        WD = cm.DispatchSuggestionKind.WAKE_DOWNSTREAM
        pga = PG(org_id=a[0], kind=OK, quarter="2026 Q4", title="A", owner_user_id=a[1])
        pgb = PG(org_id=b[0], kind=OK, quarter="2026 Q4", title="B", owner_user_id=b[1])
        db.add_all([pga, pgb])
        db.flush()
        sid, gd = uuid4(), {"target_start": D1, "target_end": D2, "owner_user_id": a[1]}
        pk = {"org_id": a[0], "owner_user_id": a[1]}
        dk = {"org_id": a[0], "author_user_id": a[1]}

        def ds(
            pid: UUID, fp: str = "f", wid: UUID | None = None
        ) -> cm.CollabDispatchSuggestion:
            v: dict[str, object] = {"org_id": a[0], "project_id": pid, "work_id": wid}
            return DS(**v, suggestion_kind=WD, fingerprint=fp, action_summary="S")  # type: ignore[arg-type]

        _reject(
            db,
            PG(id=sid, kind=OK, parent_id=sid, title="S", **pk),
            PG(kind=KR, parent_id=pgb.id, title="X", **pk),
            PD(plan_goal_id=pgb.id, title="D1", **dk),
            PD(plan_goal_id=pga.id, title="D2", source_project_id=b[4], **dk),
            cm.CollabGoal(org_id=a[0], title="G", plan_goal_id=pgb.id, **gd),
            ds(b[4]),
            ds(a[4], wid=b[5]),
        )
        dw = cm.CollabWork(
            org_id=a[0], goal_id=a[4], title="Tmp", window_start=D1, window_end=D2
        )
        gl = cm.CollabGoal(org_id=a[0], title="L", plan_goal_id=pga.id, **gd)
        db.add_all([ds(a[4], "f1", a[5]), dw, gl])
        db.flush()
        dl = PD(plan_goal_id=pga.id, title="Dec", source_project_id=gl.id, **dk)
        sw = ds(a[4], "f-del-work", dw.id)
        db.add_all([dl, sw])
        db.commit()
        _reject(db, ds(a[4], "f1"))
        db.delete(gl)
        db.delete(dw)
        db.commit()
        db.expire_all()
        assert db.get_one(PD, dl.id).source_project_id is None
        kept_sw = db.get_one(DS, sw.id)
        assert kept_sw.work_id is None and kept_sw.project_id == a[4]


def test_e65_plan_stages_and_draft_spec_migration_roundtrip(
    migration_engine: sa.Engine,
) -> None:
    """C2/C7: head e65a1b2c3d4f roundtrip, zero drift, plan tables kept, cross-tenant FK."""
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    from app.domains.bot.models import BotSession

    bdir = Path(__file__).resolve().parents[3]
    cfg = Config(str(bdir / "alembic.ini"))
    cfg.set_main_option("script_location", str(bdir / "app/alembic"))
    sd = ScriptDirectory.from_config(cfg)
    assert sd.get_heads() == ["e65a1b2c3d4f"]
    assert (r := sd.get_revision("e65a1b2c3d4f")) and r.down_revision == "e64a1b2c3d4f"
    with Session(migration_engine) as db:
        s = _seed(db)
        db.add(_cmt(s))
        pg = cm.CollabPlanGoal(
            org_id=s[0], kind=cm.PlanGoalKind.OBJECTIVE, title="PG", owner_user_id=s[1]
        )
        db.add(pg)
        db.flush()
        db.add(
            cm.CollabPlanDoc(
                org_id=s[0], plan_goal_id=pg.id, title="PD", author_user_id=s[1]
            )
        )
        db.commit()
    cols = {"is_stage", "stage_goal", "sort_order", "draft_spec"}
    migrate(migration_engine, "downgrade", "e64a1b2c3d4f")
    idn = sa.inspect(migration_engine)
    assert not (cols & {c["name"] for c in idn.get_columns("collab_work")})
    assert "draft_source_scope" not in {
        c["name"] for c in idn.get_columns("collab_goal")
    }
    migrate(migration_engine, "upgrade", "head")
    insp = sa.inspect(migration_engine)
    assert cols <= {c["name"] for c in insp.get_columns("collab_work")}
    assert {"rejection_mode", "draft_source_scope"} <= {
        c["name"] for c in insp.get_columns("collab_goal")
    }
    assert any(
        x["name"] == "ix_bot_session_org_emp_goal"
        for x in insp.get_indexes("bot_session")
    )

    def _inc(o: object, n: str | None, t: str, _r: bool, _c: object) -> bool:
        tn = n if t == "table" else getattr(getattr(o, "table", None), "name", "")
        return not str(tn).startswith("procrastinate_")

    with migration_engine.connect() as conn:
        assert (
            compare_metadata(
                MigrationContext.configure(
                    conn, opts={"include_object": _inc, "compare_type": True}
                ),
                SQLModel.metadata,
            )
            == []
        )
    with Session(migration_engine) as db:
        assert db.get_one(cm.CollabGoal, s[4]).status == cm.GoalStatus.ACTIVE
        assert db.exec(
            select(cm.CollabPlanGoal).where(cm.CollabPlanGoal.title == "PG")
        ).one()
        assert db.exec(
            select(cm.CollabPlanDoc).where(cm.CollabPlanDoc.title == "PD")
        ).one()
        a, b = _seed(db), _seed(db)
        bad = cm.CollabGoal(
            org_id=a[0],
            title="B",
            target_start=D1,
            target_end=D2,
            owner_user_id=a[1],
            rejection_mode="bad",
        )
        _reject(db, bad, BotSession(org_id=a[0], employee_id=a[2], goal_id=b[4]))
        bs = BotSession(org_id=a[0], employee_id=a[2], goal_id=a[4])
        db.add(bs)
        db.commit()
        assert db.get_one(BotSession, bs.id).goal_id == a[4]
