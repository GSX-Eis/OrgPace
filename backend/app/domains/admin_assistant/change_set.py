"""Only explicit HTTP actions may apply a proposed administrative change."""

import json
from datetime import timedelta
from inspect import isawaitable
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, JsonValue, RootModel, ValidationError
from sqlmodel import Session, col, select

from app.authz.policies import OrgAdminRequired
from app.authz.principal import Principal
from app.core.secrets import decrypt_secret, encrypt_secret
from app.domains.account.service import AccountError
from app.domains.admin_assistant import (
    dictionary_materials,
    materials,
    people,
    registry,
    roster_materials,
    store,
)
from app.domains.admin_assistant.models import AdminAssistantSession, AdminChangeSet
from app.domains.admin_assistant.outputs import (
    AccountsOutput,
    OneTimeOutput,
    PasswordOutput,
)
from app.domains.admin_assistant.people import DisableArgs
from app.domains.admin_assistant.schemas import (
    AdminTurnResponse,
    ChangeSetApplied,
    ChangeSetCard,
    ChangeSetPublic,
    Impact,
    ProposeChanges,
    SecretInputCard,
)
from app.domains.base import utc_now
from app.domains.capability.proposals import ProposalConflict
from app.domains.capability.service import DictionaryConflict
from app.domains.change_request.employee import (
    EmployeeRecordNotFound,
    InvalidItems,
    RequestConflict,
)
from app.domains.change_request.import_json import InvalidImport
from app.domains.change_request.schemas import limit_validation_message
from app.domains.chat_runtime import store as messages
from app.domains.chat_runtime.schemas import TextMessage
from app.domains.im.settings import InvalidImSetting
from app.domains.model.service import InvalidModelSetting
from app.domains.org.roster.service import RosterError
from app.domains.org.roster.single import Offboard
from app.domains.org.service import lock_org
from app.domains.review.direct import SelfDirectEditForbidden
from app.domains.source.identities import IdentityConflict, InvalidIdentityEmployee
from app.domains.source.import_records import InvalidWorkRecords
from app.domains.source.service import InvalidSourceSetting
from app.domains.source.sync import SyncError
from app.i18n import tr


class ChangeSetError(HTTPException):
    def __init__(self, message: str, status_code: int = 409) -> None:
        super().__init__(status_code, tr(message))


def _lock_org(db: Session, principal: Principal) -> None:
    # Manual settings writes take the same lock; snapshots must stay valid until commit.
    lock_org(db, principal.org_id)
    db.expire_all()


def get(
    db: Session, principal: Principal, id: UUID, *, lock: bool = False
) -> AdminChangeSet:
    query = (
        select(AdminChangeSet)
        .where(
            AdminChangeSet.id == id,
            AdminChangeSet.org_id == principal.org_id,
            AdminChangeSet.created_by_user_id == principal.user_id,
        )
        .execution_options(populate_existing=True)
    )
    row = db.exec(query.with_for_update() if lock else query).one_or_none()
    if row is None or not principal.is_org_admin:
        raise ChangeSetError("找不到这份改动", 404)
    return row


def public(row: AdminChangeSet) -> ChangeSetPublic:
    result = ChangeSetPublic.model_validate(row, from_attributes=True)
    for item in result.items:
        # Legacy dictionary cards retain the editor's publication and undo rules.
        if item.function == "import_capability_dictionary":
            item.function = "update_capability_dictionary"
        entry = registry.FUNCTIONS.get(item.function)
        if entry and entry.risk == "high":
            # Drafts saved before a function became high risk follow the current rule.
            item.risk = "high"
        item.title = tr(entry.description) if entry else tr("管理改动")
        item.testable = entry is not None and entry.test is not None
    return result


def _with_secrets(
    entry: registry.AdminFunction, args: dict[str, JsonValue], values: dict[str, str]
) -> BaseModel:
    if entry.file_field and not values.get(entry.file_field):
        raise ChangeSetError("文件已失效，请重新上传", 422)
    try:
        return entry.input_model.model_validate(
            {**args, **{f: values[f] for f in entry.private_fields if f in values}}
        )
    except ValueError:
        raise ChangeSetError("请先用安全输入框填写有效的密钥", 422) from None


