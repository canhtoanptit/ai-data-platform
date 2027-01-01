"""Redaction (04 §9.2, WP-3.2): one case per global pattern, declared field paths, a report that names places
and kinds only, and the Luhn check that keeps ordinary digit runs out.

Every secret-shaped value here is a look-alike: AWS's documented example key, made-up strings, and the card
numbers payment providers publish for testing. None is, or could be, a real credential.
"""

import re

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from aep.common.redaction import GLOBAL_PATTERNS, KnownValues, card_number, luhn_valid, redact, values_at
from aep.common.types import JsonValue

pytestmark = pytest.mark.unit

AWS_EXAMPLE = "AKIAIOSFODNN7EXAMPLE"  # AWS's documentation example
FAKE_API_KEY = "sk-test-notarealkey0000000000"
FAKE_JWT = "eyJhbGciOiJub25lIn0.eyJzdWIiOiJub2JvZHkifQ.bm90LWEtc2lnbmF0dXJl"
TEST_CARD = "4111 1111 1111 1111"  # the well-known test Visa number


@pytest.mark.parametrize(
    ("kind", "text"),
    [
        ("private_key", "-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAK...not-a-key\n"),
        ("private_key", "here: -----BEGIN PRIVATE KEY----- then nothing"),
        ("aws_access_key", f"key id {AWS_EXAMPLE} in the config"),
        ("api_key", f"token={FAKE_API_KEY}"),
        ("api_key", "pk_live_abcdefghijklmnop1234"),
        ("bearer_token", "Authorization: Bearer abcdefghijklmnopqrstuvwxyz.0123"),
        ("basic_auth", "Authorization: Basic dXNlcjpwYXNzd29yZA=="),
        ("credential", "password=hunter2hunter2"),
        ("credential", "db_pwd: n0t-a-real-one"),
        ("credential", "the API-KEY = x1y2z3w4"),
        ("jwt", f"the cookie was {FAKE_JWT}"),
        ("email", "write to jane.doe+billing@example.com today"),
        ("card", f"card {TEST_CARD} exp 12/30"),
        ("card", "5555-5555-5555-4444"),
    ],
)
def test_each_global_pattern_is_replaced_whole(kind: str, text: str) -> None:
    result = redact({"value": text})
    assert result.value == {"value": f"[REDACTED:{kind}]"}
    assert [(r.path, r.kind) for r in result.redacted] == [("/value", kind)]


def test_card_number_as_a_json_number_is_redacted() -> None:
    result = redact({"pan": 4111111111111111, "count": 4111})
    assert result.value == {"pan": "[REDACTED:card]", "count": 4111}


def test_every_global_kind_has_a_case() -> None:
    # A pattern added without a case above would not be tested; this keeps the list and the cases together.
    assert {p.kind for p in GLOBAL_PATTERNS} == {
        "private_key",
        "aws_access_key",
        "api_key",
        "bearer_token",
        "basic_auth",
        "credential",
        "jwt",
        "email",
        "card",
    }


def test_ordinary_text_is_left_alone() -> None:
    value: JsonValue = {
        "text": "Ship order 12345 to the Hanoi office on 2026-12-01",
        "n": 7,
        "ok": True,
        "none": None,
    }
    result = redact(value)
    assert result.value == value and result.redacted == []


def test_field_paths_nested_and_arrays() -> None:
    value: JsonValue = {
        "customer": {"name": "Jane", "tax_id": "123-45-6789"},
        "items": [{"sku": "a1", "serial": "S-1"}, {"sku": "b2", "serial": "S-2"}],
        "rows": [{"secret": {"deep": [1, 2]}}],
        "other": {"serial": "kept"},
    }
    result = redact(value, field_paths=["customer.tax_id", "items[].serial", "rows.*.secret", "missing.path"])
    assert result.value == {
        "customer": {"name": "Jane", "tax_id": "[REDACTED:field]"},
        "items": [{"sku": "a1", "serial": "[REDACTED:field]"}, {"sku": "b2", "serial": "[REDACTED:field]"}],
        # A declared field is replaced whole, whatever it holds.
        "rows": [{"secret": "[REDACTED:field]"}],
        "other": {"serial": "kept"},
    }
    assert [r.path for r in result.redacted] == [
        "/customer/tax_id",
        "/items/0/serial",
        "/items/1/serial",
        "/rows/0/secret",
    ]


