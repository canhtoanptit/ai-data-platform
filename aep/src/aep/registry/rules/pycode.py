"""Reading a pack's Python without running it (08 §12: rules C1, C2 and SF13).

`POST /v1/registry/validate` takes a pack as files from a caller, and `aep registry validate` runs on whatever
directory it is given: validation happens *before* anyone has decided to trust the code, so it must never
import it. Everything here works on `ast` trees of the files the loader already read into the bundle. A rule
that cannot tell what a construct means says so ("cannot be read without running the code") and fails — it
never falls back to importing. The real import happens in `aep.tools.adapters.python`, for a pack whose
granted tier is `trusted_in_process`, and in the pack's own tests (`aep.sdk.testing.assert_tool_contract`).
"""

import ast
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from aep.registry.loader import PackBundle

__all__ = [
    "FORBIDDEN_MODULES",
    "ModuleSource",
    "ToolSite",
    "Unreadable",
    "forbidden_in",
    "locate_tool",
    "model_schema",
    "parse_modules",
]

# 08 §12 SF13, and what each of these would let a tool do around `ctx.http` and the manifest's egress list:
# a network client or a socket of its own, a process, foreign code. `importlib` and `__import__` are here
# because they would otherwise be the way round every other line. A dotted entry (`http.client`) forbids that
# module and what is under it, not its parent (`from http import HTTPStatus` is fine).
FORBIDDEN_MODULES = frozenset(
    {
        "httpx", "requests", "urllib", "urllib3", "aiohttp", "websockets", "http.client", "socket", "ssl",
        "smtplib", "ftplib", "telnetlib", "subprocess", "multiprocessing", "ctypes", "importlib",
    }
)  # fmt: skip
FORBIDDEN_BUILTINS = frozenset({"eval", "exec", "__import__"})
# Calls that open a connection or a process whatever module they are reached through (`asyncio`, a loop).
FORBIDDEN_CALLS = frozenset(
    {"open_connection", "create_connection", "create_subprocess_exec", "create_subprocess_shell"}
)
_FORBIDDEN_OS = re.compile(r"^os\.(system|popen|exec[lv]p?e?|spawn[lv]p?e?|posix_spawnp?|fork|forkpty)$")
# Configuration is `ctx.config`, a credential `ctx.secret()`: the process environment is neither.
_ENVIRONMENT = frozenset({"os.environ", "os.environb", "os.getenv", "os.getenvb"})
_ENTRYPOINT = re.compile(r"^(?P<module>[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*):(?P<function>[A-Za-z_]\w*)$")
_TOOL_NAMES = frozenset({"aep.sdk.tools.tool", "aep.sdk.tool"})


class Unreadable(Exception):
    """A construct whose meaning needs the code to run; the message says which."""


@dataclass
class ModuleSource:
    rel: str  # path inside the pack, e.g. `tools/weather.py`
    tree: ast.Module
    name: str  # dotted module name, e.g. `sample_pack.tools.weather`
    imports: dict[str, str]  # local name -> dotted name it stands for


def _module_name(rel: str, package: str) -> str:
    parts = rel[:-3].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join([package, *parts])


def _qualify(node: ast.AST, imports: Mapping[str, str]) -> str | None:
    """The dotted name a reference stands for: `os.system` for `o.system` after `import os as o`, and for
    `system` after `from os import system`."""
    if isinstance(node, ast.Name):
        return imports.get(node.id, node.id)
    if isinstance(node, ast.Attribute):
        base = _qualify(node.value, imports)
        return f"{base}.{node.attr}" if base else None
    return None


def _collect_imports(tree: ast.Module, module: str, is_package: bool) -> dict[str, str]:
    imports: dict[str, str] = {}
    here = module.split(".") if is_package else module.split(".")[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    imports[alias.asname] = alias.name
                else:
                    imports[alias.name.split(".")[0]] = alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                keep = len(here) - (node.level - 1)
                base = ".".join(here[:keep]) if keep > 0 else ""
                source = ".".join(p for p in (base, node.module or "") if p)
            else:
                source = node.module or ""
            for alias in node.names:
                imports[alias.asname or alias.name] = f"{source}.{alias.name}" if source else alias.name
    return imports


def parse_modules(bundle: PackBundle, package: str | None) -> tuple[dict[str, ModuleSource], dict[str, str]]:
    """Every `.py` of the pack as a tree, and the files that do not parse (path -> why)."""
    modules: dict[str, ModuleSource] = {}
    broken: dict[str, str] = {}
    for rel, text in sorted(bundle.texts.items()):
        if not rel.endswith(".py"):
            continue
        try:
            tree = ast.parse(text, filename=rel)
        except (SyntaxError, ValueError) as exc:
            line = getattr(exc, "lineno", None)
            broken[rel] = f"line {line}: {exc.__class__.__name__}" if line else exc.__class__.__name__
            continue
        name = _module_name(rel, package or bundle.dir_name)
        modules[rel] = ModuleSource(
            rel, tree, name, _collect_imports(tree, name, rel.endswith("__init__.py"))
        )
    return modules, broken


# --------------------------------------------------------------------------------------------- SF13


def _is_ctx_http(node: ast.expr, aliases: set[str]) -> bool:
    """`ctx.http`, or a name it was assigned to."""
    if isinstance(node, ast.Name):
        return node.id in aliases
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "http"
        and isinstance(node.value, ast.Name)
        and node.value.id == "ctx"
    )


