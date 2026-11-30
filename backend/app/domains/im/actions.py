import asyncio
import secrets
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from typing import cast
from uuid import UUID

from pydantic import JsonValue, TypeAdapter, ValidationError
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains.base import utc_now
from app.domains.bot import attachments, core, delivery, store
from app.domains.bot import schemas as s
from app.domains.bot.models import BotMessage, BotSession
from app.domains.bot.settings import read_settings
from app.domains.chat_runtime.schemas import MessagePublic
from app.domains.im import rendering
from app.domains.im.adapters.base import Adapter, Event, ImError
from app.domains.im.models import ImAction
from app.domains.inbox.service import read_question
from app.i18n import Locale, current_locale, tr, use_locale

FEISHU_SEND_TIMEOUT_SECONDS: float = 10.0


@dataclass
class Reply:
    session_id: UUID
    response: s.TurnResponse
    clear_buttons: bool = False
    locale: Locale = field(default_factory=current_locale.get)


def conversation(db: Session, p: Principal, event: Event, identity: str) -> BotSession:
    row = db.exec(
        select(BotSession)
        .where(
            BotSession.org_id == p.org_id,
            BotSession.employee_id == p.employee_id,
            BotSession.channel == event.platform,
            BotSession.external_chat_id == event.external_chat_id,
            BotSession.bot_identity == identity,
            BotSession.last_activity_at > utc_now() - timedelta(hours=2),
        )
        .order_by(col(BotSession.last_activity_at).desc())
        .limit(1)
    ).first()
    return row or store.create_session(
        db, p, event.platform, event.external_chat_id, identity
    )


def text(
    db: Session,
    p: Principal,
    event: Event,
    identity: str,
    *,
    on_started: Callable[[], None] | None = None,
) -> Reply:
    session = conversation(db, p, event, identity)
    attachment_ids = []
    text = event.text or ""
    if event.attachment:
        attachment = attachments.save_bytes(
            db,
            p,
            "bot",
            session.id,
            event.attachment.filename,
            event.attachment.content,
        )
        attachment_ids = [attachment.id]
        text = text or tr("我发送了文件：{filename}", filename=attachment.filename)
    body = s.TurnInput(text=text)
    if session.pending_question_id and not attachment_ids:
        question = read_question(p, db, session.pending_question_id)
        if question.status != "open":
            session.pending_question_id = None
            db.add(session)
            db.commit()
            return Reply(
                session.id,
                s.TurnResponse(
                    messages=[
                        s.TextMessage(
                            text=tr("该问题已在其他入口处理，请重新发送消息继续对话。")
                        )
                    ]
                ),
            )
        response = core.act(
            db,
            p,
            session.id,
            s.QuestionAction(
                action="answer_question",
                question_id=session.pending_question_id,
                answer=body.text,
            ),
            commit=False,
        )
        if not session.lease_until or session.lease_until <= utc_now():
            session.pending_question_id = None
            db.add(session)
        db.commit()
    else:
        response = core.turn(
            db,
            p,
            session.id,
            body.text,
            attachment_ids=attachment_ids,
            on_started=on_started,
        )
    return Reply(session.id, response)


_SIBLING_ACTION_GROUPS = (
    frozenset({"confirm_submit", "continue_editing"}),
    frozenset({"confirm_profile_edit", "continue_profile_edit"}),
    frozenset({"confirm_review", "continue_review"}),
    frozenset({"confirm_capacity", "cancel_capacity"}),
)


def _sibling_group(action_name: object) -> frozenset[str] | None:
    if not isinstance(action_name, str):
        return None
    return next((g for g in _SIBLING_ACTION_GROUPS if action_name in g), None)


def _card_matches(card: s.Message, act: dict[str, JsonValue]) -> bool:
    cid, rid, qid = act.get("card_id"), act.get("request_id"), act.get("question_id")
    if cid is not None and isinstance(
        card, (s.CapacityCard, s.ReviewCard, s.ProfileEditCard, s.ProjectDraftCard)
    ):
        return str(card.card_id) == str(cid)
    if rid is not None and isinstance(card, (s.PreviewCard, s.StatusCard)):
        return str(
            card.request_id if isinstance(card, s.PreviewCard) else card.id
        ) == str(rid)
    return (
        qid is not None
        and isinstance(card, s.QuestionCard)
        and str(card.id) == str(qid)
    )


