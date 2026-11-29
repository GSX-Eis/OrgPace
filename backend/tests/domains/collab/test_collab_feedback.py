"""Spec-first tests for Collab completion feedback and rejection isolation."""

from __future__ import annotations

import ast
from collections.abc import Generator
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains.audit.models import ActorKind
from app.domains.capability.models import (
    CapabilityDefinition,
    CapabilitySchemaVersion,
    SchemaStatus,
)
from app.domains.change_request.assignment_feedback import (
    FeedbackConflict,
    FeedbackInput,
)
from app.domains.change_request.models import (
    ChangeItem,
    ProfileChangeRequest,
    RequestOrigin,
    RequestStatus,
)
from app.domains.collab import feedback as cf
from app.domains.collab import models as cm
from app.domains.collab.policy import CollabForbidden
from app.domains.evidence.models import (
    ASSIGNMENT_FEEDBACK_SOURCE,
    Evidence,
    EvidenceKind,
    Visibility,
)
from app.domains.inbox.models import InboxItem, InboxKind
from app.domains.org import models as om
from app.models import User

D1, D2 = date(2026, 12, 1), date(2026, 12, 10)
CLOSED_AT = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)
FEEDBACK_TEXT = "员工高效完成跨部门接口联调与边界测试，并按时交付验收文档。"
BODY = FeedbackInput(text=FEEDBACK_TEXT, capability_keys=["backend", "collab"])
REJECTION_REASON = "个人健康及家庭照护原因无法承担短期异地驻场支持"


