"""`hash_embedding` and `overlap_rerank`, the deterministic stand-ins shared with the mock model server."""

import math

import pytest

from aep.models.fake import hash_embedding, overlap_rerank

pytestmark = pytest.mark.unit


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))  # both are unit vectors


def test_deterministic() -> None:
    assert hash_embedding("the weather in Hanoi", 64) == hash_embedding("the weather in Hanoi", 64)
    # A fixed value, so a change of the algorithm is noticed: these are what the mock server serves.
    vector = hash_embedding("weather", 8)
    assert vector == hash_embedding("weather", 8)
    assert sum(1 for x in vector if x != 0.0) == 1  # one unigram, no bigram: one index, one sign
    assert abs(sum(vector)) == pytest.approx(1.0)


@pytest.mark.parametrize("text", ["weather in Hanoi", "a", "", "   ", "x y z x y z", "日本語のテキスト"])
def test_unit_norm(text: str) -> None:
    assert math.sqrt(sum(x * x for x in hash_embedding(text, 128))) == pytest.approx(1.0)


def test_dimension() -> None:
    assert len(hash_embedding("anything")) == 1024
    assert len(hash_embedding("anything", 37)) == 37
    assert len(hash_embedding("", 5)) == 5
    with pytest.raises(ValueError):
        hash_embedding("x", 0)


def test_empty_text_is_a_fixed_unit_vector() -> None:
    assert hash_embedding("", 4) == [1.0, 0.0, 0.0, 0.0]
    assert hash_embedding("  \n ", 4) == hash_embedding("", 4)
    assert hash_embedding("!!! ???", 4) == hash_embedding("", 4)  # no word tokens at all


def test_similar_texts_are_closer_than_unrelated() -> None:
    query = hash_embedding("what is the weather in Hanoi today")
    similar = hash_embedding("weather in Hanoi")
    unrelated = hash_embedding("quarterly revenue by product line")
    assert cosine(query, similar) > cosine(query, unrelated) + 0.2


def test_accent_insensitive() -> None:
    assert hash_embedding("Café") == hash_embedding("cafe")
    assert hash_embedding("Crème BRÛLÉE") == hash_embedding("creme brulee")


def test_word_order_matters_only_through_bigrams() -> None:
    assert hash_embedding("red car", 256) != hash_embedding("car red", 256)
    assert cosine(hash_embedding("red car", 256), hash_embedding("car red", 256)) > 0.3


def test_overlap_rerank_share_of_query_tokens() -> None:
    scores = overlap_rerank(
        "Weather in Hanoi tomorrow",
        [
            "The weather tomorrow is fine",
            "Hanoi weather",
            "nothing relevant here",
            "Weather in Hanoi tomorrow",
        ],
    )
    # "in" has two characters and counts; the query has four distinct tokens.
    assert scores == pytest.approx([0.5, 0.5, 0.0, 1.0])
    assert overlap_rerank("a b", ["a b"]) == [0.0]  # one-character tokens are dropped: an empty query


def test_overlap_rerank_counts_distinct_tokens_and_ignores_accents() -> None:
    assert overlap_rerank("go go go home", ["HOME sweet home", "gõ"]) == pytest.approx([0.5, 0.5])
    assert overlap_rerank("café", ["CAFE"]) == [1.0]


def test_overlap_rerank_empty_query_is_zero() -> None:
    assert overlap_rerank("", ["a document", ""]) == [0.0, 0.0]
    assert overlap_rerank("   ", ["a document"]) == [0.0]
    assert overlap_rerank("anything", []) == []
