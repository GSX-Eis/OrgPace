import json
import re
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from typing import Literal, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, Field, JsonValue, ValidationError
from sqlalchemy import and_
from sqlmodel import Session, col, func, select

from app.authz.policies import readable_employee_scope_clause
from app.authz.principal import Principal
from app.domains.bot import (
    attachments,
    collab_tools,
    plan_tools,
    reviews,
    team_workload,
)
from app.domains.bot import schemas as s
from app.domains.bot.levels import name_levels
from app.domains.bot.models import BotSession
from app.domains.capability.proposals import suggest_capability
from app.domains.capability.schemas import SuggestCapability
from app.domains.capability.search import PeopleSearchInput, find_people
from app.domains.capacity import assistant as capacity
from app.domains.capacity.schemas import (
    CapacityInput,
    LeaveInput,
    TeamWorkloadInput,
)
from app.domains.capacity.settings import (
    is_org_visibility_open,
)
from app.domains.capacity.settings import (
    read_settings as read_capacity_settings,
)
from app.domains.change_request import employee
from app.domains.change_request.models import RequestStatus
from app.domains.change_request.schemas import (
    ItemInput,
    RequestPreview,
    ToolInput,
    validation_message,
)
from app.domains.drafting.settings import read_auto_draft
from app.domains.employee_tools import EMPLOYEE_TOOLS, DraftRequestInput
from app.domains.evidence.models import Evidence
from app.domains.model.client import ModelUnavailable
from app.domains.model.pi_client import ToolDefinition
from app.domains.org.models import Department, Employee, EmploymentStatus
from app.domains.profile.service import read_profile
from app.domains.review import direct
from app.i18n import EN_CATALOG, tr

TOOLS = {t.name: t for t in EMPLOYEE_TOOLS if t.bot_allowed}

_LEGACY_COORDINATION_FUNCTIONS = frozenset(
    {
        "assess_cross_department_feasibility",
        "read_coordination_context",
        "inspect_capacity",
        "search_qualified_candidates",
        "simulate_plan",
        "compare_plan_options",
        "get_approval_status",
        "prepare_project_draft",
        "list_projects",
        "get_project",
    }
)
_LEGACY_TOP_LEVEL_TOOL_NAMES = frozenset(
    {
        "prepare_plan_proposal",
        "prepare_demand",
        "prepare_demand_reply",
        "prepare_demand_response",
        "prepare_extension_request",
        "capacity_reference",
        "list_demands",
        "get_demand",
        "get_demand_basis",
        "list_my_assignments",
        "prepare_project_draft",
        "list_projects",
        "get_project",
    }
)


def _legacy_tool_retired_error() -> str:
    return tr(
        "该旧版部门需求协调工具已停用，请改用新版微内核协作图原语（inspect_people、inspect_graph、analyze_output、propose_graph_patch、solve_schedule、submit_patch_for_confirmation）。"
    )


TITLES = {t.name: t.description for t in TOOLS.values()} | {
    "read_attachment": "读取会话附件",
    "suggest_capability": "建议新增能力",
    "list_team_members": "查看团队成员",
    "find_people": "按能力找人",
    "get_member_profile": "查看下属画像",
    "prepare_profile_edit": "预览直接修改画像",
    "list_pending_reviews": "查看待审批请求",
    "get_review": "查看审批详情",
    "prepare_review_decision": "审批决定",
}
COORDINATION_TITLES = {
    "coordination": "调查并模拟部门协调方案",
    "plan_canvas_ai": "画布计划协助",
}
PROJECTIONS: dict[str, type[s.Projection]] = {
    "get_my_profile": s.Profile,
    "list_my_evidence": s.EvidenceList,
    "get_my_requests": s.Requests,
    "get_capability_dictionary": s.Dictionary,
    "draft_update_request": s.Request,
    "preview_request": s.Preview,
    "get_pending_questions": s.Questions,
    "answer_question": s.Question,
}


class TeamListInput(ToolInput):
    q: str | None = Field(default=None, max_length=100)
    department_id: UUID | None = None
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=100)


class MemberInput(ToolInput):
    employee_id: UUID


class ProfileEditInput(direct.DirectEditInput):
    employee_id: UUID


class CoordinationInput(BaseModel):
    function: Literal[
        "get_named_workload",
        "prepare_leave",
        "prepare_team_workload",
        "get_forecast_config",
        "prepare_forecast_policy",
        "prepare_forecast_event",
        "inspect_people",
        "inspect_graph",
        "analyze_output",
        "propose_graph_patch",
        "solve_schedule",
        "submit_patch_for_confirmation",
    ]
    arguments: dict[str, JsonValue]


