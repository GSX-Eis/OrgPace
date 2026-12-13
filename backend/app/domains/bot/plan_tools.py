"""Web-only AI tools for staged plan drafting, diff confirmation, and 3-way schedule comparison."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from datetime import date, timedelta
from typing import Annotated, Literal, cast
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
from app.domains.collab import models as cm
from app.domains.collab import queries
from app.i18n import tr


def _parse_iso_date(value: object) -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, str) and len(value) == 10:
        return date.fromisoformat(value)
    raise ValueError("YYYY-MM-DD")


IsoDate = Annotated[date, BeforeValidator(_parse_iso_date)]
_NonEmptyStr = Annotated[str, Field(min_length=1, max_length=200)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlanCapReq(_Strict):
    key: _NonEmptyStr
    minimum_level: str = "L1"
    required: StrictBool = True


class DraftWorkInput(_Strict):
    title: _NonEmptyStr
    deliverable: str = ""
    window_start: IsoDate
    window_end: IsoDate
    allocation_percent: int = Field(default=20, strict=True, ge=1, le=100)
    required_capabilities: list[PlanCapReq] = Field(default_factory=list)
    assignee_id: UUID | None = None
    mentor_checked: StrictBool = True


class DraftStageInput(_Strict):
    title: _NonEmptyStr
    stage_goal: str = ""
    window_start: IsoDate
    window_end: IsoDate
    works: list[DraftWorkInput] = Field(default_factory=list)


class DraftStagedPlanInput(_Strict):
    action: Literal["draft_staged_plan"]
    title: _NonEmptyStr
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
    auto_assign: StrictBool = True
    mentor_checked: StrictBool | None = None
    required_capabilities: list[PlanCapReq] | None = None


class ProposePlanChangesInput(_Strict):
    action: Literal["propose_plan_changes"]
    goal_id: UUID
    summary: _NonEmptyStr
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
        return "待定"
    if pct == 10:
        return "每周半天"
    days = round(pct / 20, 1)
    return f"每周 {int(days) if days.is_integer() else days} 天"


def _cand_draft_spec(
    c: queries.WorkCandidateOut,
    *,
    mentor_checked: bool = True,
    prev: dict[str, JsonValue] | None = None,
) -> dict[str, JsonValue]:
    spec = {
        k: v
        for k, v in (prev or {}).items()
        if k
        not in {
            "mentor_employee_id",
            "mentor_name",
            "mentor_days_per_week",
            "mentor_checked",
            "sprint_quota_confirmed",
        }
    }
    spec["candidate_id"] = str(c.employee_id)
    spec["candidate_name"] = c.display_name
    if mentor_checked and c.default_mentor is not None:
        spec["mentor_employee_id"] = str(c.default_mentor.mentor_employee_id)
        spec["mentor_name"] = c.default_mentor.mentor_name
        spec["mentor_days_per_week"] = c.default_mentor.mentor_days_per_week
        spec["mentor_checked"] = True
    elif not mentor_checked:
        spec["mentor_checked"] = False
    return spec


def _pick_candidate(
    cands: queries.WorkCandidatesOut, assignee_id: UUID | None
) -> queries.WorkCandidateOut | None:
    if assignee_id is not None:
        hit = next((c for c in cands.candidates if c.employee_id == assignee_id), None)
        if hit is not None:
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
    proj_start = min(b.target_start, *(st.window_start for st in b.stages))
    proj_end = max(b.target_end, *(st.window_end for st in b.stages))
    goal_sum = queries.create_goal(
        p,
        db,
        queries.GoalCreateInput(
            title=b.title,
            description=b.description,
            target_start=proj_start,
            target_end=proj_end,
            context_department_id=b.context_department_id,
            origin="bot",
        ),
    )
    work_pairs: list[tuple[cm.CollabWork, DraftWorkInput]] = []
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
            work_pairs.append((w_row, w))
    db.flush()
    read_ids: set[str] = set()
    for w_row, w_in in work_pairs:
        cands = queries.list_work_candidates(p, db, goal_sum.id, w_row.id)
        read_ids.update(str(c.employee_id) for c in cands.candidates)
        if chosen := _pick_candidate(cands, w_in.assignee_id):
            w_row.draft_spec = _cand_draft_spec(
                chosen, mentor_checked=w_in.mentor_checked
            )
            if chosen.default_mentor is not None:
                read_ids.add(str(chosen.default_mentor.mentor_employee_id))
            db.add(w_row)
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
                s.CardField(label=tr("项目时间"), value=f"{proj_start} → {proj_end}"),
                s.CardField(
                    label=tr("阶段与工作"),
                    value=f"{len(b.stages)} 个阶段，{len(work_pairs)} 项工作",
                ),
            ],
            link=link,
        )
    )
    return {
        "goal_id": str(goal_sum.id),
        "title": goal_sum.title,
        "target_start": str(proj_start),
        "target_end": str(proj_end),
        "stage_count": len(b.stages),
        "work_count": len(work_pairs),
        "detail_url": link,
    }


def _check_session_goal(
    db: Session, p: Principal, session: BotSession, goal_id: UUID
) -> queries.GoalDetail:
    if session.goal_id is not None and session.goal_id != goal_id:
        raise HTTPException(403, tr("会话与当前计划不匹配"))
    detail = queries.require_goal_plan_access(p, db, goal_id)
    if detail.status != cm.GoalStatus.DRAFT:
        raise HTTPException(409, tr("仅草稿计划支持通过侧边 AI 修改"))
    return detail


def _work_upsert(w: queries.GoalWorkOut, **over: object) -> queries.WorkUpsertInput:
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
        "draft_spec": w.draft_spec,
        **over,
    }
    return queries.WorkUpsertInput.model_validate(data)


def _work_summary(w: queries.GoalWorkOut) -> str:
    sp = w.draft_spec or {}
    who = sp.get("candidate_name") or (
        "已隐藏成员" if sp.get("person_redacted") else "待指派"
    )
    return f"{w.title}（{who}，{_days_label(w.allocation_percent)}）"


def _propose_plan_changes(
    db: Session,
    p: Principal,
    session: BotSession,
    b: ProposePlanChangesInput,
    cards: list[s.Message],
    on_read: Callable[[set[str]], None] | None,
) -> JsonValue:
    detail = _check_session_goal(db, p, session, b.goal_id)
    stages = list(detail.stages)
    works = [w for w in detail.works if not w.is_stage]
    st_by_id = {s_row.id: s_row for s_row in stages if s_row.id is not None}
    w_by_id = {w.id: w for w in works}

    def resolve_stage(
        sid: UUID | None, sidx: int | None
    ) -> queries.GoalStageOut | None:
        if sid is not None and sid in st_by_id:
            return st_by_id[sid]
        if sidx is not None and 1 <= sidx <= len(stages):
            return stages[sidx - 1]
        return None

    up_stages: list[queries.StageUpsertInput] = []
    up_works: list[queries.WorkUpsertInput] = []
    seen_wids: set[UUID] = set()
    req_cands: dict[UUID, tuple[UUID | None, bool | None]] = {}
    for sc_in in b.upsert_stages:
        ex_st = resolve_stage(sc_in.id, sc_in.stage_index)
        if ex_st is not None and ex_st.id is not None:
            ws = sc_in.window_start or ex_st.window_start
            we = sc_in.window_end or (
                ex_st.window_end + timedelta(days=sc_in.extend_days)
                if sc_in.extend_days
                else ex_st.window_end
            )
            up_stages.append(
                queries.StageUpsertInput(
                    id=ex_st.id,
                    title=sc_in.title or ex_st.title,
                    stage_goal=sc_in.stage_goal
                    if sc_in.stage_goal is not None
                    else ex_st.stage_goal,
                    window_start=ws,
                    window_end=we,
                    sort_order=ex_st.sort_order,
                )
            )
            if sc_in.extend_days and we != ex_st.window_end:
                for w in works:
                    if (
                        w.parent_work_id == ex_st.id
                        and w.window_end == ex_st.window_end
                    ):
                        seen_wids.add(w.id)
                        up_works.append(_work_upsert(w, window_end=we))
        else:
            ws = sc_in.window_start or detail.target_start
            we = sc_in.window_end or detail.target_end
            up_stages.append(
                queries.StageUpsertInput(
                    id=sc_in.id or uuid4(),
                    title=(sc_in.title or f"阶段 {len(stages) + 1}").strip(),
                    stage_goal=sc_in.stage_goal or "",
                    window_start=ws,
                    window_end=we,
                    sort_order=len(stages) + len(up_stages),
                )
            )

    new_auto_wids: set[UUID] = set()
    for wc_in in b.upsert_works:
        ex_w = w_by_id.get(wc_in.id) if wc_in.id is not None else None
        st_ref = resolve_stage(wc_in.stage_id, wc_in.stage_index)
        if ex_w is not None:
            wid = ex_w.id
            up_item = _work_upsert(
                ex_w,
                parent_work_id=st_ref.id
                if st_ref and st_ref.id
                else ex_w.parent_work_id,
                title=wc_in.title or ex_w.title,
                window_start=wc_in.window_start or ex_w.window_start,
                window_end=wc_in.window_end or ex_w.window_end,
                allocation_percent=wc_in.allocation_percent
                or ex_w.allocation_percent
                or 20,
                required_capabilities=(
                    [r.model_dump() for r in wc_in.required_capabilities]
                    if wc_in.required_capabilities is not None
                    else list(ex_w.required_capabilities)
                ),
            )
        else:
            wid = wc_in.id or uuid4()
            if st_ref is None and stages:
                st_ref = stages[-1]
            up_item = queries.WorkUpsertInput(
                id=wid,
                parent_work_id=st_ref.id if st_ref else None,
                title=wc_in.title or "新工作",
                deliverable="",
                window_start=wc_in.window_start
                or (st_ref.window_start if st_ref else detail.target_start),
                window_end=wc_in.window_end
                or (st_ref.window_end if st_ref else detail.target_end),
                sort_order=len(works) + len(up_works),
                work_kind=cm.WorkKind.EXECUTION,
                allocation_percent=wc_in.allocation_percent or 20,
                required_capabilities=[
                    r.model_dump() for r in (wc_in.required_capabilities or [])
                ],
            )
            if wc_in.auto_assign and wc_in.candidate_id is None:
                new_auto_wids.add(wid)
        if (
            wid in new_auto_wids
            or wc_in.candidate_id is not None
            or wc_in.mentor_checked is not None
        ):
            req_cands[wid] = (wc_in.candidate_id, wc_in.mentor_checked)
        if wid in seen_wids:
            up_works = [u for u in up_works if u.id != wid]
        seen_wids.add(wid)
        up_works.append(up_item)

    patch_in = queries.GoalPatchInput(
        title=b.title,
        target_start=b.target_start,
        target_end=b.target_end,
        expected_revision=detail.revision,
        extend_project_dates=b.extend_project_dates,
        upsert_stages=up_stages,
        delete_stage_ids=b.delete_stage_ids,
        upsert_works=up_works,
        delete_work_ids=b.delete_work_ids,
    )
    read_ids: set[str] = set()
    with db.begin_nested() as sp:
        after_detail = queries.update_goal(p, db, b.goal_id, patch_in)
        updated_works = list(patch_in.upsert_works)
        changed_spec = False
        for idx, u in enumerate(updated_works):
            if u.id is None or u.id not in req_cands:
                continue
            cid_req, m_chk = req_cands[u.id]
            cands = queries.list_work_candidates(p, db, b.goal_id, u.id)
            read_ids.update(str(c.employee_id) for c in cands.candidates)
            if cid_req is not None or u.id in new_auto_wids:
                chosen = _pick_candidate(cands, cid_req)
                if chosen is not None:
                    mc = True if m_chk is None else m_chk
                    new_sp = _cand_draft_spec(
                        chosen, mentor_checked=mc, prev=u.draft_spec
                    )
                    updated_works[idx] = u.model_copy(update={"draft_spec": new_sp})
                    changed_spec = True
            elif m_chk is not None and u.draft_spec:
                sp_next = dict(u.draft_spec)
                sp_next["mentor_checked"] = m_chk
                updated_works[idx] = u.model_copy(update={"draft_spec": sp_next})
                changed_spec = True
        if changed_spec:
            patch_in = patch_in.model_copy(update={"upsert_works": updated_works})
            patch_in_2 = patch_in.model_copy(
                update={"expected_revision": after_detail.revision}
            )
            after_detail = queries.update_goal(p, db, b.goal_id, patch_in_2)
        sp.rollback()

    after_w = {w.id: w for w in after_detail.works if not w.is_stage}
    after_s = {st.id: st for st in after_detail.stages if st.id is not None}
    diffs: list[s.PlanDiffItem] = []
    affected: list[str] = []
    highlighted: list[str] = []
    for st in up_stages:
        if st.id in st_by_id:
            old_s = st_by_id[st.id]
            new_s = after_s.get(st.id)
            if new_s and (old_s.window_start, old_s.window_end, old_s.title) != (
                new_s.window_start,
                new_s.window_end,
                new_s.title,
            ):
                diffs.append(
                    s.PlanDiffItem(
                        label=new_s.title,
                        before=f"{old_s.window_start} → {old_s.window_end}",
                        after=f"{new_s.window_start} → {new_s.window_end}",
                    )
                )
        elif st.id and st.id in after_s:
            ns = after_s[st.id]
            diffs.append(
                s.PlanDiffItem(
                    label=ns.title,
                    before="无",
                    after=f"{ns.window_start} → {ns.window_end}",
                )
            )
    target_work_id: UUID | None = None
    for uw in patch_in.upsert_works:
        if uw.id is None or uw.id not in after_w:
            continue
        nw = after_w[uw.id]
        highlighted.append(str(nw.id))
        if target_work_id is None:
            target_work_id = nw.id
        if uw.id in w_by_id:
            ow = w_by_id[uw.id]
            diffs.append(
                s.PlanDiffItem(
                    label=nw.title,
                    before=_work_summary(ow),
                    after=_work_summary(nw),
                    work_id=nw.id,
                )
            )
        else:
            diffs.append(
                s.PlanDiffItem(
                    label=nw.title, before="无", after=_work_summary(nw), work_id=nw.id
                )
            )
        if isinstance(nw.draft_spec, dict) and isinstance(
            nm := nw.draft_spec.get("candidate_name"), str
        ):
            if nm not in affected:
                affected.append(nm)
    for dwid in b.delete_work_ids:
        if dwid in w_by_id:
            diffs.append(
                s.PlanDiffItem(
                    label=w_by_id[dwid].title,
                    before=_work_summary(w_by_id[dwid]),
                    after="移除",
                )
            )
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
        before_end_date=detail.target_end
        if after_detail.target_end != detail.target_end
        else None,
        after_end_date=after_detail.target_end
        if after_detail.target_end != detail.target_end
        else None,
        affected_people=affected,
        target_work_id=target_work_id,
    )
    card._plan_patch_payload = {
        "patch": cast(JsonValue, patch_in.model_dump(mode="json")),
        "highlighted_work_ids": cast(JsonValue, highlighted),
    }
    cards.append(card)
    return {
        "card_id": str(card.card_id),
        "status": "pending",
        "diffs": [d.model_dump(mode="json") for d in diffs],
        "message": tr("已生成改动确认卡，请点击确认后写入草稿。"),
    }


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
    cand_map = {
        w.id: queries.list_work_candidates(p, db, b.goal_id, w.id) for w in leaf_works
    }
    read_ids = {str(c.employee_id) for cs in cand_map.values() for c in cs.candidates}
    if on_read is not None:
        on_read(read_ids)

    strategies: tuple[tuple[Literal["fastest", "balanced", "mentoring"], str], ...] = (
        ("fastest", tr("最快交付")),
        ("balanced", tr("不让人超负荷")),
        ("mentoring", tr("多带新人")),
    )
    solver_hints: dict[str, dict[UUID, UUID]] = {}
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
            if isinstance(sol, dict) and isinstance(
                raw_a := sol.get("assignments"), list
            ):
                solver_hints[skey] = {
                    UUID(str(a["work_id"])): UUID(str(a["person_id"]))
                    for a in raw_a
                    if isinstance(a, dict)
                    and not a.get("person_redacted")
                    and a.get("work_id")
                    and a.get("person_id")
                }
        except HTTPException, ValueError:
            pass
    options: list[s.PlanCompareOption] = []
    payload_options: dict[str, JsonValue] = {}
    highlighted_ids = [str(w.id) for w in leaf_works]

    for key, label in strategies:
        booked: dict[UUID, int] = defaultdict(int)
        up_stages: list[queries.StageUpsertInput] = []
        up_works: list[queries.WorkUpsertInput] = []
        stage_shift_end: dict[UUID, tuple[date, date]] = {}
        cursor = detail.target_start
        for st in detail.stages:
            if st.id is None:
                continue
            dur = max(0, (st.window_end - st.window_start).days)
            if key == "fastest":
                ns, ne = cursor, cursor + timedelta(days=dur)
                cursor = ne + timedelta(days=1)
            elif key == "balanced":
                ns, ne = st.window_start, st.window_end + timedelta(days=7)
            else:
                ns, ne = st.window_start, st.window_end
            stage_shift_end[st.id] = (ns, ne)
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
        diffs: list[str] = []
        hints = solver_hints.get(key, {})
        for w in leaf_works:
            cands = list(cand_map[w.id].candidates)
            alloc = w.allocation_percent or 20
            chosen: queries.WorkCandidateOut | None = None
            if (hint_pid := hints.get(w.id)) is not None:
                chosen = next(
                    (
                        c
                        for c in cands
                        if c.employee_id == hint_pid
                        and not c.blocked_over_100
                        and (key != "balanced" or not c.needs_sprint_quota)
                        and ((c.projected_load_percent or 0) + booked[c.employee_id])
                        <= (70 if key == "balanced" else 100)
                    ),
                    None,
                )
            if chosen is None and key == "balanced":
                chosen = next(
                    (
                        c
                        for c in cands
                        if not c.blocked_over_100
                        and not c.needs_sprint_quota
                        and ((c.projected_load_percent or 0) + booked[c.employee_id])
                        <= 70
                    ),
                    None,
                )
            elif key == "mentoring":
                chosen = next(
                    (
                        c
                        for c in cands
                        if not c.blocked_over_100
                        and c.default_mentor is not None
                        and ((c.projected_load_percent or 0) + booked[c.employee_id])
                        <= 100
                    ),
                    None,
                )
            if chosen is None:
                chosen = next(
                    (
                        c
                        for c in cands
                        if not c.blocked_over_100
                        and ((c.projected_load_percent or 0) + booked[c.employee_id])
                        <= 100
                    ),
                    None,
                )
            if chosen is not None:
                booked[chosen.employee_id] += alloc
            st_dates = (
                stage_shift_end.get(w.parent_work_id) if w.parent_work_id else None
            )
            ws, we = st_dates if st_dates else (w.window_start, w.window_end)
            spec = (
                _cand_draft_spec(chosen, mentor_checked=True, prev=w.draft_spec)
                if chosen is not None
                else w.draft_spec
            )
            if chosen is not None:
                m_txt = (
                    f"（{chosen.default_mentor.mentor_name}带）"
                    if chosen.default_mentor is not None
                    else ""
                )
                diffs.append(f"{w.title}：{chosen.display_name}{m_txt}")
            up_works.append(
                _work_upsert(w, window_start=ws, window_end=we, draft_spec=spec)
            )
        target_end_override = (
            max(ne for _, ne in stage_shift_end.values())
            if key == "fastest" and stage_shift_end
            else None
        )
        patch_in = queries.GoalPatchInput(
            target_end=target_end_override,
            expected_revision=detail.revision,
            extend_project_dates=True,
            upsert_stages=up_stages,
            upsert_works=up_works,
        )
        with db.begin_nested() as sp:
            updated = queries.update_goal(p, db, b.goal_id, patch_in)
            avail = queries.list_available_people(p, db, b.goal_id)
            sp.rollback()
        duration_days = (updated.target_end - updated.target_start).days + 1
        loads = [
            a.projected_load_percent
            for a in avail.work_assessments.values()
            if a.projected_load_percent is not None
        ]
        peak = max(loads) if loads else None
        mentor_cnt = sum(
            1
            for uw in up_works
            if isinstance(uw.draft_spec, dict)
            and uw.draft_spec.get("mentor_checked") is True
            and uw.draft_spec.get("mentor_employee_id")
        )
        unassigned = sum(
            1
            for uw in up_works
            if not (uw.draft_spec and uw.draft_spec.get("candidate_id"))
        )
        summary = f"工期 {duration_days} 天 · 峰值负荷 {peak if peak is not None else '未知'}% · 带教 {mentor_cnt} 对"
        options.append(
            s.PlanCompareOption(
                key=key,
                label=label,
                duration_days=duration_days,
                peak_load_percent=peak,
                mentor_pair_count=mentor_cnt,
                unassigned_count=unassigned,
                summary=summary,
                differences=diffs[:4],
            )
        )
        payload_options[key] = cast(JsonValue, patch_in.model_dump(mode="json"))

    card = s.PlanCompareCard(goal_id=b.goal_id, title=detail.title, options=options)
    card._plan_patch_payload = {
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
        return _draft_staged_plan(db, p, session, body, cards, on_read)
    if isinstance(body, ProposePlanChangesInput):
        return _propose_plan_changes(db, p, session, body, cards, on_read)
    return _compare_plan_schedules(db, p, session, body, cards, on_read)
