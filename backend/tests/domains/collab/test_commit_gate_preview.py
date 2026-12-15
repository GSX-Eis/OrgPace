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
    def __init__(self, db: Session, nm: str) -> None:
        self.db, self.oid = db, u()
        db.add(om.Organization(id=self.oid, slug=f"cg-{self.oid.hex[:6]}", name=nm))
        db.flush()
        self.da = self.mk(om.Department, {"name": f"{nm}-A"}).id
        self.db_ = self.mk(om.Department, {"name": f"{nm}-B"}).id
        self.sv = self.mk(
            capm.CapabilitySchemaVersion,
            {"version": 1, "status": capm.SchemaStatus.ACTIVE},
        )
        rb = {
            "levels": [
                {"key": k, "label": k, "description": k} for k in ("junior", "routine")
            ]
        }
        self.cd = self.mk(
            capm.CapabilityDefinition,
            {
                "schema_version_id": self.sv.id,
                "key": "backend",
                "name": "B",
                "level_rubric": rb,
            },
        )
        self.cd_o = self.mk(
            capm.CapabilityDefinition,
            {
                "schema_version_id": self.sv.id,
                "key": "design",
                "name": "D",
                "position": 1,
                "level_rubric": rb,
            },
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
        uid, eid, ml = u(), u(), f"{u().hex[:8]}@t.local"
        self.db.add(User(id=uid, username=ml, email=ml, hashed_password="x"))
        self.db.flush()
        self.mk(om.Employee, {"id": eid, "department_id": did, "display_name": nm})
        m = self.mk(om.OrgMembership, {"user_id": uid, "employee_id": eid})
        if adm:
            self.mk(om.RoleGrant, {"membership_id": m.id, "role": om.Role.ORG_ADMIN})
        return uid, eid, Principal(ActorKind.USER, self.oid, uid, eid, adm, mgr)

    def week(self, eid: UUID, pct: int, uid: UUID) -> None:
        self.mk(
            cap.CapacityWeek,
            {
                "employee_id": eid,
                "week_start": W1,
                "other_percent": pct,
                "confirmed_by_user_id": uid,
            },
        )

    def cap(
        self,
        eid: UUID,
        lvl: str,
        st: str,
        srcs: tuple[str, ...],
        *,
        extra: bool = False,
    ) -> None:
        ev_ids: list[UUID] = []
        for s in srcs:
            r = f"{eid.hex[:6]}-{s}"
            ev_ids.append(
                self.mk(
                    em.Evidence,
                    {
                        "subject_employee_id": eid,
                        "source": s,
                        "source_ref": r,
                        "title": r,
                        "content": {"k": "v"},
                        "content_hash": r,
                        "kind": em.EvidenceKind.SELF_REPORT,
                        "provenance": {},
                        "visibility": em.Visibility.RESTRICTED,
                        "status": em.EvidenceStatus.ACTIVE,
                        "occurred_at": NOW - timedelta(days=2),
                    },
                ).id
            )
        refs = [{"id": str(i)} for i in ev_ids]
        pairs = [(self.cd.id, lvl, st)] + (
            [(self.cd_o.id, "routine", "confirmed")] if extra else []
        )
        cls = [
            {
                "id": str(u()),
                "capability_definition_id": str(cid),
                "level": lv,
                "assessment_status": status,
                "evidence": refs,
            }
            for cid, lv, status in pairs
        ]
        self.mk(
            ProfileVersion,
            {
                "subject_employee_id": eid,
                "revision": 1,
                "schema_version_id": self.sv.id,
                "snapshot": {"claims": cls},
                "published_at": NOW - timedelta(days=1),
                "published_by": {"actor_type": "user"},
            },
        )

    def gw(
        self, uid: UUID, *, cap_req: bool = True
    ) -> tuple[cm.CollabGoal, cm.CollabWork]:
        g = self.mk(
            cm.CollabGoal,
            {
                "title": "G",
                "target_start": W1,
                "target_end": W1_END,
                "owner_user_id": uid,
            },
        )
        rq = (
            [{"key": "backend", "minimum_level": "routine", "required": True}]
            if cap_req
            else []
        )
        return g, self.mk(
            cm.CollabWork,
            {
                "goal_id": g.id,
                "title": "W",
                "window_start": W1,
                "window_end": W1_END,
                "required_capabilities": rq,
            },
        )


def _cm(eid: UUID, wid: UUID, pct: int, cid: str | None = None) -> sc.CommitmentEdge:
    return sc.CommitmentEdge(cid or str(u()), str(eid), str(wid), pct, W1, W1_END)


def _rel(e1: UUID, e2: UUID, wid: UUID) -> sc.RelationEdge:
    return sc.RelationEdge(
        str(u()), "person_collaboration", str(e1), str(e2), "mentor_review", str(wid)
    )


def test_p1_department_scoped_redaction_and_zero_db_write(tx_db: Session) -> None:
    E, prev = _Env(tx_db, "P1"), commit_gate.preview_patch
    ua, ea, pa = E.emp("Visible Alice", E.da)
    ub, eb, _ = E.emp("Secret Bob", E.db_)
    uc, ec, _ = E.emp("Secret Carol", E.db_)
    _, _, p_adm = E.emp("Admin", E.da, adm=True)
    _, _, p_mgr = E.emp("MgrB", E.db_, mgr=frozenset({E.db_}))
    E.week(ea, 10, ua)
    E.week(eb, 50, ub)
    E.week(ec, 20, uc)
    E.cap(eb, "junior", "unverified", ("jira", "chat"))
    E.cap(ec, "routine", "confirmed", ("jira", "git"), extra=True)
    E.cap(ea, "junior", "unverified", ())

    g, w = E.gw(ua)
    c_b, c_c = (
        sc.UpsertCommitment(_cm(eb, w.id, 30)),
        sc.UpsertCommitment(_cm(ec, w.id, 20)),
    )
    p_two = sc.GraphPatch(ops=(c_b, c_c, sc.AddRelation(_rel(eb, ec, w.id))))
    pv = prev(pa, tx_db, g.id, p_two, now=NOW)
    assert not pv.feasibility.withheld and pv.feasibility.has_redacted_cross_department
    assert pv.feasibility.matched_count is None and pv.feasibility.visible_people == ()
    assert (
        pv.verdict == "infeasible"
        and not pv.is_feasible
        and pv.expected_approvals == ()
    )
    ov = [f for f in pv.hard_findings if f.code == "over_capacity"]
    assert (
        len(ov) == 1
        and ov[0].person_id is None
        and ov[0].message == "over_capacity"
        and ov[0].details == {}
    )
    mr = [f for f in pv.soft_risks if f.code == "unverified_capability_with_mentor"]
    assert (
        len(mr) == 1
        and mr[0].person_id is None
        and mr[0].message == "unverified_capability_with_mentor"
        and "mentor_person_id" not in mr[0].details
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

    g_b, w_b = E.gw(ub)
    wh = prev(
        pa,
        tx_db,
        g_b.id,
        sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(eb, w_b.id, 30)),)),
        now=NOW,
    )
    assert wh.feasibility.withheld and wh.verdict == "withheld" and not wh.is_feasible
    assert (
        wh.hard_findings == () and wh.soft_risks == () and wh.expected_approvals == ()
    )

    p_2b = sc.GraphPatch(
        ops=(
            sc.UpsertCommitment(_cm(eb, w_b.id, 30)),
            sc.UpsertCommitment(_cm(ec, w_b.id, 20)),
        )
    )
    pv_b = prev(pa, tx_db, g_b.id, p_2b, now=NOW)
    assert [a.approval_role for a in pv_b.expected_approvals] == [
        cm.ApprovalRole.GOAL_OWNER
    ] and pv_b.expected_approvals[0].eligible_user_ids == ()

    p_mix = sc.GraphPatch(
        ops=(
            sc.UpsertCommitment(_cm(ea, w.id, 20)),
            sc.UpsertCommitment(_cm(eb, w.id, 10)),
            c_c,
            sc.AddRelation(_rel(ea, ec, w.id)),
        )
    )
    mix = prev(pa, tx_db, g.id, p_mix, now=NOW)
    ar = next(
        f for f in mix.soft_risks if f.code == "unverified_capability_with_mentor"
    )
    assert (
        ar.person_id == ea
        and "mentor_person_id" not in ar.details
        and all(a.subject_employee_id == ea for a in mix.expected_approvals)
    )

    for priv, gp in ((p_adm, False), (p_mgr, False), (pa, True)):
        full = prev(priv, tx_db, g.id, p_two, is_authorized_global_planner=gp, now=NOW)
        by_id = {p.employee_id: p for p in full.feasibility.visible_people}
        assert (
            set(by_id) == {eb, ec}
            and by_id[ec].matched_capabilities == ("backend",)
            and by_id[eb].matched_capabilities == ()
        )
        f_ov = next(f for f in full.hard_findings if f.code == "over_capacity")
        assert f_ov.person_id == eb and f_ov.details["total_load"] == 80
        f_mn = next(
            f for f in full.soft_risks if f.code == "unverified_capability_with_mentor"
        )
        assert f_mn.details["mentor_person_id"] == str(ec)


