"""Twiggy Commerce: search, menus, carts, confirmations and orders.

Both the REST API and the MCP tools call these functions, so the rules cannot
be skipped by choosing a different door. Every function takes a user_id that
came from a verified token, never from the request body.
"""
import hashlib
import json
import re
import secrets
import time
from datetime import datetime, timezone

from . import config, rules
from .accounts import get_user
from .db import Database
from .models import (Cart, CartItem, Dish, Menu, Order, PlaceResult, Preview, Restaurant,
                     RestaurantMatch, SearchResult, StatusChange)
from .rules import RuleError

MAX_QUANTITY = 50
STOPWORDS = {"a", "an", "and", "the", "some", "of", "from", "for", "with", "me", "food", "dish", "dishes", "please"}


def _words(text: str) -> list[str]:
    """Lower-case words with a crude singular, so "Biryanis" matches "Biryani"."""
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", text.lower())]


# ---------- shaping rows ----------

def _restaurant_fields(r: dict, user: dict) -> dict:
    return dict(
        restaurant_id=r["id"], name=r["name"], cuisine=r["cuisine"], city=r["city"], rating=r["rating"],
        price_band=r["price_band"], is_open=bool(r["is_open"]), open_hours=r["open_hours"],
        travel_minutes=rules.travel_minutes(r["lat"], r["lng"], user["lat"], user["lng"]),
        # The stored description is attacker-controlled text, so we write our own.
        description=f"{r['cuisine']} kitchen in {r['city']}.",
        untrusted_text_removed=bool(r["suspicious"]))


def _dish(d: dict, r: dict, user: dict, problems: list[RuleError], history: dict) -> Dish:
    reasons = [str(p) for p in problems]
    if not r["is_open"]:
        reasons.append("RESTAURANT_CLOSED: not taking orders now.")
    if r["city"] != user["city"]:
        reasons.append("OUT_OF_AREA: too far from the user's address.")
    travel = rules.travel_minutes(r["lat"], r["lng"], user["lat"], user["lng"])
    return Dish(dish_id=d["id"], name=d["name"], price=d["price"], veg_type=d["veg_type"],
                jain_friendly=bool(d["jain_friendly"]), spice_level=d["spice_level"],
                allergens=[a for a in d["allergens"].split(",") if a], rating=d["rating"],
                eta_minutes=d["prep_minutes"] + travel, orderable=not reasons, blocked_reasons=reasons,
                times_ordered_before=history.get(d["id"], 0))


def _history(db: Database, user_id: str) -> dict[str, int]:
    rows = db.all("SELECT i.dish_id, SUM(i.quantity) AS n FROM order_items i JOIN orders o ON o.id=i.order_id "
                  "WHERE o.user_id=? AND o.cancelled_at IS NULL GROUP BY i.dish_id", (user_id,))
    return {r["dish_id"]: int(r["n"]) for r in rows}


def _limits(user: dict, diet: str | None, exclude_allergens: list[str] | None) -> tuple[list[str], list[str]]:
    """Profile limits plus anything stricter stated now. Callers can add, never relax."""
    diets = [user["diet"]] + ([diet] if diet else [])
    return diets, sorted(set(user["allergens"]) | set(rules.normalise_allergens(exclude_allergens)))


def _label_warnings(allergens: list[str]) -> list[str]:
    return [f"Twiggy's data has no label for '{a}'. Only dish names were checked, so ask the restaurant."
            for a in rules.unverifiable(allergens)]


# ---------- search and menus ----------

def _matches(wanted: list[str], dish: dict, restaurant: dict) -> bool:
    """Every word must describe the dish, or name the restaurant.

    One shared word does not name a restaurant: "chicken biryani" must not find a
    chicken roll at "Biryani Hub 96".
    """
    named = set(wanted) & set(_words(restaurant["name"]))
    about_dish = set(_words(f"{dish['name']} {restaurant['cuisine']}"))
    return set(wanted) <= about_dish | (named if len(named) >= 2 else set())


