from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    PrivateAttr,
    model_validator,
)

from app.authz.principal import Principal
from app.domains.change_request.models import ItemDecision
from app.domains.change_request.schemas import RequestReviewer, SubmitInput, ToolInput
from app.domains.chat_runtime.schemas import (
    AttachmentPublic as AttachmentPublic,
)
from app.domains.chat_runtime.schemas import (
    CardLink as CardLink,
)
from app.domains.chat_runtime.schemas import (
    SessionCreated as SessionCreated,
)
from app.domains.chat_runtime.schemas import (
    TextMessage as TextMessage,
)
from app.domains.chat_runtime.schemas import (
    ToolStep as ToolStep,
)
from app.domains.chat_runtime.schemas import (
    TurnInput as TurnInput,
)
from app.domains.chat_runtime.schemas import (
    UserMessage as UserMessage,
)
from app.domains.collab.queries import DisplacedProjectOut, SafeAlternativeOut
from app.domains.profile.models import AssessmentStatus
from app.domains.review.direct import DirectEditInput
from app.domains.review.schemas import DecisionInput
from app.i18n import tr


class Projection(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Capability(Projection):
    key: str
    name: str


class Level(Projection):
    key: str
    label: str
    description: str


class Rubric(Projection):
    levels: list[Level] = Field(default_factory=list)


class DictionaryCapability(Capability):
    description: str | None
    level_rubric: Rubric | None
    proactive: bool = True


class Dictionary(Projection):
    data: list[DictionaryCapability]


class Claim(Projection):
    statement: str
    level: str | None
    level_name: str | None = None
    assessment_status: AssessmentStatus


class ProfileItem(Projection):
    capability: Capability
    status: str
    claim: Claim | None


class Profile(Projection):
    items: list[ProfileItem]
    auto_draft_enabled: bool = True


class Evidence(Projection):
    id: UUID
    kind: str
    title: str
    status: str
    redacted: bool


class EvidenceList(Projection):
    data: list[Evidence]
    count: int


class ChangeItem(Projection):
    op: str
    capability: Capability
    after: Claim | None
    explanation: str | None
    uncertainty: str | None
    owner_statement: str | None
    objection: str | None
    decision: ItemDecision | None = None


class Request(Projection):
    id: UUID
    revision: int
    status: str
    items: list[ChangeItem]
    reviewers: list[RequestReviewer] = Field(default_factory=list)


class Requests(Projection):
    data: list[Request]
    count: int


class PreviewItem(Projection):
    before: Claim | None
    after: ChangeItem
    warning: str | None
    submission_notice: str | None = None


class Preview(Projection):
    request_id: UUID
    revision: int
    base_revision: int | None = None
    policy_version: int = 0
    items: list[PreviewItem]
    reviewers: list[RequestReviewer] = Field(default_factory=list)
    requires_manager: bool = True
    partial_auto_publish: bool = False


class Question(Projection):
    id: UUID
    question: str
    reason: str
    status: str


class Questions(Projection):
    data: list[Question]
    count: int


class RequestAction(SubmitInput):
    action: Literal["confirm_submit", "continue_editing", "withdraw"]
    request_id: UUID
    preview_id: UUID | None = None


class QuestionAction(ToolInput):
    action: Literal["answer_question"]
    question_id: UUID
    answer: str = Field(min_length=1, max_length=10000, pattern=r"\S")


class ReviewAction(ToolInput):
    action: Literal["confirm_review", "continue_review"]
    request_id: UUID
    revision: int = Field(ge=1)
    card_id: UUID


class ProfileEditAction(ToolInput):
    action: Literal["confirm_profile_edit", "continue_profile_edit"]
    card_id: UUID


class CapacityAction(ToolInput):
    action: Literal["confirm_capacity", "cancel_capacity"]
    card_id: UUID


Action = (
    RequestAction | QuestionAction | ReviewAction | ProfileEditAction | CapacityAction
)


class CardField(BaseModel):
    label: str
    value: str
    unclear: bool = False


class RulePlanFallback(BaseModel):
    fields: list[CardField]
    differences: list[CardField]
    link: str


class PlanCard(BaseModel):
    type: Literal["plan_card"] = "plan_card"
    title: str
    fields: list[CardField]
    changes: str | None = None
    link: str
    rule_fallback: RulePlanFallback | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class FeasibilityDepartmentItem(BaseModel):
    department_name: str
    conclusion: Literal["can_do", "later", "needs_confirmation", "cannot_do"]
    department_load_percent: int | None = None
    regular_used_percent: int | None = None
    elastic_used_percent: int | None = None
    regular_headroom_percent: int | None = None
    elastic_headroom_percent: int | None = None
    load_level: Literal["low", "medium", "high", "very_high", "unknown", "withheld"] = (
        "unknown"
    )
    has_likely_availability: bool | None = None
    earliest_start_date: date | None = None
    is_estimated: bool = False
    exceeds_regular_cap: bool = False
    needs_elastic: bool = False
    data_source: Literal["confirmed", "forecast_baseline", "mixed", "unknown"] = (
        "unknown"
    )

    @model_validator(mode="after")
    def withhold_load(self) -> FeasibilityDepartmentItem:
        if self.load_level == "withheld":
            self.department_load_percent = None
            self.regular_used_percent = None
            self.elastic_used_percent = None
            self.regular_headroom_percent = None
            self.elastic_headroom_percent = None
            self.exceeds_regular_cap = False
            self.needs_elastic = False
        return self


class FeasibilityCard(BaseModel):
    type: Literal["feasibility_card"] = "feasibility_card"
    capability_key: str
    capability_name: str
    window_start: date
    window_end: date
    allocation_cap_percent: int = 70
    departments: list[FeasibilityDepartmentItem]


class CapacityCard(BaseModel):
    type: Literal["capacity_card"] = "capacity_card"
    card_id: UUID = Field(default_factory=uuid4)
    kind: Literal[
        "demand",
        "demand_response",
        "demand_reply",
        "workload_request",
        "extension_request",
        "leave",
        "team_workload",
        "forecast_policy",
        "forecast_event",
        "collab_patch",
    ]
    title: str
    content: str
    fields: list[CardField] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)
    arguments: dict[str, JsonValue]
    status: Literal["pending", "confirmed", "cancelled", "failed"] = "pending"
    result: str | None = None
    actions: list[CapacityAction] = Field(default_factory=list)
    plan: PlanCard | None = Field(default=None, exclude_if=lambda value: value is None)
    detail_link: CardLink | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    _collab_draft_payload: dict[str, JsonValue] | None = PrivateAttr(default=None)