def test_preview_matches_required_level(tx_db: Session) -> None:
    env = _Env(tx_db, "Match")
    uid, eid, principal = env.emp("Owner", env.da)
    env.week(eid, 10, uid)
    env.cap(eid, "junior", "confirmed", ("jira", "git"))
    goal, work = env.gw(uid)
    patch = sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(eid, work.id, 20)),))
    preview = commit_gate.preview_patch(principal, tx_db, goal.id, patch, now=NOW)
    assert preview.feasibility.visible_people[0].matched_capabilities == ()
    assert any(f.code == "unverified_capability_solo" for f in preview.soft_risks)


def test_p2_cross_tenant_scope_and_validation_guards(tx_db: Session) -> None:
    EA, EB, prev = _Env(tx_db, "OrgA"), _Env(tx_db, "OrgB"), commit_gate.preview_patch
    ua, ea, pa = EA.emp("AliceA", EA.da)
    _, _, pb_adm = EB.emp("AdminB", EB.db_, adm=True)
    EA.week(ea, 10, ua)
    ga, wa = EA.gw(ua, cap_req=False)
    g2, w2 = EA.gw(ua, cap_req=False)
    c2 = EA.mk(
        cm.CollabCommitment,
        {
            "goal_id": g2.id,
            "work_id": w2.id,
            "employee_id": ea,
            "allocation_percent": 40,
            "start_date": W1,
            "end_date": W1_END,
        },
    )
    hops = encode_patch(sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(ea, w2.id, 10)),)))
    EA.mk(
        cm.CollabPatch,
        {
            "goal_id": g2.id,
            "kind": cm.PatchKind.PROPOSE,
            "status": cm.PatchStatus.PENDING,
            "ops": hops,
            "proposed_by_user_id": ua,
            "hold_expires_at": NOW + timedelta(hours=1),
        },
    )

    valid = sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(ea, wa.id, 20)),))
    with pytest.raises(commit_gate.CollabNotFound) as e404:
        prev(pb_adm, tx_db, ga.id, valid, now=NOW)
    assert e404.value.status_code == 404

    res_load = prev(pa, tx_db, ga.id, valid, now=NOW)
    assert not res_load.is_feasible and any(
        f.code == "over_capacity" for f in res_load.hard_findings
    )

    h_cid = f"{u()}::hold::{u()}::{W1.isoformat()}"
    for bad_op in (
        sc.UpsertCommitment(_cm(ea, wa.id, 10, h_cid)),
        sc.RemoveCommitment(str(c2.id)),
        sc.UpsertCommitment(_cm(ea, w2.id, 10, str(c2.id))),
        sc.RemoveWork(str(w2.id)),
        sc.ShiftWorkWindow(str(w2.id), 7),
        sc.AddWork(sc.WorkNode(str(w2.id), str(ga.id), "Dup", "D", W1, W1_END)),
        sc.AddRelation(
            sc.RelationEdge(
                str(u()), "work_dependency", str(wa.id), str(w2.id), "finish_to_start"
            )
        ),
    ):
        with pytest.raises(PatchInvalid) as e422:
            prev(pa, tx_db, ga.id, sc.GraphPatch(ops=(bad_op,)), now=NOW)
        assert e422.value.status_code == 422

    with pytest.raises(commit_gate.PatchValidationFailed) as e409:
        prev(
            pa,
            tx_db,
            ga.id,
            sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(ea, u(), 10)),)),
            now=NOW,
        )
    assert (
        isinstance(e409.value, commit_gate.PatchConflict)
        and e409.value.status_code == 409
        and e409.value.codes == ("patch_apply_failed",)
    )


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
        return env.mk(
            cm.CollabPatch,
            {
                "goal_id": g.id,
                "kind": cm.PatchKind.PROPOSE,
                "status": st,
                "ops": ops,
                "proposed_by_user_id": uid,
                "hold_expires_at": exp,
            },
        )

    P, F, C = cm.PatchStatus.PENDING, cm.PatchStatus.FAILED, cm.PatchStatus.COMMITTED
    p1 = mk_p(EA, ga, wa, ea, ua, 40, P, NOW - timedelta(minutes=1))
    p2 = mk_p(EA, ga, wa, ea, ua, 15, P, NOW)
    p3 = mk_p(EA, ga, wa, ea, ua, 10, P, NOW + timedelta(hours=1))
    p4 = mk_p(EA, ga, wa, ea, ua, 10, C, NOW - timedelta(hours=1))
    p5 = mk_p(EB, gb, wb, eb, ub, 25, P, NOW - timedelta(minutes=5))

    t_b, lwg = NOW - timedelta(minutes=2), graph_store.load_world_graph
    g0 = lwg(
        tx_db,
        EA.oid,
        window_start=W1,
        window_end=W1,
        include_pending_holds=True,
        now=t_b,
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

    g1 = lwg(
        tx_db,
        EA.oid,
        window_start=W1,
        window_end=W1,
        include_pending_holds=True,
        now=t_b,
    )
    assert sum(c.allocation_percent for c in g1.all_commitments(str(ea))) == 10
    assert commit_gate.expire_patches(tx_db, now=NOW) == 1
    tx_db.refresh(p5)
    assert (
        p5.status == F
        and p5.fail_reason == "expired"
        and commit_gate.expire_patches(tx_db, now=NOW) == 0
    )


def test_cb1_unrelated_dept_forecast_does_not_withhold_preview(tx_db: Session) -> None:
    env, prev = _Env(tx_db, "CB1Prev"), commit_gate.preview_patch
    ua, ea, pa = env.emp("Alice", env.da, mgr=frozenset({env.da}))
    ub, eb, _ = env.emp("BobB", env.db_)
    env.week(ea, 10, ua)
    env.mk(
        cap.CapacityWeekForecast,
        {
            "employee_id": eb,
            "week_start": W1,
            "forecast_other_percent": 20,
            "source": cap.ForecastSource.AGENT_AUTO,
            "basis_summary": "a",
        },
    )
    g1, w1 = env.gw(ua, cap_req=False)
    g2, w2 = env.gw(ub, cap_req=False)
    env.mk(
        cm.CollabCommitment,
        {
            "goal_id": g2.id,
            "work_id": w2.id,
            "employee_id": eb,
            "allocation_percent": 20,
            "start_date": W1,
            "end_date": W1_END,
        },
    )
    pv = prev(
        pa,
        tx_db,
        g1.id,
        sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(ea, w1.id, 20)),)),
        now=NOW,
    )
    assert pv.is_feasible and pv.verdict == "feasible"
    assert (
        not pv.feasibility.withheld and not pv.feasibility.has_redacted_cross_department
    )
    assert all(f.person_id != eb for f in (*pv.hard_findings, *pv.soft_risks))


