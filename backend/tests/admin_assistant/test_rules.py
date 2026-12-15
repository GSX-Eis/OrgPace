from collections.abc import Generator
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlmodel import Session, select

from app.domains.admin_assistant import change_set as c
from app.domains.admin_assistant import registry
from app.domains.audit.models import AuditEvent
from app.domains.base import utc_now
from app.domains.capability.models import CapabilitySchemaVersion
from app.domains.capability.service import get_schema, read_editor
from app.domains.capacity import settings as capacity_settings
from app.domains.capacity.models import CapacitySetting
from app.domains.change_request.models import ProfileChangeRequest
from app.domains.collab import settings as collab_settings
from app.domains.drafting.service import read_progress
from app.domains.org.models import Organization
from app.domains.org.timezone import read_timezone
from app.domains.setup.models import SetupStepState
from tests.admin_assistant.test_change_set import proposal
from tests.admin_assistant.test_registry import principal
from tests.domains.test_bot_core import enable


@pytest.fixture(autouse=True)
def clean_drafting_jobs(db: Session, demo: tuple) -> Generator[None]:
    try:
        yield
    finally:
        db.rollback()
        db.execute(
            text(
                "DELETE FROM procrastinate_jobs WHERE task_name = 'profiles.draft_initial' AND args->>'org_id' = :org"
            ),
            {"org": str(demo[1]["E02"].org_id)},
        )
        db.commit()


def args_for(db: Session, demo: tuple, name: str) -> dict[str, Any]:
    p = principal(db, demo)
    if name == "update_capability_dictionary":
        editor = read_editor(db, p)
        definitions = [d.model_dump(mode="json") for d in editor.definitions]
        definitions[0]["name"] = "合成修改能力"
        return {"definitions": definitions, "expected_version": editor.expected_version}
    if name == "apply_capability_template":
        return {"template_id": "saas-software"}
    if name == "set_auto_drafting":
        return {"enabled": True}
    if name == "start_initial_drafting":
        enable(db, p.org_id)
        registry.drafting.save_settings(
            db, p, registry.drafting.DraftingSettingsUpdate(enabled=True)
        )
        return {"scope": "all"}
    if name == "hand_over_initial_profiles":
        row = db.exec(
            select(ProfileChangeRequest).where(
                ProfileChangeRequest.org_id == p.org_id,
                ProfileChangeRequest.subject_employee_id == demo[1]["E02"].id,
            )
        ).one()
        row.created_at = utc_now() - timedelta(days=15)
        db.commit()
        return {}
    if name.endswith("setup_step"):
        return {"key": "capabilities" if name.startswith("complete") else "sources"}
    if name == "update_capacity_settings":
        return {"enabled": True, "default_allocation_cap_percent": 85}
    if name == "update_collab_settings":
        return {"visibility_mode": "open", "approval_mode": "manager_routed"}
    if name == "update_org_timezone":
        return {"timezone": "Asia/Tokyo"}
    return {"name": "合成企业新名称"}


ACTIONS = [
    "update_capability_dictionary",
    "apply_capability_template",
    "set_auto_drafting",
    "start_initial_drafting",
    "hand_over_initial_profiles",
    "complete_setup_step",
    "skip_setup_step",
    "update_org_profile",
    "update_capacity_settings",
    "update_collab_settings",
    "update_org_timezone",
]


