"""Account and dispute changes use the same services as the manual console."""

from base64 import b64encode
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, RootModel
from sqlmodel import Session, col, select

from app.authz.principal import Principal
from app.domains.account import service as accounts
from app.domains.account.export import export_accounts
from app.domains.account.schemas import GrantRole, IssueAccounts, RolePublic
from app.domains.admin_assistant.outputs import AccountsOutput, PasswordOutput
from app.domains.org.employee_fields import FIELD_LABELS
from app.domains.org.models import Employee, EmploymentStatus, OrgMembership, Role
from app.domains.org.roster.schemas import ParsedRoster
from app.domains.review import appeal
from app.domains.review.appeal_schemas import ResolveAppealInput
from app.i18n import tr
from app.models import User

if TYPE_CHECKING:
    from app.domains.admin_assistant.registry import (
        AdminFunction,
        Endpoint,
        Handler,
        Risk,
        Snapshot,
    )


class AccountArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: UUID


class DisableArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_ids: list[UUID] = Field(min_length=1, max_length=5000)


class IssueArgs(IssueAccounts):
    model_config = ConfigDict(extra="forbid")


class RoleArgs(GrantRole):
    model_config = ConfigDict(extra="forbid")


class RevokeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    grant_id: UUID


class ResolveArgs(ResolveAppealInput):
    appeal_id: UUID


def _accounts(db: Session, p: Principal, ids: set[UUID]) -> BaseModel:
    rows = db.exec(
        select(User, Employee)
        .join(OrgMembership, col(OrgMembership.user_id) == User.id)
        .outerjoin(
            Employee,
            (col(Employee.org_id) == OrgMembership.org_id)
            & (col(Employee.id) == OrgMembership.employee_id),
        )
        .where(OrgMembership.org_id == p.org_id, col(User.id).in_(ids))
        .order_by(col(User.id))
    ).all()
    if {u.id for u, _ in rows} != ids:
        raise accounts.AccountError(404, "本企业成员不存在")
    roles = accounts.list_roles(db, p)
    return RootModel(
        {
            "accounts": [
                {
                    **u.model_dump(
                        mode="json",
                        include={
                            "id",
                            "username",
                            "full_name",
                            "is_active",
                            "must_change_password",
                            "password_changed_at",
                        },
                    ),
                    "employee": e.model_dump(
                        mode="json", exclude={str(field) for field in FIELD_LABELS}
                    )
                    if e
                    else None,
                    "roles": [
                        r.model_dump(mode="json") for r in roles if r.user_id == u.id
                    ],
                }
                for u, e in rows
            ]
        }
    )


def account_snapshot(db: Session, p: Principal, args: Any) -> BaseModel:
    return _accounts(
        db, p, set(args.user_ids if isinstance(args, DisableArgs) else [args.user_id])
    )


def issue_snapshot(db: Session, p: Principal, args: IssueArgs) -> BaseModel:
    query = select(Employee).where(Employee.org_id == p.org_id)
    if args.employee_ids is not None:
        query = query.where(col(Employee.id).in_(args.employee_ids))
    else:
        query = query.where(Employee.employment_status == EmploymentStatus.ACTIVE)
    employees = db.exec(query.order_by(col(Employee.id))).all()
    if args.employee_ids is not None and {e.id for e in employees} != set(
        args.employee_ids
    ):
        raise accounts.AccountError(404, "本企业员工不存在")
    linked = set(
        db.exec(
            select(OrgMembership.employee_id).where(OrgMembership.org_id == p.org_id)
        ).all()
    )
    ids = [
        str(e.id)
        for e in employees
        if args.employee_ids is not None
        or (e.id not in linked and (e.employee_code or "").strip())
    ]
    return RootModel({"employee_ids": ids, "count": len(ids)})


def revoke_snapshot(db: Session, p: Principal, args: RevokeArgs) -> RolePublic:
    role = next((r for r in accounts.list_roles(db, p) if r.id == args.grant_id), None)
    if role is None:
        raise accounts.AccountError(404, "本企业角色授予不存在")
    return role


def _format_issue_impact(names: list[str], count: int) -> BaseModel:
    shown = names[:10]
    text = tr("发放账号：{names}", names=tr("、").join(shown))
    if count > 10:
        text = tr(
            "发放账号：共 {count} 人（{names}……）",
            count=count,
            names=tr("、").join(shown),
        )
    return RootModel({"count": count, "text": text})


