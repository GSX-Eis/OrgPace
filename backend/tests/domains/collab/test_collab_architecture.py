"""AST & SQLModel FK gate locking L0 profile/foundation and collab boundaries."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from sqlalchemy import Column, ForeignKey, Integer, MetaData, Table
from sqlmodel import SQLModel

import app.domains  # noqa: F401
import app.models  # noqa: F401

pytestmark = pytest.mark.unit
APP = Path(__file__).resolve().parents[3] / "app"
L0 = frozenset(
    "profile evidence capability org account audit base scheduling_core".split()
)
ALLOW = frozenset({"models", "calendar", "workload_weeks", "settings", "forecast"})
WORKER_COLLAB_ALLOW = frozenset(
    {
        "app.domains.collab.commit_gate.expire_patches",
        "app.domains.collab.rt_feedback.evaluate_rt_feedback_for_org",
        "app.domains.collab.tracking.refresh_tracking_for_org",
    }
)


def _mods(path: Path, rel: str) -> list[str]:
    out, pkg = [], ["app", *Path(rel).parts[:-1]]
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=rel)):
        if isinstance(n, ast.Import):
            out.extend(a.name for a in n.names)
        elif isinstance(n, ast.ImportFrom):
            if n.level > len(pkg):
                out.append(f"<escape:{rel}>")
                continue
            pfx = ".".join(pkg[: len(pkg) - n.level + 1]) if n.level else ""
            base = ".".join(filter(None, [pfx, n.module]))
            out.extend(f"{base}.{a.name}" if base else a.name for a in n.names)
    return out


def scan_import_violations(app_dir: Path) -> list[str]:
    """Check L0->collab zero-import and collab->legacy capacity/planning boundaries."""
    errs, ddir = [], app_dir / "domains"
    for path in sorted(ddir.rglob("*.py")) if ddir.exists() else ():
        ra, rd = path.relative_to(app_dir).as_posix(), path.relative_to(ddir)
        if ra == "domains/__init__.py":
            continue
        dom = "base" if len(rd.parts) == 1 and path.name == "base.py" else rd.parts[0]
        for m in _mods(path, ra):
            in_c = m == "app.domains.collab" or m.startswith("app.domains.collab.")
            in_p = m == "app.domains.planning" or m.startswith("app.domains.planning.")
            if dom in L0 and in_c:
                errs.append(f"{ra}: L0->collab '{m}'")
            elif dom == "collab":
                if in_p or m == "app.domains.capacity":
                    errs.append(f"{ra}: forbidden '{m}'")
                elif (
                    m.startswith("app.domains.capacity.")
                    and m.split(".")[3] not in ALLOW
                ):
                    errs.append(f"{ra}: collab->capacity '{m}'")
    wdir = app_dir / "worker"
    for path in sorted(wdir.rglob("*.py")) if wdir.exists() else ():
        ra = path.relative_to(app_dir).as_posix()
        for m in _mods(path, ra):
            if (
                m == "app.domains.collab" or m.startswith("app.domains.collab.")
            ) and not (ra == "worker/tasks.py" and m in WORKER_COLLAB_ALLOW):
                errs.append(f"{ra}: worker->collab '{m}'")
    return sorted(set(errs))


_COLLAB_FK_ALLOWLIST = frozenset({("bot_session", "collab_goal")})


def scan_foreign_key_violations(md: MetaData) -> list[str]:
    """Ensure no non-collab (except allowlisted L3->L2 refs) holds a FK to collab_*."""
    return sorted(
        f"{t.name}->{k.target_fullname.split('.')[0]}"
        for t in md.tables.values()
        if not t.name.startswith("collab_")
        for k in t.foreign_keys
        if k.target_fullname.startswith("collab_")
        and (t.name, k.target_fullname.split(".")[0]) not in _COLLAB_FK_ALLOWLIST
    )


def test_l0_and_collab_import_boundaries() -> None:
    assert scan_import_violations(APP) == []
    assert scan_foreign_key_violations(SQLModel.metadata) == []


def test_import_and_fk_mutation_counterexamples(tmp_path: Path) -> None:
    def chk(rel: str, src: str) -> list[str]:
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(src, encoding="utf-8")
        return scan_import_violations(root)

    for d in L0 - {"base"}:
        assert chk(f"domains/{d}/b.py", "from app.domains.collab import models\n")
    for rel, src in (
        ("domains/evidence/b2.py", "from ..collab import graph_store\n"),
        ("domains/capability/b2.py", "def f(): import app.domains.collab.policy\n"),
        ("domains/org/b2.py", "if False: from app.domains.collab import models\n"),
        ("domains/base.py", "from app.domains.collab import models\n"),
        ("domains/collab/b.py", "from app.domains import capacity\n"),
        ("domains/collab/b.py", "from app.domains.planning import snapshot\n"),
        (
            "worker/tasks.py",
            "from app.domains.collab.commit_gate import preview_patch\n",
        ),
        ("worker/tasks.py", "from app.domains.collab import models\n"),
        ("worker/tasks.py", "from app.domains.collab import tracking\n"),
        (
            "worker/other.py",
            "from app.domains.collab.tracking import refresh_tracking_for_org\n",
        ),
    ):
        assert chk(rel, src), rel
    for m in ("demand", "project", "proposal", "assignment", "extension"):
        assert chk("domains/collab/b.py", f"from app.domains.capacity.{m} import x\n")
    ok = "\n".join(f"from app.domains.capacity import {m}" for m in ALLOW)
    assert chk("domains/collab/ok.py", ok) == []
    ok_worker = (
        "from app.domains.collab.commit_gate import expire_patches\n"
        "from app.domains.collab.tracking import refresh_tracking_for_org\n"
    )
    assert chk("worker/tasks.py", ok_worker) == []
    md = MetaData()
    Table("collab_goal", md, Column("id", Integer, primary_key=True))
    Table("profile_probe", md, Column("goal_id", Integer, ForeignKey("collab_goal.id")))
    assert scan_foreign_key_violations(md) == ["profile_probe->collab_goal"]
