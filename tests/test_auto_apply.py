from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from src.auto_apply_worker import (
    AutoApplyJobItem,
    AutoApplyWorker,
    QuestionItem,
    export_auto_apply_excel,
    parse_uploaded_jobs_excel,
)
from src.database import JobDatabase
from src.hirist_session_worker import HiristSessionWorker
from src.naukri_session_worker import NaukriSessionWorker
from src.web_app import app


def test_parse_uploaded_jobs_excel_and_csv(tmp_path: Path):
    xlsx_path = tmp_path / "jobs.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "India Jobs"
    ws.append(["#", "Title", "Company Name", "Apply Link"])
    ws.append([1, "Python Backend", "Acme", "https://www.naukri.com/job-listings-111"])
    ws.append([2, "Django Dev", "Beta", "click here"])
    ws.cell(row=3, column=4).hyperlink = "https://www.hirist.com/j/beta-django-222"
    ws.append([3, "Other Role", "Gamma", "https://example.com/jobs/333"])
    ws_sum = wb.create_sheet("Search Summary")
    ws_sum.append(["Ignore", "https://www.naukri.com/should-ignore"])
    wb.save(xlsx_path)

    parsed = parse_uploaded_jobs_excel(xlsx_path)
    assert len(parsed) == 3
    assert parsed[0].portal == "Naukri.com"
    assert parsed[0].title == "Python Backend"
    assert parsed[1].portal == "Hirist.tech"
    assert parsed[1].url == "https://www.hirist.com/j/beta-django-222"
    assert parsed[2].portal == "Unsupported"

    csv_path = tmp_path / "jobs.csv"
    csv_path.write_text(
        "Title,Company,URL\nLaravel Dev,TechCo,https://www.hirist.tech/j/techco-laravel-99\n",
        encoding="utf-8",
    )
    parsed_csv = parse_uploaded_jobs_excel(csv_path)
    assert len(parsed_csv) == 1
    assert parsed_csv[0].portal == "Hirist.tech"
    assert parsed_csv[0].company == "TechCo"


def test_export_auto_apply_excel_separates_applied_and_not_applied(tmp_path: Path):
    items = [
        AutoApplyJobItem(
            index=1,
            url="https://www.naukri.com/job-1",
            portal="Naukri.com",
            title="Python Dev",
            company="Alpha",
            status="Applied",
            reason="Applied after answering 1 question(s)",
            qa_history=["Q: Notice period? -> A: 15 days"],
        ),
        AutoApplyJobItem(
            index=2,
            url="https://www.hirist.tech/j/beta-2",
            portal="Hirist.tech",
            title="PHP Dev",
            company="Beta",
            status="Not Applied",
            reason="External company website apply",
        ),
    ]
    out_file = export_auto_apply_excel(items, output_dir=tmp_path)
    assert out_file.exists()
    assert (tmp_path / "latest_auto_apply_status.xlsx").exists()

    wb = load_workbook(out_file)
    assert wb["Applied Jobs"].cell(row=2, column=2).value == "Python Dev"
    assert wb["Applied Jobs"].cell(row=2, column=7).value == "Q: Notice period? -> A: 15 days"
    assert wb["Not Applied & Skipped"].cell(row=2, column=2).value == "PHP Dev"
    assert wb["Summary"].cell(row=3, column=2).value == 1
    assert wb["Summary"].cell(row=5, column=2).value == 1


