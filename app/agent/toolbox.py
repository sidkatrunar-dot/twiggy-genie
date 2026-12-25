"""Genie's hands: calls the Twiggy MCP tools and applies the conversation's limits.

The server protects the profile. This layer adds what the user said in this
chat, and owns consent: the model has no place_order tool at all.
"""
import json
import time
from contextlib import asynccontextmanager

from mcp import Client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

from .. import config
from . import understand

CART_CHANGING = {"add_to_cart"}


class ToolBox:
    def __init__(self, client: Client, state: dict, text: str, emit):
        self.client, self.state, self.text, self.emit = client, state, text, emit
        self.calls = 0
        self.changed = False       # did this turn modify anything?
        self.succeeded: set[str] = set()  # tools that worked this turn
        self.turn_diet, sticky = understand.stated_diet(text)
        if sticky:
            state["diet"] = self.turn_diet
        state["allergens"] = sorted(set(state.get("allergens", [])) | set(understand.avoided_allergens(text)))
        self.max_eta = understand.eta_limit(text)
        limit = understand.price_limit(text)
        if limit:
            state["limit"] = limit

    @classmethod
    @asynccontextmanager
    async def connect(cls, token: str, state: dict, text: str, emit):
        async with create_mcp_http_client(headers={"Authorization": f"Bearer {token}"}) as http:
            async with Client(streamable_http_client(config.GENIE_MCP_URL, http_client=http)) as client:
                yield cls(client, state, text, emit)

    async def llm_tools(self) -> list[dict]:
        """Tool definitions for the model. place_order is deliberately missing."""
        tools = (await self.client.list_tools()).tools
        return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                  "parameters": t.input_schema}}
                for t in tools if t.name != "place_order"]

    def _apply_limits(self, name: str, args: dict) -> dict:
        args = {k: v for k, v in args.items() if v is not None}
        if name in ("search_restaurants", "add_to_cart"):
            args["exclude_allergens"] = sorted(set(args.get("exclude_allergens") or []) | set(self.state["allergens"]))
            diets = {args.get("diet"), self.state.get("diet"), self.turn_diet} - {None}
            if diets:
                args["diet"] = "jain" if "jain" in diets else "veg" if "veg" in diets else "eggetarian"
        # Emptying a cart needs the user's word: they asked for it, or we asked them last turn.
        if args.get("replace_cart") and not (understand.wants_new_cart(self.text)
                                             or self.state.get("conflict_turn") == self.state["turn"] - 1):
            del args["replace_cart"]
        limit = self.state.get("limit")
        if name == "search_restaurants":
            if limit:
                args["max_price"] = min(limit, args.get("max_price") or limit)
            if self.max_eta:
                args["max_eta_minutes"] = min(self.max_eta, args.get("max_eta_minutes") or self.max_eta)
        if name == "add_to_cart" and limit:
            args["max_total"] = limit
        return args

    async def call(self, name: str, args: dict | None = None) -> tuple[bool, dict]:
        """Returns (ok, result). A refusal is a normal result the agent can explain."""
        args = self._apply_limits(name, args or {})
        if name == "cancel_order" and not understand.wants_cancel(self.text):
            return False, {"error": "NOT_ASKED: the user did not ask to cancel."}
        self.calls += 1
        started = time.perf_counter()
        await self.emit({"type": "tool_start", "name": name, "args": args})
        try:
            result = await self.client.call_tool(name, args)
            ok = not result.is_error
            data = result.structured_content if ok else {
                "error": " ".join(getattr(c, "text", "") for c in result.content).removeprefix(f"Error executing tool {name}: ")}
        except Exception as e:  # transport trouble: report it, do not crash the chat
            ok, data = False, {"error": f"TOOL_UNAVAILABLE: {type(e).__name__}"}
        await self.emit({"type": "tool_end", "name": name, "ok": ok, "ms": round((time.perf_counter() - started) * 1000),
                         "summary": summarise(name, data)})
        await self._remember(name, ok, data)
        return ok, data

    async def _remember(self, name: str, ok: bool, data: dict) -> None:
        if not ok:
            if "CART_CONFLICT" in data["error"]:
                self.state["conflict_turn"] = self.state["turn"]
                data["error"] += " Stop here and ask the user now."
            if "OVER_LIMIT" in data["error"]:
                self.state["over_limit_request"] = self.text  # the next plain "yes" retries this without the limit
                self.state["pending"] = None
            return
        self.succeeded.add(name)
        if name in CART_CHANGING:
            self.changed = True
            self.state.pop("over_limit_request", None)  # settled: the next "yes" is about the preview again
            self.state["pending"] = None                # an old preview no longer describes the cart
        if name in ("add_to_cart", "view_cart"):
            await self.emit({"type": "cart", "cart": data})
        if name == "preview_order":
            self.changed = True
            self.state["pending"] = {"id": data["confirmation_id"], "turn": self.state["turn"]}
            await self.emit({"type": "preview", "preview": data})
        if name in ("track_order", "cancel_order"):
            await self.emit({"type": "order", "order": data})

    async def place_pending(self) -> tuple[bool, dict]:
        """Called by code only, after the user's own yes in a later message."""
        pending, self.state["pending"] = self.state["pending"], None
        ok, data = await self.call("place_order", {"confirmation_id": pending["id"]})
        if ok and data["status"] == "placed":
            self.changed = True
            self.state.pop("limit", None)
            await self.emit({"type": "order", "order": data["order"]})
            await self.emit({"type": "cart", "cart": {"items": [], "total": 0}})
        elif ok:
            self.state["pending"] = {"id": data["confirmation_id"], "turn": self.state["turn"]}
        return ok, data


def summarise(name: str, data: dict) -> str:
    """One readable line for the trace in the chat."""
    if "error" in data:
        return data["error"][:200]
    if name == "search_restaurants":
        text = f"{data['total_dishes_matched']} safe dishes at {len(data['restaurants'])} places"
        return text + (f", {data['hidden_unsafe_dishes']} hidden as unsafe" if data["hidden_unsafe_dishes"] else "")
    if name == "get_menu":
        return f"{data['restaurant']['name']}: {sum(d['orderable'] for d in data['dishes'])} of {len(data['dishes'])} dishes suit you"
    if name in ("add_to_cart", "view_cart"):
        return f"{len(data['items'])} item(s), ₹{data['total']}"
    if name == "preview_order":
        return f"₹{data['cart']['total']}, waiting for your yes"
    if name == "place_order":
        return data["message"][:120]
    return data.get("status", "done")


def for_model(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))[:14000]
