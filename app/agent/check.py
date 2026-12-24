"""`python -m app.agent.check`: does the AI key work? Uses one tiny request and never prints the key.

The result also goes to ai-check.log, which Git ignores.
"""
import asyncio

from .. import config
from . import llm


async def check() -> str:
    if not llm.configured():
        return "AI: no key in .env yet, so Genie will use its rule-based planner."

    async def ignore(_):
        pass
    try:
        await llm.chat([{"role": "user", "content": "Reply with the word ready."}], [], ignore, {})
        return f"AI: key works, using {config.LLM_MODEL}."
    except llm.LLMError as e:
        return f"AI: the key did NOT work with {config.LLM_MODEL}. {str(e).replace(config.LLM_API_KEY, '***')}"


if __name__ == "__main__":
    result = asyncio.run(check())
    print("      " + result)
    (config.ROOT / "ai-check.log").write_text(result + "\n", encoding="utf-8")
