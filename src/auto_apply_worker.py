from __future__ import annotations

import asyncio
import csv
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import shutil
from typing import Any, Optional

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from src.hirist_session_worker import HiristSessionWorker
from src.naukri_session_worker import NaukriSessionWorker

IST = timezone(timedelta(hours=5, minutes=30))
BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = BASE_DIR / "output"

_URL_HEADER_HINTS = ("apply link", "apply_link", "job url", "job_url", "url", "link", "apply url")
_TITLE_HEADER_HINTS = ("title", "job title", "designation", "role")
_COMPANY_HEADER_HINTS = ("company name", "company_name", "company")


@dataclass
class QuestionItem:
    """Represents one screening question extracted from a Naukri/Hirist apply modal."""

    id: str
    prompt: str
    field_type: str = "text"  # text | radio | checkbox | select
    options: list[str] = field(default_factory=list)
    required: bool = True


@dataclass
class AutoApplyJobItem:
    """Tracks one job URL uploaded for auto-apply and its outcome."""

    index: int
    url: str
    portal: str  # Naukri.com | Hirist.tech | Unsupported
    title: str = ""
    company: str = ""
    status: str = "Pending"  # Pending | In Progress | Applied | Already Applied | Not Applied | Skipped
    reason: str = ""
    qa_history: list[str] = field(default_factory=list)
    updated_at: str = ""


def detect_portal_from_url(url: str) -> str:
    low = (url or "").strip().lower()
    if "naukri.com" in low:
        return "Naukri.com"
    if "hirist.tech" in low or "hirist.com" in low:
        return "Hirist.tech"
    return "Unsupported"


def _extract_url_from_cell(cell) -> str:
    if cell is None:
        return ""
    if getattr(cell, "hyperlink", None) and getattr(cell.hyperlink, "target", None):
        target = str(cell.hyperlink.target).strip()
        if target.startswith(("http://", "https://")):
            return target
    val = str(cell.value or "").strip()
    if val.startswith(("http://", "https://")):
        return val
    return ""


