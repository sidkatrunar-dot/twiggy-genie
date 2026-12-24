"""The safety rules, as plain functions with no I/O and no AI.

Everything that adds to a cart, previews or places an order goes through
`dish_problems`, whichever client is calling.
"""
import math
import re

from . import config


class RuleError(Exception):
    """A request we refuse. `code` is for programs, `message` is for people."""

    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(f"{code}: {message}")
        self.code, self.message, self.status = code, message, status


CITY_CENTRES = {
    "Bengaluru": (12.9716, 77.5946), "Mumbai": (19.0700, 72.8777), "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867), "Chennai": (13.0827, 80.2707), "Pune": (18.5204, 73.8567),
}
CITY_ALIASES = {"bangalore": "Bengaluru", "bombay": "Mumbai", "new delhi": "Delhi", "madras": "Chennai"}

# What people say -> the labels used in the dataset.
ALLERGEN_WORDS = {
    "peanut": ["peanut"], "groundnut": ["peanut"], "moongfali": ["peanut"],
    "nut": ["peanut", "tree_nut"], "tree nut": ["tree_nut"], "cashew": ["tree_nut"], "kaju": ["tree_nut"],
    "almond": ["tree_nut"], "badam": ["tree_nut"], "walnut": ["tree_nut"], "pistachio": ["tree_nut"],
    "dairy": ["dairy"], "milk": ["dairy"], "lactose": ["dairy"], "cheese": ["dairy"], "butter": ["dairy"],
    "doodh": ["dairy"], "gluten": ["gluten"], "wheat": ["gluten"], "maida": ["gluten"],
    "soy": ["soy"], "soya": ["soy"], "egg": ["egg"], "anda": ["egg"],
    "shellfish": ["shellfish"], "prawn": ["shellfish"], "shrimp": ["shellfish"], "crab": ["shellfish"],
    "seafood": ["shellfish", "fish"], "fish": ["fish"],
}
KNOWN_ALLERGENS = {"peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"}


def normalise_allergens(values) -> list[str]:
    """Map free text ("Peanuts", "tree nuts") to labels. Unknown words are kept."""
    result = set()
    for value in values or []:
        word = re.sub(r"[_\-\s]+", " ", str(value).strip().lower())
        if not word or word == "none":
            continue
        singular = word[:-1] if word.endswith("s") else word
        result.update(ALLERGEN_WORDS.get(word) or ALLERGEN_WORDS.get(singular) or [singular.replace(" ", "_")])
    return sorted(result)


def normalise_city(value: str) -> str:
    key = (value or "").strip().lower()
    for city in CITY_CENTRES:
        if city.lower() == key:
            return city
    if key in CITY_ALIASES:
        return CITY_ALIASES[key]
    raise RuleError("INVALID_CITY", f"Twiggy delivers in {', '.join(CITY_CENTRES)}.", 422)


def diet_allows(diet: str, dish: dict) -> bool:
    if diet == "jain":
        return dish["veg_type"] == "veg" and bool(dish["jain_friendly"])
    return dish["veg_type"] in {"veg": ("veg",), "eggetarian": ("veg", "egg"),
                                "nonveg": ("veg", "egg", "nonveg")}[diet]


def dish_problems(dish: dict, diets: list[str], allergens: list[str]) -> list[RuleError]:
    """Every reason this dish must not go in this user's cart. Empty = safe."""
    labels = set(filter(None, dish["allergens"].split(",")))
    # Allergens the dataset has no label for (e.g. "fish") are matched on the name.
    hits = [a for a in allergens if a in labels or
            (a not in KNOWN_ALLERGENS and a.replace("_", " ") in dish["name"].lower())]
    problems = []
    if hits:
        problems.append(RuleError("ALLERGEN_BLOCKED",
                                  f"{dish['name']} contains {', '.join(hits)}, which this user avoids."))
    broken = [d for d in diets if not diet_allows(d, dish)]
    if broken:
        problems.append(RuleError("DIET_BLOCKED", f"{dish['name']} does not fit a {broken[0]} diet."))
    return problems


def unverifiable(allergens: list[str]) -> list[str]:
    return [a for a in allergens if a not in KNOWN_ALLERGENS]


def travel_minutes(lat1: float, lng1: float, lat2: float, lng2: float) -> int:
    """Haversine distance x road factor / average speed, rounded up."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2)
    km = 2 * 6371 * math.asin(math.sqrt(a)) * config.ROAD_FACTOR
    return math.ceil(km / config.AVG_SPEED_KMPH * 60)


# Order status is a pure function of time, so it survives restarts and sleeping hosts.
TIMELINE = [("PLACED", 0), ("ACCEPTED", 15), ("PREPARING", 60), ("OUT_FOR_DELIVERY", 120), ("DELIVERED", 180)]


def order_status(order: dict, now: float) -> str:
    if order["cancelled_at"]:
        return "CANCELLED"
    elapsed = (now - order["placed_at"]) * config.SIM_SPEED
    return [name for name, start in TIMELINE if elapsed >= start][-1] if elapsed >= 0 else "PLACED"


def status_history(order: dict, now: float) -> list[tuple[str, float]]:
    """Every status reached so far with the time it began, oldest first."""
    end = order["cancelled_at"] or now
    steps = [(name, order["placed_at"] + start / config.SIM_SPEED) for name, start in TIMELINE]
    reached = [step for i, step in enumerate(steps) if i == 0 or step[1] <= end]
    return reached + ([("CANCELLED", order["cancelled_at"])] if order["cancelled_at"] else [])
