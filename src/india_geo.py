from __future__ import annotations

import re

# Major Indian cities, tech hubs, states, and union territories
INDIA_LOCATIONS = {
    "india",
    "pan india",
    "pan-india",
    "anywhere in india",
    "remote india",
    "remote - india",
    "india remote",
    "work from home india",
    "bengaluru",
    "bangalore",
    "hyderabad",
    "pune",
    "chennai",
    "mumbai",
    "navi mumbai",
    "thane",
    "delhi",
    "new delhi",
    "delhi ncr",
    "ncr",
    "gurgaon",
    "gurugram",
    "noida",
    "greater noida",
    "faridabad",
    "ghaziabad",
    "kolkata",
    "ahmedabad",
    "gandhinagar",
    "vadodara",
    "surat",
    "jaipur",
    "udaipur",
    "chandigarh",
    "mohali",
    "panchkula",
    "indore",
    "bhopal",
    "kochi",
    "cochin",
    "thiruvananthapuram",
    "trivandrum",
    "kozhikode",
    "coimbatore",
    "madurai",
    "tiruchirappalli",
    "visakhapatnam",
    "vizag",
    "vijayawada",
    "bhubaneswar",
    "nagpur",
    "nashik",
    "mysuru",
    "mysore",
    "mangaluru",
    "mangalore",
    "lucknow",
    "kanpur",
    "patna",
    "ranchi",
    "raipur",
    "guwahati",
    "dehradun",
    "goa",
    "panaji",
    "karnataka",
    "maharashtra",
    "telangana",
    "tamil nadu",
    "uttar pradesh",
    "haryana",
    "west bengal",
    "gujarat",
    "rajasthan",
    "kerala",
    "madhya pradesh",
    "odisha",
    "punjab",
    "andhra pradesh",
    "bihar",
    "jharkhand",
    "assam",
    "uttarakhand",
    "himachal pradesh",
    "jammu",
    "srinagar",
    "pondicherry",
    "puducherry",
    "salem",
    "aurangabad",
    "rajkot",
    "jodhpur",
    "varanasi",
    "agra",
    "meerut",
    "amritsar",
    "ludhiana",
}

# Explicit foreign markers that indicate non-India roles when no India marker is present
FOREIGN_MARKERS = {
    "united states",
    "usa",
    "u.s.",
    "california",
    "new york",
    "san francisco",
    "seattle",
    "austin",
    "boston",
    "chicago",
    "texas",
    "united kingdom",
    "london",
    "manchester",
    "england",
    "canada",
    "toronto",
    "vancouver",
    "montreal",
    "germany",
    "berlin",
    "munich",
    "france",
    "paris",
    "netherlands",
    "amsterdam",
    "ireland",
    "dublin",
    "singapore",
    "australia",
    "sydney",
    "melbourne",
    "dubai",
    "uae",
    "riyadh",
    "japan",
    "tokyo",
    "brazil",
    "mexico",
    "poland",
    "warsaw",
    "spain",
    "madrid",
    "barcelona",
    "switzerland",
    "zurich",
    "israel",
    "tel aviv",
    "us remote",
    "remote - us",
    "remote (us)",
    "emea",
    "latam",
    "north america",
}

_INDIA_CITY_ALIASES: dict[str, set[str]] = {
    "bangalore": {"bangalore", "bengaluru", "blr"},
    "bengaluru": {"bangalore", "bengaluru", "blr"},
    "gurgaon": {"gurgaon", "gurugram", "gurgram", "ncr", "delhi ncr"},
    "gurugram": {"gurgaon", "gurugram", "gurgram", "ncr", "delhi ncr"},
    "gurgram": {"gurgaon", "gurugram", "gurgram", "ncr", "delhi ncr"},
    "delhi": {"delhi", "new delhi", "delhi ncr", "ncr", "noida", "gurgaon", "gurugram"},
    "new delhi": {"delhi", "new delhi", "delhi ncr", "ncr", "noida", "gurgaon", "gurugram"},
    "delhi ncr": {"delhi", "new delhi", "delhi ncr", "ncr", "noida", "gurgaon", "gurugram", "faridabad", "ghaziabad"},
    "ncr": {"delhi", "new delhi", "delhi ncr", "ncr", "noida", "gurgaon", "gurugram", "faridabad", "ghaziabad"},
    "noida": {"noida", "greater noida", "ncr", "delhi ncr"},
    "mumbai": {"mumbai", "navi mumbai", "thane"},
    "kochi": {"kochi", "cochin"},
    "thiruvananthapuram": {"thiruvananthapuram", "trivandrum"},
    "visakhapatnam": {"visakhapatnam", "vizag"},
    "mysore": {"mysore", "mysuru"},
    "mangalore": {"mangalore", "mangaluru"},
}

