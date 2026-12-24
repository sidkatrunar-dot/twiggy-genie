"""The model path, against a scripted fake model that misbehaves on purpose."""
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
