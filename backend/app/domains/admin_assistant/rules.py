"""Rules and home actions reuse the manual console's domain services."""

from typing import TYPE_CHECKING, Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, JsonValue, RootModel
from sqlmodel import Session, select
from sqlmodel._compat import SQLModelConfig

from app.authz.principal import Principal
from app.core.config import settings as app_settings
from app.domains.admin_assistant.dictionary_preview import compare_dictionary
from app.domains.audit.service import record_audit
from app.domains.capability.publish import save_dictionary
from app.domains.capability.schemas import (
    ActiveSchemaPublic,
    CapabilityTemplatePreview,
    DictionaryDefinition,
    SaveDictionary,
    TemplateCapabilityPublic,
)
from app.domains.capability.service import activate_template, read_editor
from app.domains.capability.templates import get_template, load_catalog
from app.domains.capacity import settings as capacity_settings
from app.domains.capacity.schemas import CapacitySettingsInput
from app.domains.change_request.handover import hand_over, notify_dictionary_changed
from app.domains.collab import policy as collab_policy
from app.domains.collab import settings as collab_settings
from app.domains.drafting import settings
from app.domains.drafting.note import DraftingNoteInput, read_note, save_note
from app.domains.drafting.service import (
    active_employees,
    drafting_employee_ids,
    queue_drafting,
)
from app.domains.org.models import Organization
from app.domains.org.schemas import OrganizationTimezone, OrganizationUpdate
from app.domains.org.service import rename_organization
from app.domains.org.timezone import read_timezone, save_timezone
from app.domains.setup.models import SetupStatus
from app.domains.setup.wizard import update_step
from app.i18n import tr

if TYPE_CHECKING:
    from app.domains.admin_assistant.registry import AdminFunction, Risk


class RuleArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TemplateArgs(RuleArgs):
    template_id: str


class TemplateFilter(RuleArgs):
    template_id: str | None = None


class DraftArgs(RuleArgs):
    scope: Literal["all", "failed"]


class StepArgs(RuleArgs):
    key: str


class OrgArgs(OrganizationUpdate):
    model_config = SQLModelConfig(extra="forbid")


def dictionary_snapshot(db: Session, p: Principal, _: Any) -> BaseModel:
    editor = read_editor(db, p)
    return RootModel(
        editor.model_dump(include={"expected_version", "definitions"})
        | {"redraft": False}
    )


def restore_dictionary(
    db: Session, p: Principal, before: dict[str, JsonValue]
) -> tuple[str, BaseModel]:
    if not before["definitions"]:
        raise DictionaryRestoreUnavailable()
    return "update_capability_dictionary", SaveDictionary.model_validate(
        before | {"expected_version": read_editor(db, p).expected_version}
    )


class DictionaryRestoreUnavailable(HTTPException):
    def __init__(self) -> None:
        super().__init__(409, "启用词典之前没有旧版本可恢复，请发布新的词典内容")


def apply_template(
    db: Session, p: Principal, args: TemplateArgs, *, commit: bool = True
) -> BaseModel:
    result = ActiveSchemaPublic.model_validate(
        activate_template(
            db, p, args.template_id, on_request_remapped=notify_dictionary_changed
        )
    )
    if commit:
        db.commit()
    return result


def start_drafting(
    db: Session, p: Principal, args: DraftArgs, *, commit: bool = True
) -> BaseModel:
    count = queue_drafting(db, p.org_id, args.scope, commit=False)
    record_audit(
        db,
        org_id=p.org_id,
        actor_type=p.actor_type,
        actor_id=str(p.user_id),
        action="initial_profiles.queued",
        target_type="organization",
        target_id=str(p.org_id),
        details={"scope": args.scope, "queued": count},
    )
    if commit:
        db.commit()
    return RootModel({"queued": count})


def handover(
    db: Session, p: Principal, _: BaseModel, *, commit: bool = True
) -> BaseModel:
    return RootModel({"count": hand_over(db, p, confirm=True, commit=commit)})