def test_cb6_preview_committable_contract_and_headcount_zero(tx_db: Session) -> None:
    env, prev = _Env(tx_db, "CB6"), commit_gate.preview_patch
    ua, ea, pa = env.emp("Owner", env.da, mgr=frozenset({env.da}))
    env.week(ea, 10, ua)
    g, w = env.gw(ua, cap_req=False)
    bad_w = sc.WorkNode(str(u()), str(g.id), "Z", "D", W1, W1_END, headcount=0)
    with pytest.raises(PatchInvalid) as e422:
        prev(pa, tx_db, g.id, sc.GraphPatch(ops=(sc.AddWork(bad_w),)), now=NOW)
    assert e422.value.status_code == 422

    ok_pv = prev(
        pa,
        tx_db,
        g.id,
        sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(ea, w.id, 20)),)),
        now=NOW,
    )
    assert ok_pv.committable and ok_pv.non_committable_codes == ()

    fb_ops = (
        sc.InjectRTFeedback(
            "leave", person_id=str(ea), week_start=W1, capacity_deduction_percent=20
        ),
        sc.InjectRTFeedback(
            "load_change", person_id=str(ea), week_start=W1, other_percent=30
        ),
        sc.InjectRTFeedback("person_offboard", person_id=str(ea)),
    )
    for op in fb_ops:
        pv = prev(pa, tx_db, g.id, sc.GraphPatch(ops=(op,)), now=NOW)
        assert not pv.committable and not pv.can_direct_commit
        assert pv.non_committable_codes == (f"rt_feedback_{op.kind}",)


