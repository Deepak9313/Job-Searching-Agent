from datetime import datetime, timezone
from pathlib import Path
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from src.crawlers.naukri_crawler import _parse_naukri_json
from src.excel_exporter import export_hr_contacts_to_excel, export_jobs_to_excel
from src.hr_database import HRDatabase
from src.hr_extractor import extract_hr_contacts, infer_hiring_profile
from src.models import JobListing, SearchCriteria, SourceStatus
from src.naukri_session_worker import parse_naukri_dom_html
from src.web_app import app


def test_extract_hr_contacts_and_hiring_profile():
    text = (
        "Hiring Python FastAPI Backend Engineer. "
        "Contact Person: Priya Sharma | Email: priya.sharma@fintechindia.in "
        "or WhatsApp +91 98765-43210. Visit https://www.naukri.com/job-listings-1234567890"
    )
    info = extract_hr_contacts(text)
    assert info["has_contact"] is True
    assert info["primary_email"] == "priya.sharma@fintechindia.in"
    assert info["primary_phone"] == "+91 9876543210"
    assert info["hr_name"] == "Priya Sharma"
    assert "priya.sharma@fintechindia.in" in str(info["contact_summary"])
    assert "+91 9876543210" in str(info["contact_summary"])

    profile = infer_hiring_profile("Senior Python Developer", keywords=["Python", "FastAPI"])
    assert profile == "Python"
    profile_both = infer_hiring_profile(
        "Senior Python Developer",
        keywords=["Python", "FastAPI"],
        description="Building FastAPI microservices",
    )
    assert profile_both == "Python / FastAPI"


def test_naukri_parsers_capture_hr_contact_into_job_and_hr_db(tmp_path: Path):
    payload = {
        "jobDetails": [
            {
                "title": "Backend Engineer",
                "companyName": "PayFlow India",
                "jdURL": "/job-listings-backend-555",
                "jobDescription": "Send CV to careers@payflow.in or call 9811122233 for Python role.",
                "tagsAndSkills": "Python, Django",
                "footerPlaceholderLabel": "1 Day Ago",
                "placeholders": [{"type": "location", "label": "Bengaluru"}],
            }
        ]
    }
    json_jobs = _parse_naukri_json(payload)
    assert len(json_jobs) == 1
    assert "careers@payflow.in" in json_jobs[0].hr_contact
    assert "+91 9811122233" in json_jobs[0].hr_contact

    dom_html = """
    <div class="srp-jobtuple-wrapper">
      <a class="title" href="https://www.naukri.com/job-listings-devops-777">DevOps Engineer</a>
      <a class="comp-name">CloudOps Pvt Ltd</a>
      <span class="locWdth">Pune</span>
      <span class="job-desc">Share resume at hr.devops@cloudops.in or 9988776655</span>
      <span class="job-post-day">Today</span>
    </div>
    """
    dom_jobs = parse_naukri_dom_html(dom_html)
    assert len(dom_jobs) == 1
    assert "hr.devops@cloudops.in" in dom_jobs[0].hr_contact

    hr_db = HRDatabase(tmp_path / "hr_contacts.db")
    saved = hr_db.upsert_hr_from_jobs(json_jobs + dom_jobs, search_keywords=["Python", "DevOps"])
    assert saved == 2

    # Same HR hiring for an additional profile merges the profile flag cleanly
    extra = JobListing(
        title="Full Stack Developer",
        company="PayFlow India",
        apply_link="https://www.naukri.com/job-listings-fs-888",
        source="Naukri.com",
        location="Bengaluru",
        description="Contact careers@payflow.in for Full Stack role",
        posted_at=datetime.now(timezone.utc),
    )
    hr_db.upsert_hr_from_jobs([extra], search_keywords=["Full Stack"])

    rows = hr_db.list_hr_contacts(search="payflow")
    assert len(rows) == 1
    assert "Python" in rows[0]["hiring_profile"]
    assert "Full Stack" in rows[0]["hiring_profile"]

    # Separate Excel export for HR list
    hr_excel = export_hr_contacts_to_excel(hr_db.list_hr_contacts(), output_dir=tmp_path / "out")
    assert hr_excel.exists()
    wb_hr = load_workbook(hr_excel)
    assert "HR Contacts" in wb_hr.sheetnames
    assert "Hiring Profile Summary" in wb_hr.sheetnames
    assert wb_hr["HR Contacts"].cell(row=1, column=6).value == "Hiring Profile (Flag)"

    # Job Excel also includes the extra HR Email / Contact column
    job_excel = export_jobs_to_excel(
        jobs=json_jobs,
        criteria=SearchCriteria(keywords=["Python"], location="India"),
        source_statuses=[SourceStatus(source="Naukri.com", fetched_count=1)],
        output_dir=tmp_path / "out",
    )
    wb_job = load_workbook(job_excel)
    ws_job = wb_job["India Jobs"]
    assert ws_job.cell(row=1, column=13).value == "HR Email / Contact"
    assert "careers@payflow.in" in ws_job.cell(row=2, column=13).value


def test_hr_web_api_and_download(tmp_path: Path, monkeypatch):
    import src.web_app as web_app

    hr_db = HRDatabase(tmp_path / "hr_api.db")
    hr_db.upsert_hr_from_jobs(
        [
            JobListing(
                title="Java Spring Developer",
                company="FinCore",
                apply_link="https://www.naukri.com/job-java-1",
                source="Naukri.com (Authenticated)",
                location="Hyderabad",
                description="Email hr@fincore.in or call +91 9123456789",
                posted_at=datetime.now(timezone.utc),
            )
        ],
        search_keywords=["Java"],
    )
    monkeypatch.setattr(web_app, "hr_db", hr_db)
    monkeypatch.setattr(web_app, "DEFAULT_OUTPUT_DIR", tmp_path / "out")

    client = TestClient(app)
    resp = client.get("/api/hr-contacts")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["stats"]["total_hr_contacts"] == 1
    assert payload["contacts"][0]["email"] == "hr@fincore.in"
    assert payload["contacts"][0]["hiring_profile"] == "Java"

    dl = client.get("/api/hr-contacts/download")
    assert dl.status_code == 200
    assert "spreadsheetml" in dl.headers["content-type"]
