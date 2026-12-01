import logging
from collections.abc import Callable
from dataclasses import replace
from uuid import UUID

from fastapi import HTTPException
from pydantic import JsonValue
from sqlmodel import Session

from app.authz.deps import get_org_principal
from app.authz.principal import Principal
from app.domains import manager_tools
from app.domains.base import utc_now
from app.domains.bot import attachments, delivery, project_drafts, store, tools
from app.domains.bot import schemas as s
from app.domains.bot.admission import begin_turn
from app.domains.bot.levels import name_levels
from app.domains.bot.models import BotSession
from app.domains.bot.presentation import manual_failure
from app.domains.bot.prompts import system_prompt
from app.domains.capacity import assistant as capacity
from app.domains.change_request import employee
from app.domains.change_request.models import ReviewVia
from app.domains.chat_runtime.presentation import DEADLINE_MESSAGE as DEADLINE_MESSAGE
from app.domains.chat_runtime.turn import PiTurnSpec, TurnErrorCopy, execute_turn
from app.domains.inbox import service as inbox
from app.domains.model import pi_client
from app.domains.model.service import model_config, read_setting, supports_images
from app.domains.org.service import lock_org
from app.domains.review import direct
from app.i18n import tr
from app.models import User

logger = logging.getLogger(__name__)
BOT_ERROR_COPY = TurnErrorCopy(
    drafting_priority="正在起草画像，请稍后再试",
    busy="当前请求较多，请稍后再试",
    rate_limited="每小时 30 轮已用完，{retry_time} 恢复",
    quota_paused="模型额度暂时用完，预计 {retry_time} 恢复",
    model_unavailable="模型服务暂时不可用，请稍后再试",
)


def _save(
    db: Session,
    session: BotSession,
    messages: list[s.Message],
    steps: list[s.ToolStep] | None = None,
    principal: Principal | None = None,
    *,
    scope: dict[str, JsonValue] | None = None,
    confirmed_card_id: UUID | None = None,
) -> s.TurnResponse:
    response = s.TurnResponse(messages=messages, steps=steps or [])
    payload = response.model_dump(mode="json")
    draft_payloads: dict[str, JsonValue] = {
        str(m.card_id): m._collab_draft_payload
        for m in messages
        if isinstance(m, s.CapacityCard)
        and m.kind == "collab_patch"
        and m._collab_draft_payload is not None
    }
    if draft_payloads:
        payload["collab_draft_payloads"] = draft_payloads
    if scope is None and principal is not None:
        scope = store.session_scope(db, principal)
    if scope is not None:
        payload["scope"] = scope
    if confirmed_card_id is not None:
        payload["confirmed_card_id"] = str(confirmed_card_id)
    store.append_message(
        db,
        session,
        "assistant",
        payload,
    )
    response._principal = principal
    response._scope = scope
    return delivery.protect(db, response)


