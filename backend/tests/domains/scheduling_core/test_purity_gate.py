"""AST zero-external-dependency & zero-department-filter purity gate."""

import ast
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
CORE_DIR = Path(__file__).resolve().parents[3] / "app" / "domains" / "scheduling_core"
_BAD_ID = frozenset({"department_id", "department", "department_ids", "departments"})
_BAD = _BAD_ID | {"organization_meta"}


def _check_mod(mod: str, rp: str) -> str | None:
    if mod == "app.domains.scheduling_core" or mod.startswith(
        "app.domains.scheduling_core."
    ):
        return None
    top = mod.split(".")[0]
    if top == "app":
        return f"{rp}: forbidden app import '{mod}'"
    if top == "ortools":
        return (
            None
            if rp == "cpsat_adapter.py"
            else f"{rp}: ortools only in cpsat_adapter.py"
        )
    return (
        None if top in sys.stdlib_module_names else f"{rp}: non-stdlib import '{mod}'"
    )


def check_scheduling_core_purity(package_dir: Path) -> list[str]:
    """Scan all Python files in scheduling_core for forbidden imports or dept filters."""
    out: list[str] = []
    for path in sorted(package_dir.rglob("*.py")):
        rel = path.relative_to(package_dir)
        rp, parts = (
            rel.as_posix(),
            ["app", "domains", "scheduling_core", *rel.parts[:-1]],
        )
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=rp)):
            mods: list[str] = []
            if isinstance(n, ast.Import):
                mods = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom):
                if n.level > len(parts):
                    out.append(f"{rp}: relative import escapes package")
                elif n.level > 0:
                    pfx = [
                        *parts[: len(parts) - n.level + 1],
                        *([n.module] if n.module else []),
                    ]
                    mods = [".".join([*pfx, a.name]) for a in n.names]
                elif n.module:
                    mods = [n.module]
            out.extend(err for m in mods if (err := _check_mod(m, rp)))
            if isinstance(n, ast.Attribute) and n.attr in _BAD:
                out.append(f"{rp}: forbidden attr '.{n.attr}'")
            elif (
                isinstance(n, (ast.Name, ast.arg))
                and (nm := n.id if isinstance(n, ast.Name) else n.arg) in _BAD_ID
            ):
                out.append(f"{rp}: forbidden id '{nm}'")
            elif (
                isinstance(n, ast.Subscript)
                and isinstance(n.slice, ast.Constant)
                and n.slice.value in _BAD
            ):
                out.append(f"{rp}: forbidden key '{n.slice.value}'")
            elif (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id in {"getattr", "hasattr", "setattr"}
                and len(n.args) >= 2
                and isinstance(n.args[1], ast.Constant)
                and n.args[1].value in _BAD
            ):
                out.append(f"{rp}: forbidden {n.func.id} '{n.args[1].value}'")
    return sorted(set(out))


def test_scheduling_core_is_pure_and_ortools_scoped(tmp_path: Path) -> None:
    assert (CORE_DIR / "types.py").exists() and (CORE_DIR / "patch.py").exists()
    assert check_scheduling_core_purity(CORE_DIR) == []
    ca = tmp_path / "cpsat_adapter.py"
    ca.write_text("from ortools.sat.python import cp_model\n", encoding="utf-8")
    assert check_scheduling_core_purity(tmp_path) == []
    ca.write_text(
        "from ortools.sat.python import cp_model\nfrom app.domains.planning import s\n",
        encoding="utf-8",
    )
    assert check_scheduling_core_purity(tmp_path) == [
        "cpsat_adapter.py: forbidden app import 'app.domains.planning'"
    ]


_MUTATIONS = [
    ("a.py", "import sqlalchemy\n", "non-stdlib import 'sqlalchemy'"),
    ("b.py", "from sqlmodel import Session\n", "non-stdlib import 'sqlmodel'"),
    ("c.py", "from fastapi import HTTPException\n", "non-stdlib import 'fastapi'"),
    ("d.py", "from pydantic import BaseModel\n", "non-stdlib import 'pydantic'"),
    ("models.py", "def f():\n    import sqlalchemy\n", "'sqlalchemy'"),
    ("e.py", "def f():\n    from app.authz.policies import can\n", "app.authz"),
    ("f.py", "from app.domains.org.models import Dept\n", "app.domains.org"),
    ("g.py", "from ..org import service\n", "app.domains.org.service"),
    ("types.py", "from ortools.sat.python import cp_model\n", "cpsat_adapter"),
    ("h.py", "def f(p):\n    return p.department_id\n", "'.department_id'"),
    ("i.py", "def f(p):\n    return p.organization_meta\n", "'.organization_meta'"),
    ("j.py", "def f(department_id: str):\n    return department_id\n", "department_id"),
    ("k.py", "def f(p):\n    return getattr(p, 'department', None)\n", "getattr"),
]


@pytest.mark.parametrize(("rel_path", "source", "expected"), _MUTATIONS)
def test_purity_gate_catches_mutations(
    tmp_path: Path, rel_path: str, source: str, expected: str
) -> None:
    p = tmp_path / rel_path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(source, encoding="utf-8")
    assert any(expected in v for v in check_scheduling_core_purity(tmp_path))
