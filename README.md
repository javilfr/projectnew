# FitFindr 🛍️

FitFindr is a Python AI agent that helps you shop secondhand. Describe what you
want in plain language and it (1) searches a mock listings dataset, (2) price-checks
the best find against comparable items, (3) styles a complete outfit around it using
your wardrobe, and (4) writes a ready-to-post "fit card" caption — all from one query,
with no re-entry between steps.

The generative steps run on **Groq's `llama-3.3-70b-versatile`**.

---

## Setup

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Add a Groq API key (free at [console.groq.com](https://console.groq.com)) to a
`.env` file in the project root (`.env` is git-ignored; see `.env.example`):

```
GROQ_API_KEY=your_key_here
```

> Without a key the tools still run: the two LLM tools fall back to deterministic,
> rule-based output so nothing crashes — but set a key for real AI styling.

## Run

```bash
python app.py            # Gradio web UI (open the localhost URL it prints)
python agent.py          # CLI demo: happy path, loosened path, no-results path
pytest tests/            # unit tests for the tools
```

---

## Tool Inventory

| Tool | Inputs (name: type) | Returns | Purpose |
|------|--------------------|---------|---------|
| **`search_listings`** | `description: str`, `size: str \| None`, `max_price: float \| None` | `list[dict]` of listings sorted best-match-first (each dict: `id, title, description, category, style_tags, size, condition, price, colors, brand, platform`); `[]` if nothing matches | Find secondhand items matching the user's words, size, and budget |
| **`suggest_outfit`** | `new_item: dict`, `wardrobe: dict` (has `items` list) | `str` — 1–2 styled outfits, naming real wardrobe pieces when present | Style a complete look around the found item |
| **`create_fit_card`** | `outfit: str`, `new_item: dict` | `str` — a 2–4 sentence social caption (item name, price, platform, hashtags) | Turn the outfit into a shareable post |
| **`compare_price`** *(extra)* | `new_item: dict`, `listings: list[dict] \| None` | `dict` — `verdict`, `price`, `category`, `median`, `min`, `max`, `sample_size`, `summary` | Judge whether the find is well priced vs comparable listings |

All four are called within a single interaction by `run_agent()` (see `agent.py`).

---

## Planning Loop Logic

`run_agent(query, wardrobe)` in `agent.py` is **conditional** — it checks state
after each step instead of calling every tool in a fixed order:

1. **Parse** the query → `description`, `size`, `max_price` (regex, no LLM).
2. **Call `search_listings`** with the strict filters and inspect the result:
   - **Results found →** proceed to step 3.
   - **No results, and a size was given →** retry without the size filter.
   - **Still none, and a price cap was given →** retry without the price cap.
   - **Still none →** stop. Return a **specific, actionable** error (it names the
     query, size, and price and suggests broader terms). **The outfit and fit-card
     tools are never called** in this branch.
3. **Select** `results[0]` (the most relevant) as `selected_item`.
4. **`compare_price` → `suggest_outfit` → `create_fit_card`**, in order, each
   reading the previous result from the session.

**What it checks and what triggers each decision:** the decision variable is *the
length of the search result list*. An empty list triggers loosening; a list that is
still empty after loosening triggers the early-exit error; a non-empty list triggers
the downstream styling tools. Because of this, "vintage graphic tee size XXS" (no XXS
in stock) follows a **different path** — loosen, note it to the user, then style the
loosened result — than the happy-path "vintage graphic tee under $30", and "designer
ballgown size XXS under $5" calls **only** `search_listings`.

### What happens specifically when `search_listings` returns no results

The loop does **not** immediately give up. It first re-runs the search with the size
filter removed, then (if needed) with the price cap removed, recording each relaxation
in `session["loosened"]` so the UI can tell the user "No exact match, so I broadened
the search: ignored the size filter (XXS)." Only if *no* relaxation finds anything
does it set `session["error"]` to a message like:

> I couldn't find any secondhand listings matching "designer ballgown" under $5 in
> size XXS. Try broader terms (e.g. "jacket" instead of "designer ballgown"), drop
> the size or price filter, or describe a style such as vintage, y2k, grunge, or
> cottagecore.

…and returns without calling the styling tools.

---

## State Management

All state for one interaction lives in a single **`session` dict** (`_new_session`).
Each tool writes its output into the session; the next tool reads its input from the
session, so **the user never re-enters anything**.

- After search + selection: `session["selected_item"] = results[0]`.
- That **same dict object** is passed into `suggest_outfit(session["selected_item"], …)`
  and then into `create_fit_card(…, session["selected_item"])`.
- `suggest_outfit`'s return is stored as `session["outfit_suggestion"]` and passed
  straight into `create_fit_card` as its `outfit` argument.

So the item the user searched for is exactly the item that gets price-checked,
styled, and captioned — Tool 1 → Tool 2 → Tool 3 hand-offs happen through the
session, not through repeated user input. `app.py` reads the finished session and
maps `selected_item` + `price_assessment` → panel 1, `outfit_suggestion` → panel 2,
`fit_card` → panel 3.

What is stored, and when:

| When | Key set |
|------|---------|
| start | `query`, `wardrobe` |
| after parsing | `parsed` |
| after search (+ any loosening) | `search_results`, `loosened` |
| after selection | `selected_item` |
| after price check | `price_assessment` |
| after styling | `outfit_suggestion` |
| after captioning | `fit_card` |
| on no-results | `error` (and an early return) |

---

## Error Handling

Each tool has a defined failure mode, verified by the Milestone 5 commands.

| Tool | Failure mode | What the agent does | Verified output |
|------|-------------|---------------------|-----------------|
| `search_listings` | No match | Returns `[]`; loop loosens filters, else returns a specific error and stops | `search_listings('designer ballgown', size='XXS', max_price=5)` → `[]` |
| `suggest_outfit` | Empty wardrobe (or API down) | Returns general styling advice (empty wardrobe) / rule-based suggestion (API down) — always a non-empty string, never raises | `suggest_outfit(item, get_empty_wardrobe())` → "Make the Y2K Baby Tee … the star: ground it with neutral basics …" |
| `create_fit_card` | Empty/whitespace `outfit` | Returns a descriptive error string telling the user to run `suggest_outfit` first; never raises | `create_fit_card('', item)` → "⚠️ Couldn't create a fit card: no outfit suggestion was provided. Run suggest_outfit() first …" |

**Concrete example (deliberately triggered failure).** Submitting *"designer ballgown
size XXS under $5"* triggers a real no-results failure. The agent loosens the size and
price filters, finds the dataset still has nothing matching "designer ballgown", and
responds with the specific, actionable message above — telling the user **what failed**
("no listings matching 'designer ballgown' under $5 in size XXS") and **what to try
next** (broader terms / drop a filter / name a style) — instead of crashing or
returning an empty panel.

---

## Spec Reflection

**One way the spec helped.** Writing the exact tool interfaces in `planning.md` first
(parameter names + types, return shape, and failure behavior) meant the
implementation and the tests were written against the same contract — the three
`pytest` cases and the Milestone 5 failure commands passed on the first real run
because "returns `[]` on no match" and "empty outfit → error string" were pinned down
before any code existed.

**One divergence and why.** The spec implies a straight `search → suggest → fit_card`
sequence. While testing I found that a no-match search shouldn't dead-end the user, so
I added a **retry-with-loosening** branch (drop the size filter, then the price cap,
recording each relaxation for transparency) ahead of the hard error. I also added a
fourth tool, **`compare_price`**, to give the find a "great deal / fair / priced high"
verdict from comparable listings. Both go beyond the minimal spec but serve its intent
— a helpful, non-crashing agent.

---

## AI Usage

**Building `tools.py` with Claude Code.** I directed Claude Code with the **Tools**
section of `planning.md` — each tool's exact inputs (names + types), return value, and
failure behavior — and told it to implement the three stubs using `load_listings()`
from `utils/data_loader.py` for data access and the Groq client (`llama-3.3-70b-versatile`)
for the generative tools. I specified the scoring approach for `search_listings`
(keyword overlap, style-tag hits weighted higher) and the graceful-fallback contract
for the LLM tools. **What I reviewed and overrode:** the first `search_listings`
treated any item whose size string contained "oversized" as matching *every* requested
size, so a search for size **XXS** wrongly returned `XL (oversized)` items. I corrected
`_size_matches` to keep only genuinely size-agnostic markers ("one size", "adjustable",
"fits most") as universal matches, so an XL-oversized piece is still an XL. I also had
it add deterministic fallbacks so the tools return usable strings when no API key is
present.

**Writing `tests/test_tools.py` with Claude Code.** I gave Claude Code the three
required `pytest` cases verbatim from the project brief and asked it to (a) keep them
exactly and (b) add coverage for the documented failure modes without ever calling the
Groq API, so the suite runs offline and fast. **What I reviewed and revised:** I had it
make the generative-tool tests hermetic by `monkeypatch`-ing `tools._get_groq_client`
to force the offline fallback path (rather than hitting the network or depending on a
key), and I added assertions that `create_fit_card("")` returns an error string and
that `compare_price` returns a verdict with reasoning. I ran `pytest tests/` (11 passed)
and the Milestone 5 commands to confirm the behavior matched the spec before committing.
