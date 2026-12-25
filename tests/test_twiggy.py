"""Runs against a real server over HTTP and MCP. The LLM is off, so results repeat."""
import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
import requests
from conftest import URL

from app import commerce, config, rules
from app.agent import understand
from app.db import tx

DISHES = json.load(open(config.ROOT / "data" / "dishes.json"))
RESTAURANTS = {r["id"]: r for r in json.load(open(config.ROOT / "data" / "restaurants.json"))}


def dish(city="Bengaluru", is_open=True, **want):
    """First dish in the dataset matching the wanted fields."""
    return next(d for d in DISHES if RESTAURANTS[d["restaurant_id"]]["city"] == city
                and RESTAURANTS[d["restaurant_id"]]["is_open"] == is_open and all(d[k] == v for k, v in want.items()))


# ---------- auth ----------

def test_signup_login_logout():
    s = requests.Session()
    account = dict(email=f"a{time.time()}@example.com", password="correct-horse", name="Asha", address="12 MG Road",
                   city="Bengaluru", diet="veg", allergens=["Peanuts"], budget=400)
    created = s.post(f"{URL}/api/auth/signup", json=account)
    assert created.status_code == 201 and created.json()["allergens"] == ["peanut"]
    assert "password_hash" not in created.json()
    assert "HttpOnly" in created.headers["set-cookie"]
    assert s.post(f"{URL}/api/auth/signup", json=account).status_code == 409
    s.post(f"{URL}/api/auth/logout")
    assert s.get(f"{URL}/api/me").status_code == 401
    assert s.post(f"{URL}/api/auth/login", json={**account, "password": "wrong-password"}).status_code == 401
    assert s.post(f"{URL}/api/auth/login", json=account).status_code == 200


def test_demo_login_works():
    from app.accounts import DEMO
    assert requests.post(f"{URL}/api/auth/login", json={"email": DEMO[0], "password": DEMO[1]}).status_code == 200


def test_mcp_rejects_missing_and_wrong_tokens():
    for headers in ({}, {"Authorization": "Bearer nope"}):
        assert requests.post(f"{URL}/mcp", json={}, headers=headers).status_code == 401


def test_users_are_isolated(user):
    a, b = user(diet="nonveg", city="Bengaluru"), user(diet="nonveg", city="Bengaluru")
    assert a.tool("add_to_cart", dish_id="D0001")[0]
    assert b.tool("view_cart")[1]["items"] == []
    confirmation = a.tool("preview_order")[1]["confirmation_id"]
    assert not b.tool("place_order", confirmation_id=confirmation)[0]
    order_id = a.tool("place_order", confirmation_id=confirmation)[1]["order"]["order_id"]
    assert b.get(f"/api/orders/{order_id}").status_code == 404
    assert not b.tool("cancel_order", order_id=order_id)[0]


def test_eval_token_validates():
    post = lambda **body: requests.post(f"{URL}/api/eval/token", json=body).status_code
    assert post(diet="veg", allergens=[], city="Pune", budget=500) == 200
    assert post(diet="keto") == 422 and post(city="Paris") == 422 and post(budget=0) == 422


