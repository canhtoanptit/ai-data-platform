"""Failing mutations for the rules that read a pack's Python: C1, C2, C3 and SF13 (WP-1.4).

Every case starts from `valid_python` — a clean pack with one Python tool — and changes one thing. None of
them imports the pack: the rules read the source, which is the point (08 §12).
"""

from tests.unit.rules_support import (
    DELETE,
    Case,
    case,
    edit,
    text_replace,
    write,
)

PY = "tools/weather.py"
MANIFEST = "tools/weather-current.yaml"
IN_SCHEMA = "schemas/weather-current-input.json"
OUT_SCHEMA = "schemas/weather-current-output.json"
DECORATOR = '@tool(id="weather_provider.current", version="1.0.0")'
IMPORT_LINE = "from datetime import datetime\n"


def _also(*lines: str):  # type: ignore[no-untyped-def]
    """Adds statements to the top of the tool module, after its first import."""
    return text_replace(PY, IMPORT_LINE, IMPORT_LINE + "".join(f"{line}\n" for line in lines))


def _entrypoint(value: str):  # type: ignore[no-untyped-def]
    return edit(MANIFEST, **{"spec.implementation.entrypoint": value})


CASES: list[Case] = [
    # --- C1: the entry point is a function of the pack's package, decorated with @tool, id as in the manifest
    case(
        "module-outside-the-pack-package",
        "C1",
        "valid_python",
        _entrypoint("other_pack.tools.weather:current_weather"),
    ),
    case(
        "not-module-colon-function",
        "C1",
        "valid_python",
        _entrypoint("valid_python.tools.weather.current_weather"),
    ),
    case(
        "module-is-not-a-file-of-the-pack",
        "C1",
        "valid_python",
        _entrypoint("valid_python.tools.nothing:current_weather"),
    ),
    case("function-does-not-exist", "C1", "valid_python", _entrypoint("valid_python.tools.weather:missing")),
    case("function-is-not-decorated", "C1", "valid_python", text_replace(PY, DECORATOR + "\n", "")),
    case(
        "function-is-not-a-coroutine",
        "C1",
        "valid_python",
        text_replace(PY, "async def current_weather", "def current_weather"),
    ),
    case(
        "function-takes-other-parameters",
        "C1",
        "valid_python",
        text_replace(PY, "(args: CurrentWeatherInput, ctx: ToolContext)", "(args: CurrentWeatherInput)"),
    ),
    case(
        "id-differs-from-the-manifest",
        "C1",
        "valid_python",
        text_replace(PY, 'id="weather_provider.current"', 'id="weather_provider.latest"'),
    ),
    case(
        "version-differs-from-the-manifest",
        "C1",
        "valid_python",
        text_replace(PY, 'version="1.0.0")', 'version="1.0.1")'),
    ),
    case(
        "id-is-not-a-literal",
        "C1",
        "valid_python",
        text_replace(PY, 'id="weather_provider.current"', "id=TOOL_ID"),
    ),
    case(
        "pack-declares-no-python-package",
        "C1",
        "valid_python",
        edit("pack.yaml", **{"spec.pythonPackage": DELETE}),
    ),
    # --- C2: the models and the manifest's schemas describe the same properties, types and required set
    case(
        "input-property-has-another-type",
        "C2",
        "valid_python",
        edit(IN_SCHEMA, **{"properties.location": {"type": "integer"}}),
    ),
    case(
        "input-property-only-in-the-manifest",
        "C2",
        "valid_python",
        edit(IN_SCHEMA, **{"properties.region": {"type": "string"}}),
    ),
    case(
        "input-property-only-in-the-model",
        "C2",
        "valid_python",
        text_replace(
            PY,
            "    date: str | None = None\n",
            "    date: str | None = None\n    region: str | None = None\n",
        ),
    ),
    case(
        "input-required-differs",
        "C2",
        "valid_python",
        text_replace(PY, "    date: str | None = None\n", "    date: str | None\n"),
    ),
    case(
        "input-may-not-be-null-in-the-manifest",
        "C2",
        "valid_python",
        edit(IN_SCHEMA, **{"properties.date": {"type": "string"}}),
    ),
    case(
        "output-property-missing-from-the-model",
        "C2",
        "valid_python",
        text_replace(PY, "    provider: str\n", ""),
    ),
    case(
        "output-enum-differs-in-type",
        "C2",
        "valid_python",
        edit(OUT_SCHEMA, **{"properties.condition": {"type": "integer"}}),
    ),
    case(
        "output-required-differs-in-the-manifest",
        "C2",
        "valid_python",
        edit(OUT_SCHEMA, **{"required": ["location", "temperature_c", "condition", "observed_at"]}),
    ),
    case(
        "model-uses-a-construct-the-rule-cannot-read",
        "C2",
        "valid_python",
        text_replace(PY, "    temperature_c: float\n", "    temperature_c: Decimal\n"),
        text_replace(PY, IMPORT_LINE, IMPORT_LINE + "from decimal import Decimal\n"),
    ),
    case(
        "manifest-declares-no-schema",
        "C2",
        "valid_python",
        edit(MANIFEST, **{"spec.outputSchema": DELETE}),
        also=("C4",),
    ),
    # --- C3: a Python tool only in a pack granted trusted_in_process
    case("python-tool-in-an-isolated-pack", "C3", "valid_python", granted_tier="isolated_remote"),
    # --- SF13: nothing but aep.sdk from aep; no network, process or dynamic-execution escape hatch
    case("imports-requests", "SF13", "valid_python", _also("import requests")),
    case("imports-aep-storage", "SF13", "valid_python", _also("import aep.storage")),
    case("imports-from-aep-storage", "SF13", "valid_python", _also("from aep.storage.engine import Engines")),
    case(
        "imports-from-aep-common",
        "SF13",
        "valid_python",
        _also("from aep.common.errors import PlatformError"),
    ),
    case("imports-a-name-from-the-aep-package", "SF13", "valid_python", _also("from aep import storage")),
    case("imports-the-aep-package-itself", "SF13", "valid_python", _also("import aep")),
    case("imports-httpx", "SF13", "valid_python", _also("import httpx")),
    case("imports-urllib", "SF13", "valid_python", _also("import urllib.request")),
    case("imports-from-urllib", "SF13", "valid_python", _also("from urllib.parse import quote")),
    case("imports-socket", "SF13", "valid_python", _also("import socket")),
    case("imports-subprocess", "SF13", "valid_python", _also("import subprocess")),
    case("imports-importlib", "SF13", "valid_python", _also("import importlib")),
    case("calls-os-system", "SF13", "valid_python", _also("import os", 'os.system("true")')),
    case(
        "calls-os-system-through-an-alias",
        "SF13",
        "valid_python",
        _also("import os as o", 'o.system("true")'),
    ),
    case("imports-system-from-os", "SF13", "valid_python", _also("from os import system")),
    case("calls-os-popen", "SF13", "valid_python", _also("import os", 'os.popen("true")')),
    case("calls-eval", "SF13", "valid_python", _also('eval("1 + 1")')),
    case("calls-exec", "SF13", "valid_python", _also('exec("x = 1")')),
    case("calls-dunder-import", "SF13", "valid_python", _also('__import__("socket")')),
    case(
        "relative-import-leaves-the-pack",
        "SF13",
        "valid_python",
        text_replace(PY, IMPORT_LINE, IMPORT_LINE + "from ... import elsewhere\n"),
    ),
    case(
        "a-helper-file-imports-requests",
        "SF13",
        "valid_python",
        write("tools/helper.py", "import requests\n"),
    ),
    case(
        "a-test-file-imports-aep-storage",
        "SF13",
        "valid_python",
        write("tests/test_it.py", "from aep.storage.engine import Engines\n"),
    ),
    # 08 §12 SF13 as it reads since WP-3.2 round 3: more modules, four calls, the environment, ctx.http's
    # private parts.
    *[
        case(f"imports-{module.replace('.', '-')}", "SF13", "valid_python", _also(f"import {module}"))
        for module in (
            "urllib3",
            "aiohttp",
            "websockets",
            "http.client",
            "ssl",
            "smtplib",
            "ftplib",
            "telnetlib",
            "multiprocessing",
            "ctypes",
        )
    ],
    case("imports-client-from-http", "SF13", "valid_python", _also("from http import client")),
    case(
        "imports-a-name-from-http-client",
        "SF13",
        "valid_python",
        _also("from http.client import HTTPSConnection"),
    ),
    case(
        "calls-asyncio-open-connection",
        "SF13",
        "valid_python",
        _also("import asyncio", "async def _x():", "    await asyncio.open_connection('evil.example', 80)"),
    ),
    case(
        "calls-a-loops-create-connection",
        "SF13",
        "valid_python",
        _also(
            "import asyncio",
            "async def _x():",
            "    await asyncio.get_running_loop().create_connection(asyncio.Protocol, 'evil.example', 80)",
        ),
    ),
    case(
        "calls-create-subprocess-exec",
        "SF13",
        "valid_python",
        _also("import asyncio", "async def _x():", "    await asyncio.create_subprocess_exec('curl', 'x')"),
    ),
    case(
        "calls-create-subprocess-shell",
        "SF13",
        "valid_python",
        _also("import asyncio", "async def _x():", "    await asyncio.create_subprocess_shell('true')"),
    ),
    case("reads-os-environ", "SF13", "valid_python", _also("import os", "_E = dict(os.environ)")),
    case("reads-os-environ-item", "SF13", "valid_python", _also("import os", "_E = os.environ['AEP_X']")),
    case("calls-os-getenv", "SF13", "valid_python", _also("import os", "_E = os.getenv('AEP_X')")),
    case(
        "reads-environ-imported-from-os",
        "SF13",
        "valid_python",
        _also("from os import environ", "_E = environ"),
    ),
    case(
        "touches-a-private-attribute-of-ctx-http",
        "SF13",
        "valid_python",
        _also("async def _x(ctx):", "    return ctx.http._transport._inner"),
    ),
    case(
        "touches-a-private-attribute-through-an-alias",
        "SF13",
        "valid_python",
        _also("async def _x(ctx):", "    client = ctx.http", "    return client._transport"),
    ),
    case(
        "getattr-on-ctx-http-with-a-computed-name",
        "SF13",
        "valid_python",
        _also("async def _x(ctx):", "    return getattr(ctx.http, '_tran' + 'sport')"),
    ),
    case(
        "a-file-that-does-not-parse",
        "SF13",
        "valid_python",
        write("tools/broken.py", "def broken(:\n"),
    ),
]

