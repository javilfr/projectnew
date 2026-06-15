"""
agent.py

The FitFindr planning loop. Orchestrates the tools in response to a natural
language user query, passing state between them via a single session dict.

The loop is conditional — it inspects the result of each step before deciding
what to do next. In particular, if the search returns nothing it first tries to
loosen the filters, and only stops with a helpful error if that still fails. It
never blindly calls every tool in a fixed sequence.

Usage:
    from agent import run_agent
    from utils.data_loader import get_example_wardrobe

    session = run_agent(
        query="vintage graphic tee under $30, size M",
        wardrobe=get_example_wardrobe(),
    )
    print(session["fit_card"])
    print(session["error"])   # None on success
"""

import re

from tools import search_listings, suggest_outfit, create_fit_card, compare_price


# ── session state ─────────────────────────────────────────────────────────────

def _new_session(query: str, wardrobe: dict) -> dict:
    """
    Initialize and return a fresh session dict for one user interaction.

    The session dict is the single source of truth for the run — it stores the
    original query, parsed parameters, tool results, and any error that caused
    early termination. Each tool reads from and writes to this dict, which is
    how state flows from one tool to the next without the user re-entering it.
    """
    return {
        "query": query,              # original user query
        "parsed": {},                # extracted description / size / max_price
        "search_results": [],        # list of matching listing dicts
        "selected_item": None,       # top result, passed into the next tools
        "price_assessment": None,    # dict from compare_price
        "wardrobe": wardrobe,        # user's wardrobe dict
        "outfit_suggestion": None,   # string returned by suggest_outfit
        "fit_card": None,            # string returned by create_fit_card
        "loosened": [],              # which filters were relaxed on retry, if any
        "error": None,               # set if the interaction ended early
    }


# ── query parsing ─────────────────────────────────────────────────────────────

# Price phrases: "under $30", "below 40", "max $25", "$30", "30 dollars".
_PRICE_CAP_RE = re.compile(
    r"(?:under|below|less than|up to|max|maximum|<)\s*\$?\s*(\d+(?:\.\d+)?)", re.I)
_PRICE_DOLLAR_RE = re.compile(r"\$\s*(\d+(?:\.\d+)?)")
_PRICE_WORD_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:dollars|usd|bucks)", re.I)
# Size phrase: "size M", "sz 8", "size XXS".
_SIZE_RE = re.compile(r"\b(?:size|sz)\s+([a-z0-9/.]+)", re.I)


def _parse_query(query: str) -> dict:
    """
    Extract a search description, optional size, and optional max_price from a
    natural language query using lightweight regex (no LLM call needed — the
    query format is simple and regex is deterministic and free).
    """
    q = (query or "").strip()

    max_price = None
    for pattern in (_PRICE_CAP_RE, _PRICE_DOLLAR_RE, _PRICE_WORD_RE):
        m = pattern.search(q)
        if m:
            max_price = float(m.group(1))
            break

    size = None
    sm = _SIZE_RE.search(q)
    if sm:
        size = sm.group(1).upper()

    # Build the description by stripping the price/size phrases out of the query
    # so they don't pollute keyword scoring.
    desc = q
    desc = _PRICE_CAP_RE.sub(" ", desc)
    desc = _PRICE_DOLLAR_RE.sub(" ", desc)
    desc = _PRICE_WORD_RE.sub(" ", desc)
    desc = _SIZE_RE.sub(" ", desc)
    desc = re.sub(r"\s+", " ", desc).strip()

    return {"description": desc or q, "size": size, "max_price": max_price}


def _no_results_message(parsed: dict) -> str:
    """Build a specific, actionable message for the genuine no-results case."""
    msg = f"I couldn't find any secondhand listings matching “{parsed['description']}”"
    if parsed.get("max_price") is not None:
        msg += f" under ${parsed['max_price']:.0f}"
    if parsed.get("size"):
        msg += f" in size {parsed['size']}"
    msg += (
        ". Try broader terms (e.g. “jacket” instead of “designer ballgown”), "
        "drop the size or price filter, or describe a style such as vintage, "
        "y2k, grunge, or cottagecore."
    )
    return msg


