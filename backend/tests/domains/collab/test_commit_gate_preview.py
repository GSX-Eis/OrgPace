"""Spec-First integration tests (P1-P3) for CommitGate preview and hold expiration."""

from __future__ import annotations

import json
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlmodel import Session, select

from app.authz.principal import Principal
from app.domains import scheduling_core as sc
from app.domains.audit.models import ActorKind, AuditEvent
from app.domains.capability import models as capm
from app.domains.capacity import models as cap
from app.domains.collab import commit_gate, graph_store
from app.domains.collab import models as cm
from app.domains.collab.patch_codec import PatchInvalid, encode_patch
from app.domains.evidence import models as em
from app.domains.org import models as om
from app.domains.profile.models import ProfileVersion
from app.models import User

W1, W1_END = date(2026, 12, 7), date(2026, 12, 13)
NOW, u = datetime(2026, 12, 7, 9, 0, tzinfo=UTC), uuid4


@pytest.fixture
def tx_db(db: Session) -> Generator[Session]:
    with db.begin_nested() as sp:
        yield db
        sp.rollback()


class _Env:
    def __init__(self, db: Session, name: str) -> None:
        self.db, self.oid = db, u()
        db.add(om.Organization(id=self.oid, slug=f"cg-{self.oid.hex[:6]}", name=name))
        db.flush()
        self.da = self.mk(om.Department, {"name": f"{name}-A"}).id
        self.db_ = self.mk(om.Department, {"name": f"{name}-B"}).id
        sv_d = {"version": 1, "status": capm.SchemaStatus.ACTIVE}
        self.sv = self.mk(capm.CapabilitySchemaVersion, sv_d)
        lvls = [{"key": k, "label": k, "description": k} for k in ("junior", "routine")]
        cd_d = {"schema_version_id": self.sv.id, "key": "backend", "name": "B"}
        self.cd = self.mk(
            capm.CapabilityDefinition, cd_d | {"level_rubric": {"levels": lvls}}
        )

    def mk[T](self, cls: type[T], d: dict[str, Any]) -> T:
        row = cast(Any, cls)(org_id=self.oid, **d)
        self.db.add(row)
        self.db.flush()
        return cast(T, row)

    def emp(
        self,
        nm: str,
        did: UUID,
        *,
        adm: bool = False,
        mgr: frozenset[UUID] = frozenset(),
    ) -> tuple[UUID, UUID, Principal]:
        uid, eid = u(), u()
        ml = f"{uid.hex[:8]}@t.local"
        self.db.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
        self.db.flush()
        self.mk(om.Employee, {"id": eid, "department_id": did, "display_name": nm})
        m = self.mk(om.OrgMembership, {"user_id": uid, "employee_id": eid})
        if adm:
            self.mk(om.RoleGrant, {"membership_id": m.id, "role": om.Role.ORG_ADMIN})
        p = Principal(
            actor_type=ActorKind.USER,
            org_id=self.oid,
            user_id=uid,
            employee_id=eid,
            is_org_admin=adm,
            managed_department_ids=mgr,
        )
        return uid, eid, p

    def week(self, eid: UUID, pct: int, uid: UUID) -> None:
        d = {
            "employee_id": eid,
            "week_start": W1,
            "other_percent": pct,
            "confirmed_by_user_id": uid,
        }
        self.mk(cap.CapacityWeek, d)

    def cap(self, eid: UUID, lvl: str, st: str, srcs: tuple[str, ...]) -> None:
        ev_ids: list[UUID] = []
        for s in srcs:
            ref = f"{eid.hex[:6]}-{s}"
            ev: dict[str, Any] = {
                "subject_employee_id": eid,
                "source": s,
                "source_ref": ref,
                "title": ref,
                "content": {"k": "v"},
                "content_hash": ref,
                "kind": em.EvidenceKind.SELF_REPORT,
                "provenance": {},
                "visibility": em.Visibility.RESTRICTED,
                "status": em.EvidenceStatus.ACTIVE,
                "occurred_at": NOW - timedelta(days=2),
            }
            ev_ids.append(self.mk(em.Evidence, ev).id)
        cl = {
            "id": str(u()),
            "capability_definition_id": str(self.cd.id),
            "level": lvl,
            "assessment_status": st,
            "evidence": [{"id": str(i)} for i in ev_ids],
        }
        pv: dict[str, Any] = {
            "subject_employee_id": eid,
            "revision": 1,
            "schema_version_id": self.sv.id,
            "snapshot": {"claims": [cl]},
            "published_at": NOW - timedelta(days=1),
            "published_by": {"actor_type": "user"},
        }
        self.mk(ProfileVersion, pv)

    def gw(
        self, uid: UUID, *, cap_req: bool = True
    ) -> tuple[cm.CollabGoal, cm.CollabWork]:
        gd = {
            "title": "G",
            "target_start": W1,
            "target_end": W1_END,
            "owner_user_id": uid,
        }
        g = self.mk(cm.CollabGoal, gd)
        reqs = (
            [{"key": "backend", "minimum_level": "routine", "required": True}]
            if cap_req
            else []
        )
        wd = {
            "goal_id": g.id,
            "title": "W",
            "window_start": W1,
            "window_end": W1_END,
            "required_capabilities": reqs,
        }
        return g, self.mk(cm.CollabWork, wd)


