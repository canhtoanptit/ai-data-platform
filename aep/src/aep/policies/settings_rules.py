"""Who may change which tenant setting, and which changes wait for a second person (02 §21.3).

Every leaf key of `TenantSettings` belongs to one class, and `SETTING_CLASS` lists every one of them
exactly: two keys under the same prefix can differ (`approvals.default_expiry_seconds` is ordinary,
`approvals.r2_requires_approval` is security), so a prefix rule would be wrong somewhere. A key the map
does not list is `security` — when in doubt a change waits for a second person.

| Class | Who | When |
|---|---|---|
| `operator` | an operator (`platform.tenants.manage`) | at once |
| `ordinary` | the tenant's `platform.tenant.admin` | at once |
| `security` | the tenant's `platform.tenant.admin` | when a second person confirms — except a tightening |

`is_tightening(key, old, new)` is one closed table: a security change that closes something is immediate,
and anything the table does not name is not a tightening. `classify_patch(old, new)` takes the most
demanding class of the keys a patch changes, and refuses a patch that mixes the operator's keys with the
tenant's own (`422 request.invalid`): they are changed by different people, and no one caller holds both
rights over one tenant.
"""

import json
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any, Final, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, JsonValue, ValidationError

from aep.common.errors import PlatformError
from aep.common.hashing import sha256_hex
from aep.common.settings import effective_content_capture
from aep.common.types import TenantSettings

SettingClass = Literal["operator", "ordinary", "security"]
PatchClass = Literal["operator", "ordinary", "security_tightening", "security"]

_OPERATOR: Final = "operator"
_ORDINARY: Final = "ordinary"
_SECURITY: Final = "security"

_PER_REQUEST = (
    "max_tasks",
    "max_parallel_tasks",
    "max_agent_hops",
    "max_runtime_seconds",
    "max_model_calls",
    "max_tool_calls",
    "max_tokens",
    "max_cost_usd",
)

# 02 §21.3, leaf by leaf. `retention.captured_content_days` is `security` here and a tightening when lowered,
# which is how "ordinary only when lowered, security when raised" is written in one table.
SETTING_CLASS: Final[dict[str, SettingClass]] = {
    "default_locale": _ORDINARY,
    "default_timezone": _ORDINARY,
    **{f"budget.per_request.{name}": _OPERATOR for name in _PER_REQUEST},
    "budget.daily_cost_usd": _OPERATOR,
    "budget.monthly_cost_usd": _OPERATOR,
    "budget.max_concurrent_workflows": _OPERATOR,
    "rate_limits.requests_per_minute_per_user": _OPERATOR,
    "rate_limits.requests_per_minute_per_tenant": _OPERATOR,
    "retention.conversation_days": _ORDINARY,
    "retention.request_days": _ORDINARY,
    "retention.task_output_days": _ORDINARY,
    "retention.captured_content_days": _SECURITY,
    "approvals.r2_requires_approval": _SECURITY,
    "approvals.r3_dual_control": _SECURITY,
    "approvals.default_expiry_seconds": _ORDINARY,
    "approvals.decision_max_auth_age_seconds": _SECURITY,
    "approvals.authz_window_seconds": _SECURITY,
    "approvals.reminder_after_fraction": _ORDINARY,
    "notifications.webhook_url": _SECURITY,
    "notifications.secret_ref": _SECURITY,
    "notifications.link_base": _SECURITY,
    "notifications.include_summary": _SECURITY,
    "planning.enabled": _ORDINARY,
    "content_capture": _SECURITY,
    "model_policy.max_classification_external": _SECURITY,
    "guards.link_allowlist": _SECURITY,
    "guards.injection_block_score": _SECURITY,
    "guards.detection.user_input": _SECURITY,
    "guards.detection.content": _SECURITY,
    "guards.values.email": _SECURITY,
    "guards.values.phone": _SECURITY,
    "guards.values.identifier": _SECURITY,
    "guards.strict_sources": _SECURITY,
    "guards.trusted_sources": _SECURITY,
    "guards.review_enabled": _SECURITY,
    "routing.fallback_intent": _ORDINARY,
    "routing.similarity_fast_accept": _ORDINARY,
    "routing.compound_requests": _ORDINARY,
    "understanding.review_enabled": _SECURITY,
    "understanding.review_sample_rate": _ORDINARY,
    "quality.review_enabled": _SECURITY,
    "quality.review_target_per_week": _ORDINARY,
    "quality.double_review_share": _ORDINARY,
    "quality.online_evaluation": _SECURITY,
    "quality.online_judge_budget_usd_per_day": _ORDINARY,
    "access.broad_principals": _SECURITY,
}