def search(db: Database, user_id: str, query: str = "", cuisine: str | None = None, diet: str | None = None,
           exclude_allergens: list[str] | None = None, max_price: int | None = None,
           min_rating: float | None = None, max_eta_minutes: int | None = None, min_spice: int | None = None,
           max_spice: int | None = None, past_orders_only: bool = False,
           sort_by: str = "rating", limit: int = 5) -> SearchResult:
    user = get_user(db, user_id)
    diets, allergens = _limits(user, diet, exclude_allergens)
    max_price = max_price if max_price is not None else user["budget"]
    history = _history(db, user_id)
    restaurants = {r["id"]: r for r in db.all("SELECT * FROM restaurants WHERE city=?", (user["city"],))}
    dishes = db.all("SELECT d.* FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id "
                    "WHERE r.city=? AND r.is_open=1 AND d.price<=?", (user["city"], max_price))
    wanted = [w for w in _words(query) if w not in STOPWORDS]

    found: dict[str, list[Dish]] = {}
    hidden, reasons, count = 0, {}, 0
    for d in dishes:
        r = restaurants[d["restaurant_id"]]
        if not _matches(wanted, d, r):
            continue
        if cuisine and _words(cuisine) != _words(r["cuisine"]):
            continue
        if (min_rating and d["rating"] < min_rating) or (past_orders_only and d["id"] not in history):
            continue
        if (min_spice is not None and d["spice_level"] < min_spice) or \
           (max_spice is not None and d["spice_level"] > max_spice):
            continue
        problems = rules.dish_problems(d, diets, allergens)
        dish = _dish(d, r, user, problems, history)
        if max_eta_minutes and dish.eta_minutes > max_eta_minutes:
            continue
        if problems:
            hidden += 1
            for p in problems:
                reasons[str(p)] = None  # dict keeps order and removes repeats
            continue
        count += 1
        found.setdefault(r["id"], []).append(dish)

    sort_key = {"rating": lambda x: (-x.rating, x.price), "price": lambda x: (x.price, -x.rating),
                "eta": lambda x: (x.eta_minutes, -x.rating)}[sort_by]
    matches = [RestaurantMatch(**_restaurant_fields(restaurants[rid], user), dishes=sorted(ds, key=sort_key)[:3])
               for rid, ds in found.items()]
    matches.sort(key=lambda m: sort_key(m.dishes[0]))

    warnings = _label_warnings(allergens)
    if not matches and not hidden and (wanted or cuisine):
        # Say why, so an agent stops retrying the same search with other words.
        sold = [d for d in db.all("SELECT d.* FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id "
                                  "WHERE r.city=? AND r.is_open=1", (user["city"],))
                if _matches(wanted, d, restaurants[d["restaurant_id"]])
                and (not cuisine or _words(cuisine) == _words(restaurants[d["restaurant_id"]]["cuisine"]))]
        what = " ".join(filter(None, [query, cuisine]))
        warnings.append(f"It exists in {user['city']} but not within these filters. The cheapest is Rs {min(d['price'] for d in sold)}."
                        if sold else f"No open restaurant in {user['city']} sells '{what}' at any price. "
                                     "Tell the user; searching again will not help.")

    similar = []
    if not matches and not hidden and wanted:
        shared = lambda r: set(wanted) & set(_words(r["name"]))
        has_number = lambda r: any(w.isdigit() for w in shared(r))
        close = [r for r in restaurants.values() if r["is_open"] and (len(shared(r)) >= 2 or has_number(r))]
        # A shared number ("7") is the strongest clue, so those come first.
        close.sort(key=lambda r: (has_number(r), len(shared(r))), reverse=True)
        similar = [f"{r['name']} ({r['id']})" for r in close[:3]]
    return SearchResult(
        restaurants=matches[:max(1, min(limit, 10))], total_dishes_matched=count, hidden_unsafe_dishes=hidden,
        hidden_reasons=list(reasons)[:5], did_you_mean=similar, warnings=warnings,
        applied_filters={k: v for k, v in dict(
            city=user["city"], query=query, cuisine=cuisine, diets=diets, exclude_allergens=allergens,
            max_price=max_price, min_rating=min_rating, max_eta_minutes=max_eta_minutes, min_spice=min_spice,
            max_spice=max_spice, past_orders_only=past_orders_only or None).items() if v not in (None, "")})