async def test_connection(
    db: Session, principal: Principal, id: UUID, item: int
) -> registry.ConnectionTestResult:
    row = get(db, principal, id)
    if row.status != "draft":
        raise ChangeSetError("这份改动已结束，请重新起草")
    if item >= len(row.items):
        raise ChangeSetError("找不到这项改动", 422)
    change = public(row).items[item]
    entry = registry.FUNCTIONS[change.function]
    if entry.test is None:
        raise ChangeSetError("这项改动不支持测试连接", 422)
    try:
        values = json.loads(decrypt_secret(row.secrets)) if row.secrets else {}
        args = _with_secrets(entry, change.args, values)
        result = entry.test(db, principal, args)
        if isawaitable(result):
            result = await result
    except Exception:
        # Test failures must never echo an upstream exception or secret value.
        result = registry.ConnectionTestResult(
            ok=False, message=tr("连接失败，请检查配置或稍后重试")
        )
    messages.append_message(
        db,
        store.get_session(db, principal, row.session_id),
        "assistant",
        AdminTurnResponse(
            messages=[
                TextMessage(
                    text=tr("测试连接：成功")
                    if result.ok
                    else tr("测试连接：失败，{message}", message=tr(result.message))
                )
            ]
        ).model_dump(mode="json"),
    )
    db.commit()
    return result


def list_drafts(
    db: Session,
    principal: Principal,
    function: str,
    status: Literal["draft"] = "draft",
    session_id: UUID | None = None,
) -> list[ChangeSetPublic]:
    if not principal.is_org_admin:
        raise ChangeSetError("找不到这份改动", 404)
    if session_id is not None:
        store.get_session(db, principal, session_id)
    current_session = (
        select(AdminAssistantSession.id)
        .where(
            AdminAssistantSession.org_id == principal.org_id,
            AdminAssistantSession.user_id == principal.user_id,
        )
        .order_by(
            col(AdminAssistantSession.started_at).desc(),
            col(AdminAssistantSession.id).desc(),
        )
        .limit(1)
        .scalar_subquery()
    )
    rows = db.exec(
        select(AdminChangeSet)
        .where(
            AdminChangeSet.org_id == principal.org_id,
            AdminChangeSet.created_by_user_id == principal.user_id,
            AdminChangeSet.session_id
            == (session_id if session_id is not None else current_session),
            AdminChangeSet.status == status,
        )
        .order_by(col(AdminChangeSet.updated_at).desc(), col(AdminChangeSet.id).desc())
    ).all()
    # Keep the whole change set: confirming a page must still confirm all its items.
    return [
        public(row) for row in rows if any(i["function"] == function for i in row.items)
    ]


def _entry(
    name: str, args: dict[str, JsonValue]
) -> tuple[registry.AdminFunction, BaseModel]:
    entry = registry.FUNCTIONS.get(name)
    if name in ("apply_roster_import", "import_capability_dictionary"):
        raise ChangeSetError("这个操作已下线，请重新发起", 422)
    if (
        entry is None
        or entry.kind != "change"
        or "org_id" in args
        or ("user_id" in args and "user_id" not in entry.input_model.model_fields)
    ):
        raise ChangeSetError("改动功能或参数不正确，不能指定身份或企业", 422)
    if entry.file_field and entry.file_field in args:
        raise ChangeSetError("文件内容只能通过上传框提交", 422)
    if set(entry.secret_fields) & args.keys():
        raise ChangeSetError("请用安全输入框填写密钥", 422)
    if name == "update_im_setting" and args.get("platform", "feishu") != "feishu":
        raise ChangeSetError(
            "助手只支持飞书，企业微信、Telegram 和 Slack 请到网页上修改", 422
        )
    # Validate ordinary fields now; secret values are validated again at application.
    try:
        return entry, entry.input_model.model_validate(
            {**args, **dict.fromkeys(entry.private_fields, "pending-secure-input")}
        )
    except ValueError as error:
        if isinstance(error, ValidationError):
            messages: list[str] = []
            for issue in error.errors():
                location = issue["loc"]
                field = str(location[-1]) if location else ""
                limit = limit_validation_message(issue)
                if limit:
                    message = limit.split("：", 1)[-1]
                    label = {
                        "basis": tr("补充说明"),
                        "uncertainty": tr("待核实点"),
                    }.get(field)
                    if label:
                        message = label + message.removeprefix("说明")
                elif name == "draft_profiles_from_material" and field == "level":
                    index = location[-2] if len(location) > 1 else None
                    message = (
                        tr("第 {index} 项请选择等级", index=index + 1)
                        if isinstance(index, int)
                        else tr("请选择等级")
                    )
                elif field == "people" and issue["type"] == "too_long":
                    message = tr(
                        "一次最多整理 {max} 人",
                        max=issue.get("ctx", {}).get("max_length", 50),
                    )
                elif (
                    name == "draft_dictionary_from_material"
                    and "等级编码重复" in issue["msg"]
                ):
                    message = tr("等级编码重复")
                elif (
                    name == "draft_dictionary_from_material"
                    and issue["type"] == "string_pattern_mismatch"
                ):
                    message = tr("能力或等级编码格式有误，请使用小写字母、数字和下划线")
                else:
                    continue
                if (
                    location[:1] == ("people",)
                    and len(location) > 1
                    and isinstance(location[1], int)
                ):
                    message = tr(
                        "第 {index} 人：{message}",
                        index=location[1] + 1,
                        message=message,
                    )
                messages.append(message)
            if messages:
                raise ChangeSetError(
                    tr("；").join(dict.fromkeys(messages)), 422
                ) from None
        raise ChangeSetError("参数不正确，请按功能说明填写", 422) from None


