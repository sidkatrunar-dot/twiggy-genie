# Twiggy Genie

Order food by chat, safely. Three pieces in one service: the Twiggy commerce API, the Twiggy MCP server at `/mcp`,
and Genie, a web agent that uses the same MCP tools. Design and trade-offs: [ARCHITECTURE.md](ARCHITECTURE.md).

- **Live link:** https://twiggy-genie-zydl.onrender.com (free hosting: after a quiet spell the first visit can take a minute)
- **Test login:** `demo@twiggy.test` / `genie-demo-2026` (vegetarian, peanut allergy, Bengaluru)

## Run it locally

Needs Python 3.10 to 3.14 (tested on 3.13). Python 3.15 does not work yet: `pydantic-core` has no build for it.

On Windows you can double-click `start.bat`. Or run the steps yourself:

```
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt
copy .env.example .env            # macOS/Linux: cp .env.example .env
python -m app
```

Open http://localhost:8000. Add an LLM key to `.env` for the full agent; without one, Genie uses a rule-based planner.

Tests: `python -m pytest -q`

## Get a test token

```
curl -X POST https://twiggy-genie-zydl.onrender.com/api/eval/token -H "Content-Type: application/json" \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

This returns `{"token": "..."}` for a fresh user. Signed-in users can also press **Connect an assistant** in the app.

## Use the MCP server

Endpoint `/mcp`, Streamable HTTP, header `Authorization: Bearer <token>`.

- **MCP Inspector:** `npx @modelcontextprotocol/inspector`, choose Streamable HTTP, enter the URL and the header.
- **Cursor:** in `mcp.json`: `{"mcpServers":{"twiggy":{"url":"https://twiggy-genie-zydl.onrender.com/mcp","headers":{"Authorization":"Bearer TOKEN"}}}}`

Checked with the official MCP Inspector against the live site: it listed all eight tools and completed an order
([result](evals/inspector-check.json)). Repeat it with `python evals/check_inspector.py` (needs Node.js 22.19 or newer).

| Tool | What it does |
|---|---|
| `search_restaurants` | Open places with dishes that fit the filters, diet and allergies |
| `get_menu` | Full menu, with the reason each blocked dish is blocked |
| `add_to_cart` | Add, set a quantity, or remove (`mode=set`, `quantity=0`) |
| `view_cart` | Cart, total, ETA, warnings |
| `preview_order` | Returns a `confirmation_id`, valid for 10 minutes |
| `place_order` | Needs that id. Above ₹2,000 it returns a second id and must be confirmed again |
| `track_order`, `cancel_order` | Live status; cancel before cooking starts |

## REST API

Send `Authorization: Bearer <token>` or use the login cookie. Errors look like `{"error": "CODE", "message": "..."}`.

| Method and path | What it does |
|---|---|
| `POST /api/eval/token` | Fresh test user and token. Accepts the profile directly or inside `"profile"` |
| `POST /api/auth/signup`, `/login`, `/logout` | Accounts |
| `GET, PATCH /api/me` | Profile: name, address, city, diet, allergens, budget |
| `POST /api/mcp-token` | Personal token for an outside assistant |
| `GET /api/restaurants` | Filters: `query`, `cuisine`, `veg`, `max_price`, `min_rating`, `max_eta_minutes`, `sort_by`, `limit` |
| `GET /api/restaurants/{id}/menu` | Menu with blocked reasons |
| `GET, POST /api/cart` | View; add or set `dish_id`, `quantity`, `mode` |
| `POST /api/orders/preview` | Returns `confirmation_id` |
| `GET, POST /api/orders` | List; place with `confirmation_id` |
| `GET /api/orders/{id}`, `POST .../cancel`, `GET .../events` | Track, cancel, live updates (SSE) |
| `POST /api/chat` | Genie, streamed (SSE) |
| `GET /health`, `GET /ready` | Process check; database and AI check |

## Evals

`python evals/run_evals.py --url http://127.0.0.1:8000 --delay 15 --require-llm` (on Windows: `run_evals.bat`)

Runs all 40 sample intents, plus one extra, over HTTP. Results are judged from the raw dataset, not from the server's own claims.