def _http_aliases(tree: ast.Module) -> set[str]:
    """Names bound to `ctx.http` (`client = ctx.http`, `async with ctx.http as client`)."""
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and _is_ctx_http(node.value, set()):
            aliases |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None:
            if _is_ctx_http(node.value, set()) and isinstance(node.target, ast.Name):
                aliases.add(node.target.id)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if _is_ctx_http(item.context_expr, set()) and isinstance(item.optional_vars, ast.Name):
                    aliases.add(item.optional_vars.id)
    return aliases


def forbidden_in(source: ModuleSource) -> Iterator[tuple[int, str]]:
    """(line, what) for each import or reference SF13 forbids in one file."""
    depth = len(source.name.split(".")) - (0 if source.rel.endswith("__init__.py") else 1)
    aliases = _http_aliases(source.tree)
    for node in ast.walk(source.tree):
        if isinstance(node, ast.Call):
            called = _tail(node.func)
            if called in FORBIDDEN_CALLS:
                yield node.lineno, f"{called}()"
            elif (
                isinstance(node.func, ast.Name)
                and node.func.id in ("getattr", "setattr", "delattr")
                and node.args
                and _is_ctx_http(node.args[0], aliases)
            ):
                name = node.args[1] if len(node.args) > 1 else None
                if not (
                    isinstance(name, ast.Constant) and isinstance(name.value, str)
                ) or name.value.startswith("_"):
                    yield (
                        node.lineno,
                        f"{node.func.id}() on ctx.http with a name that is not a public literal",
                    )
        if (
            isinstance(node, ast.Attribute)
            and node.attr.startswith("_")
            and _is_ctx_http(node.value, aliases)
        ):
            yield node.lineno, f"ctx.http.{node.attr}"
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield from _check_module(node.lineno, alias.name, ())
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if node.level > depth:
                    yield node.lineno, "a relative import that leaves the pack's own package"
                continue
            yield from _check_module(node.lineno, node.module or "", tuple(a.name for a in node.names))
            if node.module == "os":
                for alias in node.names:
                    if _FORBIDDEN_OS.match(f"os.{alias.name}"):
                        yield node.lineno, f"os.{alias.name}"
        elif isinstance(node, (ast.Name, ast.Attribute)) and isinstance(node.ctx, ast.Load):
            qualified = _qualify(node, source.imports)
            if isinstance(node, ast.Name) and node.id in FORBIDDEN_BUILTINS and node.id not in source.imports:
                yield node.lineno, f"{node.id}()"
            elif qualified and _FORBIDDEN_OS.match(qualified):
                yield node.lineno, qualified
            elif qualified in _ENVIRONMENT:
                yield node.lineno, f"{qualified} (configuration is ctx.config, a credential ctx.secret())"


def _forbidden_module(module: str) -> bool:
    parts = module.split(".")
    return any(".".join(parts[: n + 1]) in FORBIDDEN_MODULES for n in range(len(parts)))


def _check_module(line: int, module: str, names: tuple[str, ...]) -> Iterator[tuple[int, str]]:
    top = module.split(".")[0]
    if _forbidden_module(module):
        yield line, f"import of {module}"
    elif any(_forbidden_module(f"{module}.{n}") for n in names):
        # `from http import client`: the module is named by what is imported from its parent.
        yield line, f"import of {module}.{next(n for n in names if _forbidden_module(f'{module}.{n}'))}"
    elif top == "aep":
        allowed = module == "aep.sdk" or module.startswith("aep.sdk.")
        # `from aep import sdk` is the SDK; `from aep import storage` is not.
        if module == "aep" and names and all(n == "sdk" for n in names):
            allowed = True
        if not allowed:
            yield line, f"import of {module}" + (f" ({', '.join(names)})" if module == "aep" else "")


# ------------------------------------------------------------------------------------------ C1 and C2


@dataclass
class ToolSite:
    """Where an entry point points, and what its decorator says, read without importing anything."""

    module: ModuleSource
    function: ast.AsyncFunctionDef | ast.FunctionDef
    tool_id: str | None
    version: str | None


