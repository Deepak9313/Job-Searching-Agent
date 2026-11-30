from datetime import datetime, timezone
from pathlib import Path
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from src.database import JobDatabase
from src.models import JobListing, SearchCriteria
from src.naukri_session_worker import (
    NaukriSessionWorker,
    build_naukri_search_url,
    parse_cookie_input,
    parse_naukri_dom_html,
)
from src.portal_session_base import chunk_keywords_pairs, collect_search_keywords
from src.web_app import app


def test_build_naukri_search_url_matches_desk_format():
    url = build_naukri_search_url("software developer", "Gurgram, India", 4)
    assert (
        url
        == "https://www.naukri.com/software-developer-jobs-in-gurugram?k=software%20developer&l=gurugram&experience=4&nignbevent_src=jobsearchDeskGNB"
    )


def test_parse_naukri_dom_html():
    html = """
    <div class="srp-jobtuple-wrapper">
      <a class="title" href="https://www.naukri.com/job-listings-python-backend-999">Python Backend Engineer</a>
      <a class="comp-name">FinTech India</a>
      <span class="expwdth">2-5 Yrs</span>
      <span class="locWdth">Gurugram</span>
      <span class="job-desc">Build APIs with Python, FastAPI and PostgreSQL.</span>
      <ul class="tags-gt"><li>Python</li><li>FastAPI</li></ul>
      <span class="job-post-day">1 Day Ago</span>
    </div>
    """
    jobs = parse_naukri_dom_html(html)
    assert len(jobs) == 1
    assert jobs[0].title == "Python Backend Engineer"
    assert jobs[0].company == "FinTech India"
    assert jobs[0].location == "Gurugram"
    assert "Python" in jobs[0].skills_found


def test_naukri_separate_excel_export(tmp_path: Path):
    db = JobDatabase(tmp_path / "naukri_test.db")
    out_dir = tmp_path / "output"
    worker = NaukriSessionWorker(db=db, output_dir=out_dir)

    worker.raw_collected = {
        "https://www.naukri.com/job-1": JobListing(
            title="Python FastAPI Developer",
            company="TechOne",
            apply_link="https://www.naukri.com/job-1",
            source="Naukri.com (Authenticated)",
            location="Gurugram, India",
            description="3-5 years Python FastAPI",
            posted_at=datetime.now(timezone.utc),
            posted_raw="Today",
        ),
        "https://www.naukri.com/job-2": JobListing(
            title="HR Recruiter",
            company="TechTwo",
            apply_link="https://www.naukri.com/job-2",
            source="Naukri.com (Authenticated)",
            location="Noida, India",
            description="Talent acquisition non-IT",
            posted_at=datetime.now(timezone.utc),
            posted_raw="Today",
        ),
    }

    criteria = SearchCriteria(keywords=["Python", "FastAPI"], location="Gurugram", experience_years=4.0)
    excel_file = Path(worker.export_naukri_excel(criteria))
    assert excel_file.exists()
    assert excel_file.name.startswith("naukri_jobs_")
    assert (out_dir / "latest_naukri_jobs.xlsx").exists()

    wb = load_workbook(excel_file)
    assert wb["India Jobs"].cell(row=2, column=2).value == "Python FastAPI Developer"
    assert wb["Unmatched & Unfiltered Jobs"].cell(row=2, column=2).value == "HR Recruiter"


def test_naukri_api_requires_login_check(tmp_path: Path, monkeypatch):
    import src.web_app as web_app

    db = JobDatabase(tmp_path / "api_naukri.db")
    worker = NaukriSessionWorker(db=db, output_dir=tmp_path / "output")
    monkeypatch.setattr(web_app, "naukri_worker", worker)

    client = TestClient(app)
    st = client.get("/api/naukri/status")
    assert st.status_code == 200
    assert st.json()["account_accessible"] is False

    # Starting search before verifying login must reject cleanly
    res = client.post("/api/naukri/start", json={"keywords": "Python", "location": "Gurugram", "experience_years": 3})
    assert res.status_code == 400


