from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import Field, JsonValue
from sqlmodel import SQLModel

from app.domains.change_request.models import (
    ChangeOp,
    ItemDecision,
    RequestOrigin,
    RequestStatus,
)
from app.domains.change_request.schemas import ToolInput
from app.domains.inbox.models import InboxKind, InboxTargetType, QuestionStatus
from app.domains.profile.models import AssessmentStatus

CapacityRequestResultStatus = Literal["pending", "approved", "returned"]


class InboxPublic(SQLModel):
    id: UUID
    kind: InboxKind
    request_id: UUID | None
    question_id: UUID | None
    workload_request_id: UUID | None = None
    target_type: InboxTargetType | None = None
    target_id: UUID | None = None
    goal_id: UUID | None = None
    # Viewer's open approval roles on a pending collab_patch to-do (False elsewhere).
    is_self_consent: bool = False
    is_manager_approval: bool = False
    message: str
    created_at: datetime
    read_at: datetime | None
    done_at: datetime | None


class InboxChangeClaimSnapshot(SQLModel):
    level: str | None = None
    statement: str | None = None
    assessment_status: AssessmentStatus | None = None


class InboxChangeItemDetail(SQLModel):
    id: UUID
    op: ChangeOp
    capability_name: str
    capability_level_rubric: dict[str, JsonValue] = Field(default_factory=dict)
    before: InboxChangeClaimSnapshot | None = None
    after: InboxChangeClaimSnapshot | None = None
    decision: ItemDecision | None = None
    decision_reason: str | None = None


class InboxProfileRequestDetail(SQLModel):
    request_id: UUID
    status: RequestStatus
    origin: RequestOrigin
    decided_at: datetime | None = None
    reviewer_name: str | None = None
    decision_comment: str | None = None
    items: list[InboxChangeItemDetail] = Field(default_factory=list)


class InboxWorkloadRequestDetail(SQLModel):
    request_id: UUID
    status: CapacityRequestResultStatus
    before_percent: int | None = None
    requested_percent: int
    start_week: date | None = None
    end_week: date | None = None
    reason: str
    decision_note: str | None = None
    decided_at: datetime | None = None
    reviewer_name: str | None = None


class InboxCollabInvitationItem(SQLModel):
    work_id: UUID | None = None
    work_title: str
    stage_index: int | None = None
    stage_title: str | None = None
    stage_goal: str | None = None
    stage_start: date | None = None
    stage_end: date | None = None
    previous_window_start: date | None = None
    previous_window_end: date | None = None
    window_start: date | None = None
    window_end: date | None = None
    role_in_work: str = "execution"
    days_per_week: float | None = None
    allocation_percent: int | None = None
    mentor_name: str | None = None
    mentor_days_per_week: float | None = None
    mentee_name: str | None = None
    subject_employee_name: str | None = None
    person_redacted: bool = False
    # True only for the viewer's own commitment; never carries another employee id.
    is_own: bool = False
    # True for a commitment the patch only moves (shift); the write gate counts only
    # upserted commitments against the self-reported load.
    is_shift: bool = False


class InboxCollabInvitationDetail(SQLModel):
    patch_id: UUID
    goal_id: UUID | None = None
    goal_title: str
    proposer_name: str
    patch_status: str
    fail_reason: str | None = None
    can_decide: bool = False
    is_self_consent: bool = False
    is_manager_approval: bool = False
    is_group: bool = False
    allow_elastic: bool = False
    my_decision: str | None = None
    my_rejection_reason: str | None = None
    items: list[InboxCollabInvitationItem] = Field(default_factory=list)
    workload_unknown: bool = False
    current_percent: int | None = None
    current_days_per_week: float | None = None
    added_days_per_week: float | None = None
    after_percent: int | None = None
    after_days_per_week: float | None = None
    overloaded: bool = False
    needs_sprint_quota: bool = False


class InboxDetail(SQLModel):
    item: InboxPublic
    profile_request: InboxProfileRequestDetail | None = None
    workload_request: InboxWorkloadRequestDetail | None = None
    collab_invitation: InboxCollabInvitationDetail | None = None


class InboxList(SQLModel):
    data: list[InboxPublic]
    count: int
    total_count: int
    unread_count: int
    pending_count: int
    filtered_unread_count: int


class InboxReadAllInput(ToolInput):
    pending_only: bool = False
    unread_only: bool = False
    kind: InboxKind | None = None
    notifications_only: bool = False


class InboxReadAllResult(SQLModel):
    updated_count: int


class QuestionsInput(ToolInput):
    skip: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)


class AnswerInput(ToolInput):
    answer: str = Field(min_length=1, max_length=10000, pattern=r"\S")


class AnswerQuestionInput(AnswerInput):
    question_id: UUID


class QuestionPublic(SQLModel):
    id: UUID
    capability_definition_id: UUID | None
    question: str
    reason: str
    status: QuestionStatus
    answer_evidence_id: UUID | None
    created_at: datetime
    answered_at: datetime | None


class QuestionsList(SQLModel):
    data: list[QuestionPublic]
    count: int
