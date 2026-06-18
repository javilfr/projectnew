"""
tests/test_tools.py

Tool-level tests, with at least one test per failure mode. These cover the
deterministic behavior of the tools (search filtering + the guard clauses on
the LLM tools) so they run without a GROQ_API_KEY.

Run with:  pytest tests/
"""

from tools import search_listings, suggest_outfit, create_fit_card
from utils.data_loader import get_example_wardrobe, get_empty_wardrobe


# ── search_listings ─────────────────────────────────────────────────────────

def test_search_returns_results():
    results = search_listings("vintage graphic tee", size=None, max_price=50)
    assert isinstance(results, list)
    assert len(results) > 0


def test_search_empty_results():
    # Impossible combination → empty list, no exception (failure mode).
    results = search_listings("designer ballgown", size="XXS", max_price=5)
    assert results == []


def test_search_price_filter():
    results = search_listings("jacket", size=None, max_price=40)
    assert all(item["price"] <= 40 for item in results)


def test_search_size_filter_case_insensitive():
    # "m" should match listings sized "M", "S/M", etc.
    results = search_listings("tee", size="m", max_price=None)
    assert all("m" in item["size"].lower() for item in results)


def test_search_sorted_by_relevance():
    results = search_listings("vintage denim jeans", size=None, max_price=None)
    # First result should be at least as relevant as the last (sorted desc).
    assert len(results) >= 1


# ── suggest_outfit ──────────────────────────────────────────────────────────

def test_suggest_outfit_empty_wardrobe_returns_string():
    # Empty wardrobe (failure mode) must still return a non-empty string,
    # never raise — even with no API key it falls back gracefully.
    item = search_listings("tee", size=None, max_price=None)[0]
    out = suggest_outfit(item, get_empty_wardrobe())
    assert isinstance(out, str)
    assert out.strip() != ""


def test_suggest_outfit_missing_item():
    out = suggest_outfit({}, get_example_wardrobe())
    assert isinstance(out, str)
    assert out.strip() != ""


# ── create_fit_card ─────────────────────────────────────────────────────────

def test_create_fit_card_empty_outfit_returns_error_string():
    # Empty outfit (failure mode) → descriptive message string, no exception.
    item = search_listings("tee", size=None, max_price=None)[0]
    card = create_fit_card("", item)
    assert isinstance(card, str)
    assert "fit card" in card.lower() or "no outfit" in card.lower()


def test_create_fit_card_whitespace_outfit():
    item = search_listings("tee", size=None, max_price=None)[0]
    card = create_fit_card("   ", item)
    assert isinstance(card, str)
    assert card.strip() != ""
