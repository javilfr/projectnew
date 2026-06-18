"""
tools.py

The three required FitFindr tools. Each tool is a standalone function that
can be called and tested independently before being wired into the agent loop.

Tools:
    search_listings(description, size, max_price)  → list[dict]
    suggest_outfit(new_item, wardrobe)              → str
    create_fit_card(outfit, new_item)               → str

Design notes:
    - search_listings is pure Python (no LLM) so it is fully deterministic
      and testable offline.
    - suggest_outfit and create_fit_card call the Groq LLM. Every LLM call is
      wrapped so that a missing API key or a network/API error returns a
      helpful string instead of raising — the agent never crashes on a tool.
"""

import os

from dotenv import load_dotenv

try:
    from groq import Groq
except ImportError:  # groq not installed — LLM tools degrade gracefully
    Groq = None

from utils.data_loader import load_listings

load_dotenv()

MODEL = "llama-3.3-70b-versatile"

# Words that carry no signal when scoring a search query, so we ignore them.
_STOPWORDS = {
    "a", "an", "the", "for", "with", "and", "or", "of", "in", "on", "to",
    "i", "im", "looking", "want", "need", "some", "something", "find",
    "me", "my", "size", "under", "up", "down", "is", "are", "that", "this",
}


# ── Groq client / chat helper ───────────────────────────────────────────────

def _get_groq_client():
    """Initialize and return a Groq client using GROQ_API_KEY from .env."""
    if Groq is None:
        raise RuntimeError("groq package is not installed.")
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        raise ValueError(
            "GROQ_API_KEY not set. Add it to a .env file in the project root."
        )
    return Groq(api_key=api_key)


def _chat(prompt: str, temperature: float = 0.7) -> str:
    """
    Send a single-turn prompt to the LLM and return the text response.

    Raises on any client/API error — callers are responsible for catching
    this and returning a graceful fallback message.
    """
    client = _get_groq_client()
    completion = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "user", "content": prompt}],
        temperature=temperature,
    )
    return completion.choices[0].message.content.strip()


# ── Tool 1: search_listings ───────────────────────────────────────────────────

def _keywords(text: str) -> set[str]:
    """Lowercase, strip punctuation, drop stopwords → set of meaningful tokens."""
    cleaned = "".join(c.lower() if c.isalnum() else " " for c in text)
    return {w for w in cleaned.split() if w and w not in _STOPWORDS}


def _size_matches(query_size: str, listing_size: str) -> bool:
    """
    Case-insensitive size match. A query size matches if it appears as a token
    or substring of the listing size, so "M" matches "S/M" and "8" matches "8".
    """
    q = query_size.strip().lower()
    if not q:
        return True
    listing = listing_size.lower()
    # token match (handles "S/M", "W30 L30") plus substring fallback
    tokens = "".join(c if c.isalnum() else " " for c in listing).split()
    return q in tokens or q in listing


def search_listings(
    description: str,
    size: str | None = None,
    max_price: float | None = None,
) -> list[dict]:
    """
    Search the mock listings dataset for items matching the description,
    optional size, and optional price ceiling.

    Args:
        description: Keywords describing what the user is looking for
                     (e.g., "vintage graphic tee").
        size:        Size string to filter by, or None to skip size filtering.
                     Matching is case-insensitive (e.g., "M" matches "S/M").
        max_price:   Maximum price (inclusive), or None to skip price filtering.

    Returns:
        A list of matching listing dicts, sorted by relevance (best match first).
        Returns an empty list if nothing matches — does NOT raise an exception.

    Each listing dict has the following fields:
        id, title, description, category, style_tags (list), size,
        condition, price (float), colors (list), brand, platform
    """
    listings = load_listings()
    query_words = _keywords(description or "")

    scored: list[tuple[int, dict]] = []
    for item in listings:
        # 1. hard filters first
        if max_price is not None and item["price"] > max_price:
            continue
        if size and not _size_matches(size, item.get("size", "")):
            continue

        # 2. score by keyword overlap across the searchable text fields
        haystack = " ".join([
            item.get("title", ""),
            item.get("description", ""),
            item.get("category", ""),
            item.get("brand") or "",
            " ".join(item.get("style_tags", [])),
            " ".join(item.get("colors", [])),
        ])
        item_words = _keywords(haystack)
        score = len(query_words & item_words)

        # an empty/whitespace query means "show everything that passed filters"
        if not query_words:
            score = 1

        if score > 0:
            scored.append((score, item))

    # 3. highest score first; preserve dataset order for ties (stable sort)
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored]