def parse_uploaded_jobs_excel(file_path: str | Path) -> list[AutoApplyJobItem]:
    """Parse job URLs (plus optional Title/Company) from an uploaded .xlsx or .csv file."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Uploaded file not found: {path}")

    items: list[AutoApplyJobItem] = []
    seen_urls: set[str] = set()
    suffix = path.suffix.lower()

    if suffix == ".csv":
        with path.open("r", encoding="utf-8-sig", errors="ignore", newline="") as f:
            reader = list(csv.reader(f))
        if not reader:
            return []
        headers = [str(h or "").strip().lower() for h in reader[0]]
        url_col = next((i for i, h in enumerate(headers) if h in _URL_HEADER_HINTS or "url" in h or "link" in h), None)
        title_col = next((i for i, h in enumerate(headers) if h in _TITLE_HEADER_HINTS), None)
        comp_col = next((i for i, h in enumerate(headers) if h in _COMPANY_HEADER_HINTS), None)
        start_row = 1 if url_col is not None or any(h in _TITLE_HEADER_HINTS for h in headers) else 0
        for row in reader[start_row:]:
            url = ""
            if url_col is not None and url_col < len(row):
                cand = str(row[url_col] or "").strip()
                if cand.startswith(("http://", "https://")):
                    url = cand
            if not url:
                for cell_val in row:
                    cand = str(cell_val or "").strip()
                    if cand.startswith(("http://", "https://")):
                        url = cand
                        break
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            title = str(row[title_col]).strip() if title_col is not None and title_col < len(row) else ""
            company = str(row[comp_col]).strip() if comp_col is not None and comp_col < len(row) else ""
            items.append(
                AutoApplyJobItem(
                    index=len(items) + 1,
                    url=url,
                    portal=detect_portal_from_url(url),
                    title=title,
                    company=company,
                )
            )
        return items

    wb = load_workbook(path, data_only=True)
    # Prefer "India Jobs" if workbook came from this agent's exporter; otherwise first non-summary sheet
    sheet_names = [s for s in wb.sheetnames if "summary" not in s.lower()]
    target_sheet_name = "India Jobs" if "India Jobs" in wb.sheetnames else (sheet_names[0] if sheet_names else wb.sheetnames[0])
    ws = wb[target_sheet_name]

    rows = list(ws.iter_rows())
    if not rows:
        return []

    first_row_vals = [str(c.value or "").strip().lower() for c in rows[0]]
    url_col = next((i for i, h in enumerate(first_row_vals) if h in _URL_HEADER_HINTS or "url" in h or "link" in h), None)
    title_col = next((i for i, h in enumerate(first_row_vals) if h in _TITLE_HEADER_HINTS), None)
    comp_col = next((i for i, h in enumerate(first_row_vals) if h in _COMPANY_HEADER_HINTS), None)
    has_header = url_col is not None or title_col is not None or comp_col is not None

    for row in (rows[1:] if has_header else rows):
        url = ""
        if url_col is not None and url_col < len(row):
            url = _extract_url_from_cell(row[url_col])
        if not url:
            for c in row:
                cand = _extract_url_from_cell(c)
                if cand:
                    url = cand
                    break
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        title = str(row[title_col].value or "").strip() if title_col is not None and title_col < len(row) else ""
        company = str(row[comp_col].value or "").strip() if comp_col is not None and comp_col < len(row) else ""
        items.append(
            AutoApplyJobItem(
                index=len(items) + 1,
                url=url,
                portal=detect_portal_from_url(url),
                title=title,
                company=company,
            )
        )
    return items


def export_auto_apply_excel(
    jobs: list[AutoApplyJobItem],
    output_dir: str | Path = DEFAULT_OUTPUT_DIR,
    fixed_filename: str | None = None,
) -> Path:
    """Create formatted Excel tracking Applied vs Not Applied/Skipped jobs and Q&A history."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    now_ist = datetime.now(IST)
    filename = fixed_filename or f"auto_apply_status_{now_ist.strftime('%Y-%m-%d_%H%M%S')}.xlsx"
    target_file = out_path / filename

    wb = Workbook()
    applied_list = [j for j in jobs if j.status in {"Applied", "Already Applied"}]
    not_applied_list = [j for j in jobs if j.status not in {"Applied", "Already Applied"}]

    def _write_sheet(ws, sheet_jobs: list[AutoApplyJobItem], header_color: str) -> None:
        headers = [
            "#",
            "Job Title",
            "Company Name",
            "Portal",
            "Apply Status",
            "Reason / Notes",
            "Questions & Answers",
            "Job URL",
            "Updated At (IST)",
        ]
        header_fill = PatternFill(start_color=header_color, end_color=header_color, fill_type="solid")
        header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
        alt_fill = PatternFill(start_color="F5F8FC", end_color="F5F8FC", fill_type="solid")
        link_font = Font(name="Calibri", size=10, color="0563C1", underline="single")
        body_font = Font(name="Calibri", size=10, color="1F2937")
        bold_font = Font(name="Calibri", size=10, bold=True, color="111827")
        thin_side = Side(style="thin", color="D1D5DB")
        border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

        ws.append(headers)
        ws.row_dimensions[1].height = 28
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=1, column=col_idx)
            c.fill = header_fill
            c.font = header_font
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            c.border = border

        for idx, item in enumerate(sheet_jobs, start=1):
            row_num = idx + 1
            qa_str = "\n".join(item.qa_history) if item.qa_history else "-"
            ws.append(
                [
                    idx,
                    item.title or "-",
                    item.company or "-",
                    item.portal,
                    item.status,
                    item.reason or "-",
                    qa_str,
                    item.url,
                    item.updated_at or "-",
                ]
            )
            ws.row_dimensions[row_num].height = 38
            for col_idx in range(1, len(headers) + 1):
                c = ws.cell(row=row_num, column=col_idx)
                c.border = border
                if idx % 2 == 0:
                    c.fill = alt_fill
                if col_idx in {1, 4, 5}:
                    c.font = bold_font if col_idx == 5 else body_font
                    c.alignment = Alignment(horizontal="center", vertical="top", wrap_text=True)
                elif col_idx == 8 and item.url.startswith(("http://", "https://")):
                    c.hyperlink = item.url
                    c.value = item.url
                    c.font = link_font
                    c.alignment = Alignment(horizontal="left", vertical="top")
                else:
                    c.font = body_font
                    c.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)

        widths = [6, 30, 22, 14, 18, 36, 44, 46, 20]
        for col_idx, width in enumerate(widths, start=1):
            ws.column_dimensions[get_column_letter(col_idx)].width = width
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(1, len(sheet_jobs) + 1)}"

    ws_all = wb.active
    ws_all.title = "All Jobs Status"
    _write_sheet(ws_all, jobs, header_color="1E3A5F")

    ws_applied = wb.create_sheet("Applied Jobs")
    _write_sheet(ws_applied, applied_list, header_color="15803D")

    ws_not = wb.create_sheet("Not Applied & Skipped")
    _write_sheet(ws_not, not_applied_list, header_color="B45309")

    ws_sum = wb.create_sheet("Summary")
    summary_rows = [
        ("Generated At (IST)", now_ist.strftime("%Y-%m-%d %H:%M:%S IST")),
        ("Total Jobs Uploaded", len(jobs)),
        ("Applied (New)", sum(1 for j in jobs if j.status == "Applied")),
        ("Already Applied", sum(1 for j in jobs if j.status == "Already Applied")),
        ("Not Applied", sum(1 for j in jobs if j.status == "Not Applied")),
        ("Skipped", sum(1 for j in jobs if j.status == "Skipped")),
        ("Pending", sum(1 for j in jobs if j.status in {"Pending", "In Progress"})),
    ]
    for r_idx, (k, v) in enumerate(summary_rows, start=1):
        c1 = ws_sum.cell(row=r_idx, column=1, value=k)
        c2 = ws_sum.cell(row=r_idx, column=2, value=v)
        c1.font = Font(name="Calibri", size=10, bold=True)
        c2.font = Font(name="Calibri", size=10)
    ws_sum.column_dimensions["A"].width = 28
    ws_sum.column_dimensions["B"].width = 32

    wb.save(target_file)
    shutil.copyfile(target_file, out_path / "latest_auto_apply_status.xlsx")
    return target_file