FORECAST_COORDINATION_FUNCTIONS = frozenset(
    {
        "get_forecast_config",
        "prepare_forecast_policy",
        "prepare_forecast_event",
    }
)


BOT_COORDINATION_FUNCTIONS = {
    "get_named_workload": {
        "description": "按完整姓名查询管辖内员工的周负荷，部门可选；普通员工仅可查自己。不需要需求编号。",
        "parameters": team_workload.NamedWorkloadQuery.model_json_schema(),
    },
    "prepare_leave": {
        "description": "请假（登记不可用日期），直接生效并通知部门经理（通知仅含日期，不收集请假说明）；仅生成确认卡，用户点击确认才写入。",
        "parameters": LeaveInput.model_json_schema(),
    },
    "prepare_team_workload": {
        "description": "预览调整管辖下属指定周范围的平台外工作占比（0–200%，周一开始，最多26周）；先用 list_team_members 或 get_named_workload 确认员工与周次，仅生成确认卡，经理点击确认后才生效并通知员工。",
        "parameters": TeamWorkloadInput.model_json_schema(),
    },
    "get_forecast_config": {
        "description": "查看系统默认周延续系数、推荐参考值、当前有权查看的预测策略、近期与未来业务波动事件、可选部门与岗位序列（仅管理员和部门经理可用）。",
        "parameters": CapacityInput.model_json_schema(),
    },
    "prepare_forecast_policy": {
        "description": "配置或删除部门/岗位的周延续系数预测策略（retention_rate 取值 0.0–1.0：0 脉冲波次型、0.5 常规均衡型、0.8 项目延续型）。只生成确认卡，点击确认后才落库并重算 26 周预测基线，不覆盖已确认排期与经理单周修正。",
        "parameters": capacity.PrepareForecastPolicyInput.model_json_schema(),
    },
    "prepare_forecast_event": {
        "description": "注入、修改或删除阶段性业务波动事件（周一开始 1–26 周，支持 multiplier 系数或 delta 百分点）。只生成确认卡，点击确认后才落库并重算 26 周预测基线。",
        "parameters": capacity.PrepareForecastEventInput.model_json_schema(),
    },
    **collab_tools.COLLAB_COORDINATION_FUNCTIONS,
}


TEAM_INPUTS: dict[str, type[BaseModel]] = {
    "find_people": PeopleSearchInput,
    "list_team_members": TeamListInput,
    "get_member_profile": MemberInput,
    "prepare_profile_edit": ProfileEditInput,
}


class TeamMemberNotFound(HTTPException):
    def __init__(self) -> None:
        super().__init__(404, "找不到该员工")


def team_member(
    db: Session,
    p: Principal,
    employee_id: UUID,
    *,
    visibility_open: bool = False,
) -> Employee:
    scope = (
        readable_employee_scope_clause(p, visibility_open=True)
        if visibility_open
        else and_(
            col(Employee.org_id) == p.org_id,
            col(Employee.department_id).in_(p.managed_department_ids),
        )
    )
    subject = db.exec(
        select(Employee).where(
            scope,
            Employee.id == employee_id,
            Employee.employment_status == EmploymentStatus.ACTIVE,
        )
    ).first()
    if subject is None:
        raise TeamMemberNotFound()
    return subject


