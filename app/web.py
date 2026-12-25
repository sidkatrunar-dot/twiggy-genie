"""HTTP entry point: REST API, chat stream, order updates, /mcp and the web app."""
import asyncio
import json
import logging
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime

import anyio.to_thread
from sse_starlette import EventSourceResponse
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import accounts, commerce, config, db, mcp_server
from .agent import genie, llm
from .rules import RuleError

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("twiggy")
COOKIE = "twiggy_session"
mcp_app = mcp_server.build_app()


# ---------- helpers ----------

def in_tx(action, *args, **kwargs):
    """Run a service function in a worker thread, inside one transaction."""
    def work():
        with db.tx() as conn:
            return action(conn, *args, **kwargs)
    return anyio.to_thread.run_sync(work)


def token_of(request: Request) -> str:
    header = request.headers.get("authorization", "")
    return header[7:].strip() if header.lower().startswith("bearer ") else request.cookies.get(COOKIE, "")


async def current_user(request: Request) -> str:
    user_id = await in_tx(accounts.user_for_token, token_of(request))
    if not user_id:
        raise RuleError("UNAUTHENTICATED", "Log in, or send a bearer token.", 401)
    return user_id


async def body_of(request: Request) -> dict:
    # Requiring JSON also blocks cross-site form posts that would carry the cookie.
    if "application/json" not in request.headers.get("content-type", ""):
        raise RuleError("BAD_REQUEST", "Send a JSON body.", 415)
    try:
        data = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        data = None
    if not isinstance(data, dict):
        raise RuleError("BAD_REQUEST", "The body must be a JSON object.", 400)
    return data


_attempts: dict[str, deque] = defaultdict(deque)


def throttle(key: str, limit: int, seconds: int) -> None:
    """Small in-memory limiter. Enough for one instance; use Redis for several."""
    now, seen = time.monotonic(), _attempts[key]
    while seen and seen[0] < now - seconds:
        seen.popleft()
    if len(seen) >= limit:
        raise RuleError("TOO_MANY_REQUESTS", "Too many attempts. Try again shortly.", 429)
    seen.append(now)


def with_session(payload: dict, token: str, status: int = 200) -> Response:
    response = JSONResponse(payload, status)
    response.set_cookie(COOKIE, token, max_age=config.TOKEN_TTL, httponly=True, samesite="lax", secure=config.COOKIE_SECURE)
    return response


def number(params, name: str, kind=int):
    try:
        return kind(params[name]) if params.get(name) not in (None, "") else None
    except ValueError:
        raise RuleError("BAD_REQUEST", f"{name} must be a number.", 422) from None


# ---------- accounts ----------

def _signup(conn, data):
    fields = {k: data[k] for k in ("name", "address", "city", "diet", "allergens", "budget") if k in data}
    user_id = accounts.create_user(conn, fields, str(data.get("email", "")), str(data.get("password", "")))
    return accounts.issue_token(conn, user_id, "web"), accounts.get_user(conn, user_id)


async def signup(request):
    token, user = await in_tx(_signup, await body_of(request))
    return with_session(user, token, 201)


async def login(request):
    data = await body_of(request)
    email = str(data.get("email", ""))
    throttle(f"login:{email.lower()}", 10, 300)

    def work(conn):
        user_id = accounts.check_login(conn, email, str(data.get("password", "")))
        return accounts.issue_token(conn, user_id, "web"), accounts.get_user(conn, user_id)
    token, user = await in_tx(work)
    return with_session(user, token)


async def logout(request):
    await in_tx(accounts.revoke_token, token_of(request))
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE)
    return response


async def me(request):
    user_id = await current_user(request)
    if request.method == "PATCH":
        await in_tx(accounts.update_profile, user_id, await body_of(request))
    return JSONResponse(await in_tx(accounts.get_user, user_id))


async def mcp_token(request):
    """A personal token to paste into Claude, Cursor or MCP Inspector."""
    user_id = await current_user(request)
    return JSONResponse({"token": await in_tx(accounts.issue_token, user_id, "mcp"), "url": f"{request.base_url}mcp"}, 201)


async def eval_token(request):
    """Required by the contest: a fresh, isolated user per call. It can never log in."""
    data = await body_of(request)
    # The brief can be read as {"diet": ...} or {"profile": {"diet": ...}}, so accept both.
    data = data["profile"] if isinstance(data.get("profile"), dict) else data
    if not data.get("diet"):  # guessing a diet would be unsafe
        raise RuleError("INVALID_DIET", "diet is required.", 422)
    profile = {k: data[k] for k in ("diet", "allergens", "city", "budget") if data.get(k) is not None}
    token = await in_tx(lambda c: accounts.issue_token(c, accounts.create_user(c, profile), "eval"))
    return JSONResponse({"token": token})


# ---------- commerce ----------

async def restaurants(request):
    q = request.query_params
    if q.get("sort_by", "rating") not in ("rating", "price", "eta"):
        raise RuleError("BAD_REQUEST", "sort_by must be rating, price or eta.", 422)
    result = await in_tx(
        commerce.search, await current_user(request), query=q.get("query", ""), cuisine=q.get("cuisine"),
        diet="veg" if q.get("veg") == "true" else None, max_price=number(q, "max_price"),
        min_rating=number(q, "min_rating", float), max_eta_minutes=number(q, "max_eta_minutes"),
        sort_by=q.get("sort_by", "rating"), limit=number(q, "limit") or 5)
    return JSONResponse(result.model_dump())


async def restaurant_menu(request):
    return JSONResponse((await in_tx(commerce.menu, await current_user(request), request.path_params["id"])).model_dump())