@pytest.mark.parametrize("name", ACTIONS)
@pytest.mark.parametrize("assistant", [False, True])
def test_manual_and_assistant_results(
    db: Session, demo: tuple, client: TestClient, name: str, assistant: bool
) -> None:
    p = principal(db, demo)
    args = args_for(db, demo, name)
    before = {
        a.id
        for a in db.exec(select(AuditEvent).where(AuditEvent.org_id == p.org_id)).all()
    }
    if assistant:
        row = proposal(db, demo, items=[{"function": name, "args": args}])
        if name in (
            "set_auto_drafting",
            "start_initial_drafting",
            "hand_over_initial_profiles",
            "update_capacity_settings",
            "update_collab_settings",
            "update_org_timezone",
        ):
            assert row.items[0]["impact"]["count"] > 0
        applied = c.apply(db, p, row.id, row.revision)
        if row.items[0]["risk"] == "high":
            assert applied.status == "draft" and applied.confirmed_once_at is not None
            applied = c.apply(db, p, row.id, row.revision)
        assert applied.status == "applied"
    else:
        method, path = registry.FUNCTIONS[name].endpoints[-1]
        response = client.request(
            method, demo[0] + path.format(**args), headers=demo[2]["admin"], json=args
        )
        assert response.status_code in (200, 202), response.text
    db.expire_all()
    if name == "update_capability_dictionary":
        assert [
            d.model_dump(mode="json") for d in read_editor(db, p).definitions
        ] == args["definitions"]
    elif name == "apply_capability_template":
        assert get_schema(db, p.org_id).template_ref.startswith(
            args["template_id"] + "@"
        )
    elif name == "set_auto_drafting":
        assert registry.drafting.read_settings(db, p.org_id).enabled == args["enabled"]
    elif name == "start_initial_drafting":
        assert jobs(db, p.org_id) == 1
        assert read_progress(db, p.org_id).counts["pending"] > 0
    elif name == "hand_over_initial_profiles":
        request = db.exec(
            select(ProfileChangeRequest).where(
                ProfileChangeRequest.org_id == p.org_id,
                ProfileChangeRequest.subject_employee_id == demo[1]["E02"].id,
            )
        ).one()
        assert (
            request.status == "pending_review"
            and request.submitted_via == "admin_handover"
        )
    elif name.endswith("setup_step"):
        assert db.get(SetupStepState, (p.org_id, args["key"])).status == (
            "completed" if name.startswith("complete") else "skipped"
        )
    elif name == "update_capacity_settings":
        assert capacity_settings.read_settings(p, db).model_dump(mode="json") == args
    elif name == "update_collab_settings":
        assert (
            collab_settings.read_collab_settings(p, db).model_dump(
                mode="json", include=set(args)
            )
            == args
        )
    elif name == "update_org_timezone":
        assert read_timezone(db, p.org_id).model_dump(mode="json") == args
    else:
        assert db.get(Organization, p.org_id).name == args["name"]
    events = [
        a
        for a in db.exec(select(AuditEvent).where(AuditEvent.org_id == p.org_id)).all()
        if a.id not in before
    ]
    assert events or (not assistant and name == "start_initial_drafting")
    for event in events:
        if assistant:
            assert event.details["via"] == "admin_assistant"
            assert event.details["assistant_session_id"] == str(row.session_id)
            assert event.details["change_set_id"] == str(row.id)
        else:
            assert (
                "assistant_session_id" not in event.details
                and "change_set_id" not in event.details
            )
            if name == "hand_over_initial_profiles":
                assert event.details["via"] == "admin_handover"
            elif name in ("update_capacity_settings", "update_collab_settings"):
                assert event.details["via"] == "web"
            else:
                assert "via" not in event.details
    if (
        name
        in (
            "start_initial_drafting",
            "hand_over_initial_profiles",
            "complete_setup_step",
            "skip_setup_step",
        )
        and assistant
    ):
        with pytest.raises(c.ChangeSetError, match="不能撤销"):
            c.undo(db, p, row.id)


def jobs(db: Session, org_id: UUID) -> int:
    return db.execute(
        text("SELECT count(*) FROM procrastinate_jobs WHERE args->>'org_id'=:org"),
        {"org": str(org_id)},
    ).scalar_one()


