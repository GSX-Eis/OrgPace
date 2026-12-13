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
        return "待定"
    if pct == 10:
        return "每周半天"
    days = round(pct / 20, 1)
    return f"每周 {int(days) if days.is_integer() else days} 天"


def _cand_spec_patch(
    c: queries.WorkCandidateOut | None, *, mentor_checked: bool = True
) -> dict[str, JsonValue]:
    if c is None:
        return {
            "candidate_id": None,
            "candidate_name": None,
            "mentor_employee_id": None,
            "mentor_name": None,
            "mentor_days_per_week": None,
            "mentor_checked": None,
        }
    out: dict[str, JsonValue] = {
        "candidate_id": str(c.employee_id),
        "candidate_name": c.display_name,
        "mentor_employee_id": None,
        "mentor_name": None,
        "mentor_days_per_week": None,
        "mentor_checked": False if not mentor_checked else None,
        "sprint_quota_confirmed": None,
    }
    if mentor_checked and c.default_mentor is not None:
        out["mentor_employee_id"] = str(c.default_mentor.mentor_employee_id)
        out["mentor_name"] = c.default_mentor.mentor_name
        out["mentor_days_per_week"] = c.default_mentor.mentor_days_per_week
        out["mentor_checked"] = True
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
            p, db, read_ids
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
                    value=f"{len(b.stages)} 个阶段，{len(pairs)} 项工作",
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
    db: Session, p: Principal, session: BotSession, goal_id: UUID
) -> queries.GoalDetail:
    if session.goal_id != goal_id:
        raise HTTPException(403, tr("会话与当前计划不匹配"))
    detail = queries.require_goal_plan_access(p, db, goal_id)
    if detail.status != cm.GoalStatus.DRAFT:
        raise HTTPException(409, tr("仅草稿计划支持通过侧边 AI 修改"))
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
    sg = f" · 目标：{st.stage_goal}" if st.stage_goal else ""
    return f"{st.title}（{st.window_start} → {st.window_end}{sg}）"


def _work_summary(
    w: queries.GoalWorkOut, stage_titles: dict[UUID, str] | None = None
) -> str:
    sp = w.draft_spec or {}
    who = sp.get("candidate_name") or (
        "已隐藏成员" if sp.get("person_redacted") else "待指派"
    )
    m_txt = (
        f"，{sp['mentor_name']}带"
        if sp.get("mentor_checked") and isinstance(sp.get("mentor_name"), str)
        else ""
    )
    st_lbl = (
        f"{stage_titles[w.parent_work_id]} / "
        if stage_titles and w.parent_work_id in stage_titles
        else ""
    )
    return f"{st_lbl}{w.window_start}→{w.window_end} · {who}{m_txt}，{_days_label(w.allocation_percent)}"