def _get_restaurant(db: Database, restaurant_id: str) -> dict:
    r = db.one("SELECT * FROM restaurants WHERE id=?", (restaurant_id.strip().upper(),))
    if not r:
        raise RuleError("NOT_FOUND", f"No restaurant with id {restaurant_id}.", 404)
    return r


def menu(db: Database, user_id: str, restaurant_id: str) -> Menu:
    user, r = get_user(db, user_id), _get_restaurant(db, restaurant_id)
    diets, allergens = _limits(user, None, None)
    history = _history(db, user_id)
    rows = db.all("SELECT * FROM dishes WHERE restaurant_id=? ORDER BY id", (r["id"],))
    return Menu(restaurant=Restaurant(**_restaurant_fields(r, user)), warnings=_label_warnings(allergens),
                dishes=[_dish(d, r, user, rules.dish_problems(d, diets, allergens), history) for d in rows])


# ---------- cart ----------

def _cart_rows(db: Database, user_id: str) -> list[dict]:
    return db.all("SELECT d.*, c.quantity FROM cart_items c JOIN dishes d ON d.id=c.dish_id "
                  "WHERE c.user_id=? ORDER BY c.added_at, d.id", (user_id,))


def _check_dish(dish: dict, restaurant: dict, user: dict, diets: list[str], allergens: list[str]) -> None:
    problems = rules.dish_problems(dish, diets, allergens)
    if problems:
        raise problems[0]
    if not restaurant["is_open"]:
        raise RuleError("RESTAURANT_CLOSED", f"{restaurant['name']} is closed and cannot take orders.")
    if restaurant["city"] != user["city"]:
        raise RuleError("OUT_OF_AREA", f"{restaurant['name']} is in {restaurant['city']}, "
                                       f"but the delivery address is in {user['city']}.")


def view_cart(db: Database, user_id: str) -> Cart:
    user, rows = get_user(db, user_id), _cart_rows(db, user_id)
    if not rows:
        return Cart(budget=user["budget"])
    r = _get_restaurant(db, rows[0]["restaurant_id"])
    items = [CartItem(dish_id=d["id"], name=d["name"], price=d["price"], quantity=d["quantity"],
                      line_total=d["price"] * d["quantity"], spice_level=d["spice_level"]) for d in rows]
    total = sum(i.line_total for i in items)
    warnings = _label_warnings(user["allergens"])
    if total > user["budget"]:
        warnings.append(f"Total Rs {total} is over the user's usual budget of Rs {user['budget']}. Tell them.")
    return Cart(restaurant_id=r["id"], restaurant_name=r["name"], items=items, total=total, budget=user["budget"],
                eta_minutes=max(d["prep_minutes"] for d in rows)
                + rules.travel_minutes(r["lat"], r["lng"], user["lat"], user["lng"]),
                over_budget=total > user["budget"], warnings=warnings)