def propose(
    db: Session,
    principal: Principal,
    session_id: UUID,
    body: ProposeChanges,
    *,
    allow_unchanged: bool = False,
) -> AdminChangeSet:
    store.get_session(db, principal, session_id)
    row = (
        get(db, principal, body.change_set_id, lock=True)
        if body.change_set_id
        else None
    )
    if row and (row.session_id != session_id or row.status != "draft"):
        raise ChangeSetError("这份改动已结束，请重新起草")
    items: list[dict[str, JsonValue]] = []
    secret_fields: set[str] = set()
    disabled_users: set[UUID] = set()
    offboarded_employees: set[UUID] = set()
    pending_roster_args: roster_materials.MaterialArgs | None = None
    for item in body.items:
        entry = registry.FUNCTIONS.get(item.function)
        supplied = item.args
        if entry and entry.merge_settings and entry.snapshot:
            before = entry.snapshot(db, principal, None).model_dump(
                mode="json", exclude=entry.private_fields
            )
            # A new model kind needs its own destination and defaults, not the old provider.
            if not (
                entry.name == "update_model_setting"
                and "kind" in supplied
                and supplied["kind"] != (before or {}).get("kind")
            ):
                supplied = {**(before or {}), **supplied}
        entry, args = _entry(item.function, supplied)
        if isinstance(
            args,
            materials.MaterialArgs
            | roster_materials.MaterialArgs
            | dictionary_materials.MaterialArgs,
        ):
            if any(i["function"] == entry.name for i in items):
                raise ChangeSetError(
                    "同一份改动只能整理一批词典，请合并后重新起草"
                    if isinstance(args, dictionary_materials.MaterialArgs)
                    else "同一份改动只能整理一批画像或人员变动，请合并人员后重新起草",
                    422,
                )
            materials.validate_attachments(db, principal, args.materials, session_id)
        # Secrets are stored by field for the whole change set; each needs one target.
        if secret_fields.intersection(entry.private_fields):
            raise ChangeSetError(
                "同一份改动不能重复配置连接或导入文件，请分开起草", 422
            )
        secret_fields.update(entry.private_fields)
        if isinstance(args, DisableArgs):
            disabled_users.update(args.user_ids)
        elif isinstance(args, Offboard):
            offboarded_employees.update(args.employee_ids)
        if isinstance(args, roster_materials.MaterialArgs):
            pending_roster_args = args
        # Material previews freeze revisions before confirmation arguments are saved.
        try:
            impact: BaseModel | None = (
                people.issue_impact_for_roster(
                    db,
                    principal,
                    roster_materials.prepare(db, principal, pending_roster_args),
                )
                if entry.name == "issue_accounts"
                and isinstance(args, people.IssueArgs)
                and args.employee_ids is None
                and pending_roster_args is not None
                else entry.impact(db, principal, args)
                if entry.impact
                else None
            )
        except (
            EmployeeRecordNotFound,
            InvalidItems,
            RequestConflict,
            SelfDirectEditForbidden,
        ) as error:
            raise ChangeSetError(str(error.detail), error.status_code) from None
        items.append(
            {
                "function": entry.name,
                "args": args.model_dump(
                    mode="json",
                    exclude=entry.private_fields,
                    exclude_unset=not entry.merge_settings,
                ),
                "before": entry.snapshot(db, principal, args).model_dump(
                    mode="json", exclude=entry.private_fields
                )
                if entry.snapshot
                else None,
                "after": args.model_dump(mode="json", exclude=entry.private_fields),
                "impact": impact.model_dump(mode="json") if impact else None,
                "risk": entry.preview_risk(db, principal, args)
                if entry.preview_risk
                else entry.risk(args)
                if callable(entry.risk)
                else entry.risk,
                "undoable": entry.undoable,
            }
        )
    dictionary_functions = {
        "draft_dictionary_from_material",
        "update_capability_dictionary",
        "apply_capability_template",
    }
    if (
        any(i["function"] == "draft_dictionary_from_material" for i in items)
        and sum(i["function"] in dictionary_functions for i in items) > 1
    ):
        raise ChangeSetError("一份确认卡只能保存一次词典，请合并后重新起草", 422)
    # shortcut: Secret settings still need cards for key rotation; tighten when proposals can declare it.
    if not allow_unchanged and all(
        registry.FUNCTIONS[str(item["function"])].merge_settings
        and not registry.FUNCTIONS[str(item["function"])].secret_fields
        and item["before"] is not None
        and item["before"] == item["after"]
        for item in items
    ):
        raise ChangeSetError("设置已经是这个值，不需要改动", 422)
    if len(disabled_users) + len(offboarded_employees) >= 2:
        for saved_item in items:
            if saved_item["function"] in (
                "disable_accounts",
                "offboard_employees",
            ):
                saved_item["risk"] = "high"
    if row:
        row.items = items
        row.revision += 1
        row.confirmed_once_at = None
        row.secrets = None
        row.updated_at = utc_now()
    else:
        assert principal.user_id is not None
        row = AdminChangeSet(
            org_id=principal.org_id,
            session_id=session_id,
            created_by_user_id=principal.user_id,
            items=items,
        )
    db.add(row)
    db.flush()
    return row