def turn(
    db: Session,
    p: Principal,
    session_id: UUID,
    text: str,
    *,
    attachment_ids: list[UUID] | None = None,
    stream: pi_client.TurnStream | None = None,
    on_started: Callable[[], None] | None = None,
) -> s.TurnResponse:
    session = store.get_session(db, p, session_id)
    setting = read_setting(db, p.org_id)
    snapshot, model_input, notice = attachments.prepare(
        db, p, "bot", session_id, attachment_ids or [], text
    )
    user_payload = s.UserMessage(text=text, attachments=snapshot).model_dump(
        mode="json", exclude_defaults=True
    )
    steps: list[s.ToolStep] = []
    cards: list[s.Message] = []
    drafted_ids: list[UUID] = []
    decided_review_ids: list[UUID] = []
    refreshed_forecast = [False]
    project_draft_attempted = False
    project_draft_error: str | None = None
    # Keep the scope that admitted inherited state, not a later persistence snapshot.
    scope = store.session_scope(db, p)
    visible_scope = dict(scope)
    employee_ids: set[str] = set()
    collab_employee_ids: set[str] = set()
    session_state: dict[str, JsonValue] | None = None

    def report_reads(ids: set[str]) -> None:
        employee_ids.update(ids)
        read_ids: list[JsonValue] = []
        read_ids.extend(sorted(employee_ids))
        scope["read_employee_ids"] = read_ids

    def report_collab_reads(ids: set[str]) -> None:
        collab_employee_ids.update(ids)
        collab_ids: list[JsonValue] = []
        collab_ids.extend(sorted(collab_employee_ids))
        scope["collab_read_employee_ids"] = collab_ids

    def call(name: str, args: dict[str, JsonValue]) -> JsonValue:
        nonlocal project_draft_attempted, project_draft_error
        title = tr(
            tools.TITLES.get(
                name,
                tools.COORDINATION_TITLES.get(
                    name, capacity.TITLES.get(name, "不允许的工具")
                ),
            )
        )
        if stream:
            stream.check()
            stream.on_tool(title, "start", True)
        reported = False
        collab_reported = False

        def on_read(ids: set[str]) -> None:
            nonlocal reported
            reported = True
            report_reads(ids)

        def on_collab_read(ids: set[str]) -> None:
            nonlocal collab_reported
            collab_reported = True
            report_collab_reads(ids)

        try:
            result = tools.call(
                db,
                p,
                session,
                cards,
                name,
                args,
                on_read=on_read,
                on_collab_read=on_collab_read,
                drafted_ids=drafted_ids,
                decided_review_ids=decided_review_ids,
                turn_text=text,
                refreshed_forecast=refreshed_forecast,
            )
        except Exception:
            steps.append(s.ToolStep(name=title, ok=False))
            if stream:
                stream.on_tool(title, "end", False)
            raise
        finally:
            if not reported and not collab_reported:
                # Unknown tools retain both admission and post-call visibility.
                for current_scope in (visible_scope, store.session_scope(db, p)):
                    ids = current_scope["visible_employee_ids"]
                    if isinstance(ids, list):
                        report_reads({str(id) for id in ids})
        ok = not (isinstance(result, dict) and "error" in result)
        if (
            tools._PHASE5A_LEGACY_BOT_TOOLS_TEST_COMPAT
            and name == "coordination"
            and args.get("function") == "prepare_project_draft"
        ):
            project_draft_attempted = True
            error = result.get("error") if isinstance(result, dict) else None
            project_draft_error = error if isinstance(error, str) else None
        steps.append(s.ToolStep(name=title, ok=ok))
        if stream:
            stream.on_tool(title, "end", ok)
        return result

    def on_text(chunk: str) -> None:
        if stream and not project_draft_attempted:
            stream.on_text(chunk)

    def before_admit() -> None:
        nonlocal session_state
        scope.pop("visible_employee_ids")
        scope.pop("collab_visible_employee_ids", None)
        scope["read_scope_format"] = store.READ_SCOPE_FORMAT
        report_reads(set())
        session_state = store.state_for_turn(
            db,
            p,
            session,
            scope=visible_scope,
            on_read=report_reads,
            on_collab_read=report_collab_reads,
        )

    def on_admitted() -> s.TurnResponse | None:
        if on_started:
            try:
                on_started()
            except Exception:
                logger.warning("Bot processing receipt failed")
        if setting is None or not setting.enabled or not setting.model:
            return _save(
                db,
                session,
                [
                    manual_failure(
                        db,
                        p,
                        "\n".join(
                            filter(
                                None,
                                [
                                    notice,
                                    tr(
                                        "工作助手需要先配置模型，你也可以在「我的画像」直接修改"
                                    ),
                                ],
                            )
                        ),
                        intent_text=text,
                    )
                ],
                principal=p,
                scope=scope,
            )
        return None

    def build_turn() -> PiTurnSpec:
        config = model_config(setting)
        images = []
        active_notice = notice
        if active_notice and supports_images(config):
            images = attachments.model_images(db, p, "bot", session_id, snapshot)
            active_notice = ""
        return PiTurnSpec(
            config=config,
            images=images,
            session_state=session_state,
            system_prompt=system_prompt(db, p, session.channel, session),
            input_text=tools.redact_text(model_input),
            tools=tools.definitions(p, db=db, channel=session.channel),
            on_tool_call=call,
            stream=replace(stream, on_text=on_text, on_tool=lambda *_: None)
            if stream
            else None,
            notice=active_notice,
        )

    def on_success(result: pi_client.TurnResult, active_notice: str) -> s.TurnResponse:
        store.save_scoped_state(db, p, session, result.session_state, scope=scope)
        messages: list[s.Message] = []
        reply_text = project_draft_error if project_draft_attempted else result.text
        if active_notice or reply_text:
            messages.append(
                s.TextMessage(text="\n".join(filter(None, [active_notice, reply_text])))
            )
        messages.extend(cards)
        if stream:
            stream.check()
        return _save(db, session, messages, steps, principal=p, scope=scope)

    def build_fallback(reply_text: str, model_unavailable: bool) -> s.TurnResponse:
        return s.TurnResponse(
            messages=[
                manual_failure(db, p, reply_text, intent_text=text)
                if model_unavailable
                else s.TextMessage(text=reply_text)
            ]
        )

    def save_fallback(response: s.TurnResponse) -> s.TurnResponse:
        return _save(db, session, response.messages, steps, principal=p, scope=scope)

    return execute_turn(
        db,
        p,
        session,
        user_payload,
        notice=notice,
        stream=stream,
        logger=logger,
        error_copy=BOT_ERROR_COPY,
        begin_turn_fn=begin_turn,
        before_admit=before_admit,
        on_admitted=on_admitted,
        build_turn=build_turn,
        on_success=on_success,
        on_cancelled=lambda: s.TurnResponse(messages=[]),
        build_fallback=build_fallback,
        save_fallback=save_fallback,
    )