# ── planning loop ─────────────────────────────────────────────────────────────

def run_agent(query: str, wardrobe: dict) -> dict:
    """
    Main agent entry point. Runs the FitFindr planning loop for a single user
    interaction and returns the completed session dict.

    Control flow (conditional, not a fixed pipeline):

        1. Parse the query into description / size / max_price.
        2. search_listings(strict). If empty AND filters were applied, loosen:
             a. drop the size filter and search again;
             b. if still empty, drop the price cap too and search again.
           Record what was relaxed in session["loosened"].
        3. If still empty -> set a specific error and STOP (no downstream tools).
        4. Otherwise select the top result -> session["selected_item"].
        5. compare_price(selected_item) -> session["price_assessment"].
        6. suggest_outfit(selected_item, wardrobe) -> session["outfit_suggestion"].
        7. create_fit_card(outfit, selected_item) -> session["fit_card"].
        8. Return the session.

    Returns:
        The session dict. Check session["error"] first — if it is not None, the
        interaction ended early and the downstream output fields are None.
    """
    session = _new_session(query, wardrobe)

    # Step 1 — parse
    parsed = _parse_query(query)
    session["parsed"] = parsed

    # Step 2 — search, loosening filters only if the strict search finds nothing
    results = search_listings(parsed["description"], parsed["size"], parsed["max_price"])

    if not results and parsed["size"]:
        loosened = search_listings(parsed["description"], None, parsed["max_price"])
        if loosened:
            results = loosened
            session["loosened"].append(f"ignored the size filter ({parsed['size']})")

    if not results and parsed["max_price"] is not None:
        loosened = search_listings(parsed["description"], None, None)
        if loosened:
            results = loosened
            session["loosened"].append(
                f"ignored the price cap (${parsed['max_price']:.0f})")

    session["search_results"] = results

    # Step 3 — genuine no-results: stop with a helpful, specific message
    if not results:
        session["error"] = _no_results_message(parsed)
        return session

    # Step 4 — select the top (most relevant) result and store it in state
    session["selected_item"] = results[0]

    # Step 5 — price check (deterministic, reads the selected item from state)
    session["price_assessment"] = compare_price(session["selected_item"])

    # Step 6 — outfit suggestion (reads the SAME selected item + wardrobe)
    session["outfit_suggestion"] = suggest_outfit(
        session["selected_item"], session["wardrobe"])

    # Step 7 — fit card (reads the outfit from state + the same selected item)
    session["fit_card"] = create_fit_card(
        session["outfit_suggestion"], session["selected_item"])

    # Step 8 — done
    return session


# ── CLI test ──────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    from utils.data_loader import get_example_wardrobe

    def _show(title: str, session: dict) -> None:
        print(f"\n{'=' * 70}\n{title}\n{'=' * 70}")
        if session["parsed"]:
            print(f"Parsed: {session['parsed']}")
        if session["loosened"]:
            print(f"Loosened: {', '.join(session['loosened'])}")
        if session["error"]:
            print(f"\nError → {session['error']}")
            return
        item = session["selected_item"]
        print(f"\nSelected: {item['title']} — ${item['price']:.0f} ({item['platform']})")
        if session["price_assessment"]:
            print(f"Price:    {session['price_assessment']['summary']}")
        print(f"\nOutfit:\n{session['outfit_suggestion']}")
        print(f"\nFit card:\n{session['fit_card']}")

    _show("Happy path — graphic tee, example wardrobe",
          run_agent("looking for a vintage graphic tee under $30",
                    get_example_wardrobe()))

    _show("Adaptive path — impossible size triggers loosening",
          run_agent("graphic tee size XXS",
                    get_example_wardrobe()))

    _show("No-results path — designer ballgown",
          run_agent("designer ballgown size XXS under $5",
                    get_example_wardrobe()))