def team_call(
    db: Session,
    p: Principal,
    cards: list[s.Message],
    name: str,
    arguments: dict[str, JsonValue],
    *,
    on_read: Callable[[set[str]], None] | None = None,
) -> JsonValue:
    if not p.managed_department_ids:
        return {"error": "不允许调用此工具"}
    p = replace(p, is_org_admin=False)
    try:
        body = TEAM_INPUTS[name].model_validate(arguments)
    except ValidationError as exc:
        return {"error": validation_message(exc, "工具参数不正确")}
    if isinstance(body, PeopleSearchInput):
        result = find_people(db, p, body).model_dump(mode="json")
        if on_read:
            on_read({row["employee_id"] for row in result["data"]})
        for row in result["data"]:
            row["profile_url"] = f"/employees/{row['employee_id']}"
        return result
    vis_open = is_org_visibility_open(db, p.org_id)
    if isinstance(body, TeamListInput):
        scope = (
            readable_employee_scope_clause(p, visibility_open=True)
            if vis_open
            else and_(
                col(Employee.org_id) == p.org_id,
                col(Employee.department_id).in_(p.managed_department_ids),
            )
        )
        query = (
            select(Employee, Department)
            .outerjoin(
                Department,
                (col(Department.org_id) == Employee.org_id)
                & (col(Department.id) == Employee.department_id),
            )
            .where(
                scope,
                Employee.employment_status == EmploymentStatus.ACTIVE,
            )
        )
        if body.q:
            query = query.where(
                col(Employee.display_name).icontains(body.q, autoescape=True)
            )
        if body.department_id:
            query = query.where(Employee.department_id == body.department_id)
        total = db.exec(select(func.count()).select_from(query.subquery())).one()
        rows = (
            db.exec(
                query.order_by(col(Employee.id)).offset(body.offset).limit(body.limit)
            ).all()
            if body.offset < total
            else []
        )
        next_offset = body.offset + len(rows)
        has_more = next_offset < total
        if on_read:
            on_read({str(e.id) for e, _ in rows})
        return {
            "data": [
                {
                    "employee_id": str(e.id),
                    "name": e.display_name,
                    "department": d.name if d else None,
                    "title": e.title,
                }
                for e, d in rows
            ],
            "total": total,
            "offset": body.offset,
            "limit": body.limit,
            "has_more": has_more,
            "truncated": has_more,
            "next_offset": next_offset if has_more else None,
        }
    assert isinstance(body, (MemberInput, ProfileEditInput))
    subject = team_member(
        db,
        p,
        body.employee_id,
        visibility_open=vis_open and isinstance(body, MemberInput),
    )
    if on_read:
        on_read({str(subject.id)})
    if isinstance(body, ProfileEditInput):
        edit = direct.DirectEditInput(
            items=body.items, base_revision=body.base_revision
        )
        preview = direct.preview_direct_edit(p, db, subject.id, edit)
        card = s.ProfileEditCard(
            **preview.model_dump(),
            employee_id=subject.id,
            employee_name=subject.display_name,
            edit=edit,
        )
        card.actions = [
            s.ProfileEditAction(action=a, card_id=card.card_id)
            for a in ("confirm_profile_edit", "continue_profile_edit")
        ]
        card = name_levels(db, p, card)
        cards.append(card)
        return {
            "card_id": str(card.card_id),
            "items": [i.model_dump(mode="json") for i in card.items],
            "revision": card.revision,
        }
    profile = read_profile(db, p, subject.id)
    projected = name_levels(db, p, s.Profile.model_validate(profile))
    return {
        "employee_id": str(subject.id),
        "revision": profile.latest_published.revision
        if profile.latest_published
        else None,
        "items": [item.model_dump(mode="json") for item in projected.items],
    }


def _coordination_schema(
    can_manage_forecast: bool, *, slack_only: bool = False
) -> dict[str, JsonValue]:
    schema = cast("dict[str, JsonValue]", CoordinationInput.model_json_schema())
    props = schema.get("properties")
    if isinstance(props, dict) and isinstance(fn := props.get("function"), dict):
        if isinstance(ev := fn.get("enum"), list):
            ok = collab_tools.COLLAB_COORDINATION_FUNCTIONS
            fn["enum"] = [
                n
                for n in ev
                if (
                    n in ok
                    if slack_only
                    else (
                        can_manage_forecast or n not in FORECAST_COORDINATION_FUNCTIONS
                    )
                )
            ]
    return schema