def split_entrypoint(entrypoint: str) -> tuple[str, str] | None:
    m = _ENTRYPOINT.match(entrypoint)
    return (m["module"], m["function"]) if m else None


def locate_module(modules: Mapping[str, ModuleSource], module: str) -> ModuleSource | None:
    return next((m for m in modules.values() if m.name == module), None)


def _literal(node: ast.expr | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def locate_tool(
    modules: Mapping[str, ModuleSource], module_name: str, function: str
) -> tuple[ToolSite | None, str | None]:
    """The decorated function an entry point names, or why it cannot be found."""
    source = locate_module(modules, module_name)
    if source is None:
        return None, f"the module {module_name} is not a file of the pack (or does not parse)"
    found = next(
        (
            n
            for n in source.tree.body
            if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)) and n.name == function
        ),
        None,
    )
    if found is None:
        return None, f"{source.rel} defines no function {function} at its top level"
    tool_call = next(
        (
            d
            for d in found.decorator_list
            if isinstance(d, ast.Call) and _qualify(d.func, source.imports) in _TOOL_NAMES
        ),
        None,
    )
    if tool_call is None:
        return ToolSite(source, found, None, None), f"{function} is not decorated with @tool from aep.sdk"
    keywords = {k.arg: k.value for k in tool_call.keywords if k.arg}
    return ToolSite(source, found, _literal(keywords.get("id")), _literal(keywords.get("version"))), None


def signature_problem(function: ast.AsyncFunctionDef | ast.FunctionDef) -> str | None:
    if isinstance(function, ast.FunctionDef):
        return f"{function.name} is not a coroutine function (`async def`)"
    a = function.args
    plain = not (a.vararg or a.kwarg or a.kwonlyargs or a.posonlyargs or a.defaults)
    if not plain or [x.arg for x in a.args] != ["args", "ctx"]:
        return f"{function.name} must take exactly the parameters (args, ctx)"
    return None


# ----- the models of a tool, as the JSON Schema Pydantic would write for them -----------------------

_SCALARS: Mapping[str, str] = {
    "str": "string",
    "int": "integer",
    "float": "number",
    "bool": "boolean",
    "bytes": "string",
    "datetime.datetime": "string",
    "datetime.date": "string",
    "datetime.time": "string",
    "datetime.timedelta": "string",
    "uuid.UUID": "string",
    "pydantic.SecretStr": "string",
}
_ARRAYS = frozenset(
    {
        "list", "set", "frozenset", "tuple", "typing.List", "typing.Set", "typing.FrozenSet",
        "typing.Tuple", "typing.Sequence", "collections.abc.Sequence", "typing.Iterable",
        "collections.abc.Iterable", "collections.abc.Set", "typing.AbstractSet",
    }
)  # fmt: skip
_OBJECTS = frozenset(
    {
        "dict", "typing.Dict", "typing.Mapping", "collections.abc.Mapping", "typing.MutableMapping",
        "collections.abc.MutableMapping",
    }
)  # fmt: skip
_MAX_DEPTH = 8