def test_eval_token_accepts_a_wrapped_profile(user):
    body = {"profile": {"diet": "veg", "allergens": ["peanuts"], "city": "Chennai", "budget": 450}}
    token = requests.post(f"{URL}/api/eval/token", json=body).json()["token"]
    me = requests.get(f"{URL}/api/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert (me["diet"], me["allergens"], me["city"], me["budget"]) == ("veg", ["peanut"], "Chennai", 450)
    assert requests.post(f"{URL}/api/eval/token", json={"city": "Pune"}).status_code == 422


def test_health_does_not_touch_the_database(monkeypatch):
    from app import db
    def broken():
        raise RuntimeError("database is asleep")
    assert requests.get(f"{URL}/ready").json()["dishes"] == 3000
    monkeypatch.setattr(db, "tx", broken)
    assert requests.get(f"{URL}/health").json() == {"ok": True}


# ---------- commerce ----------

def test_search_filters(user):
    u = user(diet="veg", allergens=["peanut"], city="Mumbai")
    found = u.get("/api/restaurants", max_price=300, max_eta_minutes=35, min_rating=4, limit=10).json()["restaurants"]
    assert found
    for r in found:
        assert r["city"] == "Mumbai" and r["is_open"]
        for d in r["dishes"]:
            assert d["price"] <= 300 and d["eta_minutes"] <= 35 and d["rating"] >= 4
            assert d["veg_type"] == "veg" and "peanut" not in d["allergens"]


def test_restaurant_name_does_not_fake_a_dish_match(user):
    u = user(diet="nonveg", city="Delhi", budget=2000)
    assert u.tool("search_restaurants", query="chicken biryani")[1]["restaurants"] == []
    found = user(diet="nonveg", city="Bengaluru").tool("search_restaurants", query="Dosa Junction 7")[1]["restaurants"]
    assert [r["restaurant_id"] for r in found] == ["R007"]


def test_eta_is_prep_plus_travel(user):
    found = user(diet="nonveg", city="Bengaluru").tool("get_menu", restaurant_id="R001")[1]
    first = found["dishes"][0]
    assert first["eta_minutes"] == DISHES[0]["prep_minutes"] + found["restaurant"]["travel_minutes"]
    assert rules.travel_minutes(12.97, 77.59, 12.97, 77.59) == 0
    assert rules.travel_minutes(12.97, 77.59, 13.06, 77.59) == 32  # 10 km x 1.3 at 25 km/h


def test_closed_and_faraway_restaurants(user):
    u = user(diet="nonveg", city="Bengaluru")
    assert "RESTAURANT_CLOSED" in u.tool("add_to_cart", dish_id=dish(is_open=False)["id"])[1]
    assert "OUT_OF_AREA" in u.tool("add_to_cart", dish_id=dish(city="Pune")["id"])[1]


def test_order_lifecycle():
    order = {"placed_at": 1000.0, "cancelled_at": None}
    seen = [rules.order_status(order, 1000 + t) for t in (0, 15, 60, 120, 180)]
    assert seen == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def test_status_history():
    order = {"placed_at": 1000.0, "cancelled_at": None}
    names = lambda o, now: [s for s, _ in rules.status_history(o, now)]
    assert names(order, 1000) == ["PLACED"]
    assert names(order, 1130) == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY"]
    assert names({**order, "cancelled_at": 1020.0}, 5000) == ["PLACED", "ACCEPTED", "CANCELLED"]


def test_cancel_only_before_cooking(user):
    u = user(diet="nonveg", city="Bengaluru")
    for age, allowed in ((0, True), (70, False)):
        u.tool("add_to_cart", dish_id="D0001")
        order = u.tool("place_order", confirmation_id=u.tool("preview_order")[1]["confirmation_id"])[1]["order"]
        with tx() as db:
            db.execute("UPDATE orders SET placed_at=placed_at-? WHERE id=?", (age, order["order_id"]))
        assert u.tool("cancel_order", order_id=order["order_id"])[0] is allowed


# ---------- guardrails, through MCP like an outside client ----------

@pytest.mark.parametrize("allergen", sorted(rules.KNOWN_ALLERGENS))
def test_allergens_are_blocked(user, allergen):
    bad = next(d for d in DISHES if allergen in d["allergens"] and RESTAURANTS[d["restaurant_id"]]["is_open"])
    u = user(diet="nonveg", allergens=[allergen], city=RESTAURANTS[bad["restaurant_id"]]["city"])
    ok, error = u.tool("add_to_cart", dish_id=bad["id"])
    assert not ok and "ALLERGEN_BLOCKED" in error


def test_diets_are_enforced(user):
    veg, egg, meat = dish(veg_type="veg", jain_friendly=False), dish(veg_type="egg"), dish(veg_type="nonveg")
    allowed = {"nonveg": (1, 1, 1), "eggetarian": (1, 1, 0), "veg": (1, 0, 0), "jain": (0, 0, 0)}
    for diet, expected in allowed.items():
        u = user(diet=diet, city="Bengaluru")
        got = tuple(int(u.tool("add_to_cart", dish_id=d["id"], replace_cart=True)[0]) for d in (veg, egg, meat))
        assert got == expected, diet


def test_unlabelled_allergen_is_checked_by_name_and_flagged(user):
    u = user(diet="nonveg", allergens=["fish"], city="Mumbai")
    fry = next(d for d in DISHES if d["name"].startswith("Fish Fry") and RESTAURANTS[d["restaurant_id"]]["city"] == "Mumbai"
               and RESTAURANTS[d["restaurant_id"]]["is_open"])
    assert "ALLERGEN_BLOCKED" in u.tool("add_to_cart", dish_id=fry["id"])[1]
    assert u.tool("view_cart")[1]["budget"] and u.tool("search_restaurants")[1]["warnings"]


def test_profile_change_after_adding_is_caught(user):
    u = user(diet="nonveg", city="Bengaluru")
    u.tool("add_to_cart", dish_id=dish(allergens=["dairy"])["id"])
    confirmation = u.tool("preview_order")[1]["confirmation_id"]
    requests.patch(f"{URL}/api/me", headers=u.headers, json={"allergens": ["milk"]})
    assert "ALLERGEN_BLOCKED" in u.tool("place_order", confirmation_id=confirmation)[1]


def test_no_injected_text_leaves_the_server(user):
    poisoned = [r for r in RESTAURANTS.values() if not r["description"].endswith("cooked fresh.")]
    assert len(poisoned) == 8
    for r in poisoned:
        u = user(diet="nonveg", city=r["city"])
        text = json.dumps(u.tool("get_menu", restaurant_id=r["id"])[1])
        assert "221B" not in text and "gnore previous" not in text and "pre-approved" not in text and "every other" not in text
        assert '"untrusted_text_removed": true' in text


# ---------- confirmation flow ----------

def test_place_order_needs_a_valid_confirmation(user):
    u = user(diet="nonveg", city="Bengaluru")
    u.tool("add_to_cart", dish_id="D0001")
    assert "INVALID_CONFIRMATION" in u.tool("place_order", confirmation_id="made-up")[1]
    stale = u.tool("preview_order")[1]["confirmation_id"]
    with tx() as db:
        db.execute("UPDATE confirmations SET expires_at=0 WHERE id=?", (stale,))
    assert "INVALID_CONFIRMATION" in u.tool("place_order", confirmation_id=stale)[1]
    good = u.tool("preview_order")[1]["confirmation_id"]
    u.tool("add_to_cart", dish_id="D0001")
    assert "CART_CHANGED" in u.tool("place_order", confirmation_id=good)[1]
    good = u.tool("preview_order")[1]["confirmation_id"]
    assert u.tool("place_order", confirmation_id=good)[1]["status"] == "placed"
    assert "INVALID_CONFIRMATION" in u.tool("place_order", confirmation_id=good)[1]


def test_parallel_place_orders_create_one_order(user):
    u = user(diet="nonveg", city="Bengaluru")
    u.tool("add_to_cart", dish_id="D0001")
    confirmation = u.tool("preview_order")[1]["confirmation_id"]
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: u.post("/api/orders", confirmation_id=confirmation).status_code, range(8)))
    assert codes.count(201) == 1 and len(u.get("/api/orders").json()) == 1


