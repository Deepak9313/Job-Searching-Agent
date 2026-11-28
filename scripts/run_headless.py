from __future__ import annotations

import argparse
import asyncio
import os
from pathlib import Path
import sys

# Ensure project root is on sys.path when invoked as python scripts/run_headless.py
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.agent import load_env_file, load_profile, run_job_search, save_profile
from src.models import SearchCriteria
from src.resume_parser import parse_resume


def _prompt_interactive(profile: dict) -> dict:
    print("\n=== India Job Hunting Agent (Interactive Setup) ===")
    default_kw = ", ".join(profile.get("keywords", ["Python", "Backend Engineer"]))
    kw_in = input(f"1) Keywords (comma-separated) [{default_kw}]: ").strip()
    keywords = [k.strip() for k in (kw_in or default_kw).split(",") if k.strip()]

    default_loc = profile.get("location", "Bengaluru, India")
    loc_in = input(f"2) Location in India [{default_loc}]: ").strip() or default_loc

    default_exp = profile.get("experience_years", 2.0)
    exp_in = input(f"3) Experience in years [{default_exp}]: ").strip()
    exp_val = float(exp_in) if exp_in else float(default_exp)

    default_resume = profile.get("resume_path", "")
    resume_in = input(f"4) Resume file path (PDF/DOCX/TXT, optional) [{default_resume}]: ").strip() or default_resume

    skills = profile.get("resume_skills", [])
    if resume_in and Path(resume_in).exists():
        parsed = parse_resume(resume_in, extra_skills=keywords)
        skills = parsed["skills"]
        print(f"   -> Extracted {len(skills)} skills from resume: {', '.join(skills)}")
    elif not skills:
        skills_in = input("   -> Enter comma-separated key skills (optional): ").strip()
        skills = [s.strip() for s in skills_in.split(",") if s.strip()]

    updated = {
        **profile,
        "keywords": keywords,
        "location": loc_in,
        "experience_years": exp_val,
        "resume_path": resume_in,
        "resume_skills": skills,
    }
    save_profile(updated)
    return updated


def main() -> int:
    load_env_file()
    parser = argparse.ArgumentParser(description="Run the India Job Hunting Agent.")
    parser.add_argument("--interactive", action="store_true", help="Ask keywords, location, experience, and resume interactively.")
    parser.add_argument("--keywords", type=str, default="", help="Comma-separated search keywords.")
    parser.add_argument("--location", type=str, default="", help="Target India location.")
    parser.add_argument("--experience", type=float, default=None, help="Target years of experience.")
    parser.add_argument("--resume", type=str, default="", help="Path to resume PDF/DOCX/TXT.")
    parser.add_argument("--max-companies", type=int, default=None, help="Max company career pages to crawl (up to 5000).")
    parser.add_argument("--email", action="store_true", help="Send generated Excel file via SMTP email.")
    parser.add_argument("--email-to", type=str, default="", help="Override recipient email address.")
    parser.add_argument(
        "--discover",
        action="store_true",
        help="Run a background company/career URL discovery batch into SQLite before crawling.",
    )
    args = parser.parse_args()

    profile = load_profile()
    if args.interactive:
        profile = _prompt_interactive(profile)

    kw_env = os.getenv("JOB_KEYWORDS", "").strip()
    loc_env = os.getenv("JOB_LOCATION", "").strip()
    exp_env = os.getenv("JOB_EXPERIENCE", "").strip()
    skills_env = os.getenv("JOB_SKILLS", "").strip()

    keywords_raw = args.keywords or kw_env
    keywords = (
        [k.strip() for k in keywords_raw.split(",") if k.strip()]
        if keywords_raw
        else profile.get("keywords", ["Python", "Software Engineer"])
    )
    location = args.location or loc_env or profile.get("location", "India")
    experience = (
        args.experience
        if args.experience is not None
        else (float(exp_env) if exp_env else float(profile.get("experience_years", 2.0)))
    )
    resume_path = args.resume or profile.get("resume_path", "")
    resume_skills = (
        [s.strip() for s in skills_env.split(",") if s.strip()]
        if skills_env
        else list(profile.get("resume_skills", []))
    )
    if resume_path and Path(resume_path).exists():
        resume_skills = parse_resume(resume_path, extra_skills=keywords)["skills"]

    max_companies = args.max_companies or int(profile.get("max_companies", 5000))
    send_email = args.email or bool(profile.get("email_enabled", False))
    email_to = args.email_to or profile.get("email_to", "") or os.getenv("EMAIL_TO", "")

    criteria = SearchCriteria(
        keywords=keywords,
        location=location,
        experience_years=experience,
        resume_skills=resume_skills,
        resume_path=resume_path or None,
        max_companies=min(max_companies, 5000),
        min_score=float(profile.get("min_score", 20.0)),
        include_naukri=bool(profile.get("include_naukri", True)),
        include_linkedin=bool(profile.get("include_linkedin", True)),
        include_career_pages=bool(profile.get("include_career_pages", True)),
        include_aggregators=bool(profile.get("include_aggregators", True)),
    )

    result = asyncio.run(
        run_job_search(
            criteria=criteria,
            send_email=send_email,
            email_to=email_to or None,
            progress_cb=lambda msg: print(f"[Agent] {msg}"),
            run_company_discovery=args.discover or os.getenv("RUN_DISCOVERY", "").lower() == "true",
        )
    )

    print("\n=== Job Search Complete ===")
    print(f"Total Raw Postings Scanned : {result['total_raw']}")
    print(f"Matched India Jobs         : {result['matched_count']}")
    print(f"Excel Report               : {result['excel_path']}")
    print(f"Latest Shortcut            : {result['latest_path']}")
    if send_email:
        print(f"Email Sharing              : {result['email_message']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
