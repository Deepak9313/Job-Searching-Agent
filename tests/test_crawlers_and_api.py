from pathlib import Path
from fastapi.testclient import TestClient

from src.company_registry import load_companies, merge_companies_into_registry
from src.crawlers.ats_crawlers import _extract_json_ld_jobs
from src.crawlers.linkedin_crawler import _parse_linkedin_cards
from src.crawlers.naukri_crawler import _parse_naukri_json
from src.models import CompanyEntry
from src.web_app import app


def test_parse_naukri_json():
    payload = {
        "jobDetails": [
            {
                "title": "Python Developer",
                "companyName": "Acme India Pvt Ltd",
                "jdURL": "/job-listings-python-developer-123",
                "jobDescription": "3-5 years Python and Django experience",
                "tagsAndSkills": "Python, Django, SQL",
                "footerPlaceholderLabel": "1 Day Ago",
                "placeholders": [
                    {"type": "location", "label": "Bengaluru"},
                    {"type": "experience", "label": "3-5 Yrs"},
                ],
            }
        ]
    }
    jobs = _parse_naukri_json(payload)
    assert len(jobs) == 1
    assert jobs[0].apply_link == "https://www.naukri.com/job-listings-python-developer-123"
    assert jobs[0].company == "Acme India Pvt Ltd"


def test_parse_linkedin_cards():
    html = """
    <ul>
      <li>
        <h3 class="base-search-card__title">Backend Engineer</h3>
        <h4 class="base-search-card__subtitle">Flipkart</h4>
        <span class="job-search-card__location">Bengaluru, Karnataka, India</span>
        <a class="base-card__full-link" href="https://in.linkedin.com/jobs/view/backend-123?trk=public">View</a>
        <time datetime="2026-11-28">Just now</time>
      </li>
    </ul>
    """
    jobs = _parse_linkedin_cards(html)
    assert len(jobs) == 1
    assert jobs[0].company == "Flipkart"
    assert jobs[0].apply_link == "https://in.linkedin.com/jobs/view/backend-123"


def test_extract_json_ld_jobs():
    html = """
    <html><head>
    <script type="application/ld+json">
    {
      "@type": "JobPosting",
      "title": "Data Engineer",
      "description": "<p>Build ETL pipelines with Python and Spark. 2-4 years experience.</p>",
      "datePosted": "2026-11-27",
      "url": "/careers/data-engineer",
      "jobLocation": {"address": {"addressLocality": "Pune", "addressCountry": "India"}}
    }
    </script>
    </head></html>
    """
    comp = CompanyEntry(name="TestCo", career_url="https://testco.in/careers", hq_india_city="Pune")
    jobs = _extract_json_ld_jobs(html, "https://testco.in/careers", comp)
    assert len(jobs) == 1
    assert jobs[0].apply_link == "https://testco.in/careers/data-engineer"


def test_company_registry_merge(tmp_path: Path):
    target = tmp_path / "companies.csv"
    added, total = merge_companies_into_registry(
        [
            {"name": "Company A", "career_url": "https://boards.greenhouse.io/companya"},
            {"name": "Company B", "career_url": "https://jobs.lever.co/companyb"},
        ],
        target_csv=target,
    )
    assert added == 2
    assert total == 2
    loaded = load_companies(target)
    assert loaded[0].ats_type == "greenhouse"
    assert loaded[1].ats_type == "lever"


def test_web_ui_endpoints(tmp_path: Path, monkeypatch):
    import src.web_app as web_app
    import src.agent as agent
    from src.database import JobDatabase
    from src.background_worker import BackgroundCrawlerDaemon

    test_db = JobDatabase(tmp_path / "test.db")
    test_daemon = BackgroundCrawlerDaemon(db=test_db)

    monkeypatch.setattr(agent, "DEFAULT_PROFILE_PATH", tmp_path / "profile.json")
    monkeypatch.setattr(web_app, "RESUME_DIR", tmp_path / "resumes")
    monkeypatch.setattr(web_app, "db", test_db)
    monkeypatch.setattr(web_app, "daemon", test_daemon)
    (tmp_path / "resumes").mkdir(parents=True, exist_ok=True)

    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "India Job Hunting Agent" in resp.text

    resume = tmp_path / "resume.txt"
    resume.write_text("Skills: Python, FastAPI, PostgreSQL, Docker\n4 years of experience", encoding="utf-8")
    with resume.open("rb") as f:
        up = client.post("/api/upload-resume", files={"file": ("resume.txt", f, "text/plain")})
    assert up.status_code == 200
    data = up.json()
    assert "Python" in data["skills"]
    assert "FastAPI" in data["skills"]

    # Check daemon pause & resume endpoints
    p_resp = client.post("/api/daemon/pause")
    assert p_resp.status_code == 200
    assert p_resp.json()["state"] in {"paused", "stopped"}

    c_resp = client.get("/api/companies")
    assert c_resp.status_code == 200
    assert "companies" in c_resp.json()
