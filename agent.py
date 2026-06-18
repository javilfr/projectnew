"""
agent.py

The FitFindr planning loop. Orchestrates the three tools in response to a
natural language user query, passing state between them via a session dict.

Usage:
    from agent import run_agent
    from utils.data_loader import get_example_wardrobe

    result = run_agent(
        query="vintage graphic tee under $30, size M",
        wardrobe=get_example_wardrobe(),
    )
    print(result["fit_card"])
    print(result["error"])   # None on success
"""

import re

from tools import search_listings, suggest_outfit, create_fit_card


# ── query parsing ─────────────────────────────────────────────────────────────

# Sizes we recognize as standalone tokens in a query (alpha + a few numerics).
_SIZE_TOKENS = ["xxs", "xs", "s", "m", "l", "xl", "xxl"]


def parse_query(query: str) -> dict:
    """
    Extract a (description, size, max_price) spec from a natural-language query
    using lightweight regex/string rules — no LLM needed, so parsing is fast
    and deterministic.

    - max_price: first number following "$", "under", or "below".
    - size:      "size M" / "size 8" if present, else a standalone size token.
    - description: the query with the size/price phrases stripped out.
    """
    text = query.strip()
    lowered = text.lower()

    # price: "$30", "under 30", "below 40"
    max_price = None
    price_match = re.search(r"(?:\$|under|below|less than)\s*\$?\s*(\d+(?:\.\d+)?)", lowered)
    if price_match:
        max_price = float(price_match.group(1))

    # size: prefer an explicit "size X" phrase
    size = None
    size_phrase = re.search(r"size\s+([a-z0-9]+)", lowered)
    if size_phrase:
        size = size_phrase.group(1).upper()
    else:
        # otherwise look for a standalone alpha size token
        tokens = re.findall(r"[a-z]+", lowered)
        for tok in tokens:
            if tok in _SIZE_TOKENS:
                size = tok.upper()
                break

    # description: strip the price + size phrases so they don't pollute scoring
    description = re.sub(
        r"(?:\$|under|below|less than)\s*\$?\s*\d+(?:\.\d+)?", " ", text, flags=re.I
    )
    description = re.sub(r"size\s+[a-z0-9]+", " ", description, flags=re.I)
    description = re.sub(r"\s+", " ", description).strip()

    return {"description": description, "size": size, "max_price": max_price}


# ── session state ─────────────────────────────────────────────────────────────

def _new_session(query: str, wardrobe: dict) -> dict:
    """
    Initialize and return a fresh session dict for one user interaction.

    The session dict is the single source of truth for everything that happens
    during a run — the original query, parsed parameters, tool results, notes
    about any fallback we took, and any error that caused early termination.
    """
    return {
        "query": query,              # original user query
        "parsed": {},                # extracted description / size / max_price
        "search_results": [],        # list of matching listing dicts
        "selected_item": None,       # top result, passed into suggest_outfit
        "wardrobe": wardrobe,        # user's wardrobe dict
        "outfit_suggestion": None,   # string returned by suggest_outfit
        "fit_card": None,            # string returned by create_fit_card
        "notes": [],                 # human-readable trace of decisions taken
        "error": None,               # set if the interaction ended early
    }


# ── planning loop ─────────────────────────────────────────────────────────────

def run_agent(query: str, wardrobe: dict) -> dict:
    """
    Main agent entry point. Runs the FitFindr planning loop for a single
    user interaction and returns the completed session dict.

    Args:
        query:    Natural language user request.
        wardrobe: User's wardrobe dict (get_example_wardrobe / get_empty_wardrobe).

    Returns:
        The session dict after the interaction completes. Check session["error"]
        first — if it is not None, the interaction ended early and the other
        output fields (outfit_suggestion, fit_card) will be None.

    Planning logic (each step's decision is conditional on the previous result):
        1. Parse the query → session["parsed"].
        2. search_listings with the parsed params.
           - If empty AND a size filter was applied: RETRY without the size
             filter (fallback) and note what was loosened.
           - If still empty: set session["error"] and return early. Do NOT
             call suggest_outfit on empty input.
        3. selected_item = results[0] (best relevance match).
        4. suggest_outfit(selected_item, wardrobe).
        5. create_fit_card(outfit_suggestion, selected_item).
        6. Return the session.
    """
    session = _new_session(query, wardrobe)

    # Step 1 — parse
    session["parsed"] = parse_query(query)
    desc = session["parsed"]["description"]
    size = session["parsed"]["size"]
    max_price = session["parsed"]["max_price"]

    # Step 2 — search, with a conditional retry/fallback branch
    results = search_listings(desc, size=size, max_price=max_price)

    if not results and size:
        # Fallback: the size filter may be too strict — loosen it and retry.
        session["notes"].append(
            f"No matches for size '{size}'. Retried without the size filter."
        )
        results = search_listings(desc, size=None, max_price=max_price)

    session["search_results"] = results

    if not results:
        # Terminal error branch: communicate what failed and what to try.
        bits = [f"'{desc}'" if desc else "your search"]
        if max_price is not None:
            bits.append(f"under ${max_price:g}")
        session["error"] = (
            f"No listings matched {' '.join(bits)}. Try removing the price cap, "
            "using broader keywords (e.g. 'tee' instead of 'vintage band tee'), "
            "or a different style."
        )
        return session

    # Step 3 — select the top (most relevant) result
    session["selected_item"] = results[0]

    # Step 4 — outfit suggestion (state: selected_item + wardrobe flow in here)
    session["outfit_suggestion"] = suggest_outfit(
        session["selected_item"], session["wardrobe"]
    )

    # Step 5 — fit card (state: outfit_suggestion + selected_item flow in here)
    session["fit_card"] = create_fit_card(
        session["outfit_suggestion"], session["selected_item"]
    )

    # Step 6 — done
    return session


# ── CLI test ──────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    from utils.data_loader import get_example_wardrobe

    print("=== Happy path: graphic tee ===\n")
    session = run_agent(
        query="looking for a vintage graphic tee under $30",
        wardrobe=get_example_wardrobe(),
    )
    if session["error"]:
        print(f"Error: {session['error']}")
    else:
        print(f"Found: {session['selected_item']['title']}")
        if session["notes"]:
            print(f"Notes: {session['notes']}")
        print(f"\nOutfit: {session['outfit_suggestion']}")
        print(f"\nFit card: {session['fit_card']}")

    print("\n\n=== No-results path ===\n")
    session2 = run_agent(
        query="designer ballgown size XXS under $5",
        wardrobe=get_example_wardrobe(),
    )
    print(f"Error message: {session2['error']}")
    print(f"fit_card is None: {session2['fit_card'] is None}")