class _FeedbackEnv:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.org = om.Organization(
            name=f"Collab-{uuid4().hex[:6]}", slug=f"collab-{uuid4().hex[:8]}"
        )
        self.other_org = om.Organization(
            name=f"Other-{uuid4().hex[:6]}", slug=f"other-{uuid4().hex[:8]}"
        )
        db.add_all([self.org, self.other_org])
        db.flush()

        self.dept_a = om.Department(org_id=self.org.id, name="研发部")
        self.dept_b = om.Department(org_id=self.org.id, name="产品部")
        db.add_all([self.dept_a, self.dept_b])
        db.flush()

        schema = CapabilitySchemaVersion(
            org_id=self.org.id, version=1, status=SchemaStatus.ACTIVE
        )
        db.add(schema)
        db.flush()
        rubric = {
            "levels": [
                {"key": "routine", "label": "独立完成", "description": "独立承担模块"}
            ]
        }
        db.add_all(
            [
                CapabilityDefinition(
                    org_id=self.org.id,
                    schema_version_id=schema.id,
                    key="backend",
                    position=0,
                    name="后端开发",
                    level_rubric=rubric,
                ),
                CapabilityDefinition(
                    org_id=self.org.id,
                    schema_version_id=schema.id,
                    key="collab",
                    position=1,
                    name="跨团队协同",
                    level_rubric=rubric,
                ),
            ]
        )
        db.flush()

        self.mgr_u, self.mgr_e, self.mgr_p = self._person(
            self.org.id, "张经理", self.dept_a.id, managed={self.dept_a.id}
        )
        self.peer_u, self.peer_e, self.peer_p = self._person(
            self.org.id, "李经理", self.dept_b.id, managed={self.dept_b.id}
        )
        self.adm_u, self.adm_e, self.adm_p = self._person(
            self.org.id, "王管理员", self.dept_b.id, is_admin=True
        )
        self.emp_u, self.emp_e, self.emp_p = self._person(
            self.org.id, "陈工", self.dept_a.id
        )
        _, _, self.other_adm_p = self._person(
            self.other_org.id, "外租户管理员", None, is_admin=True
        )

    def _person(
        self,
        org_id: UUID,
        name: str,
        dept_id: UUID | None,
        *,
        is_admin: bool = False,
        managed: set[UUID] | None = None,
    ) -> tuple[UUID, UUID, Principal]:
        user = User(username=f"{uuid4().hex}@example.com", hashed_password="x")
        self.db.add(user)
        self.db.flush()
        emp = om.Employee(
            org_id=org_id,
            department_id=dept_id,
            display_name=name,
            employment_status=om.EmploymentStatus.ACTIVE,
        )
        self.db.add(emp)
        self.db.flush()
        self.db.add(
            om.OrgMembership(org_id=org_id, user_id=user.id, employee_id=emp.id)
        )
        self.db.flush()
        principal = Principal(
            ActorKind.USER,
            org_id,
            user.id,
            emp.id,
            is_admin,
            frozenset(managed or ()),
        )
        return user.id, emp.id, principal

    def make_commitment(
        self,
        *,
        status: cm.CommitmentStatus = cm.CommitmentStatus.DONE,
        context_department_id: UUID | None = None,
        owner_user_id: UUID | None = None,
        employee_id: UUID | None = None,
    ) -> tuple[cm.CollabGoal, cm.CollabWork, cm.CollabCommitment]:
        goal = cm.CollabGoal(
            org_id=self.org.id,
            title="跨部门协同目标",
            target_start=D1,
            target_end=D2,
            status=cm.GoalStatus.ACTIVE,
            owner_user_id=owner_user_id or self.peer_u,
            context_department_id=context_department_id,
        )
        self.db.add(goal)
        self.db.flush()
        work = cm.CollabWork(
            org_id=self.org.id,
            goal_id=goal.id,
            title="核心接口联调",
            window_start=D1,
            window_end=D2,
            required_capabilities=[
                {"key": "backend", "minimum_level": "routine", "required": True},
                {"key": "collab", "minimum_level": None, "required": False},
            ],
        )
        self.db.add(work)
        self.db.flush()
        commitment = cm.CollabCommitment(
            org_id=self.org.id,
            goal_id=goal.id,
            work_id=work.id,
            employee_id=employee_id or self.emp_e,
            allocation_percent=50,
            start_date=D1,
            end_date=D2,
            status=status,
            closed_at=CLOSED_AT if status == cm.CommitmentStatus.DONE else None,
        )
        self.db.add(commitment)
        self.db.flush()
        return goal, work, commitment

    def counts(self, org_id: UUID | None = None) -> tuple[int, int, int]:
        oid = org_id or self.org.id
        ev_cnt = len(
            self.db.exec(select(Evidence.id).where(Evidence.org_id == oid)).all()
        )
        req_cnt = len(
            self.db.exec(
                select(ProfileChangeRequest.id).where(
                    ProfileChangeRequest.org_id == oid
                )
            ).all()
        )
        inbox_cnt = len(
            self.db.exec(select(InboxItem.id).where(InboxItem.org_id == oid)).all()
        )
        return ev_cnt, req_cnt, inbox_cnt


@pytest.fixture
def env(db: Session) -> Generator[_FeedbackEnv]:
    with db.begin_nested() as savepoint:
        yield _FeedbackEnv(db)
        savepoint.rollback()


@pytest.mark.unit
def test_feedback_module_isolation_and_level_extraction() -> None:
    feedback_path = (
        Path(__file__).resolve().parents[3]
        / "app"
        / "domains"
        / "collab"
        / "feedback.py"
    )
    tree = ast.parse(feedback_path.read_text())
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    assert not any(
        mod == "app.domains.capacity" or mod.startswith("app.domains.capacity.")
        for mod in imported
    )
    assert cf._extract_levels(
        [
            {"key": "backend", "minimum_level": "routine", "required": True},
            {"key": "collab", "minimum_level": ""},
            {"key": "ops", "minimum_level": None},
            {"minimum_level": "routine"},
            "ignored",
        ]
    ) == {"backend": "routine", "collab": None, "ops": None}