@pytest.mark.parametrize(
    "name",
    [
        "start_initial_drafting",
        "update_capability_dictionary",
        "hand_over_initial_profiles",
        "apply_capability_template",
        "set_auto_drafting",
        "complete_setup_step",
        "skip_setup_step",
        "update_org_profile",
        "update_capacity_settings",
        "update_collab_settings",
        "update_org_timezone",
    ],
)
def test_later_failure_rolls_back(db: Session, demo: tuple, name: str) -> None:
    p = principal(db, demo)
    args = args_for(db, demo, name)
    if name == "update_capability_dictionary":
        enable(db, p.org_id)
        registry.drafting.save_settings(
            db, p, registry.drafting.DraftingSettingsUpdate(enabled=True)
        )
        args["redraft"] = True
    models = (
        CapabilitySchemaVersion,
        CapacitySetting,
        ProfileChangeRequest,
        Organization,
        SetupStepState,
        AuditEvent,
    )

    def state() -> list:
        return [
            [
                r.model_dump(mode="json")
                for r in db.exec(
                    select(model)
                    .where(model.org_id == p.org_id)
                    .order_by(*inspect(model).primary_key)
                    if model is not Organization
                    else select(model).where(model.id == p.org_id)
                ).all()
            ]
            for model in models
        ] + [
            read_progress(db, p.org_id).model_dump(),
            registry.drafting.read_settings(db, p.org_id).model_dump(),
            capacity_settings.read_settings(p, db).model_dump(),
            collab_settings.read_collab_settings(p, db).model_dump(),
            read_timezone(db, p.org_id).model_dump(),
            jobs(db, p.org_id),
        ]

    before = state()
    row = proposal(
        db,
        demo,
        items=[
            {"function": name, "args": args},
            {"function": "complete_setup_step", "args": {"key": "missing"}},
        ],
    )
    if row.items[0]["risk"] == "high":
        assert c.apply(db, p, row.id, row.revision).status == "draft"
    with pytest.raises(c.ChangeSetError, match="均已回滚"):
        c.apply(db, p, row.id, row.revision)
    assert state() == before
    assert c.get(db, p, row.id).status == "draft" and "audit_context" not in db.info


@pytest.mark.parametrize(
    "name",
    [
        "update_capability_dictionary",
        "apply_capability_template",
        "set_auto_drafting",
        "update_org_profile",
        "update_capacity_settings",
        "update_collab_settings",
        "update_org_timezone",
    ],
)
def test_undo_and_stale(db: Session, demo: tuple, name: str) -> None:
    p = principal(db, demo)
    entry = registry.FUNCTIONS[name]
    args = args_for(db, demo, name)
    before = entry.snapshot(db, p, None).model_dump(mode="json")
    row = proposal(db, demo, items=[{"function": name, "args": args}])
    applied = c.apply(db, p, row.id, row.revision)
    if row.items[0]["risk"] == "high":
        assert applied.status == "draft"
        applied = c.apply(db, p, row.id, row.revision)
    assert applied.status == "applied"
    reverse = c.undo(db, p, row.id)
    if name in registry.ENTERPRISE_POLICY_FUNCTIONS:
        # NERE-2742: reverting an enterprise rule waits for the same contract-3 gate.
        assert reverse.status == "draft" and c.get(db, p, row.id).status == "applied"
        assert entry.snapshot(db, p, None).model_dump(mode="json") != before
        reverse = c.apply(db, p, reverse.id, reverse.revision)
        if reverse.status == "draft":
            reverse = c.apply(db, p, reverse.id, reverse.revision)
    assert reverse.status == "applied" and c.get(db, p, row.id).status == "undone"
    restored = entry.snapshot(db, p, None).model_dump(mode="json")
    if entry.reverse:
        assert restored["expected_version"] == before["expected_version"] + 2
        assert restored["definitions"] == before["definitions"]
        assert (
            len(
                db.exec(
                    select(CapabilitySchemaVersion).where(
                        CapabilitySchemaVersion.org_id == p.org_id
                    )
                ).all()
            )
            == 3
        )
        args = args_for(db, demo, name)
    else:
        assert restored == before
    stale = proposal(db, demo, items=[{"function": name, "args": args}])
    entry.handler(db, p, entry.input_model.model_validate(args))
    with pytest.raises(c.ChangeSetError, match="内容已更新"):
        c.apply(db, p, stale.id, stale.revision)
    assert c.get(db, p, stale.id).status == "stale"


