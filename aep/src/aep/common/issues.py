"""What a validation reports: one `Issue` per failure, collected, never raised.

Here, below `registry` and `policies`, because both report them: the pack validator (`aep.registry.rules`)
and the pack-policy check of the bundle build (`aep.policies.bundle`, rule SF9), and `policies` does not
import `registry` (05 §1). `aep.registry.issues` re-exports these names.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict

Severity = Literal["error", "warning"]


class Issue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rule: str
    severity: Severity
    file: str
    path: str
    message: str


def error(rule: str, file: str, path: str, message: str) -> Issue:
    return Issue(rule=rule, severity="error", file=file, path=path, message=message)


def warning(rule: str, file: str, path: str, message: str) -> Issue:
    return Issue(rule=rule, severity="warning", file=file, path=path, message=message)