def definitions(
    p: Principal | None = None, *, db: Session | None = None, channel: str = "web"
) -> list[ToolDefinition]:
    cap_ch = channel in ("web", "feishu")
    on = bool(db is not None and p and read_capacity_settings(p, db).enabled)
    coordination_enabled, slack_collab_enabled = (
        cap_ch and on,
        channel == "slack" and on,
    )
    can_manage_forecast = bool(p and (p.is_org_admin or p.managed_department_ids))
    plan_ai_tool = (
        [
            ToolDefinition(
                name="plan_canvas_ai",
                description=(
                    "仅限网页端管理员或部门经理使用：1. draft_staged_plan 按阶段起草新计划草稿并保存；"
                    "2. propose_plan_changes 为当前计划生成改动前后确认卡（不直接改数据库）；"
                    "3. compare_plan_schedules 对比最快交付、不让人超负荷、多带新人三种排法。"
                ),
                parameters=plan_tools.PlanCanvasAiSchema.model_json_schema(),
            )
        ]
        if channel == "web" and on and can_manage_forecast
        else []
    )
    bot_coord_functions = {
        k: v
        for k, v in BOT_COORDINATION_FUNCTIONS.items()
        if can_manage_forecast or k not in FORECAST_COORDINATION_FUNCTIONS
    }
    team = (
        [
            ToolDefinition(
                name=name,
                description=TITLES[name]
                + "；仅限管辖部门。"
                + (
                    "只校验，不写入；必须点击确认修改才发布并通知员工。"
                    if name == "prepare_profile_edit"
                    else ""
                )
                + (
                    "has_more 或 truncated 为 true 时仅返回部分名单，不可当作全员；"
                    "保留原筛选条件，用 offset=next_offset 继续翻页。"
                    if name == "list_team_members"
                    else ""
                ),
                parameters=model.model_json_schema(),
            )
            for name, model in TEAM_INPUTS.items()
        ]
        if p and p.managed_department_ids
        else []
    )
    return (
        (capacity.definitions(db, p) if db is not None and p and cap_ch else [])
        + team
        + plan_ai_tool
        + (
            [
                ToolDefinition(
                    name="coordination",
                    description=(
                        "按当前用户权限查询协作人员空闲、图结构、排期影响分析、沙盒推演与生成网页确认卡，"
                        "以及查询姓名负荷、请假、下属负荷与预测配置或事件管理；方案不是承诺，确认仅限网页 /collab。"
                        "各 function 的说明及 arguments JSON Schema 如下（required 为必填字段）：\n"
                        + json.dumps(bot_coord_functions, ensure_ascii=False)
                    ),
                    parameters=_coordination_schema(can_manage_forecast),
                )
            ]
            if coordination_enabled
            else [
                ToolDefinition(
                    name="coordination",
                    description="按当前用户权限查询协作人员空闲、图结构、排期影响分析、沙盒推演与生成网页确认卡。\n"
                    + json.dumps(
                        {
                            k: v
                            for k, v in bot_coord_functions.items()
                            if k in collab_tools.COLLAB_COORDINATION_FUNCTIONS
                        },
                        ensure_ascii=False,
                    ),
                    parameters=_coordination_schema(
                        can_manage_forecast, slack_only=True
                    ),
                )
            ]
            if slack_collab_enabled
            else []
        )
        + [
            attachments.READ_TOOL,
            ToolDefinition(
                name="suggest_capability",
                description=TITLES["suggest_capability"]
                + "；先复述名称和说明，员工明确同意后才调用；只建议，不改画像或词典。",
                parameters=SuggestCapability.model_json_schema(),
            ),
        ]
        + reviews.definitions()
        + [
            ToolDefinition(
                name=t.name,
                description=t.description,
                parameters=t.input_model.model_json_schema(),
            )
            for t in TOOLS.values()
        ]
    )


def redact_text(value: str) -> str:
    return re.sub(
        r"https?://[^\s<>]+|[\w.+-]+@[\w.-]+", "[已隐藏]", value, flags=re.IGNORECASE
    )


def redact(value: JsonValue) -> JsonValue:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    return value


def preview_card(
    db: Session,
    p: Principal,
    request_id: UUID,
    preview_data: RequestPreview | None = None,
) -> s.PreviewCard:
    if preview_data is None:
        preview_data = employee.preview(p, db, request_id)
    preview = name_levels(db, p, s.Preview.model_validate(preview_data))
    preview_id = (
        uuid4()
        if any(
            item.submission_notice == employee.IMMEDIATE_RETRACTION_NOTICE
            for item in preview.items
        )
        else None
    )
    return s.PreviewCard(
        **preview.model_dump(),
        actions=[
            s.RequestAction(
                action=a,
                request_id=preview.request_id,
                revision=preview.revision,
                base_revision=preview.base_revision,
                policy_version=preview.policy_version
                if a == "confirm_submit"
                else None,
                preview_id=preview_id if a == "confirm_submit" else None,
            )
            for a in ("confirm_submit", "continue_editing")
        ],
    )


def status_card(request: s.Request) -> s.StatusCard:
    return s.StatusCard(
        **request.model_dump(),
        actions=[
            s.RequestAction(
                action="withdraw", request_id=request.id, revision=request.revision
            )
        ]
        if request.status == "pending_review"
        else [],
    )


def question_card(question: s.Question) -> s.QuestionCard:
    return s.QuestionCard(
        **question.model_dump(),
        actions=["answer_question"] if question.status == "open" else [],
    )


def request_card(cards: list[s.Message], card: s.PreviewCard | s.StatusCard) -> None:
    request_id = card.request_id if isinstance(card, s.PreviewCard) else card.id
    cards[:] = [
        existing
        for existing in cards
        if not (
            isinstance(existing, s.PreviewCard)
            and existing.request_id == request_id
            or isinstance(existing, s.StatusCard)
            and existing.id == request_id
        )
    ]
    cards.append(card)


def _record_request_id(
    db: Session,
    session: BotSession,
    request_id: UUID,
    recorded_request_ids: list[UUID] | None,
) -> None:
    if recorded_request_ids is not None:
        if (
            request_id not in session.request_ids
            and request_id not in recorded_request_ids
        ):
            recorded_request_ids.append(request_id)
        return
    if request_id not in session.request_ids:
        session.request_ids = [*session.request_ids, request_id]
        db.add(session)


