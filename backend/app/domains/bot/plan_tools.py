"""Web-only AI tools for staged plan drafting, diff confirmation, and 3-way schedule comparison."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from typing import Annotated, Any, Literal, cast
from uuid import UUID, uuid4

from fastapi import HTTPException
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
)
from sqlmodel import Session

from app.authz.principal import Principal
from app.domains.bot import collab_tools
from app.domains.bot import schemas as s
from app.domains.bot.models import BotSession
from app.domains.collab import commit_gate, queries
from app.domains.collab import models as cm
from app.i18n import tr


def _parse_iso_date(v: object) -> date:
    if isinstance(v, date):
        return v
    if isinstance(v, str) and len(v) == 10:
        return date.fromisoformat(v)
    raise ValueError("YYYY-MM-DD")


IsoDate = Annotated[date, BeforeValidator(_parse_iso_date)]
_NE = Annotated[str, Field(min_length=1, max_length=200)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanCapReq(_Strict):
    key: _NE
    minimum_level: str = "L1"
    required: StrictBool = True


class DraftWorkInput(_Strict):
    title: _NE
    deliverable: str = ""
    window_start: IsoDate
    window_end: IsoDate
    allocation_percent: int = Field(default=20, strict=True, ge=1, le=100)
    required_capabilities: list[PlanCapReq] = Field(default_factory=list)
    assignee_id: UUID | None = None
    mentor_checked: StrictBool = True


class DraftStageInput(_Strict):
    title: _NE
    stage_goal: str = ""
    window_start: IsoDate
    window_end: IsoDate
    works: list[DraftWorkInput] = Field(default_factory=list)


class DraftStagedPlanInput(_Strict):
    action: Literal["draft_staged_plan"]
    title: _NE
    description: str = ""
    target_start: IsoDate
    target_end: IsoDate
    context_department_id: UUID | None = None
    stages: list[DraftStageInput] = Field(min_length=1, max_length=12)


class PlanStageChangeInput(_Strict):
    id: UUID | None = None
    stage_index: int | None = Field(default=None, strict=True, ge=1)
    title: str | None = None
    stage_goal: str | None = None
    window_start: IsoDate | None = None
    window_end: IsoDate | None = None
    shift_days: int | None = Field(default=None, strict=True, ge=-180, le=180)
    extend_days: int | None = Field(default=None, strict=True, ge=-180, le=180)


class PlanWorkChangeInput(_Strict):
    id: UUID | None = None
    stage_id: UUID | None = None
    stage_index: int | None = Field(default=None, strict=True, ge=1)
    title: str | None = None
    window_start: IsoDate | None = None
    window_end: IsoDate | None = None
    allocation_percent: int | None = Field(default=None, strict=True, ge=1, le=100)
    candidate_id: UUID | None = None
    clear_candidate: StrictBool = False
    add_assignee: StrictBool = False
    replace_employee_id: UUID | None = None
    auto_assign: StrictBool = True
    mentor_checked: StrictBool | None = None
    required_capabilities: list[PlanCapReq] | None = None


class ProposePlanChangesInput(_Strict):
    action: Literal["propose_plan_changes"]
    goal_id: UUID
    summary: _NE
    title: str | None = None
    target_start: IsoDate | None = None
    target_end: IsoDate | None = None
    extend_project_dates: StrictBool = True
    upsert_stages: list[PlanStageChangeInput] = Field(default_factory=list)
    upsert_works: list[PlanWorkChangeInput] = Field(default_factory=list)
    delete_work_ids: list[UUID] = Field(default_factory=list)
    delete_stage_ids: list[UUID] = Field(default_factory=list)


class ComparePlanSchedulesInput(_Strict):
    action: Literal["compare_plan_schedules"]
    goal_id: UUID
    focus: Literal["all", "fastest", "balanced", "mentoring"] = "all"


PlanCanvasAiInput = Annotated[
    DraftStagedPlanInput | ProposePlanChangesInput | ComparePlanSchedulesInput,
    Field(discriminator="action"),
]


class PlanCanvasAiSchema(_Strict):
    """Top-level object JSON Schema for Pi tool registration."""

    action: Literal[
        "draft_staged_plan", "propose_plan_changes", "compare_plan_schedules"
    ]
    goal_id: UUID | None = None
    title: str | None = None
    description: str | None = None
    target_start: IsoDate | None = None
    target_end: IsoDate | None = None
    context_department_id: UUID | None = None
    stages: list[DraftStageInput] | None = None
    summary: str | None = None
    extend_project_dates: StrictBool = True
    upsert_stages: list[PlanStageChangeInput] | None = None
    upsert_works: list[PlanWorkChangeInput] | None = None
    delete_work_ids: list[UUID] | None = None
    delete_stage_ids: list[UUID] | None = None
    focus: Literal["all", "fastest", "balanced", "mentoring"] = "all"


def _days_label(pct: int | None) -> str:
    if pct is None or pct <= 0:
        return tr("待定")
    if pct == 10:
        return tr("每周半天")
    days = round(pct / 20, 1)
    return tr("每周 {days} 天", days=int(days) if days.is_integer() else days)


_CLEAR_MENTOR: dict[str, JsonValue] = {
    "mentor_employee_id": None,
    "mentor_name": None,
    "mentor_days_per_week": None,
    "mentor_checked": None,
}


def _cand_spec_patch(
    c: queries.WorkCandidateOut | None, *, mentor_checked: bool = True
) -> dict[str, JsonValue]:
    if c is None:
        return {"candidate_id": None, "candidate_name": None, **_CLEAR_MENTOR}
    out: dict[str, JsonValue] = {
        "candidate_id": str(c.employee_id),
        "candidate_name": c.display_name,
        **_CLEAR_MENTOR,
        "mentor_checked": False if not mentor_checked else None,
        "sprint_quota_confirmed": None,
    }
    if mentor_checked and c.default_mentor is not None:
        dm = c.default_mentor
        out.update(
            mentor_employee_id=str(dm.mentor_employee_id),
            mentor_name=dm.mentor_name,
            mentor_days_per_week=dm.mentor_days_per_week,
            mentor_checked=True,
        )
    return out


def _pick_cand(
    cands: queries.WorkCandidatesOut, assignee_id: UUID | None
) -> queries.WorkCandidateOut | None:
    if assignee_id is not None:
        if hit := next(
            (c for c in cands.candidates if c.employee_id == assignee_id), None
        ):
            return hit
    if cands.recommended:
        return cands.recommended[0]
    return next(
        (
            c
            for c in cands.candidates
            if not c.blocked_over_100 and not c.availability_unknown
        ),
        None,
    )


def _draft_staged_plan(
    db: Session,
    p: Principal,
    session: BotSession,
    b: DraftStagedPlanInput,
    cards: list[s.Message],
    on_read: Callable[[set[str]], None] | None,
    turn_scope: Mapping[str, JsonValue] | None = None,
) -> JsonValue:
    queries._require_goal_creator(p)
    if b.target_end < b.target_start:
        raise HTTPException(422, tr("结束日期不能早于开始日期"))
    for st in b.stages:
        if st.window_end < st.window_start:
            raise HTTPException(422, tr("阶段结束日期不能早于开始日期"))
        for w in st.works:
            if w.window_end < w.window_start:
                raise HTTPException(422, tr("工作结束日期不能早于开始日期"))
    ps = min(b.target_start, *(st.window_start for st in b.stages))
    pe = max(b.target_end, *(st.window_end for st in b.stages))
    goal_sum = queries.create_goal(
        p,
        db,
        queries.GoalCreateInput(
            title=b.title,
            description=b.description,
            target_start=ps,
            target_end=pe,
            context_department_id=b.context_department_id,
            origin="bot",
        ),
    )
    pairs: list[tuple[cm.CollabWork, DraftWorkInput]] = []
    for idx, st in enumerate(b.stages):
        st_row = cm.CollabWork(
            id=uuid4(),
            org_id=p.org_id,
            goal_id=goal_sum.id,
            is_stage=True,
            stage_goal=st.stage_goal.strip(),
            sort_order=idx,
            title=st.title.strip(),
            deliverable="",
            window_start=st.window_start,
            window_end=st.window_end,
        )
        db.add(st_row)
        db.flush()
        for w_idx, w in enumerate(st.works):
            w_row = cm.CollabWork(
                id=uuid4(),
                org_id=p.org_id,
                goal_id=goal_sum.id,
                is_stage=False,
                parent_work_id=st_row.id,
                sort_order=w_idx,
                title=w.title.strip(),
                deliverable=w.deliverable.strip(),
                window_start=w.window_start,
                window_end=w.window_end,
                allocation_percent=w.allocation_percent,
                required_capabilities=[r.model_dump() for r in w.required_capabilities],
            )
            db.add(w_row)
            pairs.append((w_row, w))
    db.flush()
    read_ids: set[str] = set()
    for w_row, w_in in pairs:
        cands = queries.list_work_candidates(p, db, goal_sum.id, w_row.id)
        read_ids.update(str(c.employee_id) for c in cands.candidates)
        if chosen := _pick_cand(cands, w_in.assignee_id):
            sp_clean: dict[str, JsonValue] = {
                k: v
                for k, v in _cand_spec_patch(
                    chosen, mentor_checked=w_in.mentor_checked
                ).items()
                if v is not None
            }
            w_row.draft_spec = sp_clean
            if chosen.default_mentor is not None:
                read_ids.add(str(chosen.default_mentor.mentor_employee_id))
            db.add(w_row)
    if (g_row := db.get(cm.CollabGoal, goal_sum.id)) is not None:
        g_row.draft_source_scope = queries.build_staged_draft_source_scope(
            p, db, read_ids, turn_scope=turn_scope
        )
        db.add(g_row)
    if session.goal_id is None:
        session.goal_id = goal_sum.id
        db.add(session)
    db.flush()
    if on_read is not None:
        on_read(read_ids)
    link = f"/plan/goal/{goal_sum.id}"
    cards.append(
        s.PlanCard(
            title=goal_sum.title,
            fields=[
                s.CardField(label=tr("项目时间"), value=f"{ps} → {pe}"),
                s.CardField(
                    label=tr("阶段与工作"),
                    value=tr(
                        "{stages} 个阶段，{works} 项工作",
                        stages=len(b.stages),
                        works=len(pairs),
                    ),
                ),
            ],
            link=link,
        )
    )
    return {
        "goal_id": str(goal_sum.id),
        "title": goal_sum.title,
        "target_start": str(ps),
        "target_end": str(pe),
        "stage_count": len(b.stages),
        "work_count": len(pairs),
        "detail_url": link,
    }


def _check_session_goal(
    db: Session,
    p: Principal,
    session: BotSession,
    goal_id: UUID,
    *,
    allow_active: bool = False,
) -> queries.GoalDetail:
    if session.goal_id != goal_id:
        raise HTTPException(403, tr("会话与当前计划不匹配"))
    detail = queries.require_goal_plan_access(p, db, goal_id)
    allowed = (
        (cm.GoalStatus.DRAFT, cm.GoalStatus.ACTIVE)
        if allow_active
        else (cm.GoalStatus.DRAFT,)
    )
    if detail.status not in allowed:
        raise HTTPException(409, tr("当前计划状态不支持通过侧边 AI 修改"))
    if not detail.can_manage:
        raise HTTPException(403, tr("仅项目负责人或管辖经理可修改计划"))
    return detail


def _work_upsert(w: queries.GoalWorkOut, **over: object) -> queries.WorkUpsertInput:
    """Build field-preserving WorkUpsertInput (never copies redacted draft_spec unless explicitly passed)."""
    data: dict[str, object] = {
        "id": w.id,
        "parent_work_id": w.parent_work_id,
        "title": w.title,
        "deliverable": w.deliverable,
        "window_start": w.window_start,
        "window_end": w.window_end,
        "sort_order": w.sort_order,
        "work_kind": w.work_kind,
        "headcount": w.headcount,
        "allocation_percent": w.allocation_percent,
        "required_capabilities": list(w.required_capabilities),
        **over,
    }
    return queries.WorkUpsertInput.model_validate(data)


def _stage_summary(st: queries.GoalStageOut) -> str:
    sg = tr(" · 目标：{goal}", goal=st.stage_goal) if st.stage_goal else ""
    return f"{st.title}（{st.window_start} → {st.window_end}{sg}）"


def _work_summary(
    w: queries.GoalWorkOut, stage_titles: dict[UUID, str] | None = None
) -> str:
    ast, cname, m_name = _work_spec_info(w)
    who = cname or (tr("已隐藏成员") if ast == "redacted" else tr("待指派"))
    m_txt = tr("，{name}带", name=m_name) if m_name else ""
    st_key = (
        stage_titles.get(w.id)
        or (stage_titles.get(w.parent_work_id) if w.parent_work_id else None)
        if stage_titles
        else None
    )
    st_lbl = f"{st_key} / " if st_key else ""
    return f"{st_lbl}{w.window_start}→{w.window_end} · {who}{m_txt}，{_days_label(w.allocation_percent)}"


def _work_spec_info(
    w: Any,
) -> tuple[Literal["assigned", "unassigned", "redacted"], str | None, str | None]:
    sp = getattr(w, "draft_spec", None) or {}
    cid_raw = sp.get("candidate_id")
    cid_s = cid_raw if isinstance(cid_raw, str) and cid_raw else None
    cname_raw = sp.get("candidate_name")
    cname: str | None = cname_raw if isinstance(cname_raw, str) and cname_raw else None
    asgs = sp.get("assignments")
    vis_asg = (
        next(
            (
                a
                for a in asgs
                if isinstance(a, dict)
                and not a.get("person_redacted")
                and str(a.get("role_in_work") or "execution") != "mentor"
                and (a.get("employee_id") or a.get("employee_name"))
                and (cid_s is None or a.get("employee_id") == cid_s)
            ),
            None,
        )
        if isinstance(asgs, list)
        else None
    )
    vis_mentor = (
        next(
            (
                a
                for a in asgs
                if isinstance(a, dict)
                and not a.get("person_redacted")
                and a.get("role_in_work") == "mentor"
                and isinstance(a.get("employee_name"), str)
                and a.get("employee_name")
            ),
            None,
        )
        if isinstance(asgs, list)
        else None
    )
    has_red_asg = isinstance(asgs, list) and any(
        isinstance(a, dict) and a.get("person_redacted") for a in asgs
    )
    if cname or cid_s:
        st: Literal["assigned", "unassigned", "redacted"] = "assigned"
        if cname is None and vis_asg is not None:
            enm = vis_asg.get("employee_name")
            cname = enm if isinstance(enm, str) and enm else None
    elif vis_asg is not None:
        enm = vis_asg.get("employee_name")
        st, cname = "assigned", enm if isinstance(enm, str) and enm else None
    elif sp.get("person_redacted") or has_red_asg:
        st, cname = "redacted", None
    else:
        st, cname = "unassigned", None
    m_name = (
        str(sp["mentor_name"])
        if sp.get("mentor_checked") and isinstance(sp.get("mentor_name"), str)
        else (
            str(vis_mentor["employee_name"])
            if vis_mentor is not None
            and isinstance(vis_mentor.get("employee_name"), str)
            else None
        )
    )
    return st, cname, m_name


def _visible_people_in_work(w: queries.GoalWorkOut) -> list[str]:
    sp = w.draft_spec or {}
    if not isinstance(sp, dict):
        return []
    out: list[str] = []
    for k in ("candidate_name", "mentor_name"):
        if isinstance(v := sp.get(k), str) and v:
            out.append(v)
    return out


def _propose_active_plan_changes(
    db: Session,
    p: Principal,
    detail: queries.GoalDetail,
    b: ProposePlanChangesInput,
    cards: list[s.Message],
    on_read: Callable[[set[str]], None] | None,
    *,
    work_shift_days: Mapping[UUID, int] | None = None,
) -> JsonValue:
    stages = list(detail.stages)
    works = [w for w in detail.works if not w.is_stage]
    st_by_id = {st.id: st for st in stages if st.id is not None}
    w_by_id = {w.id: w for w in works}
    cmts_by_w: dict[UUID, list[queries.GoalCommitmentOut]] = defaultdict(list)
    for c in detail.commitments:
        if c.status == cm.CommitmentStatus.ACTIVE:
            cmts_by_w[c.work_id].append(c)

    def _st(sid: UUID | None, sidx: int | None) -> queries.GoalStageOut | None:
        return (
            st_by_id.get(sid)
            if sid
            else (stages[sidx - 1] if sidx and 1 <= sidx <= len(stages) else None)
        )

    st_upd, wk_upd, cm_upd, add_w, add_c = [], [], [], [], []
    del_c, diffs, hl, read_ids = [], [], [], set[str]()
    consent, notice = list[str](), list[str]()
    target_wid = None
    orig_ts: date | None = getattr(detail, "target_start", None)
    orig_te: date = detail.target_end
    eff_start: date | None = b.target_start or orig_ts
    eff_end: date = b.target_end or orig_te
    if eff_start is not None and eff_end < eff_start:
        raise HTTPException(422, tr("结束日期不能早于开始日期"))

    def _check_bounds(ws_d: date, we_d: date) -> None:
        nonlocal eff_start, eff_end
        if we_d < ws_d:
            raise HTTPException(422, tr("结束日期不能早于开始日期"))
        if (eff_start is not None and ws_d < eff_start) or we_d > eff_end:
            if not b.extend_project_dates:
                raise HTTPException(422, tr("阶段或工作起止日期超出项目起止范围"))
            if eff_start is not None:
                eff_start = min(eff_start, ws_d)
            eff_end = max(eff_end, we_d)

    ch_kinds: set[
        Literal["add_person", "replace_person", "remove_person", "delay_next_stage"]
    ] = set()
    rep_emp_ids: list[UUID] = []
    DI = s.PlanDiffItem

    def _u(lst: list[str], nm: str | None) -> None:
        if nm and nm not in lst:
            lst.append(nm)

    def _push_c(
        wid: UUID, eid: UUID, pct: int, ws: date, we: date, **extra: JsonValue
    ) -> None:
        add_c.append(
            {
                "work_id": str(wid),
                "employee_id": str(eid),
                "allocation_percent": pct,
                "start_date": ws.isoformat(),
                "end_date": we.isoformat(),
                **extra,
            }
        )

    def _p_lbl(who: str | None, pct: int) -> str:
        dl = _days_label(pct)
        return tr("{who}，{days}", who=who, days=dl) if who else dl

    st_work_wins: dict[UUID, tuple[date, date]] = {}
    collapsed_wids: set[UUID] = set()
    st_titles_new: dict[UUID, str] = {}
    for sc in b.upsert_stages:
        if not (ex_s := _st(sc.id, sc.stage_index)) or not ex_s.id:
            continue
        delta = sc.shift_days or 0
        ns = sc.window_start or (ex_s.window_start + timedelta(days=delta))
        ne = sc.window_end or (
            ex_s.window_end
            + timedelta(days=(sc.extend_days if sc.extend_days is not None else delta))
        )
        _check_bounds(ns, ne)
        new_title = (sc.title or "").strip() or ex_s.title
        new_goal = sc.stage_goal if sc.stage_goal is not None else ex_s.stage_goal
        title_chg = new_title != ex_s.title
        goal_chg = new_goal != ex_s.stage_goal
        win_chg = (ns, ne) != (ex_s.window_start, ex_s.window_end)
        if not (title_chg or goal_chg or win_chg):
            continue
        su: dict[str, Any] = {
            "id": str(ex_s.id),
            "window_start": ns.isoformat(),
            "window_end": ne.isoformat(),
        }
        if title_chg:
            su["title"] = new_title
            st_titles_new[ex_s.id] = new_title
        if goal_chg:
            su["stage_goal"] = new_goal
        st_upd.append(su)
        bw, aw = f"{ex_s.window_start} → {ex_s.window_end}", f"{ns} → {ne}"
        bs_txt = tr(" · 目标：{goal}", goal=ex_s.stage_goal) if ex_s.stage_goal else ""
        as_txt = tr(" · 目标：{goal}", goal=new_goal) if new_goal else ""
        diffs.append(
            DI(
                label=new_title,
                kind="stage",
                change_type="updated",
                before=f"{ex_s.title}（{bw}{bs_txt}）",
                after=f"{new_title}（{aw}{as_txt}）",
                before_title=ex_s.title,
                after_title=new_title,
                before_window=bw,
                after_window=aw,
                before_stage_goal=ex_s.stage_goal or None,
                after_stage_goal=new_goal or None,
            )
        )
        if not win_chg:
            continue
        ds, de = (ns - ex_s.window_start).days, (ne - ex_s.window_end).days
        if ds > 0 or de > 0:
            ch_kinds.add("delay_next_stage")
        for wid in ex_s.work_ids:
            if (w := w_by_id.get(wid)) is None:
                continue
            if ds == de:
                wns, wne = (
                    w.window_start + timedelta(days=ds),
                    w.window_end + timedelta(days=de),
                )
            else:
                wns = (
                    ns
                    if ds < 0 and w.window_start == ex_s.window_start
                    else max(w.window_start, ns)
                )
                wne = (
                    ne
                    if de > 0 and w.window_end == ex_s.window_end
                    else min(w.window_end, ne)
                )
                wns = min(wns, ne)
                wne = max(wns, min(wne, ne))
            if (wns, wne) != (w.window_start, w.window_end):
                _check_bounds(wns, wne)
                st_work_wins[w.id] = (wns, wne)
                if ds != de and (w.window_start > ne or w.window_end < ns):
                    collapsed_wids.add(w.id)

    def _resolve_ex_win(
        ex_w: Any, wc: PlanWorkChangeInput | None
    ) -> tuple[date, date, int | None]:
        w_delta = work_shift_days.get(ex_w.id) if work_shift_days else None
        st_w = st_work_wins.get(ex_w.id)
        if w_delta is not None:
            return (
                ex_w.window_start + timedelta(days=w_delta),
                ex_w.window_end + timedelta(days=w_delta),
                w_delta,
            )
        return (
            wc.window_start
            if wc and wc.window_start is not None
            else (st_w[0] if st_w else ex_w.window_start),
            wc.window_end
            if wc and wc.window_end is not None
            else (st_w[1] if st_w else ex_w.window_end),
            None,
        )

    def _notify_kept_cmt(
        c: Any,
        ex_w: Any,
        ws: date,
        we: date,
        w_win_chg: bool,
        default_notice: bool,
        *,
        stage_collapsed: bool = False,
    ) -> bool:
        vis_c = not c.person_redacted and bool(c.employee_name)
        if vis_c and c.employee_id:
            read_ids.add(str(c.employee_id))
        if w_win_chg and c.start_date and c.end_date and c.allocation_percent:
            tgt_k = commit_gate._active_cmt_target(
                cast(cm.CollabCommitment, c),
                cast(cm.CollabWork, ex_w),
                ws,
                we,
                {},
                stage_collapsed=stage_collapsed,
            )
            if tgt_k is None:
                if vis_c:
                    _u(notice, c.employee_name)
                return False
            if (tgt_k[1], tgt_k[2]) != (c.start_date, c.end_date):
                if vis_c:
                    is_r = commit_gate.is_commitment_reduction_or_shortening(
                        c.allocation_percent,
                        c.start_date,
                        c.end_date,
                        tgt_k[0],
                        tgt_k[1],
                        tgt_k[2],
                    )
                    _u(notice if is_r else consent, c.employee_name)
                return True
        if vis_c and default_notice:
            _u(notice, c.employee_name)
        return True

    def _apply_ex_work(ex_w: Any, wc: PlanWorkChangeInput | None) -> None:
        hl.append(str(ex_w.id))
        ex_cs = [
            c
            for c in cmts_by_w.get(ex_w.id, ())
            if getattr(c, "role_in_work", "execution") != "mentor"
        ]
        ex_nms = [
            c.employee_name for c in ex_cs if c.employee_name and not c.person_redacted
        ]
        red_any = any(c.person_redacted for c in ex_cs)
        wns, wne, w_delta = _resolve_ex_win(ex_w, wc)
        w_title = wc.title if wc else None
        w_pct = wc.allocation_percent if wc else None
        w_title_chg = bool(w_title and w_title != ex_w.title)
        w_win_chg = (wns, wne) != (ex_w.window_start, ex_w.window_end)
        if w_win_chg:
            _check_bounds(wns, wne)
        explicit_win = wc is not None and (
            wc.window_start is not None or wc.window_end is not None
        )
        is_collapsed = (
            ex_w.id in collapsed_wids and w_delta is None and not explicit_win
        )
        if w_title_chg or w_win_chg:
            wu: dict[str, Any] = {
                "id": str(ex_w.id),
                "window_start": wns.isoformat(),
                "window_end": wne.isoformat(),
            }
            if w_title_chg and w_title:
                wu["title"] = w_title
            if is_collapsed:
                wu["stage_collapsed"] = True
            wk_upd.append(wu)
        pid_ex = getattr(ex_w, "parent_work_id", None)
        st_t = (
            st_titles_new.get(pid_ex) or st_by_id[pid_ex].title
            if isinstance(pid_ex, UUID) and pid_ex in st_by_id
            else None
        )
        ttl_n = w_title or ex_w.title
        had_c_diff = False
        removed_cids: set[UUID] = set()
        _red_fn = commit_gate.is_commitment_reduction_or_shortening
        for c in cmts_by_w.get(ex_w.id, ()):
            if not (c.id and c.start_date and c.end_date and c.allocation_percent):
                continue
            c_role = getattr(c, "role_in_work", "execution")
            explicit_c = wc is not None and (
                wc.window_start is not None
                or wc.window_end is not None
                or (w_pct is not None and c_role != "mentor")
            )
            if w_delta is not None:
                npct = (
                    w_pct
                    if w_pct is not None and c_role != "mentor"
                    else c.allocation_percent
                )
                ns, ne = (
                    c.start_date + timedelta(days=w_delta),
                    c.end_date + timedelta(days=w_delta),
                )
            elif explicit_c or w_win_chg:
                tgt = commit_gate._active_cmt_target(
                    cast(cm.CollabCommitment, c),
                    cast(cm.CollabWork, ex_w),
                    wns,
                    wne,
                    {},
                    stage_collapsed=is_collapsed,
                )
                if tgt is None:
                    if c.id is not None:
                        removed_cids.add(c.id)
                    if not c.person_redacted and c.employee_name:
                        _u(notice, c.employee_name)
                    if c.employee_id and not c.person_redacted:
                        read_ids.add(str(c.employee_id))
                    continue
                npct = w_pct if w_pct is not None and c_role != "mentor" else tgt[0]
                ns, ne = tgt[1], tgt[2]
            else:
                continue
            if (npct, ns, ne) == (c.allocation_percent, c.start_date, c.end_date):
                continue
            _check_bounds(ns, ne)
            if w_delta is not None or explicit_c:
                cm_upd.append(
                    {
                        "commitment_id": str(c.id),
                        "allocation_percent": npct,
                        "start_date": ns.isoformat(),
                        "end_date": ne.isoformat(),
                    }
                )
            is_red = _red_fn(
                c.allocation_percent, c.start_date, c.end_date, npct, ns, ne
            )
            if not c.person_redacted and c.employee_name:
                _u(notice if is_red else consent, c.employee_name)
            if c.employee_id and not c.person_redacted:
                read_ids.add(str(c.employee_id))
            if w_delta is not None or explicit_c:
                had_c_diff = True
                diffs.append(
                    DI(
                        label=ttl_n,
                        work_id=ex_w.id,
                        kind="work",
                        change_type="updated",
                        stage_title=st_t,
                        before_stage_title=st_t,
                        after_stage_title=st_t,
                        before_title=ex_w.title,
                        after_title=ttl_n,
                        before=_p_lbl(c.employee_name, c.allocation_percent),
                        after=_p_lbl(c.employee_name, npct),
                        before_window=f"{c.start_date}→{c.end_date}",
                        after_window=f"{ns}→{ne}",
                        before_assignee_state="redacted"
                        if c.person_redacted
                        else "assigned",
                        after_assignee_state="redacted"
                        if c.person_redacted
                        else "assigned",
                        before_assignee_name=None
                        if c.person_redacted
                        else c.employee_name,
                        after_assignee_name=None
                        if c.person_redacted
                        else c.employee_name,
                        before_allocation_percent=c.allocation_percent,
                        after_allocation_percent=npct,
                    )
                )
        if not had_c_diff and (w_title_chg or w_win_chg or removed_cids):
            w_st: Literal["assigned", "unassigned", "redacted"] = (
                "assigned" if ex_nms else ("redacted" if red_any else "unassigned")
            )
            w_nm = " + ".join(ex_nms) if ex_nms else None
            w_al = (
                ex_cs[0].allocation_percent
                if len(ex_cs) == 1 and ex_cs[0].allocation_percent
                else getattr(ex_w, "allocation_percent", None)
            )
            kept_ex = [c for c in ex_cs if c.id not in removed_cids]
            after_nms = [
                c.employee_name
                for c in kept_ex
                if c.employee_name and not c.person_redacted
            ]
            after_red = any(c.person_redacted for c in kept_ex)
            a_st: Literal["assigned", "unassigned", "redacted"] = (
                "assigned" if after_nms else ("redacted" if after_red else "unassigned")
            )
            a_nm = " + ".join(after_nms) if after_nms else None
            a_al = (
                kept_ex[0].allocation_percent
                if len(kept_ex) == 1 and kept_ex[0].allocation_percent
                else (getattr(ex_w, "allocation_percent", None) if kept_ex else None)
            )
            diffs.append(
                DI(
                    label=ttl_n,
                    work_id=ex_w.id,
                    kind="work",
                    change_type="updated",
                    stage_title=st_t,
                    before_stage_title=st_t,
                    after_stage_title=st_t,
                    before_title=ex_w.title,
                    after_title=ttl_n,
                    before=f"{ex_w.title}（{ex_w.window_start}→{ex_w.window_end}）",
                    after=f"{ttl_n}（{wns}→{wne}）",
                    before_window=f"{ex_w.window_start}→{ex_w.window_end}",
                    after_window=f"{wns}→{wne}",
                    before_assignee_state=w_st,
                    after_assignee_state=a_st,
                    before_assignee_name=w_nm,
                    after_assignee_name=a_nm,
                    before_allocation_percent=w_al,
                    after_allocation_percent=a_al,
                )
            )

    touched_wids: set[UUID] = set()

    for wc in b.upsert_works:
        ex_w = w_by_id.get(wc.id) if wc.id is not None else None
        if ex_w is None:
            st_ref = _st(wc.stage_id, wc.stage_index) or (
                stages[-1] if stages else None
            )
            wid, pct = wc.id or uuid4(), wc.allocation_percent or 20
            ws = wc.window_start or (
                st_ref.window_start if st_ref else detail.target_start
            )
            we = wc.window_end or (st_ref.window_end if st_ref else detail.target_end)
            _check_bounds(ws, we)
            pid_s = str(st_ref.id) if st_ref and st_ref.id else None
            add_w.append(
                {
                    "id": str(wid),
                    "parent_work_id": pid_s,
                    "title": wc.title or tr("新工作"),
                    "window_start": ws.isoformat(),
                    "window_end": we.isoformat(),
                    "allocation_percent": pct,
                }
            )
            cnm = None
            if wc.candidate_id:
                emp = queries.require_visible_candidate(
                    p, db, b.goal_id, wc.candidate_id
                )
                read_ids.add(str(emp.id))
                cnm = emp.display_name
                _push_c(wid, wc.candidate_id, pct, ws, we)
                _u(consent, cnm)
            hl.append(str(wid))
            target_wid = target_wid or wid
            a_str = _p_lbl(cnm or tr("待指派"), pct)
            st_t = st_ref.title if st_ref else None
            diffs.append(
                DI(
                    label=wc.title or tr("新工作"),
                    kind="work",
                    change_type="added",
                    stage_title=st_t,
                    after_stage_title=st_t,
                    after_title=wc.title or tr("新工作"),
                    before=tr("无"),
                    after=a_str,
                    after_window=f"{ws}→{we}",
                    after_assignee_state="assigned" if cnm else "unassigned",
                    after_assignee_name=cnm,
                    after_allocation_percent=pct,
                )
            )
            continue

        hl.append(str(ex_w.id))
        target_wid = target_wid or ex_w.id
        ex_cs = [
            c
            for c in cmts_by_w.get(ex_w.id, ())
            if (c.role_in_work or "execution") != "mentor"
        ]
        ex_nms = [
            c.employee_name for c in ex_cs if c.employee_name and not c.person_redacted
        ]
        red_any = any(c.person_redacted for c in ex_cs)
        blbl = (
            " + ".join(ex_nms)
            if ex_nms
            else (tr("已隐藏成员") if red_any else tr("缺人"))
        )
        if (
            wc.add_assignee
            or wc.replace_employee_id is not None
            or wc.candidate_id is not None
            or wc.clear_candidate
        ):
            touched_wids.add(ex_w.id)
            if wc.candidate_id is not None and not wc.clear_candidate:
                queries.require_visible_candidate(p, db, b.goal_id, wc.candidate_id)
            cands = queries.list_work_candidates(p, db, b.goal_id, ex_w.id)
            read_ids.update(str(c.employee_id) for c in cands.candidates)
            taken = {c.employee_id for c in ex_cs if c.employee_id is not None}
            chosen = None
            if not wc.clear_candidate:
                avail = [
                    c
                    for c in cands.candidates
                    if c.employee_id not in taken
                    or (not wc.add_assignee and c.employee_id == wc.candidate_id)
                ]
                if wc.candidate_id:
                    chosen = next(
                        (c for c in avail if c.employee_id == wc.candidate_id), None
                    )
                elif wc.auto_assign:
                    chosen = next(
                        (c for c in avail if not c.blocked_over_100),
                        avail[0] if avail else None,
                    )
            pct = wc.allocation_percent or ex_w.allocation_percent or 40
            ws, we, w_delta = _resolve_ex_win(ex_w, wc)
            w_title_chg = bool(wc.title and wc.title != ex_w.title)
            w_win_chg = (ws, we) != (ex_w.window_start, ex_w.window_end)
            if w_win_chg:
                _check_bounds(ws, we)
            explicit_win = wc.window_start is not None or wc.window_end is not None
            is_collapsed = (
                ex_w.id in collapsed_wids and w_delta is None and not explicit_win
            )
            if w_title_chg or w_win_chg:
                wu_a: dict[str, Any] = {
                    "id": str(ex_w.id),
                    "window_start": ws.isoformat(),
                    "window_end": we.isoformat(),
                }
                if w_title_chg and wc.title:
                    wu_a["title"] = wc.title
                if is_collapsed:
                    wu_a["stage_collapsed"] = True
                wk_upd.append(wu_a)
            if wc.add_assignee:
                if chosen is None:
                    raise HTTPException(422, tr("当前没有其他可增派的候选人"))
                ch_kinds.add("add_person")
                _push_c(ex_w.id, chosen.employee_id, pct, ws, we, add_only=True)
                _u(consent, chosen.display_name)
                read_ids.add(str(chosen.employee_id))
                surviving_nms: list[str] = []
                surviving_red = False
                for c in ex_cs:
                    if _notify_kept_cmt(
                        c,
                        ex_w,
                        ws,
                        we,
                        w_win_chg,
                        True,
                        stage_collapsed=is_collapsed,
                    ):
                        if not c.person_redacted and c.employee_name:
                            surviving_nms.append(c.employee_name)
                        elif c.person_redacted:
                            surviving_red = True
                if surviving_nms or surviving_red:
                    cur_blbl = (
                        " + ".join(surviving_nms) if surviving_nms else tr("已隐藏成员")
                    )
                    albl = tr(
                        "{before} + {name}（{days}）",
                        before=cur_blbl,
                        name=chosen.display_name,
                        days=_days_label(pct),
                    )
                else:
                    albl = tr(
                        "{name}（{days}）",
                        name=chosen.display_name,
                        days=_days_label(pct),
                    )
            else:
                kept_nms: list[str] = []
                removed_ids: list[str] = []
                for c in ex_cs:
                    if c.id and (
                        wc.replace_employee_id is None
                        or c.employee_id == wc.replace_employee_id
                    ):
                        cid_s = str(c.id)
                        del_c.append(cid_s)
                        removed_ids.append(cid_s)
                        _u(notice, c.employee_name)
                        if not c.person_redacted and c.employee_id:
                            read_ids.add(str(c.employee_id))
                            if c.employee_id not in rep_emp_ids:
                                rep_emp_ids.append(c.employee_id)
                    elif not c.person_redacted and c.employee_name:
                        if _notify_kept_cmt(
                            c,
                            ex_w,
                            ws,
                            we,
                            w_win_chg,
                            False,
                            stage_collapsed=is_collapsed,
                        ):
                            kept_nms.append(c.employee_name)
                if removed_ids:
                    ch_kinds.add("replace_person" if chosen else "remove_person")
                elif chosen:
                    ch_kinds.add("add_person")
                if chosen:
                    _push_c(
                        ex_w.id,
                        chosen.employee_id,
                        pct,
                        ws,
                        we,
                        replaces_commitment_ids=cast(JsonValue, removed_ids),
                    )
                    _u(consent, chosen.display_name)
                    read_ids.add(str(chosen.employee_id))
                    kept_nms.append(chosen.display_name)
                jn = " + ".join(kept_nms)
                albl = (
                    (
                        tr("{names}（{days}）", names=jn, days=_days_label(pct))
                        if chosen
                        else jn
                    )
                    if kept_nms
                    else tr("缺人")
                )
            pid_ex_a = getattr(ex_w, "parent_work_id", None)
            st_t_a = (
                st_titles_new.get(pid_ex_a) or st_by_id[pid_ex_a].title
                if isinstance(pid_ex_a, UUID) and pid_ex_a in st_by_id
                else None
            )
            diffs.append(
                DI(
                    label=wc.title or ex_w.title,
                    work_id=ex_w.id,
                    kind="summary",
                    change_type="updated",
                    stage_title=st_t_a,
                    before_stage_title=st_t_a,
                    after_stage_title=st_t_a,
                    before_title=ex_w.title if w_title_chg else None,
                    after_title=wc.title if w_title_chg else None,
                    before=blbl,
                    after=albl,
                    before_window=f"{ex_w.window_start}→{ex_w.window_end}"
                    if w_win_chg
                    else None,
                    after_window=f"{ws}→{we}" if w_win_chg else None,
                )
            )
            continue

        touched_wids.add(ex_w.id)
        _apply_ex_work(ex_w, wc)

    for wid_s in st_work_wins:
        if wid_s not in touched_wids and (ex_w_s := w_by_id.get(wid_s)) is not None:
            _apply_ex_work(ex_w_s, None)

    ts_chg = orig_ts is not None and eff_start is not None and eff_start != orig_ts
    te_chg = eff_end != orig_te
    if ts_chg or te_chg:
        bw_p = f"{orig_ts} → {orig_te}" if orig_ts is not None else str(orig_te)
        aw_p = f"{eff_start} → {eff_end}" if eff_start is not None else str(eff_end)
        diffs.append(
            DI(
                label=tr("项目时间"),
                before=bw_p,
                after=aw_p,
                kind="project_dates",
                change_type="updated",
                before_window=bw_p,
                after_window=aw_p,
            )
        )
    if not diffs:
        diffs.append(DI(label=detail.title, before=detail.title, after=b.summary))
    if on_read:
        on_read(read_ids)
    b_end = detail.expected_end_date or orig_te
    a_end = eff_end if te_chg and eff_end != b_end else None
    notice_only = [n for n in notice if n not in consent]
    ch_kind = next(iter(ch_kinds)) if len(ch_kinds) == 1 else None
    card = s.PlanChangeCard(
        goal_id=b.goal_id,
        title=detail.title,
        diffs=diffs,
        before_start_date=orig_ts if ts_chg else None,
        after_start_date=eff_start if ts_chg else None,
        before_end_date=b_end if a_end else None,
        after_end_date=a_end,
        affected_people=[*consent, *notice_only],
        consent_people=consent,
        notice_only_people=notice_only,
        candidate_ids=[UUID(str(ac["employee_id"])) for ac in add_c],
        change_kind=ch_kind,
        replace_employee_ids=rep_emp_ids,
        target_work_id=target_wid,
    )
    te_iso = eff_end.isoformat() if te_chg else None
    ts_iso = eff_start.isoformat() if ts_chg and eff_start is not None else None
    active_ops: dict[str, JsonValue] = {
        "target_start": ts_iso,
        "target_end": te_iso,
        "extend_project_dates": bool(
            b.extend_project_dates
            and (
                (orig_ts is not None and eff_start is not None and eff_start < orig_ts)
                or eff_end > orig_te
            )
        ),
        "stage_updates": cast(JsonValue, st_upd),
        "work_updates": cast(JsonValue, wk_upd),
        "commitment_updates": cast(JsonValue, cm_upd),
        "add_works": cast(JsonValue, add_w),
        "add_commitments": cast(JsonValue, add_c),
        "cancel_commitment_ids": cast(JsonValue, del_c),
    }
    imp = queries.preview_active_plan_displacement(p, db, b.goal_id, active_ops)
    if imp is None:
        card.impact_unverified = True
    else:
        card.displaced_projects, card.safe_alternatives = list(imp[0]), list(imp[1])
        if on_read:
            on_read(imp[2])
    card._plan_patch_payload = {
        "goal_id": str(b.goal_id),
        "expected_revision": detail.revision,
        "active_ops": cast(JsonValue, active_ops),
        "highlighted_work_ids": cast(JsonValue, hl),
    }
    cards.append(card)
    return {
        "card_id": str(card.card_id),
        "status": "pending",
        "diffs": [d.model_dump(mode="json") for d in diffs],
        "consent_people": cast(JsonValue, consent),
        "notice_only_people": cast(JsonValue, notice_only),
        "message": tr("已生成改动确认卡，点击确认后才生效。"),
    }


def preview_stuck_action(
    db: Session,
    p: Principal,
    session: BotSession,
    goal_id: UUID,
    work_id: UUID,
    action: Literal["delay_next_stage", "add_person", "shift_week"],
    *,
    exclude_candidate_ids: Sequence[UUID] = (),
) -> s.PlanChangeCard:
    """Build and store a PlanChangeCard for a stuck-work quick action without mutating plan rows."""
    from app.domains.bot import store as bot_store

    detail = _check_session_goal(db, p, session, goal_id, allow_active=True)
    if detail.status != cm.GoalStatus.ACTIVE:
        raise HTTPException(409, tr("仅进行中计划支持卡住快速处理"))
    alert = next((a for a in detail.stuck_alerts if a.work_id == work_id), None)
    work_shifts: dict[UUID, int] | None = None
    if action == "delay_next_stage":
        if alert is None or alert.next_stage_id is None:
            raise HTTPException(422, tr("当前没有可推后的后续阶段"))
        prop = ProposePlanChangesInput(
            action="propose_plan_changes",
            goal_id=goal_id,
            summary=tr("推后{stage}", stage=alert.next_stage_title or tr("后续阶段")),
            upsert_stages=[
                PlanStageChangeInput(
                    id=alert.next_stage_id, shift_days=max(alert.delay_days, 1)
                )
            ],
        )
    elif action == "shift_week":
        w = next((x for x in detail.works if x.id == work_id and not x.is_stage), None)
        if w is None:
            raise HTTPException(404, tr("未找到目标工作项"))
        work_shifts = {work_id: 7}
        prop = ProposePlanChangesInput(
            action="propose_plan_changes",
            goal_id=goal_id,
            summary=tr("把「{title}」往后挪一周", title=w.title),
            upsert_works=[PlanWorkChangeInput(id=work_id)],
        )
    else:
        w = next((x for x in detail.works if x.id == work_id and not x.is_stage), None)
        if w is None:
            raise HTTPException(404, tr("未找到目标工作项"))
        cands = queries.list_work_candidates(p, db, goal_id, work_id)
        taken = {
            c.employee_id
            for c in detail.commitments
            if c.work_id == work_id
            and c.status == cm.CommitmentStatus.ACTIVE
            and c.employee_id
        } | set(exclude_candidate_ids)
        chosen = next(
            (
                c
                for c in cands.candidates
                if c.employee_id not in taken and not c.blocked_over_100
            ),
            next((c for c in cands.candidates if c.employee_id not in taken), None),
        )
        if chosen is None:
            raise HTTPException(422, tr("当前没有其他可增派的候选人"))
        wk_i = PlanWorkChangeInput(
            id=work_id,
            candidate_id=chosen.employee_id,
            add_assignee=True,
            allocation_percent=w.allocation_percent or 40,
        )
        prop = ProposePlanChangesInput(
            action="propose_plan_changes",
            goal_id=goal_id,
            summary=tr("为{title}加一个人", title=w.title),
            upsert_works=[wk_i],
        )
    read_ids: set[str] = set()
    cards: list[s.Message] = []
    _propose_active_plan_changes(
        db, p, detail, prop, cards, read_ids.update, work_shift_days=work_shifts
    )
    card = cast(s.PlanChangeCard, cards[0])
    card.stuck_action = action
    assert card._plan_patch_payload is not None
    scope = dict(bot_store.session_scope(db, p))
    scope.pop("visible_employee_ids", None)
    scope.pop("collab_visible_employee_ids", None)
    scope["read_scope_format"] = bot_store.READ_SCOPE_FORMAT
    scope["read_employee_ids"] = cast(JsonValue, [])
    scope["collab_read_employee_ids"] = cast(JsonValue, sorted(read_ids))
    bot_store.append_message(
        db,
        session,
        "assistant",
        {
            "messages": [card.model_dump(mode="json")],
            "plan_patch_payloads": {str(card.card_id): card._plan_patch_payload},
            "scope": scope,
        },
    )
    return card


def _propose_plan_changes(
    db: Session,
    p: Principal,
    session: BotSession,
    b: ProposePlanChangesInput,
    cards: list[s.Message],
    on_read: Callable[[set[str]], None] | None,
) -> JsonValue:
    detail = _check_session_goal(db, p, session, b.goal_id, allow_active=True)
    if detail.status == cm.GoalStatus.ACTIVE:
        return _propose_active_plan_changes(db, p, detail, b, cards, on_read)
    stages = list(detail.stages)
    works = [w for w in detail.works if not w.is_stage]
    st_by_id = {st.id: st for st in stages if st.id is not None}
    w_by_id = {w.id: w for w in works}
    del_sids, del_wids = set(b.delete_stage_ids), set(b.delete_work_ids)
    if queries.has_redacted_work_relations(p, db, b.goal_id, del_sids | del_wids):
        raise HTTPException(
            409, tr("所选阶段或工作下存在受限跨部门排人或协作关系，不可在此删除")
        )

    def resolve_stage(
        sid: UUID | None, sidx: int | None
    ) -> queries.GoalStageOut | None:
        if sid is not None and sid in st_by_id:
            return st_by_id[sid]
        return (
            stages[sidx - 1] if sidx is not None and 1 <= sidx <= len(stages) else None
        )

    up_stages: list[queries.StageUpsertInput] = []
    seen_sids: set[UUID] = set()
    for sc in b.upsert_stages:
        ex_s = resolve_stage(sc.id, sc.stage_index)
        sid = ex_s.id if ex_s and ex_s.id else (sc.id or uuid4())
        ws = sc.window_start or (ex_s.window_start if ex_s else detail.target_start)
        we = sc.window_end or (ex_s.window_end if ex_s else detail.target_end)
        if (
            sc.shift_days is not None
            and sc.window_start is None
            and sc.window_end is None
        ):
            delta = timedelta(days=sc.shift_days)
            ws, we = ws + delta, we + delta
        if sc.extend_days is not None:
            we = we + timedelta(days=sc.extend_days)
        if sid in seen_sids:
            up_stages = [u for u in up_stages if u.id != sid]
        seen_sids.add(sid)
        up_stages.append(
            queries.StageUpsertInput(
                id=sid,
                title=sc.title or (ex_s.title if ex_s else "新阶段"),
                stage_goal=(
                    sc.stage_goal
                    if sc.stage_goal is not None
                    else (ex_s.stage_goal if ex_s else "")
                ),
                window_start=ws,
                window_end=we,
                sort_order=ex_s.sort_order if ex_s else len(stages) + len(up_stages),
            )
        )
    st_win = {u.id: (u.window_start, u.window_end) for u in up_stages if u.id}
    up_works: list[queries.WorkUpsertInput] = []
    req_cands: dict[UUID, tuple[UUID | None, bool | None, bool]] = {}
    new_auto: set[UUID] = set()
    seen_wids: set[UUID] = set()
    for wc in b.upsert_works:
        ex_w = w_by_id.get(wc.id) if wc.id is not None else None
        st_ref = resolve_stage(wc.stage_id, wc.stage_index)
        if ex_w is not None:
            wid = ex_w.id
            up_item = _work_upsert(
                ex_w,
                parent_work_id=st_ref.id
                if st_ref and st_ref.id
                else ex_w.parent_work_id,
                title=wc.title or ex_w.title,
                window_start=wc.window_start or ex_w.window_start,
                window_end=wc.window_end or ex_w.window_end,
                allocation_percent=wc.allocation_percent
                or ex_w.allocation_percent
                or 20,
                required_capabilities=(
                    [r.model_dump() for r in wc.required_capabilities]
                    if wc.required_capabilities is not None
                    else list(ex_w.required_capabilities)
                ),
            )
        else:
            wid = wc.id or uuid4()
            if st_ref is None and stages:
                st_ref = stages[-1]
            pwid = st_ref.id if st_ref else None
            dw = st_win.get(pwid) if pwid else None
            up_item = queries.WorkUpsertInput(
                id=wid,
                parent_work_id=pwid,
                title=wc.title or "新工作",
                deliverable="",
                window_start=wc.window_start
                or (
                    dw[0]
                    if dw
                    else (st_ref.window_start if st_ref else detail.target_start)
                ),
                window_end=wc.window_end
                or (
                    dw[1]
                    if dw
                    else (st_ref.window_end if st_ref else detail.target_end)
                ),
                sort_order=len(works) + len(up_works),
                allocation_percent=wc.allocation_percent or 20,
                required_capabilities=[
                    r.model_dump() for r in (wc.required_capabilities or [])
                ],
            )
            if wc.auto_assign and wc.candidate_id is None and not wc.clear_candidate:
                new_auto.add(wid)
        if (
            wid in new_auto
            or wc.clear_candidate
            or wc.candidate_id is not None
            or wc.mentor_checked is not None
        ):
            req_cands[wid] = (wc.candidate_id, wc.mentor_checked, wc.clear_candidate)
        if wid in seen_wids:
            up_works = [u for u in up_works if u.id != wid]
        seen_wids.add(wid)
        up_works.append(up_item)

    patch_raw: dict[str, Any] = {
        "expected_revision": detail.revision,
        "extend_project_dates": b.extend_project_dates,
        "upsert_stages": [
            s.model_dump(mode="python", exclude_unset=True) for s in up_stages
        ],
        "delete_stage_ids": b.delete_stage_ids,
        "upsert_works": [
            u.model_dump(mode="python", exclude_unset=True) for u in up_works
        ],
        "delete_work_ids": b.delete_work_ids,
    }
    if b.title is not None:
        patch_raw["title"] = b.title
    if b.target_start is not None:
        patch_raw["target_start"] = b.target_start
    if b.target_end is not None:
        patch_raw["target_end"] = b.target_end
    patch_in = queries.GoalPatchInput.model_validate(patch_raw)
    read_ids: set[str] = set()
    with db.begin_nested() as sp:
        after_detail = queries.update_goal(p, db, b.goal_id, patch_in)
        if req_cands:
            updated_works = list(patch_in.upsert_works)
            changed = False
            for idx, u in enumerate(updated_works):
                if u.id is None or u.id not in req_cands:
                    continue
                cid_req, m_chk, clr = req_cands[u.id]
                if clr:
                    updated_works[idx] = queries.WorkUpsertInput.model_validate(
                        {
                            **u.model_dump(exclude_unset=True),
                            "draft_spec_patch": _cand_spec_patch(None),
                        }
                    )
                    changed = True
                    continue
                cands = queries.list_work_candidates(p, db, b.goal_id, u.id)
                read_ids.update(str(c.employee_id) for c in cands.candidates)
                if cid_req is not None or u.id in new_auto:
                    if (chosen := _pick_cand(cands, cid_req)) is not None:
                        mc = True if m_chk is None else m_chk
                        updated_works[idx] = queries.WorkUpsertInput.model_validate(
                            {
                                **u.model_dump(exclude_unset=True),
                                "draft_spec_patch": _cand_spec_patch(
                                    chosen, mentor_checked=mc
                                ),
                            }
                        )
                        changed = True
                elif m_chk is not None:
                    updated_works[idx] = queries.WorkUpsertInput.model_validate(
                        {
                            **u.model_dump(exclude_unset=True),
                            "draft_spec_patch": {"mentor_checked": m_chk},
                        }
                    )
                    changed = True
            if changed:
                patch_in = queries.GoalPatchInput.model_validate(
                    {
                        **patch_in.model_dump(exclude_unset=True),
                        "upsert_works": [
                            w.model_dump(exclude_unset=True) for w in updated_works
                        ],
                    }
                )
                after_detail = queries.update_goal(
                    p,
                    db,
                    b.goal_id,
                    patch_in.model_copy(
                        update={"expected_revision": after_detail.revision}
                    ),
                )
        sp.rollback()

    after_s = {st.id: st for st in after_detail.stages if st.id is not None}
    after_w = {w.id: w for w in after_detail.works if not w.is_stage}
    old_st_titles = {k: v.title for k, v in st_by_id.items()}
    new_st_titles = {k: v.title for k, v in after_s.items()}
    old_wk_st = {
        wid: old_st_titles[sid]
        for wid, sid in _stage_of_map(detail).items()
        if sid in old_st_titles
    }
    new_wk_st = {
        wid: new_st_titles[sid]
        for wid, sid in _stage_of_map(after_detail).items()
        if sid in new_st_titles
    }
    diffs: list[s.PlanDiffItem] = []
    affected: list[str] = []

    def add_people(names: list[str]) -> None:
        for nm in names:
            if nm not in affected:
                affected.append(nm)

    def _work_diff(
        label: str,
        ct: Literal["added", "updated", "removed"],
        ow_i: queries.GoalWorkOut | None,
        nw_i: queries.GoalWorkOut | None,
    ) -> s.PlanDiffItem:
        bst_t = old_wk_st.get(ow_i.id) if ow_i else None
        ast_t = new_wk_st.get(nw_i.id) if nw_i else None
        bst, bcn, bmn = _work_spec_info(ow_i) if ow_i else (None, None, None)
        ast, a_name, amn = _work_spec_info(nw_i) if nw_i else (None, None, None)
        return s.PlanDiffItem(
            label=label,
            before=_work_summary(ow_i, old_wk_st) if ow_i else "无",
            after=_work_summary(nw_i, new_wk_st) if nw_i else "移除",
            work_id=nw_i.id if nw_i else None,
            kind="work",
            change_type=ct,
            stage_title=ast_t or bst_t,
            before_stage_title=bst_t,
            after_stage_title=ast_t,
            before_title=ow_i.title if ow_i else None,
            after_title=nw_i.title if nw_i else None,
            before_window=f"{ow_i.window_start}→{ow_i.window_end}" if ow_i else None,
            after_window=f"{nw_i.window_start}→{nw_i.window_end}" if nw_i else None,
            before_assignee_state=bst,
            after_assignee_state=ast,
            before_assignee_name=bcn,
            after_assignee_name=a_name,
            before_mentor_name=bmn,
            after_mentor_name=amn,
            before_allocation_percent=ow_i.allocation_percent if ow_i else None,
            after_allocation_percent=nw_i.allocation_percent if nw_i else None,
        )

    if after_detail.title != detail.title:
        diffs.append(
            s.PlanDiffItem(
                label=tr("项目名称"),
                before=detail.title,
                after=after_detail.title,
                kind="project_title",
                change_type="updated",
            )
        )
    if (after_detail.target_start, after_detail.target_end) != (
        detail.target_start,
        detail.target_end,
    ):
        bw = f"{detail.target_start} → {detail.target_end}"
        aw = f"{after_detail.target_start} → {after_detail.target_end}"
        diffs.append(
            s.PlanDiffItem(
                label=tr("项目时间"),
                before=bw,
                after=aw,
                kind="project_dates",
                change_type="updated",
                before_window=bw,
                after_window=aw,
            )
        )

    def _stage_diff(
        label: str,
        ct: Literal["added", "updated", "removed"],
        os_i: queries.GoalStageOut | None,
        ns_i: queries.GoalStageOut | None,
    ) -> s.PlanDiffItem:
        return s.PlanDiffItem(
            label=label,
            before=_stage_summary(os_i) if os_i else "无",
            after=_stage_summary(ns_i) if ns_i else "移除",
            kind="stage",
            change_type=ct,
            before_title=os_i.title if os_i else None,
            after_title=ns_i.title if ns_i else None,
            before_window=f"{os_i.window_start} → {os_i.window_end}" if os_i else None,
            after_window=f"{ns_i.window_start} → {ns_i.window_end}" if ns_i else None,
            before_stage_goal=(os_i.stage_goal or None) if os_i else None,
            after_stage_goal=(ns_i.stage_goal or None) if ns_i else None,
        )

    for sid, ns in after_s.items():
        if (os := st_by_id.get(sid)) is None:
            diffs.append(_stage_diff(ns.title, "added", None, ns))
        elif (os.title, os.stage_goal, os.window_start, os.window_end) != (
            ns.title,
            ns.stage_goal,
            ns.window_start,
            ns.window_end,
        ):
            diffs.append(_stage_diff(ns.title, "updated", os, ns))
    for sid, os in st_by_id.items():
        if sid not in after_s:
            diffs.append(_stage_diff(os.title, "removed", os, None))

    highlighted: list[str] = []
    target_wid: UUID | None = None
    for wid, nw in after_w.items():
        ow = w_by_id.get(wid)
        if (
            ow is None
            or _work_summary(ow, old_wk_st) != _work_summary(nw, new_wk_st)
            or ow.title != nw.title
        ):
            highlighted.append(str(wid))
            target_wid = target_wid or wid
            add_people(
                (_visible_people_in_work(ow) if ow else [])
                + _visible_people_in_work(nw)
            )
            diffs.append(_work_diff(nw.title, "updated" if ow else "added", ow, nw))
    for wid, ow in w_by_id.items():
        if wid not in after_w:
            add_people(_visible_people_in_work(ow))
            diffs.append(_work_diff(ow.title, "removed", ow, None))
    if not diffs:
        diffs.append(
            s.PlanDiffItem(label=detail.title, before=detail.title, after=b.summary)
        )
    if on_read is not None:
        on_read(read_ids)
    card = s.PlanChangeCard(
        goal_id=b.goal_id,
        title=detail.title,
        diffs=diffs,
        before_start_date=detail.target_start
        if after_detail.target_start != detail.target_start
        else None,
        after_start_date=after_detail.target_start
        if after_detail.target_start != detail.target_start
        else None,
        before_end_date=detail.target_end
        if after_detail.target_end != detail.target_end
        else None,
        after_end_date=after_detail.target_end
        if after_detail.target_end != detail.target_end
        else None,
        affected_people=affected,
        target_work_id=target_wid,
    )
    card._plan_patch_payload = {
        "goal_id": str(b.goal_id),
        "patch": cast(JsonValue, patch_in.model_dump(mode="json", exclude_unset=True)),
        "highlighted_work_ids": cast(JsonValue, highlighted),
    }
    cards.append(card)
    return {
        "card_id": str(card.card_id),
        "status": "pending",
        "diffs": [d.model_dump(mode="json") for d in diffs],
        "message": tr("已生成改动确认卡，请点击确认后写入草稿。"),
    }


def _weeks_in_range(ws: date, we: date) -> list[date]:
    cur = ws - timedelta(days=ws.weekday())
    end = we - timedelta(days=we.weekday())
    out: list[date] = []
    while cur <= end:
        out.append(cur)
        cur += timedelta(days=7)
    return out


def _stage_of_map(detail: Any) -> dict[UUID, UUID]:
    stages = [st for st in detail.stages if st.id is not None]
    st_ids = {st.id for st in stages if st.id is not None}
    parent_map = {
        w.id: w.parent_work_id
        for w in detail.works
        if not getattr(w, "is_stage", False)
    }
    res: dict[UUID, UUID] = {}
    for wid in parent_map:
        cur: UUID | None = wid
        seen: set[UUID] = set()
        while cur is not None and cur not in seen:
            if cur in st_ids:
                res[wid] = cur
                break
            seen.add(cur)
            cur = parent_map.get(cur)
    return res


def _fastest_stage_windows(detail: Any) -> dict[UUID, tuple[date, date]]:
    stages = [st for st in detail.stages if st.id is not None]
    w_to_st = _stage_of_map(detail)
    deps: dict[UUID, list[tuple[UUID, cm.DependencyKind | None]]] = defaultdict(list)
    for rel in detail.relations:
        if rel.relation_kind != cm.RelationKind.WORK_DEPENDENCY:
            continue
        ss = w_to_st.get(rel.source_work_id) if rel.source_work_id else None
        ts = w_to_st.get(rel.target_work_id) if rel.target_work_id else None
        if ss and ts and ss != ts:
            deps[ts].append((ss, rel.dependency_kind))
    out: dict[UUID, tuple[date, date]] = {}
    visiting: set[UUID] = set()
    st_map = {st.id: st for st in stages if st.id is not None}

    def solve(sid: UUID) -> tuple[date, date]:
        if sid in out:
            return out[sid]
        st = st_map[sid]
        dur = max(0, (st.window_end - st.window_start).days)
        if sid in visiting or not deps.get(sid):
            out[sid] = (detail.target_start, detail.target_start + timedelta(days=dur))
            return out[sid]
        visiting.add(sid)
        starts = [detail.target_start]
        for psid, kind in deps[sid]:
            if psid in st_map:
                ps, pe = solve(psid)
                starts.append(
                    ps
                    if kind == cm.DependencyKind.START_TO_START
                    else pe + timedelta(days=1)
                )
        visiting.discard(sid)
        ns = max(starts)
        out[sid] = (ns, ns + timedelta(days=dur))
        return out[sid]

    for st in stages:
        if st.id is not None:
            solve(st.id)
    return out


def _pick_compare_cand(
    key: Literal["fastest", "balanced", "mentoring"],
    cands: list[queries.WorkCandidateOut],
    hint_pid: UUID | None,
    weekly_booked: dict[UUID, dict[date, int]],
    ws: date,
    we: date,
) -> queries.WorkCandidateOut | None:
    wks = _weeks_in_range(ws, we)

    def ok(
        c: queries.WorkCandidateOut,
        max_cap: int,
        *,
        require_daily: bool,
        mentor_only: bool,
    ) -> bool:
        if (
            c.blocked_over_100
            or c.availability_unknown
            or c.projected_load_percent is None
        ):
            return False
        if require_daily and c.needs_sprint_quota:
            return False
        if mentor_only and c.default_mentor is None:
            return False
        extra = max((weekly_booked[c.employee_id].get(wk, 0) for wk in wks), default=0)
        return c.projected_load_percent + extra <= max_cap

    max_cap = 70 if key == "balanced" else 100
    req_daily = key == "balanced"
    if hint_pid is not None:
        if hit := next(
            (
                c
                for c in cands
                if c.employee_id == hint_pid
                and ok(c, max_cap, require_daily=req_daily, mentor_only=False)
            ),
            None,
        ):
            return hit
    if key == "mentoring":
        if hit := next(
            (c for c in cands if ok(c, 100, require_daily=False, mentor_only=True)),
            None,
        ):
            return hit
    return next(
        (
            c
            for c in cands
            if ok(c, max_cap, require_daily=req_daily, mentor_only=False)
        ),
        None,
    )


def _compare_plan_schedules(
    db: Session,
    p: Principal,
    session: BotSession,
    b: ComparePlanSchedulesInput,
    cards: list[s.Message],
    on_read: Callable[[set[str]], None] | None,
) -> JsonValue:
    detail = _check_session_goal(db, p, session, b.goal_id)
    leaf_works = [w for w in detail.works if not w.is_stage]
    if not leaf_works:
        raise HTTPException(422, tr("当前计划暂无工作项，请先添加工作后再对比排法"))

    read_ids: set[str] = set()
    strategies: tuple[tuple[Literal["fastest", "balanced", "mentoring"], str], ...] = (
        ("fastest", tr("最快交付")),
        ("balanced", tr("不让人超负荷")),
        ("mentoring", tr("多带新人")),
    )
    solver_hints: dict[str, tuple[dict[UUID, UUID], dict[UUID, tuple[date, date]]]] = {}
    for skey, allow_el, max_dw in (("fastest", True, 0), ("balanced", False, 8)):
        try:
            sol = collab_tools._solve_schedule(
                db,
                p,
                collab_tools.SolveScheduleInput(
                    goal_id=b.goal_id, allow_elastic=allow_el, max_delay_weeks=max_dw
                ),
                None,
            )
            a_hints: dict[UUID, UUID] = {}
            s_hints: dict[UUID, tuple[date, date]] = {}
            if isinstance(sol, dict):
                if isinstance(raw_a := sol.get("assignments"), list):
                    a_hints = {
                        UUID(str(a["work_id"])): UUID(str(a["person_id"]))
                        for a in raw_a
                        if isinstance(a, dict)
                        and not a.get("person_redacted")
                        and a.get("work_id")
                        and a.get("person_id")
                    }
                if isinstance(raw_sh := sol.get("work_shifts"), list):
                    for sh in raw_sh:
                        if (
                            isinstance(sh, dict)
                            and sh.get("work_id")
                            and sh.get("new_window_start")
                            and sh.get("new_window_end")
                        ):
                            s_hints[UUID(str(sh["work_id"]))] = (
                                date.fromisoformat(str(sh["new_window_start"])),
                                date.fromisoformat(str(sh["new_window_end"])),
                            )
            solver_hints[skey] = (a_hints, s_hints)
        except HTTPException, ValueError:
            pass

    fast_st_win = _fastest_stage_windows(detail)
    work_st_map = _stage_of_map(detail)
    options: list[s.PlanCompareOption] = []
    payload_options: dict[str, JsonValue] = {}
    highlighted_ids = [str(w.id) for w in leaf_works]

    for key, label in strategies:
        a_hints, w_shifts = solver_hints.get(key, ({}, {}))
        st_wins: dict[UUID, tuple[date, date]] = {}
        up_stages: list[queries.StageUpsertInput] = []
        for st in detail.stages:
            if st.id is None:
                continue
            if key == "fastest":
                ns, ne = fast_st_win.get(st.id, (st.window_start, st.window_end))
            elif key == "balanced":
                ns, ne = st.window_start, st.window_end + timedelta(days=7)
            else:
                ns, ne = st.window_start, st.window_end
            for cw in leaf_works:
                if work_st_map.get(cw.id) == st.id and cw.id in w_shifts:
                    sws, swe = w_shifts[cw.id]
                    ns, ne = min(ns, sws), max(ne, swe)
            st_wins[st.id] = (ns, ne)
            up_stages.append(
                queries.StageUpsertInput(
                    id=st.id,
                    title=st.title,
                    stage_goal=st.stage_goal,
                    window_start=ns,
                    window_end=ne,
                    sort_order=st.sort_order,
                )
            )

        with db.begin_nested() as sp:
            win_works = [
                _work_upsert(
                    w,
                    window_start=w_shifts[w.id][0]
                    if w.id in w_shifts
                    else (
                        st_wins[work_st_map[w.id]][0]
                        if work_st_map.get(w.id) in st_wins
                        else w.window_start
                    ),
                    window_end=w_shifts[w.id][1]
                    if w.id in w_shifts
                    else (
                        st_wins[work_st_map[w.id]][1]
                        if work_st_map.get(w.id) in st_wins
                        else w.window_end
                    ),
                    **(
                        {}
                        if isinstance(w.draft_spec, dict)
                        and w.draft_spec.get("person_redacted")
                        else {"draft_spec_patch": _cand_spec_patch(None)}
                    ),
                )
                for w in leaf_works
            ]
            target_end_ov = (
                max(ne for _, ne in st_wins.values()) if st_wins else detail.target_end
            )
            win_patch = queries.GoalPatchInput(
                target_start=detail.target_start,
                target_end=target_end_ov,
                expected_revision=detail.revision,
                extend_project_dates=True,
                upsert_stages=up_stages,
                upsert_works=win_works,
            )
            mid_detail = queries.update_goal(p, db, b.goal_id, win_patch)
            mid_w = [w for w in mid_detail.works if not w.is_stage]
            weekly_booked: dict[UUID, dict[date, int]] = defaultdict(
                lambda: defaultdict(int)
            )
            final_works: list[queries.WorkUpsertInput] = []
            max_cap = 70 if key == "balanced" else 100
            for w in mid_w:
                cs = queries.list_work_candidates(p, db, b.goal_id, w.id)
                read_ids.update(str(c.employee_id) for c in cs.candidates)
                chosen = _pick_compare_cand(
                    key,
                    list(cs.candidates),
                    a_hints.get(w.id),
                    weekly_booked,
                    w.window_start,
                    w.window_end,
                )
                alloc = w.allocation_percent or 20
                wks = _weeks_in_range(w.window_start, w.window_end)
                if chosen is not None:
                    for wk in wks:
                        weekly_booked[chosen.employee_id][wk] += alloc
                    pre_mentors: dict[UUID, int] = {}
                    for e_id, e_pct, _, _, e_role in queries._work_role_entries(
                        cast(cm.CollabWork, w)
                    ):
                        if e_role == "mentor":
                            pre_mentors[e_id] = max(pre_mentors.get(e_id, 0), e_pct)
                    mentor_ok = chosen.default_mentor is not None
                    if mentor_ok and chosen.default_mentor is not None:
                        mid = chosen.default_mentor.mentor_employee_id
                        mpct = round(
                            (chosen.default_mentor.mentor_days_per_week or 0.5) * 20
                        )
                        extra_m = max(0, mpct - pre_mentors.get(mid, 0))
                        if (
                            extra_m
                            and max(
                                (weekly_booked[mid].get(wk, 0) for wk in wks), default=0
                            )
                            + extra_m
                            > max_cap
                        ):
                            mentor_ok = False
                        elif extra_m:
                            for wk in wks:
                                weekly_booked[mid][wk] += extra_m
                    sp_patch: dict[str, JsonValue] | None = _cand_spec_patch(
                        chosen, mentor_checked=mentor_ok
                    )
                elif not (
                    isinstance(w.draft_spec, dict)
                    and w.draft_spec.get("person_redacted")
                ):
                    sp_patch = _cand_spec_patch(None)
                else:
                    sp_patch = None
                final_works.append(
                    _work_upsert(
                        w,
                        **(
                            {"draft_spec_patch": sp_patch}
                            if sp_patch is not None
                            else {}
                        ),
                    )
                )

            def _apply_and_assess(
                fw: list[queries.WorkUpsertInput],
                exp_rev: int,
                t_end: date = target_end_ov,
                stages_arg: list[queries.StageUpsertInput] = up_stages,
            ) -> tuple[
                queries.GoalPatchInput, queries.GoalDetail, queries.AvailablePeopleOut
            ]:
                ap = queries.GoalPatchInput(
                    target_start=detail.target_start,
                    target_end=t_end,
                    expected_revision=detail.revision,
                    extend_project_dates=True,
                    upsert_stages=stages_arg,
                    upsert_works=fw,
                )
                upd = queries.update_goal(
                    p,
                    db,
                    b.goal_id,
                    ap.model_copy(update={"expected_revision": exp_rev}),
                )
                av = queries.list_available_people(p, db, b.goal_id)
                return ap, upd, av

            def _over(
                wa: queries.WorkDraftAssessmentOut,
                opt_key: Literal["fastest", "balanced", "mentoring"] = key,
            ) -> bool:
                pk = (
                    wa.participant_peak_load_percent
                    if wa.participant_peak_load_percent is not None
                    else wa.projected_load_percent
                )
                if wa.blocked_over_100:
                    return True
                return opt_key == "balanced" and (
                    wa.needs_sprint_quota
                    or wa.availability_unknown
                    or wa.participant_availability_unknown
                    or (pk is not None and pk > 70)
                )

            apply_patch, updated, avail = _apply_and_assess(
                final_works, mid_detail.revision
            )
            steps_strip: list[
                tuple[
                    Callable[[queries.GoalWorkOut], bool],
                    Callable[[queries.WorkUpsertInput], dict[str, JsonValue]],
                ]
            ] = [
                (
                    lambda c: (
                        isinstance(c.draft_spec, dict)
                        and c.draft_spec.get("mentor_checked") is True
                    ),
                    lambda fw_i: {
                        **(fw_i.draft_spec_patch or {}),
                        **_CLEAR_MENTOR,
                        "mentor_checked": False,
                    },
                ),
            ]
            if key == "balanced":
                steps_strip.append(
                    (
                        lambda c: (
                            not (
                                isinstance(c.draft_spec, dict)
                                and c.draft_spec.get("person_redacted")
                            )
                        ),
                        lambda _fw_i: _cand_spec_patch(None),
                    )
                )
            for match_fn, patch_fn in steps_strip:
                bad = {wid for wid, wa in avail.work_assessments.items() if _over(wa)}
                if not bad:
                    break
                w_map = {w.id: w for w in updated.works if not w.is_stage}
                next_fw, chg = [], False
                for fw_item in final_works:
                    cur = w_map.get(fw_item.id) if fw_item.id else None
                    if fw_item.id in bad and cur is not None and match_fn(cur):
                        chg = True
                        next_fw.append(
                            queries.WorkUpsertInput.model_validate(
                                {
                                    **fw_item.model_dump(exclude_unset=True),
                                    "draft_spec_patch": patch_fn(fw_item),
                                }
                            )
                        )
                    else:
                        next_fw.append(fw_item)
                if chg:
                    final_works = next_fw
                    apply_patch, updated, avail = _apply_and_assess(
                        final_works, updated.revision
                    )
            sp.rollback()

        dur_days = (updated.target_end - updated.target_start).days + 1
        loads = [
            pk
            for a in avail.work_assessments.values()
            if (
                pk := (
                    a.participant_peak_load_percent
                    if a.participant_peak_load_percent is not None
                    else a.projected_load_percent
                )
            )
            is not None
        ]
        peak = max(loads) if loads else None
        mentor_cnt = sum(
            1
            for w in updated.works
            if not w.is_stage and _work_spec_info(w)[2] is not None
        )
        unassigned = sum(
            1
            for w in updated.works
            if not w.is_stage and _work_spec_info(w)[0] == "unassigned"
        )
        diffs: list[str] = []
        work_diffs: list[s.PlanCompareWorkDiff] = []
        for w in (x for x in updated.works if not x.is_stage):
            ast, a_name, amn = _work_spec_info(w)
            work_diffs.append(
                s.PlanCompareWorkDiff(
                    work_title=w.title,
                    window_start=w.window_start,
                    window_end=w.window_end,
                    assignee_state=ast,
                    assignee_name=a_name,
                    mentor_name=amn,
                )
            )
            who = a_name or ("已隐藏成员" if ast == "redacted" else "待指派")
            m_txt = f"（{amn}带）" if amn else ""
            diffs.append(f"{w.title}（{w.window_start}→{w.window_end}）：{who}{m_txt}")
        peak_lbl = f"{peak}%" if peak is not None else tr("未知")
        options.append(
            s.PlanCompareOption(
                key=key,
                label=label,
                duration_days=dur_days,
                peak_load_percent=peak,
                mentor_pair_count=mentor_cnt,
                unassigned_count=unassigned,
                summary=f"{tr('工期')} {dur_days} {tr('天')} · {tr('峰值负荷')} {peak_lbl} · {tr('带教')} {mentor_cnt} · {tr('待指派')} {unassigned}",
                differences=diffs[:4],
                work_diffs=work_diffs[:4],
            )
        )
        payload_options[key] = cast(
            JsonValue, apply_patch.model_dump(mode="json", exclude_unset=True)
        )

    if on_read is not None:
        on_read(read_ids)
    card = s.PlanCompareCard(goal_id=b.goal_id, title=detail.title, options=options)
    card._plan_patch_payload = {
        "goal_id": str(b.goal_id),
        "options": payload_options,
        "highlighted_work_ids": cast(JsonValue, highlighted_ids),
    }
    cards.append(card)
    return {
        "card_id": str(card.card_id),
        "options": [o.model_dump(mode="json") for o in options],
        "message": tr("已生成三种排法对比卡，请选择一种并点击确认应用。"),
    }


def call_plan_canvas_ai(
    db: Session,
    p: Principal,
    session: BotSession,
    arguments: dict[str, JsonValue],
    *,
    cards: list[s.Message],
    on_read: Callable[[set[str]], None] | None = None,
    turn_scope: Mapping[str, JsonValue] | None = None,
) -> JsonValue:
    """Execute web-only plan drafting, partial diff proposal, or 3-way schedule comparison."""
    if session.channel != "web":
        raise HTTPException(
            403, tr("计划起草与局部修改确认仅限网页端操作，请前往网页处理。")
        )
    from pydantic import TypeAdapter

    body: DraftStagedPlanInput | ProposePlanChangesInput | ComparePlanSchedulesInput = (
        TypeAdapter(PlanCanvasAiInput).validate_python(arguments)
    )
    if isinstance(body, DraftStagedPlanInput):
        return _draft_staged_plan(db, p, session, body, cards, on_read, turn_scope)
    if isinstance(body, ProposePlanChangesInput):
        return _propose_plan_changes(db, p, session, body, cards, on_read)
    return _compare_plan_schedules(db, p, session, body, cards, on_read)