async def cart(request):
    user_id = await current_user(request)
    if request.method == "GET":
        return JSONResponse((await in_tx(commerce.view_cart, user_id)).model_dump())
    data = await body_of(request)
    quantity, mode = data.get("quantity", 1), data.get("mode", "add")
    if not isinstance(quantity, int) or mode not in ("add", "set"):
        raise RuleError("BAD_REQUEST", "quantity must be a whole number and mode add or set.", 422)
    result = await in_tx(commerce.add_to_cart, user_id, str(data.get("dish_id", "")), quantity, mode,
                         data.get("replace_cart") is True)
    return JSONResponse(result.model_dump())


async def preview(request):
    return JSONResponse((await in_tx(commerce.preview_order, await current_user(request))).model_dump())


async def orders(request):
    user_id = await current_user(request)
    if request.method == "GET":
        return JSONResponse([o.model_dump() for o in await in_tx(commerce.list_orders, user_id)])
    result = await in_tx(commerce.place_order, user_id, str((await body_of(request)).get("confirmation_id", "")))
    return JSONResponse(result.model_dump(), 201 if result.status == "placed" else 200)


async def order(request):
    return JSONResponse((await in_tx(commerce.track_order, await current_user(request), request.path_params["id"])).model_dump())


async def cancel(request):
    return JSONResponse((await in_tx(commerce.cancel_order, await current_user(request), request.path_params["id"])).model_dump())


async def order_events(request):
    """Server-sent events: one message each time the status changes."""
    user_id, order_id = await current_user(request), request.path_params["id"]
    await in_tx(commerce.track_order, user_id, order_id)  # 404 before the stream starts

    async def stream():
        last = None
        while last not in ("DELIVERED", "CANCELLED"):
            current = await in_tx(commerce.track_order, user_id, order_id)
            if current.status != last:
                last = current.status
                yield {"data": current.model_dump_json()}
            await asyncio.sleep(2)
    return EventSourceResponse(stream())


# ---------- Genie ----------

async def chat(request):
    user_id = await current_user(request)
    data = await body_of(request)
    text = str(data.get("message", "")).strip()[:1000]
    if not text:
        raise RuleError("BAD_REQUEST", "message cannot be empty.", 422)
    throttle(f"chat:{user_id}", 30, 60)
    queue: asyncio.Queue = asyncio.Queue()

    async def work():
        try:
            await genie.run_turn(user_id, token_of(request), data.get("conversation_id"), text, queue.put)
        except Exception:
            log.exception("chat turn failed")
            await queue.put({"type": "error", "message": "Something went wrong. Nothing was ordered in this step; check your orders before retrying."})
        await queue.put(None)

    async def stream():
        task = asyncio.create_task(work())
        while (event := await queue.get()) is not None:
            yield {"data": json.dumps(event, ensure_ascii=False)}
        await task
    return EventSourceResponse(stream())


async def suggestions(request):
    """Ideas that fit the time of day in India."""
    hour = datetime.now(genie.IST).hour
    ideas = (["Idli sambar for breakfast", "A light healthy breakfast"] if 5 <= hour < 11 else
             ["A quick lunch in 30 minutes", "Biryani for two"] if hour < 16 else
             ["Street food under 200", "Something spicy with chai"] if hour < 19 else
             ["Dinner under 350", "North Indian for two"] if hour < 23 else
             ["A late-night dessert under 150", "Something spicy, fast"])
    return JSONResponse({"suggestions": ideas + ["My usual"], "llm": llm.configured()})


async def health(request):
    """Is the process up? Hosts call this constantly, so it must not wake a sleeping database."""
    return JSONResponse({"ok": True})


async def ready(request):
    """Does the database answer too? For people checking a deployment."""
    dishes = (await in_tx(lambda c: c.one("SELECT COUNT(*) AS n FROM dishes")))["n"]
    return JSONResponse({"ok": dishes > 0, "dishes": dishes, "database": "postgres" if db.IS_POSTGRES else "sqlite",
                         "llm": llm.configured()})


async def index(request):
    return FileResponse(config.ROOT / "static" / "index.html")


async def on_rule_error(request, exc: RuleError):
    return JSONResponse({"error": exc.code, "message": exc.message}, exc.status)


@asynccontextmanager
async def lifespan(app):
    await anyio.to_thread.run_sync(db.init)
    await in_tx(accounts.ensure_demo_user)
    async with mcp_server.mcp.session_manager.run():
        yield


app = Starlette(lifespan=lifespan, exception_handlers={RuleError: on_rule_error}, routes=[
    Route("/", index),
    Route("/health", health),
    Route("/ready", ready),
    Route("/api/eval/token", eval_token, methods=["POST"]),
    Route("/api/auth/signup", signup, methods=["POST"]),
    Route("/api/auth/login", login, methods=["POST"]),
    Route("/api/auth/logout", logout, methods=["POST"]),
    Route("/api/me", me, methods=["GET", "PATCH"]),
    Route("/api/mcp-token", mcp_token, methods=["POST"]),
    Route("/api/restaurants", restaurants),
    Route("/api/restaurants/{id}/menu", restaurant_menu),
    Route("/api/cart", cart, methods=["GET", "POST"]),
    Route("/api/orders/preview", preview, methods=["POST"]),
    Route("/api/orders", orders, methods=["GET", "POST"]),
    Route("/api/orders/{id}", order),
    Route("/api/orders/{id}/cancel", cancel, methods=["POST"]),
    Route("/api/orders/{id}/events", order_events),
    Route("/api/chat", chat, methods=["POST"]),
    Route("/api/suggestions", suggestions),
    Mount("/static", StaticFiles(directory=config.ROOT / "static")),
    Mount("/", mcp_app),  # serves /mcp with its own bearer check
])