def _is_complete_scope(sc: object) -> bool:
    if not isinstance(sc, dict):
        return False
    if not isinstance(sc.get("managed_department_ids"), list):
        return False
    if "read_employee_ids" in sc:
        if (
            not isinstance(sc.get("read_employee_ids"), list)
            or sc.get("read_scope_format") != store.READ_SCOPE_FORMAT
        ):
            return False
    elif not isinstance(sc.get("visible_employee_ids"), list):
        return False
    if "collab_read_employee_ids" in sc and not isinstance(
        sc.get("collab_visibility_mode"), str
    ):
        return False
    return True


def _scope_changed_for_action(
    db: Session,
    p: Principal,
    session: BotSession,
    action: dict[str, JsonValue],
    raw_messages: list[MessagePublic],
    filtered_messages: list[MessagePublic],
) -> bool:
    current = store.session_scope(db, p)
    saved = store.load_state(db, session, scoped=True)
    if isinstance(saved, dict):
        if "scope" in saved:
            if not _is_complete_scope(saved["scope"]) or store.scope_shrank(
                saved["scope"], current
            ):
                return True
        elif store.scope_shrank(
            None,
            current,
            legacy_sensitive=store._legacy_sensitive(raw_messages, saved),
        ):
            return True
    filtered_by_id = {m.id: m for m in filtered_messages}
    for msg in reversed(raw_messages):
        if msg.role != "assistant" or not isinstance(msg.payload, dict):
            continue
        if not any(
            _card_matches(c, action)
            for c in s.TurnResponse.model_validate(msg.payload).messages
        ):
            continue
        fmsg = filtered_by_id.get(msg.id)
        if fmsg is None or not isinstance(fmsg.payload, dict):
            return True
        if not any(
            _card_matches(c, action)
            for c in s.TurnResponse.model_validate(fmsg.payload).messages
        ):
            return True
        sc = msg.payload.get("scope")
        if sc is not None:
            return not _is_complete_scope(sc) or store.scope_shrank(sc, current)
        return False
    return False


def callback(db: Session, p: Principal, event: Event, identity: str) -> Reply | str:
    if event.message_id:
        card_rows = list(
            db.exec(
                select(ImAction)
                .where(
                    ImAction.org_id == p.org_id,
                    ImAction.platform == event.platform,
                    ImAction.bot_identity == identity,
                    ImAction.employee_id == p.employee_id,
                    ImAction.external_chat_id == event.external_chat_id,
                    ImAction.message_id == event.message_id,
                )
                .order_by(col(ImAction.token))
                .with_for_update()
            ).all()
        )
        row = next((r for r in card_rows if r.token == event.token), None)
        group = _sibling_group(row.action.get("action")) if row is not None else None
        already_handled = bool(
            group
            and row is not None
            and any(
                r.session_id == row.session_id
                and r.consumed_at is not None
                and r.action.get("action") in group
                for r in card_rows
            )
        )
    else:
        row = db.exec(
            select(ImAction)
            .where(
                ImAction.token == event.token,
                ImAction.org_id == p.org_id,
                ImAction.platform == event.platform,
                ImAction.bot_identity == identity,
                ImAction.employee_id == p.employee_id,
                ImAction.external_chat_id == event.external_chat_id,
                ImAction.message_id == event.message_id,
            )
            .with_for_update()
        ).one_or_none()
        already_handled = row is not None and row.consumed_at is not None
    if row is None or row.expires_at <= utc_now():
        return tr("按钮无效或已过期，请重新查看。")
    if row.consumed_at or already_handled:
        return Reply(
            row.session_id,
            s.TurnResponse(messages=[s.TextMessage(text=tr("已处理"))]),
            True,
        )
    session = store.get_session(db, p, row.session_id, lock=True)
    if (
        session.channel != event.platform
        or session.bot_identity != identity
        or session.external_chat_id != event.external_chat_id
    ):
        return tr("按钮无效或已过期，请重新查看。")
    if session.lease_until and session.lease_until > utc_now():
        return tr("当前请求较多，请稍后再试")
    if session.last_activity_at <= utc_now() - timedelta(hours=2):
        return tr("会话已过期，请重新开始对话。")
    raw_messages = store.messages_for(db, session)
    filtered_messages = store.list_messages(db, p, session.id)
    if _scope_changed_for_action(
        db, p, session, row.action, raw_messages, filtered_messages
    ):
        return tr("你的权限已变化，这条之前的回复已隐藏，请重新提问")
    raw_action = row.action.get("action")
    if not isinstance(raw_action, str) or "collab" in raw_action:
        return tr("协作确认与审批仅限网页端操作，请前往网页处理。")
    cards = [
        c
        for m in filtered_messages
        if m.role == "assistant" and isinstance(m.payload, dict)
        for c in s.TurnResponse.model_validate(m.payload).messages
    ]
    if raw_action == "answer_question":
        question_id = UUID(str(row.action["question_id"]))
        if not any(
            isinstance(c, s.QuestionCard)
            and c.id == question_id
            and "answer_question" in c.actions
            for c in cards
        ):
            return tr("请重新查看问题。")
        read_question(p, db, question_id)
        session.pending_question_id = question_id
        session.last_activity_at = utc_now()
        db.add(session)
        response = s.TurnResponse(messages=[s.TextMessage(text=tr("请发送你的回答"))])
    else:
        try:
            validated_action = cast(
                s.Action, TypeAdapter(s.Action).validate_python(row.action)
            )
        except ValidationError:
            return tr("协作确认与审批仅限网页端操作，请前往网页处理。")
        if isinstance(validated_action, s.ProjectDraftAction) or (
            isinstance(validated_action, s.CapacityAction)
            and any(
                isinstance(c, s.CapacityCard)
                and c.card_id == validated_action.card_id
                and c.kind == "collab_patch"
                for c in cards
            )
        ):
            return tr("协作确认与审批仅限网页端操作，请前往网页处理。")
        response = core.act(
            db,
            p,
            session.id,
            validated_action,
            client_name=f"内置助手（{ {'telegram': 'Telegram', 'feishu': '飞书', 'wecom': '企业微信', 'slack': 'Slack'}[event.platform] }）",
            commit=False,
        )
    # Commit consumption with the core's business writes, never before them.
    row.consumed_at = utc_now()
    db.add(row)
    db.commit()
    return Reply(session.id, response, True)


