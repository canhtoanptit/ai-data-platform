"""The error catalogue (02 §4.2) and the one exception the platform raises on purpose.

The HTTP status, category and retry flag of a code have exactly one home: `ERROR_CATALOGUE`.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from pydantic import Field

from aep.common.types import ContractModel, JsonValue


class ErrorCategory(StrEnum):
    VALIDATION = "validation"
    AUTHENTICATION = "authentication"
    AUTHORIZATION = "authorization"
    POLICY = "policy"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    RATE_LIMITED = "rate_limited"
    BUDGET = "budget"
    TIMEOUT = "timeout"
    UPSTREAM = "upstream"
    SCHEMA = "schema"
    BUSINESS_RULE = "business_rule"
    UNAVAILABLE = "unavailable"
    CANCELLED = "cancelled"
    INTERNAL = "internal"


@dataclass(frozen=True, slots=True)
class ErrorSpec:
    code: str
    http_status: int
    category: ErrorCategory
    retryable: bool
    title: str  # RFC 9457 `title`: the same for every occurrence of the code
    message: str  # default `detail`: safe for the end user, no secrets, no stack traces


class ErrorInfo(ContractModel):
    """The single error shape stored in `error` columns and returned inside results (02 §3.8)."""

    code: str  # catalogue in 02 §4.2
    message: str  # safe for the end user
    category: ErrorCategory
    retryable: bool = False
    details: dict[str, JsonValue] = Field(default_factory=dict)  # structured, redacted


def _spec(code: str, status: int, category: str, retryable: bool, title: str, message: str) -> ErrorSpec:
    return ErrorSpec(code, status, ErrorCategory(category), retryable, title, message)


# `plan.*` stands for every code of 02 §9.3, one entry each. Those codes are never an HTTP error; they
# carry 422 only so that a stray raise still maps to a well-formed answer.
_SPECS: tuple[ErrorSpec, ...] = (
    _spec("request.invalid", 422, "validation", False, "Request not valid", "The request failed validation."),
    _spec(
        "request.too_large", 413, "validation", False, "Request too large", "The request body is too large."
    ),
    _spec(
        "request.method_not_allowed",
        405,
        "validation",
        False,
        "Method not allowed",
        "The path exists and does not take this method.",
    ),
    _spec(
        "auth.missing_token",
        401,
        "authentication",
        False,
        "Authentication required",
        "No access token was provided.",
    ),
    _spec(
        "auth.invalid_token",
        401,
        "authentication",
        False,
        "Access token not valid",
        "The access token is not valid.",
    ),
    _spec(
        "auth.tenant_unresolved",
        403,
        "authentication",
        False,
        "Tenant not resolved",
        "The access token does not identify exactly one tenant.",
    ),
    _spec(
        "auth.tenant_suspended",
        403,
        "authorization",
        False,
        "Tenant not active",
        "This tenant is not active.",
    ),
    _spec(
        "auth.subject_locked",
        403,
        "authorization",
        False,
        "Account cannot be used",
        "This account cannot be used.",
    ),
    _spec(
        "auth.step_up_required",
        401,
        "authentication",
        False,
        "Recent sign-in required",
        "This operation needs a more recent sign-in.",
    ),
    _spec(
        "auth.unavailable",
        503,
        "unavailable",
        True,
        "Identity cannot be verified",
        "The platform cannot verify identity right now.",
    ),
    _spec(
        "policy.denied",
        403,
        "policy",
        False,
        "Action not permitted",
        "You do not have permission to use this capability.",
    ),
    _spec(
        "policy.unavailable",
        503,
        "unavailable",
        True,
        "Policy decision unavailable",
        "The action could not be authorised right now. Nothing was done.",
    ),
    _spec("resource.not_found", 404, "not_found", False, "Resource not found", "The resource was not found."),
    _spec(
        "conflict.idempotency_mismatch",
        409,
        "conflict",
        False,
        "Idempotency key reused",
        "This idempotency key was already used with a different request.",
    ),
    _spec(
        "conflict.state",
        409,
        "conflict",
        False,
        "Resource in the wrong state",
        "The resource is not in a state that allows this operation.",
    ),
    _spec(
        "rate_limit.exceeded",
        429,
        "rate_limited",
        True,
        "Rate limit exceeded",
        "Too many requests. Try again later.",
    ),
    _spec(
        "budget.exhausted",
        429,
        "budget",
        False,
        "Budget exhausted",
        "The cost or execution budget for this request is used up.",
    ),
    _spec(
        "capability.not_found",
        404,
        "not_found",
        False,
        "Capability not found",
        "No such capability is available.",
    ),
    _spec(
        "capability.unavailable",
        409,
        "conflict",
        False,
        "Capability unavailable",
        "This capability is not enabled.",
    ),
    _spec(
        "capability.revoked",
        409,
        "conflict",
        False,
        "Capability revoked",
        "This capability was withdrawn while the request was running.",
    ),
    _spec(
        "tool.not_registered",
        500,
        "internal",
        False,
        "Tool not registered",
        "The capability points at a tool that is not registered.",
    ),
    _spec(
        "tool.input_invalid",
        422,
        "validation",
        False,
        "Tool input not valid",
        "The arguments do not match the tool's input schema.",
    ),
    _spec(
        "tool.output_invalid",
        502,
        "schema",
        False,
        "Tool output not valid",
        "The tool returned data that does not match its output schema.",
    ),
    _spec(
        "tool.entity_not_found",
        404,
        "business_rule",
        False,
        "Entity not found",
        "The referenced business entity was not found.",
    ),
    _spec(
        "tool.business_rule",
        409,
        "business_rule",
        False,
        "Rejected by the system of record",
        "The system of record rejected the operation.",
    ),
    _spec("tool.timeout", 504, "timeout", True, "Tool timed out", "The tool did not answer in time."),
    _spec(
        "tool.upstream_unavailable",
        503,
        "unavailable",
        True,
        "Upstream unavailable",
        "The system behind the tool is unavailable.",
    ),
    _spec(
        "tool.upstream_error",
        502,
        "upstream",
        False,
        "Upstream error",
        "The system behind the tool returned an error.",
    ),
    _spec(
        "tool.rate_limited",
        429,
        "rate_limited",
        True,
        "Tool rate limited",
        "The tool's rate limit was reached.",
    ),
    _spec(
        "tool.egress_denied",
        403,
        "policy",
        False,
        "Outbound call denied",
        "The tool tried to reach a host outside its allow-list.",
    ),
    _spec(
        "tool.outcome_unknown",
        502,
        "upstream",
        False,
        "Outcome unknown",
        "The action may or may not have happened; it is being settled.",
    ),
    _spec(
        "approval.required", 202, "policy", False, "Approval required", "This action is waiting for approval."
    ),
    _spec(
        "approval.mismatch",
        409,
        "conflict",
        False,
        "Approval does not match",
        "The approved action differs from the action about to run.",
    ),
    _spec("approval.expired", 409, "conflict", False, "Approval expired", "The approval window closed."),
    _spec(
        "approval.rejected", 409, "policy", False, "Approval rejected", "An approver rejected this action."
    ),
    _spec(
        "approval.self_approval",
        403,
        "policy",
        False,
        "Self-approval not allowed",
        "You cannot approve your own action.",
    ),
    _spec(
        "approval.not_authorized",
        403,
        "authorization",
        False,
        "Not an eligible approver",
        "You are not an eligible approver for this action.",
    ),
    _spec(
        "approval.incomplete",
        422,
        "validation",
        False,
        "Approval incomplete",
        "A rejection needs a reason and an approval needs every acknowledgement ticked.",
    ),
    _spec(
        "confirmation.declined",
        409,
        "cancelled",
        False,
        "Action cancelled",
        "The action was cancelled when you were asked to confirm it.",
    ),
    _spec(
        "confirmation.expired",
        409,
        "cancelled",
        False,
        "Confirmation expired",
        "The confirmation was not given in time. Nothing was changed.",
    ),
    _spec(
        "workflow.deadline_exceeded",
        504,
        "timeout",
        False,
        "Deadline exceeded",
        "The run passed its deadline.",
    ),
    _spec("workflow.cancelled", 409, "cancelled", False, "Workflow cancelled", "The workflow was cancelled."),
    _spec(
        "workflow.durable_engine_unavailable",
        503,
        "unavailable",
        True,
        "Durable engine unavailable",
        "This request needs durable execution, which is not available.",
    ),
    _spec("model.unavailable", 502, "upstream", True, "Model unavailable", "The model service failed."),
    _spec(
        "model.rate_limited",
        429,
        "rate_limited",
        True,
        "Model rate limited",
        "The model service is throttling calls.",
    ),
    _spec(
        "model.policy_violation",
        403,
        "policy",
        False,
        "No permitted model",
        "No permitted model profile exists for this data.",
    ),
    _spec(
        "model.output_invalid",
        502,
        "schema",
        False,
        "Model output not valid",
        "The model's structured output failed validation.",
    ),
    _spec(
        "knowledge.unavailable",
        503,
        "unavailable",
        True,
        "Knowledge unavailable",
        "The knowledge provider could not be reached.",
    ),
    _spec("guard.blocked", 422, "policy", False, "Content blocked", "The content was refused by a guard."),
    _spec(
        "plan.schema_invalid", 422, "validation", False, "Plan not valid", "The plan could not be validated."
    ),
    _spec(
        "plan.unknown_capability",
        422,
        "validation",
        False,
        "Plan names an unknown capability",
        "The plan names a capability that does not exist or was not offered.",
    ),
    _spec(
        "plan.capability_not_available",
        422,
        "validation",
        False,
        "Plan uses an unavailable capability",
        "The plan uses a capability that is not available.",
    ),
    _spec(
        "plan.unauthorized_task",
        422,
        "validation",
        False,
        "Plan task not permitted",
        "The plan has a task you may not run.",
    ),
    _spec(
        "plan.unknown_task_ref",
        422,
        "validation",
        False,
        "Plan refers to an unknown task",
        "The plan refers to a task that is not in it.",
    ),
    _spec(
        "plan.cycle",
        422,
        "validation",
        False,
        "Plan has a cycle",
        "The plan's tasks depend on each other in a cycle.",
    ),
    _spec(
        "plan.input_invalid",
        422,
        "validation",
        False,
        "Plan input not valid",
        "A task's input does not match the capability's input schema.",
    ),
    _spec(
        "plan.binding_invalid",
        422,
        "validation",
        False,
        "Plan binding not valid",
        "A binding does not resolve against the producing task's output.",
    ),
    _spec(
        "plan.budget_exceeded",
        422,
        "validation",
        False,
        "Plan exceeds the budget",
        "The plan is larger than the execution budget allows.",
    ),
    _spec(
        "plan.side_effect_without_idempotency",
        422,
        "validation",
        False,
        "Plan write is not safe to repeat",
        "A writing task is neither idempotent, reconcilable nor compensated.",
    ),
    _spec(
        "plan.forbidden_content",
        422,
        "validation",
        False,
        "Plan has forbidden content",
        "The plan contains something a plan of this kind may not contain.",
    ),
    _spec(
        "plan.data_policy_violation",
        422,
        "validation",
        False,
        "Plan breaks a data rule",
        "The plan moves data into a capability cleared for a lower classification.",
    ),
    _spec(
        "plan.ungrounded_argument",
        422,
        "validation",
        False,
        "Plan argument not grounded",
        "A task argument did not come from the request.",
    ),
    _spec(
        "plan.not_possible",
        422,
        "validation",
        False,
        "Plan not possible",
        "The available capabilities cannot meet this goal.",
    ),
    _spec(
        "internal.error",
        500,
        "internal",
        False,
        "Internal error",
        "Something went wrong. Quote the request id if you contact support.",
    ),
)

ERROR_CATALOGUE: dict[str, ErrorSpec] = {spec.code: spec for spec in _SPECS}


class PlatformError(Exception):
    """Raise this, with a code from the catalogue, for every failure the caller should see."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        details: Mapping[str, JsonValue] | None = None,
        cause: BaseException | None = None,
    ) -> None:
        # KeyError for an unknown code is deliberate: it is a programming error, found by the first test.
        self.spec = ERROR_CATALOGUE[code]
        self.code = code
        self.message = message if message is not None else self.spec.message
        self.details: dict[str, JsonValue] = dict(details) if details else {}
        super().__init__(f"{code}: {self.message}")
        if cause is not None:
            self.__cause__ = cause

    def to_error_info(self) -> ErrorInfo:
        return ErrorInfo(
            code=self.code,
            message=self.message,
            category=self.spec.category,
            retryable=self.spec.retryable,
            details=self.details,
        )
