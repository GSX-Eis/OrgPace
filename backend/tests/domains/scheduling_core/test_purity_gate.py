"""AST zero-external-dependency & zero-department-filter purity gate."""

import ast
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
CORE_DIR = Path(__file__).resolve().parents[3] / "app" / "domains" / "scheduling_core"
_BAD_ID = frozenset({"department_id", "department", "department_ids", "departments"})
_BAD = _BAD_ID | {"organization_meta"}


_CORE = "app.domains.scheduling_core"
_BAD_FN = frozenset({"getattr", "hasattr", "setattr"})
_BAD_STDLIB = frozenset(
    {
        "sqlite3",
        "urllib",
        "http",
        "socket",
        "subprocess",
        "pathlib",
        "os",
        "io",
        "shutil",
        "tempfile",
        "importlib",
    }
)
_BAD_REFLECT = frozenset({"__import__", "import_module"})


def _check_mod(mod: str, rp: str) -> str | None:
    if mod == _CORE or mod.startswith(f"{_CORE}."):
        return None
    top = mod.split(".")[0]
    if top == "app":
        return f"{rp}: forbidden app import '{mod}'"
    if top == "ortools":
        msg = f"{rp}: ortools only in cpsat_adapter.py"
        return None if rp == "cpsat_adapter.py" else msg
    if top in _BAD_STDLIB:
        return f"{rp}: forbidden stdlib IO/reflection import '{mod}'"
    msg = f"{rp}: non-stdlib import '{mod}'"
    return None if top in sys.stdlib_module_names else msg


def _cstr(n: ast.AST) -> str | None:
    return n.value if isinstance(n, ast.Constant) and isinstance(n.value, str) else None


def check_scheduling_core_purity(package_dir: Path) -> list[str]:
    """Scan all Python files in scheduling_core for forbidden imports or dept filters."""
    out: list[str] = []
    for path in sorted(package_dir.rglob("*.py")):
        rel = path.relative_to(package_dir)
        rp, parts = rel.as_posix(), [*_CORE.split("."), *rel.parts[:-1]]
        for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=rp)):
            mods: list[str] = []
            if isinstance(n, ast.Import):
                mods = [a.name for a in n.names]
            elif isinstance(n, ast.ImportFrom):
                if n.level > len(parts):
                    out.append(f"{rp}: relative import escapes package")
                elif n.level > 0:
                    pre = parts[: len(parts) - n.level + 1]
                    pfx = [*pre, *([n.module] if n.module else [])]
                    mods = [".".join([*pfx, a.name]) for a in n.names]
                elif n.module:
                    mods = [n.module]
            out.extend(err for m in mods if (err := _check_mod(m, rp)))
            if isinstance(n, ast.Attribute) and n.attr in _BAD | _BAD_REFLECT:
                out.append(f"{rp}: forbidden attr '.{n.attr}'")
            elif isinstance(n, ast.Name) and n.id in _BAD_ID | _BAD_REFLECT:
                out.append(f"{rp}: forbidden id '{n.id}'")
            elif isinstance(n, ast.arg) and n.arg in _BAD_ID:
                out.append(f"{rp}: forbidden arg '{n.arg}'")
            elif isinstance(n, ast.Subscript) and (sv := _cstr(n.slice)) in _BAD:
                out.append(f"{rp}: forbidden key '{sv}'")
            elif isinstance(n, ast.MatchClass):
                out.extend(f"{rp}: match attr '.{a}'" for a in n.kwd_attrs if a in _BAD)
            elif isinstance(n, ast.MatchMapping):
                svs = [sv for k in n.keys if (sv := _cstr(k)) in _BAD]
                out.extend(f"{rp}: match key '{sv}'" for sv in svs)
            elif (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id in _BAD_FN
                and len(n.args) >= 2
                and (sv := _cstr(n.args[1])) in _BAD
            ):
                out.append(f"{rp}: forbidden {n.func.id} '{sv}'")
    return sorted(set(out))


def test_scheduling_core_is_pure_and_ortools_scoped(tmp_path: Path) -> None:
    assert (CORE_DIR / "types.py").exists() and (CORE_DIR / "patch.py").exists()
    assert check_scheduling_core_purity(CORE_DIR) == []
    ca = tmp_path / "cpsat_adapter.py"
    ca.write_text("from ortools.sat.python import cp_model\n", encoding="utf-8")
    assert check_scheduling_core_purity(tmp_path) == []
    ca.write_text("from app.domains.planning import s\n", encoding="utf-8")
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
    ("l.py", "match x:\n  case C(organization_meta=m): pass\n", "organization_meta"),
    ("m.py", "match x:\n  case {'department_id': d}: pass\n", "'department_id'"),
    ("n.py", "import sqlite3\n", "sqlite3"),
    ("o.py", "from urllib.request import urlopen\n", "urllib.request"),
    ("p.py", "from importlib import import_module\n", "importlib"),
    ("q.py", "def f():\n    return __import__('os')\n", "__import__"),
]


@pytest.mark.parametrize(("rel_path", "source", "expected"), _MUTATIONS)
def test_purity_gate_catches_mutations(
    tmp_path: Path, rel_path: str, source: str, expected: str
) -> None:
    p = tmp_path / rel_path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(source, encoding="utf-8")
    assert any(expected in v for v in check_scheduling_core_purity(tmp_path))