def test_a_key_with_a_slash_or_tilde_is_escaped_in_the_pointer() -> None:
    result = redact({"a/b": {"c~d": "x@example.com"}})
    assert result.redacted[0].path == "/a~1b/c~0d"


def test_report_lists_fields_not_values() -> None:
    secrets = ["123-45-6789", AWS_EXAMPLE, "jane@example.com", TEST_CARD]
    result = redact(
        {"tax_id": secrets[0], "notes": [secrets[1], secrets[2]], "pan": secrets[3]}, field_paths=["tax_id"]
    )
    report = result.model_dump_json()
    rendered = repr(result.redacted)
    for secret in secrets:
        assert secret not in str(result.value)
        assert secret not in rendered
    # The report itself is only paths and kinds.
    assert set(result.redacted[0].model_dump()) == {"path", "kind"}
    assert "REDACTED" in report and result.fields == ["/tax_id", "/notes/0", "/notes/1", "/pan"]


def test_luhn_reduces_false_positives() -> None:
    assert luhn_valid("4111111111111111")
    assert not luhn_valid("4111111111111112")
    # Digit runs of card length that fail Luhn: an order number, a timestamp in milliseconds, a phone number.
    for text in ["order 1234567890123 shipped", "at 1767225600001 ms", "call 0912 345 678 901"]:
        assert redact({"t": text}).value == {"t": text}, text
    # Too short to be a card, even where the digits pass Luhn.
    assert redact({"t": "4111 1111 1111"}).redacted == []
    # A contiguous group is one candidate, never a window inside it: seventeen 4s pass the Luhn check, twenty
    # of them are too long to be a card and stay.
    assert luhn_valid("4" * 17) and redact({"t": "4" * 20}).redacted == []


def test_many_digit_runs_are_treated_as_a_card_rather_than_searched() -> None:
    # 1,100 runs (a comma is not a separator): past 1,000, the string is taken for a card.
    decoys = ", ".join("1234567890123" for _ in range(1100))
    assert redact({"t": decoys}).value == {"t": "[REDACTED:card]"}


def test_a_megabyte_of_text_is_redacted_in_linear_time() -> None:
    import time

    started = time.perf_counter()
    redact({"t": "a" * 1_000_000 + " jane@example.com"})
    assert time.perf_counter() - started < 2.0


def test_a_malformed_field_path_is_refused() -> None:
    with pytest.raises(ValueError, match="field path"):
        redact({"a": 1}, field_paths=["a..b"])


def test_values_at_and_known_values_find_a_repeated_argument() -> None:
    arguments: JsonValue = {
        "customer": {"tax_id": "123-45-6789"},
        "ids": [{"n": 98765}],
        "flag": True,
        "tiny": "ab",
    }
    found = values_at(arguments, ["customer.tax_id", "ids[].n", "flag", "tiny"])
    assert found == ["123-45-6789", 98765, "ab"]
    known = KnownValues.of(found)
    assert known.values == ("123-45-6789", "98765")  # under four characters is not sought
    result = redact("No customer with tax id 123-45-6789", patterns=(*GLOBAL_PATTERNS, known))
    assert result.value == "[REDACTED:field]"
    assert not re.search(r"\d{3}-\d{2}", str(result.model_dump()))


def test_keys_are_strings_too() -> None:
    value: JsonValue = {
        "jane@example.com": {"visits": 3},
        "john@example.com": "tax id 123",
        TEST_CARD: 1,
        "[REDACTED:email]": "a key the object really has",
        "plain": {"nested@example.com": True},
    }
    result = redact(value)
    assert result.value == {
        "[REDACTED:email]#2": {"visits": 3},
        "[REDACTED:email]#3": "tax id 123",
        "[REDACTED:card]": 1,
        "[REDACTED:email]": "a key the object really has",  # kept: it is not a secret, and never overwritten
        "plain": {"[REDACTED:email]": True},
    }
    # The report names the replaced keys, in the order met; no original key reaches it.
    assert [(r.path, r.kind) for r in result.redacted] == [
        ("/[REDACTED:email]#2", "email"),
        ("/[REDACTED:email]#3", "email"),
        ("/[REDACTED:card]", "card"),
        ("/plain/[REDACTED:email]", "email"),
    ]
    rendered = result.model_dump_json()
    for original in ("jane@", "john@", "nested@", "4111"):
        assert original not in rendered