@pytest.mark.parametrize("pct", [0, 101])
def test_cb6_preview_rejects_out_of_range_work_allocation(
    tx_db: Session, pct: int
) -> None:
    env, prev = _Env(tx_db, f"CB6Alloc{pct}"), commit_gate.preview_patch
    ua, _, pa = env.emp("Owner", env.da, mgr=frozenset({env.da}))
    g, _ = env.gw(ua, cap_req=False)
    bad_w = sc.WorkNode(
        str(u()), str(g.id), "Z", "D", W1, W1_END, allocation_percent=pct
    )
    with pytest.raises(PatchInvalid) as e422:
        prev(pa, tx_db, g.id, sc.GraphPatch(ops=(sc.AddWork(bad_w),)), now=NOW)
    assert e422.value.status_code == 422


def test_cb7_preview_fingerprint_tracks_active_and_expired_holds(
    tx_db: Session,
) -> None:
    env, prev = _Env(tx_db, "CB7"), commit_gate.preview_patch
    ua, ea, pa = env.emp("Alice", env.da, mgr=frozenset({env.da}))
    env.week(ea, 10, ua)
    g, w = env.gw(ua, cap_req=False)
    probe = sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(ea, w.id, 10)),))
    fp0 = prev(pa, tx_db, g.id, probe, now=NOW).graph_fingerprint
    hold_ops = encode_patch(
        sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(ea, w.id, 20)),))
    )
    env.mk(
        cm.CollabPatch,
        {
            "goal_id": g.id,
            "kind": cm.PatchKind.PROPOSE,
            "status": cm.PatchStatus.PENDING,
            "ops": hold_ops,
            "proposed_by_user_id": ua,
            "hold_expires_at": NOW + timedelta(minutes=10),
        },
    )
    fp1 = prev(pa, tx_db, g.id, probe, now=NOW).graph_fingerprint
    fp2 = prev(
        pa, tx_db, g.id, probe, now=NOW + timedelta(minutes=15)
    ).graph_fingerprint
    assert fp1 != fp0 and fp2 != fp1 and fp2 == fp0


