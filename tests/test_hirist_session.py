from datetime import datetime, timedelta, timezone
from pathlib import Path
import asyncio

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from src.database import JobDatabase
from src.hirist_session_worker import (
    HiristSessionWorker,
    build_hirist_search_url,
    parse_hirist_api_payload,
    parse_hirist_cookie_input,
    parse_hirist_dom_html,
)
from src.models import JobListing, SearchCriteria
from src.web_app import app


def test_build_hirist_search_url_city_and_pagination():
    url = build_hirist_search_url("Python Developer", "Gurgram, India", 5)
    assert url == "https://www.hirist.tech/search/python-developer-jobs?loc=37&minexp=3&maxexp=8"

    url_p2 = build_hirist_search_url("Backend Engineer", "Bengaluru", 2, page_no=2)
    assert url_p2 == "https://www.hirist.tech/search/backend-engineer-jobs?loc=3&minexp=0&maxexp=5&page=2"


def test_parse_hirist_api_payload_and_age_filter():
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    stale_ms = int((datetime.now(timezone.utc) - timedelta(days=50)).timestamp() * 1000)
    payload = {
        "data": [
            {
                "id": 1686312,
                "title": "Techblocks - Python Data Engineer",
                "jobdesignation": "Python Data Engineer",
                "min": 4,
                "max": 7,
                "jobDetailUrl": "https://www.hirist.tech/j/techblocks-python-data-engineer-1686312",
                "createdTimeMs": now_ms,
                "locations": [{"id": 37, "name": "Gurgaon/Gurugram"}],
                "tags": [{"name": "Python"}, {"name": "SQL"}],
                "hideSal": 0,
                "minSal": 18,
                "maxSal": 28,
                "companyData": {"companyName": "Techblocks Consulting"},
            },
            {
                "id": 999999,
                "title": "OldCo - Legacy Java Developer",
                "min": 5,
                "max": 8,
                "jobDetailUrl": "https://www.hirist.tech/j/oldco-java-999999",
                "createdTimeMs": stale_ms,
                "locations": [{"id": 3, "name": "Bangalore"}],
                "tags": [{"name": "Java"}],
                "companyData": {"companyName": "OldCo"},
            },
        ]
    }
    jobs = parse_hirist_api_payload(payload)
    assert len(jobs) == 1
    assert jobs[0].title == "Techblocks - Python Data Engineer"
    assert jobs[0].company == "Techblocks Consulting"
    assert jobs[0].location == "Gurgaon/Gurugram"
    assert jobs[0].salary == "18-28 LPA"
    assert jobs[0].skills_found == ["Python", "SQL"]
    assert jobs[0].source == "Hirist.tech (Authenticated)"


def test_parse_hirist_dom_html_and_skips_stale():
    html = """
    <div class="joblist-card-v2">
      <a href="/j/razorpay-python-backend-12345?ref=sp_prm">
        <p data-testid="job_title">Razorpay - Python Backend Engineer<span class="save-icon">Save</span></p>
        <span data-testid="job_experience">3 - 6 yrs</span>
        <p data-testid="job_location">Multiple Locations</p>
        <span data-testid="job_tag_0">Python</span>
        <span data-testid="job_tag_1">FastAPI</span>
        <span data-testid="date_posted">Posted 2 days ago</span>
      </a>
    </div>
    <div class="joblist-card-v2">
      <a href="/j/oldcorp-php-dev-98765">
        <p data-testid="job_title">OldCorp - PHP Developer</p>
        <span data-testid="job_experience">2 - 4 yrs</span>
        <p data-testid="job_location">Pune</p>
        <span data-testid="date_posted">Posted 2 months ago</span>
      </a>
    </div>
    """
    jobs = parse_hirist_dom_html(html)
    assert len(jobs) == 1
    assert jobs[0].title == "Razorpay - Python Backend Engineer"
    assert jobs[0].company == "Razorpay"
    assert jobs[0].apply_link == "https://www.hirist.tech/j/razorpay-python-backend-12345"
    assert "Multiple Locations" in jobs[0].location
    assert jobs[0].skills_found == ["Python", "FastAPI"]


def test_parse_hirist_cookie_input():
    cookies = parse_hirist_cookie_input("Cookie: h_token=abc; session=xyz")
    assert len(cookies) == 4
    assert {c["domain"] for c in cookies} == {".hirist.tech", ".hirist.com"}
    assert cookies[0]["name"] == "h_token"