def pending_overlap(
    db: Session,
    p: Principal,
    session: BotSession,
    cards: list[s.Message],
    items: list[ItemInput],
    *,
    recorded_request_ids: list[UUID] | None = None,
) -> tuple[list[ItemInput], dict[str, JsonValue]]:
    keys = {item.capability_key for item in items}
    blocked: set[str] = set()
    overlaps: list[JsonValue] = []
    for request in employee.my_requests(p, db).data:
        if request.status != RequestStatus.PENDING_REVIEW:
            continue
        matching = [
            i for i in request.items if i.decision is None and i.capability.key in keys
        ]
        if not matching:
            continue
        blocked.update(i.capability.key for i in matching)
        # Withdrawal retracts these reports; resubmission recreates them from the statements.
        reports = set(
            db.exec(
                select(Evidence.id).where(
                    Evidence.org_id == p.org_id,
                    Evidence.subject_employee_id == p.employee_id,
                    col(Evidence.provenance)["request_id"].astext == str(request.id),
                )
            ).all()
        )
        overlaps.append(
            {
                "request_id": str(request.id),
                "capabilities": [i.capability.name for i in matching],
                "submitted_at": request.submitted_at.astimezone(
                    ZoneInfo("Asia/Shanghai")
                ).isoformat()
                if request.submitted_at
                else None,
                "reviewers": [r.model_dump(mode="json") for r in request.reviewers],
                "original_items": [
                    ItemInput(
                        op=i.op,
                        capability_key=i.capability.key,
                        statement=i.after.statement if i.after else "撤回或补充依据",
                        level=i.after.level if i.after else None,
                        owner_statement=i.owner_statement,
                        objection=i.objection,
                        uncertainty=i.uncertainty,
                        evidence_ids=[
                            e.evidence_id
                            for e in i.evidence
                            if e.evidence_id not in reports
                        ],
                    ).model_dump(mode="json")
                    for i in request.items
                    if i.decision is None
                ],
            }
        )
        _record_request_id(db, session, request.id, recorded_request_ids)
        request_card(
            cards, status_card(name_levels(db, p, s.Request.model_validate(request)))
        )
    notice: dict[str, JsonValue] = {}
    if overlaps:
        notice = {
            "overlaps": overlaps,
            "message": "重叠能力已有待审请求，本次没有为这些能力保存草稿或生成预览。"
            "请说明下面各能力的提交时间（北京时间）和正在等谁审批，并让员工选择："
            "等原请求审完再补充；或者点击撤回卡，撤回原请求后合并重提。"
            "员工明确选择合并重提时，先请其点击撤回卡；确认撤回成功后，"
            "将 original_items 中原请求的全部待审内容与本次补充合并，"
            "复用 draft_update_request 的 items 参数新建草稿，保留原有等级和依据说明，"
            "再请员工核对预览并点击确认提交。其他不重叠的能力照常保存。",
        }
    return [item for item in items if item.capability_key not in blocked], notice


def _filter_unchanged_items(
    db: Session, p: Principal, items: list[ItemInput]
) -> tuple[list[ItemInput], list[str]]:
    current = {
        i.capability.key: i.claim for i in employee.my_profile(p, db).items if i.claim
    }
    kept: list[ItemInput] = []
    skipped: list[str] = []
    for item in items:
        if employee.is_unchanged_item(item, current.get(item.capability_key)):
            skipped.append(item.capability_key)
        else:
            kept.append(item)
    return kept, skipped


def checked_preview_card(
    db: Session,
    p: Principal,
    session: BotSession,
    cards: list[s.Message],
    request_id: UUID,
    *,
    recorded_request_ids: list[UUID] | None = None,
) -> dict[str, JsonValue]:
    request = next(
        r for r in employee.my_requests(p, db, "all").data if r.id == request_id
    )
    if request.status in ("draft", "pending_owner"):
        remaining, notice = pending_overlap(
            db,
            p,
            session,
            cards,
            [
                ItemInput(
                    op=i.op,
                    capability_key=i.capability.key,
                    statement=i.after.statement if i.after else "撤回或补充依据",
                )
                for i in request.items
            ],
            recorded_request_ids=recorded_request_ids,
        )
        if notice:
            keys = {i.capability_key for i in remaining}
            names = "、".join(
                i.capability.name for i in request.items if i.capability.key not in keys
            )
            request_card(
                cards,
                status_card(name_levels(db, p, s.Request.model_validate(request))),
            )
            return {
                "request_id": str(request_id),
                "message": f"这份旧草稿的{names}已有待审请求，暂不提供确认提交预览。"
                "可以等审完再处理，或者在画像页删除这份草稿。",
            }
        preview_data = employee.preview(p, db, request_id)
        if not preview_data.items:
            return {
                "request_id": str(request_id),
                "message": "该草稿当前没有实际改动项，暂不生成预览卡。",
            }
        request_card(cards, preview_card(db, p, request_id, preview_data))
    else:
        request_card(
            cards, status_card(name_levels(db, p, s.Request.model_validate(request)))
        )
    return {}