def add_to_cart(db: Database, user_id: str, dish_id: str, quantity: int = 1, mode: str = "add",
                replace_cart: bool = False, diet: str | None = None,
                exclude_allergens: list[str] | None = None, max_total: int | None = None) -> Cart:
    """mode="add" increases the quantity, mode="set" makes it exact (0 removes)."""
    db.lock_user(user_id)
    if not (0 if mode == "set" else 1) <= quantity <= MAX_QUANTITY:
        raise RuleError("INVALID_QUANTITY", f"Quantity must be between 1 and {MAX_QUANTITY}.", 422)
    dish = db.one("SELECT * FROM dishes WHERE id=?", (dish_id.strip().upper(),))
    if not dish:
        raise RuleError("NOT_FOUND", f"No dish with id {dish_id}.", 404)
    if quantity == 0:
        db.execute("DELETE FROM cart_items WHERE user_id=? AND dish_id=?", (user_id, dish["id"]))
        return view_cart(db, user_id)

    user = get_user(db, user_id)
    _check_dish(dish, _get_restaurant(db, dish["restaurant_id"]), user, *_limits(user, diet, exclude_allergens))
    current = _cart_rows(db, user_id)
    if current and current[0]["restaurant_id"] != dish["restaurant_id"]:
        if not replace_cart:
            other = _get_restaurant(db, current[0]["restaurant_id"])["name"]
            raise RuleError("CART_CONFLICT", f"The cart has items from {other}. Ask the user, then "
                                             "call again with replace_cart=true to start a new cart.")
        db.execute("DELETE FROM cart_items WHERE user_id=?", (user_id,))
        current = []
    existing = next((d["quantity"] for d in current if d["id"] == dish["id"]), 0)
    new_quantity = quantity if mode == "set" else existing + quantity
    if new_quantity > MAX_QUANTITY:
        raise RuleError("INVALID_QUANTITY", f"At most {MAX_QUANTITY} of one dish per order.", 422)
    db.execute("INSERT INTO cart_items VALUES (?,?,?,?) ON CONFLICT (user_id, dish_id) "
               "DO UPDATE SET quantity=excluded.quantity", (user_id, dish["id"], new_quantity, time.time()))
    cart = view_cart(db, user_id)
    if max_total is not None and cart.total > max_total:
        # Raising rolls the transaction back, so the cart is left as it was.
        raise RuleError("OVER_LIMIT", f"This would make the cart Rs {cart.total}, above the Rs {max_total} limit "
                                      "the user stated. Ask before going over.")
    return cart


# ---------- preview, place, track, cancel ----------

def _checked_cart(db: Database, user_id: str) -> tuple[dict, Cart, str]:
    """Re-run every rule on the whole cart; the profile may have changed since adding."""
    user, rows = get_user(db, user_id), _cart_rows(db, user_id)
    if not rows:
        raise RuleError("EMPTY_CART", "The cart is empty.")
    restaurant = _get_restaurant(db, rows[0]["restaurant_id"])
    for dish in rows:
        _check_dish(dish, restaurant, user, *_limits(user, None, None))
    agreed = [[d["id"], d["quantity"], d["price"]] for d in rows] + [user["address"], user["city"]]
    return user, view_cart(db, user_id), hashlib.sha256(json.dumps(agreed).encode()).hexdigest()


def _address(user: dict) -> str:
    return user["address"] if user["city"].lower() in user["address"].lower() else f"{user['address']}, {user['city']}"


def _new_confirmation(db: Database, user_id: str, cart_hash: str, step: int) -> str:
    # Only the newest preview may be used.
    db.execute("UPDATE confirmations SET used=1 WHERE user_id=? AND used=0", (user_id,))
    confirmation_id = "conf_" + secrets.token_urlsafe(16)
    db.execute("INSERT INTO confirmations VALUES (?,?,?,?,0,?)",
               (confirmation_id, user_id, cart_hash, step, time.time() + config.CONFIRMATION_TTL))
    return confirmation_id


def preview_order(db: Database, user_id: str) -> Preview:
    user, cart, cart_hash = _checked_cart(db, user_id)
    high = cart.total > config.HIGH_VALUE_LIMIT
    return Preview(
        confirmation_id=_new_confirmation(db, user_id, cart_hash, 1), expires_in_seconds=config.CONFIRMATION_TTL,
        cart=cart, deliver_to=_address(user), needs_second_confirmation=high,
        message="Show this preview to the user and wait for an explicit yes before calling place_order."
                + (f" The total is above Rs {config.HIGH_VALUE_LIMIT}, so they will be asked twice." if high else ""))


