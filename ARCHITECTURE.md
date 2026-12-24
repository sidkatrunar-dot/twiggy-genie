# Architecture

```mermaid
flowchart LR
  B[Genie web app] -->|chat, SSE| G[Genie agent]
  G -->|tool calls| L[LLM, or rule-based planner]
  G -->|MCP over HTTP, user's token| M["/mcp server"]
  C[Claude, Cursor, Inspector] -->|MCP, bearer token| M
  B -->|REST, cookie| A[REST API]
  M --> S[commerce.py]
  A --> S
  S --> R[rules.py]
  S --> D[(Postgres or SQLite)]
```

One idea drives the design: **the model suggests, code decides.** Every client reaches the same service functions, and those
functions enforce the rules. A confused or manipulated model gets a refusal, not a bad order.

## Files

| File | Job |
|---|---|
| `app/rules.py` | Pure safety rules, ETA and order timeline |
| `app/commerce.py` | Search, cart, confirmations, orders |
| `app/accounts.py` | Users, passwords, tokens |
| `app/mcp_server.py` | Eight thin MCP tools |
| `app/web.py` | REST, chat stream, order events |
| `app/agent/understand.py` | Reads allergies, diet, limits and consent from text with plain code |
| `app/agent/toolbox.py` | Calls MCP tools, applies limits stated in the chat |
| `app/agent/genie.py` | One chat turn; the consent check |
| `app/agent/llm.py`, `planner.py` | The model client and the fallback |

## Data model

`users` 1-n `user_allergens`, `tokens`, `cart_items`, `confirmations`, `orders`, `conversations`. `restaurants` 1-n `dishes`.
`orders` 1-n `order_items`, which copy name and price so later menu changes do not rewrite history. `orders.confirmation_id`
is unique, so one confirmation can never create two orders. See `app/schema.sql`.

## Guardrails

| Threat | Defence |
|---|---|
| Allergen or diet break | `dish_problems` runs on add, preview and place. Callers can tighten limits, never relax them |
| Order without consent | `place_order` needs a one-time, unexpired id tied to a hash of the cart and address |
| Genie ordering by itself | The model is not given `place_order`. Code calls it, only on a plain yes right after a preview |
| Genie claiming an order that does not exist | `HonestText` checks each sentence before it is streamed and stops the claim |
| Model emptying the cart unasked | `replace_cart` is dropped unless the user asked, or was asked in the previous turn |
| Expensive order | Above ₹2,000 the first id only buys a second question |
| Injected restaurant text | Descriptions are never sent to any client; we generate our own. The address is not a tool parameter |
| Double click or retry | The id is consumed by one atomic UPDATE |
| Seeing another user's data | User id comes only from the token; other people's orders return 404 |

A limit of this design: an outside assistant such as Claude Desktop shows the preview itself, so the server cannot prove a human
said yes there. It guarantees a preview happened and matches the order.

## Decisions and trade-offs

- **One service, not three.** Less to deploy and keep alive. The pieces are separate modules and Genie already uses HTTP to
  reach MCP, so they can be split later.
- **Order status is computed from elapsed time**, not a background job. It survives restarts and sleeping hosts.
  `status_history` is derived the same way.
- **`is_open` decides whether a kitchen takes orders.** The dataset's README defines it that way. `open_hours` is only shown.
- **ETA** = prep + straight-line distance x 1.3 at 25 km/h. No traffic.
- **Addresses sit at the city centre**, because there is no geocoder. ETAs are therefore per city, not per street.
- **No fees or taxes**, so "under 300" means what the user expects.
- **Allergens without a dataset label** (such as fish or sesame) are matched on dish names and flagged as unverified.
- **Going over budget is a warning**, because the budget is a default. A limit stated in the chat is enforced.
- **SQLite locally, Postgres live**, through a small adapter. CI runs the tests on both.
- **The eval token endpoint is open**, as the contest requires. It only creates empty users who cannot log in.
- **Login throttling is in memory**, fine for one instance; several would need a shared store.
