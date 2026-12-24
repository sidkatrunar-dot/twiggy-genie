"""Rule-based Genie: used when no LLM is configured or its quota runs out.

It knows fewer phrasings than the model but uses the same tools and the same
safety code, so the live link keeps working.
"""
import difflib
import json
import re

from ..config import ROOT
from . import understand
from .toolbox import ToolBox

NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
           "ek": 1, "do": 2, "teen": 3, "char": 4, "paanch": 5, "couple": 2}
CUISINES = {"south indian": "South Indian", "north indian": "North Indian", "chinese": "Chinese", "street food": "Street Food",
            "healthy": "Healthy", "light": "Healthy", "seafood": "Seafood", "dessert": "Desserts", "sweet": "Desserts",
            "meetha": "Desserts"}
SIZES = {"combo", "large", "regular", "special", "coastal", "veg"}
_singular = lambda w: w[:-1] if len(w) > 3 and w.endswith("s") else w
FOOD_WORDS = {_singular(w) for d in json.loads((ROOT / "data" / "dishes.json").read_text(encoding="utf-8"))
              for w in re.findall(r"[a-z]+", d["name"].lower())} - SIZES

ASK_WHAT = ("Happy to help! What are you in the mood for? A dish or cuisine is enough, "
            "for example \"dosa\", \"something spicy under 300\" or \"a dessert\".")


WANTS_OPTIONS = re.compile(r"\b(options?|choices|suggestions?|show me|(?:something|anything|what) else|(?:other|rather) than|except|"
                           r"apart from|besides|kuch aur)\b")
_NOT_THIS = re.compile(r"\b(?:other than|rather than|except|apart from|besides)\b([^,.?]*)")
_PICK = re.compile(r"^(?:option|number|the|add|i want|give me)?\s*(?:the )?(1|2|3|first|second|third)(?: one| option)?(?: please)?[.!]?$")


def food_words(text: str) -> list[str]:
    """Food words in the text, forgiving small typos ("baji" -> "bhaji")."""
    found = []
    for word in map(_singular, re.findall(r"[a-z]+", understand.without_avoided(text))):
        if word in FOOD_WORDS:
            found.append(word)
        elif len(word) >= 4:
            found += difflib.get_close_matches(word, FOOD_WORDS, n=1, cutoff=0.85)
    return found


def unwanted_words(text: str) -> set[str]:
    """What the user does not want: "other than pav bhaji" -> {"pav", "bhaji"}."""
    match = _NOT_THIS.search(text)
    return set(food_words(match.group(1))) if match else set()


def quantity(text: str) -> int | None:
    text = re.sub(r"(?:under|below|within|less than|max|upto|up to|budget|₹|rs\.?)\s*(?:rs\.?|₹)?\s*\d+|\d+\s*(?:min\w*|rs|rupees|ke andar|se kam)",
                  " ", understand.clean(text))
    text = re.sub(r"\bfrom [^,.]+", " ", text)
    digits = re.search(r"\b(\d{1,2})\b", text)
    if digits:
        return int(digits.group(1))
    return next((NUMBERS[w] for w in re.findall(r"[a-z]+", text) if w in NUMBERS and w not in ("do", "one")), None)


def describe(dish: dict, restaurant: dict) -> str:
    return (f"**{dish['name']}** from {restaurant['name']}: ₹{dish['price']}, "
            f"{dish['eta_minutes']} min, spice {dish['spice_level']}/5, rated {dish['rating']}")


def preview_text(preview: dict) -> str:
    cart = preview["cart"]
    lines = [f"- {i['quantity']} × {i['name']}: ₹{i['line_total']}" for i in cart["items"]]
    notes = [f"\nNote: this is over your usual budget of ₹{cart['budget']}."] if cart["over_budget"] else []
    if preview["needs_second_confirmation"]:
        notes.append("\nIt is also above ₹2,000, so I'll ask you once more before ordering.")
    return (f"Here's your order from **{cart['restaurant_name']}**:\n" + "\n".join(lines)
            + f"\n\n**Total ₹{cart['total']}**, about {cart['eta_minutes']} min to {preview['deliver_to']}."
            + "".join(notes) + "\n\nShall I place it? (yes / no)")