def test_parse_naukri_dom_skips_jobs_older_than_45_days():
    html = """
    <div class="srp-jobtuple-wrapper">
      <a class="title" href="https://www.naukri.com/job-fresh">Fresh Python Dev</a>
      <a class="comp-name">FreshCo</a>
      <span class="locWdth">Gurugram</span>
      <span class="job-post-day">30+ Days Ago</span>
    </div>
    <div class="srp-jobtuple-wrapper">
      <a class="title" href="https://www.naukri.com/job-stale">Stale Python Dev</a>
      <a class="comp-name">OldCo</a>
      <span class="locWdth">Gurugram</span>
      <span class="job-post-day">2 Months Ago</span>
    </div>
    """
    jobs = parse_naukri_dom_html(html)
    assert len(jobs) == 1
    assert jobs[0].title == "Fresh Python Dev"


def test_parse_cookie_input_json_and_header():
    header_cookies = parse_cookie_input("Cookie: nauk_at=abc123; MYNAUKRI=xyz")
    assert len(header_cookies) == 2
    assert header_cookies[0]["name"] == "nauk_at"
    assert header_cookies[0]["value"] == "abc123"
    assert header_cookies[0]["domain"] == ".naukri.com"

    json_cookies = parse_cookie_input('[{"name": "nauk_at", "value": "tok", "domain": ".naukri.com", "sameSite": "lax"}]')
    assert len(json_cookies) == 1
    assert json_cookies[0]["sameSite"] == "Lax"


def test_optional_app_password_gate(monkeypatch):
    monkeypatch.setenv("APP_PASSWORD", "secret123")
    client = TestClient(app)

    home = client.get("/", follow_redirects=False)
    assert home.status_code == 303
    assert home.headers["location"] == "/login"

    api_resp = client.get("/api/daemon/status")
    assert api_resp.status_code == 401

    bad_login = client.post("/login", data={"password": "wrong"}, follow_redirects=False)
    assert bad_login.status_code == 401

    good_login = client.post("/login", data={"password": "secret123"}, follow_redirects=False)
    assert good_login.status_code == 303
    assert client.get("/api/daemon/status").status_code == 200


def test_naukri_reopens_browser_if_context_was_closed(tmp_path: Path):
    import asyncio

    db = JobDatabase(tmp_path / "closed_ctx.db")
    worker = NaukriSessionWorker(db=db, output_dir=tmp_path / "out")

    class _FakePage:
        def __init__(self):
            self.closed = False

        def is_closed(self):
            return self.closed

    class _ClosedContext:
        def __init__(self):
            self.pages = []
            self.browser = None

        async def new_page(self):
            raise RuntimeError("Target page, context or browser has been closed")

        async def close(self):
            pass

    class _FreshContext:
        def __init__(self):
            self.pages = []
            self.browser = None

        async def new_page(self):
            return _FakePage()

        async def close(self):
            pass

    calls = {"count": 0}

    async def fake_ensure_context(headless=None):
        calls["count"] += 1
        if calls["count"] == 1:
            worker._context = _ClosedContext()
            return worker._context
        worker._context = _FreshContext()
        return worker._context

    worker._ensure_context = fake_ensure_context  # type: ignore[method-assign]

    async def _run():
        ctx, page = await worker._get_page(headless=False)
        assert isinstance(ctx, _FreshContext)
        assert not page.is_closed()
        assert calls["count"] == 2

    asyncio.run(_run())


def test_naukri_mobile_normalization_and_validation(tmp_path: Path):
    import src.web_app as web_app

    assert NaukriSessionWorker.normalize_mobile_number("+91 98765-43210") == "9876543210"
    assert NaukriSessionWorker.normalize_mobile_number("09876543210") == "9876543210"
    assert NaukriSessionWorker.normalize_mobile_number("12345") == ""

    db = JobDatabase(tmp_path / "mobile_otp.db")
    worker = NaukriSessionWorker(db=db, output_dir=tmp_path / "out")
    old_worker = web_app.naukri_worker
    web_app.naukri_worker = worker
    try:
        client = TestClient(app)
        resp = client.post("/api/naukri/send-otp", json={"mobile": "123"})
        assert resp.status_code == 200
        assert "10-digit" in resp.json()["last_error"]
        assert resp.json()["otp_required"] is False
    finally:
        web_app.naukri_worker = old_worker