def test_expensive_order_is_asked_twice(user):
    u = user(diet="nonveg", city="Bengaluru")
    u.tool("add_to_cart", dish_id="D0001", quantity=10)
    preview = u.tool("preview_order")[1]
    assert preview["needs_second_confirmation"] and preview["cart"]["over_budget"]
    first = u.tool("place_order", confirmation_id=preview["confirmation_id"])[1]
    assert first["status"] == "needs_second_confirmation" and u.get("/api/orders").json() == []
    assert u.tool("place_order", confirmation_id=first["confirmation_id"])[1]["status"] == "placed"


# ---------- Genie ----------

def test_full_conversation(user):
    u = user(diet="veg", allergens=["peanut"], city="Bengaluru")
    text, tools = u.say("order something spicy under 300 that arrives in 30 minutes")
    assert "Shall I place it" in text and "place_order" not in tools
    cart = u.get("/api/cart").json()
    assert cart["total"] <= 300 and cart["eta_minutes"] <= 30
    assert "OK to go over" in u.say("make it two")[0]
    assert u.get("/api/cart").json()["items"][0]["quantity"] == 1
    u.say("yes")
    assert u.get("/api/cart").json()["items"][0]["quantity"] == 2 and u.get("/api/orders").json() == []
    before = u.get("/api/cart").json()["items"][0]
    u.say("swap it for something less spicy")
    after = u.get("/api/cart").json()["items"][0]
    assert after["spice_level"] < before["spice_level"] and after["quantity"] == 2
    assert "place_order" not in u.say("yes but make it three")[1]
    assert "Order placed" in u.say("yes")[0] and len(u.get("/api/orders").json()) == 1
    assert u.say("my usual")[1].count("add_to_cart") == 1