def test_f1_done_commitment_feedback_and_duplicate_conflict(env: _FeedbackEnv) -> None:
    goal, _, commitment = env.make_commitment(context_department_id=env.dept_b.id)
    assert cf.has_commitment_feedback(env.db, env.org.id, []) == set()
    assert cf.has_commitment_feedback(env.db, env.org.id, [commitment.id]) == set()

    request_id = cf.submit_commitment_feedback(env.mgr_p, env.db, commitment.id, BODY)

    ev = env.db.exec(
        select(Evidence).where(
            Evidence.org_id == env.org.id,
            Evidence.source_ref == str(commitment.id),
        )
    ).one()
    assert ev.kind == EvidenceKind.MANAGER_REVIEW
    assert ev.source == ASSIGNMENT_FEEDBACK_SOURCE
    assert ev.visibility == Visibility.RESTRICTED
    assert ev.content == {"comment": FEEDBACK_TEXT}
    assert ev.occurred_at == CLOSED_AT
    assert ev.provenance["requester_user_id"] == str(goal.owner_user_id)
    assert ev.provenance["requesting_department_id"] == str(env.dept_b.id)

    req = env.db.get(ProfileChangeRequest, request_id)
    assert req is not None
    assert req.origin == RequestOrigin.ASSIGNMENT_FEEDBACK
    assert req.status == RequestStatus.PENDING_OWNER
    assert req.subject_employee_id == env.emp_e

    items = env.db.exec(
        select(ChangeItem)
        .where(ChangeItem.org_id == env.org.id, ChangeItem.request_id == request_id)
        .order_by(col(ChangeItem.position))
    ).all()
    assert len(items) == 2
    assert items[0].after is not None and items[0].after["level"] == "routine"
    assert items[1].after is not None and items[1].after["level"] is None

    inbox = env.db.exec(
        select(InboxItem).where(
            InboxItem.org_id == env.org.id,
            InboxItem.recipient_employee_id == env.emp_e,
            InboxItem.request_id == request_id,
            InboxItem.kind == InboxKind.INITIAL_REVIEW,
        )
    ).all()
    assert len(inbox) == 1
    assert cf.has_commitment_feedback(env.db, env.org.id, [commitment.id, uuid4()]) == {
        commitment.id
    }

    before = env.counts()
    with pytest.raises(FeedbackConflict) as exc_info:
        cf.submit_commitment_feedback(env.mgr_p, env.db, commitment.id, BODY)
    assert exc_info.value.status_code == 409
    assert env.counts() == before


@pytest.mark.parametrize(
    "status", [cm.CommitmentStatus.ACTIVE, cm.CommitmentStatus.CANCELLED]
)
def test_f2_non_done_commitment_rejected(
    env: _FeedbackEnv, status: cm.CommitmentStatus
) -> None:
    _, _, commitment = env.make_commitment(status=status)
    before = env.counts()
    with pytest.raises(FeedbackConflict) as exc_info:
        cf.submit_commitment_feedback(env.mgr_p, env.db, commitment.id, BODY)
    assert exc_info.value.status_code == 409
    assert env.counts() == before
    assert cf.has_commitment_feedback(env.db, env.org.id, [commitment.id]) == set()