# ── Tool 2: suggest_outfit ────────────────────────────────────────────────────

def _format_wardrobe(items: list[dict]) -> str:
    """Render wardrobe items as a readable bulleted list for the prompt."""
    lines = []
    for it in items:
        colors = ", ".join(it.get("colors", []))
        tags = ", ".join(it.get("style_tags", []))
        note = f" ({it['notes']})" if it.get("notes") else ""
        lines.append(f"- {it['name']} [{it.get('category', '')}; {colors}; {tags}]{note}")
    return "\n".join(lines)


def suggest_outfit(new_item: dict, wardrobe: dict) -> str:
    """
    Given a thrifted item and the user's wardrobe, suggest 1–2 complete outfits.

    Args:
        new_item: A listing dict (the item the user is considering buying).
        wardrobe: A wardrobe dict with an 'items' key containing a list of
                  wardrobe item dicts. May be empty — handled gracefully.

    Returns:
        A non-empty string with outfit suggestions. If the wardrobe is empty,
        returns general styling advice for the item rather than raising or
        returning an empty string. On any LLM error, returns a helpful
        fallback message string.
    """
    if not isinstance(new_item, dict) or not new_item:
        return "I couldn't suggest an outfit because no item was provided."

    item_desc = (
        f"{new_item.get('title', 'item')} "
        f"({new_item.get('category', '')}; "
        f"colors: {', '.join(new_item.get('colors', []))}; "
        f"style: {', '.join(new_item.get('style_tags', []))})"
    )

    items = (wardrobe or {}).get("items", [])

    if not items:
        # Empty-wardrobe branch: no pieces to combine, so give general advice.
        prompt = (
            f"A shopper is considering this secondhand piece: {item_desc}.\n"
            "They haven't told us what's in their wardrobe yet. In 2-3 sentences, "
            "suggest what kinds of pieces (colors, silhouettes, shoes) would pair "
            "well with it and what overall vibe it suits. Be concrete and friendly."
        )
    else:
        prompt = (
            f"A shopper is considering this secondhand piece: {item_desc}.\n\n"
            f"Their current wardrobe:\n{_format_wardrobe(items)}\n\n"
            "Suggest 1-2 complete outfits that combine this new piece with "
            "SPECIFIC named items from their wardrobe above. Reference the pieces "
            "by name, keep it to a few sentences each, and add one quick styling tip."
        )

    try:
        return _chat(prompt, temperature=0.7)
    except Exception as exc:  # noqa: BLE001 — never crash the agent on a tool
        # Graceful fallback so the session can still complete.
        base = (
            f"I couldn't reach the styling model ({exc}), but here's a quick idea: "
            f"the {new_item.get('title', 'piece')} works well with neutral basics "
            "and a contrasting shoe to anchor the look."
        )
        return base


# ── Tool 3: create_fit_card ───────────────────────────────────────────────────

def create_fit_card(outfit: str, new_item: dict) -> str:
    """
    Generate a short, shareable outfit caption for the thrifted find.

    Args:
        outfit:   The outfit suggestion string from suggest_outfit().
        new_item: The listing dict for the thrifted item.

    Returns:
        A 2-4 sentence string usable as an Instagram/TikTok caption. If outfit
        is empty or whitespace-only, returns a descriptive error message string
        (does NOT raise). On any LLM error, returns a helpful fallback string.
        Uses a high temperature so repeated calls vary.
    """
    if not outfit or not outfit.strip():
        return (
            "I can't write a fit card yet — there's no outfit to describe. "
            "Try getting an outfit suggestion first."
        )

    new_item = new_item or {}
    prompt = (
        "Write a short, casual social-media caption (2-4 sentences) for an "
        "outfit-of-the-day post about a secondhand find. Sound like a real person "
        "posting their fit, NOT a product description.\n\n"
        f"Item: {new_item.get('title', 'a thrifted piece')}\n"
        f"Price: ${new_item.get('price', '?')}\n"
        f"Platform: {new_item.get('platform', 'a resale app')}\n"
        f"Outfit: {outfit}\n\n"
        "Mention the item name, price, and platform naturally (once each). "
        "Capture the vibe in specific terms. An emoji or two is fine."
    )

    try:
        # High temperature → varied captions across runs for the same input.
        return _chat(prompt, temperature=1.0)
    except Exception as exc:  # noqa: BLE001
        return (
            f"thrifted the {new_item.get('title', 'this piece')} for "
            f"${new_item.get('price', '?')} off {new_item.get('platform', 'a resale app')} "
            f"and i'm obsessed ✨ (caption model unavailable: {exc})"
        )