def act(
    db: Session,
    p: Principal,
    session_id: UUID,
    action: s.Action,
    *,
    client_name: str = "内置助手",
    commit: bool = True,
    web_project_confirmation: bool = False,
) -> s.TurnResponse:
    if isinstance(action, s.ProjectDraftAction):
        if not web_project_confirmation:
            raise project_drafts.DraftUnavailable()
        lock_org(db, p.org_id, read=True)
        user = db.get(User, p.user_id, populate_existing=True) if p.user_id else None
        if user is None or not user.is_active:
            raise store.BotSessionNotFound()
        p = get_org_principal(p.org_id, user, db)
    session = store.get_session(db, p, session_id, lock=True)
    if isinstance(action, s.ProjectDraftAction):
        project_drafts.require_unfrozen()
    if session.lease_until and session.lease_until > utc_now():
        return s.TurnResponse(
            messages=[s.TextMessage(text=tr("当前请求较多，请稍后再试"))]
        )
    cards = [
        card
        for message in store.messages_for(db, session)
        if message.role == "assistant" and isinstance(message.payload, dict)
        for card in s.TurnResponse.model_validate(message.payload).messages
    ]
    confirmed_card_id: UUID | None = None
    messages: list[s.Message]
    if isinstance(action, s.ProjectDraftAction):
        messages = [project_drafts.confirm(db, p, session, cards, action)]
    elif isinstance(action, s.CapacityAction):
        target_card = next(
            (
                c
                for c in reversed(cards)
                if isinstance(c, s.CapacityCard) and c.card_id == action.card_id
            ),
            None,
        )
        if target_card is not None and target_card.kind == "collab_patch":
            raise HTTPException(
                403, tr("协作确认与审批仅限网页端操作，请前往网页处理。")
            )
        messages = [
            capacity.act(
                db, p, session, cards, action, on_plan_reply=tools.confirm_plan_reply
            )
        ]
    elif isinstance(action, s.ProfileEditAction):
        edit_card = next(
            (
                c
                for c in cards
                if isinstance(c, s.ProfileEditCard) and action in c.actions
            ),
            None,
        )
        if edit_card is None:
            raise employee.RequestConflict("请重新查看画像修改确认卡")
        team_principal = replace(p, is_org_admin=False)
        tools.team_member(db, team_principal, edit_card.employee_id)
        if action.action == "continue_profile_edit":
            direct.preview_direct_edit(
                team_principal, db, edit_card.employee_id, edit_card.edit
            )
            messages = [s.TextMessage(text=tr("请告诉我需要修改的内容"))]
        else:
            direct.direct_edit(
                team_principal,
                db,
                edit_card.employee_id,
                edit_card.edit,
                via="bot",
                client_name=session.channel,
                commit=False,
            )
            confirmed_card_id = action.card_id
            messages = [s.TextMessage(text=tr("画像已发布，已通知员工"))]
    elif isinstance(action, s.ReviewAction):
        card = next(
            (c for c in cards if isinstance(c, s.ReviewCard) and action in c.actions),
            None,
        )
        if card is None:
            raise employee.RequestConflict("请重新查看审批卡片")
        if action.action == "continue_review":
            review = manager_tools.get_review(p, db, action.request_id)
            if review.revision != action.revision:
                raise employee.RequestConflict("内容已更新，请刷新查看")
            messages = [s.TextMessage(text=tr("请告诉我需要修改的决定或原因"))]
        else:
            manager_tools.decide_review_items(
                p,
                db,
                action.request_id,
                action.revision,
                card.decisions,
                via=ReviewVia.WEB if session.channel == "web" else ReviewVia.IM,
                client_name=session.channel,
            )
            confirmed_card_id = action.card_id
            messages = [
                s.TextMessage(
                    text=tr("审批决定已保存，请在网页查看结果"), review_link="/reviews"
                )
            ]
    elif isinstance(action, s.QuestionAction):
        inbox.read_question(p, db, action.question_id)
        if not any(
            isinstance(c, s.QuestionCard)
            and c.id == action.question_id
            and "answer_question" in c.actions
            for c in cards
        ):
            raise employee.RequestConflict("请重新查看问题")
        question = inbox.answer_question(p, db, action.question_id, action.answer)
        messages = [tools.question_card(s.Question.model_validate(question))]
    else:
        confirming = action.action == "confirm_submit"
        preview = employee.preview(p, db, action.request_id, for_submission=confirming)
        if preview.revision != action.revision:
            raise employee.RequestConflict("内容已更新，请重新预览")
        matching_cards = [
            c
            for c in cards
            if isinstance(c, (s.PreviewCard, s.StatusCard))
            and (
                any(
                    a.action == action.action
                    and a.request_id == action.request_id
                    and a.revision == action.revision
                    for a in c.actions
                )
                if action.action == "continue_editing"
                else action in c.actions
            )
        ]
        if not matching_cards:
            raise employee.RequestConflict("内容已更新，请重新预览")
        immediate_retractions = {
            i.after.capability.key
            for i in preview.items
            if confirming
            and i.submission_notice == employee.IMMEDIATE_RETRACTION_NOTICE
        }
        if action.action == "continue_editing":
            messages = [s.TextMessage(text=tr("请告诉我需要修改的内容"))]
        # Legacy previews can share the same confirmation action.
        elif (
            action.policy_version in (None, preview.policy_version)
            and immediate_retractions
            and not all(
                isinstance(card, s.PreviewCard)
                and immediate_retractions.issubset(
                    i.after.capability.key
                    for i in card.items
                    if i.submission_notice == employee.IMMEDIATE_RETRACTION_NOTICE
                )
                for card in matching_cards
            )
        ):
            messages = [tools.preview_card(db, p, action.request_id, preview)]
        else:
            try:
                request = (
                    employee.submit(
                        p,
                        db,
                        action.request_id,
                        action.revision,
                        "bot",
                        client_name,
                        base_revision=action.base_revision,
                        policy_version=action.policy_version,
                    )
                    if confirming
                    else employee.withdraw(p, db, action.request_id)
                )
                messages = [
                    tools.status_card(
                        name_levels(db, p, s.Request.model_validate(request))
                    )
                ]
            except employee.ApprovalPolicyChanged as exc:
                messages = [
                    s.TextMessage(text=tr(exc.message)),
                    tools.preview_card(db, p, action.request_id, exc.preview),
                ]
            except employee.StaleInitialDraft as exc:
                messages = [
                    s.TextMessage(text=tr(exc.message)),
                    tools.preview_card(db, p, action.request_id),
                ]
    response = (
        _save(db, session, messages, None, p, confirmed_card_id=confirmed_card_id)
        if confirmed_card_id is not None
        else _save(db, session, messages, None, p)
    )
    if commit:
        db.commit()
    return response