class AutoApplyWorker:
    """Automates applying to uploaded Naukri & Hirist job URLs with interactive web Q&A."""

    def __init__(
        self,
        naukri_worker: NaukriSessionWorker,
        hirist_worker: HiristSessionWorker,
        output_dir: str | Path = DEFAULT_OUTPUT_DIR,
        settle_delay: float = 2.2,
    ) -> None:
        self.naukri_worker = naukri_worker
        self.hirist_worker = hirist_worker
        self.output_dir = Path(output_dir)
        self.settle_delay = max(0.01, float(settle_delay))

        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._answer_event = asyncio.Event()
        self._pending_answers: dict[str, str] = {}
        self._skip_current: bool = False

        self.state: str = "idle"  # idle | running | waiting_for_answer | stopping | completed | error
        self.activity: str = "Upload an Excel/CSV with Naukri or Hirist job URLs to start auto-applying."
        self.jobs: list[AutoApplyJobItem] = []
        self.current_index: int = 0
        self.pending_question: Optional[dict[str, Any]] = None
        self.last_excel_path: str = ""
        self.last_error: str = ""
        self._session_filename: Optional[str] = None

    def _now_ist_str(self) -> str:
        return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")

    def _save_excel(self) -> str:
        if not self.jobs:
            return ""
        out = export_auto_apply_excel(
            self.jobs,
            output_dir=self.output_dir,
            fixed_filename=self._session_filename,
        )
        self.last_excel_path = str(out)
        return self.last_excel_path

    def start_from_file(self, file_path: str | Path) -> dict:
        if self._task and not self._task.done():
            raise RuntimeError("Auto-apply is already running. Stop it first before uploading a new Excel.")
        parsed = parse_uploaded_jobs_excel(file_path)
        if not parsed:
            raise ValueError("No valid http/https job URLs found in the uploaded file.")
        return self.start_jobs(parsed)

    def start_jobs(self, jobs: list[AutoApplyJobItem]) -> dict:
        if self._task and not self._task.done():
            raise RuntimeError("Auto-apply is already running.")
        self._stop_event.clear()
        self._answer_event.clear()
        self._pending_answers = {}
        self._skip_current = False
        self.pending_question = None
        self.last_error = ""
        self.jobs = jobs
        self.current_index = 0
        self.state = "running"
        self._session_filename = f"auto_apply_status_{datetime.now(IST).strftime('%Y-%m-%d_%H%M%S')}.xlsx"
        self.activity = f"Starting auto-apply for {len(jobs)} job URL(s)..."
        self._save_excel()
        self._task = asyncio.create_task(self._run_all())
        return self.status_snapshot()

    def submit_answers(self, answers: dict[str, Any]) -> dict:
        """Deliver user-submitted answers from the web UI to unblock the waiting job."""
        if self.state != "waiting_for_answer" or not self.pending_question:
            return self.status_snapshot()
        cleaned: dict[str, str] = {}
        for k, v in (answers or {}).items():
            if isinstance(v, list):
                cleaned[str(k)] = ", ".join(str(x).strip() for x in v if str(x).strip())
            else:
                cleaned[str(k)] = str(v or "").strip()
        self._pending_answers = cleaned
        self._skip_current = False
        self.state = "running"
        self.activity = "Submitting your answer(s) to the portal..."
        self._answer_event.set()
        return self.status_snapshot()

    def skip_current_job(self) -> dict:
        """Skip the currently waiting job and move on to the next URL."""
        if self.state == "waiting_for_answer":
            self._skip_current = True
            self.state = "running"
            self.activity = "Skipping current job..."
            self._answer_event.set()
        return self.status_snapshot()

    async def stop(self) -> dict:
        """Stop auto-apply cleanly and save the latest Excel status report."""
        self._stop_event.set()
        self._skip_current = True
        self._answer_event.set()
        if self._task and not self._task.done():
            self.state = "stopping"
            try:
                await asyncio.wait_for(self._task, timeout=15.0)
            except asyncio.TimeoutError:
                self._task.cancel()
            except Exception:
                pass
        self.pending_question = None
        if self.jobs:
            self._save_excel()
        self.state = "completed" if self.jobs else "idle"
        self.activity = "Auto-apply stopped. Excel updated with Applied / Not Applied status."
        return self.status_snapshot()

    async def shutdown(self) -> None:
        await self.stop()

    async def _ensure_portal_ready(self, portal: str) -> tuple[bool, str]:
        worker = self.naukri_worker if portal == "Naukri.com" else self.hirist_worker
        if worker.account_accessible:
            return True, ""
        # Re-check persistent browser profile automatically in case cookies are already saved
        snap = await worker.test_account_access(headless=worker.headless_mode)
        if snap.get("account_accessible"):
            return True, ""
        return False, f"{portal} is not logged in. Sign in via OTP or cookies first."

    async def _extract_job_header(self, page, item: AutoApplyJobItem) -> None:
        try:
            if not item.title:
                for sel in ("h1", "h1.jd-header-title", "[data-testid='job_title']"):
                    loc = page.locator(sel).first
                    if await loc.count() > 0 and await loc.is_visible():
                        t = (await loc.inner_text()).strip()
                        if t:
                            item.title = t[:120]
                            break
            if not item.company:
                for sel in ("div.jd-header-comp-name a", "a.pad-rt-8", "[data-testid='company_name']"):
                    loc = page.locator(sel).first
                    if await loc.count() > 0 and await loc.is_visible():
                        c = (await loc.inner_text()).strip()
                        if c:
                            item.company = c[:90]
                            break
        except Exception:
            pass

    async def _detect_page_outcome(self, page) -> tuple[str, str]:
        """Inspect page text/buttons for Already Applied, Applied Success, External Apply, or Expired."""
        body_text = ""
        try:
            if await page.locator("body").count() > 0:
                body_text = (await page.inner_text("body"))[:4500]
        except Exception:
            pass
        low = body_text.lower()

        if "already applied" in low or "you have already applied" in low:
            return "Already Applied", "Already applied earlier on portal"

        if any(
            m in low
            for m in (
                "you have successfully applied",
                "applied successfully",
                "application submitted",
                "successfully applied to",
                "thank you for applying",
                "application has been submitted",
            )
        ):
            return "Applied", "Application submitted successfully"

        if any(
            m in low
            for m in (
                "job you are looking for is expired",
                "no longer accepting applications",
                "job has expired",
                "position has been closed",
                "job not found",
            )
        ):
            return "Not Applied", "Job expired or no longer accepting applications"

        # Check explicit "Applied" button state (without clicking external/header links)
        for sel in (
            "button#apply-button",
            "button.already-applied",
            "span.already-applied",
            "button:has-text('Applied')",
            "button:has-text('Already Applied')",
        ):
            loc = page.locator(sel).first
            try:
                if await loc.count() > 0 and await loc.is_visible():
                    txt = (await loc.inner_text()).strip().lower()
                    if txt in {"applied", "already applied"} or "already applied" in txt:
                        return "Already Applied", "Already applied earlier on portal"
            except Exception:
                continue

        return "", ""

    async def _find_apply_button(self, page, portal: str):
        """Return (button_locator, is_external) for Naukri or Hirist job detail pages."""
        # Check external company-site apply button first
        for ext_sel in (
            "button#company-site-button",
            "button:has-text('Apply on company site')",
            "a:has-text('Apply on company site')",
            "button:has-text('Apply on Company Website')",
        ):
            loc = page.locator(ext_sel).first
            try:
                if await loc.count() > 0 and await loc.is_visible():
                    return loc, True
            except Exception:
                continue

        selectors = (
            [
                "button#apply-button",
                "button.apply-button",
                "button:has-text('I am interested')",
                "button:has-text('Apply')",
            ]
            if portal == "Naukri.com"
            else [
                "button[data-testid*='apply' i]",
                "button:has-text('Apply Now')",
                "button:has-text('Easy Apply')",
                "button:has-text('Apply')",
                "[role='button']:has-text('Apply')",
            ]
        )
        for sel in selectors:
            loc = page.locator(sel)
            try:
                count = await loc.count()
            except Exception:
                count = 0
            for idx in range(count):
                btn = loc.nth(idx)
                try:
                    if not await btn.is_visible():
                        continue
                    txt = " ".join((await btn.inner_text()).split()).strip().lower()
                    if txt in {"apply", "apply now", "easy apply", "i am interested"}:
                        return btn, False
                    if "apply on company" in txt or "company site" in txt or "company website" in txt:
                        return btn, True
                except Exception:
                    continue
        return None, False

    async def _extract_questions(self, page) -> list[QuestionItem]:
        """Extract visible screening / chatbot questions and their options from the active portal page."""
        raw_items = await page.evaluate(
            """() => {
                const out = [];
                const isVis = el => !!(el && (el.offsetWidth || el.offsetHeight || el.getClientRects().length));

                // 1. Naukri chatbot drawer style
                const chatRoots = document.querySelectorAll('.chatbot_Drawer, [class*="chatbot" i], [id*="chatbot" i]');
                for (const root of chatRoots) {
                    if (!isVis(root)) continue;
                    const botMsgs = Array.from(root.querySelectorAll('.botMsg, [class*="botMsg" i], [class*="botItem" i]')).filter(isVis);
                    const prompt = botMsgs.length ? (botMsgs[botMsgs.length - 1].innerText || '').trim() : '';
                    const radioLabels = Array.from(root.querySelectorAll('label, .ssrc__radio-btn-container, [class*="chip" i], button[class*="option" i]'))
                        .filter(isVis)
                        .map(e => (e.innerText || '').trim())
                        .filter(t => t && t.length < 120 && !['save', 'send', 'submit', 'next'].includes(t.toLowerCase()));
                    const hasTextInput = Array.from(root.querySelectorAll('input[type="text"], input[type="number"], textarea, [contenteditable="true"]')).some(isVis);
                    if (prompt || radioLabels.length || hasTextInput) {
                        out.push({
                            id: 'q_0',
                            prompt: prompt || 'Please answer the recruiter question',
                            field_type: radioLabels.length ? 'radio' : 'text',
                            options: [...new Set(radioLabels)].slice(0, 12),
                        });
                        return out;
                    }
                }

                // 2. Standard dialog / questionnaire modal (Naukri or Hirist)
                const modalRoots = Array.from(document.querySelectorAll('div[role="dialog"], div[class*="questionnaire" i], div[class*="applyModal" i], form[class*="apply" i]')).filter(isVis);
                for (const root of modalRoots) {
                    // Skip login/register modals
                    const rootText = (root.innerText || '').toLowerCase();
                    if (rootText.includes('login here') || rootText.includes('get otp')) continue;

                    const inputs = Array.from(root.querySelectorAll('input:not([type="hidden"]):not([type="submit"]):not([type="button"]), textarea, select')).filter(isVis);
                    if (!inputs.length) continue;

                    const seenGroups = new Set();
                    let qIdx = 0;
                    for (const inp of inputs) {
                        const type = (inp.tagName === 'SELECT') ? 'select' : (inp.type || 'text').toLowerCase();
                        const name = inp.name || inp.id || ('field_' + qIdx);
                        if ((type === 'radio' || type === 'checkbox') && seenGroups.has(name)) continue;

                        let prompt = '';
                        const wrapper = inp.closest('div[class*="question" i], div[class*="form-group" i], div[class*="MuiFormControl" i], li, fieldset') || inp.parentElement;
                        if (wrapper) {
                            const lbl = wrapper.querySelector('label, legend, p, h6, span[class*="question" i]');
                            if (lbl && isVis(lbl)) prompt = (lbl.innerText || '').trim();
                        }
                        if (!prompt) prompt = inp.getAttribute('placeholder') || inp.getAttribute('aria-label') || ('Question ' + (qIdx + 1));

                        let options = [];
                        let fieldType = 'text';
                        if (type === 'radio' || type === 'checkbox') {
                            seenGroups.add(name);
                            fieldType = type;
                            const groupInputs = Array.from(root.querySelectorAll(`input[name="${CSS.escape(name)}"]`));
                            options = groupInputs.map(gi => {
                                const idLbl = gi.id ? root.querySelector(`label[for="${CSS.escape(gi.id)}"]`) : null;
                                const nearLbl = idLbl || gi.closest('label') || gi.parentElement;
                                return nearLbl ? (nearLbl.innerText || '').trim() : (gi.value || '');
                            }).filter(Boolean);
                        } else if (type === 'select') {
                            fieldType = 'select';
                            options = Array.from(inp.options || []).map(o => (o.text || '').trim()).filter(Boolean);
                        }

                        out.push({
                            id: 'q_' + qIdx,
                            prompt: prompt.slice(0, 400),
                            field_type: fieldType,
                            options: [...new Set(options)].slice(0, 15),
                        });
                        qIdx++;
                    }
                    if (out.length) return out;
                }
                return out;
            }"""
        )
        return [
            QuestionItem(
                id=str(item.get("id") or f"q_{idx}"),
                prompt=str(item.get("prompt") or f"Question {idx + 1}"),
                field_type=str(item.get("field_type") or "text"),
                options=[str(o) for o in (item.get("options") or []) if str(o).strip()],
            )
            for idx, item in enumerate(raw_items or [])
        ]

    async def _apply_answers_to_page(
        self,
        page,
        questions: list[QuestionItem],
        answers: dict[str, str],
    ) -> None:
        """Fill user answers into the active Naukri/Hirist questionnaire or chatbot and submit."""
        # 1. Check Naukri chatbot drawer first
        chat_root = page.locator(".chatbot_Drawer, [class*='chatbot' i], [id*='chatbot' i]").first
        try:
            if await chat_root.count() > 0 and await chat_root.is_visible():
                ans = str(answers.get(questions[0].id, "") or next(iter(answers.values()), "")).strip()
                if ans:
                    # Try clicking matching option chip/label if options exist
                    clicked_opt = False
                    if questions[0].options:
                        for opt_sel in (
                            f"label:has-text('{ans}')",
                            f"button:has-text('{ans}')",
                            f"span:has-text('{ans}')",
                        ):
                            opt_loc = chat_root.locator(opt_sel).first
                            if await opt_loc.count() > 0 and await opt_loc.is_visible():
                                await opt_loc.click()
                                clicked_opt = True
                                break
                    if not clicked_opt:
                        for inp_sel in ("input[type='text']", "input[type='number']", "textarea", "[contenteditable='true']"):
                            inp = chat_root.locator(inp_sel).first
                            if await inp.count() > 0 and await inp.is_visible():
                                await inp.click()
                                await inp.fill(ans)
                                break
                    for btn_sel in (
                        "button:has-text('Save')",
                        "button:has-text('Send')",
                        "button:has-text('Submit')",
                        "button:has-text('Next')",
                        "div.sendMsg",
                    ):
                        btn = chat_root.locator(btn_sel).first
                        if await btn.count() > 0 and await btn.is_visible():
                            await btn.click()
                            return
                    await page.keyboard.press("Enter")
                return
        except Exception:
            pass

        # 2. Standard modal questionnaire
        modal = page.locator("div[role='dialog'], div[class*='questionnaire' i], form[class*='apply' i]").first
        try:
            if await modal.count() > 0 and await modal.is_visible():
                for idx, q in enumerate(questions):
                    ans = str(answers.get(q.id, "")).strip()
                    if not ans:
                        continue
                    if q.field_type in {"radio", "checkbox"}:
                        for cand in [p.strip() for p in ans.split(",") if p.strip()] if q.field_type == "checkbox" else [ans]:
                            opt = modal.locator(f"label:has-text('{cand}'), span:has-text('{cand}')").first
                            if await opt.count() > 0 and await opt.is_visible():
                                await opt.click()
                    elif q.field_type == "select":
                        sel_loc = modal.locator("select").first
                        if await sel_loc.count() > 0:
                            try:
                                await sel_loc.select_option(label=ans)
                            except Exception:
                                pass
                    else:
                        text_inputs = modal.locator("input[type='text'], input[type='number'], textarea")
                        if idx < await text_inputs.count():
                            inp = text_inputs.nth(idx)
                            if await inp.is_visible():
                                await inp.fill(ans)

                for sub_sel in (
                    "button:has-text('Submit')",
                    "button:has-text('Save')",
                    "button:has-text('Apply')",
                    "button:has-text('Continue')",
                    "button[type='submit']",
                ):
                    btn = modal.locator(sub_sel).first
                    if await btn.count() > 0 and await btn.is_visible():
                        await btn.click()
                        return
                await page.keyboard.press("Enter")
        except Exception:
            pass

    async def _ask_user_and_wait(
        self,
        item: AutoApplyJobItem,
        questions: list[QuestionItem],
    ) -> Optional[dict[str, str]]:
        """Pause the auto-apply loop and publish the question(s) to the web dashboard."""
        self._answer_event.clear()
        self._pending_answers = {}
        self._skip_current = False
        self.pending_question = {
            "job_index": item.index,
            "title": item.title or item.url,
            "company": item.company or item.portal,
            "portal": item.portal,
            "url": item.url,
            "questions": [asdict(q) for q in questions],
        }
        self.state = "waiting_for_answer"
        self.activity = f"Question needed for '{item.title or item.url}' ({item.company or item.portal}) — answer in dashboard."
        await self._answer_event.wait()
        self.pending_question = None
        if self._stop_event.is_set() or self._skip_current:
            return None
        return dict(self._pending_answers)

    async def _dismiss_overlays(self, page) -> None:
        for sel in ("button:has-text('Got it')", "button[aria-label='close' i]"):
            try:
                loc = page.locator(sel).first
                if await loc.count() > 0 and await loc.is_visible():
                    await loc.click()
                    await asyncio.sleep(0.25)
            except Exception:
                continue

    async def _is_login_modal_visible(self, page) -> bool:
        try:
            url_low = (getattr(page, "url", "") or "").lower()
            if "nlogin" in url_low:
                return True
            dialog = page.locator("div[role='dialog']").first
            if await dialog.count() > 0 and await dialog.is_visible():
                txt = (await dialog.inner_text()).lower()
                if "login here" in txt or "get otp" in txt or "use otp to login" in txt:
                    return True
        except Exception:
            pass
        return False

    async def _apply_single_job(self, item: AutoApplyJobItem) -> None:
        item.status = "In Progress"
        item.updated_at = self._now_ist_str()

        if item.portal == "Unsupported":
            item.status = "Not Applied"
            item.reason = "Unsupported URL (only Naukri.com and Hirist.tech/.com URLs supported)"
            item.updated_at = self._now_ist_str()
            return

        ready, err_reason = await self._ensure_portal_ready(item.portal)
        if not ready:
            item.status = "Not Applied"
            item.reason = err_reason
            item.updated_at = self._now_ist_str()
            return

        worker = self.naukri_worker if item.portal == "Naukri.com" else self.hirist_worker
        ctx, _seed = await worker._get_page(headless=worker.headless_mode)
        page = await ctx.new_page()
        try:
            self.activity = f"[{item.index}/{len(self.jobs)}] Opening {item.portal}: {item.title or item.url}"
            await page.goto(item.url, wait_until="domcontentloaded", timeout=30000)
            if self.settle_delay >= 0.5 and hasattr(page, "wait_for_selector"):
                try:
                    await page.wait_for_selector(
                        "button#apply-button, button#company-site-button, "
                        "button:has-text('Apply'), button:has-text('Applied'), "
                        "button:has-text('Already Applied'), button:has-text('Apply on company site'), "
                        "button:has-text('I am interested')",
                        timeout=12000,
                    )
                except Exception:
                    pass
            await asyncio.sleep(min(self.settle_delay, 1.5) if self.settle_delay >= 0.5 else self.settle_delay)
            await self._dismiss_overlays(page)
            await self._extract_job_header(page, item)

            status, reason = await self._detect_page_outcome(page)
            if status:
                item.status = status
                item.reason = reason
                item.updated_at = self._now_ist_str()
                return

            apply_btn, is_external = await self._find_apply_button(page, item.portal)
            if is_external:
                item.status = "Not Applied"
                item.reason = "External company website apply (requires manual external form)"
                item.updated_at = self._now_ist_str()
                return

            if apply_btn is None:
                item.status = "Not Applied"
                item.reason = f"Apply button not found on job page ({getattr(page, 'url', item.url)})"
                item.updated_at = self._now_ist_str()
                return

            pages_before = list(getattr(ctx, "pages", []) or [])
            try:
                if hasattr(apply_btn, "scroll_into_view_if_needed"):
                    await apply_btn.scroll_into_view_if_needed()
            except Exception:
                pass
            await apply_btn.click()
            await asyncio.sleep(self.settle_delay)

            # Detect external company tab opened by clicking Apply
            pages_after = list(getattr(ctx, "pages", []) or [])
            if len(pages_after) > len(pages_before):
                extra_pages = [p for p in pages_after if p not in pages_before]
                for ep in extra_pages:
                    try:
                        await ep.close()
                    except Exception:
                        pass
                item.status = "Not Applied"
                item.reason = "Redirected to external company website on Apply click"
                item.updated_at = self._now_ist_str()
                return

            if await self._is_login_modal_visible(page):
                item.status = "Not Applied"
                item.reason = f"{item.portal} session expired — login modal appeared when clicking Apply"
                item.updated_at = self._now_ist_str()
                return

            for _round in range(10):
                if self._stop_event.is_set():
                    item.status = "Not Applied"
                    item.reason = "Stopped by user before submission completed"
                    break

                status, reason = await self._detect_page_outcome(page)
                if status:
                    item.status = status
                    if item.qa_history and status == "Applied":
                        item.reason = f"Applied after answering {len(item.qa_history)} question(s)"
                    else:
                        item.reason = reason
                    break

                questions = await self._extract_questions(page)
                if not questions:
                    if await self._is_login_modal_visible(page):
                        item.status = "Not Applied"
                        item.reason = f"{item.portal} session expired — login modal appeared"
                        break
                    still_btn, _ = await self._find_apply_button(page, item.portal)
                    if still_btn is None:
                        item.status = "Applied"
                        item.reason = (
                            f"Applied after answering {len(item.qa_history)} question(s)"
                            if item.qa_history
                            else "Applied via portal"
                        )
                    else:
                        item.status = "Not Applied"
                        item.reason = "Apply click did not submit or show screening questions"
                    break

                answers = await self._ask_user_and_wait(item, questions)
                if answers is None:
                    item.status = "Skipped" if self._skip_current else "Not Applied"
                    item.reason = "Skipped by user" if self._skip_current else "Stopped by user"
                    break

                for q in questions:
                    ans_val = answers.get(q.id, "").strip()
                    if ans_val:
                        item.qa_history.append(f"Q: {q.prompt} -> A: {ans_val}")

                await self._apply_answers_to_page(page, questions, answers)
                await asyncio.sleep(self.settle_delay)
            else:
                item.status = "Not Applied"
                item.reason = "Exceeded max screening question rounds without confirmation"

        except Exception as exc:
            item.status = "Not Applied"
            item.reason = f"Error: {exc}"
        finally:
            item.updated_at = self._now_ist_str()
            try:
                if not page.is_closed():
                    await page.close()
            except Exception:
                pass

    async def _run_all(self) -> None:
        try:
            for idx, item in enumerate(self.jobs, start=1):
                if self._stop_event.is_set():
                    break
                self.current_index = idx
                self.state = "running"
                await self._apply_single_job(item)
                self._save_excel()
            self.state = "completed"
            applied = sum(1 for j in self.jobs if j.status in {"Applied", "Already Applied"})
            not_applied = sum(1 for j in self.jobs if j.status in {"Not Applied", "Skipped"})
            self.activity = (
                f"Auto-apply completed: {applied} applied/already applied, {not_applied} not applied/skipped. "
                f"Excel saved."
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.last_error = str(exc)
            self.state = "error"
            self.activity = f"Auto-apply stopped with error: {exc}"
        finally:
            self.pending_question = None
            if self.jobs:
                self._save_excel()

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "activity": self.activity,
            "total_count": len(self.jobs),
            "processed_count": sum(1 for j in self.jobs if j.status not in {"Pending", "In Progress"}),
            "applied_count": sum(1 for j in self.jobs if j.status == "Applied"),
            "already_applied_count": sum(1 for j in self.jobs if j.status == "Already Applied"),
            "not_applied_count": sum(1 for j in self.jobs if j.status == "Not Applied"),
            "skipped_count": sum(1 for j in self.jobs if j.status == "Skipped"),
            "pending_count": sum(1 for j in self.jobs if j.status in {"Pending", "In Progress"}),
            "current_index": self.current_index,
            "pending_question": self.pending_question,
            "last_excel_path": self.last_excel_path,
            "last_error": self.last_error,
            "jobs": [
                {
                    "index": j.index,
                    "title": j.title,
                    "company": j.company,
                    "portal": j.portal,
                    "url": j.url,
                    "status": j.status,
                    "reason": j.reason,
                    "qa_history": j.qa_history,
                    "updated_at": j.updated_at,
                }
                for j in self.jobs[:300]
            ],
        }
