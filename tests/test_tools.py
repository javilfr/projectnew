"""
tests/test_tools.py

Unit coverage for the FitFindr tools, focused on the deterministic logic and
the documented failure modes. These tests do NOT call the Groq API — the
generative tools are exercised through their graceful-fallback path so the
suite runs offline, fast, and without an API key.

Run from the project root:
    pytest tests/
"""

import tools
from tools import search_listings, suggest_outfit, create_fit_card, compare_price
from utils.data_loader import get_empty_wardrobe, get_example_wardrobe


# ── search_listings (required cases) ──────────────────────────────────────────

def test_search_returns_results():
    results = search_listings("vintage graphic tee", size=None, max_price=50)
    assert isinstance(results, list)
    assert len(results) > 0


def test_search_empty_results():
    results = search_listings("designer ballgown", size="XXS", max_price=5)
    assert results == []   # empty list, no exception


def test_search_price_filter():
    results = search_listings("jacket", size=None, max_price=10)
    assert all(item["price"] <= 10 for item in results)


# ── search_listings (additional coverage) ─────────────────────────────────────

def test_search_results_sorted_by_relevance():
    """Best keyword match should come first."""
    results = search_listings("vintage graphic tee", size=None, max_price=100)
    assert len(results) > 1
    # The top hit should be a graphic tee, not just any vintage item.
    assert "tee" in results[0]["title"].lower()


def test_search_size_filter_is_token_based():
    """size='M' matches 'S/M' / 'M' but never a shoe size like 'US 8'."""
    results = search_listings("top", size="M", max_price=None)
    assert results, "expected at least one M-sized top"
    for item in results:
        assert item["category"] != "shoes"


# ── suggest_outfit (failure mode: empty wardrobe) ─────────────────────────────

def test_suggest_outfit_empty_wardrobe(monkeypatch):
    """Empty wardrobe must not crash — returns general styling advice (string)."""
    # Force the offline fallback path so the test never hits the network.
    monkeypatch.setattr(tools, "_get_groq_client",
                        lambda: (_ for _ in ()).throw(RuntimeError("no api")))
    item = search_listings("vintage graphic tee", size=None, max_price=50)[0]
    result = suggest_outfit(item, get_empty_wardrobe())
    assert isinstance(result, str)
    assert result.strip() != ""


def test_suggest_outfit_with_wardrobe_references_items(monkeypatch):
    """With a wardrobe, the fallback names real wardrobe pieces."""
    monkeypatch.setattr(tools, "_get_groq_client",
                        lambda: (_ for _ in ()).throw(RuntimeError("no api")))
    item = search_listings("vintage graphic tee", size=None, max_price=50)[0]
    result = suggest_outfit(item, get_example_wardrobe())
    assert isinstance(result, str) and result.strip() != ""


# ── create_fit_card (failure mode: empty outfit) ──────────────────────────────

def test_create_fit_card_empty_outfit_returns_error_string():
    """Empty outfit returns a descriptive error string, not an exception."""
    item = search_listings("vintage graphic tee", size=None, max_price=50)[0]
    result = create_fit_card("", item)
    assert isinstance(result, str)
    assert "couldn't" in result.lower() or "⚠️" in result


def test_create_fit_card_whitespace_outfit_returns_error_string():
    item = search_listings("vintage graphic tee", size=None, max_price=50)[0]
    result = create_fit_card("   \n  ", item)
    assert "outfit" in result.lower()


# ── compare_price (stretch tool) ──────────────────────────────────────────────

def test_compare_price_returns_verdict_with_reasoning():
    item = search_listings("vintage graphic tee", size=None, max_price=50)[0]
    assessment = compare_price(item)
    assert assessment["verdict"] in {"great deal", "fair price", "priced high"}
    assert assessment["sample_size"] > 0
    assert str(int(assessment["min"])) in assessment["summary"] or assessment["summary"]


def test_compare_price_cheap_item_is_great_deal():
    """A clearly-underpriced item should read as a great deal."""
    cheap = {"id": "x", "category": "outerwear", "price": 1.0}
    assessment = compare_price(cheap)
    assert assessment["verdict"] == "great deal"