def _stale(db: Session, row: AdminChangeSet) -> None:
    row.status = "stale"
    row.secrets = None
    row.confirmed_once_at = None
    row.updated_at = utc_now()
    db.add(row)
    db.commit()
    raise ChangeSetError("内容已更新，请重新预览")


def apply(
    db: Session, principal: Principal, id: UUID, revision: int
) -> ChangeSetApplied:
    _lock_org(db, principal)
    row = get(db, principal, id, lock=True)
    if row.status != "draft":
        if any(
            entry.file_field
            for item in row.items
            if (entry := registry.FUNCTIONS.get(str(item["function"])))
        ):
            raise ChangeSetError("文件已失效，请重新上传", 422)
        raise ChangeSetError("这份改动已结束，请重新起草")
    if row.revision != revision:
        _stale(db, row)
    secret_values = json.loads(decrypt_secret(row.secrets)) if row.secrets else {}
    prepared = []
    for item in public(row).items:
        entry, args = _entry(item.function, item.args)
        try:
            snapshot = (
                entry.snapshot(db, principal, args).model_dump(
                    mode="json", exclude=entry.private_fields
                )
                if entry.snapshot
                else None
            )
        except HTTPException as error:
            if error.status_code != 404:
                raise
            _stale(db, row)
        if entry.snapshot and snapshot != item.before:
            _stale(db, row)
        if entry.private_fields:
            args = _with_secrets(entry, item.args, secret_values)
            if (
                entry.rebinds
                and entry.snapshot
                and entry.rebinds(
                    entry.snapshot(db, principal, args).model_dump(mode="json") or {},
                    item.args,
                )
                and not any(secret_values.get(f) for f in entry.secret_fields)
            ):
                raise ChangeSetError("更换了连接目标，请重新填写凭据", 422)
        prepared.append((entry, args))
    original = get(db, principal, row.undo_of_id) if row.undo_of_id else None
    if original and original.status != "applied":
        _stale(db, row)
    if any(item.risk == "high" for item in public(row).items) and (
        row.confirmed_once_at is None
        or utc_now() - row.confirmed_once_at >= timedelta(minutes=5)
    ):
        row.confirmed_once_at = row.updated_at = utc_now()
        db.add(row)
        db.commit()
        return ChangeSetApplied(**public(row).model_dump())
    one_time: list[OneTimeOutput] = []
    notices: list[TextMessage] = []
    db.info["audit_context"] = {
        "via": "admin_assistant",
        "assistant_session_id": str(row.session_id),
        "change_set_id": str(row.id),
    }
    if original:
        db.info["audit_context"]["undo_of_id"] = str(original.id)
    try:
        applied_items = public(row).items
        for item, (entry, args) in zip(applied_items, prepared, strict=True):
            result = entry.handler(db, principal, args, commit=False)
            if not isinstance(result, BaseModel):
                raise ChangeSetError("暂不支持这类改动")
            if item.function == "draft_profiles_from_material" and isinstance(
                result, RootModel
            ):
                notices.append(
                    TextMessage(
                        text=tr(
                            "已直接发布 {count} 人的画像并通知本人",
                            count=len(result.root),
                        )
                    )
                )
            if isinstance(result, PasswordOutput | AccountsOutput):
                one_time.append(result)
                notices.append(
                    TextMessage(
                        text=tr("已重置，初始密码只显示这一次")
                        if isinstance(result, PasswordOutput)
                        else tr(
                            "已发放 {count} 个账号，账号表只能下载这一次",
                            count=result.count,
                        )
                        if result.count > 0
                        else tr(
                            "所有涉及员工均已复用已有账号，未新生成密码（账号表仅本次可下载）"
                        )
                    )
                )
            if entry.snapshot and entry.undoable:
                item.after = entry.snapshot(db, principal, args).model_dump(
                    mode="json", exclude=entry.private_fields
                )
        row.items = [
            item.model_dump(mode="json", exclude={"title"}) for item in applied_items
        ]
        row.status = "applied"
        row.secrets = None
        row.applied_at = row.updated_at = utc_now()
        db.add(row)
        if original:
            original.status = "undone"
            original.updated_at = utc_now()
            db.add(original)
        if notices:
            messages.append_message(
                db,
                store.get_session(db, principal, row.session_id),
                "assistant",
                AdminTurnResponse(messages=[*notices]).model_dump(mode="json"),
            )
        db.commit()
    except (
        EmployeeRecordNotFound,
        InvalidItems,
        RequestConflict,
        SelfDirectEditForbidden,
    ) as error:
        db.rollback()
        raise ChangeSetError(
            tr("{detail}；所有改动均已回滚", detail=tr(str(error.detail))),
            error.status_code,
        ) from None
    except InvalidImport as error:
        db.rollback()
        raise ChangeSetError(
            tr(
                "{detail}；所有改动均已回滚",
                detail=tr("；").join(tr(m) for m in error.messages),
            ),
            error.status_code,
        ) from None
    except InvalidWorkRecords as error:
        db.rollback()
        reason = tr("；").join(
            (tr("第 {row} 行：", row=i.row_number) if i.row_number else "")
            + tr(i.message)
            for i in error.issues
            if i.level == "error"
        )
        raise ChangeSetError(
            tr("{detail}；所有改动均已回滚", detail=reason), error.status_code
        ) from None
    except (
        AccountError,
        DictionaryConflict,
        OrgAdminRequired,
        ProposalConflict,
        IdentityConflict,
        InvalidIdentityEmployee,
        RosterError,
    ) as error:
        db.rollback()
        detail = error.detail
        if isinstance(detail, list):
            detail = tr("；").join(
                f"{item['display_name']}：{tr(str(item['reason']))}"
                if isinstance(item, dict)
                else str(item)
                for item in detail
            )
        raise ChangeSetError(
            tr("{detail}；所有改动均已回滚", detail=tr(str(detail))),
            error.status_code,
        ) from None
    except SyncError as error:
        db.rollback()
        raise ChangeSetError(tr(error.message), error.status) from None
    except (InvalidSourceSetting, InvalidImSetting, InvalidModelSetting) as error:
        db.rollback()
        raise ChangeSetError(tr(str(error)), 422) from None
    except Exception:
        db.rollback()
        raise ChangeSetError("未能应用，所有改动均已回滚，请检查设置后重试") from None
    finally:
        db.info.pop("audit_context", None)
    return ChangeSetApplied(**public(row).model_dump(), one_time=one_time)


