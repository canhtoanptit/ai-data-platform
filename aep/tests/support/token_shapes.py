"""The shapes of the realm's real access tokens: claim names and JSON types, recursively — never a value.

`tests/fixtures/token_shapes.json` holds the shapes of three real tokens of the development realm: `alice`'s,
`heidi`'s with one organization named (`globex`), and the service client `kb-sync-acme`'s. A unit test holds
`TokenFactory` to them, so a test token cannot drift from what Keycloak issues without a test failing; the e2e
test holds the live tokens to the same file, so the file cannot drift from the realm either.

Regenerate it after a change to the realm, with the stack up (`make aep-up`):

    cd aep && uv run python -m tests.support.token_shapes

and commit the file with the change that made it differ.
"""

import json
import sys
from pathlib import Path
from typing import Any

SHAPES_FILE = Path(__file__).resolve().parents[1] / "fixtures" / "token_shapes.json"
ISSUER = "http://localhost:8180/realms/aep"

Shape = str | list["Shape"] | dict[str, "Shape"]


def shape_of(value: Any) -> Shape:
    """The JSON type of `value`; an object's members and an array's distinct element shapes, recursively."""
    if isinstance(value, dict):
        return {key: shape_of(member) for key, member in sorted(value.items())}
    if isinstance(value, list):
        distinct = {json.dumps(shape_of(item), sort_keys=True) for item in value}
        return [json.loads(item) for item in sorted(distinct)]
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if value is None:
        return "null"
    raise TypeError(f"not a JSON value: {type(value).__name__}")


def load_shapes() -> dict[str, Shape]:
    shapes: dict[str, Shape] = json.loads(SHAPES_FILE.read_text(encoding="utf-8"))
    return shapes


def live_shapes(issuer: str = ISSUER) -> dict[str, Shape]:
    """The shapes of real tokens, fetched from the running realm the way the e2e tests fetch them."""
    from aep.devtools.dev_token import (
        client_secret_from_env,
        decode_claims,
        fetch_client_token,
        fetch_user_token,
    )

    secret = client_secret_from_env("kb-sync-acme")
    return {
        "alice": shape_of(decode_claims(fetch_user_token("alice", issuer=issuer))),
        "heidi": shape_of(decode_claims(fetch_user_token("heidi", org="globex", issuer=issuer))),
        "service": shape_of(decode_claims(fetch_client_token("kb-sync-acme", secret, issuer=issuer))),
    }


def main() -> int:
    text = json.dumps(live_shapes(), indent=2, sort_keys=True) + "\n"
    SHAPES_FILE.parent.mkdir(exist_ok=True)
    SHAPES_FILE.write_text(text, encoding="utf-8")
    print(f"wrote {SHAPES_FILE}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