async def deliver(
    db: Session,
    p: Principal,
    event: Event,
    identity: str,
    reply: Reply,
    adapter: Adapter,
) -> None:
    pending = list(reply.response.messages)
    with use_locale(reply.locale):
        while pending:
            async with delivery.in_thread(
                _message(db, p, event, identity, reply, pending)
            ) as (body, rows, links):
                buttons = [
                    (tr(rendering.LABELS[str(r.action["action"])]), r.token)
                    for r in rows
                ]
                try:
                    async with asyncio.timeout(
                        FEISHU_SEND_TIMEOUT_SECONDS
                        if event.platform == "feishu"
                        else None
                    ):
                        if links:
                            message_id = await adapter.render(
                                event.external_chat_id, body, buttons, links=links
                            )
                        else:
                            message_id = await adapter.render(
                                event.external_chat_id, body, buttons
                            )
                except TimeoutError:
                    raise ImError("timeout", retryable=True) from None
                for row in rows:
                    row.message_id = message_id


@contextmanager
def _message(
    db: Session,
    p: Principal,
    event: Event,
    identity: str,
    reply: Reply,
    pending: list[s.Message],
) -> Generator[tuple[str, list[ImAction], list[tuple[str, str]]]]:
    try:
        session = store.get_session(db, p, reply.session_id)
        employee_id, session_id = session.employee_id, session.id
        days = read_settings(db, p.org_id).retention_days
        created_at = db.exec(
            select(BotMessage.created_at)
            .where(
                BotMessage.org_id == p.org_id,
                BotMessage.session_id == session.id,
                BotMessage.role == "assistant",
            )
            .order_by(col(BotMessage.created_at).desc())
            .limit(1)
        ).first()
        expires = (created_at or session.last_activity_at) + (
            timedelta(days=days) if days else timedelta(hours=2)
        )
        db.rollback()
        with delivery.guard(db, reply.response) as response:
            if response is not reply.response:
                reply.response = response
                pending[:] = response.messages
            message = pending.pop(0)
            body, offered = rendering.render(message)
            rows = [
                ImAction(
                    token=secrets.token_urlsafe(16),
                    org_id=p.org_id,
                    platform=event.platform,
                    bot_identity=identity,
                    employee_id=employee_id,
                    session_id=session_id,
                    external_chat_id=event.external_chat_id,
                    message_id="",
                    action=action,
                    expires_at=expires,
                )
                for action in offered
            ]
            links = (
                rendering.plan_links(message)
                if event.platform in ("feishu", "slack")
                else []
            )
            yield body, rows, links
        for row in rows:
            db.add(row)
        db.commit()
    finally:
        db.rollback()
