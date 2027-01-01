"""`ungrounded_numbers` (WP-4.4, 05 §8 "Evidence", §13): every figure of an answer must be one the evidence
holds, within rounding to the figure's own precision; small counts and years are exempt."""

import pytest

from aep.guardrails.numeric import ungrounded_numbers
from tests.support.agents import SALES as SAMPLE_SALES
from tests.support.agents import WEATHER

pytestmark = pytest.mark.unit

SALES = {"period": "2026-Q3", "total": 1410000, "currency": "USD", "share": 0.38298, "change_pct": -12.345}

# Built from code points, so that the source holds no character a reader could take for an ASCII digit.
SUPERSCRIPT_1500000 = "".join(chr({"1": 0x00B9, "5": 0x2075, "0": 0x2070}[d]) for d in "1500000")
FULL_WIDTH_1500000 = "".join(chr(0xFF10 + int(d)) if d.isdigit() else d for d in "1,500,000")


def test_exact_and_rounded_match() -> None:
    assert ungrounded_numbers("Revenue was 1410000 USD.", [SALES]) == []
    # Rounded to the answer's precision: half up and half to even both stand.
    assert ungrounded_numbers("The share was 0.38, or 0.383.", [SALES]) == []
    assert ungrounded_numbers("It fell by 12.3 (12.35 to two places).", [SALES]) == []
    assert ungrounded_numbers("It is 24°C.", [{"temperature_c": 24.0}]) == []
    assert ungrounded_numbers("It is 24.0°C.", [{"temperature_c": 24}]) == []
    # A figure a tool returned inside a sentence or a key is not made up.
    assert ungrounded_numbers("Entry 4411 was found.", [{"note": "Found as entry 4411."}]) == []
    assert ungrounded_numbers("Bucket 3100 is largest.", [{"by_bucket": {"3100": 5}}]) == []
    # Unsigned: prose says "a fall of" where the result holds a negative number.
    assert ungrounded_numbers("a fall of 12.345", [SALES]) == []


def test_percent_and_thousands_separators() -> None:
    assert ungrounded_numbers("Revenue was 1,410,000 USD.", [SALES]) == []
    assert ungrounded_numbers("Revenue was 1\u00a0410\u00a0000 USD.", [SALES]) == []
    assert ungrounded_numbers("Revenue was 1\u202f410\u202f000 USD.", [SALES]) == []
    assert ungrounded_numbers("A change of 12.3%.", [SALES]) == []
    assert ungrounded_numbers("A change of 12.9%.", [SALES]) == ["12.9%"]
    # A separator is a thousands separator only between groups of three digits.
    assert ungrounded_numbers("1,41", [SALES]) == ["41"]


def test_invented_number_reported() -> None:
    text = "Revenue was 1,410,000 USD, 160,000 more than Q2, a rise of 12.8%; 160,000 is a lot."
    assert ungrounded_numbers(text, [SALES]) == ["160,000", "12.8%"]
    assert ungrounded_numbers("Revenue was 1,400,000.", [SALES]) == ["1,400,000"]
    assert ungrounded_numbers("Revenue was 1,410,000.", []) == ["1,410,000"]
    # Booleans are not numbers, and a number's type does not matter.
    assert ungrounded_numbers("It was 1 of 11.", [{"flag": True}]) == ["11"]


def test_small_integers_and_years_exempt() -> None:
    assert ungrounded_numbers("Three regions, 2 calls, 10 rows, 0 errors in 2026 and 1999.", []) == []
    # A decimal, a percentage or a separated number is never exempt, nor an integer above 10.
    assert ungrounded_numbers("2.5 and 5% and 11 and 2,026", []) == ["2.5", "5%", "11", "2,026"]
    # A four-digit number outside 1900-2100 is not a year.
    assert ungrounded_numbers("code 1850 and 2101", []) == ["1850", "2101"]


