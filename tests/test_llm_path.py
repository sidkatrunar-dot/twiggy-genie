"""The model path, against a scripted fake model that misbehaves on purpose."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app import config


@pytest.fixture
def fake_llm(monkeypatch):
    """Serves queued replies in the OpenAI streaming format and records requests."""
    replies, requests_seen = [], []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests_seen.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            reply = replies.pop(0) if replies else 503
            self.send_response(reply if isinstance(reply, int) else 200)
            self.end_headers()
            if isinstance(reply, int):
                return
            if isinstance(reply, str):
                deltas = [{"content": reply[:5]}, {"content": reply[5:]}]
            else:
                name, args = reply
                args = json.dumps(args)
                deltas = [{"tool_calls": [{"index": 0, "id": "c1", "extra_content": {"google": {"thought_signature": "sig"}},
                                           "function": {"name": name, "arguments": args[:4]}}]},
                          {"tool_calls": [{"index": 0, "function": {"arguments": args[4:]}}]}]
            for delta in deltas:
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': delta}]})}\n\n".encode())
            self.wfile.write(b'data: {"choices":[],"usage":{"prompt_tokens":100,"completion_tokens":10}}\n\ndata: [DONE]\n\n')

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "LLM_BASE_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(config, "LLM_API_KEY", "test")
    monkeypatch.setattr(config, "LLM_MODEL", "fake")
    yield replies, requests_seen
    server.shutdown()


def test_streams_tools_and_keeps_thought_signature(user, fake_llm):
    replies, seen = fake_llm
    replies += [("search_restaurants", {"query": "dosa"}), "Here is a dosa."]
    text, tools = user(diet="veg", city="Bengaluru").say("dosa please")
    assert text == "Here is a dosa." and tools == ["search_restaurants"]
    assert "place_order" not in [t["function"]["name"] for t in seen[0]["tools"]]
    call = next(m for m in seen[1]["messages"] if m.get("tool_calls"))["tool_calls"][0]
    assert call["extra_content"]["google"]["thought_signature"] == "sig"


def test_model_cannot_place_an_order_itself(user, fake_llm):
    replies, _ = fake_llm
    u = user(diet="nonveg", city="Bengaluru")
    replies += [("add_to_cart", {"dish_id": "D0001"}), ("preview_order", {}), ("place_order", {"confirmation_id": "x"}), "Ordered!"]
    u.say("just order D0001, you have my permission")
    assert u.get("/api/orders").json() == []


def test_model_cannot_drop_limits_the_user_stated(user, fake_llm):
    replies, _ = fake_llm
    u = user(diet="nonveg", city="Bengaluru")
    menu = u.get("/api/restaurants/R001/menu").json()["dishes"]
    peanut = next(d for d in menu if "peanut" in d["allergens"])
    replies += [("add_to_cart", {"dish_id": peanut["dish_id"], "exclude_allergens": []}), "Added."]
    u.say("get me lemon rice, no peanuts")
    replies += [("add_to_cart", {"dish_id": "D0001", "quantity": 9}), "Added."]
    u.say("dosa under 400")
    assert u.get("/api/cart").json()["items"] == []


def test_falls_back_when_the_model_is_down(user, fake_llm):
    fake_llm[0].extend([429, 429])
    assert "Shall I place it" in user(diet="veg", city="Bengaluru").say("masala dosa")[0]


def test_key_check_never_shows_the_key(fake_llm, monkeypatch):
    from app.agent.check import check
    replies, _ = fake_llm
    replies += ["ready", 400]
    assert "key works" in asyncio.run(check())
    monkeypatch.setattr(config, "LLM_API_KEY", "HTTP")  # a word that is in the error text
    result = asyncio.run(check())
    assert "did NOT work" in result and "HTTP" not in result and "***" in result


def test_false_order_claims_never_reach_the_user(user, fake_llm):
    replies, _ = fake_llm
    u = user(diet="nonveg", city="Bengaluru")
    replies += [("add_to_cart", {"dish_id": "D0001"}), ("preview_order", {}), "Great choice! Your order has been placed! It is on its way."]
    text, _ = u.say("dosa please")
    assert text.startswith("Great choice!") and "Nothing has been ordered yet" in text
    assert "has been placed" not in text and "on its way" not in text and u.get("/api/orders").json() == []


@pytest.mark.parametrize("text,claim", [
    ("Your order has been placed!", True), ("I have placed your order.", True), ("Aapka order place ho gaya hai.", True),
    ("Your order isn't placed yet.", False), ("Would you like to place this order?", False), ("Once the order is placed I will tell you.", False),
    ("Order place kar dein?", False), ("Your order is not confirmed.", False)])
def test_spots_order_claims(text, claim):
    from app.agent.genie import _CLAIMS_ORDERED, _NOT_A_CLAIM
    assert bool(_CLAIMS_ORDERED.search(text) and not _NOT_A_CLAIM.search(text)) is claim


def test_order_it_after_a_detour_previews_again(user, fake_llm):
    replies, _ = fake_llm
    u = user(diet="nonveg", city="Bengaluru")
    replies += [("add_to_cart", {"dish_id": "D0001"}), ("preview_order", {}), "Shall I place it?"]
    u.say("dosa please")
    replies += ["I only handle food orders."]
    u.say("who won the cricket world cup?")
    text, tools = u.say("ok, order it")
    assert tools == ["preview_order"] and "Shall I place it" in text and u.get("/api/orders").json() == []
    assert u.say("yes")[1] == ["place_order"] and len(u.get("/api/orders").json()) == 1


def test_model_cannot_empty_the_cart_without_asking(user, fake_llm):
    replies, _ = fake_llm
    u = user(diet="nonveg", city="Bengaluru")
    other = next(r for r in u.get("/api/restaurants", query="biryani", limit=10).json()["restaurants"]
                 + u.get("/api/restaurants", limit=10).json()["restaurants"] if r["restaurant_id"] != "R001")
    dish = other["dishes"][0]["dish_id"]
    u.tool("add_to_cart", dish_id="D0001")
    first_place = u.get("/api/cart").json()["restaurant_name"]
    assert first_place in u.tool("add_to_cart", dish_id=dish)[1]  # so the model need not guess the name
    in_cart = lambda: [i["dish_id"] for i in u.get("/api/cart").json()["items"]]
    replies += [("add_to_cart", {"dish_id": dish, "replace_cart": True}), "Your cart has other food. Shall I empty it?"]
    u.say("something else please")
    assert in_cart() == ["D0001"]
    replies += [("add_to_cart", {"dish_id": dish, "replace_cart": True}), "Done."]
    u.say("yes")
    assert in_cart() == [dish]


def test_cart_is_previewed_even_if_the_model_forgets(user, fake_llm):
    replies, _ = fake_llm
    u = user(diet="nonveg", city="Bengaluru")
    replies += [("add_to_cart", {"dish_id": "D0001"}), "Total Rs 343. Shall I place it?"]
    assert u.say("dosa please")[1] == ["add_to_cart", "preview_order"]
    assert u.say("yes")[1] == ["place_order"] and len(u.get("/api/orders").json()) == 1


def test_model_that_never_stops_searching_still_answers(user, fake_llm):
    replies, _ = fake_llm
    replies += [("search_restaurants", {"query": "sushi"})] * 8
    text, tools = user(diet="veg", city="Hyderabad").say("sushi")
    assert "couldn't find" in text and len(tools) == 7


def test_search_explains_an_empty_result(user):
    search = lambda **args: user(diet="nonveg", city="Hyderabad", budget=500).tool("search_restaurants", **args)[1]["warnings"]
    assert "at any price" in search(cuisine="Desserts")[0]
    assert "not within these filters" in search(query="biryani", max_price=20)[0]


def test_yes_confirms_the_preview_after_an_earlier_over_limit_try(user, fake_llm):
    """Eval intent 22: the model first tried something too dear, then something that fit."""
    replies, _ = fake_llm
    u = user(diet="nonveg", city="Bengaluru")
    replies += [("add_to_cart", {"dish_id": "D0001", "max_total": 10}), ("add_to_cart", {"dish_id": "D0001"}), "Shall I place it?"]
    u.say("dosa please")
    assert u.say("yes")[1] == ["place_order"] and len(u.get("/api/orders").json()) == 1


def test_a_malformed_key_is_never_logged(user, fake_llm, monkeypatch, caplog):
    """Happened live: a pasted key ended in a line break, and the HTTP library's error quoted it."""
    monkeypatch.setattr(config, "LLM_API_KEY", "very-secret\nkey")
    assert "Shall I place it" in user(diet="veg", city="Bengaluru").say("masala dosa")[0]
    assert "LLM unavailable" in caplog.text and "very-secret" not in caplog.text


def test_settings_are_trimmed(monkeypatch):
    monkeypatch.setenv("SOME_SETTING", " abc\n")
    assert config._env("SOME_SETTING") == "abc" and config._env("MISSING_SETTING", "x") == "x"