_WORD_BOUNDARY_INDIA = [
    re.compile(rf"\b{re.escape(loc)}\b", re.IGNORECASE)
    for loc in sorted(INDIA_LOCATIONS, key=len, reverse=True)
]
_WORD_BOUNDARY_FOREIGN = [
    re.compile(rf"\b{re.escape(loc)}\b", re.IGNORECASE)
    for loc in sorted(FOREIGN_MARKERS, key=len, reverse=True)
]


def has_india_location(text: str) -> bool:
    """Return True if text explicitly mentions an Indian city, state, or India."""
    if not text:
        return False
    # Check standard India tokens
    if any(pat.search(text) for pat in _WORD_BOUNDARY_INDIA):
        return True
    # Also catch ", IN" country code suffix like "Bengaluru, IN" or "Remote, IN"
    if re.search(r",\s*IN\b", text):
        return True
    return False


def is_india_job(location: str, description: str = "", source_is_india_board: bool = False) -> bool:
    """Determine strictly whether a job belongs to the India region."""
    loc = (location or "").strip()
    desc_head = (description or "")[:1200]

    if has_india_location(loc):
        return True

    # Check explicit foreign location when no India mention exists in location
    if loc and any(pat.search(loc) for pat in _WORD_BOUNDARY_FOREIGN):
        # Some global postings put "Remote" or "Multiple Locations" in loc and list India in desc
        if "multiple" not in loc.lower() and not has_india_location(desc_head):
            return False

    # On India-specific boards (Naukri, Hirist, LinkedIn geoId=India), blank/Remote/Multiple Locations means India
    if source_is_india_board:
        if (
            not loc
            or "remote" in loc.lower()
            or "work from home" in loc.lower()
            or "wfh" in loc.lower()
            or "multiple locations" in loc.lower()
        ):
            return not any(pat.search(loc) for pat in _WORD_BOUNDARY_FOREIGN)

    # On global career pages / ATS, require explicit India location or Remote + India/IST mention
    if "remote" in loc.lower():
        if re.search(r"\b(india|ist|indian\s+standard\s+time)\b", f"{loc} {desc_head}", re.IGNORECASE):
            return True
        return False

    if not loc and has_india_location(desc_head):
        return True

    return False


def expand_location_tokens(preferred_location: str) -> set[str]:
    """Expand a user-entered India location into matching city/hub tokens."""
    raw = (preferred_location or "india").lower()
    parts = [p.strip() for p in re.split(r"[,;/|]+", raw) if p.strip()]
    tokens: set[str] = set()
    for part in parts:
        tokens.add(part)
        if part in _INDIA_CITY_ALIASES:
            tokens.update(_INDIA_CITY_ALIASES[part])
    return tokens or {"india"}


def location_match_score(job_location: str, preferred_location: str) -> float:
    """Return 0.0-1.0 score indicating how well job_location matches preferred_location."""
    pref_tokens = expand_location_tokens(preferred_location)
    loc_lower = (job_location or "").lower()

    if "india" in pref_tokens and len(pref_tokens) == 1:
        return 1.0 if is_india_job(job_location, source_is_india_board=True) else 0.0

    for tok in pref_tokens:
        if tok in {"india", "remote"}:
            continue
        if re.search(rf"\b{re.escape(tok)}\b", loc_lower):
            return 1.0

    if "remote" in pref_tokens and ("remote" in loc_lower or "wfh" in loc_lower or "work from home" in loc_lower):
        return 0.95

    if "remote" in loc_lower and has_india_location(loc_lower):
        return 0.85

    if has_india_location(loc_lower):
        return 0.5

    return 0.3