def test_auto_apply_interactive_qa_and_excel_maintenance(tmp_path: Path):
    db = JobDatabase(tmp_path / "aa.db")
    naukri = NaukriSessionWorker(db=db, output_dir=tmp_path / "out")
    hirist = HiristSessionWorker(db=db, output_dir=tmp_path / "out")
    naukri.account_accessible = True
    hirist.account_accessible = True

    worker = AutoApplyWorker(naukri_worker=naukri, hirist_worker=hirist, output_dir=tmp_path / "out", settle_delay=0.02)

    # Mock Playwright contexts & pages for both portals
    page_state = {"current_url": "", "clicked_apply": False, "answered": False}

    class _FakeBtn:
        def __init__(self, kind: str):
            self.kind = kind

        async def is_visible(self) -> bool:
            return True

        async def inner_text(self) -> str:
            return "Apply"

        async def click(self) -> None:
            page_state["clicked_apply"] = True

    class _FakeLoc:
        def __init__(self, sel: str):
            self.sel = sel

        @property
        def first(self):
            return self

        def nth(self, idx: int):
            return self

        async def count(self) -> int:
            return 0

        async def is_visible(self) -> bool:
            return False

    class _FakePage:
        async def goto(self, url: str, **kwargs):
            page_state["current_url"] = url
            page_state["clicked_apply"] = False
            page_state["answered"] = False

        async def inner_text(self, sel: str) -> str:
            url = page_state["current_url"]
            if "already" in url:
                return "You have Already Applied to this job"
            if "direct" in url and page_state["clicked_apply"]:
                return "You have successfully applied to this job"
            if "qa" in url and page_state["answered"]:
                return "Application submitted successfully"
            return "Job Description"

        async def close(self):
            pass

        def is_closed(self) -> bool:
            return False

        def locator(self, sel: str):
            if sel == "body":
                class _BodyLoc(_FakeLoc):
                    async def count(self) -> int:
                        return 1
                return _BodyLoc(sel)
            return _FakeLoc(sel)

    class _FakeCtx:
        async def new_page(self):
            return _FakePage()

    async def fake_get_page(headless=None):
        return _FakeCtx(), _FakePage()

    naukri._get_page = fake_get_page  # type: ignore[method-assign]
    hirist._get_page = fake_get_page  # type: ignore[method-assign]

    async def fake_find_apply(page, portal):
        url = page_state["current_url"]
        if "external" in url:
            return _FakeBtn("ext"), True
        if page_state["clicked_apply"]:
            return None, False
        return _FakeBtn("apply"), False

    async def fake_extract_questions(page):
        url = page_state["current_url"]
        if "qa" in url and page_state["clicked_apply"] and not page_state["answered"]:
            return [QuestionItem(id="q_0", prompt="What is your expected CTC?", field_type="text")]
        return []

    async def fake_apply_answers(page, questions, answers):
        if answers.get("q_0") == "18 LPA":
            page_state["answered"] = True

    worker._find_apply_button = fake_find_apply  # type: ignore[method-assign]
    worker._extract_questions = fake_extract_questions  # type: ignore[method-assign]
    worker._apply_answers_to_page = fake_apply_answers  # type: ignore[method-assign]

    jobs = [
        AutoApplyJobItem(index=1, url="https://www.naukri.com/job-direct", portal="Naukri.com", title="Job Direct", company="C1"),
        AutoApplyJobItem(index=2, url="https://www.hirist.tech/j/job-qa", portal="Hirist.tech", title="Job QA", company="C2"),
        AutoApplyJobItem(index=3, url="https://www.naukri.com/job-already", portal="Naukri.com", title="Job Already", company="C3"),
        AutoApplyJobItem(index=4, url="https://www.naukri.com/job-external", portal="Naukri.com", title="Job Ext", company="C4"),
    ]

    async def _run():
        worker.start_jobs(jobs)
        for _ in range(80):
            await asyncio.sleep(0.05)
            if worker.state == "waiting_for_answer":
                break
        assert worker.state == "waiting_for_answer"
        assert worker.pending_question is not None
        assert worker.pending_question["questions"][0]["prompt"] == "What is your expected CTC?"

        worker.submit_answers({"q_0": "18 LPA"})
        for _ in range(100):
            await asyncio.sleep(0.05)
            if worker.state == "completed":
                break
        assert worker.state == "completed"

    asyncio.run(_run())

    snap = worker.status_snapshot()
    assert snap["applied_count"] == 2
    assert snap["already_applied_count"] == 1
    assert snap["not_applied_count"] == 1
    assert snap["jobs"][1]["qa_history"] == ["Q: What is your expected CTC? -> A: 18 LPA"]

    wb = load_workbook(Path(snap["last_excel_path"]))
    assert wb["Applied Jobs"].max_row == 4  # header + 3 (2 Applied + 1 Already Applied)
    assert wb["Not Applied & Skipped"].max_row == 2  # header + 1 External


def test_auto_apply_api_endpoints(tmp_path: Path, monkeypatch):
    import src.web_app as web_app

    db = JobDatabase(tmp_path / "aa_api.db")
    naukri = NaukriSessionWorker(db=db, output_dir=tmp_path / "out")
    hirist = HiristSessionWorker(db=db, output_dir=tmp_path / "out")
    aa = AutoApplyWorker(naukri_worker=naukri, hirist_worker=hirist, output_dir=tmp_path / "out")
    monkeypatch.setattr(web_app, "auto_apply_worker", aa)
    monkeypatch.setattr(web_app, "DEFAULT_OUTPUT_DIR", tmp_path / "out")

    # Avoid actually running external browser loop during endpoint smoke test
    def fake_start_jobs(jobs):
        aa.jobs = jobs
        aa.state = "waiting_for_answer"
        aa.pending_question = {
            "job_index": 1,
            "title": "Backend Dev",
            "company": "Acme",
            "portal": "Naukri.com",
            "url": jobs[0].url,
            "questions": [{"id": "q_0", "prompt": "Notice period?", "field_type": "text", "options": []}],
        }
        aa._save_excel()
        return aa.status_snapshot()

    monkeypatch.setattr(aa, "start_jobs", fake_start_jobs)

    xlsx_path = tmp_path / "upload.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["Title", "Company", "Apply Link"])
    ws.append(["Backend Dev", "Acme", "https://www.naukri.com/job-123"])
    wb.save(xlsx_path)

    client = TestClient(app)
    with xlsx_path.open("rb") as f:
        up = client.post(
            "/api/auto-apply/upload-and-start",
            files={"file": ("upload.xlsx", f, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
    assert up.status_code == 200
    assert up.json()["state"] == "waiting_for_answer"
    assert up.json()["total_count"] == 1

    st = client.get("/api/auto-apply/status")
    assert st.status_code == 200
    assert st.json()["pending_question"]["questions"][0]["prompt"] == "Notice period?"

    ans = client.post("/api/auto-apply/answer", json={"answers": {"q_0": "Immediate"}})
    assert ans.status_code == 200
    assert ans.json()["state"] == "running"

    dl = client.get("/api/auto-apply/download-latest")
    assert dl.status_code == 200

    stop = client.post("/api/auto-apply/stop")
    assert stop.status_code == 200