def test_f3_employee_rejection_never_pollutes_evidence_or_profile(
    env: _FeedbackEnv,
) -> None:
    goal, _, _ = env.make_commitment(context_department_id=env.dept_b.id)
    patch = cm.CollabPatch(
        org_id=env.org.id,
        goal_id=goal.id,
        kind=cm.PatchKind.PROPOSE,
        status=cm.PatchStatus.FAILED,
        fail_reason=f"员工未同意: {REJECTION_REASON}",
        proposed_by_user_id=env.peer_u,
    )
    env.db.add(patch)
    env.db.flush()
    approval = cm.CollabPatchApproval(
        org_id=env.org.id,
        patch_id=patch.id,
        approver_user_id=env.emp_u,
        subject_employee_id=env.emp_e,
        approval_role=cm.ApprovalRole.SELF_CONSENT,
        decision=cm.ApprovalDecision.REJECTED,
        reason=REJECTION_REASON,
    )
    env.db.add(approval)
    env.db.flush()

    before = env.counts()
    for invalid_id in (patch.id, approval.id):
        with pytest.raises(cf.CommitmentNotFound) as exc_info:
            cf.submit_commitment_feedback(env.mgr_p, env.db, invalid_id, BODY)
        assert exc_info.value.status_code == 404

    assert (
        cf.has_commitment_feedback(env.db, env.org.id, [patch.id, approval.id]) == set()
    )
    assert env.counts() == before

    evidences = env.db.exec(select(Evidence).where(Evidence.org_id == env.org.id)).all()
    requests = env.db.exec(
        select(ProfileChangeRequest).where(ProfileChangeRequest.org_id == env.org.id)
    ).all()
    assert evidences == []
    assert requests == []
    assert REJECTION_REASON not in repr(evidences)
    assert REJECTION_REASON not in repr(requests)


def test_f4_authz_self_feedback_peer_manager_worker_and_cross_tenant(
    env: _FeedbackEnv,
) -> None:
    _, _, emp_cmt = env.make_commitment(
        context_department_id=env.dept_b.id, employee_id=env.emp_e
    )
    _, _, mgr_self_cmt = env.make_commitment(
        context_department_id=env.dept_b.id, employee_id=env.mgr_e
    )
    _, _, adm_self_cmt = env.make_commitment(
        context_department_id=env.dept_a.id, employee_id=env.adm_e
    )
    worker_p = Principal.system_worker(env.org.id)
    before = env.counts()

    for principal, cmt_id in (
        (env.mgr_p, mgr_self_cmt.id),
        (env.adm_p, adm_self_cmt.id),
        (env.peer_p, emp_cmt.id),
        (env.emp_p, emp_cmt.id),
        (worker_p, emp_cmt.id),
    ):
        with pytest.raises(CollabForbidden) as exc_info:
            cf.submit_commitment_feedback(principal, env.db, cmt_id, BODY)
        assert exc_info.value.status_code == 403

    with pytest.raises(cf.CommitmentNotFound) as exc_info:
        cf.submit_commitment_feedback(env.other_adm_p, env.db, emp_cmt.id, BODY)
    assert exc_info.value.status_code == 404

    assert env.counts() == before
    assert env.counts(env.other_org.id) == (0, 0, 0)

    # Org admin may submit feedback for another employee across departments.
    req_id = cf.submit_commitment_feedback(env.adm_p, env.db, emp_cmt.id, BODY)
    assert req_id is not None


def test_f5_inactive_employee_commitment_rejected(env: _FeedbackEnv) -> None:
    _, _, commitment = env.make_commitment()
    emp = env.db.get(om.Employee, env.emp_e)
    assert emp is not None
    emp.employment_status = om.EmploymentStatus.INACTIVE
    env.db.flush()

    before = env.counts()
    with pytest.raises(FeedbackConflict) as exc_info:
        cf.submit_commitment_feedback(env.mgr_p, env.db, commitment.id, BODY)
    assert exc_info.value.status_code == 409
    assert env.counts() == before


def test_f6_dedepartmentalized_goal_allows_feedback_with_null_requesting_dept(
    env: _FeedbackEnv,
) -> None:
    goal, _, commitment = env.make_commitment(context_department_id=None)
    assert goal.context_department_id is None

    request_id = cf.submit_commitment_feedback(env.mgr_p, env.db, commitment.id, BODY)
    ev = env.db.exec(
        select(Evidence).where(
            Evidence.org_id == env.org.id,
            Evidence.source_ref == str(commitment.id),
        )
    ).one()
    assert ev.provenance["requesting_department_id"] is None
    assert ev.provenance["requester_user_id"] == str(goal.owner_user_id)
    req = env.db.get(ProfileChangeRequest, request_id)
    assert req is not None and req.status == RequestStatus.PENDING_OWNER
