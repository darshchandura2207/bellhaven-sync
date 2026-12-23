"""Text normalisation used by the matcher.

The goal is that two spellings of the same real-world thing compare equal:
"4850 Northwest Sylvania Avenue" == "4850 NW Sylvania Ave".
"""
import re
from difflib import SequenceMatcher

STREET_WORDS = {
    "street": "st", "road": "rd", "avenue": "ave", "av": "ave", "drive": "dr",
    "boulevard": "blvd", "lane": "ln", "court": "ct", "place": "pl",
    "pike": "pk", "highway": "hwy", "parkway": "pkwy", "circle": "cir",
    "trail": "trl", "terrace": "ter", "square": "sq", "route": "rte", "rt": "rte",
    "heights": "hts", "mount": "mt", "fort": "ft", "first": "1st", "second": "2nd", "third": "3rd",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northwest": "nw", "northeast": "ne", "southwest": "sw", "southeast": "se",
    "saint": "st",
}

NAME_WORDS = {
    "rehab": "rehabilitation", "centre": "center", "&": "and", "ctr": "center",
}

# Words that say nothing about WHICH facility this is. Used only when looking
# for look-alike names, never to decide a match on their own.
GENERIC_NAME_WORDS = {
    "bellhaven", "the", "of", "at", "and", "senior", "living", "care", "center",
    "health", "healthcare", "nursing", "rehabilitation", "home", "community",
    "communities", "assisted", "campus",
}


def _words(text):
    return re.sub(r"[^a-z0-9& ]+", " ", (text or "").lower()).split()


# A unit inside the building is not part of the building's identity.
UNIT_WORDS = {"ste", "suite", "unit", "apt", "bldg", "building", "floor", "fl", "rm", "room"}


def norm_street(street):
    words = _words(re.sub(r"#\s*\w+", " ", street or ""))
    for i, word in enumerate(words):
        if word in UNIT_WORDS and i > 1:
            words = words[:i]
            break
    return " ".join(STREET_WORDS.get(w, w) for w in words)


def norm_name(name):
    text = (name or "").lower().replace("health care", "healthcare")
    return " ".join(NAME_WORDS.get(w, w) for w in _words(text))


CITY_WORDS = {"saint": "st", "mount": "mt", "fort": "ft"}


def norm_city(city):
    return " ".join(CITY_WORDS.get(w, w) for w in _words(city))


def house_number(street):
    """Leading number of a street address ('3313 Wilmington Pike Ste B' -> '3313')."""
    words = _words(street)
    return words[0] if words and words[0][:1].isdigit() else ""


def norm_phone(phone):
    main = re.split(r"(?i)\b(?:x|ext\.?)\s*\d+\s*$", phone or "")[0]  # drop an extension
    digits = re.sub(r"\D", "", main)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if len(digits) == 10 else ""


def norm_zip(zip_code):
    return re.sub(r"\D", "", zip_code or "")[:5]


def is_po_box(street):
    return bool(re.search(r"\b(p\.?\s*o\.?\s*box|post\s+office\s+box|pob)\b", (street or "").lower()))


def name_similarity(a, b):
    """0..1. Ignores a leading 'the' and word order differences like 'of'/'at'."""
    a_words = [w for w in norm_name(a).split() if w not in ("the", "of", "at")]
    b_words = [w for w in norm_name(b).split() if w not in ("the", "of", "at")]
    return SequenceMatcher(None, " ".join(a_words), " ".join(b_words)).ratio()


def distinctive_words(name):
    return {w for w in norm_name(name).split() if w not in GENERIC_NAME_WORDS}


def distinctive_overlap(a, b):
    """Share of distinctive words two names have in common (Jaccard)."""
    a_set, b_set = distinctive_words(a), distinctive_words(b)
    if not a_set or not b_set:
        return 0.0
    return len(a_set & b_set) / len(a_set | b_set)


def zip_looks_like_typo(a, b):
    """True for 45662 vs 45626: same digits swapped, or one digit different."""
    a, b = norm_zip(a), norm_zip(b)
    if len(a) != 5 or len(b) != 5 or a == b:
        return False
    one_digit_off = sum(x != y for x, y in zip(a, b)) == 1
    return sorted(a) == sorted(b) or one_digit_off
