"""What the policy engine's REST interface serves and refuses (04 §4.5), for the tests that ask the running
engine: tests/e2e/test_stack_smoke.py (`test_the_engine_refuses_writes`, the stack's engine on the host port)
and tests/integration/test_engine_interface.py (the engine at `AEP_OPA_URL`).

The refused calls are harmless if they were ever answered: the policy and the data they would write sit under
`aep_probe`, which nothing reads, a deletion names that probe and nothing that exists, and `forget` removes
both should a broken engine have taken them.
"""

from dataclasses import dataclass
from typing import Any, Final

import httpx

PROBE: Final = "aep_probe_written_by_a_test"


@dataclass(frozen=True)
class Call:
    method: str
    path: str
    json: Any = None
    content: str | None = None
    content_type: str | None = None

    def send(self, http: httpx.Client) -> httpx.Response:
        headers = {"Content-Type": self.content_type} if self.content_type else {}
        if self.content is not None:
            return http.request(self.method, self.path, content=self.content, headers=headers)
        return http.request(self.method, self.path, json=self.json, headers=headers)

    def __str__(self) -> str:
        return f"{self.method} {self.path}"


REFUSED: Final = [
    Call("PUT", f"/v1/policies/{PROBE}", content=f"package {PROBE}\n", content_type="text/plain"),
    Call("PUT", f"/v1/data/{PROBE}", json={"written": True}),
    Call(
        "PATCH",
        f"/v1/data/{PROBE}",
        json=[{"op": "add", "path": "/patched", "value": True}],
        content_type="application/json-patch+json",
    ),
    Call("DELETE", f"/v1/policies/{PROBE}"),
    Call("GET", "/v1/policies"),
    Call("GET", "/v1/data"),
    Call("GET", "/v1/data/aep/authz/allow"),
    Call("POST", "/v1/query", json={"query": "data.aep.authz"}),
]

SERVED: Final = [
    Call("POST", "/v1/data/aep/authz/decision", json={"input": {}}),
    Call("GET", "/v1/data/aep/meta"),
    Call("GET", "/v1/data/aep/meta/revision"),
    Call("GET", "/health"),
    Call("GET", "/metrics"),
]


def answers(base_url: str) -> tuple[dict[str, int], dict[str, int]]:
    """The status of every refused and every served call, as `{call: status}`; whatever a broken engine took
    is removed again before returning."""
    with httpx.Client(base_url=base_url, timeout=5) as http:
        try:
            refused = {str(call): call.send(http).status_code for call in REFUSED}
            served = {str(call): call.send(http).status_code for call in SERVED}
        finally:
            forget(http)
    return refused, served


def forget(http: httpx.Client) -> None:
    for path in (f"/v1/policies/{PROBE}", f"/v1/data/{PROBE}"):
        try:
            http.delete(path)
        except httpx.HTTPError:
            pass
