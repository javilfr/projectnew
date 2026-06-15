# FitFindr — planning.md

> The spec below was written before the implementation and used to direct the AI
> tooling that generated `tools.py` and `agent.py`. It is the source of truth for
> the tool interfaces, the planning loop, and the error handling.

---

## Tools

FitFindr uses **three required tools** plus **one additional tool** (`compare_price`).

### Tool 1: search_listings

**What it does:**
Searches the 40-item mock listings dataset and returns the items that best match a
free-text description, optionally constrained by size and a price ceiling. Pure
data logic — no LLM call.

**Input parameters:**
- `description` (str): Keywords describing the wanted item, e.g. `"vintage graphic tee"`.
- `size` (str | None): Size to filter by (e.g. `"M"`); `None` skips size filtering. Matching is token-based and case-insensitive (`"M"` matches `"S/M"`, never `"US 8"`).
- `max_price` (float | None): Inclusive price ceiling; `None` skips price filtering.

**What it returns:**
A `list[dict]` of matching listings, **sorted by relevance (best match first)**. Each
dict has: `id`, `title`, `description`, `category`, `style_tags` (list), `size`,
`condition`, `price` (float), `colors` (list), `brand`, `platform`. Relevance =
keyword overlap with `description`, weighting style-tag hits (×3) over plain-text
hits (×1).

**What happens if it fails or returns nothing:**
Returns an empty list `[]` (never raises). The agent treats `[]` as the trigger to
loosen its filters and, if still empty, to stop with a specific error message.

---

### Tool 2: suggest_outfit

**What it does:**
Asks Llama-3.3-70b (via Groq) to style 1–2 complete outfits around the chosen item,
using the user's actual wardrobe when one exists.

**Input parameters:**
- `new_item` (dict): The listing the user is considering (the top `search_listings` result).
- `wardrobe` (dict): A wardrobe dict with an `items` key (a list of wardrobe-item dicts). May be empty.

**What it returns:**
A non-empty `str` of outfit suggestions. With a wardrobe, it names specific pieces
from it; with an empty wardrobe, it gives general styling advice for the item.

**What happens if it fails or returns nothing:**
The empty-wardrobe case is normal and handled (general advice, no crash). If the
Groq API is unavailable (missing key / network / API error), it returns a
deterministic rule-based suggestion built from the wardrobe categories rather than
raising — so the agent always gets a usable string.

---

### Tool 3: create_fit_card

**What it does:**
Turns an outfit suggestion into a short, shareable, social-media caption for the
thrifted find (higher LLM temperature so captions vary).

**Input parameters:**
- `outfit` (str): The outfit suggestion string from `suggest_outfit()`.
- `new_item` (dict): The listing dict, used for the item name, price, and platform.

**What it returns:**
A `str` of 2–4 sentences usable as an Instagram/TikTok caption, mentioning the item
name, price, and platform, ending with a few hashtags.

**What happens if it fails or returns nothing:**
If `outfit` is empty or whitespace-only, it returns a **descriptive error string**
("Couldn't create a fit card: no outfit suggestion was provided…") instead of
raising. If the Groq API is unavailable, it falls back to a templated caption.

---

### Additional Tool: compare_price

**What it does:**
Assesses whether the selected item is well priced by comparing it to all
same-category listings in the dataset. Pure data logic — no LLM call.

**Input parameters:**
- `new_item` (dict): The listing to assess.
- `listings` (list[dict] | None): Items to compare against; defaults to the full dataset.

**What it returns:**
A `dict` with `verdict` (`"great deal"` | `"fair price"` | `"priced high"` |
`"unknown"`), `price`, `category`, `median`, `min`, `max`, `sample_size`, and a
human-readable `summary` string.

**What happens if it fails or returns nothing:**
If there are no comparable listings, `verdict` is `"unknown"` with an explanatory
`summary`. Never raises.

---

## Planning Loop

**How does the agent decide which tool to call next?**

The loop (`run_agent` in `agent.py`) is **conditional**, not a fixed pipeline. It
inspects state after each step:

1. **Parse** the query into `description` / `size` / `max_price` (regex).
2. **Search** with the strict filters.
3. **Branch on the search result:**
   - **Empty + a size was given →** retry without the size filter; record
     `"ignored the size filter"`.
   - **Still empty + a price cap was given →** retry without the price cap too;
     record `"ignored the price cap"`.
   - **Still empty →** set a specific `error` and **return immediately** — the
     downstream tools are *not* called.
   - **Non-empty →** continue.
4. **Select** the top (most relevant) result into state.
5. **compare_price** → **suggest_outfit** → **create_fit_card**, each reading the
   prior result from the session.

The agent is "done" when it has a fit card, or earlier if the search truly fails.
Because of step 3, a query that needs loosening follows a visibly different path
than a happy-path query, and a no-results query exercises only one tool.

---

## State Management

**How does information from one tool get passed to the next?**

A single `session` dict (created by `_new_session`) is the source of truth for one
interaction. Each step writes its output into the session, and the next step reads
its input from the session — the user never re-enters anything.

| Key | Written by | Read by |
|-----|-----------|---------|
| `parsed` | query parser | `search_listings` |
| `search_results` | `search_listings` | selection / loosening logic |
| `selected_item` | selection (`results[0]`) | `compare_price`, `suggest_outfit`, `create_fit_card` |
| `price_assessment` | `compare_price` | UI panel |
| `outfit_suggestion` | `suggest_outfit` | `create_fit_card`, UI panel |
| `fit_card` | `create_fit_card` | UI panel |
| `loosened` | loosening logic | UI / CLI (transparency) |
| `error` | no-results branch | UI (early exit) |