def test_scale_removes_the_exemption() -> None:
    """05 §8: a scale after a number makes it a figure; it is grounded at that scale, within the precision
    the text shows, or as written."""
    results = [WEATHER, SAMPLE_SALES]
    for made_up in ("9 million", "$7M", "2B", "1999k", "2050 thousand", "6-billion", "4 trillion", "5bn"):
        assert ungrounded_numbers(f"Q3 revenue was {made_up} USD.", results) != [], made_up
    assert ungrounded_numbers("Q3 revenue was $7M.", results) == ["7M"]
    assert ungrounded_numbers("It was 2050 thousand.", results) == ["2050 thousand"]
    # Grounded by 1410000 at the scale written, within the precision written.
    for grounded in ("1.4 million", "1,410 thousand", "1.41 million", "1410k", "1.41M", "1.4 Million"):
        assert ungrounded_numbers(f"Q3 revenue was {grounded} USD.", results) == [], grounded
    assert ungrounded_numbers("Q3 revenue was 1.47 million USD.", results) == ["1.47 million"]
    # Or as written, by a value: a result that holds the figure in millions, as a number or as a string that
    # is nothing but the number.
    assert ungrounded_numbers("Revenue was 9 million.", [{"revenue_musd": 9}]) == []
    assert ungrounded_numbers("Revenue was 9 million.", [{"revenue_musd": "9.0"}]) == []
    assert ungrounded_numbers("Revenue was 1.5 million.", [{"revenue_musd": " 1.50 "}]) == []
    # Never by digits inside other text: the hour and the minute of a timestamp, an identifier, a key.
    stamped = [{"observed_at": "2026-12-06T09:15:30+07:00", "order": "SKU-9", "q9": "n/a"}]
    assert ungrounded_numbers("Revenue was 9 million.", stamped) == ["9 million"]
    assert ungrounded_numbers("Revenue was 15 million and 30k more.", stamped) == ["15 million", "30k"]
    # Without a scale the same digits are what the text may repeat: "at 09:15" was read.
    assert ungrounded_numbers("Observed at 09:15, order 9 of 30.", stamped) == []
    # A scaled figure inside a sentence of the evidence grounds the same figure, and no other scale.
    assert ungrounded_numbers("Revenue was 9 million.", [{"note": "about 9 million booked"}]) == []
    assert ungrounded_numbers("Revenue was 9 thousand.", [{"note": "about 9 million booked"}]) == [
        "9 thousand"
    ]
    # A figure a tool wrote with its scale grounds the figure written out.
    assert ungrounded_numbers("Revenue was 2,500,000.", [{"note": "2.5 million booked"}]) == []
    # Not a scale: a letter that goes on (`km`), or a suffix the rule does not name.
    assert ungrounded_numbers("A 5km walk and 3m of rope.", results) == []


def test_hidden_digits_are_read() -> None:
    """The text is read after NFKC, with format (`Cf`) and combining (`Mn`) characters removed: zero-width and
    word-joiner characters between digits, a soft hyphen, combining marks, superscript and full-width
    digits."""
    results = [WEATHER, SAMPLE_SALES]
    zero_width, joiner, soft_hyphen, tilde = chr(0x200B), chr(0x2060), chr(0x00AD), chr(0x0303)
    hidden = {
        zero_width.join("1500000"): "1500000",
        joiner.join("1500000"): "1500000",
        soft_hyphen.join(["1", "500", "000"]): "1500000",
        "".join(f"{d}{tilde}" for d in "15") + " million": "15 million",
        SUPERSCRIPT_1500000: "1500000",
        FULL_WIDTH_1500000: "1,500,000",
    }
    for text, read in hidden.items():
        assert ungrounded_numbers(f"Q3 revenue was {text} USD.", results) == [read], text
    # The same characters inside the evidence's strings are read the same way.
    assert ungrounded_numbers("Entry 4411.", [{"note": f"entry 44{zero_width}11"}]) == []
    # Numbers in words are not read: the check is a rule over digits.
    assert ungrounded_numbers("One million five hundred thousand.", results) == []