def _cm(eid: UUID, wid: UUID, pct: int, cid: str | None = None) -> sc.CommitmentEdge:
    return sc.CommitmentEdge(cid or str(u()), str(eid), str(wid), pct, W1, W1_END)


def test_p1_department_scoped_redaction_and_zero_db_write(tx_db: Session) -> None:
    E = _Env(tx_db, "P1")
    ua, ea, pa = E.emp("Visible Alice", E.da)
    ub, eb, _ = E.emp("Secret Bob", E.db_)
    uc, ec, _ = E.emp("Secret Carol", E.db_)
    _, _, p_adm = E.emp("Admin", E.da, adm=True)
    _, _, p_mgr = E.emp("MgrB", E.db_, mgr=frozenset({E.db_}))

    E.week(ea, 10, ua)
    E.week(eb, 50, ub)
    E.week(ec, 20, uc)
    E.cap(eb, "junior", "unverified", ("jira", "chat"))
    E.cap(ec, "routine", "confirmed", ("jira", "git"))
    E.cap(ea, "junior", "unverified", ())

    g, w = E.gw(ua)
    rel = sc.RelationEdge(
        str(u()), "person_collaboration", str(eb), str(ec), "mentor_review", str(w.id)
    )
    p_two = sc.GraphPatch(
        ops=(
            sc.UpsertCommitment(_cm(eb, w.id, 30)),
            sc.UpsertCommitment(_cm(ec, w.id, 20)),
            sc.AddRelation(rel),
        )
    )

    pv = commit_gate.preview_patch(pa, tx_db, g.id, p_two, now=NOW)
    assert not pv.feasibility.withheld and pv.feasibility.has_redacted_cross_department
    assert pv.feasibility.matched_count is None and pv.feasibility.visible_people == ()
    assert pv.verdict == "infeasible" and not pv.is_feasible

    over = [f for f in pv.hard_findings if f.code == "over_capacity"]
    assert (
        len(over) == 1
        and over[0].person_id is None
        and over[0].message == "over_capacity"
        and over[0].details == {}
    )

    mr = [f for f in pv.soft_risks if f.code == "unverified_capability_with_mentor"]
    assert (
        len(mr) == 1
        and mr[0].person_id is None
        and mr[0].message == "unverified_capability_with_mentor"
    )
    assert "mentor_person_id" not in mr[0].details
    assert all(
        a.subject_employee_id is None and a.eligible_user_ids == ()
        for a in pv.expected_approvals
    )

    dumped = json.dumps(pv.model_dump(mode="json"), ensure_ascii=False)
    for sec in ("Secret Bob", "Secret Carol", str(eb), str(ec), str(ub), str(uc)):
        assert sec not in dumped
    assert (
        tx_db.exec(select(cm.CollabPatch).where(cm.CollabPatch.org_id == E.oid)).all()
        == []
    )
    assert (
        tx_db.exec(
            select(cm.CollabCommitment).where(cm.CollabCommitment.org_id == E.oid)
        ).all()
        == []
    )
    assert tx_db.exec(select(AuditEvent).where(AuditEvent.org_id == E.oid)).all() == []

    wh = commit_gate.preview_patch(
        pa,
        tx_db,
        g.id,
        sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(eb, w.id, 30)),)),
        now=NOW,
    )
    assert wh.feasibility.withheld and wh.verdict == "withheld" and not wh.is_feasible
    assert wh.hard_findings == () and wh.soft_risks == ()

    rel_ac = sc.RelationEdge(
        str(u()), "person_collaboration", str(ea), str(ec), "mentor_review", str(w.id)
    )
    p_mix = sc.GraphPatch(
        ops=(
            sc.UpsertCommitment(_cm(ea, w.id, 20)),
            sc.UpsertCommitment(_cm(eb, w.id, 10)),
            sc.UpsertCommitment(_cm(ec, w.id, 20)),
            sc.AddRelation(rel_ac),
        )
    )
    mix = commit_gate.preview_patch(pa, tx_db, g.id, p_mix, now=NOW)
    ar = next(
        f for f in mix.soft_risks if f.code == "unverified_capability_with_mentor"
    )
    assert ar.person_id == ea and "mentor_person_id" not in ar.details

    for priv, gp in ((p_adm, False), (p_mgr, False), (pa, True)):
        full = commit_gate.preview_patch(
            priv, tx_db, g.id, p_two, is_authorized_global_planner=gp, now=NOW
        )
        assert {p.employee_id for p in full.feasibility.visible_people} == {eb, ec}
        full_over = next(f for f in full.hard_findings if f.code == "over_capacity")
        assert full_over.person_id == eb and full_over.details["total_load"] == 80
        fm = next(
            f for f in full.soft_risks if f.code == "unverified_capability_with_mentor"
        )
        assert fm.details["mentor_person_id"] == str(ec)