def test_chunk_keywords_pairs_and_naukri_multi_worker_single_excel(tmp_path: Path):
    import asyncio

    kws = [
        "Laravel Developer",
        "PHP developer",
        "Python Developer",
        "API Developer",
        "Django Developer",
        "Angular",
    ]
    chunks = chunk_keywords_pairs(kws, pair_size=2)
    assert chunks == [
        "Laravel Developer, PHP developer",
        "Python Developer, API Developer",
        "Django Developer, Angular",
    ]
    assert collect_search_keywords([], resume_skills=["Python", "FastAPI"]) == ["Python", "FastAPI"]
    assert "k=Laravel%20Developer%2C%20PHP%20developer" in build_naukri_search_url(chunks[0], "Gurugram", 5)

    db = JobDatabase(tmp_path / "multi_worker.db")
    out_dir = tmp_path / "out"
    worker = NaukriSessionWorker(db=db, output_dir=out_dir)
    worker._session_filename = "naukri_single_test.xlsx"

    searched_queries: list[str] = []

    class _FakeLoc:
        @property
        def first(self):
            return self

        @property
        def last(self):
            return self

        async def count(self) -> int:
            return 0

        async def is_visible(self) -> bool:
            return False

    class _FakePage:
        def __init__(self):
            self.url = ""
            self._kw = ""

        def is_closed(self) -> bool:
            return False

        async def goto(self, url: str, **kwargs):
            self.url = url

        async def close(self):
            pass

        async def inner_text(self, sel: str) -> str:
            return ""

        async def wait_for_selector(self, sel: str, timeout: int = 0):
            pass

        async def content(self) -> str:
            slug = self._kw.replace(", ", "-").replace(" ", "-").lower()
            return f"""
            <div class="srp-jobtuple-wrapper">
              <a class="title" href="https://www.naukri.com/job-{slug}">{self._kw} Engineer</a>
              <a class="comp-name">TechCo {slug[:8]}</a>
              <span class="expwdth">3-6 Yrs</span>
              <span class="locWdth">Gurugram</span>
              <span class="job-desc">Looking for {self._kw} developer</span>
              <span class="job-post-day">Today</span>
            </div>
            """

        def locator(self, sel: str):
            return _FakeLoc()

    class _FakeCtx:
        async def new_page(self):
            return _FakePage()

    async def fake_get_page(headless=None):
        return _FakeCtx(), _FakePage()

    async def fake_submit(page, kw_query, loc_clean, exp_int):
        searched_queries.append(kw_query)
        page._kw = kw_query
        page.url = "https://www.naukri.com/some-jobs-in-gurugram"
        return True

    async def fake_sort(page):
        pass

    async def fake_enrich(ctx, jobs, max_fetch=8):
        pass

    async def fake_next(page):
        return False

    worker._get_page = fake_get_page  # type: ignore[method-assign]
    worker._submit_search_via_ui = fake_submit  # type: ignore[method-assign]
    worker._try_sort_by_date_ui = fake_sort  # type: ignore[method-assign]
    worker._enrich_jobs_hr_contacts = fake_enrich  # type: ignore[method-assign]
    worker._click_next_page = fake_next  # type: ignore[method-assign]

    criteria = SearchCriteria(keywords=kws, location="Gurugram", experience_years=5.0)

    async def _run():
        t = asyncio.create_task(worker._search_loop(criteria))
        for _ in range(40):
            await asyncio.sleep(0.05)
            if worker.cycles_completed >= 1:
                break
        worker._stop_event.set()
        await asyncio.wait_for(t, timeout=5)

    asyncio.run(_run())

    assert set(searched_queries) == set(chunks)
    assert len(worker.raw_collected) == 3
    single_excel = Path(worker.last_excel_path)
    assert single_excel.exists()
    wb = load_workbook(single_excel)
    titles = [wb["India Jobs"].cell(row=r, column=2).value for r in range(2, wb["India Jobs"].max_row + 1)]
    assert len(titles) == 3