def save_capacity_settings(
    db: Session,
    p: Principal,
    args: CapacitySettingsInput,
    *,
    commit: bool = True,
) -> BaseModel:
    result = capacity_settings.save_settings(p, db, args)
    if commit:
        db.commit()
    return result


def capacity_impact(
    db: Session, p: Principal, args: CapacitySettingsInput
) -> BaseModel:
    return RootModel(
        {
            "count": len(active_employees(db, p.org_id)),
            "text": tr(
                "开启规划与负荷，常规配额上限 {cap}%",
                cap=args.default_allocation_cap_percent,
            )
            if args.enabled
            else tr(
                "关闭规划与负荷，常规配额上限 {cap}%",
                cap=args.default_allocation_cap_percent,
            ),
        }
    )


def collab_snapshot(db: Session, p: Principal, _: Any) -> BaseModel:
    return collab_settings.CollabSettingsInput.model_validate(
        collab_settings.read_collab_settings(p, db).model_dump(
            include=set(collab_settings.CollabSettingsInput.model_fields)
        )
    )


def save_collab_settings(
    db: Session,
    p: Principal,
    args: collab_settings.CollabSettingsInput,
    *,
    commit: bool = True,
) -> BaseModel:
    result = collab_settings.save_collab_settings(p, db, args)
    if commit:
        db.commit()
    return result


def collab_risk(args: collab_settings.CollabSettingsInput) -> Risk:
    return (
        "high"
        if args.visibility_mode == collab_policy.VisibilityMode.OPEN
        or args.approval_mode == collab_policy.ApprovalMode.DIRECT_CONSENT
        else "normal"
    )


def collab_impact(
    db: Session, p: Principal, args: collab_settings.CollabSettingsInput
) -> BaseModel:
    return RootModel(
        {
            "count": len(active_employees(db, p.org_id)),
            "text": tr("放宽跨部门协作可见范围或直同意策略，需要再次确认")
            if collab_risk(args) == "high"
            else tr("跨部门协作采用部门可见与经理审批策略"),
        }
    )


def drafting_impact(
    db: Session, p: Principal, args: settings.DraftingSettingsUpdate
) -> BaseModel:
    count = sum(not e.auto_draft_opt_out for e in active_employees(db, p.org_id))
    return RootModel(
        {
            "count": count if args.enabled else 0,
            "text": tr("将为 {count} 名员工起草", count=count)
            if args.enabled
            else tr("关闭自动起草"),
        }
    )


def draft_impact(db: Session, p: Principal, args: Any) -> BaseModel:
    redraft = isinstance(args, SaveDictionary)
    if redraft and not args.redraft:
        return RootModel({"count": 0, "text": tr("只更新能力词典，不重新起草")})
    settings.require_auto_drafting(db, p.org_id)
    return RootModel(
        {
            "count": len(
                drafting_employee_ids(
                    db,
                    p.org_id,
                    "all" if redraft else args.scope,
                    pending_owner_only=redraft,
                )
            ),
            "text": tr("起草期间管理助手暂时不能用，你也可以直接在对应页面操作"),
        }
    )


def list_templates(_db: Session, _p: Principal, args: TemplateFilter) -> BaseModel:
    if args.template_id is None:
        return RootModel(
            [t.public() for t in load_catalog(app_settings.CAPABILITY_TEMPLATES_DIR)]
        )
    template = get_template(args.template_id)
    return CapabilityTemplatePreview(
        **template.public().model_dump(),
        capabilities=[
            TemplateCapabilityPublic(
                **c.model_dump(exclude={"level_rubric"}), levels=c.level_rubric.levels
            )
            for c in template.capabilities
        ],
    )


