# FitFindr 🛍️

FitFindr is a small tool-using agent for secondhand fashion. From one natural-language
query it **searches** mock resale listings, **suggests** outfits that combine the best
match with the user's existing wardrobe, and **writes** a shareable caption ("fit card")
for the look — passing state between those three tools so the user never re-enters
anything.

```
User query → parse → search_listings → suggest_outfit → create_fit_card → UI
```

## Setup

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Create a `.env` file in the repo root (already gitignored):

```
GROQ_API_KEY=your_key_here
```

Free key at [console.groq.com](https://console.groq.com). The LLM tools use
`llama-3.3-70b-versatile`. Without a key, `search_listings` and the planning loop
still run; the two LLM tools return graceful fallback strings instead of crashing.

Run it:

```bash
python app.py          # Gradio UI (default http://localhost:7860)
python agent.py        # CLI: happy path + no-results path
pytest tests/          # tool tests (9 tests, run without an API key)
```

---

## Tool Inventory

The documented signatures match the actual functions in `tools.py`.

### `search_listings(description: str, size: str | None = None, max_price: float | None = None) -> list[dict]`
- **Inputs:** `description` (str) keywords; `size` (str | None) case-insensitive
  filter where `"M"` matches `"S/M"`; `max_price` (float | None) inclusive ceiling.
- **Output:** `list[dict]` of full listings (`id`, `title`, `description`,
  `category`, `style_tags`, `size`, `condition`, `price`, `colors`, `brand`,
  `platform`), sorted best-match first. `[]` when nothing matches.
- **Purpose:** Filter the 40 mock listings by price/size, then rank by keyword
  overlap with the description. Pure Python — deterministic, no LLM.

### `suggest_outfit(new_item: dict, wardrobe: dict) -> str`
- **Inputs:** `new_item` (dict) a listing; `wardrobe` (dict) with an `items` list
  (may be empty).
- **Output:** `str` — 1–2 outfit combinations using named wardrobe pieces, or
  general styling advice when the wardrobe is empty.
- **Purpose:** Turn a candidate item + wardrobe into concrete outfit ideas (LLM).

### `create_fit_card(outfit: str, new_item: dict) -> str`
- **Inputs:** `outfit` (str) the suggestion text; `new_item` (dict) the listing.
- **Output:** `str` — a casual 2–4 sentence social caption naming the item, price,
  and platform once each. Temperature 1.0 so repeated calls vary.
- **Purpose:** Produce a shareable OOTD-style caption for the find (LLM).

---

## How the Planning Loop Works

`run_agent(query, wardrobe)` in `agent.py` runs a conditional loop — it is **not** a
fixed three-call sequence:

1. **Parse** the query (`parse_query`, regex) into `{description, size, max_price}`.
2. **Search.** Call `search_listings`.
   - **If empty *and* a size was given** → retry once with `size=None` (loosen the
     constraint) and record a note explaining what changed.
   - **If still empty** → set `session["error"]` with an actionable message and
     **return early**. `suggest_outfit` is *never* called on empty input.
3. **Select** `results[0]` as `selected_item`.
4. **Suggest** an outfit from `selected_item` + `wardrobe`.
5. **Create** a fit card from the suggestion + `selected_item`.
6. **Return** the session.

So an impossible query exits after step 2 with `fit_card == None`; a too-strict
size triggers the retry branch; a normal query runs all three tools.

---

## State Management

One `session` dict (built by `_new_session`) is the single source of truth and is
mutated in place as the loop runs. Keys: `query`, `parsed`, `search_results`,
`selected_item`, `wardrobe`, `outfit_suggestion`, `fit_card`, `notes`, `error`.

The item from `search_listings` flows into `suggest_outfit` and `create_fit_card`
as the **same object** — verified at runtime:

```python
session["selected_item"] is session["search_results"][0]   # → True
```

The user never re-enters the item between steps. `app.py` reads the finished
session and maps `selected_item`, `outfit_suggestion`, and `fit_card` to the three
UI panels (showing `error`/`notes` when present).

---

## Error Handling (per tool)

| Tool | Failure mode | Strategy |
|------|--------------|----------|
| `search_listings` | No matches | Returns `[]` (never raises). The loop retries without the size filter, then — if still empty — returns a specific "try this instead" message. |
| `suggest_outfit` | Empty wardrobe / LLM unreachable | Empty wardrobe → general styling advice. Any API error is caught → short fallback string. Always non-empty, never raises. |
| `create_fit_card` | Missing/empty outfit | Returns a descriptive message before any LLM call. API errors caught → fallback caption. Never raises. |

**Concrete example from testing.** Running the deliberate no-results query through
the full agent (`run_agent("designer ballgown size XXS under $5", …)`) produced:

```
Error message: No listings matched 'designer ballgown' under $5. Try removing the
price cap, using broader keywords (e.g. 'tee' instead of 'vintage band tee'), or a
different style.
fit_card is None: True
```

`fit_card` stays `None` and `suggest_outfit`/`create_fit_card` are never reached —
exactly the early-exit branch. Triggering `create_fit_card("", item)` directly
returned `"I can't write a fit card yet — there's no outfit to describe. Try getting
an outfit suggestion first."` instead of raising.

---

## Spec Reflection

**One way the spec helped:** The spec's worked example (the vintage-tee
interaction) pinned down the exact tool signatures and the order of state flow
— item → outfit → caption. Designing the `session` dict around those named
hand-offs made state passing obvious and gave the tests something concrete to
assert (`selected_item is search_results[0]`).

**One way the implementation diverged and why:** The spec frames the three tools
as a sequence. I added a **retry-with-fallback** branch (the "loosen the size
filter and retry" stretch feature) *before* the early-exit, because a strict size
token is the most common reason a real query finds nothing — retrying once and
telling the user what was loosened is less frustrating than an immediate dead end.
This keeps the loop genuinely conditional rather than linear.

---

## AI Usage

**Instance 1 — implementing the tools from the spec.** I gave the AI each tool's
planning.md block (inputs, return type, failure mode) and asked it to implement
the functions in `tools.py` using `load_listings()`. I **overrode** its first
`search_listings` draft, which scored only against `title`/`description`: I widened
the keyword haystack to include `style_tags`, `category`, `colors`, and `brand`,
and added stopword stripping so filler words like "looking"/"for" don't inflate
scores. I also changed the LLM tools to **catch all exceptions and return a
fallback string** rather than assuming a key is always present.

**Instance 2 — the planning loop.** I gave the AI the Planning Loop section and the
ASCII architecture diagram and asked it to implement `run_agent()`. The first
version called all three tools unconditionally; I **revised** it to return early on
empty results (so `suggest_outfit` never gets empty input) and to add the
size-loosening retry branch with a `notes` trail. I verified the result by running
both the happy path and the no-results path and confirming object identity for the
passed-through item.
