"""AST guard ensuring backend Chinese error/i18n strings exist in EN_CATALOG."""

import ast
import re
import string
import unicodedata
from collections import deque
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.i18n import EN_CATALOG

pytestmark = pytest.mark.unit

HAN_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
UNICODE_ESCAPE_RE = re.compile(r"\\(?:u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|N\{)")
LATIN_ESCAPE_RE = re.compile(r"\\(?:[0-7]{1,3}|x[0-9a-fA-F]{2})")
SCAN_CALL_RE = re.compile(r"\b(?:raise|HTTPException|tr|bilingual)\b")
FORMATTER = string.Formatter()
APP_DIR = Path(__file__).resolve().parents[1] / "app"

_SKIP_AST_TYPES = frozenset(
    {
        ast.Name,
        ast.alias,
        ast.Import,
        ast.ImportFrom,
        ast.Global,
        ast.Nonlocal,
        ast.Pass,
        ast.Break,
        ast.Continue,
        *ast.expr_context.__subclasses__(),
        *ast.operator.__subclasses__(),
        *ast.cmpop.__subclasses__(),
        *ast.boolop.__subclasses__(),
        *ast.unaryop.__subclasses__(),
    }
)


def _placeholders(template: str) -> set[str]:
    return {
        field_name
        for _, field_name, _, _ in FORMATTER.parse(template)
        if field_name is not None
    }


def _call_name(node: ast.Call) -> str:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return ""


def _check_expr(
    expr: ast.AST,
    rel_path: str,
    context: str,
    catalog: dict[str, str],
    errors: list[str],
    seen: set[tuple[str, int, str, str]],
) -> None:
    if isinstance(expr, ast.Compare):
        return
    if isinstance(expr, ast.JoinedStr):
        parts = [
            v.value
            if isinstance(v, ast.Constant) and isinstance(v.value, str)
            else "{...}"
            for v in expr.values
        ]
        preview = "".join(parts)
        if HAN_RE.search(preview):
            key = (rel_path, expr.lineno, f"{context}-fstr", preview)
            if key not in seen:
                seen.add(key)
                errors.append(
                    f"{rel_path}:{expr.lineno} ({context}): untagged Chinese f-string {preview!r}; use tr(..., **params)"
                )
        return
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        text = expr.value
        if HAN_RE.search(text):
            key = (rel_path, expr.lineno, context, text)
            if key in seen:
                return
            seen.add(key)
            if text not in catalog:
                errors.append(
                    f"{rel_path}:{expr.lineno} ({context}): missing EN_CATALOG translation for {text!r}"
                )
            else:
                expected = _placeholders(text)
                actual = _placeholders(catalog[text])
                if expected != actual:
                    errors.append(
                        f"{rel_path}:{expr.lineno} ({context}): placeholder mismatch for {text!r}: key={sorted(expected)}, en={sorted(actual)}"
                    )
        return
    for child in ast.iter_child_nodes(expr):
        _check_expr(child, rel_path, context, catalog, errors, seen)


def _iter_python_sources(root: Path) -> Iterator[tuple[str, str, str]]:
    for file_path in sorted(root.rglob("*.py")):
        rel = file_path.relative_to(root).as_posix()
        if rel.startswith("i18n/") or rel.startswith("alembic/"):
            continue
        yield rel, str(file_path), file_path.read_text(encoding="utf-8")