def dictionary_impact(
    db: Session, p: Principal, args: SaveDictionary | TemplateArgs
) -> BaseModel:
    previous = read_editor(db, p).definitions
    if isinstance(args, TemplateArgs):
        template = get_template(args.template_id)
        definitions = [
            DictionaryDefinition.model_validate(c.model_dump())
            for c in template.capabilities
        ]
        text = tr(
            "模板「{name}」，{count} 项能力；",
            name=template.entry.name,
            count=len(definitions),
        )
        text += (
            tr("会替换当前词典，可以撤销")
            if previous
            else tr("将启用词典；没有旧版本可撤销，请发布新版本进行调整")
        )
        impact = {"count": len(active_employees(db, p.org_id)), "text": text}
    else:
        definitions = args.definitions
        impact = draft_impact(db, p, args).model_dump()
    return RootModel(
        impact | {"dictionary": compare_dictionary(previous, definitions).model_dump()}
    )


def register_rules(functions: dict[str, AdminFunction]) -> None:
    from app.domains.admin_assistant.registry import AdminFunction, NoArgs

    entries = [
        AdminFunction(
            "list_capability_templates",
            "rules",
            "read",
            "normal",
            "列出内置词典模板的 ID、名称、行业和能力数；传 template_id 查看能力名称和分类",
            TemplateFilter,
            list_templates,
            "/admin/assistant",
            (),
        ),
        AdminFunction(
            "update_drafting_note",
            "data_ai",
            "change",
            "normal",
            "修改企业起草补充说明（最多 2000 字）；清空传空字符串，撤销时追加旧正文",
            DraftingNoteInput,
            save_note,
            "/admin/data-ai?tab=model",
            (("PUT", "/drafting-note"),),
            snapshot=lambda d, p, a: DraftingNoteInput(
                text=read_note(d, p.org_id).text
            ),
        ),
        AdminFunction(
            "update_capability_dictionary",
            "rules",
            "change",
            "normal",
            "预览并发布能力词典；redraft 打开时重新起草尚未交付的初始画像",
            SaveDictionary,
            lambda d, p, a, **kw: save_dictionary(
                d,
                p,
                a,
                on_redraft=lambda s, org_id: queue_drafting(
                    s, org_id, "all", pending_owner_only=True, commit=False
                ),
                on_request_remapped=notify_dictionary_changed,
                **kw,
            ),
            "/admin/rules?tab=dictionary",
            (
                ("POST", "/capabilities/editor/preview"),
                ("PUT", "/capabilities"),
            ),
            snapshot=dictionary_snapshot,
            impact=dictionary_impact,
            reverse=restore_dictionary,
        ),
        AdminFunction(
            "apply_capability_template",
            "rules",
            "change",
            "normal",
            "应用能力词典模板",
            TemplateArgs,
            apply_template,
            "/admin/rules?tab=dictionary",
            (("POST", "/capability-schema"),),
            snapshot=dictionary_snapshot,
            impact=dictionary_impact,
            reverse=restore_dictionary,
        ),
        AdminFunction(
            "set_auto_drafting",
            "data_ai",
            "change",
            "normal",
            "打开或关闭企业自动起草",
            settings.DraftingSettingsUpdate,
            settings.save_settings,
            "/admin/data-ai?tab=model",
            (("PUT", "/drafting-settings"),),
            snapshot=lambda d, p, a: settings.DraftingSettingsUpdate.model_validate(
                settings.read_settings(d, p.org_id).model_dump(
                    include=set(settings.DraftingSettingsUpdate.model_fields)
                )
            ),
            impact=drafting_impact,
            merge_settings=True,
        ),
        AdminFunction(
            "start_initial_drafting",
            "home",
            "change",
            "normal",
            "为全部或失败的员工启动初始画像起草，不能撤销",
            DraftArgs,
            start_drafting,
            "/admin/data-ai?tab=model",
            (("POST", "/initial-profiles/draft"),),
            impact=draft_impact,
        ),
        AdminFunction(
            "hand_over_initial_profiles",
            "home",
            "change",
            "normal",
            "将超期未确认的初始画像送交经理审批，不能撤销",
            NoArgs,
            handover,
            "/admin/data-ai?tab=model",
            (("POST", "/initial-profiles/hand-over"),),
            impact=lambda d, p, a: RootModel(
                {"count": hand_over(d, p), "text": tr("将送交经理审批的初始画像")}
            ),
        ),
        AdminFunction(
            "get_initial_handover",
            "home",
            "read",
            "normal",
            "预览超期初始画像的交付人数",
            NoArgs,
            lambda d, p, a: RootModel({"count": hand_over(d, p)}),
            "/admin/data-ai?tab=model",
            (("GET", "/initial-profiles/hand-over"),),
        ),
        AdminFunction(
            "update_org_profile",
            "home",
            "change",
            "normal",
            "修改企业名称",
            OrgArgs,
            lambda d, p, a, **kw: rename_organization(d, p, a.name, **kw),
            "/admin/assistant",
            (("PATCH", ""),),
            snapshot=lambda d, p, a: OrgArgs(
                name=d.exec(
                    select(Organization.name).where(Organization.id == p.org_id)
                ).one()
            ),
        ),
        AdminFunction(
            "get_capacity_settings",
            "rules",
            "read",
            "normal",
            "查看规划与负荷开关及常规配额上限",
            NoArgs,
            lambda d, p, a: capacity_settings.read_settings(p, d),
            "/admin/rules?tab=capacity",
            (("GET", "/capacity-settings"),),
        ),
        AdminFunction(
            "update_capacity_settings",
            "rules",
            "change",
            "normal",
            "修改规划与负荷开关及常规配额上限（50%–100%）",
            CapacitySettingsInput,
            save_capacity_settings,
            "/admin/rules?tab=capacity",
            (("PUT", "/capacity-settings"),),
            snapshot=lambda d, p, a: capacity_settings.read_settings(p, d),
            impact=capacity_impact,
            merge_settings=True,
        ),
        AdminFunction(
            "get_collab_settings",
            "rules",
            "read",
            "normal",
            "查看跨部门协作可见范围与审批策略",
            NoArgs,
            lambda d, p, a: collab_settings.read_collab_settings(p, d),
            "/admin/rules?tab=capacity",
            (("GET", "/collab/settings"),),
        ),
        AdminFunction(
            "update_collab_settings",
            "rules",
            "change",
            collab_risk,
            "修改跨部门协作可见范围与审批策略；放宽为全员可见或直同意需二次确认",
            collab_settings.CollabSettingsInput,
            save_collab_settings,
            "/admin/rules?tab=capacity",
            (("PUT", "/collab/settings"),),
            snapshot=collab_snapshot,
            impact=collab_impact,
            merge_settings=True,
        ),
        AdminFunction(
            "get_org_timezone",
            "rules",
            "read",
            "normal",
            "查看企业时区",
            NoArgs,
            lambda d, p, a: read_timezone(d, p.org_id),
            "/admin/rules?tab=reminders",
            (("GET", "/update-settings/timezone"),),
        ),
        AdminFunction(
            "update_org_timezone",
            "rules",
            "change",
            "normal",
            "修改企业时区",
            OrganizationTimezone,
            save_timezone,
            "/admin/rules?tab=reminders",
            (("PUT", "/update-settings/timezone"),),
            snapshot=lambda d, p, a: read_timezone(d, p.org_id),
            impact=lambda d, p, a: RootModel(
                {
                    "count": len(active_employees(d, p.org_id)),
                    "text": tr(
                        "将企业时区设为 {timezone}，影响提醒与日期边界",
                        timezone=a.timezone,
                    ),
                }
            ),
        ),
    ]
    for name, status, path in (
        ("complete_setup_step", SetupStatus.COMPLETED, "complete"),
        ("skip_setup_step", SetupStatus.SKIPPED, "skip"),
    ):

        def handler(
            d: Session,
            p: Principal,
            a: StepArgs,
            *,
            commit: bool = True,
            status: SetupStatus = status,
        ) -> BaseModel:
            return update_step(d, p, a.key, status, commit=commit)

        entries.append(
            AdminFunction(
                name,
                "home",
                "change",
                "normal",
                "完成首次设置步骤" if path == "complete" else "跳过可选的首次设置步骤",
                StepArgs,
                handler,
                "/admin/assistant",
                (("POST", f"/setup/steps/{{key}}/{path}"),),
            )
        )
    functions.update((f.name, f) for f in entries)