def call(
    db: Session,
    p: Principal,
    session: BotSession,
    cards: list[s.Message],
    name: str,
    arguments: dict[str, JsonValue],
    *,
    on_read: Callable[[set[str]], None] | None = None,
    on_collab_read: Callable[[set[str]], None] | None = None,
    drafted_ids: list[UUID] | None = None,
    decided_review_ids: list[UUID] | None = None,
    recorded_request_ids: list[UUID] | None = None,
    turn_text: str | None = None,
    refreshed_forecast: list[bool] | None = None,
    turn_scope: Mapping[str, JsonValue] | None = None,
) -> JsonValue:
    invoke = partial(
        _call,
        db,
        p,
        session,
        cards,
        name,
        arguments,
        on_read=on_read,
        on_collab_read=on_collab_read,
        drafted_ids=drafted_ids,
        decided_review_ids=decided_review_ids,
        recorded_request_ids=recorded_request_ids,
        turn_text=turn_text,
        refreshed_forecast=refreshed_forecast,
        turn_scope=turn_scope,
    )
    if name not in TEAM_INPUTS and name not in reviews.INPUTS and name not in TOOLS:
        return invoke()
    previous_cards = cards[:]
    previous_drafts = drafted_ids[:] if drafted_ids is not None else None
    previous_decisions = (
        decided_review_ids[:] if decided_review_ids is not None else None
    )
    previous_request_ids = (
        recorded_request_ids[:] if recorded_request_ids is not None else None
    )
    result: JsonValue
    try:
        # A failed tool must not commit partially written data or undo earlier tools.
        with db.begin_nested() as savepoint:
            result = invoke()
            if not (isinstance(result, dict) and "error" in result):
                return result
            savepoint.rollback()
    except employee.InvalidItems as error:
        result = {"error": "；".join(tr(str(e["message"])) for e in error.errors)}
    except HTTPException as error:
        detail = error.detail
        text = (
            detail.get("message")
            if isinstance(detail, dict) and isinstance(detail.get("message"), str)
            else detail
        )
        if (
            400 <= error.status_code < 500
            and isinstance(text, str)
            and (text in EN_CATALOG or text in EN_CATALOG.values())
        ):
            message = tr(text)
        else:
            message = tr(
                {
                    403: "不允许调用此工具",
                    404: "记录不存在",
                    409: "内容已更新，请刷新查看",
                    422: "工具参数不正确",
                    429: "当前请求较多，请稍后再试",
                }.get(error.status_code, "操作未完成，请重新查看后再试。")
            )
        result = {"error": message}
    cards[:] = previous_cards
    if drafted_ids is not None and previous_drafts is not None:
        drafted_ids[:] = previous_drafts
    if decided_review_ids is not None and previous_decisions is not None:
        decided_review_ids[:] = previous_decisions
    if recorded_request_ids is not None and previous_request_ids is not None:
        recorded_request_ids[:] = previous_request_ids
    return redact(result)