def scan_i18n_catalog(root: Path, catalog: dict[str, str] | None = None) -> list[str]:
    active_catalog = EN_CATALOG if catalog is None else catalog
    errors: list[str] = []
    seen: set[tuple[str, int, str, str]] = set()
    ast_cls = ast.AST
    raise_cls = ast.Raise
    call_cls = ast.Call
    const_cls = ast.Constant
    skip_types = _SKIP_AST_TYPES
    han_search = HAN_RE.search
    esc_search = UNICODE_ESCAPE_RE.search
    call_search = SCAN_CALL_RE.search
    parse = ast.parse

    for rel, filename, source in _iter_python_sources(root):
        if not (han_search(source) or esc_search(source)):
            continue
        if not (
            call_search(source)
            or (
                not unicodedata.is_normalized("NFKC", source)
                and call_search(unicodedata.normalize("NFKC", source))
            )
        ):
            continue
        tree = parse(source, filename=filename)
        queue: deque[ast.AST] = deque([tree])
        popleft = queue.popleft
        append = queue.append
        while queue:
            node = popleft()
            if isinstance(node, call_cls):
                name = _call_name(node)
                if name == "HTTPException":
                    detail_expr = next(
                        (kw.value for kw in node.keywords if kw.arg == "detail"),
                        node.args[1] if len(node.args) >= 2 else None,
                    )
                    if detail_expr is not None:
                        _check_expr(
                            detail_expr,
                            rel,
                            "HTTPException.detail",
                            active_catalog,
                            errors,
                            seen,
                        )
                elif name in {"tr", "bilingual"}:
                    text_expr = (
                        node.args[0]
                        if node.args
                        else next(
                            (kw.value for kw in node.keywords if kw.arg == "text"),
                            None,
                        )
                    )
                    if text_expr is not None:
                        _check_expr(text_expr, rel, name, active_catalog, errors, seen)
            elif isinstance(node, raise_cls) and node.exc is not None:
                _check_expr(node.exc, rel, "raise", active_catalog, errors, seen)
            for val in node.__dict__.values():
                if type(val) is list:
                    for item in val:
                        if isinstance(item, ast_cls):
                            it = type(item)
                            if it is not const_cls and it not in skip_types:
                                append(item)
                elif isinstance(val, ast_cls):
                    vt = type(val)
                    if vt is not const_cls and vt not in skip_types:
                        append(val)
    return errors