def test_disabled_drafting_rejected_before_confirmation(
    db: Session, demo: tuple
) -> None:
    p = principal(db, demo)
    with pytest.raises(registry.drafting.AutoDraftDisabled, match="自动起草未开启"):
        proposal(
            db,
            demo,
            items=[{"function": "start_initial_drafting", "args": {"scope": "all"}}],
        )
    from app.domains.admin_assistant import store, tools

    cards: list = []
    result = tools.call(
        db,
        p,
        cards,
        "propose_changes",
        {"items": [{"function": "start_initial_drafting", "args": {"scope": "all"}}]},
        session_id=store.create_session(db, p).id,
    )
    assert result == {"error": "自动起草未开启，请先在「设置 → 模型」中开启"}
    assert not cards
    assert "update_drafting_settings" not in registry.FUNCTIONS
    assert registry.FUNCTIONS["get_drafting_settings"].handler(
        db, p, registry.NoArgs()
    ).model_dump() == {"enabled": False}
    row = proposal(
        db, demo, items=[{"function": "set_auto_drafting", "args": {"enabled": True}}]
    )
    assert row.items[0]["risk"] == "normal"
    count = row.items[0]["impact"]["count"]
    assert row.items[0]["impact"]["text"] == f"将为 {count} 名员工起草"
    assert not registry.drafting.read_settings(db, p.org_id).enabled


def test_template_confirmation_names_template_and_changes(
    db: Session, demo: tuple
) -> None:
    from app.domains.capability.templates import get_template

    template = get_template("saas-software")
    row = proposal(
        db,
        demo,
        items=[
            {
                "function": "apply_capability_template",
                "args": {"template_id": template.entry.id},
            }
        ],
    )
    impact = c.public(row).items[0].impact
    assert impact and template.entry.name in impact.text
    assert str(len(template.capabilities)) in impact.text
    assert "会替换当前词典，可以撤销" in impact.text
    assert impact.dictionary is not None


def test_dictionary_confirmation_diff(db: Session, demo: tuple) -> None:
    p = principal(db, demo)
    editor = read_editor(db, p)
    definitions = [d.model_dump(mode="json") for d in editor.definitions]
    removed = definitions.pop()
    modified = definitions[0]
    modified.update(name="合成新名称", category="合成分类", description="合成说明")
    modified["level_rubric"]["levels"][0]["label"] = "合成新等级"
    added = {**modified, "key": "synthetic_added", "name": "合成新增能力"}
    definitions.append(added)
    row = proposal(
        db,
        demo,
        items=[
            {
                "function": "update_capability_dictionary",
                "args": {
                    "definitions": definitions,
                    "expected_version": editor.expected_version,
                },
            }
        ],
    )
    changes = c.public(row).items[0].impact.dictionary
    assert [d.key for d in changes.added] == ["synthetic_added"]
    assert [d.key for d in changes.removed] == [removed["key"]]
    assert changes.modified[0].changed_fields == ["名称", "分类", "说明", "等级"]
    assert changes.modified[0].level_rubric.levels[0].label == "合成新等级"