def test_hirist_stores_all_jobs_and_categorizes_unmatched_in_db_and_excel(tmp_path: Path):
    db = JobDatabase(tmp_path / "hirist_test.db")
    out_dir = tmp_path / "output"
    worker = HiristSessionWorker(db=db, output_dir=out_dir)

    fit_job = JobListing(
        title="FinPay - Python FastAPI Engineer",
        company="FinPay",
        apply_link="https://www.hirist.tech/j/finpay-python-1",
        source="Hirist.tech (Authenticated)",
        location="Gurgaon/Gurugram",
        description="4-6 years Python, FastAPI, PostgreSQL",
        min_exp=4.0,
        max_exp=6.0,
        posted_at=datetime.now(timezone.utc),
        posted_raw="Today",
        skills_found=["Python", "FastAPI"],
    )
    non_fit_skill = JobListing(
        title="Acme - SAP ABAP Consultant",
        company="Acme",
        apply_link="https://www.hirist.tech/j/acme-sap-2",
        source="Hirist.tech (Authenticated)",
        location="Mumbai",
        description="SAP ABAP S/4HANA enterprise modules",
        min_exp=4.0,
        max_exp=7.0,
        posted_at=datetime.now(timezone.utc),
        posted_raw="1 day ago",
        skills_found=["SAP", "ABAP"],
    )
    non_fit_foreign = JobListing(
        title="GlobalCo - Python Architect",
        company="GlobalCo",
        apply_link="https://www.hirist.tech/j/globalco-python-3",
        source="Hirist.tech (Authenticated)",
        location="Dubai, UAE",
        description="Python Architect in Dubai",
        min_exp=5.0,
        max_exp=8.0,
        posted_at=datetime.now(timezone.utc),
        posted_raw="Today",
        skills_found=["Python"],
    )

    worker.raw_collected = {
        fit_job.apply_link: fit_job,
        non_fit_skill.apply_link: non_fit_skill,
        non_fit_foreign.apply_link: non_fit_foreign,
    }

    criteria = SearchCriteria(
        keywords=["Python", "FastAPI"],
        location="Gurugram",
        experience_years=5.0,
        resume_skills=["Python", "FastAPI"],
    )
    excel_file = Path(worker.export_hirist_excel(criteria))
    assert excel_file.exists()
    assert excel_file.name.startswith("hirist_jobs_")
    assert (out_dir / "latest_hirist_jobs.xlsx").exists()

    # Verify Excel sheets store matched + unmatched with Filter Reason
    wb = load_workbook(excel_file)
    assert wb["India Jobs"].cell(row=2, column=2).value == "FinPay - Python FastAPI Engineer"
    unmatched_titles = [
        wb["Unmatched & Unfiltered Jobs"].cell(row=r, column=2).value
        for r in range(2, wb["Unmatched & Unfiltered Jobs"].max_row + 1)
    ]
    assert "Acme - SAP ABAP Consultant" in unmatched_titles
    assert "GlobalCo - Python Architect" in unmatched_titles

    # Verify SQLite stores ALL 3 jobs and categorizes non-fitting ones as 'unmatched'
    stats = db.get_stats()
    assert stats["total_jobs_indexed"] == 3
    assert stats["matched_jobs_count"] == 1
    assert stats["unmatched_jobs_count"] == 2

    matched_rows = db.query_jobs_by_category(match_status="matched")
    unmatched_rows = db.query_jobs_by_category(match_status="unmatched")
    assert len(matched_rows) == 1
    assert matched_rows[0]["title"] == "FinPay - Python FastAPI Engineer"
    assert len(unmatched_rows) == 2
    reasons_by_title = {r["title"]: r["filter_reason"] for r in unmatched_rows}
    assert "No keyword or resume skill match" in reasons_by_title["Acme - SAP ABAP Consultant"]
    assert "Non-India" in reasons_by_title["GlobalCo - Python Architect"]


def test_hirist_api_endpoints_and_jobs_category_endpoint(tmp_path: Path, monkeypatch):
    import src.web_app as web_app

    test_db = JobDatabase(tmp_path / "api_hirist.db")
    worker = HiristSessionWorker(db=test_db, output_dir=tmp_path / "output")
    test_db.upsert_categorized_jobs(
        matched=[
            JobListing(
                title="Python Engineer",
                company="GoodCo",
                apply_link="https://www.hirist.tech/j/goodco-python-1",
                source="Hirist.tech (Authenticated)",
                location="Bengaluru",
                relevance_score=85.0,
                posted_at=datetime.now(timezone.utc),
            )
        ],
        unmatched=[
            (
                JobListing(
                    title="Marketing Lead",
                    company="OtherCo",
                    apply_link="https://www.hirist.tech/j/otherco-mkt-2",
                    source="Hirist.tech (Authenticated)",
                    location="Mumbai",
                    relevance_score=5.0,
                    posted_at=datetime.now(timezone.utc),
                ),
                "No keyword or resume skill match",
            )
        ],
    )
    monkeypatch.setattr(web_app, "db", test_db)
    monkeypatch.setattr(web_app, "hirist_worker", worker)

    client = TestClient(app)
    st = client.get("/api/hirist/status")
    assert st.status_code == 200
    assert st.json()["portal"] == "Hirist.tech"
    assert st.json()["account_accessible"] is False

    # Rejects start before login
    start_res = client.post(
        "/api/hirist/start",
        json={"keywords": "Python", "location": "Gurugram", "experience_years": 4},
    )
    assert start_res.status_code == 400

    # Validates 10-digit Indian mobile
    otp_res = client.post("/api/hirist/send-otp", json={"mobile": "12345"})
    assert otp_res.status_code == 200
    assert "10-digit" in otp_res.json()["last_error"]
    assert otp_res.json()["otp_required"] is False

    # Unmatched jobs endpoint returns stored unmatched jobs with filter_reason
    jobs_res = client.get("/api/jobs?match_status=unmatched&source=hirist")
    assert jobs_res.status_code == 200
    data = jobs_res.json()
    assert len(data["jobs"]) == 1
    assert data["jobs"][0]["title"] == "Marketing Lead"
    assert data["jobs"][0]["match_status"] == "unmatched"
    assert data["jobs"][0]["filter_reason"] == "No keyword or resume skill match"


