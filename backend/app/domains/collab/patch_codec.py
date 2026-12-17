"""Lossless bidirectional JSONB codec, schema validation, and scope guards for GraphPatch."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from typing import Any, NoReturn, cast
from uuid import UUID

from fastapi import HTTPException
from pydantic import JsonValue

from app.domains.scheduling_core import patch as sp
from app.domains.scheduling_core import types as st

_WORK_KINDS = frozenset({"execution", "co_design", "review_mentoring", "verification"})
_REL_TYPES = frozenset({"work_dependency", "person_collaboration"})
_REL_KINDS = frozenset(
    {
        "finish_to_start",
        "start_to_start",
        "co_create",
        "mentor_review",
        "handoff",
        "parallel",
    }
)
_FEEDBACK_KINDS = frozenset({"leave", "load_change", "work_delay", "person_offboard"})
_PERSISTABLE_FEEDBACK_KINDS = frozenset({"work_delay"})
_OP_NAMES: dict[type[Any], str] = {
    sp.AddWork: "add_work",
    sp.RemoveWork: "remove_work",
    sp.SplitWork: "split_work",
    sp.MergeWorks: "merge_works",
    sp.ShiftWorkWindow: "shift_work_window",
    sp.AddRelation: "add_relation",
    sp.RemoveRelation: "remove_relation",
    sp.UpsertCommitment: "upsert_commitment",
    sp.RemoveCommitment: "remove_commitment",
    sp.InjectRTFeedback: "inject_rt_feedback",
}
_WORK_REQ = frozenset(
    {"work_id", "goal_id", "title", "deliverable", "window_start", "window_end"}
)
_WORK_OPT = frozenset(
    {
        "required_capabilities",
        "work_kind",
        "parent_work_id",
        "headcount",
        "allocation_percent",
    }
)
_REL_REQ = frozenset({"relation_id", "relation_type", "source_id", "target_id", "kind"})
_REL_OPT = frozenset(
    {
        "work_id",
        "work_title",
        "source_work_title",
        "target_work_title",
        "source_person_name",
        "target_person_name",
    }
)
_COMM_REQ = frozenset(
    {
        "commitment_id",
        "person_id",
        "work_id",
        "allocation_percent",
        "start_date",
        "end_date",
    }
)
_COMM_OPT = frozenset({"role_in_work", "person_name", "work_title"})
_RT_OPT = frozenset(
    {
        "person_id",
        "work_id",
        "week_start",
        "capacity_deduction_percent",
        "other_percent",
        "delay_days",
        "shift_commitments",
        "work_title",
        "person_name",
    }
)


class PatchInvalid(HTTPException):
    """Raised when a GraphPatch payload fails schema, primitive, or scope validation."""

    def __init__(self, detail: str = "Invalid GraphPatch payload") -> None:
        super().__init__(status_code=422, detail=detail)


def _fail(msg: str) -> NoReturn:
    raise PatchInvalid(msg)


def _require_mapping(
    raw: object, req: frozenset[str], opt: frozenset[str] = frozenset()
) -> Mapping[str, object]:
    if not isinstance(raw, Mapping):
        _fail("Patch node must be an object")
    raw_map = cast(Mapping[object, object], raw)
    if not all(isinstance(k, str) for k in raw_map):
        _fail("Patch object keys must be strings")
    mapping = cast(Mapping[str, object], raw_map)
    keys = set(mapping)
    missing = req - keys
    extra = keys - req - opt
    if missing or extra:
        parts = ["Invalid patch fields"]
        if missing:
            parts.append(f"missing={sorted(missing)}")
        if extra:
            parts.append(f"extra_count={len(extra)} allowed={sorted(req | opt)}")
        _fail(" ".join(parts))
    return mapping


def _require_str(value: object, *, min_len: int = 1) -> str:
    if not isinstance(value, str) or len(value) < min_len:
        _fail(f"Invalid string field (min_len={min_len})")
    return value


def _require_int(value: object) -> int:
    if type(value) is not int:
        _fail("Invalid integer field")
    return value


def _require_bool(value: object) -> bool:
    if type(value) is not bool:
        _fail("Invalid boolean field")
    return value


def _require_date(value: object) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if (
        isinstance(value, str)
        and len(value) == 10
        and value[4] == "-"
        and value[7] == "-"
    ):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise PatchInvalid("Invalid ISO date format (expected YYYY-MM-DD)") from exc
    _fail("Invalid date field (expected YYYY-MM-DD)")


def _require_list(value: object) -> list[object]:
    if not isinstance(value, list):
        _fail("Patch collection field must be a list")
    return cast(list[object], value)


def _decode_work(raw: object) -> st.WorkNode:
    m = _require_mapping(raw, _WORK_REQ, _WORK_OPT)
    reqs = tuple(
        st.CapabilityRequirement(
            _require_str(rm["key"]),
            _require_str(rm["minimum_level"]),
            _require_bool(rm["required"]) if "required" in rm else True,
        )
        for item in _require_list(m.get("required_capabilities", []))
        if (
            rm := _require_mapping(
                item, frozenset({"key", "minimum_level"}), frozenset({"required"})
            )
        )
    )
    work_kind = _require_str(m.get("work_kind", "execution"))
    if work_kind not in _WORK_KINDS:
        _fail(f"Invalid work_kind; allowed={sorted(_WORK_KINDS)}")
    parent_work_id = m.get("parent_work_id")
    raw_alloc = m.get("allocation_percent")
    alloc = _require_int(raw_alloc) if raw_alloc is not None else None
    if alloc is not None and not (1 <= alloc <= 100):
        _fail("Work allocation_percent must be between 1 and 100")
    headcount = _require_int(m.get("headcount", 1))
    if headcount < 1:
        _fail("Work headcount must be >= 1")
    return st.WorkNode(
        work_id=_require_str(m["work_id"]),
        goal_id=_require_str(m["goal_id"]),
        title=_require_str(m["title"], min_len=0),
        deliverable=_require_str(m["deliverable"], min_len=0),
        window_start=_require_date(m["window_start"]),
        window_end=_require_date(m["window_end"]),
        required_capabilities=reqs,
        work_kind=cast(st._WorkKind, work_kind),
        parent_work_id=_require_str(parent_work_id)
        if parent_work_id is not None
        else None,
        headcount=headcount,
        allocation_percent=alloc,
    )


def _decode_relation(raw: object) -> st.RelationEdge:
    m = _require_mapping(raw, _REL_REQ, _REL_OPT)
    rel_type = _require_str(m["relation_type"])
    kind = _require_str(m["kind"])
    if rel_type not in _REL_TYPES or kind not in _REL_KINDS:
        _fail(
            f"Invalid relation_type/kind; relation_type={sorted(_REL_TYPES)} kind={sorted(_REL_KINDS)}"
        )
    work_id = m.get("work_id")
    try:
        return st.RelationEdge(
            relation_id=_require_str(m["relation_id"]),
            relation_type=cast(Any, rel_type),
            source_id=_require_str(m["source_id"]),
            target_id=_require_str(m["target_id"]),
            kind=cast(st._RelKind, kind),
            work_id=_require_str(work_id) if work_id is not None else None,
        )
    except ValueError as exc:
        if rel_type == "work_dependency":
            raise PatchInvalid(
                "work_dependency requires kind in ['finish_to_start', 'start_to_start'] and work_id=null"
            ) from exc
        raise PatchInvalid(
            "person_collaboration requires kind in ['co_create', 'mentor_review', 'handoff', 'parallel'] and non-empty work_id"
        ) from exc


def _decode_commitment(raw: object) -> st.CommitmentEdge:
    m = _require_mapping(raw, _COMM_REQ, _COMM_OPT)
    return st.CommitmentEdge(
        commitment_id=_require_str(m["commitment_id"]),
        person_id=_require_str(m["person_id"]),
        work_id=_require_str(m["work_id"]),
        allocation_percent=_require_int(m["allocation_percent"]),
        start_date=_require_date(m["start_date"]),
        end_date=_require_date(m["end_date"]),
        role_in_work=_require_str(m.get("role_in_work", "execution")),
    )


def _decode_relations_and_commitments(
    m: Mapping[str, object],
) -> tuple[tuple[st.RelationEdge, ...], tuple[st.CommitmentEdge, ...]]:
    relations = tuple(
        _decode_relation(r) for r in _require_list(m.get("new_relations", []))
    )
    commitments = tuple(
        _decode_commitment(c) for c in _require_list(m.get("new_commitments", []))
    )
    return relations, commitments


def _decode_op(raw: object) -> sp.PatchOp:
    if not isinstance(raw, Mapping) or "op" not in raw:
        _fail("Patch operation missing 'op' field")
    raw_map = cast(Mapping[object, object], raw)
    if not all(isinstance(k, str) for k in raw_map):
        _fail("Patch object keys must be strings")
    m = cast(Mapping[str, object], raw_map)
    op = _require_str(m["op"])
    if op == "add_work":
        _require_mapping(m, frozenset({"op", "work"}))
        return sp.AddWork(_decode_work(m["work"]))
    if op == "remove_work":
        _require_mapping(m, frozenset({"op", "work_id"}), frozenset({"work_title"}))
        return sp.RemoveWork(_require_str(m["work_id"]))
    if op == "split_work":
        _require_mapping(
            m,
            frozenset({"op", "source_work_id", "new_works"}),
            frozenset({"new_relations", "new_commitments", "work_title"}),
        )
        new_works = tuple(_decode_work(w) for w in _require_list(m["new_works"]))
        if not new_works:
            _fail("split_work.new_works must not be empty")
        return sp.SplitWork(
            _require_str(m["source_work_id"]),
            new_works,
            *_decode_relations_and_commitments(m),
        )
    if op == "merge_works":
        _require_mapping(
            m,
            frozenset({"op", "source_work_ids", "merged_work"}),
            frozenset({"new_relations", "new_commitments", "source_work_titles"}),
        )
        source_ids = tuple(_require_str(x) for x in _require_list(m["source_work_ids"]))
        if len(source_ids) < 2:
            _fail("merge_works requires at least 2 source_work_ids")
        return sp.MergeWorks(
            source_ids,
            _decode_work(m["merged_work"]),
            *_decode_relations_and_commitments(m),
        )
    if op == "shift_work_window":
        _require_mapping(
            m,
            frozenset({"op", "work_id", "delta_days"}),
            frozenset({"shift_commitments", "work_title"}),
        )
        shift_c = (
            _require_bool(m["shift_commitments"]) if "shift_commitments" in m else True
        )
        return sp.ShiftWorkWindow(
            _require_str(m["work_id"]), _require_int(m["delta_days"]), shift_c
        )
    if op == "add_relation":
        _require_mapping(m, frozenset({"op", "relation"}))
        return sp.AddRelation(_decode_relation(m["relation"]))
    if op == "remove_relation":
        _require_mapping(m, frozenset({"op", "relation_id"}))
        return sp.RemoveRelation(_require_str(m["relation_id"]))
    if op == "upsert_commitment":
        _require_mapping(m, frozenset({"op", "commitment"}))
        return sp.UpsertCommitment(_decode_commitment(m["commitment"]))
    if op == "remove_commitment":
        _require_mapping(m, frozenset({"op", "commitment_id"}))
        return sp.RemoveCommitment(_require_str(m["commitment_id"]))
    if op == "inject_rt_feedback":
        _require_mapping(m, frozenset({"op", "kind"}), _RT_OPT)
        kind = _require_str(m["kind"])
        if kind not in _FEEDBACK_KINDS:
            _fail(f"Invalid feedback kind; allowed={sorted(_FEEDBACK_KINDS)}")
        person_id = m.get("person_id")
        work_id = m.get("work_id")
        week_start = m.get("week_start")
        deduction = m.get("capacity_deduction_percent")
        other_pct = m.get("other_percent")
        delay_days = m.get("delay_days")
        shift_c = (
            _require_bool(m["shift_commitments"]) if "shift_commitments" in m else True
        )
        return sp.InjectRTFeedback(
            kind=cast(Any, kind),
            person_id=_require_str(person_id) if person_id is not None else None,
            work_id=_require_str(work_id) if work_id is not None else None,
            week_start=_require_date(week_start) if week_start is not None else None,
            capacity_deduction_percent=_require_int(deduction)
            if deduction is not None
            else None,
            other_percent=_require_int(other_pct) if other_pct is not None else None,
            delay_days=_require_int(delay_days) if delay_days is not None else None,
            shift_commitments=shift_c,
        )
    _fail(f"Unknown patch op; allowed={sorted(_OP_NAMES.values())}")


def _to_json(value: object) -> JsonValue:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        # ``is_hold`` is a runtime-only CommitmentEdge flag, never persisted in ops.
        return {str(k): _to_json(val) for k, val in value.items() if k != "is_hold"}
    if isinstance(value, (list, tuple)):
        return [_to_json(item) for item in value]
    return cast(JsonValue, value)


_PATCH_META_EXTRAS = (
    "work_windows",
    "goal_target_start",
    "goal_target_end",
    "add_works",
    "cancel_commitments",
    "expected_commitments",
    "committed_diff",
)
_DIFF_SNAP_KEYS = frozenset({"start_date", "end_date", "allocation_percent"})
_DIFF_ITEM_REQ = frozenset(
    {
        "commitment_id",
        "employee_id",
        "work_id",
        "role_in_work",
        "from_upsert",
        "before",
        "after",
    }
)
_DIFF_ITEM_OPT = frozenset({"work_title"})


def _validate_diff_snap(raw: object) -> None:
    if raw is None:
        return
    sm = _require_mapping(raw, _DIFF_SNAP_KEYS)
    if _require_date(sm["end_date"]) < _require_date(sm["start_date"]):
        _fail("Invalid committed_diff date window")
    if not 1 <= _require_int(sm["allocation_percent"]) <= 100:
        _fail("Invalid committed_diff allocation_percent")


def _snap_edge(c: st.CommitmentEdge) -> dict[str, JsonValue]:
    return {
        "start_date": c.start_date.isoformat(),
        "end_date": c.end_date.isoformat(),
        "allocation_percent": c.allocation_percent,
    }


def diff_commitment_maps(
    before_map: Mapping[str, st.CommitmentEdge],
    after_map: Mapping[str, st.CommitmentEdge],
    upserted_ids: Collection[str],
    work_titles: Mapping[str, str],
) -> list[dict[str, JsonValue]]:
    """Build zero-PII commitment diff entries from before/after commitment maps."""
    up_set = set(upserted_ids)
    out: list[dict[str, JsonValue]] = []
    for cid in dict.fromkeys((*after_map, *before_map)):
        bc, ac = before_map.get(cid), after_map.get(cid)
        if bc == ac and cid not in up_set:
            continue
        ref = ac or bc
        assert ref is not None
        row: dict[str, JsonValue] = {
            "commitment_id": cid,
            "employee_id": ref.person_id,
            "work_id": ref.work_id,
            "role_in_work": ref.role_in_work,
            "from_upsert": cid in up_set,
            "before": _snap_edge(bc) if bc is not None else None,
            "after": _snap_edge(ac) if ac is not None else None,
        }
        if title := work_titles.get(ref.work_id):
            row["work_title"] = title
        out.append(row)
    return out


def diff_patch_commitments(
    before_graph: st.WorldGraph, gp: sp.GraphPatch
) -> tuple[list[dict[str, JsonValue]], st.WorldGraph]:
    """Apply gp via scheduling_core and return zero-PII commitment diffs plus after_graph."""
    from dataclasses import replace

    have_g = {gn.goal_id for gn in before_graph.goals}
    extra_g: list[st.GoalNode] = []
    for op in gp.ops:
        ws = (
            (op.work,)
            if isinstance(op, sp.AddWork)
            else (
                op.new_works
                if isinstance(op, sp.SplitWork)
                else ((op.merged_work,) if isinstance(op, sp.MergeWorks) else ())
            )
        )
        for w in ws:
            if w.goal_id not in have_g:
                have_g.add(w.goal_id)
                extra_g.append(st.GoalNode(w.goal_id, "", w.window_start, w.window_end))
    bg = replace(
        before_graph,
        goals=(*before_graph.goals, *extra_g) if extra_g else before_graph.goals,
        commitments=tuple(
            c for c in before_graph.commitments if "::hold::" not in c.commitment_id
        ),
        people=tuple(
            replace(
                person,
                active_commitments=tuple(
                    c
                    for c in person.active_commitments
                    if "::hold::" not in c.commitment_id
                ),
            )
            if any("::hold::" in c.commitment_id for c in person.active_commitments)
            else person
            for person in before_graph.people
        ),
    )
    after_graph = sp.apply_patch(bg, gp)
    b_map = {c.commitment_id: c for c in bg.commitments}
    a_map = {c.commitment_id: c for c in after_graph.commitments}
    wt = {w.work_id: w.title for w in (*bg.works, *after_graph.works)}
    upserted: set[str] = set()
    for op in gp.ops:
        if isinstance(op, sp.UpsertCommitment):
            upserted.add(op.commitment.commitment_id)
        elif isinstance(op, (sp.SplitWork, sp.MergeWorks)):
            upserted.update(c.commitment_id for c in op.new_commitments)
    return diff_commitment_maps(b_map, a_map, upserted, wt), after_graph


def with_committed_diff(
    raw_ops: Sequence[Mapping[str, JsonValue]],
    diff: Sequence[Mapping[str, JsonValue]],
) -> list[dict[str, JsonValue]]:
    """Return a new JSONB ops list with patch_meta.committed_diff attached."""
    ops_out = [dict(x) for x in raw_ops]
    diff_val = cast(JsonValue, [dict(d) for d in diff])
    if ops_out and ops_out[0].get("op") == "patch_meta":
        ops_out[0] = {**ops_out[0], "committed_diff": diff_val}
    else:
        ops_out.insert(0, {"op": "patch_meta", "committed_diff": diff_val})
    return ops_out


def encode_patch(
    patch: sp.GraphPatch,
    *,
    allow_elastic: bool = False,
    allow_unknown_workload: bool = False,
    extra_meta: Mapping[str, JsonValue] | None = None,
) -> list[dict[str, JsonValue]]:
    """Validate and deterministically encode a GraphPatch into JSONB ops."""
    if not isinstance(patch, sp.GraphPatch):
        _fail("Invalid GraphPatch object")
    if not isinstance(patch.note, str):
        _fail(f"Invalid patch note field: {patch.note!r}")
    if type(allow_elastic) is not bool:
        _fail(f"Invalid allow_elastic flag: {allow_elastic!r}")
    if type(allow_unknown_workload) is not bool:
        _fail(f"Invalid allow_unknown_workload flag: {allow_unknown_workload!r}")
    extras: dict[str, JsonValue] = {}
    if extra_meta:
        for k, v in extra_meta.items():
            if k not in _PATCH_META_EXTRAS:
                _fail(f"Unsupported patch_meta key: {k}")
            if v:
                extras[k] = v
    encoded: list[dict[str, JsonValue]] = []
    if patch.note or allow_elastic or allow_unknown_workload or extras:
        meta: dict[str, JsonValue] = {"op": "patch_meta"}
        if patch.note:
            meta["note"] = patch.note
        if allow_elastic:
            meta["allow_elastic"] = True
        if allow_unknown_workload:
            meta["allow_unknown_workload"] = True
        meta.update(extras)
        encoded.append(meta)
    for op in patch.ops:
        name = _OP_NAMES.get(type(op))
        if name is None or not is_dataclass(op):
            _fail(f"Unsupported patch op: {type(op).__name__}")
        item = {"op": name, **cast(dict[str, JsonValue], _to_json(asdict(op)))}
        _decode_op(item)
        encoded.append(item)
    return encoded


def decode_patch(raw_ops: object) -> sp.GraphPatch:
    """Validate JSONB ops and decode deterministically into a GraphPatch."""
    items = _require_list(raw_ops)
    note = ""
    start = 0
    if items and isinstance(items[0], Mapping) and items[0].get("op") == "patch_meta":
        meta = _require_mapping(
            items[0],
            frozenset({"op"}),
            frozenset(
                {"note", "allow_elastic", "allow_unknown_workload", *_PATCH_META_EXTRAS}
            ),
        )
        if len(meta) == 1:
            _fail("patch_meta requires note or allow_elastic")
        if "note" in meta:
            note = _require_str(meta["note"], min_len=0)
        for bk in ("allow_elastic", "allow_unknown_workload"):
            if bk in meta:
                _require_bool(meta[bk])
        for gk in ("goal_target_start", "goal_target_end"):
            if gk in meta:
                _require_date(meta[gk])
        for aw in _require_list(meta["add_works"]) if "add_works" in meta else ():
            awm = _require_mapping(
                aw,
                frozenset({"id", "title", "window_start", "window_end"}),
                frozenset({"parent_work_id", "allocation_percent"}),
            )
            _require_str(awm["title"], min_len=1)
            pwid_aw = awm.get("parent_work_id")
            if (
                parse_collab_uuid(_require_str(awm["id"])) is None
                or (
                    pwid_aw is not None
                    and parse_collab_uuid(_require_str(pwid_aw)) is None
                )
                or _require_date(awm["window_end"]) < _require_date(awm["window_start"])
            ):
                _fail("Invalid add_works entry")
            if "allocation_percent" in awm and awm["allocation_percent"] is not None:
                if not 1 <= _require_int(awm["allocation_percent"]) <= 100:
                    _fail("Invalid add_works allocation_percent")
        for w in _require_list(meta["work_windows"]) if "work_windows" in meta else ():
            wm = _require_mapping(
                w,
                frozenset({"work_id", "window_start", "window_end"}),
                frozenset({"expected_window_start", "expected_window_end"}),
            )
            if parse_collab_uuid(_require_str(wm["work_id"])) is None or _require_date(
                wm["window_end"]
            ) < _require_date(wm["window_start"]):
                _fail("Invalid work_windows entry")
            for ek in ("expected_window_start", "expected_window_end"):
                if ek in wm:
                    _require_date(wm[ek])
        for ec in (
            _require_list(meta["expected_commitments"])
            if "expected_commitments" in meta
            else ()
        ):
            em_i = _require_mapping(
                ec,
                frozenset(
                    {
                        "commitment_id",
                        "status",
                        "start_date",
                        "end_date",
                        "allocation_percent",
                    }
                ),
            )
            if parse_collab_uuid(_require_str(em_i["commitment_id"])) is None:
                _fail("Invalid expected_commitments commitment_id")
            _require_str(em_i["status"], min_len=1)
            _require_date(em_i["start_date"])
            _require_date(em_i["end_date"])
            if not 1 <= _require_int(em_i["allocation_percent"]) <= 100:
                _fail("Invalid expected_commitments allocation_percent")
        for c in (
            _require_list(meta["cancel_commitments"])
            if "cancel_commitments" in meta
            else ()
        ):
            cv = (
                _require_mapping(
                    c,
                    frozenset({"commitment_id"}),
                    frozenset({"employee_id", "work_title"}),
                )["commitment_id"]
                if isinstance(c, Mapping)
                else c
            )
            if parse_collab_uuid(_require_str(cv)) is None:
                _fail("Invalid cancel_commitments commitment_id")
        for cd in (
            _require_list(meta["committed_diff"]) if "committed_diff" in meta else ()
        ):
            cdm = _require_mapping(cd, _DIFF_ITEM_REQ, _DIFF_ITEM_OPT)
            _require_str(cdm["commitment_id"], min_len=1)
            if parse_collab_uuid(_require_str(cdm["employee_id"])) is None:
                _fail("Invalid committed_diff employee_id")
            _require_str(cdm["work_id"], min_len=1)
            _require_str(cdm["role_in_work"], min_len=1)
            _require_bool(cdm["from_upsert"])
            if "work_title" in cdm and cdm["work_title"] is not None:
                _require_str(cdm["work_title"], min_len=0)
            _validate_diff_snap(cdm["before"])
            _validate_diff_snap(cdm["after"])
        start = 1
    decoded: list[sp.PatchOp] = []
    for idx, item in enumerate(items[start:], start=start):
        if isinstance(item, Mapping) and item.get("op") == "patch_meta":
            raise PatchInvalid(
                f"ops[{idx}](patch_meta): patch_meta is only allowed once as the first item (ops[0])"
            )
        try:
            decoded.append(_decode_op(item))
        except PatchInvalid as exc:
            op_name = (
                raw_op
                if isinstance(item, Mapping)
                and isinstance(raw_op := item.get("op"), str)
                and raw_op in _OP_NAMES.values()
                else None
            )
            prefix = f"ops[{idx}]({op_name})" if op_name else f"ops[{idx}]"
            raise PatchInvalid(f"{prefix}: {exc.detail}") from None
    return sp.GraphPatch(ops=tuple(decoded), note=note)


def extract_allow_elastic(raw_ops: object) -> bool:
    """Read persisted allow_elastic flag from raw JSONB ops."""
    if (
        isinstance(raw_ops, Sequence)
        and not isinstance(raw_ops, (str, bytes))
        and raw_ops
    ):
        if isinstance(m := raw_ops[0], Mapping) and m.get("op") == "patch_meta":
            return m.get("allow_elastic") is True
    return False


def extract_allow_unknown_workload(raw_ops: object) -> bool:
    """Read persisted allow_unknown_workload flag from raw JSONB ops."""
    if (
        isinstance(raw_ops, Sequence)
        and not isinstance(raw_ops, (str, bytes))
        and raw_ops
    ):
        if isinstance(m := raw_ops[0], Mapping) and m.get("op") == "patch_meta":
            return m.get("allow_unknown_workload") is True
    return False


def extract_patch_meta(raw_ops: object) -> dict[str, JsonValue]:
    """Read optional patch_meta header mapping from raw JSONB ops."""
    if (
        isinstance(raw_ops, Sequence)
        and not isinstance(raw_ops, (str, bytes))
        and raw_ops
        and isinstance(m := raw_ops[0], Mapping)
        and m.get("op") == "patch_meta"
    ):
        return {str(k): cast(JsonValue, v) for k, v in m.items()}
    return {}


def parse_collab_uuid(raw: str) -> UUID | None:
    """Parse a collab UUID while hard-rejecting synthetic ``::hold::`` edge IDs."""
    if "::hold::" in raw:
        _fail("Synthetic hold ID is forbidden here")
    try:
        return UUID(raw)
    except ValueError:
        return None


def require_employee_uuid(raw: str) -> UUID:
    """Parse a required employee UUID, rejecting non-UUIDs and ``::hold::`` IDs."""
    parsed = parse_collab_uuid(raw)
    if parsed is None:
        _fail("Invalid employee UUID")
    return parsed


def validate_patch_scope(goal_id: UUID | None, patch: sp.GraphPatch) -> None:
    """Enforce single-goal ownership and reject synthetic ``::hold::`` IDs across patch ops."""
    expected = str(goal_id) if goal_id is not None else None
    seen: set[str] = set()
    for op in patch.ops:
        works = (
            (op.work,)
            if isinstance(op, sp.AddWork)
            else op.new_works
            if isinstance(op, sp.SplitWork)
            else (op.merged_work,)
            if isinstance(op, sp.MergeWorks)
            else ()
        )
        for w in works:
            seen.add(w.goal_id)
            if (expected is not None and w.goal_id != expected) or len(seen) > 1:
                _fail("Patch work node must belong to target goal")
        if isinstance(op, sp.UpsertCommitment):
            parse_collab_uuid(op.commitment.commitment_id)
        elif isinstance(op, sp.RemoveCommitment):
            parse_collab_uuid(op.commitment_id)
        for c in getattr(op, "new_commitments", ()):
            parse_collab_uuid(c.commitment_id)


def non_committable_op_codes(patch: sp.GraphPatch) -> tuple[str, ...]:
    """Return deduplicated codes for sandbox-only ops unsupported by DB persistence."""
    codes: list[str] = []
    for op in patch.ops:
        if (
            isinstance(op, sp.InjectRTFeedback)
            and op.kind not in _PERSISTABLE_FEEDBACK_KINDS
        ):
            code = f"rt_feedback_{op.kind}"
            if code not in codes:
                codes.append(code)
    return tuple(codes)