class ReviewAfter(Projection):
    id: UUID
    op: str
    capability: Capability
    after: Claim | None


class EvidenceTitle(Projection):
    title: str


class ReviewItem(Projection):
    before: Claim | None
    after: ReviewAfter
    evidence: list[EvidenceTitle]
    jira_only: bool
    approvable: bool
    approval_blocked_reason: str | None


class Review(Projection):
    id: UUID
    revision: int
    items: list[ReviewItem]


class ReviewCard(Review):
    type: Literal["review_card"] = "review_card"
    card_id: UUID = Field(default_factory=uuid4)
    decisions: list[DecisionInput]
    actions: list[ReviewAction] = Field(default_factory=list)
    status: Literal["pending", "confirmed", "stale"] = "pending"
    result: str | None = None


class ProfileEditItem(Projection):
    capability_key: str
    capability_name: str
    before: Claim | None
    after: Claim


class ProfileEditCard(Projection):
    revision: int | None
    items: list[ProfileEditItem]
    type: Literal["profile_edit_card"] = "profile_edit_card"
    card_id: UUID = Field(default_factory=uuid4)
    employee_id: UUID
    employee_name: str
    edit: DirectEditInput
    actions: list[ProfileEditAction] = Field(default_factory=list)
    status: Literal["pending", "confirmed", "stale"] = "pending"
    result: str | None = None


class PreviewCard(Preview):
    type: Literal["preview_card"] = "preview_card"
    actions: list[RequestAction]


class StatusCard(Request):
    type: Literal["status_card"] = "status_card"
    actions: list[RequestAction]


class QuestionCard(Question):
    type: Literal["question_card"] = "question_card"
    actions: list[Literal["answer_question"]]


class PlanDiffItem(BaseModel):
    label: str
    before: str
    after: str
    work_id: UUID | None = None
    kind: Literal["project_title", "project_dates", "stage", "work", "summary"] = (
        "summary"
    )
    change_type: Literal["added", "updated", "removed"] = "updated"
    stage_title: str | None = None
    before_stage_title: str | None = None
    after_stage_title: str | None = None
    before_title: str | None = None
    after_title: str | None = None
    before_window: str | None = None
    after_window: str | None = None
    before_stage_goal: str | None = None
    after_stage_goal: str | None = None
    before_assignee_state: Literal["assigned", "unassigned", "redacted"] | None = None
    after_assignee_state: Literal["assigned", "unassigned", "redacted"] | None = None
    before_assignee_name: str | None = None
    after_assignee_name: str | None = None
    before_mentor_name: str | None = None
    after_mentor_name: str | None = None
    before_allocation_percent: int | None = None
    after_allocation_percent: int | None = None