def issue_impact_for_roster(
    db: Session, p: Principal, roster: ParsedRoster
) -> BaseModel:
    """Preview accounts to issue after a pending roster draft in the same change set."""
    accounts.require_admin(p)
    linked_codes = {
        code.casefold()
        for code in db.exec(
            select(Employee.employee_code)
            .join(OrgMembership, col(OrgMembership.employee_id) == Employee.id)
            .where(
                OrgMembership.org_id == p.org_id,
                col(OrgMembership.employee_id).is_not(None),
                col(Employee.employee_code).is_not(None),
            )
        ).all()
        if code
    }
    existing_codes = {
        code.casefold()
        for code in db.exec(
            select(Employee.employee_code).where(
                Employee.org_id == p.org_id,
                col(Employee.employee_code).is_not(None),
            )
        ).all()
        if code
    }
    shared_accounts = select(OrgMembership.user_id).where(
        OrgMembership.org_id != p.org_id
    )
    unlinked_identifiers = {
        identifier.strip().lower()
        for user_email, user_name in db.exec(
            select(User.email, User.username)
            .join(OrgMembership, col(OrgMembership.user_id) == User.id)
            .where(
                OrgMembership.org_id == p.org_id,
                col(OrgMembership.employee_id).is_(None),
                col(User.is_active),
                ~col(User.is_superuser),
                ~col(User.id).in_(shared_accounts),
            )
        ).all()
        for identifier in (user_email, user_name)
        if identifier
    }
    eligible = []
    reused = []
    for row in roster.active().rows:
        if not (row.employee_code or "").strip():
            continue
        code = row.employee_code.casefold()
        if code in linked_codes:
            continue
        email = (row.email or "").strip().lower()
        if code not in existing_codes and email and email in unlinked_identifiers:
            reused.append(row)
        else:
            eligible.append(row)
    impact = _format_issue_impact(
        [row.display_name for row in eligible[:10]], len(eligible)
    ).model_dump()
    if reused:
        reused_names = tr("、").join(row.display_name for row in reused[:10]) + (
            "..." if len(reused) > 10 else ""
        )
        impact["text"] += tr(
            "；{count} 人复用已有账号（{names}）",
            count=len(reused),
            names=reused_names,
        )
    return RootModel(impact)


def people_impact(db: Session, p: Principal, args: Any) -> BaseModel:
    if isinstance(args, IssueArgs):
        snapshot = issue_snapshot(db, p, args).model_dump()
        ids = snapshot["employee_ids"]
        names = list(
            db.exec(
                select(Employee.display_name)
                .where(Employee.org_id == p.org_id, col(Employee.id).in_(ids))
                .order_by(col(Employee.id))
                .limit(10)
            ).all()
        )
        return _format_issue_impact(names, snapshot["count"])
    elif isinstance(args, RevokeArgs):
        role = revoke_snapshot(db, p, args)
        names = [role.display_name or role.username]
        role_label = (
            tr("企业管理员")
            if role.role == Role.ORG_ADMIN
            else tr(
                "{department}部门经理",
                department=role.department.name if role.department else "",
            )
        )
        text = tr("撤销{name}的{role}", name=names[0], role=role_label)
    elif isinstance(args, ResolveArgs):
        row = appeal.read_appeal(p, db, args.appeal_id)
        appeal.check_resolution_permission(p, row)
        employee = db.exec(
            select(Employee).where(
                Employee.org_id == p.org_id, Employee.id == row.employee_id
            )
        ).one()
        names = [employee.display_name]
        decision = tr("允许重新提交") if args.status == "reopened" else tr("维持原决定")
        text = tr(
            "处理{name}的争议：{decision}",
            name=employee.display_name,
            decision=decision,
        )
    else:
        rows = account_snapshot(db, p, args).model_dump()["accounts"]
        names = [r["full_name"] or r["username"] for r in rows]
        text = tr("涉及账号：{names}", names=tr("、").join(names[:10]))
        if len(names) > 10:
            text = tr(
                "涉及账号：共 {count} 人（{names}……）",
                count=len(names),
                names=tr("、").join(names[:10]),
            )
        if isinstance(args, RoleArgs):
            from app.domains.org.models import Department

            department = (
                db.exec(
                    select(Department).where(
                        Department.org_id == p.org_id,
                        Department.id == args.department_id,
                    )
                ).first()
                if args.department_id
                else None
            )
            if args.department_id and department is None:
                raise accounts.AccountError(404, tr("本企业部门不存在"))
            role_label = (
                tr("企业管理员")
                if args.role == Role.ORG_ADMIN
                else tr(
                    "{department}部门经理",
                    department=department.name if department else "",
                )
            )
            text += tr("；授予{role}", role=role_label)
    return RootModel({"count": len(names), "text": text})


