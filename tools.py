"""
tools.py

The FitFindr tools. Each tool is a standalone function that can be called and
tested independently before being wired into the agent loop (see agent.py).

Required tools (graded interfaces):
    search_listings(description, size, max_price)  -> list[dict]
    suggest_outfit(new_item, wardrobe)             -> str
    create_fit_card(outfit, new_item)              -> str

Additional tool (stretch):
    compare_price(new_item, listings=None)         -> dict

The two generative tools (suggest_outfit, create_fit_card) call the Groq API
(Llama-3.3-70b-versatile). If the API key is missing or the call fails, they
degrade gracefully to a deterministic, rule-based fallback string instead of
raising — the whole pipeline is designed never to crash on bad input.
"""

import os
import re
import statistics

from dotenv import load_dotenv
from groq import Groq

from utils.data_loader import load_listings

load_dotenv()

# Groq chat model used for all generative tools.
MODEL = "llama-3.3-70b-versatile"


# ── Groq client ───────────────────────────────────────────────────────────────

def _get_groq_client():
    """Initialize and return a Groq client using GROQ_API_KEY from .env."""
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        raise ValueError(
            "GROQ_API_KEY not set. Add it to a .env file in the project root."
        )
    return Groq(api_key=api_key)


def _chat(messages: list[dict], temperature: float = 0.7, max_tokens: int = 500) -> str:
    """
    Send a chat completion request to Groq and return the assistant's text.

    Raises on any failure (missing key, network error, API error). Callers are
    responsible for catching and falling back so a tool never crashes the agent.
    """
    client = _get_groq_client()
    response = client.chat.completions.create(
        model=MODEL,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    return response.choices[0].message.content.strip()


# ── shared formatting helpers ─────────────────────────────────────────────────

def _format_item(item: dict) -> str:
    """Render a listing dict as a readable bullet list for an LLM prompt."""
    lines = [f"- Title: {item.get('title', 'Unknown item')}"]
    if item.get("brand"):
        lines.append(f"- Brand: {item['brand']}")
    lines += [
        f"- Category: {item.get('category', 'n/a')}",
        f"- Style tags: {', '.join(item.get('style_tags', [])) or 'n/a'}",
        f"- Colors: {', '.join(item.get('colors', [])) or 'n/a'}",
        f"- Size: {item.get('size', 'n/a')}",
        f"- Condition: {item.get('condition', 'n/a')}",
        f"- Price: ${item.get('price', 0):.2f}",
        f"- Platform: {item.get('platform', 'n/a')}",
    ]
    if item.get("description"):
        lines.append(f"- Description: {item['description']}")
    return "\n".join(lines)


def _format_wardrobe(items: list[dict]) -> str:
    """Render wardrobe items as a readable list for an LLM prompt."""
    lines = []
    for it in items:
        colors = ", ".join(it.get("colors", []))
        note = f" — {it['notes']}" if it.get("notes") else ""
        lines.append(f"- {it.get('name', 'item')} ({it.get('category', '?')}; {colors}){note}")
    return "\n".join(lines)


# ── Tool 1: search_listings ───────────────────────────────────────────────────

# Common filler words stripped from a query before keyword scoring so they
# don't inflate match scores.
_STOPWORDS = {
    "a", "an", "the", "for", "under", "below", "less", "than", "in", "with",
    "and", "or", "of", "to", "my", "i", "im", "looking", "want", "wanting",
    "need", "needing", "size", "sized", "price", "priced", "that", "this",
    "some", "any", "is", "are", "something", "find", "me", "please", "around",
    "about", "max", "up", "cheap", "out", "there", "whats", "what",
}


def _keywords(text: str) -> list[str]:
    """Tokenize a free-text query into lowercase content keywords."""
    tokens = re.findall(r"[a-z0-9']+", text.lower())
    return [t for t in tokens if t not in _STOPWORDS and len(t) > 1]


def _searchable_text(listing: dict) -> str:
    """Concatenate the searchable fields of a listing into one lowercase string."""
    parts = [
        listing.get("title", ""),
        listing.get("description", ""),
        listing.get("category", ""),
        " ".join(listing.get("style_tags", [])),
        " ".join(listing.get("colors", [])),
        listing.get("brand") or "",
    ]
    return " ".join(parts).lower()


def _size_matches(requested: str | None, listing_size: str) -> bool:
    """
    Case-insensitive, token-based size match.

    "M" matches "S/M" and "M/L" but not "US 8". Genuinely size-agnostic items
    (one size / adjustable / fits most) match any requested size, but an
    "XL (oversized)" item is still an XL and won't match, say, "XXS". Returns
    True when no size is requested.
    """
    if not requested:
        return True
    ls = listing_size.lower()
    if any(flag in ls for flag in ("one size", "adjustable", "fits most")):
        return True
    tokens = [t for t in re.split(r"[^a-z0-9]+", ls) if t]
    return requested.lower().strip() in tokens


def _score(listing: dict, keywords: list[str]) -> int:
    """Score a listing by keyword overlap; style-tag hits are weighted higher."""
    text = _searchable_text(listing)
    tags = [t.lower() for t in listing.get("style_tags", [])]
    score = 0
    for kw in keywords:
        if any(kw in tag for tag in tags):
            score += 3      # strong signal — matches a curated style tag
        elif kw in text:
            score += 1      # weaker signal — appears somewhere in the text
    return score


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
    """
    listings = load_listings()
    keywords = _keywords(description or "")

    scored: list[tuple[int, dict]] = []
    for listing in listings:
        if max_price is not None and listing.get("price", 0) > max_price:
            continue
        if not _size_matches(size, listing.get("size", "")):
            continue
        score = _score(listing, keywords)
        if score > 0:
            scored.append((score, listing))

    # Highest score first; Python's stable sort keeps dataset order on ties.
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [listing for _, listing in scored]


# ── Tool 2: suggest_outfit ────────────────────────────────────────────────────

# Which categories pair well with a given category, in display order.
_COMPLEMENTS = {
    "tops": ["bottoms", "shoes", "outerwear", "accessories"],
    "bottoms": ["tops", "shoes", "outerwear", "accessories"],
    "outerwear": ["tops", "bottoms", "shoes", "accessories"],
    "shoes": ["tops", "bottoms", "outerwear", "accessories"],
    "accessories": ["tops", "bottoms", "shoes", "outerwear"],
}

_OFFLINE_NOTE = "(Offline suggestion — set a GROQ_API_KEY for AI-tailored styling.)"


def _fallback_outfit(new_item: dict, items: list[dict]) -> str:
    """Deterministic outfit suggestion used when the LLM is unavailable."""
    title = new_item.get("title", "this piece")
    vibe = ", ".join(new_item.get("style_tags", [])[:2]) or "easygoing"

    if not items:
        return (
            f"Make the {title} the star: ground it with neutral basics (a plain "
            f"tee or straight-leg jeans), add simple shoes, and lean into its "
            f"{vibe} character. A denim or canvas layer keeps it casual. {_OFFLINE_NOTE}"
        )

    by_cat: dict[str, list[dict]] = {}
    for it in items:
        by_cat.setdefault(it.get("category"), []).append(it)

    picks = []
    for cat in _COMPLEMENTS.get(new_item.get("category"), []):
        if by_cat.get(cat):
            picks.append(by_cat[cat][0]["name"])
        if len(picks) >= 3:
            break

    pairing = ", ".join(picks) if picks else "your favorite basics"
    return (
        f"Pair the {title} with {pairing} from your wardrobe for a put-together "
        f"{vibe} look. Cuff or tuck to balance proportions and finish with an "
        f"accessory you already own. {_OFFLINE_NOTE}"
    )


def suggest_outfit(new_item: dict, wardrobe: dict) -> str:
    """
    Given a thrifted item and the user's wardrobe, suggest 1–2 complete outfits.

    Args:
        new_item: A listing dict (the item the user is considering buying).
        wardrobe: A wardrobe dict with an 'items' key containing a list of
                  wardrobe item dicts. May be empty — handled gracefully.

    Returns:
        A non-empty string with outfit suggestions. If the wardrobe is empty,
        general styling advice for the item is returned instead of raising.
    """
    items = (wardrobe or {}).get("items", []) or []

    system = (
        "You are FitFindr, a friendly, knowledgeable secondhand-fashion stylist. "
        "Give concrete, wearable outfit ideas — name colors, silhouettes, and the "
        "vibe each look gives. Be encouraging and specific, never generic."
    )

    if not items:
        user = (
            "I'm considering buying this secondhand item:\n"
            f"{_format_item(new_item)}\n\n"
            "I don't have a wardrobe saved yet. Suggest 1–2 complete outfit ideas "
            "built around this piece. Name the kinds of items (colors, silhouettes) "
            "that would pair well and the vibe each outfit gives. ~120 words."
        )
    else:
        user = (
            "I'm considering buying this secondhand item:\n"
            f"{_format_item(new_item)}\n\n"
            "Here is my current wardrobe:\n"
            f"{_format_wardrobe(items)}\n\n"
            "Suggest 1–2 complete outfits that combine this new item with SPECIFIC "
            "pieces from my wardrobe (refer to them by name). Briefly say why each "
            "works. ~150 words."
        )

    try:
        return _chat(
            [{"role": "system", "content": system},
             {"role": "user", "content": user}],
            temperature=0.7,
            max_tokens=450,
        )
    except Exception:
        # Never crash the agent on an API/key/network problem.
        return _fallback_outfit(new_item, items)


# ── Tool 3: create_fit_card ───────────────────────────────────────────────────

def _fallback_fit_card(new_item: dict) -> str:
    """Deterministic caption used when the LLM is unavailable."""
    title = new_item.get("title", "this find")
    price = new_item.get("price", 0)
    platform = new_item.get("platform", "secondhand")
    tags = new_item.get("style_tags", [])
    hashtags = " ".join("#" + t.replace(" ", "").replace("-", "") for t in tags[:3])
    return (
        f"Thrifted gem alert ✨ Snagged the {title} for ${price:.0f} on {platform} "
        f"and it's exactly the vibe I wanted. Styled up and ready to wear. "
        f"#thrifted #secondhandstyle #ootd {hashtags} {_OFFLINE_NOTE}"
    ).strip()


def create_fit_card(outfit: str, new_item: dict) -> str:
    """
    Generate a short, shareable outfit caption for the thrifted find.

    Args:
        outfit:   The outfit suggestion string from suggest_outfit().
        new_item: The listing dict for the thrifted item.

    Returns:
        A 2–4 sentence caption usable as an Instagram/TikTok post. If outfit is
        empty or whitespace-only, returns a descriptive error string instead of
        raising.
    """
    if not outfit or not outfit.strip():
        return (
            "⚠️ Couldn't create a fit card: no outfit suggestion was provided. "
            "Run suggest_outfit() first and pass its result in as the `outfit` "
            "argument."
        )

    title = new_item.get("title", "this find")
    price = new_item.get("price", 0)
    platform = new_item.get("platform", "a secondhand app")

    system = (
        "You write short, authentic OOTD captions for thrifted finds. Casual, "
        "specific, and a little playful — like a real person posting, not a "
        "product description."
    )
    user = (
        f"New thrifted piece: {title}, ${price:.0f}, found on {platform}.\n"
        f"The outfit: {outfit}\n\n"
        "Write a 2–4 sentence caption for Instagram/TikTok. Mention the item "
        "name, price, and platform naturally (once each). Capture the outfit "
        "vibe in specific terms. End with 2–4 relevant hashtags."
    )

    try:
        # Higher temperature so captions vary across runs and inputs.
        return _chat(
            [{"role": "system", "content": system},
             {"role": "user", "content": user}],
            temperature=0.9,
            max_tokens=200,
        )
    except Exception:
        return _fallback_fit_card(new_item)


# ── Additional tool: compare_price (stretch) ──────────────────────────────────

def compare_price(new_item: dict, listings: list[dict] | None = None) -> dict:
    """
    Assess whether a listing is well priced versus comparable items in the
    dataset (same category), returning a verdict with reasoning.

    Args:
        new_item: The listing dict to assess.
        listings: Optional listings to compare against; defaults to the full
                  dataset loaded via load_listings().

    Returns:
        A dict with: verdict ("great deal" | "fair price" | "priced high" |
        "unknown"), price, category, median, min, max, sample_size, and a
        human-readable `summary` string. Never raises.
    """
    listings = listings if listings is not None else load_listings()
    category = new_item.get("category")
    price = new_item.get("price", 0)

    comparable = [
        lst.get("price", 0)
        for lst in listings
        if lst.get("category") == category and lst.get("id") != new_item.get("id")
    ]

    if not comparable:
        return {
            "verdict": "unknown",
            "price": price,
            "category": category,
            "median": None,
            "min": None,
            "max": None,
            "sample_size": 0,
            "summary": f"No comparable {category} listings to price-check against.",
        }

    prices = sorted(comparable)
    median = statistics.median(prices)

    if price <= median * 0.85:
        verdict = "great deal"
    elif price <= median * 1.10:
        verdict = "fair price"
    else:
        verdict = "priced high"

    summary = (
        f"At ${price:.0f}, this {category} piece is a {verdict} — comparable "
        f"{category} in the dataset range ${prices[0]:.0f}–${prices[-1]:.0f} "
        f"(median ${median:.0f}, n={len(prices)})."
    )

    return {
        "verdict": verdict,
        "price": price,
        "category": category,
        "median": median,
        "min": prices[0],
        "max": prices[-1],
        "sample_size": len(prices),
        "summary": summary,
    }
