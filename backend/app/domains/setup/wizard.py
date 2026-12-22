from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from sqlmodel import Session, select

from app.authz.principal import Principal
from app.domains.audit.service import record_audit
from app.domains.base import register_setup_sync_hook, utc_now
from app.domains.org.service import lock_org
from app.domains.setup import steps
from app.domains.setup.models import SetupStatus, SetupStepState
from app.domains.setup.schemas import (
    SetupMilestonePublic,
    SetupPublic,
    SetupStepPublic,
)
from app.i18n import tr


class SetupStepError(HTTPException):
    pass


# Internal monotonic completion marker persisted in setup_step_state (never exposed in steps.STEPS).
ONBOARDING_COMPLETED_KEY = "onboarding_completed"


_MILESTONES: tuple[
    tuple[
        Literal["model", "capabilities", "organization", "governance"],
        int,
        Literal["P0", "P1", "P2"],
        tuple[str, ...],
    ],
    ...,
] = (
    ("model", 1, "P0", ("model",)),
    ("capabilities", 2, "P1", ("capabilities",)),
    ("organization", 3, "P1", ("roster", "accounts")),
    ("governance", 4, "P1", ("approval_policy",)),
)


def _build_milestones(
    step_map: dict[str, SetupStepPublic],
) -> list[SetupMilestonePublic]:
    milestones: list[SetupMilestonePublic] = []
    for key, order, tier, step_keys in _MILESTONES:
        items = [step_map[k] for k in step_keys if k in step_map]
        statuses = [item.status for item in items]
        if not items or "pending" in statuses:
            status: SetupStatus | Literal["pending"] = "pending"
        elif "skipped" in statuses:
            status = SetupStatus.SKIPPED
        else:
            status = SetupStatus.COMPLETED
        milestones.append(
            SetupMilestonePublic(
                key=key,
                order=order,
                tier=tier,
                status=status,
                skippable=all(item.skippable for item in items),
                step_keys=list(step_keys),
                blockers=[blocker for item in items for blocker in item.blockers],
            )
        )
    return milestones


def read_setup(session: Session, org_id: UUID) -> SetupPublic:
    states = {
        state.step_key: state.status
        for state in session.exec(
            select(SetupStepState).where(SetupStepState.org_id == org_id)
        ).all()
    }
    result: list[SetupStepPublic] = []
    for step in sorted(steps.STEPS, key=lambda step: step.order):
        status: SetupStatus | Literal["pending"] = (
            SetupStatus.COMPLETED if step.implicit else states.get(step.key, "pending")
        )
        blockers = step.check(session, org_id) if status == "pending" else []
        if status == "pending" and step.auto and not blockers:
            status = SetupStatus.COMPLETED
        result.append(
            SetupStepPublic(
                key=step.key,
                title=tr(step.title),
                description=tr(step.description),
                order=step.order,
                required=step.required,
                skippable=step.skippable,
                status=status,
                blockers=blockers,
            )
        )
    step_map = {step.key: step for step in result}
    milestones = _build_milestones(step_map)
    model_step = step_map.get("model")
    model_status: SetupStatus | Literal["pending"] = (
        model_step.status if model_step is not None else "pending"
    )
    done = {SetupStatus.COMPLETED, SetupStatus.SKIPPED}
    is_terminal = states.get(ONBOARDING_COMPLETED_KEY) == SetupStatus.COMPLETED
    pending_required = (
        []
        if is_terminal
        else [s.key for s in result if s.required and s.status not in done]
    )
    completed = is_terminal or not pending_required
    return SetupPublic(
        steps=result,
        completed=completed,
        next_step_key=None if completed else pending_required[0],
        milestones=milestones,
        model_status=model_status,
        can_enter_workspace=model_status in done,
        all_milestones_completed=all(
            m.status == SetupStatus.COMPLETED for m in milestones
        ),
    )


def _persist_terminal_if_complete(
    session: Session, org_id: UUID, actor_user_id: UUID | None
) -> tuple[SetupPublic, bool]:
    setup = read_setup(session, org_id)
    if (
        not setup.completed
        or actor_user_id is None
        or session.get(SetupStepState, (org_id, ONBOARDING_COMPLETED_KEY)) is not None
    ):
        return setup, False
    session.add(
        SetupStepState(
            org_id=org_id,
            step_key=ONBOARDING_COMPLETED_KEY,
            status=SetupStatus.COMPLETED,
            updated_by_user_id=actor_user_id,
        )
    )
    session.flush()
    return setup, True


def update_step(
    session: Session,
    principal: Principal,
    key: str,
    status: SetupStatus,
    *,
    commit: bool = True,
) -> SetupPublic:
    step = next((s for s in steps.STEPS if s.key == key), None)
    if step is None:
        raise SetupStepError(status_code=404, detail="没有这个设置步骤")
    # Serialize updates per organization so concurrent retries cannot duplicate audits.
    lock_org(session, principal.org_id)
    state = session.get(SetupStepState, (principal.org_id, key))
    completed = step.implicit or (state and state.status == SetupStatus.COMPLETED)
    if status == SetupStatus.SKIPPED:
        if completed:
            raise SetupStepError(status_code=409, detail="这一步已经完成")
        if not step.skippable:
            raise SetupStepError(status_code=422, detail="这一步不能跳过")
        if state is None and step.auto and not step.check(session, principal.org_id):
            raise SetupStepError(status_code=409, detail="这一步已经完成")
    elif completed:
        setup, marked = _persist_terminal_if_complete(
            session, principal.org_id, principal.user_id
        )
        if marked:
            if commit:
                session.commit()
            else:
                session.flush()
        return setup
    else:
        blockers = step.check(session, principal.org_id)
        if blockers:
            raise SetupStepError(
                status_code=422,
                detail={
                    "code": "setup_step_blocked",
                    "message": "这一步还不能完成",
                    "blockers": blockers,
                },
            )
    if state is None or state.status != status:
        assert principal.user_id is not None
        state = state or SetupStepState(
            org_id=principal.org_id,
            step_key=key,
            status=status,
            updated_by_user_id=principal.user_id,
        )
        state.status = status
        state.updated_by_user_id = principal.user_id
        state.updated_at = utc_now()
        session.add(state)
        record_audit(
            session,
            org_id=principal.org_id,
            actor_type=principal.actor_type,
            actor_id=str(principal.user_id),
            action=f"setup.step_{status.value}",
            target_type="setup_step",
            target_id=key,
            details={"step_key": key},
        )
    session.flush()
    setup, _ = _persist_terminal_if_complete(
        session, principal.org_id, principal.user_id
    )
    if commit:
        session.commit()
    else:
        session.flush()
    return setup


def _sync_terminal_marker(
    session: Session, org_id: UUID, actor_user_id: UUID | None
) -> None:
    _persist_terminal_if_complete(session, org_id, actor_user_id)


register_setup_sync_hook(_sync_terminal_marker)


from app.domains.chat_runtime.store import (  # noqa: E402
    register_setup_completion_checker as _register_setup_completion_checker,
)

_register_setup_completion_checker(
    lambda session, org_id: read_setup(session, org_id).completed
)