def test_redact_dedups_hidden_cross_department_findings(tx_db: Session) -> None:
    env, prev = _Env(tx_db, "RedactDedup"), commit_gate.preview_patch
    ua, _, pa = env.emp("Alice", env.da, mgr=frozenset({env.da}))
    ub, eb, _ = env.emp("BobB", env.db_)
    uc, ec, _ = env.emp("CarolB", env.db_)
    env.week(eb, 50, ub)
    env.week(ec, 50, uc)
    env.cap(eb, "routine", "confirmed", ("jira", "git"))
    env.cap(ec, "routine", "confirmed", ("git", "docs"))
    g, w = env.gw(ua, cap_req=False)
    patch = sc.GraphPatch(
        ops=(
            sc.UpsertCommitment(_cm(eb, w.id, 30)),
            sc.UpsertCommitment(_cm(ec, w.id, 30)),
        )
    )
    pv = prev(pa, tx_db, g.id, patch, now=NOW)
    assert not pv.feasibility.withheld
    ov = [f for f in pv.hard_findings if f.code == "over_capacity"]
    assert len(ov) == 1 and ov[0].person_id is None and ov[0].week_start == W1


def test_cb7_single_preview_snapshot_consistency(
    tx_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    env, prev = _Env(tx_db, "CB7Snap"), commit_gate.preview_patch
    ua, ea, pa = env.emp("Alice", env.da, mgr=frozenset({env.da}))
    env.week(ea, 10, ua)
    g, w = env.gw(ua, cap_req=False)
    probe = sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(ea, w.id, 20)),))
    fp_clean = prev(pa, tx_db, g.id, probe, now=NOW).graph_fingerprint

    orig_apply = sc.apply_patch
    inserted = False

    def _apply_and_mutate(graph: sc.WorldGraph, patch: sc.GraphPatch) -> sc.WorldGraph:
        nonlocal inserted
        res = orig_apply(graph, patch)
        if not inserted:
            inserted = True
            hold_ops = encode_patch(
                sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(ea, w.id, 55)),))
            )
            env.mk(
                cm.CollabPatch,
                {
                    "goal_id": g.id,
                    "kind": cm.PatchKind.PROPOSE,
                    "status": cm.PatchStatus.PENDING,
                    "ops": hold_ops,
                    "proposed_by_user_id": ua,
                    "hold_expires_at": NOW + timedelta(hours=1),
                },
            )
        return res

    monkeypatch.setattr(sc, "apply_patch", _apply_and_mutate)
    pv_mid = prev(pa, tx_db, g.id, probe, now=NOW)
    assert inserted
    assert pv_mid.graph_fingerprint == fp_clean and pv_mid.is_feasible
    pv_after = prev(pa, tx_db, g.id, probe, now=NOW)
    assert pv_after.graph_fingerprint != fp_clean and not pv_after.is_feasible


@pytest.mark.parametrize("exclude", [False, True])
def test_cb5_same_pending_hold_consistent(tx_db: Session, exclude: bool) -> None:
    env = _Env(tx_db, "CB5SameHold")
    uid, eid, p = env.emp("Reviewer", env.da, adm=True)
    env.week(eid, 0, uid)
    g, w = env.gw(uid, cap_req=False)
    patch = sc.GraphPatch(ops=(sc.UpsertCommitment(_cm(eid, w.id, 40)),))
    kw: dict[str, Any] = {"goal_id": g.id, "kind": cm.PatchKind.PROPOSE}
    kw |= {"status": cm.PatchStatus.PENDING, "ops": encode_patch(patch)}
    kw |= {"proposed_by_user_id": uid, "hold_expires_at": NOW + timedelta(hours=1)}
    row = env.mk(cm.CollabPatch, kw)
    ex = row.id if exclude else None
    fn = commit_gate.preview_patch_with_impact
    pv, diff, _, _ = fn(p, tx_db, g.id, patch, now=NOW, exclude_patch_id=ex)
    assert pv.is_feasible and not pv.hard_findings and diff is not None
    assert diff.new_overloaded_weeks == ()
