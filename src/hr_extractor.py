from __future__ import annotations

import re
from typing import Iterable

_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

# Matches Indian mobile numbers (e.g. +91 9876543210, 98765-43210, 09876543210)
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?91[\s.-]?|0)?([6-9]\d{4}[\s.-]?\d{5}|[6-9]\d{2}[\s.-]?\d{3}[\s.-]?\d{4})(?!\d)"
)

_NAME_PATTERNS = [
    re.compile(
        r"(?i:contact\s*person|recruiter|hr\s*name|hiring\s*manager|reach\s*out\s*to)\s*[:\-]\s*([A-Z][a-z]{1,20}(?:\s+[A-Z][a-z]{1,20}){0,2})"
    ),
    re.compile(
        r"(?i:regards|thanks\s*&\s*regards)\s*[,:\-]\s*([A-Z][a-z]{1,20}(?:\s+[A-Z][a-z]{1,20}){0,2})"
    ),
]

_IGNORED_EMAIL_DOMAINS = {
    "example.com",
    "domain.com",
    "email.com",
    "test.com",
    "sentry.io",
    "w3.org",
    "schema.org",
}
_IGNORED_EMAIL_PREFIXES = ("noreply@", "no-reply@", "donotreply@", "do-not-reply@")
_IGNORED_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")

_PROFILE_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("Python / Backend", ("python", "django", "fastapi", "flask", "backend")),
    ("Java / Spring", ("java", "spring boot", "springboot", "j2ee")),
    ("Full Stack", ("full stack", "fullstack", "mern", "mean")),
    ("Frontend / React / Angular", ("frontend", "front end", "react", "angular", "vue", "ui developer")),
    ("Node.js / JavaScript", ("node.js", "nodejs", "javascript", "typescript")),
    ("Data Engineering / Analytics", ("data engineer", "etl", "spark", "databricks", "data analyst", "power bi", "tableau")),
    ("AI / ML / Data Science", ("machine learning", "data scientist", "ai engineer", "llm", "nlp", "genai")),
    ("DevOps / Cloud / SRE", ("devops", "sre", "kubernetes", "aws", "azure", "gcp", "terraform", "cloud engineer")),
    ("QA / Testing / Automation", ("qa", "quality assurance", "sdet", "selenium", "automation test", "manual test")),
    ("Mobile (Android / iOS / Flutter)", ("android", "ios", "flutter", "react native", "kotlin", "swift")),
    ("SAP / ERP", ("sap ", "abap", "s/4hana", "erp")),
    ("HR / Talent Acquisition", ("hr ", "human resource", "recruiter", "talent acquisition")),
    ("Sales / Business Development", ("sales", "business development", "bde", "bdm", "account executive")),
]


def extract_hr_contacts(text: str) -> dict[str, object]:
    """Extract HR emails, Indian phone numbers, and optional HR name from job text."""
    raw = text or ""
    cleaned_for_phone = _URL_RE.sub(" ", raw)

    emails: list[str] = []
    seen_emails: set[str] = set()
    for match in _EMAIL_RE.findall(raw):
        em = match.strip().rstrip(".,;:)")
        low = em.lower()
        domain = low.split("@", 1)[-1]
        if (
            domain in _IGNORED_EMAIL_DOMAINS
            or low.startswith(_IGNORED_EMAIL_PREFIXES)
            or low.endswith(_IGNORED_EXTENSIONS)
        ):
            continue
        if low not in seen_emails:
            seen_emails.add(low)
            emails.append(em)

    phones: list[str] = []
    seen_digits: set[str] = set()
    for match in _PHONE_RE.findall(cleaned_for_phone):
        digits = re.sub(r"\D", "", match)
        if len(digits) == 10 and digits[0] in "6789" and digits not in seen_digits:
            seen_digits.add(digits)
            phones.append(f"+91 {digits}")

    hr_name = ""
    for pat in _NAME_PATTERNS:
        m = pat.search(raw)
        if m:
            candidate = m.group(1).strip()
            if len(candidate) >= 3 and candidate.lower() not in {"hr team", "hiring team", "talent team"}:
                hr_name = candidate
                break

    parts: list[str] = []
    if emails:
        parts.append(", ".join(emails[:3]))
    if phones:
        parts.append(", ".join(phones[:3]))
    summary = " | ".join(parts)

    return {
        "emails": emails,
        "phones": phones,
        "primary_email": emails[0] if emails else "",
        "primary_phone": phones[0] if phones else "",
        "hr_name": hr_name,
        "contact_summary": summary,
        "has_contact": bool(emails or phones),
    }


def infer_hiring_profile(
    title: str,
    keywords: Iterable[str] | None = None,
    description: str = "",
) -> str:
    """Infer a concise hiring profile flag (e.g. 'Python / Backend') for HR DB categorization."""
    title_clean = re.sub(r"\s+", " ", (title or "").strip())
    title_low = title_clean.lower()
    combined_low = f"{title_low} {(description or '').lower()}"

    # Prefer matching the user's searched keyword if it appears in title or description
    matched_kws: list[str] = []
    for kw in keywords or []:
        k = kw.strip()
        if not k:
            continue
        if re.search(rf"(?<![a-z0-9]){re.escape(k.lower())}(?![a-z0-9])", combined_low):
            matched_kws.append(k)
    if matched_kws:
        return " / ".join(matched_kws[:2])

    for profile_label, tokens in _PROFILE_RULES:
        if any(tok in title_low for tok in tokens):
            return profile_label
    for profile_label, tokens in _PROFILE_RULES:
        if any(tok in combined_low for tok in tokens):
            return profile_label

    if title_clean:
        short = re.sub(r"\([^)]*\)", "", title_clean).strip(" -|,")
        return short[:48] or title_clean[:48]
    return "General Hiring"