# The orders the table moves along, least open first.
CLASSIFICATION_ORDER: Final = ("public", "internal", "confidential", "restricted")
ONLINE_EVALUATION_ORDER: Final = ("off", "code", "judges")


def setting_class(key: str) -> SettingClass:
    """The class of a leaf key; one the map does not list is `security`."""
    return SETTING_CLASS.get(key, _SECURITY)


def leaf_keys(model: type[BaseModel] = TenantSettings, prefix: str = "") -> Iterator[str]:
    """Every leaf key of a settings model, dotted: a field whose type is itself a model is walked into."""
    for name, field in model.model_fields.items():
        annotation = field.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            yield from leaf_keys(annotation, f"{prefix}{name}.")
        else:
            yield f"{prefix}{name}"


def flatten(settings: TenantSettings) -> dict[str, Any]:
    """The settings as `{dotted leaf key: value}`, every key present (defaults included)."""
    document = settings.model_dump(mode="json")
    return {key: _lookup(document, key) for key in leaf_keys()}


def _lookup(document: Mapping[str, Any], key: str) -> Any:
    value: Any = document
    for part in key.split("."):
        value = value[part]
    return value


def changed_keys(old: TenantSettings, new: TenantSettings) -> list[str]:
    """The leaf keys whose value differs, in the order of the model."""
    before, after = flatten(old), flatten(new)
    return [key for key in after if before.get(key) != after[key]]


def _turned_on(old: Any, new: Any) -> bool:
    return old is False and new is True


def _turned_off(old: Any, new: Any) -> bool:
    return old is True and new is False


def _lowered(old: Any, new: Any) -> bool:
    return isinstance(old, int | float) and isinstance(new, int | float) and new < old


def _entries_removed_only(old: Any, new: Any) -> bool:
    """An entry removed and none added: the new list is a strict subset of the old."""
    return isinstance(old, list) and isinstance(new, list) and set(new) < set(old)


def _entries_added_only(old: Any, new: Any) -> bool:
    return isinstance(old, list) and isinstance(new, list) and set(new) > set(old)


def _towards(order: tuple[str, ...]) -> Callable[[Any, Any], bool]:
    def moved(old: Any, new: Any) -> bool:
        return old in order and new in order and order.index(new) < order.index(old)

    return moved


def _content_capture_lowered(old: Any, new: Any) -> bool:
    # The one comparison of capture levels (02 §3.4): `effective_content_capture` gives the lower of two.
    if not isinstance(old, str) or not isinstance(new, str) or old == new:
        return False
    try:
        return effective_content_capture(old, new) == new
    except ValueError:
        return False


def _webhook_removed(old: Any, new: Any) -> bool:
    return old is not None and new is None


# 02 §21.3, row for row: the changes to a security key that close something, and so take effect at once.
TIGHTENINGS: Final[dict[str, Callable[[Any, Any], bool]]] = {
    "approvals.r2_requires_approval": _turned_on,
    "approvals.r3_dual_control": _turned_on,
    "approvals.decision_max_auth_age_seconds": _lowered,
    "approvals.authz_window_seconds": _lowered,
    "guards.strict_sources": _turned_on,
    "guards.trusted_sources": _entries_removed_only,
    "guards.link_allowlist": _entries_removed_only,
    "guards.review_enabled": _turned_off,
    "understanding.review_enabled": _turned_off,
    "quality.review_enabled": _turned_off,
    "content_capture": _content_capture_lowered,
    "quality.online_evaluation": _towards(ONLINE_EVALUATION_ORDER),
    "model_policy.max_classification_external": _towards(CLASSIFICATION_ORDER),
    "access.broad_principals": _entries_added_only,
    "notifications.webhook_url": _webhook_removed,
    "retention.captured_content_days": _lowered,
}