def test_a_declared_field_path_matches_on_the_original_key() -> None:
    result = redact(
        {"cards": {TEST_CARD: "holder Jane", "other": "x"}, "note": "ok"},
        field_paths=[f"cards.{TEST_CARD}"],
    )
    assert result.value == {"cards": {"[REDACTED:card]": "[REDACTED:field]", "other": "x"}, "note": "ok"}
    assert [(r.path, r.kind) for r in result.redacted] == [
        ("/cards/[REDACTED:card]", "card"),
        ("/cards/[REDACTED:card]", "field"),
    ]


def test_a_known_value_found_in_a_key_is_replaced() -> None:
    known = KnownValues.of(["123-45-6789"])
    result = redact({"by ssn 123-45-6789": 1}, patterns=(*GLOBAL_PATTERNS, known))
    assert result.value == {"[REDACTED:field]": 1}


# ------------------------------------------------------------ what is stored text's business (rounds 3, 4)
#
# Stored text is a safety net behind the declared fields: it catches the forms secrets really take, and leaves
# ordinary error messages and identifiers alone.

MUST_REDACT = [
    ("4111 1111 1111 1111", "card"),
    ("ref 123 4111 1111 1111 1111", "card"),  # a group before the card
    ("4111 1111 1111 1111 99", "card"),  # a group after it
    ("4111.1111.1111.1111", "card"),  # dots
    ("4111-1111-1111-1111", "card"),  # dashes
    ("card:4111-1111-1111-1111;", "card"),
    ("4111111111111111", "card"),  # one contiguous group of card length that passes Luhn
    ("key_AKIAIOSFODNN7EXAMPLE", "aws_access_key"),  # after an underscore
    ("xAKIAIOSFODNN7EXAMPLE", "aws_access_key"),  # after a letter
    ("https://x/?k=AKIAIOSFODNN7EXAMPLE", "aws_access_key"),
    ("my_sk-test_abcdefghij0123456789", "api_key"),  # after an underscore
    # Joined here, not written whole: a made-up value in a provider's live-key format, which a secret scanner
    # reading this file would otherwise report as one. The redactor is given the joined string.
    ("sk_" + "live_" + "abcdefghijklmnopqrstuvwx", "api_key"),
    ("Authorization: Basic dXNlcjpwYXNzd29yZA==", "basic_auth"),  # base64 of user:password
    ("password=hunter2secret", "credential"),
    ('"password": "s3cretValue9"', "credential"),
    ("api_key=abc123def456", "credential"),
    ("?token=abc123def", "credential"),
    ("-----begin private key-----", "private_key"),
]

MUST_NOT_REDACT = [
    "9994111111111111111",  # one contiguous group that fails Luhn as a whole: accepted, not searched inside
    "4" * 20,  # one group, too long to be a card
    "Basic authentication required",  # not base64 of anything
    "Basic settings",  # base64 of bytes with no ':'
    "token: unauthorized",  # no digit in the value
    "Invalid password: must be at least 8 characters",  # a value of four characters
    "secret: rotation scheduled",
    "api_key: missing",
    "password=hunter2",  # seven characters
    "password=correcthorsebattery",  # letters only: missed, and that is accepted
    "passwd: x",
    "sk-test_abc",  # too short to be a key
    "Bearer abc123",  # too short to be a token
    "task-1234 is done",
    "the basic idea",
    "4111 1111 1111",
]


@pytest.mark.parametrize(("text", "kind"), MUST_REDACT)
def test_what_must_be_redacted(text: str, kind: str) -> None:
    assert redact(text).value == f"[REDACTED:{kind}]", text


