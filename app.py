"""
app.py

Gradio interface for FitFindr. The layout and wiring are already set up —
your job is to fill in handle_query() so it calls run_agent() and maps
the session results to the three output panels.

Run with:
    python app.py

Then open the localhost URL shown in your terminal (usually http://localhost:7860,
but check your terminal — the port may differ).
"""

import gradio as gr

from agent import run_agent
from utils.data_loader import get_example_wardrobe, get_empty_wardrobe


# ── query handler ─────────────────────────────────────────────────────────────

def _format_listing_panel(item: dict, price_assessment: dict | None,
                          loosened: list[str]) -> str:
    """Render the selected listing (plus price check / loosening note) as text."""
    lines = []
    if loosened:
        lines.append("ℹ️ No exact match, so I broadened the search: "
                     + "; ".join(loosened) + ".\n")

    lines.append(item["title"])
    lines.append(f"${item['price']:.0f} · {item['platform']} · "
                 f"size {item['size']} · {item['condition']} condition")
    if item.get("brand"):
        lines.append(f"Brand: {item['brand']}")
    lines.append(f"Style: {', '.join(item.get('style_tags', []))}")
    lines.append(f"Colors: {', '.join(item.get('colors', []))}")
    lines.append("")
    lines.append(item.get("description", ""))

    if price_assessment and price_assessment.get("verdict") != "unknown":
        lines.append("")
        lines.append(f"💰 Price check: {price_assessment['summary']}")

    return "\n".join(lines)


def handle_query(user_query: str, wardrobe_choice: str) -> tuple[str, str, str]:
    """
    Called by Gradio when the user submits a query.

    Args:
        user_query:      The text the user typed into the search box.
        wardrobe_choice: Either "Example wardrobe" or "Empty wardrobe (new user)".

    Returns:
        A tuple of three strings (listing_text, outfit_suggestion, fit_card),
        one per output panel. On any agent error the message goes in the first
        panel and the other two are blank.
    """
    # 1. Guard against an empty query.
    if not user_query or not user_query.strip():
        return ("Please describe what you're looking for — e.g. "
                "“vintage graphic tee under $30, size M”.", "", "")

    # 2. Select the wardrobe based on the radio choice.
    wardrobe = (get_example_wardrobe() if wardrobe_choice == "Example wardrobe"
                else get_empty_wardrobe())

    # 3. Run the planning loop.
    session = run_agent(user_query, wardrobe)

    # 4. Early-exit error (e.g. no listings found) → first panel only.
    if session.get("error"):
        return (f"⚠️ {session['error']}", "", "")

    # 5. Map the session state to the three panels.
    listing_text = _format_listing_panel(
        session["selected_item"],
        session.get("price_assessment"),
        session.get("loosened", []),
    )
    return (
        listing_text,
        session.get("outfit_suggestion") or "",
        session.get("fit_card") or "",
    )


# ── interface ─────────────────────────────────────────────────────────────────

EXAMPLE_QUERIES = [
    "vintage graphic tee under $30",
    "90s track jacket in size M",
    "flowy midi skirt under $40",
    "black combat boots size 8",
    "designer ballgown size XXS under $5",   # deliberate no-results test
]

def build_interface():
    with gr.Blocks(title="FitFindr") as demo:
        gr.Markdown("""
# FitFindr 🛍️
Find secondhand pieces and get outfit ideas based on your wardrobe.
Describe what you're looking for — include size and price if you want to filter.
        """)

        with gr.Row():
            query_input = gr.Textbox(
                label="What are you looking for?",
                placeholder="e.g. vintage graphic tee under $30, size M",
                lines=2,
                scale=3,
            )
            wardrobe_choice = gr.Radio(
                choices=["Example wardrobe", "Empty wardrobe (new user)"],
                value="Example wardrobe",
                label="Wardrobe",
                scale=1,
            )

        submit_btn = gr.Button("Find it", variant="primary")

        with gr.Row():
            listing_output = gr.Textbox(
                label="🛍️ Top listing found",
                lines=8,
                interactive=False,
            )
            outfit_output = gr.Textbox(
                label="👗 Outfit idea",
                lines=8,
                interactive=False,
            )
            fitcard_output = gr.Textbox(
                label="✨ Your fit card",
                lines=8,
                interactive=False,
            )

        gr.Examples(
            examples=[[q, "Example wardrobe"] for q in EXAMPLE_QUERIES],
            inputs=[query_input, wardrobe_choice],
            label="Try these queries",
        )

        submit_btn.click(
            fn=handle_query,
            inputs=[query_input, wardrobe_choice],
            outputs=[listing_output, outfit_output, fitcard_output],
        )
        query_input.submit(
            fn=handle_query,
            inputs=[query_input, wardrobe_choice],
            outputs=[listing_output, outfit_output, fitcard_output],
        )

    return demo


if __name__ == "__main__":
    demo = build_interface()
    demo.launch()