async def reply(tools: ToolBox) -> str:
    text = understand.clean(tools.text)
    if understand.wants_cancel(text):
        ok, order = await tools.call("track_order")
        if ok:
            ok, order = await tools.call("cancel_order", {"order_id": order["order_id"]})
        return "Your order is cancelled." if ok else f"I couldn't cancel: {order['error'].split(': ', 1)[-1]}"
    if re.search(r"\b(track|status|where('s| is)|kahan|kab)\b", text):
        ok, order = await tools.call("track_order")
        return f"Your order from {order['restaurant_name']} is **{order['status'].replace('_', ' ').lower()}**." if ok \
            else "You have no orders yet."
    offer, names = tools.state.pop("offer", None), tools.state.pop("names", [])
    if offer and understand.is_yes(text):
        ok, result = await tools.call("add_to_cart", offer)
        if not ok and "CART_CONFLICT" in result["error"]:
            tools.state["offer"] = {**offer, "replace_cart": True}
            return "Your cart has food from another restaurant. Shall I empty it and start with this?"
        return await _preview(tools, ok, result, "Done, added.")
    chosen = next((n for n in names if n.lower() in text), names[0] if names and understand.is_yes(text) else None)
    if chosen:
        return await _find_and_add(tools, f"from {chosen}")
    options = tools.state.pop("options", [])
    picked = _picked_option(text, options)
    if picked:
        ok, result = await tools.call("add_to_cart", {"dish_id": picked["dish_id"], "quantity": 1})
        if not ok and "CART_CONFLICT" in result["error"]:
            tools.state["offer"] = {"dish_id": picked["dish_id"], "quantity": 1, "replace_cart": True}
            return f"Your cart has food from another restaurant. Shall I empty it and start with {picked['name']}?"
        return await _preview(tools, ok, result, f"Added {picked['name']}.")
    if options and understand.is_yes(text):
        tools.state["options"] = options
        return "Which one would you like: 1, 2 or 3?"
    if WANTS_OPTIONS.search(text) and not re.search(r"\b(swap|replace)\b", text):
        return await _offer_options(tools, text)
    _, cart = await tools.call("view_cart")
    if re.match(r"(no|nahi|nope|not yet)\b", text) and not understand.stated_diet(text)[0] and not food_words(text):
        return "No problem, nothing has been ordered. Tell me what to change."
    if cart.get("items"):
        if understand.is_yes(text) or re.search(r"\b(p?review|checkout|place|order (it|this))\b", text):
            ok, preview = await tools.call("preview_order")
            return preview_text(preview) if ok else f"I couldn't prepare the order. {preview['error'].split(': ', 1)[-1]}"
        edited = await _edit_cart(tools, text, cart)
        if edited:
            return edited
    return await _find_and_add(tools, text)


def _picked_option(text: str, options: list[dict]) -> dict | None:
    match = _PICK.match(text)
    if match:
        index = {"first": 1, "second": 2, "third": 3}.get(match.group(1)) or int(match.group(1))
        return options[index - 1] if index <= len(options) else None
    words = set(food_words(text))
    if not words or WANTS_OPTIONS.search(text):
        return None
    named = [o for o in options if words <= set(food_words(o["name"]))]
    return named[0] if len(named) == 1 else None


