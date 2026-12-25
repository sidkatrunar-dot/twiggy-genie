"""All settings come from environment variables (see .env.example)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    """Tiny .env reader so local runs need no extra package. Real env vars win."""
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"'))


_load_dotenv()


def _env(name: str, default: str = "") -> str:
    """Pasted settings often carry a stray space or line break, which breaks keys and addresses."""
    return os.getenv(name, "").strip() or default


PORT = int(_env("PORT", "8000"))
DATABASE_URL = _env("DATABASE_URL", f"sqlite:///{ROOT / 'twiggy.db'}")
COOKIE_SECURE = _env("COOKIE_SECURE", "false").lower() == "true"

# Genie reaches the tools through the real MCP endpoint, like any other client.
GENIE_MCP_URL = _env("GENIE_MCP_URL", f"http://127.0.0.1:{PORT}/mcp")

# Any OpenAI-compatible endpoint with tool calling (Gemini, Groq, OpenRouter...).
LLM_BASE_URL = _env("LLM_BASE_URL", "").rstrip("/")
LLM_API_KEY = _env("LLM_API_KEY", "")
LLM_MODEL = _env("LLM_MODEL", "")
LLM_PRICE_IN = float(_env("LLM_PRICE_IN_PER_M", "0"))    # USD per 1M input tokens
LLM_PRICE_OUT = float(_env("LLM_PRICE_OUT_PER_M", "0"))  # USD per 1M output tokens

HIGH_VALUE_LIMIT = 2000        # rupees; above this we ask a second time
CONFIRMATION_TTL = 10 * 60     # seconds a preview stays valid
TOKEN_TTL = 60 * 24 * 3600     # seconds a bearer token stays valid
AVG_SPEED_KMPH = 25            # rider speed used for the ETA
ROAD_FACTOR = 1.3              # roads are longer than straight lines
SIM_SPEED = float(_env("SIM_SPEED", "1"))  # 10 = orders move 10x faster