def issue(
    db: Session, p: Principal, args: IssueArgs, *, commit: bool = False
) -> AccountsOutput:
    org, rows = accounts.issue_accounts(db, p, args)
    issued_count = sum(1 for row in rows if row[4])
    result = AccountsOutput(
        filename=f"账号-{org.name}.xlsx",
        content_base64=b64encode(export_accounts(rows)).decode(),
        count=issued_count,
    )
    if commit:
        db.commit()
    return result


def reset(
    db: Session, p: Principal, args: AccountArgs, *, commit: bool = False
) -> PasswordOutput:
    result = accounts.change_account(
        db, p, args.user_id, "password_reset", commit=commit
    )
    assert result is not None
    return PasswordOutput(**result.model_dump())


def disable(
    db: Session, p: Principal, args: DisableArgs, *, commit: bool = False
) -> BaseModel:
    for uid in dict.fromkeys(args.user_ids):
        accounts.change_account(db, p, uid, "disabled", commit=False)
    if commit:
        db.commit()
    return RootModel({"count": len(set(args.user_ids))})


def revoke(
    db: Session, p: Principal, args: RevokeArgs, *, commit: bool = False
) -> BaseModel:
    accounts.revoke_role(db, p, args.grant_id, commit=commit)
    return RootModel({})


def register_people(functions: dict[str, AdminFunction]) -> None:
    from app.domains.admin_assistant.registry import AdminFunction

    definitions: list[
        tuple[
            str,
            str,
            type[BaseModel],
            Handler,
            Snapshot,
            Risk | Callable[[Any], Risk],
            Endpoint,
        ]
    ] = [
        (
            "issue_accounts",
            "发放账号",
            IssueArgs,
            issue,
            issue_snapshot,
            "normal",
            ("POST", "/accounts/issue"),
        ),
        (
            "reset_password",
            "重置密码",
            AccountArgs,
            reset,
            account_snapshot,
            "high",
            ("POST", "/accounts/{user_id}/reset-password"),
        ),
        (
            "disable_accounts",
            "停用账号",
            DisableArgs,
            disable,
            account_snapshot,
            lambda a: "high" if len(set(a.user_ids)) >= 2 else "normal",
            ("POST", "/accounts/{user_id}/disable"),
        ),
        (
            "enable_account",
            "启用账号",
            AccountArgs,
            lambda d, p, a, **kw: (
                accounts.change_account(d, p, a.user_id, "enabled", **kw)
                or RootModel({})
            ),
            account_snapshot,
            "normal",
            ("POST", "/accounts/{user_id}/enable"),
        ),
        (
            "grant_role",
            "授予角色",
            RoleArgs,
            accounts.grant_role,
            account_snapshot,
            lambda a: "high" if a.role == Role.ORG_ADMIN else "normal",
            ("POST", "/role-grants"),
        ),
        (
            "revoke_role",
            "撤销角色",
            RevokeArgs,
            revoke,
            revoke_snapshot,
            "normal",
            ("DELETE", "/role-grants/{grant_id}"),
        ),
        (
            "resolve_appeal",
            "处理争议（不能处理自己提出的申诉）",
            ResolveArgs,
            lambda d, p, a, **kw: appeal.resolve_appeal(p, d, a.appeal_id, a),
            lambda d, p, a: appeal.read_appeal(p, d, a.appeal_id),
            "normal",
            ("POST", "/appeals/{appeal_id}/resolve"),
        ),
    ]
    for name, title, model, handler, snapshot, risk, endpoint in definitions:
        functions[name] = AdminFunction(
            name,
            "people",
            "change",
            risk,
            title,
            model,
            handler,
            "/employees",
            (endpoint,),
            snapshot=snapshot,
            impact=people_impact,
            undoable=False,
        )