def test_p2_cross_tenant_and_validation_guards(tx_db: Session) -> None:
    EA, EB = _Env(tx_db, "OrgA"), _Env(tx_db, "OrgB")
    ua, ea, pa = EA.emp("AliceA", EA.da)
    _, _, pb_adm = EB.emp("AdminB", EB.db_, adm=True)
    EA.week(ea, 10, ua)
    ga, wa = EA.gw(ua, cap_req=False)

    valid = sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(ea, wa.id, 20)),))
    with pytest.raises(commit_gate.CollabNotFound) as e404:
        commit_gate.preview_patch(pb_adm, tx_db, ga.id, valid, now=NOW)
    assert e404.value.status_code == 404

    h_cid = f"{u()}::hold::{u()}::{W1.isoformat()}"
    with pytest.raises(PatchInvalid) as e422:
        commit_gate.preview_patch(
            pa,
            tx_db,
            ga.id,
            sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(ea, wa.id, 10, h_cid)),)),
            now=NOW,
        )
    assert e422.value.status_code == 422

    with pytest.raises(commit_gate.PatchValidationFailed) as e409:
        commit_gate.preview_patch(
            pa,
            tx_db,
            ga.id,
            sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(ea, u(), 10)),)),
            now=NOW,
        )
    assert isinstance(e409.value, commit_gate.PatchConflict)
    assert e409.value.status_code == 409 and e409.value.codes == ("patch_apply_failed",)


def test_p3_expire_patches_releases_holds_and_records_audit(tx_db: Session) -> None:
    EA, EB = _Env(tx_db, "ExpA"), _Env(tx_db, "ExpB")
    ua, ea, _ = EA.emp("Alice", EA.da)
    ub, eb, _ = EB.emp("Bob", EB.db_)
    EA.week(ea, 20, ua)
    EB.week(eb, 20, ub)
    ga, wa = EA.gw(ua, cap_req=False)
    gb, wb = EB.gw(ub, cap_req=False)

    def mk_p(
        env: _Env,
        g: cm.CollabGoal,
        w: cm.CollabWork,
        eid: UUID,
        uid: UUID,
        pct: int,
        st: cm.PatchStatus,
        exp: datetime,
    ) -> cm.CollabPatch:
        ops = encode_patch(
            sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(eid, w.id, pct)),))
        )
        d = {
            "goal_id": g.id,
            "kind": cm.PatchKind.PROPOSE,
            "status": st,
            "ops": ops,
            "proposed_by_user_id": uid,
            "hold_expires_at": exp,
        }
        return env.mk(cm.CollabPatch, d)

    P, F, C = cm.PatchStatus.PENDING, cm.PatchStatus.FAILED, cm.PatchStatus.COMMITTED
    p1 = mk_p(EA, ga, wa, ea, ua, 40, P, NOW - timedelta(minutes=1))
    p2 = mk_p(EA, ga, wa, ea, ua, 15, P, NOW)
    p3 = mk_p(EA, ga, wa, ea, ua, 10, P, NOW + timedelta(hours=1))
    p4 = mk_p(EA, ga, wa, ea, ua, 10, C, NOW - timedelta(hours=1))
    p5 = mk_p(EB, gb, wb, eb, ub, 25, P, NOW - timedelta(minutes=5))

    t_before = NOW - timedelta(minutes=2)
    g0 = graph_store.load_world_graph(
        tx_db,
        EA.oid,
        window_start=W1,
        window_end=W1,
        include_pending_holds=True,
        now=t_before,
    )
    assert sum(c.allocation_percent for c in g0.all_commitments(str(ea))) == 65

    assert commit_gate.expire_patches(tx_db, org_id=EA.oid, now=NOW) == 2
    for p in (p1, p2, p3, p4, p5):
        tx_db.refresh(p)
    assert (
        p1.status == F
        and p1.fail_reason == "expired"
        and p2.status == F
        and p2.fail_reason == "expired"
    )
    assert (
        p3.status == P and p3.fail_reason is None and p4.status == C and p5.status == P
    )

    aud = tx_db.exec(
        select(AuditEvent).where(
            AuditEvent.org_id == EA.oid, AuditEvent.action == "collab.patch_failed"
        )
    ).all()
    assert {a.target_id for a in aud} == {str(p1.id), str(p2.id)}
    assert all(
        a.target_type == "collab_patch"
        and a.actor_type == ActorKind.SYSTEM_WORKER
        and a.details["fail_reason"] == "expired"
        for a in aud
    )

    g1 = graph_store.load_world_graph(
        tx_db,
        EA.oid,
        window_start=W1,
        window_end=W1,
        include_pending_holds=True,
        now=t_before,
    )
    assert sum(c.allocation_percent for c in g1.all_commitments(str(ea))) == 10

    assert commit_gate.expire_patches(tx_db, now=NOW) == 1
    tx_db.refresh(p5)
    assert (
        p5.status == F
        and p5.fail_reason == "expired"
        and commit_gate.expire_patches(tx_db, now=NOW) == 0
    )