async def _offer_options(tools: ToolBox, text: str) -> str:
    """List up to three different dishes and add nothing. Remembers the last search for "more options"."""
    unwanted = unwanted_words(text)
    filters = _filters(_NOT_THIS.sub(" ", text))
    if filters or tools.turn_diet or understand.price_limit(text) or tools.max_eta:
        filters, tools.state["shown"] = filters or {}, []
    else:
        filters = tools.state.get("last_search")
    if filters is None:
        return ASK_WHAT
    tools.state["last_search"] = filters
    _, found = await tools.call("search_restaurants", {**filters, "limit": 10})
    if "error" in found:
        return "I can't reach the menu right now. Please try again in a moment."
    shown, options, lines = tools.state.setdefault("shown", []), [], []
    dishes = [(d, r) for rank in range(3) for r in found["restaurants"] for d in r["dishes"][rank:rank + 1]]
    for dish, place in dishes:
        kind = " ".join(sorted(set(food_words(dish["name"]))))  # "Pav Bhaji (Large)" and "Pav Bhaji" are one kind
        if kind in shown or (unwanted and unwanted <= set(kind.split())):
            continue
        shown.append(kind)
        options.append({"dish_id": dish["dish_id"], "name": dish["name"]})
        lines.append(f"{len(options)}. {describe(dish, place)}")
        if len(options) == 3:
            break
    if not options:
        tools.state["shown"] = []
        return "I have no other options for that. Would you like to try a different dish, cuisine or price?"
    tools.state["options"] = options
    return "Here are some options:\n" + "\n".join(lines) + "\n\nWhich one would you like? Nothing is added yet."


def _filters(text: str) -> dict | None:
    """Search arguments found in the text, or None when it names no food, cuisine or taste."""
    words = food_words(text)
    cuisine = next((c for key, c in CUISINES.items() if re.search(rf"\b{key}", understand.without_avoided(text))), None)
    spicy = bool(re.search(r"\b(spicy|teekha|tikha|hot)\b", text)) and "less spicy" not in text
    if not (words or cuisine or spicy):
        return None
    return {"query": " ".join(words), "cuisine": cuisine, "min_spice": 3 if spicy else None}


async def _edit_cart(tools: ToolBox, text: str, cart: dict) -> str | None:
    words = set(food_words(text))
    target = next((i for i in cart["items"] if words & set(food_words(i["name"]))), cart["items"][-1])
    if re.search(r"\b(swap|replace|change|instead|less spicy|milder|kam teekha)\b", text):
        search = {"query": cart["restaurant_name"], "limit": 1}
        if re.search(r"less spicy|milder|mild|kam teekha", text):
            if target["spice_level"] == 0:
                return f"{target['name']} is already not spicy at all. Would you like a different dish?"
            search["max_spice"] = target["spice_level"] - 1
        wanted = re.search(r"\b(?:for|with|to)\b(.*)", text)
        dish_words = food_words(wanted.group(1)) if wanted else []
        ok, found = await tools.call("search_restaurants", {**search, "query": f"{search['query']} {' '.join(dish_words)}"})
        options = [d for r in found.get("restaurants", []) for d in r["dishes"]
                   if set(food_words(d["name"])) != set(food_words(target["name"]))]
        if not options:
            return f"{cart['restaurant_name']} has nothing suitable to swap in. Shall I look at other restaurants?"
        await tools.call("add_to_cart", {"dish_id": target["dish_id"], "quantity": 0, "mode": "set"})
        ok, result = await tools.call("add_to_cart", {"dish_id": options[0]["dish_id"], "quantity": target["quantity"]})
        if not ok:
            await tools.call("add_to_cart", {"dish_id": target["dish_id"], "quantity": target["quantity"], "mode": "set"})
        return await _preview(tools, ok, result, f"Swapped {target['name']} for {options[0]['name']}.")
    if re.search(r"\b(remove|delete|hata|hatao)\b", text):
        ok, result = await tools.call("add_to_cart", {"dish_id": target["dish_id"], "quantity": 0, "mode": "set"})
        return await _preview(tools, ok, result, f"Removed {target['name']}.") if result.get("items") else "Your cart is empty now."
    count = quantity(text)
    if count and re.search(r"\b(make (it|that|them)|kar do|karo)\b", text):
        ok, result = await tools.call("add_to_cart", {"dish_id": target["dish_id"], "quantity": count, "mode": "set"})
        return await _preview(tools, ok, result, f"Made it {count}.")
    return None


