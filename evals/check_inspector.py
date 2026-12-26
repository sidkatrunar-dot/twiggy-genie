"""Drives the live MCP server with the official MCP Inspector (command-line mode).

    python evals/check_inspector.py --url https://twiggy-genie-zydl.onrender.com

Proves that a client we did not write can list the tools and complete an order.
Needs Node.js 22.19 or newer. Saves evals/inspector-check.json, never the token.
"""
import argparse
import json
import shutil
import subprocess
import urllib.request
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="https://twiggy-genie-zydl.onrender.com")
    base = parser.parse_args().url.rstrip("/")
    npx = shutil.which("npx")
    if not npx:
        raise SystemExit("npx was not found. Install Node.js 22.19 or newer.")

    profile = json.dumps({"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}).encode()
    request = urllib.request.Request(f"{base}/api/eval/token", profile, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=120) as response:  # long, because a free host may be asleep
        token = json.loads(response.read())["token"]

    steps = []

    def inspector(*args):
        command = [npx, "-y", "@modelcontextprotocol/inspector", "--cli", f"{base}/mcp", "--transport", "http",
                   "--header", f"Authorization: Bearer {token}", *args, "--format", "json"]
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        try:
            data = json.loads(done.stdout[done.stdout.index("{"):])
            data = data.get("result", data)
        except ValueError:
            data = {}
        steps.append({"command": " ".join(args), "exit_code": done.returncode, "result": data,
                      "stderr": done.stderr.replace(token, "***")[-600:]})
        return data

    def tool(name, **args):
        flags = [part for key, value in args.items() for part in ("--tool-arg", f"{key}={value}")]
        return inspector("--method", "tools/call", "--tool-name", name, *flags).get("structuredContent") or {}

    ok = False
    try:
        names = [t["name"] for t in inspector("--method", "tools/list").get("tools", [])]
        print(f"Tools seen by MCP Inspector ({len(names)}): {', '.join(names)}")
        found = tool("search_restaurants", query="dosa")
        dish = found["restaurants"][0]["dishes"][0]
        print("Search found:", dish["name"], dish["price"])
        print("Cart total:", tool("add_to_cart", dish_id=dish["dish_id"])["total"])
        confirmation = tool("preview_order")["confirmation_id"]
        placed = tool("place_order", confirmation_id=confirmation)
        print("Order:", placed["status"])
        ok = len(names) == 8 and placed["status"] == "placed"
    except (KeyError, IndexError) as e:
        print("Stopped: the last answer had no", e)
        print(steps[-1]["stderr"])
    finally:
        out = Path(__file__).parent / "inspector-check.json"
        out.write_text(json.dumps({"ok": ok, "url": base, "steps": steps}, indent=1, ensure_ascii=False), encoding="utf-8")
    print("INSPECTOR CHECK PASSED" if ok else "INSPECTOR CHECK FAILED")


if __name__ == "__main__":
    main()