def _visible_people_in_work(w: queries.GoalWorkOut) -> list[str]:
    sp = w.draft_spec or {}
    if not isinstance(sp, dict):
        return []
    out: list[str] = []
    for k in ("candidate_name", "mentor_name"):
        if isinstance(v := sp.get(k), str) and v:
            out.append(v)
    return out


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
    st_by_id = {st.id: st for st in stages if st.id is not None}
    w_by_id = {w.id: w for w in works}
    del_sids, del_wids = set(b.delete_stage_ids), set(b.delete_work_ids)
    gone_ids = (
        del_sids | del_wids | {w.id for w in works if w.parent_work_id in del_sids}
    )
    if queries.has_redacted_work_relations(p, db, b.goal_id, gone_ids):
        raise HTTPException(409, tr("所选阶段或工作包含跨部门受限关系，暂不可直接删除"))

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
    req_cands: dict[UUID, tuple[UUID | None, bool | None]] = {}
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
            if wc.auto_assign and wc.candidate_id is None:
                new_auto.add(wid)
        if (
            wid in new_auto
            or wc.candidate_id is not None
            or wc.mentor_checked is not None
        ):
            req_cands[wid] = (wc.candidate_id, wc.mentor_checked)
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
        if req_cands:
            updated_works = list(patch_in.upsert_works)
            changed = False
            for idx, u in enumerate(updated_works):
                if u.id is None or u.id not in req_cands:
                    continue
                cid_req, m_chk = req_cands[u.id]
                cands = queries.list_work_candidates(p, db, b.goal_id, u.id)
                read_ids.update(str(c.employee_id) for c in cands.candidates)
                if cid_req is not None or u.id in new_auto:
                    if (chosen := _pick_cand(cands, cid_req)) is not None:
                        mc = True if m_chk is None else m_chk
                        updated_works[idx] = u.model_copy(
                            update={
                                "draft_spec_patch": _cand_spec_patch(
                                    chosen, mentor_checked=mc
                                )
                            }
                        )
                        changed = True
                elif m_chk is not None:
                    updated_works[idx] = u.model_copy(
                        update={"draft_spec_patch": {"mentor_checked": m_chk}}
                    )
                    changed = True
            if changed:
                patch_in = patch_in.model_copy(update={"upsert_works": updated_works})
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
    diffs: list[s.PlanDiffItem] = []
    affected: list[str] = []

    def add_people(names: list[str]) -> None:
        for nm in names:
            if nm not in affected:
                affected.append(nm)

    if after_detail.title != detail.title:
        diffs.append(
            s.PlanDiffItem(
                label=tr("项目名称"), before=detail.title, after=after_detail.title
            )
        )
    for sid, ns in after_s.items():
        if (os := st_by_id.get(sid)) is None:
            diffs.append(
                s.PlanDiffItem(label=ns.title, before="无", after=_stage_summary(ns))
            )
        elif (os.title, os.stage_goal, os.window_start, os.window_end) != (
            ns.title,
            ns.stage_goal,
            ns.window_start,
            ns.window_end,
        ):
            diffs.append(
                s.PlanDiffItem(
                    label=ns.title, before=_stage_summary(os), after=_stage_summary(ns)
                )
            )
    for sid, os in st_by_id.items():
        if sid not in after_s:
            diffs.append(
                s.PlanDiffItem(label=os.title, before=_stage_summary(os), after="移除")
            )

    highlighted: list[str] = []
    target_wid: UUID | None = None
    for wid, nw in after_w.items():
        ow = w_by_id.get(wid)
        if (
            ow is None
            or _work_summary(ow, old_st_titles) != _work_summary(nw, new_st_titles)
            or ow.title != nw.title
        ):
            highlighted.append(str(wid))
            target_wid = target_wid or wid
            add_people(
                (_visible_people_in_work(ow) if ow else [])
                + _visible_people_in_work(nw)
            )
            diffs.append(
                s.PlanDiffItem(
                    label=nw.title,
                    before=_work_summary(ow, old_st_titles) if ow else "无",
                    after=_work_summary(nw, new_st_titles),
                    work_id=wid,
                )
            )
    for wid, ow in w_by_id.items():
        if wid not in after_w:
            add_people(_visible_people_in_work(ow))
            diffs.append(
                s.PlanDiffItem(
                    label=ow.title,
                    before=_work_summary(ow, old_st_titles),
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
        target_work_id=target_wid,
    )
    card._plan_patch_payload = {
        "goal_id": str(b.goal_id),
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


def _weeks_in_range(ws: date, we: date) -> list[date]:
    cur = ws - timedelta(days=ws.weekday())
    end = we - timedelta(days=we.weekday())
    out: list[date] = []
    while cur <= end:
        out.append(cur)
        cur += timedelta(days=7)
    return out


def _fastest_stage_windows(detail: queries.GoalDetail) -> dict[UUID, tuple[date, date]]:
    stages = [st for st in detail.stages if st.id is not None]
    w_to_st = {
        w.id: w.parent_work_id
        for w in detail.works
        if not w.is_stage and w.parent_work_id
    }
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

    max_cap = 80 if key == "balanced" else 100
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
                if cw.parent_work_id == st.id and cw.id in w_shifts:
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
                        st_wins[w.parent_work_id][0]
                        if w.parent_work_id in st_wins
                        else w.window_start
                    ),
                    window_end=w_shifts[w.id][1]
                    if w.id in w_shifts
                    else (
                        st_wins[w.parent_work_id][1]
                        if w.parent_work_id in st_wins
                        else w.window_end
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
            diffs: list[str] = []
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
                if chosen is not None:
                    for wk in _weeks_in_range(w.window_start, w.window_end):
                        weekly_booked[chosen.employee_id][wk] += alloc
                    sp_patch: dict[str, JsonValue] | None = _cand_spec_patch(
                        chosen, mentor_checked=True
                    )
                    m_txt = (
                        f"（{chosen.default_mentor.mentor_name}带）"
                        if chosen.default_mentor
                        else ""
                    )
                    diffs.append(
                        f"{w.title}（{w.window_start}→{w.window_end}）：{chosen.display_name}{m_txt}"
                    )
                elif not (
                    isinstance(w.draft_spec, dict)
                    and w.draft_spec.get("person_redacted")
                ):
                    sp_patch = _cand_spec_patch(None)
                    diffs.append(
                        f"{w.title}（{w.window_start}→{w.window_end}）：待指派"
                    )
                else:
                    sp_patch = None
                    diffs.append(
                        f"{w.title}（{w.window_start}→{w.window_end}）：已隐藏成员"
                    )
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
            apply_patch = queries.GoalPatchInput(
                target_start=detail.target_start,
                target_end=target_end_ov,
                expected_revision=detail.revision,
                extend_project_dates=True,
                upsert_stages=up_stages,
                upsert_works=final_works,
            )
            updated = queries.update_goal(
                p,
                db,
                b.goal_id,
                apply_patch.model_copy(
                    update={"expected_revision": mid_detail.revision}
                ),
            )
            avail = queries.list_available_people(p, db, b.goal_id)
            sp.rollback()

        dur_days = (updated.target_end - updated.target_start).days + 1
        loads = [
            a.projected_load_percent
            for a in avail.work_assessments.values()
            if a.projected_load_percent is not None
        ]
        peak = max(loads) if loads else None
        mentor_cnt = sum(
            1
            for w in updated.works
            if not w.is_stage
            and isinstance(w.draft_spec, dict)
            and w.draft_spec.get("mentor_checked") is True
            and w.draft_spec.get("mentor_employee_id")
        )
        unassigned = sum(
            1
            for w in updated.works
            if not w.is_stage
            and not (
                isinstance(w.draft_spec, dict)
                and (
                    w.draft_spec.get("candidate_id")
                    or w.draft_spec.get("person_redacted")
                )
            )
        )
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
            )
        )
        payload_options[key] = cast(JsonValue, apply_patch.model_dump(mode="json"))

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