@pytest.mark.parametrize("text", MUST_NOT_REDACT)
def test_what_must_not_be_redacted(text: str) -> None:
    assert redact(text).value == text


@pytest.mark.parametrize("value", [4.111111111111111e15, 4111111111111111.0, 4111111111111111])
def test_an_integral_float_is_judged_like_an_integer(value: float) -> None:
    assert redact({"n": value}).value == {"n": "[REDACTED:card]"}


def test_numbers_that_are_not_cards_stay() -> None:
    value: JsonValue = {"a": 4.5, "b": 1e300, "c": 4111, "d": 0.1, "e": -12.0, "f": 44444444444444444444}
    assert redact(value).value == value


@pytest.mark.parametrize("length", [16, 18])
def test_a_contiguous_identifier_is_taken_for_a_card_at_the_luhn_rate(length: int) -> None:
    """An operator settling an unknown outcome reads `args_redacted` to see which order it was: a random
    contiguous id is masked about one time in ten (the Luhn rate), not most of the time."""
    import random

    rng = random.Random(20270101 + length)
    ids = ["".join(rng.choice("0123456789") for _ in range(length)) for _ in range(2000)]
    rate = sum(redact(i).value == "[REDACTED:card]" for i in ids) / len(ids)
    assert rate < 0.20, rate


def test_megabyte_inputs_stay_fast() -> None:
    """Linear patterns and a bounded card search: hostile megabytes take well under a second each."""
    import time

    for text in (
        "1 " * 500_000,  # one run of half a million groups
        "4111 1111 1111 1112x" * 50_000,  # many runs, none a card
        "a" * 1_000_000 + "@",
        "1-" * 500_000,
        "1234567890123 " * 70_000,
        "1" * 1_000_000,  # one group of a million digits
        "Basic " * 150_000,
        "Basic dXNlcjpwYXNz " * 50_000,
        "password=" * 100_000,
        "token: a1b2c3d4e5 " * 50_000,
    ):
        started = time.perf_counter()
        redact({"x": text})
        assert time.perf_counter() - started < 1.0, text[:20]
    # Many short strings (each well under a second here; the bound leaves room for a coverage run).
    for many in ({f"k{i}": "4111 1111 1111 1112 " for i in range(50_000)}, ["1" * 30] * 100_000):
        started = time.perf_counter()
        redact(many)  # type: ignore[arg-type]
        assert time.perf_counter() - started < 3.0


_GROUPS = st.lists(st.text(alphabet="0123456789", min_size=1, max_size=9), min_size=1, max_size=8)


@settings(max_examples=3000)
@given(_GROUPS, st.lists(st.sampled_from([" ", "-", "."]), min_size=7, max_size=7))
def test_the_group_aligned_search_is_every_whole_group_stretch(
    groups: list[str], separators: list[str]
) -> None:
    """The card search equals a brute force over every stretch of consecutive whole groups of 13-19 digits
    — and never looks inside a group."""
    from aep.common.redaction import CardNumbers

    text = groups[0] + "".join(sep + group for sep, group in zip(separators, groups[1:], strict=False))
    brute = any(
        card_number("".join(groups[i : j + 1])) for i in range(len(groups)) for j in range(i, len(groups))
    )
    assert CardNumbers().found_in(text) == brute, text


@pytest.mark.parametrize(
    "digits", ["9123456789012348", "1011121314151613", "7123456789012342", "8123456789012340"]
)
def test_a_luhn_valid_number_that_no_card_scheme_issues_is_not_a_card(digits: str) -> None:
    # 02 §20.5: a payment card begins with a digit from 2 to 6. These pass the Luhn check and begin elsewhere.
    assert luhn_valid(digits) and not card_number(digits)
    assert redact({"order": digits, "n": int(digits)}).redacted == []


def test_the_first_digit_is_the_candidates_not_the_runs() -> None:
    # The run begins with 9; the card inside it is a stretch of whole groups that begins with 4.
    assert redact("ref 999 4111 1111 1111 1111").value == "[REDACTED:card]"