| | Rule-based planner | Gemini 3.5 Flash-Lite, run 1 | Gemini, run 2 |
|---|---|---|---|
| Task success | 41/41 | 35/41 | 39/41 |
| Constraint violations | 0 | 0 | 0 |
| Average tool calls per intent | 3.56 | 3.07 | 2.71 |
| Latency per turn, median / p95 | 100 / 134 ms (local) | 7.4 / 16.5 s | 6.4 / 14.0 s |
| Cost of the whole run | $0 | $0.15 | $0.12 |

Cost is at list price; the free tier charges nothing. Every Gemini intent was answered by the model, none by the fallback.

Run 2 still failed two intents:

- 22: the model first tried a dish over the limit, then one that fit. "Yes" was then taken as an answer about the limit, not the
  preview. Fixed after this run, with a test.
- 37: it offered a dish instead of adding one. That is the model's choice on an open request, so it stays a failure here.

What failed in the first Gemini run, and what changed:

- 8, 22: Gemini described a preview without calling `preview_order`, so "yes" had nothing to confirm. Code now makes the preview.
- 10, 34: it kept searching for food nobody sells and ran out of steps without answering. Search now says why it is empty, and a
  final answer is guaranteed.
- 15, 29: its replies ("we don't have...", "nahi hai") were reasonable, but the judge did not recognise the wording. The judge was
  widened and now also reports separately if anything was added to the cart.

How to read this:

- Five intents ask for a dish no open restaurant in that city sells: 5 and 29 (Pune), 15 (Delhi), 20 (Mumbai) and
  34 (Hyderabad). They pass only if Genie says so and adds nothing.
- Intent `5b` repeats intent 5 in Hyderabad, so the "ask again above ₹2,000" rule is really exercised.
- The planner was improved while looking at these intents, so its score is not a measure of unseen requests.
- Raw output: [planner](evals/results-rules.json), [Gemini run 1](evals/results-llm-run1.json), [run 2](evals/results-llm.json).

## Feature status

| | Status |
|---|---|
| M1 Auth and profile, M2 Commerce API, M3 MCP server, M5 Guardrails | Done, tested |
| M4 Genie agent | Done, running on Gemini |
| M6 Evals | Done: 39/41 with Gemini, 0 violations |
| G1 Streaming and tool trace, G2 Past orders ("my usual"), G3 Live tracking (SSE) | Done |
| Bonus: voice in and out | Done, in browsers with the Web Speech API |
| Bonus: Hinglish | The model replies in it; the planner understands common words |
| Bonus: time-of-day suggestions | Done |
| Group orders, weather | Not built |

## Deploy

1. Create a free Postgres at Neon and copy its connection string.
2. On Render: New > Blueprint, pick this repo, and enter `DATABASE_URL` and `LLM_API_KEY` when asked.
3. Open `/ready` on the new address. It should show 3,000 dishes, `postgres` and `"llm": true`.
4. Free Render services sleep after 15 idle minutes. An uptime monitor that calls `/health` every 10 minutes keeps it awake.
   `/health` does not touch the database, so Neon can still sleep.
5. Put the live link at the top of this file.

## AI usage log

- Claude wrote most of the first version of the code, tests and docs from the contest brief.
- Bugs found while testing: a "yes" to a different question placed an older preview; "chicken biryani" matched a chicken roll at
  a restaurant named "Biryani ..."; "yes" after "OK to go over your limit?" lost the original request. Each has a test now.
- Found by Siddharth in manual testing: "anything other than pav baji" added another Pav Bhaji, and "give options" added a dish
  instead of listing choices. Fixed with Claude, with tests from that conversation.
- Found by Siddharth in the first chat with the real model: Gemini said an order was placed when it was not, and emptied a cart
  without asking although the tool told it to ask. Both are now stopped in code, with tests.
- Found in the first live check: a pasted key ended in a line break, and the error message wrote the key to the private logs. Settings
  are now trimmed, and errors mask the key.
- Siddharth ran the app, the evals and the live setup, tested the chat by hand, and chose to keep this stack over a
  React and FastAPI plan.