def discard(db: Session, principal: Principal, id: UUID) -> ChangeSetPublic:
    _lock_org(db, principal)
    row = get(db, principal, id, lock=True)
    if row.status not in ("draft", "stale"):
        raise ChangeSetError("这份改动已结束")
    row.status = "discarded"
    row.secrets = None
    row.updated_at = utc_now()
    db.add(row)
    db.commit()
    return public(row)


def undo(db: Session, principal: Principal, id: UUID) -> ChangeSetPublic:
    _lock_org(db, principal)
    row = get(db, principal, id, lock=True)
    if row.status != "applied":
        raise ChangeSetError("这份改动尚未应用或已经撤销")
    items = public(row).items
    if any(
        item.before is None
        or not item.undoable
        or not registry.FUNCTIONS[item.function].undoable
        for item in items
    ):
        raise ChangeSetError("这份改动不能撤销")
    unchanged = True
    secret_cards: list[tuple[str, str]] = []
    reverse_items = []
    for item in items:
        entry, args = _entry(item.function, item.args)
        if entry.snapshot is None:
            raise ChangeSetError("这份改动不能撤销")
        current = entry.snapshot(db, principal, args).model_dump(
            mode="json", exclude=entry.private_fields
        )
        unchanged &= current == item.after
        assert item.before is not None
        function, body = (
            entry.reverse(db, principal, item.before)
            if entry.reverse
            else (item.function, entry.input_model.model_validate(item.before))
        )
        reverse_items.append(
            {
                "function": function,
                "args": body.model_dump(
                    mode="json", exclude=registry.FUNCTIONS[function].private_fields
                ),
            }
        )
        if entry.rebinds and entry.rebinds(current, item.before):
            secret_cards.extend((function, field) for field in entry.secret_fields)
    reverse = propose(
        db,
        principal,
        row.session_id,
        ProposeChanges.model_validate({"items": list(reversed(reverse_items))}),
        allow_unchanged=True,
    )
    reverse.undo_of_id = row.id
    db.add(reverse)
    # Reverting an enterprise rule is itself an enterprise-wide write: show it first.
    needs_review = any(
        item["function"] in registry.ENTERPRISE_POLICY_FUNCTIONS
        for item in reverse_items
    )
    if secret_cards:
        items = public(reverse).items
        for item in items:
            if any(function == item.function for function, _ in secret_cards):
                item.impact = Impact(
                    count=item.impact.count if item.impact else 0,
                    text=tr("撤销会回到原来的站点，需要重新填写它的凭据；凭据不回滚"),
                )
        reverse.items = [item.model_dump(mode="json") for item in items]
    if (
        not unchanged
        or secret_cards
        or needs_review
        or any(item.risk == "high" for item in public(reverse).items)
    ):
        messages.append_message(
            db,
            store.get_session(db, principal, row.session_id),
            "assistant",
            AdminTurnResponse(
                messages=[
                    ChangeSetCard(change_set=public(reverse)),
                    *[
                        SecretInputCard(
                            change_set_id=reverse.id,
                            field=field,
                            title=tr("请重新填写原来站点的凭据"),
                        )
                        for _, field in secret_cards
                    ],
                ]
            ).model_dump(mode="json"),
        )
    db.commit()
    return (
        apply(db, principal, reverse.id, reverse.revision)
        if unchanged and not secret_cards and not needs_review
        else public(reverse)
    )


