from datetime import datetime, timezone
from pathlib import Path
from openpyxl import load_workbook

from src.excel_exporter import export_jobs_to_excel
from src.models import JobListing, SearchCriteria, SourceStatus


def test_excel_export_has_clickable_apply_links(tmp_path: Path):
    criteria = SearchCriteria(
        keywords=["Python", "Backend"],
        location="Bengaluru, India",
        experience_years=3.0,
        resume_skills=["Python", "FastAPI"],
    )
    jobs = [
        JobListing(
            title="Backend Engineer",
            designation="SDE-2 Backend",
            company="Razorpay",
            apply_link="https://boards.greenhouse.io/razorpay/jobs/12345",
            source="Career Page (Greenhouse)",
            location="Bengaluru, India",
            description="Build payment systems in Python and FastAPI.",
            experience_text="2-5 yrs",
            matched_skills=["Python", "FastAPI"],
            relevance_score=92.5,
            posted_at=datetime.now(timezone.utc),
            posted_raw="Today",
        )
    ]
    unmatched = [
        (
            JobListing(
                title="Sales Executive",
                company="OtherCo",
                apply_link="https://example.com/sales",
                source="LinkedIn",
                location="Mumbai, India",
                description="B2B enterprise sales",
                posted_at=datetime.now(timezone.utc),
                posted_raw="Today",
            ),
            "No keyword or resume skill match",
        )
    ]
    statuses = [SourceStatus(source="Naukri.com", fetched_count=10, status="ok", message="OK")]

    out_file = export_jobs_to_excel(
        jobs, criteria, statuses, output_dir=tmp_path, total_raw_fetched=10, unmatched_jobs=unmatched
    )
    assert out_file.exists()
    assert (tmp_path / "latest_india_jobs.xlsx").exists()

    wb = load_workbook(out_file)
    assert "India Jobs" in wb.sheetnames
    assert "Unmatched & Unfiltered Jobs" in wb.sheetnames
    assert "Search Summary" in wb.sheetnames

    ws = wb["India Jobs"]
    assert ws.cell(row=1, column=2).value == "Title"
    assert ws.cell(row=1, column=3).value == "Designation"
    assert ws.cell(row=1, column=4).value == "Company Name"
    assert ws.cell(row=1, column=5).value == "Job Description"
    assert ws.cell(row=1, column=6).value == "Apply Link"

    link_cell = ws.cell(row=2, column=6)
    assert link_cell.value == "https://boards.greenhouse.io/razorpay/jobs/12345"
    assert link_cell.hyperlink is not None
    assert link_cell.hyperlink.target == "https://boards.greenhouse.io/razorpay/jobs/12345"

    ws_unmatched = wb["Unmatched & Unfiltered Jobs"]
    assert ws_unmatched.cell(row=1, column=13).value == "Filter Reason"
    assert ws_unmatched.cell(row=2, column=2).value == "Sales Executive"
    assert ws_unmatched.cell(row=2, column=13).value == "No keyword or resume skill match"
    assert ws_unmatched.cell(row=2, column=6).hyperlink.target == "https://example.com/sales"