def test_first_template_explains_undo_limit(
    db: Session, shared_demo: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.domains.admin_assistant import rules

    p = principal(db, shared_demo)
    empty = read_editor(db, p).model_copy(update={"definitions": []})
    monkeypatch.setattr(rules, "read_editor", lambda *_: empty)
    impact = rules.dictionary_impact(
        db, p, rules.TemplateArgs(template_id="saas-software")
    ).model_dump()
    assert "没有旧版本可撤销" in impact["text"]
    assert impact["dictionary"]["added"]
    assert not impact["dictionary"]["removed"]
    with pytest.raises(rules.DictionaryRestoreUnavailable):
        rules.restore_dictionary(db, p, {"definitions": []})


def test_dictionary_merge_keeps_unmentioned_capabilities(
    db: Session, shared_demo: tuple
) -> None:
    from app.domains.admin_assistant import dictionary_materials as materials

    p = principal(db, shared_demo)
    definition = read_editor(db, p).definitions[0].model_dump(mode="json")
    definition["levels"] = definition.pop("level_rubric")["levels"]
    definition.update(key="synthetic_merge", name="合成增补能力")
    args = materials.MaterialArgs(
        materials=[{"attachment_id": None, "label": "合成文字"}],
        mode="merge",
        capabilities=[definition],
    )
    impact = materials.impact(db, p, args).model_dump()
    assert len(impact["dictionary"]["added"]) == 1
    assert not impact["dictionary"]["removed"]
    assert not impact["dictionary"]["modified"]


@pytest.mark.parametrize(
    "initial,patch,expected_risk,expected_after",
    [
        (
            ("department_scoped", "manager_routed"),
            {"visibility_mode": "open", "approval_mode": "manager_routed"},
            "high",
            {"visibility_mode": "open", "approval_mode": "manager_routed"},
        ),
        (
            ("department_scoped", "manager_routed"),
            {"visibility_mode": "department_scoped", "approval_mode": "direct_consent"},
            "high",
            {"visibility_mode": "department_scoped", "approval_mode": "direct_consent"},
        ),
        (
            ("department_scoped", "manager_routed"),
            {"visibility_mode": "open", "approval_mode": "direct_consent"},
            "high",
            {"visibility_mode": "open", "approval_mode": "direct_consent"},
        ),
        (
            ("department_scoped", "manager_routed"),
            {"visibility_mode": "open"},
            "high",
            {"visibility_mode": "open", "approval_mode": "manager_routed"},
        ),
        (
            ("open", "direct_consent"),
            {"visibility_mode": "department_scoped"},
            "high",
            {"visibility_mode": "department_scoped", "approval_mode": "direct_consent"},
        ),
        (
            ("open", "direct_consent"),
            {"visibility_mode": "department_scoped", "approval_mode": "manager_routed"},
            "normal",
            {"visibility_mode": "department_scoped", "approval_mode": "manager_routed"},
        ),
    ],
)
def test_collab_settings_dynamic_risk_and_confirmation(
    db: Session,
    demo: tuple,
    initial: tuple[str, str],
    patch: dict[str, Any],
    expected_risk: str,
    expected_after: dict[str, str],
) -> None:
    from app.domains.collab.policy import ApprovalMode, VisibilityMode
    from app.domains.collab.settings import CollabSettingsInput, save_collab_settings

    p = principal(db, demo)
    save_collab_settings(
        p,
        db,
        CollabSettingsInput(
            visibility_mode=VisibilityMode(initial[0]),
            approval_mode=ApprovalMode(initial[1]),
        ),
    )
    db.commit()
    row = proposal(
        db, demo, items=[{"function": "update_collab_settings", "args": patch}]
    )
    assert row.items[0]["risk"] == expected_risk
    assert row.items[0]["after"] == expected_after

    first = c.apply(db, p, row.id, row.revision)
    if expected_risk == "high":
        assert first.status == "draft" and first.confirmed_once_at is not None
        assert collab_settings.read_collab_settings(p, db).model_dump(
            mode="json", include={"visibility_mode", "approval_mode"}
        ) == {"visibility_mode": initial[0], "approval_mode": initial[1]}
        second = c.apply(db, p, row.id, row.revision)
        assert second.status == "applied"
    else:
        assert first.status == "applied"

    assert (
        collab_settings.read_collab_settings(p, db).model_dump(
            mode="json", include={"visibility_mode", "approval_mode"}
        )
        == expected_after
    )


@pytest.mark.parametrize(
    "bad_args",
    [
        {"enabled": True, "default_allocation_cap_percent": 49},
        {"enabled": True, "default_allocation_cap_percent": 101},
        {"enabled": True, "default_allocation_cap_percent": True},
        {"enabled": True, "default_allocation_cap_percent": "80"},
        {"enabled": "true", "default_allocation_cap_percent": 70},
        {"enabled": True, "org_id": "00000000-0000-0000-0000-000000000001"},
        {"enabled": True, "user_id": "00000000-0000-0000-0000-000000000001"},
        {"enabled": True, "requester_policy": "everyone"},
    ],
)
def test_capacity_settings_rejects_invalid_args(
    db: Session, demo: tuple, bad_args: dict[str, Any]
) -> None:
    with pytest.raises(c.ChangeSetError) as exc_info:
        proposal(
            db, demo, items=[{"function": "update_capacity_settings", "args": bad_args}]
        )
    assert exc_info.value.status_code == 422


def test_capacity_settings_preserves_merged_fields(db: Session, demo: tuple) -> None:
    p = principal(db, demo)
    first = proposal(
        db,
        demo,
        items=[
            {
                "function": "update_capacity_settings",
                "args": {"enabled": True, "default_allocation_cap_percent": 85},
            }
        ],
    )
    c.apply(db, p, first.id, first.revision)
    second = proposal(
        db,
        demo,
        items=[{"function": "update_capacity_settings", "args": {"enabled": False}}],
    )
    assert second.items[0]["after"] == {
        "enabled": False,
        "default_allocation_cap_percent": 85,
    }
    c.apply(db, p, second.id, second.revision)
    assert capacity_settings.read_settings(p, db).model_dump() == {
        "enabled": False,
        "default_allocation_cap_percent": 85,
    }


@pytest.mark.parametrize(
    "bad_args",
    [
        {},
        {"timezone": ""},
        {"timezone": "Mars/Phobos"},
        {"timezone": "../UTC"},
        {"timezone": "x" * 101},
        {"timezone": "Asia/Tokyo", "org_id": "00000000-0000-0000-0000-000000000001"},
        {"timezone": "Asia/Tokyo", "extra_field": "nope"},
    ],
)
def test_org_timezone_rejects_invalid_args(
    db: Session, demo: tuple, bad_args: dict[str, Any]
) -> None:
    with pytest.raises(c.ChangeSetError) as exc_info:
        proposal(
            db, demo, items=[{"function": "update_org_timezone", "args": bad_args}]
        )
    assert exc_info.value.status_code == 422


def test_org_timezone_multi_item_transaction(db: Session, demo: tuple) -> None:
    p = principal(db, demo)
    multi = proposal(
        db,
        demo,
        items=[
            {
                "function": "update_org_timezone",
                "args": {"timezone": "America/New_York"},
            },
            {
                "function": "update_capacity_settings",
                "args": {"enabled": True, "default_allocation_cap_percent": 90},
            },
        ],
    )
    assert c.apply(db, p, multi.id, multi.revision).status == "applied"
    assert read_timezone(db, p.org_id).timezone == "America/New_York"
    assert capacity_settings.read_settings(p, db).model_dump() == {
        "enabled": True,
        "default_allocation_cap_percent": 90,
    }
    reverse = c.undo(db, p, multi.id)
    assert reverse.status == "draft"
    assert c.apply(db, p, reverse.id, reverse.revision).status == "applied"
    assert read_timezone(db, p.org_id).timezone == "Asia/Shanghai"
    assert capacity_settings.read_settings(p, db).model_dump() == {
        "enabled": False,
        "default_allocation_cap_percent": 70,
    }