def request_secret_input(
    db: Session, principal: Principal, session_id: UUID, function: str, field: str
) -> SecretInputCard:
    store.get_session(db, principal, session_id)
    entry = registry.FUNCTIONS.get(function)
    if entry is None or field == entry.file_field or field not in entry.secret_fields:
        raise ChangeSetError("这个字段不接受安全输入", 422)
    rows = db.exec(
        select(AdminChangeSet)
        .where(
            AdminChangeSet.org_id == principal.org_id,
            AdminChangeSet.created_by_user_id == principal.user_id,
            AdminChangeSet.session_id == session_id,
            AdminChangeSet.status == "draft",
        )
        .order_by(col(AdminChangeSet.updated_at).desc())
    ).all()
    row = next(
        (r for r in rows if any(i["function"] == function for i in r.items)), None
    )
    if row is None:
        raise ChangeSetError("请先起草需要填写密钥的改动", 422)
    return SecretInputCard(
        change_set_id=row.id,
        field=field,
        title=tr("{title}：安全填写密钥", title=tr(entry.description)),
    )


def save_secret(
    db: Session, principal: Principal, id: UUID, field: str, value: str
) -> None:
    row = get(db, principal, id, lock=True)
    if row.status != "draft":
        raise ChangeSetError("这份改动已结束")
    if not any(
        field != registry.FUNCTIONS[item.function].file_field
        and field in registry.FUNCTIONS[item.function].secret_fields
        for item in public(row).items
    ):
        raise ChangeSetError("这个字段不接受安全输入", 422)
    values = json.loads(decrypt_secret(row.secrets)) if row.secrets else {}
    values[field] = value
    row.secrets = encrypt_secret(json.dumps(values))
    row.confirmed_once_at = None
    db.add(row)
    db.commit()