async def _find_and_add(tools: ToolBox, text: str) -> str:
    source = re.search(r"\bfrom ([^,.?]+?)(?: whatever|,|\.|\?|$)", text)
    usual = bool(re.search(r"\b(usual|same as last|hamesha)\b", text))
    source = source or re.search(r"\busual (?:at|from) ([^,.?]+)", text)
    words = food_words(text)
    if source and not usual:
        words = [w for w in words if w not in map(_singular, source.group(1).split())]
    cuisine = next((c for key, c in CUISINES.items() if re.search(rf"\b{key}", understand.without_avoided(text))), None)
    spicy = bool(re.search(r"\b(spicy|teekha|tikha|hot)\b", text)) and "less spicy" not in text
    stated = tools.turn_diet or understand.price_limit(text) or tools.max_eta
    if not (words or cuisine or spicy or stated or source or usual):
        return ASK_WHAT
    query = " ".join(([source.group(1).removesuffix("'s")] if source else []) + words)
    filters = {"cuisine": cuisine, "min_spice": 3 if spicy else None, "past_orders_only": usual or None, "limit": 3}
    if not usual:
        tools.state["last_search"], tools.state["shown"] = {k: v for k, v in {**filters, "query": query}.items() if k != "limit"}, []
    _, found = await tools.call("search_restaurants", {**filters, "query": query})
    if "error" in found:
        return "I can't reach the menu right now. Please try again in a moment."
    if not found["restaurants"]:
        return await _alternative(tools, found, words, query, usual)
    best = found["restaurants"][0]
    dish = best["dishes"][0]
    tools.state["shown"] = [" ".join(sorted(set(food_words(dish["name"]))))]  # "more options" should skip this one
    order = {"dish_id": dish["dish_id"], "quantity": quantity(text) or 1}
    ok, result = await tools.call("add_to_cart", order)
    if not ok and "CART_CONFLICT" in result["error"]:
        tools.state["offer"] = {**order, "replace_cart": True}
        return f"I found {describe(dish, best)}. Your cart has food from another restaurant. Shall I empty it and start with this?"
    return await _preview(tools, ok, result, f"I picked {describe(dish, best)}.")


async def _alternative(tools: ToolBox, found: dict, words: list[str], query: str, usual: bool) -> str:
    if usual:
        return "I don't have a past order matching that yet. What would you like?"
    if found["did_you_mean"]:
        names = tools.state["names"] = [re.sub(r" \(R\d+\)$", "", n) for n in found["did_you_mean"]]
        return f"I can't find \"{query}\" in your city. Did you mean {' or '.join(names)}?"
    why = found["hidden_reasons"][0].split(": ", 1)[-1].replace("which this user avoids", "which you avoid") if found["hidden_reasons"] else "Nothing open near you matches that."
    # Loosen the request one word at a time, then fall back to anything safe.
    for attempt in [" ".join(words[1:]), words[-1] if words else "", ""]:
        _, other = await tools.call("search_restaurants", {"query": attempt, "limit": 1})
        if other.get("restaurants"):
            place = other["restaurants"][0]
            tools.state["offer"] = {"dish_id": place["dishes"][0]["dish_id"], "quantity": 1, "replace_cart": True}
            return f"I can't add that. {why}\n\nA safe alternative is {describe(place['dishes'][0], place)}. Would you like that instead?"
    return f"I can't add that. {why} Could you relax the price or time a little?"


async def _preview(tools: ToolBox, ok: bool, result: dict, intro: str) -> str:
    if not ok:
        code, _, message = result["error"].partition(": ")
        if "OVER_LIMIT" in result["error"]:
            return message.replace("the user stated. Ask before going over.", "you set. Is it OK to go over?")
        return f"I couldn't do that. {message}"
    ok, preview = await tools.call("preview_order")
    return f"{intro}\n\n{preview_text(preview)}" if ok else f"I couldn't prepare the order. {preview['error']}"