def test_hirist_mobile_normalization():
    assert HiristSessionWorker.normalize_mobile_number("+91 98765-43210") == "9876543210"
    assert HiristSessionWorker.normalize_mobile_number("09876543210") == "9876543210"
    assert HiristSessionWorker.normalize_mobile_number("5123456789") == ""


def test_legacy_sqlite_migration_adds_match_status_and_filter_reason(tmp_path: Path):
    import sqlite3

    legacy_db_path = tmp_path / "legacy.db"
    with sqlite3.connect(str(legacy_db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE companies (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                norm_name TEXT NOT NULL UNIQUE,
                career_url TEXT NOT NULL,
                domain TEXT DEFAULT '',
                ats_type TEXT DEFAULT 'auto',
                ats_token TEXT DEFAULT '',
                hq_india_city TEXT DEFAULT '',
                industry TEXT DEFAULT '',
                source_discovered TEXT DEFAULT 'seed',
                status TEXT DEFAULT 'pending',
                jobs_found_count INTEGER DEFAULT 0,
                last_crawled_at TEXT,
                created_at TEXT NOT NULL,
                enabled INTEGER DEFAULT 1
            );
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                dedup_key TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                designation TEXT DEFAULT '',
                company_name TEXT NOT NULL,
                apply_link TEXT NOT NULL,
                source TEXT NOT NULL,
                location TEXT DEFAULT 'India',
                description TEXT DEFAULT '',
                experience_text TEXT DEFAULT '',
                min_exp REAL,
                max_exp REAL,
                posted_at TEXT,
                posted_raw TEXT DEFAULT '',
                salary TEXT DEFAULT '',
                skills_json TEXT DEFAULT '[]',
                first_seen_at TEXT NOT NULL,
                last_seen_at TEXT NOT NULL
            );
            """
        )

    migrated_db = JobDatabase(legacy_db_path)
    migrated_db.upsert_categorized_jobs(
        matched=[],
        unmatched=[
            (
                JobListing(
                    title="QA Manual Tester",
                    company="LegacyCo",
                    apply_link="https://www.hirist.tech/j/legacyco-qa-1",
                    source="Hirist.tech (Authenticated)",
                    location="Pune",
                    posted_at=datetime.now(timezone.utc),
                ),
                "No keyword or resume skill match",
            )
        ],
    )
    rows = migrated_db.query_jobs_by_category(match_status="unmatched")
    assert len(rows) == 1
    assert rows[0]["match_status"] == "unmatched"
    assert rows[0]["filter_reason"] == "No keyword or resume skill match"


def test_hirist_headless_otp_flow_with_mock_page(tmp_path: Path):
    db = JobDatabase(tmp_path / "otp_flow.db")
    worker = HiristSessionWorker(db=db, output_dir=tmp_path / "out")

    state = {"dialog_open": False, "otp_step": False, "logged_in": False, "typed_mobile": "", "typed_otp": ""}

    class _FakeLocator:
        def __init__(self, selector: str):
            self.selector = selector

        @property
        def first(self):
            return self

        def nth(self, idx: int):
            return self

        async def count(self) -> int:
            s = self.selector
            if s == "body":
                return 1
            if "div[role='dialog']" in s:
                if not state["dialog_open"]:
                    return 0
                if "otpIdentifier" in s and not state["otp_step"]:
                    return 1
                if "Get OTP" in s and not state["otp_step"]:
                    return 1
                if "maxlength='1'" in s and state["otp_step"]:
                    return 4
                if ("placeholder*='OTP'" in s or "name*='otp'" in s) and state["otp_step"]:
                    return 1
                if ("Verify" in s or "Submit" in s) and state["otp_step"]:
                    return 1
                if s == "div[role='dialog']":
                    return 1
                return 0
            if s == "button:has-text('Login')" and not state["logged_in"]:
                return 1
            return 0

        async def is_visible(self) -> bool:
            return await self.count() > 0

        async def inner_text(self) -> str:
            if "Login" in self.selector:
                return "Login"
            if state["otp_step"]:
                return "Enter OTP sent to your mobile. Resend OTP"
            return "Login here"

        async def click(self) -> None:
            if "Login" in self.selector and not state["dialog_open"]:
                state["dialog_open"] = True
            elif "Get OTP" in self.selector:
                state["otp_step"] = True
            elif "Verify" in self.selector:
                state["logged_in"] = True
                state["dialog_open"] = False

        async def fill(self, val: str) -> None:
            pass

        async def type(self, val: str, delay: int = 0) -> None:
            if "otpIdentifier" in self.selector:
                state["typed_mobile"] = val

        async def get_attribute(self, attr: str):
            return None

    # Allow split OTP boxes to record typed digits cleanly
    class _SplitBox:
        def __init__(self, idx: int):
            self.idx = idx

        async def is_visible(self) -> bool:
            return state["dialog_open"] and state["otp_step"]

        async def click(self) -> None:
            pass

        async def fill(self, ch: str) -> None:
            state["typed_otp"] += ch

    class _SplitLocator(_FakeLocator):
        def nth(self, idx: int):
            return _SplitBox(idx)

    class _FakePage:
        url = "https://www.hirist.tech/"

        async def goto(self, url: str, **kwargs):
            self.url = url

        async def inner_text(self, sel: str) -> str:
            return "Applied Jobs" if state["logged_in"] else "Login"

        async def evaluate(self, script: str):
            if state["logged_in"]:
                return {"data": {"name": "Deepak"}}
            return None

        async def wait_for_selector(self, sel: str, timeout: int = 0):
            return None

        def locator(self, sel: str):
            if "input[maxlength='1']" in sel:
                return _SplitLocator(sel)
            return _FakeLocator(sel)

    fake_page = _FakePage()

    async def fake_get_page(headless=None):
        return object(), fake_page

    worker._get_page = fake_get_page  # type: ignore[method-assign]

    async def _run():
        res1 = await worker.request_mobile_otp("9876543210")
        assert res1["otp_required"] is True
        assert state["typed_mobile"] == "9876543210"

        res2 = await worker.submit_otp("4815")
        assert res2["account_accessible"] is True
        assert res2["account_name"] == "Deepak"
        assert res2["otp_required"] is False
        assert state["typed_otp"] == "4815"

    asyncio.run(_run())


def test_hirist_otp_accepts_non_dialog_otp_identifier_and_com_redirect(tmp_path: Path):
    db = JobDatabase(tmp_path / "otp_com.db")
    worker = HiristSessionWorker(db=db, output_dir=tmp_path / "out")

    state = {"filled": "", "otp_sent": False, "logged_in": False}

    class _Loc:
        def __init__(self, sel: str):
            self.sel = sel

        @property
        def first(self):
            return self

        def nth(self, idx: int):
            return self

        async def count(self) -> int:
            s = self.sel
            if s == "body":
                return 1
            if "input[name='otpIdentifier']" in s and "div[role='dialog']" not in s and not state["otp_sent"]:
                return 1
            if s == "button:has-text('Get OTP')" and not state["otp_sent"]:
                return 1
            if "input[name*='otp' i]" in s and "div[role='dialog']" not in s and state["otp_sent"]:
                return 1
            return 0

        async def is_visible(self) -> bool:
            return await self.count() > 0

        async def inner_text(self) -> str:
            return "OTP sent" if state["otp_sent"] else ""

        async def click(self) -> None:
            if "Get OTP" in self.sel:
                state["otp_sent"] = True

        async def fill(self, val: str) -> None:
            pass

        async def type(self, val: str, delay: int = 0) -> None:
            if "otpIdentifier" in self.sel:
                state["filled"] = val

    class _ComPage:
        url = "https://www.hirist.com/"

        async def goto(self, url: str, **kwargs):
            self.url = "https://www.hirist.com/"

        async def wait_for_selector(self, sel: str, timeout: int = 0):
            return None

        async def inner_text(self, sel: str) -> str:
            return "OTP sent to mobile" if state["otp_sent"] else "Login here"

        async def evaluate(self, script: str):
            return None

        def locator(self, sel: str):
            return _Loc(sel)

    async def fake_get_page(headless=None):
        return object(), _ComPage()

    worker._get_page = fake_get_page  # type: ignore[method-assign]

    async def _run():
        res = await worker.request_mobile_otp("9876543210")
        assert res["otp_required"] is True
        assert state["filled"] == "9876543210"

    asyncio.run(_run())