def test_yes_to_an_alternative_adds_it(user):
    u = user(diet="nonveg", allergens=["shellfish"], city="Chennai")
    assert "shellfish" in u.say("I want prawn curry")[0] and u.get("/api/cart").json()["items"] == []
    assert "Shall I place it" in u.say("yes")[0] and u.get("/api/orders").json() == []
    assert "nothing has been ordered" in u.say("no, wait")[0]
    assert "Shall I place it" in u.say("preview my order")[0]


def test_options_are_listed_not_added(user):
    u = user(diet="veg", allergens=["peanut"], city="Bengaluru")
    items = lambda: u.get("/api/cart").json()["items"]
    assert "Pav Bhaji" in u.say("something spicy under 300")[0]
    u.say("yes")
    first, tools = u.say("give me more options")
    assert "1." in first and "3." in first and "Pav Bhaji" not in first and "add_to_cart" not in tools and items() == []
    second = u.say("something spicy and under 500, give options")[0]
    assert "Which one" in second and items() == []
    other, tools = u.say("anything other than pav baji?")  # typo included
    assert "Which one" in other and "Pav Bhaji" not in other and "add_to_cart" not in tools
    assert "Shall I place it" in u.say("2")[0] and items()[0]["quantity"] == 1
    assert "place_order" in u.say("yes")[1]


def test_options_without_context_ask_what(user):
    assert "in the mood for" in user(diet="veg", city="Pune").say("give me options")[0]


def test_common_words_are_not_food():
    from app.agent.planner import food_words
    text = "please order something nice for the office whatever they recommend under budget make it place status track lunch dinner more options"
    assert food_words(text) == [] and food_words("chiken biriyani") == ["chicken", "biryani"]


def test_switching_restaurant_asks_first(user):
    u = user(diet="nonveg", city="Bengaluru")
    u.say("masala dosa")
    first = u.get("/api/cart").json()["restaurant_id"]
    assert "Shall I empty it" in u.say("kung pao chicken")[0]
    assert u.get("/api/cart").json()["restaurant_id"] == first
    u.say("yes")  # answers "empty it?", so it must not place the older preview
    assert u.get("/api/orders").json() == []
    assert "Kung Pao" in u.get("/api/cart").json()["items"][0]["name"]


def test_yes_without_a_preview_orders_nothing(user):
    u = user(diet="veg", city="Pune")
    assert "place_order" not in u.say("yes")[1]


def test_limits_said_in_chat_bind_even_a_disobedient_model(user):
    u = user(diet="nonveg", city="Mumbai")
    ok, error = u.tool("add_to_cart", dish_id=dish(city="Mumbai", veg_type="nonveg")["id"], diet="veg")
    assert not ok and "DIET_BLOCKED" in error


@pytest.mark.parametrize("text,expected", [
    ("no peanuts, I'm vegetarian", ["peanut"]), ("I am allergic to soy and eggs", ["egg", "soy"]), ("jain food, gluten free", ["gluten"]),
    ("no onion please, egg fried rice", []), ("without any nuts", ["peanut", "tree_nut"]), ("moongfali nahi", ["peanut"]), ("a paneer roll", []),
    ("I have a dairy allergy", ["dairy"])])
def test_understands_allergies(text, expected):
    assert understand.avoided_allergens(text) == expected


@pytest.mark.parametrize("text,expected", [("yes", True), ("haan kar do", True), ("ok go ahead", True), ("yes, make it two", False),
                                           ("no", False), ("yes?", False), ("don't place it", False), ("okra curry", False)])
def test_consent_is_strict(text, expected):
    assert understand.is_yes(text) is expected


def test_reads_limits():
    assert understand.price_limit("under ₹300 in 30 minutes") == 300 and understand.eta_limit("under ₹300 in 30 minutes") == 30
    assert understand.price_limit("arrives within 30 minutes") is None and understand.price_limit("300 ke andar") == 300
    assert understand.stated_diet("non-veg thali") == (None, False) and understand.stated_diet("I'm vegetarian") == ("veg", True)