def _call(
    db: Session,
    p: Principal,
    session: BotSession,
    cards: list[s.Message],
    name: str,
    arguments: dict[str, JsonValue],
    *,
    on_read: Callable[[set[str]], None] | None = None,
    on_collab_read: Callable[[set[str]], None] | None = None,
    drafted_ids: list[UUID] | None = None,
    decided_review_ids: list[UUID] | None = None,
    recorded_request_ids: list[UUID] | None = None,
    turn_text: str | None = None,
    refreshed_forecast: list[bool] | None = None,
    turn_scope: Mapping[str, JsonValue] | None = None,
) -> JsonValue:
    del refreshed_forecast
    if name == "plan_canvas_ai":
        if session.channel != "web":
            return {
                "error": tr("计划起草与局部修改确认仅限网页端操作，请前往网页处理。")
            }
        if not read_capacity_settings(p, db).enabled:
            return {"error": tr("规划与负荷功能未开启")}
        try:
            return redact(
                plan_tools.call_plan_canvas_ai(
                    db,
                    p,
                    session,
                    arguments,
                    cards=cards,
                    on_read=on_collab_read if on_collab_read is not None else on_read,
                    turn_scope=turn_scope,
                )
            )
        except ValidationError as exc:
            return {"error": validation_message(exc, "工具参数不正确")}
        except HTTPException as exc:
            if 400 <= exc.status_code < 500:
                return {"error": str(exc.detail)}
            raise ModelUnavailable(code="plan_canvas_ai") from None
    if name in _LEGACY_TOP_LEVEL_TOOL_NAMES:
        if session.channel not in ("web", "feishu", "slack") or not (
            read_capacity_settings(p, db).enabled
        ):
            return {"error": "不允许调用此工具"}
        return {"error": _legacy_tool_retired_error()}
    if name == "coordination":
        if session.channel not in ("web", "feishu", "slack"):
            return {"error": "不允许调用此工具"}
        if not read_capacity_settings(p, db).enabled:
            return {
                "error": team_workload.DISABLED
                if session.channel in ("web", "feishu")
                and arguments.get("function") == "get_named_workload"
                else "不允许调用此工具"
            }
        try:
            fn_name = arguments.get("function") if isinstance(arguments, dict) else None
            if isinstance(fn_name, str) and fn_name in _LEGACY_COORDINATION_FUNCTIONS:
                return {"error": _legacy_tool_retired_error()}
            coord_request = CoordinationInput.model_validate(arguments)
            if (
                session.channel == "slack"
                and coord_request.function
                not in collab_tools.COLLAB_COORDINATION_FUNCTIONS
            ):
                return {"error": "不允许调用此工具"}
            if coord_request.function == "get_named_workload":
                query = team_workload.NamedWorkloadQuery.model_validate(
                    coord_request.arguments
                )
                return redact(team_workload.read(db, p, query, on_read))
            if coord_request.function == "prepare_leave":
                return redact(
                    capacity.call(
                        db,
                        p,
                        cards,
                        "prepare_leave",
                        coord_request.arguments,
                    )
                )
            if coord_request.function == "prepare_team_workload":
                result_data = redact(
                    capacity.call(
                        db,
                        p,
                        cards,
                        "prepare_team_workload",
                        coord_request.arguments,
                    )
                )
                if (
                    on_read
                    and isinstance(result_data, dict)
                    and "error" not in result_data
                    and isinstance(
                        emp_id := coord_request.arguments.get("employee_id"), str
                    )
                ):
                    on_read({emp_id})
                return result_data
            if coord_request.function in FORECAST_COORDINATION_FUNCTIONS:
                if not (p.is_org_admin or p.managed_department_ids):
                    return {"error": "不允许调用此工具"}
                if coord_request.function == "get_forecast_config":
                    CapacityInput.model_validate(coord_request.arguments)
                    result_data = redact(capacity.get_forecast_config_for_bot(p, db))
                    if on_read:
                        on_read(set())
                    return result_data
                result_data = redact(
                    capacity.call(
                        db,
                        p,
                        cards,
                        coord_request.function,
                        coord_request.arguments,
                    )
                )
                if on_read:
                    on_read(set())
                return result_data
            return redact(
                collab_tools.call_collab_function(
                    db,
                    p,
                    coord_request.function,
                    coord_request.arguments,
                    cards=cards,
                    on_read=on_collab_read if on_collab_read is not None else on_read,
                )
            )
        except ValidationError as exc:
            return {"error": validation_message(exc, "工具参数不正确")}
        except HTTPException as exc:
            if 400 <= exc.status_code < 500:
                return {"error": exc.detail}
            raise ModelUnavailable(code="coordination_tool") from None
        except Exception:
            raise ModelUnavailable(code="coordination_tool") from None
    if name in capacity.FORECAST_PREPARE_NAMES:
        if not read_capacity_settings(p, db).enabled:
            return {"error": "规划与负荷功能未开启"}
        return {"error": "请通过 coordination 调用此工具"}
    if name in capacity.TITLES or name in capacity.WRITES:
        if session.channel not in ("web", "feishu"):
            return {"error": "不允许调用此工具"}
        return redact(capacity.call(db, p, cards, name, arguments))
    if name == "suggest_capability":
        try:
            suggestion = SuggestCapability.model_validate(arguments)
            return suggest_capability(
                p, db, **suggestion.model_dump(), commit=False
            ).model_dump(mode="json")
        except ValidationError as exc:
            return {"error": validation_message(exc, "工具参数不正确")}
        except HTTPException as exc:
            return {"error": exc.detail}
    if name == "read_attachment":
        try:
            body_attachment = attachments.ReadAttachmentInput.model_validate(arguments)
            return redact(
                attachments.read_attachment(
                    db, p, "bot", session.id, body_attachment.attachment_id
                )
            )
        except ValidationError as exc:
            return {"error": validation_message(exc, "工具参数不正确")}
        except HTTPException:
            return {"error": "附件不存在"}
    if name in TEAM_INPUTS:
        return redact(team_call(db, p, cards, name, arguments, on_read=on_read))
    if name in reviews.INPUTS:
        return redact(
            reviews.call(
                db,
                p,
                session,
                cards,
                name,
                arguments,
                decided_review_ids=decided_review_ids,
                turn_text=turn_text,
            )
        )
    tool = TOOLS.get(name)
    if tool is None:
        return {"error": "不允许调用此工具，请使用卡片动作"}
    try:
        body = tool.input_model.model_validate(arguments)
    except ValidationError as exc:
        return {"error": validation_message(exc, "工具参数不正确")}
    kwargs = dict(body)
    notice: dict[str, JsonValue] = {}
    skipped_keys: list[str] = []
    if name == "draft_update_request":
        assert isinstance(body, DraftRequestInput)
        changed_items, skipped_keys = _filter_unchanged_items(db, p, body.items)
        if not changed_items:
            return {"error": "没有实际改动的内容，请说明需要修改的能力或新内容"}
        remaining, notice = pending_overlap(
            db,
            p,
            session,
            cards,
            changed_items,
            recorded_request_ids=recorded_request_ids,
        )
        if notice and not remaining:
            if skipped_keys:
                notice["skipped_unchanged"] = cast(JsonValue, skipped_keys)
            return redact(notice)
        if body.request_id is None and drafted_ids:
            current_draft_id = drafted_ids[-1]
            existing_request = next(
                (
                    r
                    for r in employee.my_requests(p, db, "open").data
                    if r.id == current_draft_id and r.status == RequestStatus.DRAFT
                ),
                None,
            )
            if existing_request is not None:
                merged = {
                    i.capability.key: ItemInput(
                        op=i.op,
                        capability_key=i.capability.key,
                        statement=i.after.statement if i.after else "撤回或补充依据",
                        level=i.after.level if i.after else None,
                        owner_statement=i.owner_statement,
                        objection=i.objection,
                        uncertainty=i.uncertainty,
                        evidence_ids=[e.evidence_id for e in i.evidence],
                    )
                    for i in existing_request.items
                }
                for item in remaining:
                    merged[item.capability_key] = item
                remaining = list(merged.values())
                kwargs["request_id"] = current_draft_id
        kwargs["items"] = remaining
        kwargs.update(via="bot", client_name="内置助手")
    result = PROJECTIONS[name].model_validate(tool.handler(p, db, **kwargs))
    result = name_levels(db, p, result)
    if isinstance(result, s.Profile):
        auto = read_auto_draft(db, p)
        result.auto_draft_enabled = auto.enabled and not auto.org_disabled
    blocked_drafts: list[JsonValue] = []
    if isinstance(result, (s.Request, s.Preview)):
        request_id = result.id if isinstance(result, s.Request) else result.request_id
        _record_request_id(db, session, request_id, recorded_request_ids)
        if name == "draft_update_request":
            if drafted_ids is not None and request_id not in drafted_ids:
                drafted_ids.append(request_id)
            cards[:] = [
                c
                for c in cards
                if not isinstance(c, s.PreviewCard) or c.request_id == request_id
            ]
        if not (
            name == "preview_request" and drafted_ids and request_id != drafted_ids[-1]
        ):
            blocked = checked_preview_card(
                db,
                p,
                session,
                cards,
                request_id,
                recorded_request_ids=recorded_request_ids,
            )
            if blocked:
                blocked_drafts.append(blocked)
    if isinstance(result, s.Requests):
        for request in result.data:
            _record_request_id(db, session, request.id, recorded_request_ids)
            if request.status in ("draft", "pending_owner"):
                if drafted_ids and request.id != drafted_ids[-1]:
                    continue
                blocked = checked_preview_card(
                    db,
                    p,
                    session,
                    cards,
                    request.id,
                    recorded_request_ids=recorded_request_ids,
                )
                if blocked:
                    blocked_drafts.append(blocked)
            else:
                request_card(cards, status_card(request))
    if isinstance(result, s.Questions):
        cards.extend(question_card(q) for q in result.data)
    if isinstance(result, s.Question):
        cards.append(question_card(result))
    if blocked_drafts:
        notice["blocked_drafts"] = blocked_drafts
    if skipped_keys:
        notice["skipped_unchanged"] = cast(JsonValue, skipped_keys)
    return redact(result.model_dump(mode="json") | notice)
