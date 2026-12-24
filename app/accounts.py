"""Users, passwords and bearer tokens."""
import hashlib
import hmac
import re
import secrets
import time

from . import config
from .db import Database
from .rules import CITY_CENTRES, RuleError, normalise_allergens, normalise_city

DIETS = ("veg", "jain", "eggetarian", "nonveg")


def _hash_password(password: str, salt: str) -> str:
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def clean_profile(data: dict) -> dict:
    """Validate the profile fields that are present in `data`."""
    out = {}
    if "diet" in data:
        diet = re.sub(r"[\s_-]", "", str(data["diet"]).lower())
        diet = {"vegetarian": "veg", "nonvegetarian": "nonveg", "egg": "eggetarian"}.get(diet, diet)
        if diet not in DIETS:
            raise RuleError("INVALID_DIET", f"diet must be one of {', '.join(DIETS)}.", 422)
        out["diet"] = diet
    if "allergens" in data:
        if not isinstance(data["allergens"], list):
            raise RuleError("INVALID_ALLERGENS", "allergens must be a list.", 422)
        out["allergens"] = normalise_allergens(data["allergens"])
    if "budget" in data:
        try:
            out["budget"] = int(data["budget"])
        except (TypeError, ValueError):
            out["budget"] = 0
        if not 1 <= out["budget"] <= 100_000:
            raise RuleError("INVALID_BUDGET", "budget must be between 1 and 100000 rupees.", 422)
    if "city" in data:
        out["city"] = normalise_city(data["city"])
        # No geocoder: the address is placed at the city centre (see ARCHITECTURE.md).
        out["lat"], out["lng"] = CITY_CENTRES[out["city"]]
    for key in ("name", "address"):
        if key in data:
            out[key] = str(data[key]).strip()[:200]
            if not out[key]:
                raise RuleError("INVALID_PROFILE", f"{key} cannot be empty.", 422)
    return out


def create_user(db: Database, profile: dict, email: str | None = None, password: str | None = None) -> str:
    p = {"name": "Guest", "city": "Bengaluru", "diet": "nonveg", "budget": 500, "allergens": [], **profile}
    p.setdefault("address", f"City centre, {p['city']}")
    p = clean_profile(p)
    user_id = "u_" + secrets.token_hex(8)
    stored = None
    if password is not None:
        email = (email or "").strip().lower()
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise RuleError("INVALID_EMAIL", "Enter a valid email address.", 422)
        if len(password) < 8:
            raise RuleError("WEAK_PASSWORD", "Use at least 8 characters.", 422)
        if db.one("SELECT id FROM users WHERE email=?", (email,)):
            raise RuleError("EMAIL_TAKEN", "An account with this email already exists.")
        salt = secrets.token_hex(16)
        stored = f"{salt}${_hash_password(password, salt)}"
    db.execute("INSERT INTO users VALUES (?,?,?,?,?,?,?,?,?,?,?)",
               (user_id, email or f"{user_id}@eval.invalid", stored, p["name"], p["address"], p["city"],
                p["lat"], p["lng"], p["diet"], p["budget"], time.time()))
    _save_allergens(db, user_id, p["allergens"])
    return user_id


DEMO = ("demo@twiggy.test", "genie-demo-2026")  # public on purpose: the reviewers' login in the README


def ensure_demo_user(db: Database) -> None:
    if not db.one("SELECT id FROM users WHERE email=?", (DEMO[0],)):
        create_user(db, {"name": "Demo", "address": "12 MG Road", "city": "Bengaluru", "diet": "veg",
                         "allergens": ["peanut"], "budget": 500}, *DEMO)


def _save_allergens(db: Database, user_id: str, allergens: list[str]) -> None:
    db.execute("DELETE FROM user_allergens WHERE user_id=?", (user_id,))
    for allergen in allergens:
        db.execute("INSERT INTO user_allergens VALUES (?,?)", (user_id, allergen))


def update_profile(db: Database, user_id: str, data: dict) -> None:
    changes = clean_profile(data)
    if "allergens" in changes:
        _save_allergens(db, user_id, changes.pop("allergens"))
    for column, value in changes.items():  # column names come from clean_profile, not the request
        db.execute(f"UPDATE users SET {column}=? WHERE id=?", (value, user_id))


def get_user(db: Database, user_id: str) -> dict:
    user = db.one("SELECT id,email,name,address,city,lat,lng,diet,budget FROM users WHERE id=?", (user_id,))
    rows = db.all("SELECT allergen FROM user_allergens WHERE user_id=? ORDER BY allergen", (user_id,))
    return {**user, "allergens": [r["allergen"] for r in rows]}


def check_login(db: Database, email: str, password: str) -> str:
    row = db.one("SELECT id,password_hash FROM users WHERE email=?", (email.strip().lower(),))
    # Hash even when the user is unknown, so timing does not reveal who has an account.
    salt, _, expected = ((row and row["password_hash"]) or "00" * 16 + "$").partition("$")
    if not hmac.compare_digest(_hash_password(password, salt), expected):
        raise RuleError("BAD_LOGIN", "Wrong email or password.", 401)
    return row["id"]


def issue_token(db: Database, user_id: str, kind: str) -> str:
    token = "twg_" + secrets.token_urlsafe(32)
    db.execute("INSERT INTO tokens VALUES (?,?,?,?)",
               (_token_hash(token), user_id, kind, time.time() + config.TOKEN_TTL))
    return token


def user_for_token(db: Database, token: str) -> str | None:
    row = db.one("SELECT user_id FROM tokens WHERE token_hash=? AND expires_at>?", (_token_hash(token), time.time()))
    return row["user_id"] if row else None


def revoke_token(db: Database, token: str) -> None:
    db.execute("DELETE FROM tokens WHERE token_hash=?", (_token_hash(token),))
