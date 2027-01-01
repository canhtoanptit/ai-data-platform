"""Approval route models (02 §13.5). They live in `common` because the approval service and the invoker
use them and a lower layer may not import `registry`; the manifests use these same classes."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator
from pydantic.alias_generators import to_camel
from pydantic_core import PydanticCustomError

CONDITION_OPS = ("equals", "not_equals", "in", "exists", "gt", "lt")


class _CamelModel(BaseModel):
    # Manifest keys are camelCase, Python is snake_case; a misspelt key is an error, not ignored.
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True)


class ArgumentCondition(_CamelModel):
    argument: str  # dotted path into the resolved arguments
    # A plain string checked by a validator rather than a Literal, so that a pack with an unknown operator
    # is reported as rule SF22 (the rule that owns routes) and not as a parse failure. The JSON Schema
    # still lists the operators.
    op: Annotated[str, Field(json_schema_extra={"enum": list(CONDITION_OPS)})]
    value: JsonValue = None

    @field_validator("op")
    @classmethod
    def _known_op(cls, v: str) -> str:
        if v not in CONDITION_OPS:
            raise PydanticCustomError(
                "rule_SF22", "an approval condition's op is one of {ops}", {"ops": CONDITION_OPS}
            )
        return v


class Escalation(_CamelModel):
    after_seconds: int  # 300 - 604800 (rule SF22 checks it against the approval's expiry)
    principals: list[str]


class ApprovalRoute(_CamelModel):
    when: list[ArgumentCondition] = Field(default_factory=list)  # all must hold; empty = always
    approver_principals: list[str]
    min_approvals: int = 1  # 1 - 3 (rule SF22)
    escalation: Escalation | None = None