The critical hand-off: `session["selected_item"] = results[0]` is set once and the
**same dict object** is passed into `suggest_outfit` and `create_fit_card`, so the
item the user searched for is exactly the item that gets styled and captioned.

---

## Error Handling

| Tool | Failure mode | Agent response |
|------|-------------|----------------|
| `search_listings` | No results match the query | Returns `[]`. The loop first retries with loosened filters; if still empty, it stops and returns a specific, actionable message naming the query/size/price and suggesting broader terms. Downstream tools are skipped. |
| `suggest_outfit` | Wardrobe is empty (or API unavailable) | Empty wardrobe → general styling advice for the item. API/key/network error → deterministic rule-based suggestion from wardrobe categories. Always returns a non-empty string. |
| `create_fit_card` | Outfit input is missing or incomplete | Returns a descriptive error string telling the user to run `suggest_outfit` first. API error → templated fallback caption. Never raises. |

---

## Architecture

```
                ┌──────────────────────────────────────────────┐
   user query   │                 run_agent()                  │
  ───────────►  │              (the planning loop)             │
 "vintage tee   │                                              │
  under $30"    │   ┌────────────┐                             │
                │   │ parse query│  description / size / price │
                │   └─────┬──────┘                             │
                │         ▼                                    │
                │   ┌───────────────┐   empty?  ┌───────────┐  │
                │   │search_listings│──────────►│ loosen?   │  │
                │   └─────┬─────────┘   yes      │ drop size │  │
                │         │ no (hits)            │ drop price│  │
                │         │                  ┌───┴───────────┘  │
                │         │            still empty → error ─────┼──► panel 1
                │         ▼                                    │   (stop)
                │   selected_item = results[0]                 │
                │         │                                    │
                │         ├──► compare_price ──► price_assessment ─► panel 1
                │         │                                    │
                │         ├──► suggest_outfit(item, wardrobe) ─► panel 2
                │         │            │                       │
                │         │            ▼ outfit_suggestion     │
                │         └──► create_fit_card(outfit, item) ──► panel 3
                │                                              │
                │   ▲ every step reads/writes the SAME session dict (state)
                └───┼──────────────────────────────────────────┘
                    │
              session = {query, parsed, search_results, selected_item,
                         price_assessment, outfit_suggestion, fit_card,
                         loosened, error, wardrobe}
```

Control flow branches at the search step (loosen / stop / continue). Data flows
through the shared `session` dict; `app.py` maps the final session onto three
Gradio output panels.

---

## AI Tool Plan

**Tool used:** Claude Code (Anthropic).

**Milestone 3 — Individual tool implementations:**
I gave Claude Code the **Tools** section above — for each tool its exact inputs
(name + type), return value, and failure behavior — and asked it to implement the
stubs in `tools.py` using `load_listings()` from `utils/data_loader.py` for data
access and the Groq client for the generative tools. I verified the output against
the spec by running the three `pytest` cases in `tests/test_tools.py`
(`test_search_returns_results`, `test_search_empty_results`, `test_search_price_filter`)
plus the Milestone 5 failure commands, before trusting it.

**Milestone 4 — Planning loop and state management:**
I gave Claude Code the **Planning Loop**, **State Management**, and **Architecture**
sections and asked it to implement `run_agent()` so that it (a) parses the query,
(b) branches on an empty search result, and (c) threads `session["selected_item"]`
through the remaining tools. I verified by running `python agent.py` and confirming
three distinct paths: happy path, a loosened-filter path, and an early-exit
no-results path.

---

## A Complete Interaction (Step by Step)

**Example user query:** "I'm looking for a vintage graphic tee under $30. I mostly
wear baggy jeans and chunky sneakers. What's out there and how would I style it?"

**Step 1 — Parse.** The parser extracts `description="vintage graphic tee"`,
`size=None`, `max_price=30.0` and stores them in `session["parsed"]`.

**Step 2 — search_listings("vintage graphic tee", None, 30.0).** Scores every
listing by keyword overlap. The **Y2K Baby Tee — Butterfly Print** ($18, depop)
scores highest (matches `vintage`, `graphic tee`). Results are stored in
`session["search_results"]`; the list is non-empty, so the loop continues (no
loosening needed).

**Step 3 — Select.** `session["selected_item"] = results[0]` — the Y2K Baby Tee.

**Step 4 — compare_price(Y2K Baby Tee).** Compares $18 to other `tops` (median
$22) → verdict **"great deal"**; stored in `session["price_assessment"]`.

**Step 5 — suggest_outfit(Y2K Baby Tee, wardrobe).** The LLM pairs the tee with the
user's **baggy straight-leg jeans** and **chunky white sneakers**, adds the denim
jacket as a layer; stored in `session["outfit_suggestion"]`.

**Step 6 — create_fit_card(outfit, Y2K Baby Tee).** The LLM turns that outfit into
a caption naming the tee, "$18", and "depop"; stored in `session["fit_card"]`.

**Final output to user:** three panels — (1) the listing + "great deal" price check,
(2) the outfit built from their own wardrobe, (3) a ready-to-post fit card — all
from the single original query, with no re-entry.