class PlanChangeCard(BaseModel):
    type: Literal["plan_change_card"] = "plan_change_card"
    card_id: UUID = Field(default_factory=uuid4)
    goal_id: UUID
    title: str
    diffs: list[PlanDiffItem]
    before_start_date: date | None = None
    after_start_date: date | None = None
    before_end_date: date | None = None
    after_end_date: date | None = None
    affected_people: list[str] = Field(default_factory=list)
    consent_people: list[str] = Field(default_factory=list)
    notice_only_people: list[str] = Field(default_factory=list)
    candidate_ids: list[UUID] = Field(default_factory=list)
    stuck_action: Literal["add_person", "delay_next_stage", "shift_week"] | None = None
    change_kind: (
        Literal["add_person", "replace_person", "remove_person", "delay_next_stage"]
        | None
    ) = None
    replace_employee_ids: list[UUID] = Field(default_factory=list)
    target_work_id: UUID | None = None
    displaced_projects: list[DisplacedProjectOut] = Field(default_factory=list)
    safe_alternatives: list[SafeAlternativeOut] = Field(default_factory=list)
    # True when the read-only impact preview could not be computed (not "no risk").
    impact_unverified: bool = False
    status: Literal["pending", "confirmed", "cancelled", "stale"] = "pending"
    result: str | None = None
    _plan_patch_payload: dict[str, JsonValue] | None = PrivateAttr(default=None)


class PlanCompareWorkDiff(BaseModel):
    work_title: str
    window_start: date
    window_end: date
    assignee_state: Literal["assigned", "unassigned", "redacted"]
    assignee_name: str | None = None
    mentor_name: str | None = None


class PlanCompareOption(BaseModel):
    key: Literal["fastest", "balanced", "mentoring"]
    label: str
    duration_days: int
    peak_load_percent: int | None = None
    mentor_pair_count: int = 0
    unassigned_count: int = 0
    summary: str
    differences: list[str] = Field(default_factory=list)
    work_diffs: list[PlanCompareWorkDiff] = Field(default_factory=list)


class PlanCompareCard(BaseModel):
    type: Literal["plan_compare_card"] = "plan_compare_card"
    card_id: UUID = Field(default_factory=uuid4)
    goal_id: UUID
    title: str
    options: list[PlanCompareOption]
    selected_key: Literal["fastest", "balanced", "mentoring"] | None = None
    status: Literal["pending", "confirmed", "cancelled", "stale"] = "pending"
    result: str | None = None
    _plan_patch_payload: dict[str, JsonValue] | None = PrivateAttr(default=None)


Message = Annotated[
    TextMessage
    | PreviewCard
    | StatusCard
    | QuestionCard
    | ReviewCard
    | ProfileEditCard
    | CapacityCard
    | FeasibilityCard
    | PlanCard
    | PlanChangeCard
    | PlanCompareCard,
    Field(discriminator="type"),
]


class TurnResponse(BaseModel):
    messages: list[Message]
    steps: list[ToolStep] = Field(default_factory=list)
    _principal: Principal | None = PrivateAttr(default=None)
    _scope: dict[str, JsonValue] | None = PrivateAttr(default=None)

    @model_validator(mode="before")
    @classmethod
    def _coerce_retired_messages(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        raw_messages = value.get("messages")
        if not isinstance(raw_messages, list):
            return value
        if not any(
            isinstance(m, dict) and m.get("type") == "project_draft_card"
            for m in raw_messages
        ):
            return value
        coerced = [
            {
                "type": "text",
                "text": tr(
                    "该历史项目草稿卡片已归档停用，请前往「排期总览」继续操作。"
                ),
            }
            if isinstance(m, dict) and m.get("type") == "project_draft_card"
            else m
            for m in raw_messages
        ]
        return {**value, "messages": coerced}


class SessionMessage(BaseModel):
    id: UUID
    role: Literal["user", "assistant"]
    payload: UserMessage | TurnResponse
    created_at: datetime