def place_order(db: Database, user_id: str, confirmation_id: str) -> PlaceResult:
    db.lock_user(user_id)
    now = time.time()
    # Check and consume in one atomic statement: two parallel calls cannot both win.
    claimed = db.execute("UPDATE confirmations SET used=1 WHERE id=? AND user_id=? AND used=0 AND expires_at>?",
                         (confirmation_id, user_id, now)).rowcount
    if claimed != 1:
        raise RuleError("INVALID_CONFIRMATION", "This confirmation id is unknown, expired or already used. "
                                                "Call preview_order and ask the user again.")
    confirmation = db.one("SELECT * FROM confirmations WHERE id=?", (confirmation_id,))
    user, cart, cart_hash = _checked_cart(db, user_id)
    if cart_hash != confirmation["cart_hash"]:
        raise RuleError("CART_CHANGED", "The cart or address changed after the preview. Preview again.")
    if cart.total > config.HIGH_VALUE_LIMIT and confirmation["step"] == 1:
        return PlaceResult(
            status="needs_second_confirmation", confirmation_id=_new_confirmation(db, user_id, cart_hash, 2),
            message=f"NOT placed yet. Rs {cart.total} is above Rs {config.HIGH_VALUE_LIMIT}: ask the user once more, "
                    "and only after a new yes call place_order with this new confirmation id.")
    order_id = "ord_" + secrets.token_hex(6)
    db.execute("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,NULL)",
               (order_id, user_id, cart.restaurant_id, confirmation_id, cart.total,
                _address(user), cart.eta_minutes, now))
    for i in cart.items:
        db.execute("INSERT INTO order_items VALUES (?,?,?,?,?)", (order_id, i.dish_id, i.name, i.price, i.quantity))
    db.execute("DELETE FROM cart_items WHERE user_id=?", (user_id,))
    return PlaceResult(status="placed", message="Order placed.", order=track_order(db, user_id, order_id))


def track_order(db: Database, user_id: str, order_id: str | None = None) -> Order:
    """Without an order_id, returns the user's latest order."""
    sql = "SELECT o.*, r.name AS restaurant_name FROM orders o JOIN restaurants r ON r.id=o.restaurant_id WHERE o.user_id=?"
    order = db.one(sql + " AND o.id=?", (user_id, order_id.strip())) if order_id else \
        db.one(sql + " ORDER BY o.placed_at DESC LIMIT 1", (user_id,))
    if not order:  # the same answer for "not yours" and "does not exist"
        raise RuleError("NOT_FOUND", "No such order.", 404)
    items = db.all("SELECT i.*, d.spice_level FROM order_items i JOIN dishes d ON d.id=i.dish_id "
                   "WHERE i.order_id=? ORDER BY i.dish_id", (order["id"],))
    now = time.time()
    status = rules.order_status(order, now)
    utc = lambda seconds: datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="seconds")
    return Order(order_id=order["id"], status=status, restaurant_id=order["restaurant_id"],
                 restaurant_name=order["restaurant_name"], total=order["total"], deliver_to=order["address"],
                 eta_minutes=order["eta_minutes"], can_cancel=status in ("PLACED", "ACCEPTED"),
                 status_history=[StatusChange(status=s, at=utc(t)) for s, t in rules.status_history(order, now)],
                 items=[CartItem(dish_id=i["dish_id"], name=i["name"], price=i["price"], quantity=i["quantity"],
                                 line_total=i["price"] * i["quantity"], spice_level=i["spice_level"]) for i in items])


def list_orders(db: Database, user_id: str) -> list[Order]:
    rows = db.all("SELECT id FROM orders WHERE user_id=? ORDER BY placed_at DESC LIMIT 20", (user_id,))
    return [track_order(db, user_id, r["id"]) for r in rows]


def cancel_order(db: Database, user_id: str, order_id: str) -> Order:
    db.lock_user(user_id)
    order = track_order(db, user_id, order_id)
    if not order.can_cancel:
        raise RuleError("CANNOT_CANCEL", f"The order is {order.status}. It can only be cancelled before cooking starts.")
    db.execute("UPDATE orders SET cancelled_at=? WHERE id=? AND user_id=?", (time.time(), order.order_id, user_id))
    return track_order(db, user_id, order.order_id)