def is_tightening(key: str, old: Any, new: Any) -> bool:
    """Whether changing `key` from `old` to `new` closes something (02 §21.3). A key not in the table never
    is: moving a detector from `observe` to `enforce`, for one, refuses people's messages and waits for a
    second person like any other security change."""
    rule = TIGHTENINGS.get(key)
    return rule is not None and rule(old, new)


def classify_patch(old: TenantSettings, new: TenantSettings) -> PatchClass:
    """The class of the whole change from `old` to `new`: its most demanding key decides.

    `security` beats `security_tightening`, which beats `ordinary`. A change that touches an operator key and
    a tenant key together is refused (`422 request.invalid`, reason `mixed_owners`). A change that touches
    nothing is `ordinary`.
    """
    before, after = flatten(old), flatten(new)
    keys = [key for key in after if before.get(key) != after[key]]
    classes = {setting_class(key) for key in keys}
    if _OPERATOR in classes:
        if classes != {_OPERATOR}:
            raise PlatformError(
                "request.invalid",
                "A change of the operator's settings and of the tenant's own cannot be made together.",
                details={"reason": "mixed_owners"},
            )
        return "operator"
    security = [key for key in keys if setting_class(key) == _SECURITY]
    if not security:
        return "ordinary"
    if all(is_tightening(key, before[key], after[key]) for key in security):
        return "security_tightening"
    return "security"


# --- applying a patch ---------------------------------------------------------------------------------------


def merge_patch(target: JsonValue, patch: JsonValue) -> JsonValue:
    """RFC 7396: an object patch merges member by member, `null` removes a member (the setting takes its
    default again), and anything else replaces the target whole — a list included."""
    if not isinstance(patch, dict):
        return patch
    merged: dict[str, JsonValue] = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = merge_patch(merged.get(key), value)
    return merged


def patched(
    stored: Mapping[str, JsonValue], patch: Mapping[str, JsonValue]
) -> tuple[dict[str, JsonValue], TenantSettings, TenantSettings]:
    """The stored document with the patch merged, and the settings before and after — the whole document
    validated as `TenantSettings`. A result that does not validate is `422 request.invalid`, naming the field
    paths and never a value (a settings document can hold a secret reference)."""
    merged = merge_patch(dict(stored), dict(patch))
    assert isinstance(merged, dict)
    old = TenantSettings.model_validate(dict(stored))
    try:
        # Strictly, as JSON: a string is never a boolean or a number, nor a number a boolean (02 §5).
        new = TenantSettings.model_validate_json(json.dumps(merged, allow_nan=False), strict=True)
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in error["loc"]) for error in exc.errors()})
        raise PlatformError(
            "request.invalid",
            "The settings would not be valid: " + ", ".join(fields) + ".",
            details={"reason": "invalid", "fields": list(fields)},
        ) from None
    return merged, old, new


def changes(old: TenantSettings, new: TenantSettings) -> list[JsonValue]:
    """Each changed key with its old and new value: what a second person is shown (02 §21.3)."""
    before, after = flatten(old), flatten(new)
    return [{"key": key, "old": before.get(key), "new": after[key]} for key in changed_keys(old, new)]


# --- the notification address is write-only (02 §21.3, D6) -----------------------------------------------

_MASKED = re.compile(r"^[a-z][a-z0-9+.-]*://\S* sha256:[0-9a-f]{16}$")


def masked_webhook(url: str) -> str:
    """`scheme://host sha256:<16 hex>`: the only form of a webhook address that ever leaves the platform —
    in an answer, a held change's summary or stored change, or the audit trail. An address can carry a
    credential in its path or query."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.hostname or ''} sha256:{sha256_hex(url.encode())[:16]}"


def is_masked_webhook(value: str) -> bool:
    return _MASKED.fullmatch(value) is not None


def mask_settings(settings: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Tenant settings as an answer may carry them: the webhook address masked."""
    notifications = settings.get("notifications")
    if not isinstance(notifications, dict):
        return settings
    url = notifications.get("webhook_url")
    if not isinstance(url, str):
        return settings
    return {**settings, "notifications": {**notifications, "webhook_url": masked_webhook(url)}}
