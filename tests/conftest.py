import os
import socket
import tempfile
import threading
import time

# Set before `app` is imported: a throwaway database, a free port, no LLM, fast orders.
with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    PORT = s.getsockname()[1]
os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.mkdtemp()}/test.db")
os.environ.update(PORT=str(PORT), LLM_API_KEY="", SIM_SPEED="1", GENIE_MCP_URL=f"http://127.0.0.1:{PORT}/mcp")

import json

import pytest
import requests
import uvicorn

URL = f"http://127.0.0.1:{PORT}"


class User:
    """A fresh eval user talking to a real running server."""

    def __init__(self, **profile):
        self.token = requests.post(f"{URL}/api/eval/token", json=profile).json()["token"]
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.conversation = None

    def get(self, path, **params):
        return requests.get(URL + path, headers=self.headers, params=params)

    def post(self, path, **body):
        return requests.post(URL + path, headers=self.headers, json=body)

    def tool(self, name, **args):
        """Call an MCP tool over HTTP. Returns (ok, data or error text)."""
        import anyio
        from mcp import Client
        from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

        async def call():
            async with create_mcp_http_client(headers=self.headers) as http:
                async with Client(streamable_http_client(f"{URL}/mcp", http_client=http)) as client:
                    result = await client.call_tool(name, args)
                    return (not result.is_error), result.structured_content or result.content[0].text
        return anyio.run(call)

    def say(self, text):
        response = requests.post(f"{URL}/api/chat", headers=self.headers,
                                 json={"message": text, "conversation_id": self.conversation})
        events = [json.loads(line[5:]) for line in response.content.decode().splitlines() if line.startswith("data:")]
        self.conversation = next(e["id"] for e in events if e["type"] == "conversation")
        return "".join(e["delta"] for e in events if e["type"] == "text"), [e["name"] for e in events if e["type"] == "tool_start"]


@pytest.fixture(scope="session", autouse=True)
def server():
    instance = uvicorn.Server(uvicorn.Config("app.web:app", port=PORT, log_level="warning"))
    threading.Thread(target=instance.run, daemon=True).start()
    while not instance.started:
        time.sleep(0.05)
    yield
    instance.should_exit = True


@pytest.fixture
def user():
    return User