class ModelReader:
    """Turns a class defined in the pack into the schema Pydantic would generate for it — for the subset of
    Pydantic a tool's input and output use. Anything outside it raises `Unreadable`."""

    def __init__(self, modules: Mapping[str, ModuleSource]) -> None:
        self._modules = modules

    def class_schema(self, source: ModuleSource, name: str, depth: int = 0) -> dict[str, Any]:
        cls, owner = self._find_class(source, name, depth)
        return self._schema_of_class(cls, owner, depth)

    def _find_class(self, source: ModuleSource, name: str, depth: int) -> tuple[ast.ClassDef, ModuleSource]:
        if depth > _MAX_DEPTH:
            raise Unreadable(f"{name} is nested too deeply to follow")
        for node in source.tree.body:
            if isinstance(node, ast.ClassDef) and node.name == name:
                return node, source
        target = source.imports.get(name)
        if target and "." in target:
            module_name, _, class_name = target.rpartition(".")
            other = locate_module(self._modules, module_name)
            if other is not None:
                return self._find_class(other, class_name, depth + 1)
        raise Unreadable(f"{name} is not a class of this pack that can be read without running it")

    def _schema_of_class(self, cls: ast.ClassDef, source: ModuleSource, depth: int) -> dict[str, Any]:
        properties: dict[str, Any] = {}
        required: list[str] = []
        for base in cls.bases:
            qualified = _qualify(base, source.imports)
            if qualified in ("pydantic.BaseModel", "BaseModel"):
                continue
            if isinstance(base, ast.Name):
                parent = self._find_class(source, base.id, depth + 1)
                inherited = self._schema_of_class(parent[0], parent[1], depth + 1)
                properties.update(inherited["properties"])
                required += inherited["required"]
                continue
            raise Unreadable(f"{cls.name} has a base class that cannot be read without running the code")
        for node in cls.body:
            if not (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)):
                continue
            field = node.target.id
            annotation = _qualify(node.annotation, source.imports) or ""
            if field.startswith("_") or annotation.endswith("ClassVar"):
                continue
            if isinstance(node.annotation, ast.Subscript):
                head = _qualify(node.annotation.value, source.imports) or ""
                if head.endswith("ClassVar"):
                    continue
            is_required = self._is_required(node.value, field)
            properties[field] = self._annotation(node.annotation, source, depth)
            if is_required and field not in required:
                required.append(field)
            if not is_required and field in required:
                required.remove(field)
        return {"type": "object", "properties": properties, "required": sorted(required)}

    @staticmethod
    def _is_required(value: ast.expr | None, field: str) -> bool:
        if value is None:
            return True
        if isinstance(value, ast.Call) and _tail(value.func) == "Field":
            keywords = {k.arg for k in value.keywords if k.arg}
            if keywords & {"alias", "validation_alias", "serialization_alias"}:
                raise Unreadable(f"the field {field} has an alias, which changes its name")
            if keywords & {"default", "default_factory"}:
                return False
            if value.args:
                first = value.args[0]
                return isinstance(first, ast.Constant) and first.value is Ellipsis
            return True
        return False

    def _annotation(self, node: ast.expr, source: ModuleSource, depth: int) -> dict[str, Any]:
        if isinstance(node, ast.Constant):
            if node.value is None:
                return {"type": "null"}
            if isinstance(node.value, str):  # a quoted forward reference
                return self._annotation(ast.parse(node.value, mode="eval").body, source, depth)
            raise Unreadable("a constant used as a type")
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            left = self._annotation(node.left, source, depth)
            return {"anyOf": [left, self._annotation(node.right, source, depth)]}
        if isinstance(node, ast.Subscript):
            return self._subscript(node, source, depth)
        qualified = _qualify(node, source.imports)
        if qualified is None:
            raise Unreadable("an annotation that is not a name")
        if qualified in _SCALARS:
            return {"type": _SCALARS[qualified]}
        if qualified in ("typing.Any", "Any"):
            return {}
        if isinstance(node, ast.Name):
            return self.class_schema(source, node.id, depth + 1)
        module_name, _, class_name = qualified.rpartition(".")
        other = locate_module(self._modules, module_name)
        if other is None:
            raise Unreadable(f"{qualified} is not a type that can be read without running the code")
        return self.class_schema(other, class_name, depth + 1)

    def _subscript(self, node: ast.Subscript, source: ModuleSource, depth: int) -> dict[str, Any]:
        head = _qualify(node.value, source.imports) or ""
        inner = node.slice
        parts = list(inner.elts) if isinstance(inner, ast.Tuple) else [inner]
        short = head.rsplit(".", 1)[-1]
        if short == "Literal":
            values: list[Any] = []
            for part in parts:
                if not isinstance(part, ast.Constant):
                    raise Unreadable("a Literal of something other than constants")
                values.append(part.value)
            return {"enum": values}
        if short == "Optional":
            return {"anyOf": [self._annotation(parts[0], source, depth), {"type": "null"}]}
        if short == "Union":
            return {"anyOf": [self._annotation(p, source, depth) for p in parts]}
        if short == "Annotated":
            return self._annotation(parts[0], source, depth)
        if head in _ARRAYS or short in {"list", "set", "frozenset", "Sequence"}:
            if len(parts) == 2 and isinstance(parts[1], ast.Constant) and parts[1].value is Ellipsis:
                parts = parts[:1]
            if len(parts) != 1:
                raise Unreadable("a tuple of fixed, different types")
            return {"type": "array", "items": self._annotation(parts[0], source, depth)}
        if head in _OBJECTS or short in {"dict", "Mapping"}:
            return {"type": "object"}
        raise Unreadable(f"{head or 'this generic'} cannot be read without running the code")


def _tail(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def model_schema(modules: Mapping[str, ModuleSource], site: ToolSite, which: str) -> dict[str, Any]:
    """The schema of the model on the tool's `args` parameter (`which="input"`) or its return annotation."""
    function = site.function
    if which == "input":
        arg = next((a for a in function.args.args if a.arg == "args"), None)
        annotation = arg.annotation if arg else None
    else:
        annotation = function.returns
    if annotation is None:
        raise Unreadable(f"{function.name} has no annotation for its {which}")
    if not isinstance(annotation, ast.Name):
        raise Unreadable(f"the {which} of {function.name} is not annotated with the name of a model")
    return ModelReader(modules).class_schema(site.module, annotation.id)