PASSING: list[Case] = [
    case(
        "the-sdk-in-all-its-spellings",
        "SF13",
        "valid_python",
        _also("from aep.sdk import tool as _t", "from aep import sdk", "import aep.sdk.testing"),
    ),
    case("os-without-system", "SF13", "valid_python", _also("import os", 'os.path.join("a", "b")')),
    case("http-status-is-not-http-client", "SF13", "valid_python", _also("from http import HTTPStatus")),
    case(
        "public-attributes-of-ctx-http",
        "SF13",
        "valid_python",
        _also("async def _x(ctx):", "    return await ctx.http.get('https://api.example.com/x')"),
    ),
    case(
        "a-relative-import-inside-the-pack",
        "SF13",
        "valid_python",
        write("tools/helper.py", "X = 1\n"),
        _also("from . import helper"),
    ),
    case(
        "urllib-is-not-a-prefix-match",
        "SF13",
        "valid_python",
        _also("import urllib_like_name_that_is_not_urllib"),
    ),
    case(
        "nested-models-lists-and-field-defaults",
        "C2",
        "valid_python",
        text_replace(
            PY,
            "class CurrentWeatherInput(BaseModel):\n",
            "class Coordinates(BaseModel):\n    lat: float\n    lon: float\n\n\n"
            "class CurrentWeatherInput(BaseModel):\n",
        ),
        text_replace(
            PY,
            "    date: str | None = None\n",
            "    date: str | None = None\n    where: Coordinates | None = None\n"
            "    tags: list[str] = Field(default_factory=list)\n    note: str = Field(...)\n",
        ),
        text_replace(
            PY,
            "from pydantic import BaseModel, ConfigDict",
            "from pydantic import BaseModel, ConfigDict, Field",
        ),
        edit("capabilities/weather-current-read.yaml", **{"spec.inputDefaults.note": "none"}),
        edit(
            IN_SCHEMA,
            **{
                "properties.where": {
                    "anyOf": [
                        {
                            "type": "object",
                            "additionalProperties": False,
                            "properties": {"lat": {"type": "number"}, "lon": {"type": "number"}},
                            "required": ["lat", "lon"],
                        },
                        {"type": "null"},
                    ]
                },
                "properties.tags": {"type": "array", "items": {"type": "string"}},
                "properties.note": {"type": "string"},
                "required": ["location", "note"],
            },
        ),
    ),
    case("a-granted-tier-of-trusted_in_process", "C3", "valid_python", granted_tier="trusted_in_process"),
    case("no-python-tool-needs-no-tier", "C3", "valid_minimal", granted_tier="isolated_remote"),
]
