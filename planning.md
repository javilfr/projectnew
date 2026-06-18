# FitFindr — planning.md

> Spec written before implementation. Updated before adding the retry-with-fallback stretch feature.

FitFindr helps a thrift shopper in one pass: it **searches** the mock secondhand
listings for what they describe, **suggests** outfits that combine the best match
with pieces already in their wardrobe, and **writes** a shareable caption for the
look. `search_listings` is triggered first from the user's query; its top result
triggers `suggest_outfit`; that suggestion triggers `create_fit_card`. If the
search returns nothing, the agent loosens the size filter and retries once — and
if it still finds nothing, it stops with an actionable message instead of calling
the outfit tool on empty input.

---

## Tools

### Tool 1: search_listings

**What it does:** Filters the 40 mock listings by an optional price cap and size,
then ranks the survivors by keyword overlap with the user's description. Pure
Python — no LLM — so it is deterministic and testable offline.

**Input parameters:**
- `description` (str): free-text keywords, e.g. `"vintage graphic tee"`.
- `size` (str | None): size to filter by; case-insensitive, matches tokens or
  substrings so `"M"` matches `"S/M"`. `None` skips size filtering.
- `max_price` (float | None): inclusive price ceiling. `None` skips price filtering.

**What it returns:** `list[dict]`, sorted best-match first. Each dict is a full
listing: `id`, `title`, `description`, `category`, `style_tags` (list),
`size`, `condition`, `price` (float), `colors` (list), `brand`, `platform`.

**What happens if it fails or returns nothing:** Returns an empty list `[]` —
never raises. The planning loop decides what to do (retry, then error).

---

### Tool 2: suggest_outfit

**What it does:** Asks the LLM to combine the chosen item with named pieces from
the user's wardrobe into 1–2 complete outfits. With an empty wardrobe it instead
returns general styling advice for the item.

**Input parameters:**
- `new_item` (dict): a listing dict (the candidate purchase).
- `wardrobe` (dict): a wardrobe dict with an `items` key (list of item dicts);
  may be empty.

**What it returns:** A non-empty `str` of outfit suggestions (or general advice
when the wardrobe is empty).

**What happens if it fails or returns nothing:** Empty wardrobe → general advice
branch. Missing item → a plain message string. Any LLM/API error is caught and a
short fallback styling string is returned. Never raises, never returns `""`.

---

### Tool 3: create_fit_card

**What it does:** Generates a casual 2–4 sentence social caption for the look,
mentioning the item name, price, and platform once each. Uses temperature 1.0 so
repeated calls on the same input vary.

**Input parameters:**
- `outfit` (str): the suggestion text from `suggest_outfit()`.
- `new_item` (dict): the listing dict for the thrifted item.

**What it returns:** A `str` caption.

**What happens if it fails or returns nothing:** Empty/whitespace `outfit` →
descriptive error string (returned before any LLM call). Any LLM/API error is
caught and a short fallback caption string is returned. Never raises.

---

### Additional Tools

None as separate functions. The **retry-with-fallback** stretch feature is
implemented inside the planning loop (it re-calls `search_listings` with a
loosened size filter) rather than as a fourth tool.

---

## Planning Loop

The loop in `run_agent()` makes each decision conditional on the previous result:

1. **Parse** the query with `parse_query()` (regex, no LLM) into
   `{description, size, max_price}`; store in `session["parsed"]`.
2. **Search:** call `search_listings(description, size, max_price)`.
   - If results are empty **and** a `size` filter was applied → append a note and
     **retry** `search_listings` with `size=None` (fallback: loosen constraints).
   - If results are **still empty** → set `session["error"]` to a specific,
     actionable message and **return early**. `suggest_outfit` is *not* called.
3. **Select:** `session["selected_item"] = results[0]` (top relevance).
4. **Suggest:** call `suggest_outfit(selected_item, wardrobe)` → `outfit_suggestion`.
5. **Card:** call `create_fit_card(outfit_suggestion, selected_item)` → `fit_card`.
6. **Return** the session.

Behavior differs by input: an impossible query returns after step 2 with
`fit_card == None`; a too-strict size triggers the retry branch; a normal query
runs all three tools.

---

## State Management

A single `session` dict (created by `_new_session()`) is the source of truth for
one interaction. It is created at step 1 and mutated in place as the loop runs:

| Key | Set when | Used by |
|-----|----------|---------|
| `query` | init | parsing |
| `parsed` | step 1 | search |
| `search_results` | step 2 | selection |
| `selected_item` | step 3 | `suggest_outfit`, `create_fit_card` |
| `wardrobe` | init | `suggest_outfit` |
| `outfit_suggestion` | step 4 | `create_fit_card` |
| `fit_card` | step 5 | UI output |
| `notes` | retry branch | UI ("we loosened the size") |
| `error` | early exit | UI |

The item found by `search_listings` flows into `suggest_outfit` as the **same
dict object** (verified: `session["selected_item"] is session["search_results"][0]`)
— the user never re-enters it. `app.py` reads the finished session and maps it to
the three output panels.

---

## Error Handling

| Tool | Failure mode | Agent response |
|------|-------------|----------------|
| search_listings | No results match the query | Loop retries once without the size filter; if still empty, sets `session["error"]` telling the user to drop the price cap / broaden keywords, and returns before calling other tools. |
| suggest_outfit | Wardrobe is empty (or LLM unreachable) | Empty wardrobe → general styling advice. LLM/API error → caught, returns a short fallback styling string. Always a non-empty string. |
| create_fit_card | Outfit input missing/incomplete | Empty/whitespace outfit → returns a descriptive message ("there's no outfit to describe…") before any LLM call. LLM error → caught fallback caption. |

---

## Architecture

```
User query
    │
    ▼
parse_query()  ──►  session["parsed"] = {description, size, max_price}
    │
    ▼
Planning Loop ─────────────────────────────────────────────────────┐
    │                                                               │
    ├─► search_listings(description, size, max_price)               │
    │       │ results==[] AND size set                              │
    │       ├──► retry search_listings(size=None)  (note logged)    │
    │       │                                                       │
    │       │ results==[]  (still)                                  │
    │       ├──► [ERROR] session["error"]="No listings…" → return ──┤
    │       │                                                       │
    │       │ results=[item, ...]                                   │
    │       ▼                                                       │
    │   session["selected_item"] = results[0]                       │
    │       │                                                       │
    ├─► suggest_outfit(selected_item, wardrobe)                     │
    │       │   (empty wardrobe → general advice; error → fallback) │
    │       ▼                                                       │
    │   session["outfit_suggestion"] = "..."                        │
    │       │                                                       │
    └─► create_fit_card(outfit_suggestion, selected_item)           │
            │   (empty outfit → message; error → fallback)          │
            ▼                                                       │
        session["fit_card"] = "..."                   error path ───┘
            │                                         returns here
            ▼
        Return session  ──►  app.py maps to 3 UI panels
```

---

## AI Tool Plan

**Milestone 3 — Individual tool implementations:** Give Claude each tool's block
above (inputs, return, failure mode) one at a time and ask it to implement the
function in `tools.py` using `load_listings()` from the data loader. Before
trusting `search_listings`, verify it filters by all three params and returns
`[]` (not an exception) on no match; test 3 queries. For the LLM tools, verify
the empty-wardrobe and empty-outfit guards exist and that errors are caught.

**Milestone 4 — Planning loop and state management:** Give Claude the Planning
Loop section, the Architecture diagram, and the State Management table, and ask
it to implement `run_agent()`. Review that it branches on the search result,
stores values in the session dict, and does not call all three tools
unconditionally. Verify `selected_item is search_results[0]`.

---

## A Complete Interaction (Step by Step)

**Example user query:** "I'm looking for a vintage graphic tee under $30. I mostly
wear baggy jeans and chunky sneakers. What's out there and how would I style it?"

**Step 1 — parse:** `parse_query` → `{description: "vintage graphic tee … baggy
jeans and chunky sneakers", size: None, max_price: 30.0}`.

**Step 2 — search:** `search_listings(description, None, 30.0)` returns matching
tees under $30, ranked by keyword overlap; the top is stored as `selected_item`
(e.g. "Y2K Baby Tee — Butterfly Print, $18, depop").

**Step 3 — suggest:** `suggest_outfit(selected_item, wardrobe)` pairs the tee with
named wardrobe pieces (e.g. baggy jeans + chunky sneakers) into 1–2 outfits.

**Step 4 — card:** `create_fit_card(outfit_suggestion, selected_item)` writes a
caption naming the item, $18, and depop once each.

**Final output to user:** Three panels — the listing details, the outfit idea,
and the shareable fit card.