def _eval_static_str(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _eval_static_str(node.left)
        right = _eval_static_str(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def _collect_referenced_strings(tree: ast.AST) -> set[str]:
    referenced: set[str] = set()
    add_ref = referenced.add
    ast_cls = ast.AST
    constant_cls = ast.Constant
    joined_cls = ast.JoinedStr
    formatted_cls = ast.FormattedValue
    binop_cls = ast.BinOp
    add_cls = ast.Add
    expr_cls = ast.Expr
    attr_cls = ast.Attribute
    skip_types = _SKIP_AST_TYPES
    doc_types = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
    stack: list[ast.AST] = [tree]
    pop = stack.pop
    append = stack.append

    while stack:
        node = pop()
        if isinstance(node, constant_cls):
            if type(node.value) is str:
                add_ref(node.value)
            continue
        if type(node) in skip_types:
            continue
        if isinstance(node, attr_cls):
            if type(node.value) not in skip_types:
                append(node.value)
            continue
        if isinstance(node, joined_cls):
            for part in node.values:
                if isinstance(part, formatted_cls):
                    if isinstance(part.value, constant_cls):
                        if type(part.value.value) is str:
                            add_ref(part.value.value)
                    elif type(part.value) not in skip_types:
                        append(part.value)
                    if (
                        part.format_spec is not None
                        and type(part.format_spec) not in skip_types
                    ):
                        append(part.format_spec)
            continue
        if isinstance(node, binop_cls) and type(node.op) is add_cls:
            combined = _eval_static_str(node)
            if combined is not None:
                add_ref(combined)
                continue
        skip_doc: ast.AST | None = None
        if isinstance(node, doc_types) and node.body:
            first = node.body[0]
            if (
                isinstance(first, expr_cls)
                and isinstance(first.value, constant_cls)
                and type(first.value.value) is str
            ):
                skip_doc = first
        for val in node.__dict__.values():
            if type(val) is list:
                for item in val:
                    if isinstance(item, ast_cls) and item is not skip_doc:
                        if isinstance(item, constant_cls):
                            if type(item.value) is str:
                                add_ref(item.value)
                        elif type(item) not in skip_types:
                            append(item)
            elif isinstance(val, ast_cls) and val is not skip_doc:
                if isinstance(val, constant_cls):
                    if type(val.value) is str:
                        add_ref(val.value)
                elif type(val) not in skip_types:
                    append(val)
    return referenced


def find_orphan_catalog_keys(
    root: Path, catalog: dict[str, str] | None = None
) -> list[str]:
    active_catalog = EN_CATALOG if catalog is None else catalog
    if not active_catalog:
        return []
    han_search = HAN_RE.search
    esc_search = UNICODE_ESCAPE_RE.search
    latin_esc_search = LATIN_ESCAPE_RE.search

    has_han_keys = False
    has_latin_ext_only_keys = False
    non_han_non_ascii_chars: set[str] = set()
    remaining_ascii: list[tuple[str, frozenset[str]]] = []
    for key in active_catalog:
        if han_search(key):
            has_han_keys = True
        elif key.isascii():
            remaining_ascii.append((key, frozenset(key)))
        else:
            max_ord = 0
            for ch in key:
                code = ord(ch)
                if code > max_ord:
                    max_ord = code
                if code > 127:
                    non_han_non_ascii_chars.add(ch)
            if max_ord <= 0x1FF:
                has_latin_ext_only_keys = True

    non_ascii_re = (
        re.compile(
            "[" + "".join(re.escape(c) for c in sorted(non_han_non_ascii_chars)) + "]"
        )
        if non_han_non_ascii_chars
        else None
    )
    parse = ast.parse
    referenced: set[str] = set()
    deferred_ascii: list[tuple[str, str]] = []

    for _, filename, source in _iter_python_sources(root):
        if (
            (has_han_keys and (han_search(source) or esc_search(source)))
            or (
                non_ascii_re is not None
                and (non_ascii_re.search(source) or esc_search(source))
            )
            or (has_latin_ext_only_keys and latin_esc_search(source))
        ):
            tree = parse(source, filename=filename)
            referenced.update(_collect_referenced_strings(tree))
            if remaining_ascii:
                remaining_ascii = [
                    item for item in remaining_ascii if item[0] not in referenced
                ]
        elif remaining_ascii:
            deferred_ascii.append((filename, source))

    if remaining_ascii and deferred_ascii:
        for filename, source in deferred_ascii:
            if not remaining_ascii:
                break
            should_parse = "\\" in source
            if not should_parse:
                has_quote = "'" in source or '"' in source
                for key, key_chars in remaining_ascii:
                    if key in source or (
                        has_quote and all(ch in source for ch in key_chars)
                    ):
                        should_parse = True
                        break
            if not should_parse:
                continue
            tree = parse(source, filename=filename)
            referenced.update(_collect_referenced_strings(tree))
            remaining_ascii = [
                item for item in remaining_ascii if item[0] not in referenced
            ]

    return sorted(key for key in active_catalog if key not in referenced)


def test_backend_i18n_catalog_covers_all_chinese_literals() -> None:
    assert scan_i18n_catalog(APP_DIR) == []


def test_backend_i18n_catalog_has_no_orphan_keys() -> None:
    assert find_orphan_catalog_keys(APP_DIR) == []


def test_i18n_catalog_orphan_detector_rejects_unused_keys(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "\n".join(
            [
                '"""仅文档字符串中的废话"""',
                "from fastapi import HTTPException",
                "from app.i18n import bilingual, tr",
                "",
                'CONST_MSG = "模块常量文案"',
                'LABELS = {"a": "字典文案"}',
                'ITEMS = ["列表文案", ("元组文案",)]',
                "",
                "class SampleBox:",
                '    """类文档中的废话"""',
                "    pass",
                "",
                "def handle(flag: bool, msg: str = '默认参数文案') -> str:",
                '    """函数文档中的废话"""',
                "    if flag:",
                '        raise ValueError("异常字面量")',
                '    HTTPException(400, detail="接口报错")',
                '    bilingual("双语文案")',
                '    return tr("翻译文案")',
            ]
        ),
        encoding="utf-8",
    )
    ascii_sample = tmp_path / "ascii_only.py"
    ascii_sample.write_text(
        "from app.i18n import tr\n"
        'ASCII_MSG = tr("{label} {names}", label="x", names="y")\n',
        encoding="utf-8",
    )
    punct_sample = tmp_path / "punct_only.py"
    punct_sample.write_text(
        'PUNCT_MSG = "{label}：{value}"\n',
        encoding="utf-8",
    )
    escaped_sample = tmp_path / "escaped_only.py"
    escaped_sample.write_text(
        'ESCAPED_MSG = "\\u65b0\\u589e\\u8f6c\\u4e49\\u6587\\u6848"\n',
        encoding="utf-8",
    )
    fake_catalog = {
        "模块常量文案": "Const copy",
        "字典文案": "Dict copy",
        "列表文案": "List copy",
        "元组文案": "Tuple copy",
        "默认参数文案": "Default arg copy",
        "异常字面量": "Exception literal",
        "接口报错": "API error",
        "双语文案": "Bilingual copy",
        "翻译文案": "Translated copy",
        "{label} {names}": "{label} {names}",
        "{label}：{value}": "{label}: {value}",
        "新增转义文案": "Added escaped copy",
        "仅文档字符串中的废话": "Docstring only",
        "类文档中的废话": "Class docstring only",
        "函数文档中的废话": "Function docstring only",
        "彻底废弃的文案": "Completely unused",
    }
    assert find_orphan_catalog_keys(tmp_path, catalog=fake_catalog) == [
        "仅文档字符串中的废话",
        "函数文档中的废话",
        "彻底废弃的文案",
        "类文档中的废话",
    ]

    for subdir, source, key in (
        ("hex_only", r'MSG = "\xe9"', "é"),
        ("oct_only", r'MSG = "\351"', "é"),
    ):
        case_dir = tmp_path / subdir
        case_dir.mkdir()
        (case_dir / "case.py").write_text(source + "\n", encoding="utf-8")
        assert find_orphan_catalog_keys(case_dir, {key: "Latin"}) == []


def test_orphan_key_full_constant_not_fstring_fragment(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "from app.i18n import tr\n"
        'LABEL = "前置" + "条件"\n'
        "def display() -> str:\n"
        "    return tr(LABEL)\n",
        encoding="utf-8",
    )
    assert find_orphan_catalog_keys(tmp_path, {"前置条件": "Precondition"}) == []

    ascii_dir = tmp_path / "ascii_concat"
    ascii_dir.mkdir()
    (ascii_dir / "ascii_concat.py").write_text(
        "from app.i18n import tr\n"
        'ASCII_LABEL = "{label}" + " {names}"\n'
        "def display() -> str:\n"
        "    return tr(ASCII_LABEL)\n",
        encoding="utf-8",
    )
    assert (
        find_orphan_catalog_keys(ascii_dir, {"{label} {names}": "{label} {names}"})
        == []
    )

    sample.write_text(
        "from app.i18n import tr\n"
        "def display(name: str) -> str:\n"
        "    return f\"前置{tr('内部提示')}{name}\"\n",
        encoding="utf-8",
    )
    assert find_orphan_catalog_keys(
        tmp_path, {"前置": "Prefix", "内部提示": "Inner hint"}
    ) == ["前置"]


def test_i18n_catalog_scanner_rejects_missing_fstring_and_mismatch(
    tmp_path: Path,
) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "\n".join(
            [
                "from fastapi import HTTPException",
                "from app.i18n import bilingual, tr",
                "",
                "def ok(reason: str) -> None:",
                "    if not reason:",
                '        raise RuntimeError(tr("已知错误"), "估计" in reason)',
                "",
                "def broken(x: str) -> None:",
                '    raise ValueError("新增未翻译异常")',
                '    HTTPException(400, detail="新增未翻译详情")',
                '    tr("未翻译模板 {name}", name=x)',
                '    bilingual("未翻译双语")',
                '    raise RuntimeError(f"拼接中文 {x}")',
                '    tr("占位符不匹配 {a}", a=x)',
            ]
        ),
        encoding="utf-8",
    )
    ascii_escaped = tmp_path / "ascii_escaped.py"
    ascii_escaped.write_text(
        'raise ValueError("\\u65b0\\u589e\\u672a\\u7ffb\\u8bd1")\n',
        encoding="utf-8",
    )
    nfkc_call = tmp_path / "nfkc_call.py"
    nfkc_call.write_text('ｔｒ("全角标识未翻译")\n', encoding="utf-8")
    fake_catalog = {
        "已知错误": "Known error",
        "占位符不匹配 {a}": "Placeholder mismatch {b}",
    }
    errors = scan_i18n_catalog(tmp_path, catalog=fake_catalog)
    joined = "\n".join(errors)
    assert "新增未翻译异常" in joined
    assert "新增未翻译详情" in joined
    assert "未翻译模板 {name}" in joined
    assert "未翻译双语" in joined
    assert (
        "ascii_escaped.py:1 (raise): missing EN_CATALOG translation for '新增未翻译'"
        in errors
    )
    assert (
        "nfkc_call.py:1 (tr): missing EN_CATALOG translation for '全角标识未翻译'"
        in errors
    )
    assert "untagged Chinese f-string" in joined
    assert "placeholder mismatch" in joined
    assert "已知错误" not in joined
    assert "估计" not in joined
