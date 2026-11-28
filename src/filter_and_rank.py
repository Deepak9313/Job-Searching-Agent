from __future__ import annotations

import re
from datetime import datetime, timezone

<<<<<<< HEAD
=======
from src.crawlers.base import MAX_JOB_AGE_DAYS, is_job_within_max_age
>>>>>>> main
from src.india_geo import is_india_job, location_match_score
from src.models import JobListing, SearchCriteria


def _normalize_text(val: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (val or "").lower()).strip()


def _experience_fit(job: JobListing, target_exp: float) -> float:
    """Return 0.0-1.0 indicating how well job experience range fits user's experience."""
    if job.min_exp is None and job.max_exp is None:
        t = job.title.lower()
        if target_exp <= 1.5 and any(w in t for w in ("senior", "staff", "principal", "lead", "architect", "director", "vp")):
            return 0.25
        if target_exp >= 6.0 and any(w in t for w in ("intern", "fresher", "trainee", "graduate")):
            return 0.2
        return 0.75

    lo = job.min_exp if job.min_exp is not None else 0.0
    hi = job.max_exp if job.max_exp is not None else lo + 4.0

    if lo <= target_exp <= hi:
        return 1.0
    distance = min(abs(target_exp - lo), abs(target_exp - hi))
    if distance <= 1.5:
        return 0.8
    if distance <= 3.0:
        return 0.45
    return 0.1


def _source_priority(source: str) -> int:
    """Prefer direct company career pages over third-party boards when deduplicating."""
    s = source.lower()
    if "career page" in s:
        return 3
    if "naukri" in s or "linkedin" in s:
        return 2
    return 1


def _pick_better(existing: JobListing, candidate: JobListing) -> JobListing:
    existing_prio = (_source_priority(existing.source), existing.posted_sort_key(), len(existing.description))
    new_prio = (_source_priority(candidate.source), candidate.posted_sort_key(), len(candidate.description))
    return candidate if new_prio > existing_prio else existing


def partition_and_rank_jobs(
    raw_jobs: list[JobListing],
    criteria: SearchCriteria,
) -> tuple[list[JobListing], list[tuple[JobListing, str]]]:
    """Split jobs into (matched_india_jobs, unmatched_with_reason), both deduplicated and sorted fresh-to-old."""
    keywords = [k.strip() for k in criteria.keywords if k.strip()]
    resume_skills = [s.strip() for s in criteria.resume_skills if s.strip()]

    matched_dedup: dict[str, JobListing] = {}
    unmatched_dedup: dict[str, tuple[JobListing, str]] = {}

    for job in raw_jobs:
<<<<<<< HEAD
=======
        if not is_job_within_max_age(job.posted_at, max_age_days=MAX_JOB_AGE_DAYS):
            continue
>>>>>>> main
        dedup_key = f"{_normalize_text(job.company)}::{_normalize_text(job.title)}"
        is_india_board = job.source.lower().startswith(("naukri", "linkedin", "adzuna india"))

        if not is_india_job(job.location, job.description, source_is_india_board=is_india_board):
            job.relevance_score = 0.0
            if dedup_key not in unmatched_dedup:
                unmatched_dedup[dedup_key] = (job, "Non-India / foreign location")
            continue

        title_low = job.title.lower()
        full_text_low = f"{job.title} {job.designation} {job.description} {' '.join(job.skills_found)}".lower()

        # 1. Keyword match (up to 45 pts)
        kw_hits = 0
        title_kw_hits = 0
        for kw in keywords:
            pat = re.compile(rf"\b{re.escape(kw.lower())}\b")
            if pat.search(title_low):
                title_kw_hits += 1
                kw_hits += 1
            elif pat.search(full_text_low) or kw.lower() in full_text_low:
                kw_hits += 1

        if keywords:
            kw_score = (min(title_kw_hits, len(keywords)) / len(keywords)) * 25.0 + (
                min(kw_hits, len(keywords)) / len(keywords)
            ) * 20.0
        else:
            kw_score = 20.0

        # 2. Resume skills overlap (up to 30 pts)
        matched_skills: list[str] = []
        for skill in resume_skills:
            escaped = re.escape(skill.lower())
            if re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", full_text_low):
                matched_skills.append(skill)
        job.matched_skills = matched_skills

        if resume_skills:
            denom = min(max(len(resume_skills), 1), 6)
            skill_score = min(len(matched_skills) / denom, 1.0) * 30.0
        else:
            skill_score = 15.0

        exp_fit = _experience_fit(job, criteria.experience_years)
        exp_score = exp_fit * 15.0
        loc_score = location_match_score(job.location, criteria.location) * 10.0
        total_score = round(min(100.0, kw_score + skill_score + exp_score + loc_score), 1)
        job.relevance_score = total_score

        filter_reason = ""
        if (keywords or resume_skills) and kw_hits == 0 and len(matched_skills) == 0:
            filter_reason = "No keyword or resume skill match"
        elif exp_fit <= 0.15 and criteria.experience_years >= 0:
            filter_reason = f"Experience mismatch (target {criteria.experience_years} yrs)"
        elif total_score < criteria.min_score:
            filter_reason = f"Below min relevance score ({total_score}% < {criteria.min_score}%)"

        if filter_reason:
            if dedup_key not in matched_dedup:
                prev = unmatched_dedup.get(dedup_key)
                if prev is None:
                    unmatched_dedup[dedup_key] = (job, filter_reason)
                else:
                    better = _pick_better(prev[0], job)
                    unmatched_dedup[dedup_key] = (better, filter_reason if better is job else prev[1])
            continue

        # Passed all filters -> remove from unmatched if an earlier duplicate existed
        unmatched_dedup.pop(dedup_key, None)
        existing = matched_dedup.get(dedup_key)
        matched_dedup[dedup_key] = job if existing is None else _pick_better(existing, job)

    matched = list(matched_dedup.values())
    unmatched = list(unmatched_dedup.values())

    matched.sort(
        key=lambda j: (j.posted_at is not None, j.posted_sort_key(), j.relevance_score),
        reverse=True,
    )
    unmatched.sort(
        key=lambda item: (item[0].posted_at is not None, item[0].posted_sort_key(), item[0].relevance_score),
        reverse=True,
    )
    return matched, unmatched


def score_and_filter_jobs(
    raw_jobs: list[JobListing],
    criteria: SearchCriteria,
) -> list[JobListing]:
    """Filter strictly to India, match keywords + resume skills + experience, deduplicate, and sort fresh-to-old."""
    matched, _ = partition_and_rank_jobs(raw_jobs, criteria)
    return matched


def format_freshness_label(posted_at: datetime | None, posted_raw: str = "") -> str:
    """Human-readable freshness string like 'Today (3h ago)' or '2 days ago'."""
    if posted_at is None:
        return posted_raw.strip() or "Recently"
    now = datetime.now(timezone.utc)
    dt = posted_at if posted_at.tzinfo else posted_at.replace(tzinfo=timezone.utc)
    delta = now - dt
    hours = int(delta.total_seconds() // 3600)
    if hours < 1:
        return "Just now"
    if hours < 24:
        return f"Today ({hours}h ago)"
    days = delta.days
    if days == 1:
        return "1 day ago"
    if days < 30:
        return f"{days} days ago"
    return dt.strftime("%Y-%m-%d")
