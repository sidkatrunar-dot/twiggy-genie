"""Reads hard facts out of a message with plain code.

Allergies, diet, price limits and consent are too important to leave to a
language model, so they are parsed here and enforced by toolbox.py.
"""
import re

from ..rules import ALLERGEN_WORDS, normalise_allergens

_TERM = r"(?:any |the )?(?:" + "|".join(sorted(map(re.escape, ALLERGEN_WORDS), key=len, reverse=True)) + r")(?:s|es)?"
_LIST = rf"{_TERM}(?:(?:\s*,\s*|\s+)(?:and |or |& ?|aur |ya )?{_TERM})*\b"
_AVOID = [re.compile(p) for p in (
    rf"\b(?:no|without|avoid|bina|allerg\w* (?:to|of|from)|can(?:'t|not) (?:eat|have))\s+({_LIST})",
    rf"\b({_LIST})[\s-]*(?:free|allerg\w*|nahi|nahin|mat)\b",
)]
_PRICE = re.compile(r"(?:under|below|less than|within|max(?:imum)?|up ?to|budget(?: of| is)?|<)\s*(?:rs\.?|₹|inr)?\s*"
                    r"(\d{2,6})(?!\d|\s*(?:min|km))")
_PRICE_HINDI = re.compile(r"(\d{2,6})\s*(?:rs|rupees|rupaye)?\s*(?:ke andar|se kam|tak)\b")
_ETA = re.compile(r"(\d{1,3})\s*(?:-| )?\s*min")
_YES = re.compile(r"\b(yes|yep|yeah|yup|ya|confirm(?:ed)?|sure|ok(?:ay)?|go ahead|place (?:it|the order)|order it|do it|"
                  r"haan?|ha ji|theek hai|thik hai|kar do|done)\b")
_NOT_YES = re.compile(r"\b(no|not|don'?t|nahi|nahin|mat|cancel|wait|but|instead|change|swap|replace|make|add|remove|less|more|"
                      r"without|what|which|how|why|if)\b|\?|\d")


def clean(text: str) -> str:
    return text.lower().replace("’", "'").strip()


def avoided_allergens(text: str) -> list[str]:
    found = []
    for pattern in _AVOID:
        for match in pattern.finditer(clean(text)):
            for term in re.findall(_TERM, match.group(1)):
                found.append(re.sub(r"^(any|the) ", "", term))
    if re.search(r"\bvegan\b", clean(text)):
        found += ["dairy", "egg"]
    return normalise_allergens(found)


def without_avoided(text: str) -> str:
    """The message minus its "no X" parts, so X is not mistaken for a craving."""
    text = clean(text)
    for pattern in _AVOID:
        text = pattern.sub(" ", text)
    return text


def stated_diet(text: str) -> tuple[str | None, bool]:
    """(diet, about_the_person). "I'm vegetarian" lasts all chat; "veg biryani" is one request."""
    text = clean(text)
    if re.search(r"\bjain\b", text):
        return "jain", bool(re.search(r"\b(i'?m|i am|we are|main)\b", text))
    if re.search(r"(?<!non )(?<!non-)(?<!non)\b(veg|vegetarian|vegan|shakahari|veggie)\b", text):
        return "veg", bool(re.search(r"\b(i'?m|i am|we are|main|pure)\b[^.,]{0,20}\b(veg|vegetarian|vegan|shakahari)\b", text))
    return None, False


def price_limit(text: str) -> int | None:
    match = _PRICE.search(clean(text)) or _PRICE_HINDI.search(clean(text))
    return int(match.group(1)) if match else None


def eta_limit(text: str) -> int | None:
    match = _ETA.search(clean(text))
    return int(match.group(1)) if match else None


def is_yes(text: str) -> bool:
    """Only a short, unconditional yes counts. "yes but make it two" does not."""
    text = clean(text)
    return len(text.split()) <= 8 and bool(_YES.search(text)) and not _NOT_YES.search(text)


def wants_to_order(text: str) -> bool:
    """Names the act of ordering ("ok, order it"), unlike a bare "ok" that may answer anything."""
    return bool(re.search(r"\b(order it|order (this|that|now)|place (it|the order|my order|order)|confirm|checkout)\b", clean(text)))


def wants_new_cart(text: str) -> bool:
    return bool(re.search(r"\b(empty|clear|new cart|start over|replace (my|the) cart)\b", clean(text)))


def wants_cancel(text: str) -> bool:
    return bool(re.search(r"\bcancel\b", clean(text)))
